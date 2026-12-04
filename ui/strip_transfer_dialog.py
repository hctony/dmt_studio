"""Review a saved yield report's Strip IDs against one gathering workbook sheet."""

import json
from pathlib import Path
import threading

from PySide6.QtCore import QThread, Qt, Signal, Slot
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel,
    QMessageBox, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from core.cancellation import OperationCancelled
from core.i18n import _
from core.strip_transfer import compare_workbook, read_strip_list
from core.utils import sanitize_filename
from core.yield_handoff import _write
from ui.worker_lifetime import start_worker


STATUSES = {
    'missing_a': 'A열에서 찾을 수 없음',
    'blank_d': 'D열 공백',
    'blank_e': 'E열 공백',
    'blank_de': 'D·E열 공백',
}


class StripTransferWorker(QThread):
    compared = Signal(dict)
    failed = Signal(str)

    def __init__(self, path, snapshot, sheet):
        super().__init__()
        self.path = path
        self.snapshot = snapshot
        self.sheet = sheet
        self.cancel = threading.Event()

    def run(self):
        try:
            result = compare_workbook(self.path, self.snapshot, self.sheet, self.cancel.is_set)
        except OperationCancelled:
            return
        except Exception as error:
            self.failed.emit(str(error))
        else:
            if not self.cancel.is_set():
                self.compared.emit(result)


class StripTransferDialog(QDialog):
    def __init__(self, model, lot, snapshot=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_('성적서 Strip ID 전송 검증'))
        self.resize(1020, 620)
        self.model = model
        self.lot = lot
        self.snapshot = snapshot
        self.workbook_path = ''
        self.worker = None

        layout = QVBoxLayout(self)
        self.report_status = QLabel()
        self.report_status.setTextFormat(Qt.PlainText)
        self.report_status.setWordWrap(True)
        layout.addWidget(self.report_status)
        actions = QHBoxLayout()
        self.load_json = QPushButton(_('수율 결과 JSON 불러오기'))
        self.load_json.clicked.connect(self.load_strip_ids)
        self.save_json = QPushButton(_('성적서 Strip ID JSON 저장'))
        self.save_json.clicked.connect(self.save_strip_ids)
        self.open_workbook = QPushButton(_('게더링 이력 엑셀 선택'))
        self.open_workbook.clicked.connect(self.choose_workbook)
        for button in (self.load_json, self.save_json, self.open_workbook):
            actions.addWidget(button)
        layout.addLayout(actions)

        sheet_row = QHBoxLayout()
        self.sheet = QComboBox()
        self.sheet.setProperty('dmt_literal_text', True)
        self.sheet.currentTextChanged.connect(self.compare)
        self.recheck = QPushButton(_('다시 비교'))
        self.recheck.clicked.connect(lambda: self.compare(self.sheet.currentText()))
        for widget in (QLabel(_('워크시트')), self.sheet, self.recheck):
            sheet_row.addWidget(widget)
        layout.addLayout(sheet_row)

        self.result_status = QLabel()
        self.result_status.setTextFormat(Qt.PlainText)
        self.result_status.setWordWrap(True)
        layout.addWidget(self.result_status)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(['Strip ID', _('검증 상태'), _('엑셀 행'),
                                               _('D열 게더링 시간'), _('E열 게더링 시간')])
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        layout.addWidget(self.table)
        buttons = QHBoxLayout()
        buttons.addStretch()
        self.stop = QPushButton(_('작업 중지'))
        self.stop.clicked.connect(self.stop_compare)
        buttons.addWidget(self.stop)
        close = QPushButton(_('닫기'))
        close.clicked.connect(self.reject)
        buttons.addWidget(close)
        layout.addLayout(buttons)
        self.show_snapshot()

    def show_snapshot(self):
        caption = f'{self.model} · {self.lot}'
        if self.snapshot is None:
            caption += '\n' + _('이 LOT의 수율 결과 JSON을 불러오세요.')
        else:
            caption += f" · {_('성적서 Strip ID')} {self.snapshot['strip_count']:,}"
            if self.snapshot.get('report_file'):
                caption += '\n' + self.snapshot['report_file']
        self.report_status.setText(caption)
        self.set_running(False)

    def set_running(self, running):
        self.load_json.setEnabled(not running)
        self.save_json.setEnabled(self.snapshot is not None and not running)
        self.open_workbook.setEnabled(self.snapshot is not None and not running)
        self.sheet.setEnabled(self.sheet.count() > 0 and not running)
        self.recheck.setEnabled(bool(self.workbook_path) and self.snapshot is not None and not running)
        self.stop.setEnabled(running)
        self.stop.setVisible(running)

    def load_strip_ids(self):
        path, _ext = QFileDialog.getOpenFileName(self, _('수율 결과 JSON 불러오기'), '', 'JSON (*.json)')
        if not path:
            return
        try:
            snapshot = read_strip_list(path, self.model, self.lot)
        except (OSError, ValueError, TypeError) as error:
            QMessageBox.warning(self, self.windowTitle(), str(error))
            return
        self.snapshot = snapshot
        self.table.setRowCount(0)
        self.result_status.clear()
        self.show_snapshot()
        if self.workbook_path:
            self.compare(self.sheet.currentText())

    def save_strip_ids(self):
        if self.snapshot is None:
            return
        name = sanitize_filename(f'{self.model}_{self.lot}_StripID') + '.json'
        path, _ext = QFileDialog.getSaveFileName(self, _('성적서 Strip ID JSON 저장'), name, 'JSON (*.json)')
        if not path:
            return
        fields = ('schema', 'model', 'lot_id', 'strip_count', 'strip_ids', 'report_file')
        payload = {key: self.snapshot[key] for key in fields if key in self.snapshot}
        try:
            _write(Path(path), json.dumps(payload, ensure_ascii=False, indent=2))
        except OSError as error:
            QMessageBox.warning(self, self.windowTitle(), str(error))

    def choose_workbook(self):
        path, _ext = QFileDialog.getOpenFileName(
            self, _('게더링 이력 엑셀 선택'), self.workbook_path, 'Excel (*.xlsx *.xls)',
        )
        if path:
            self.workbook_path = path
            self.sheet.blockSignals(True)
            self.sheet.clear()
            self.sheet.blockSignals(False)
            self.compare()

    def compare(self, sheet=''):
        if not self.workbook_path or self.snapshot is None or (self.worker and self.worker.isRunning()):
            return
        self.set_running(True)
        self.table.setRowCount(0)
        self.result_status.setText(_('엑셀의 A·D·E열 비교 중'))
        self.worker = StripTransferWorker(self.workbook_path, self.snapshot, sheet)
        self.worker.compared.connect(self.show_result)
        self.worker.failed.connect(self.show_failure)
        self.worker.finished.connect(self.finish_compare)
        start_worker(self, self.worker, stop_button=self.stop)

    def stop_compare(self):
        if self.worker and self.worker.isRunning():
            self.worker.cancel.set()
            self.stop.setEnabled(False)
            self.result_status.setText(_('작업 중지 중…'))

    @Slot(str)
    def show_failure(self, error):
        if not self.worker.cancel.is_set():
            self.result_status.setText(_('전송 검증 실패') + ' · ' + error)

    @Slot()
    def finish_compare(self):
        if self.worker.cancel.is_set():
            self.result_status.setText(_('엑셀 비교를 중지했습니다.'))
        self.set_running(False)

    @Slot(dict)
    def show_result(self, result):
        if self.worker.cancel.is_set():
            return
        self.sheet.blockSignals(True)
        self.sheet.clear()
        self.sheet.addItems(result['sheets'])
        self.sheet.setCurrentText(result['sheet'])
        self.sheet.blockSignals(False)
        self.result_status.setText(
            f"{Path(self.workbook_path).name} · {result['sheet']}\n"
            f"{_('D·E 시간 확인')} {result['matched']:,} · "
            f"{_('A열에서 찾을 수 없음')} {result['missing_a']:,} · "
            f"{_('D·E 중 공백 있음')} {result['blank_time']:,}"
        )
        self.table.setRowCount(len(result['rows']))
        for index, (strip, status, row, d, e) in enumerate(result['rows']):
            for column, value in enumerate((strip, _(STATUSES[status]), row, d, e)):
                self.table.setItem(index, column, QTableWidgetItem(value))

    def reject(self):
        self.stop_compare()
        super().reject()
