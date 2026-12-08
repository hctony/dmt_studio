"""Model and LOT lookup for BGA defects and original inspection images."""
import json
import os
from pathlib import Path

from PySide6.QtWidgets import (
    QAbstractItemView, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit,
    QMessageBox, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from config import DATA_DIR
from core.bga_txt import CONFIG_KEY
from core.i18n import _
from core.ivs_result_transfer import CONFIG_NAME
from core.utils import sanitize_filename
from core.xml_followup import image_scope, source_image_code
from ui.settings_helper import restore_line_edit, save_line_edit, save_setting_text, setting_text
from ui.worker_lifetime import start_worker
from workers.gather_workers import BgaTxtWorker


class BgaTxtTab(QWidget):
    def __init__(self, inspection_stats):
        super().__init__()
        self.inspection_stats = inspection_stats
        self.worker = None
        self.image_worker = None
        self.running = False
        self.collected_result = None
        layout = QVBoxLayout(self)
        inputs = QGroupBox()
        form = QFormLayout(inputs)
        self.model_in = QLineEdit()
        self.lot_in = QLineEdit()
        restore_line_edit(self.model_in, 'bga/model')
        restore_line_edit(self.lot_in, 'bga/lot')
        form.addRow(_('모델'), self.model_in)
        form.addRow('LOT', self.lot_in)
        layout.addWidget(inputs)

        actions = QHBoxLayout()
        self.search_button = QPushButton(_('BGA TXT 집계'))
        self.stop_button = QPushButton(_('작업 중지'))
        self.image_button = QPushButton(_('선택 코드 이미지 다운로드'))
        self.image_button.setProperty('dmt_presentation', 'defect-download-button')
        self.gallery_button = QPushButton(_('저장한 이미지 보기'))
        for button in (self.search_button, self.stop_button, self.image_button, self.gallery_button):
            actions.addWidget(button)
        actions.addStretch()
        layout.addLayout(actions)

        self.total = QLabel()
        self.counts = QTableWidget(0, 2)
        self.counts.setHorizontalHeaderLabels([_('불량코드'), _('불량 Unit 수')])
        self.counts.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.counts.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.counts.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.counts.setProperty('dmt_literal_cells', True)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.total)
        layout.addWidget(self.counts, stretch=1)
        layout.addWidget(self.status)

        self.search_button.clicked.connect(self.search)
        self.stop_button.clicked.connect(self.stop)
        self.image_button.clicked.connect(self.select_quantity)
        self.gallery_button.clicked.connect(self.show_images)
        self.counts.currentCellChanged.connect(self.update_controls)
        for field in (self.model_in, self.lot_in):
            field.textChanged.connect(self.clear)
            field.returnPressed.connect(self.search)
        self.update_controls()

    def identity(self):
        return self.model_in.text().strip(), self.lot_in.text().strip()

    def source_paths(self):
        if os.environ.get('DMT_REMOTE_SESSION') != '1':
            return self.inspection_stats.bga_paths()
        manifest = Path(os.environ['DMT_WORK_ROOTS_FILE']).with_name(CONFIG_NAME)
        values = json.loads(manifest.read_text(encoding='utf-8'))[CONFIG_KEY]
        return {stage: [Path(value) for value in values.get(stage, [])] for stage in ('IVS', 'VRS')}

    def code(self):
        item = self.counts.item(self.counts.currentRow(), 0)
        return item.text() if item else ''

    def clear(self):
        self.collected_result = None
        self.image_worker = None
        self.counts.setRowCount(0)
        self.total.clear()
        self.status.clear()
        self.update_controls()

    def update_controls(self):
        self.model_in.setEnabled(not self.running)
        self.lot_in.setEnabled(not self.running)
        self.search_button.setEnabled(not self.running)
        self.image_button.setEnabled(not self.running and bool(source_image_code(self.code())))
        self.gallery_button.setVisible(not self.running and bool(self.image_worker and self.image_worker.source_rows))
        self.stop_button.setVisible(self.running)

    def begin(self, worker, status):
        self.worker = worker
        self.running = True
        self.status.setText(status)
        self.stop_button.setEnabled(True)
        self.update_controls()
        worker.finished.connect(self.finish)
        start_worker(self, worker, stop_button=self.stop_button)

    def finish(self):
        self.running = False
        self.update_controls()

    def stop(self):
        if self.running and self.stop_button.isEnabled():
            self.worker.stop()
            self.stop_button.setEnabled(False)
            self.status.setText(_('작업 중지 중…'))

    def search(self):
        if self.running:
            return
        model, lot = self.identity()
        if any(not value or value in {'.', '..'} or any(c in value for c in '\\/:*?"<>|\r\n')
               for value in (model, lot)):
            self.status.setText(_('모델과 LOT를 확인하세요.'))
            return
        self.clear()
        try:
            paths = self.source_paths()
            if not any(paths.values()):
                raise ValueError()
        except (OSError, ValueError, KeyError, TypeError):
            self.status.setText(_('A PC의 검사 통계에서 BGA TXT 경로를 확인하세요.'))
            return
        save_line_edit(self.model_in, 'bga/model')
        save_line_edit(self.lot_in, 'bga/lot')
        worker = BgaTxtWorker(paths, model, lot)
        worker.collected.connect(self.show_counts)
        worker.cancelled.connect(lambda: self.status.setText(_('집계 작업을 중지했습니다.')))
        worker.failed.connect(lambda message: self.show_failure(_('BGA TXT 집계 실패'), message))
        self.begin(worker, _('BGA TXT 집계 중…'))

    def show_counts(self, result):
        self.collected_result = result
        counts = sorted(result['units_by_code'].items(), key=lambda item: (-len(item[1]), item[0]))
        self.counts.setRowCount(len(counts))
        for row, (code, barcodes) in enumerate(counts):
            self.counts.setItem(row, 0, QTableWidgetItem(code))
            self.counts.setItem(row, 1, QTableWidgetItem(f'{len(barcodes):,}'))
        if counts:
            self.counts.selectRow(0)
        if result['matched']:
            self.total.setText(_('불량 Unit 합계') + f" · {result['total_defective']:,}")
        if incomplete := [report for report in result['reports'] if not report['complete']]:
            from core.collection import format_report

            message = _('BGA TXT 수집 미완료')
            self.status.setText(message)
            QMessageBox.warning(self, message, format_report({'complete': False, 'reports': incomplete}, failures_only=True))
        elif not result['matched']:
            self.status.setText(_('이 모델과 LOT의 BGA TXT를 찾지 못했습니다.'))
        else:
            self.status.clear()

    def select_quantity(self):
        from ui.image_range import FollowupImageRequestDialog

        code = source_image_code(self.code())
        result = self.collected_result
        if self.running or not result or code not in result['units_by_code']:
            return
        self.quantity_dialog = FollowupImageRequestDialog(self.image_button.text(), [code], parent=self)
        self.quantity_dialog.submitted.connect(lambda quantities: self.download(quantities, result))
        self.quantity_dialog.show()

    def download(self, quantities, result):
        from workers.ivs_workers import FollowupImageDownloadThread

        if self.running or self.collected_result is not result:
            return
        model, lot = self.identity()
        code = next(iter(quantities))
        if os.environ.get('DMT_REMOTE_SESSION') == '1':
            directory = DATA_DIR / 'outputs' / 'BGA' / sanitize_filename(model) / sanitize_filename(lot)
        else:
            folder = QFileDialog.getExistingDirectory(self, _('이미지 저장 폴더'), setting_text('bga/image_folder'))
            if not folder or self.collected_result is not result or self.running:
                return
            save_setting_text('bga/image_folder', folder)
            directory = Path(folder)
        job = {'model': model, 'lot': lot}
        baseline = {'raw_image_code': code, 'bga_unit_barcodes': result['units_by_code'][code],
                    'scope': image_scope({'rework_scope': result['scope']})}
        self.image_worker = FollowupImageDownloadThread(
            {}, quantities, directory, job=job, baseline=baseline, save_sources=False,
            title=self.image_button.text(),
        )
        self.image_worker.completed.connect(self.show_saved_count)
        self.image_worker.failed.connect(lambda message: self.show_failure(_('다운로드 실패'), message))
        self.begin(self.image_worker, _('이미지 다운로드 중') + ' · ' + code)

    def show_saved_count(self, saved, cancelled):
        code, count = next(iter(saved.items()))
        requested = self.image_worker.quantities[code]
        if cancelled:
            label = _('이미지 다운로드가 중지되었습니다.')
        elif count == requested:
            label = _('다운로드 완료')
        else:
            label = _('일부 이미지 저장') if count else _('저장한 이미지 없음')
        self.status.setText(f'{label} · {code} {count:,}/{requested:,}')

    def show_failure(self, title, message):
        self.status.setText(title)
        QMessageBox.warning(self, title, message.splitlines()[-1] if message else title)

    def show_images(self):
        from ui.image_range import SavedImageSetsDialog

        if self.image_worker and self.image_worker.source_rows:
            self.gallery_dialog = SavedImageSetsDialog(self.image_worker.directory, self.image_worker.source_rows, self)
            self.gallery_dialog.show()
