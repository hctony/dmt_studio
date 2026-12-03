"""Shared inspection history and quantity-limited image downloads."""
from datetime import datetime
import json
import os
import sqlite3

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QPushButton, QTableWidget, QTableWidgetItem, QTextEdit, QVBoxLayout, QWidget,
)

from core import xml_followup
from core.i18n import _
from core.report_codes import followup_code
from ui.worker_lifetime import start_worker


STATUS = {
    'pending_images': '다운로드 요청 가능', 'queued': '대기 중', 'running': '이미지 조회 중',
    'cancelling': '이미지 조회 중지 중', 'images_ready': '저장된 이미지 후보 있음',
    'images_missing': '이미지 후보 없음', 'images_skipped': '3% 이상 대상 없음',
    'images_failed': '이미지 조회 실패',
    'verified': '검증 완료', 'difference': '차이 발견', 'incomplete': '검증 미완료', 'failed': '검증 실패',
    'report_saved': '성적서 Strip ID 저장됨',
}
KIND_LABELS = {
    xml_followup.IMAGE_JOB: '3% 이상', xml_followup.TOP_IMAGE_JOB: 'TOP 3',
    xml_followup.EN00_IMAGE_JOB: 'EN00', xml_followup.CODE_IMAGE_JOB: '불량 코드 선택',
    xml_followup.REPORT_STRIP_JOB: '성적서 Strip ID',
}
CANDIDATE_LABELS = {
    xml_followup.TOP_IMAGE_JOB: 'TOP 3 불량 이미지 후보',
    xml_followup.EN00_IMAGE_JOB: 'EN00 불량 이미지 후보',
}


class XmlHistoryTab(QWidget):
    def __init__(self):
        super().__init__()
        self.entries = []
        self.worker = None
        layout = QVBoxLayout(self)
        actions = QHBoxLayout()
        self.top_download = QPushButton(_('TOP 3 불량 이미지 다운로드'))
        self.high_download = QPushButton(_('3% 이상 불량 이미지 다운로드'))
        self.code_download = QPushButton(_('불량 코드 선택 다운로드'))
        self.download_buttons = {
            xml_followup.TOP_IMAGE_JOB: self.top_download,
            xml_followup.IMAGE_JOB: self.high_download,
            xml_followup.CODE_IMAGE_JOB: self.code_download,
        }
        for kind, button in self.download_buttons.items():
            button.setProperty('dmt_presentation', 'defect-download-button')
            button.clicked.connect(lambda checked=False, mode=kind: self.open_selected_request(mode))
            actions.addWidget(button)
        self.stop_download = QPushButton(_('이미지 다운로드 중지'))
        self.stop_download.setEnabled(False)
        self.stop_download.clicked.connect(self.cancel_download)
        actions.addWidget(self.stop_download)
        self.download_sources = QPushButton(_('원본 XML 경로 보기'))
        self.download_sources.clicked.connect(self.show_download_sources)
        self.download_sources.hide()
        actions.addWidget(self.download_sources)
        self.download_gallery = QPushButton(_('저장한 이미지 보기'))
        self.download_gallery.clicked.connect(self.show_saved_images)
        self.download_gallery.hide()
        actions.addWidget(self.download_gallery)
        actions.addStretch()
        layout.addLayout(actions)
        self.download_status = QLabel()
        self.download_status.setWordWrap(True)
        self.download_status.hide()
        layout.addWidget(self.download_status)

        search = QHBoxLayout()
        self.model_filter = QLineEdit()
        self.lot_filter = QLineEdit()
        refresh = QPushButton(_('새로고침'))
        refresh.clicked.connect(self.refresh)
        self.strip_transfer = QPushButton(_('성적서 Strip ID 전송 검증'))
        self.strip_transfer.clicked.connect(self.open_strip_transfer)
        for widget in (QLabel(_('모델')), self.model_filter, QLabel('LOT'), self.lot_filter, refresh, self.strip_transfer):
            search.addWidget(widget)
        layout.addLayout(search)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels([_('처리 시각'), _('모델'), 'LOT', _('유형'), _('검증 상태'), _('검증 갱신 시각')])
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.itemSelectionChanged.connect(self.show_details)
        layout.addWidget(self.table, 2)
        self.detail = QTextEdit()
        self.detail.setReadOnly(True)
        layout.addWidget(self.detail, 2)
        for field in (self.model_filter, self.lot_filter):
            field.editingFinished.connect(self.refresh)

        self.server = os.environ.get('DMT_REMOTE_SESSION') != '1' and os.environ.get('DMT_XML_QUEUE') == '1'
        self.recovered = False
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(2500)

    def tick(self):
        try:
            if self.server and self.timer.isActive() and not self.recovered:
                xml_followup.recover(defer_queued=True)
                self.recovered = True
            if self.isVisible():
                self.refresh()
        except (OSError, sqlite3.Error) as error:
            if self.isVisible():
                self.detail.setPlainText(str(error))

    def stop_background(self):
        self.timer.stop()
        if self.worker and self.worker.isRunning():
            self.worker.stop()
            return self.worker
        return None

    def refresh(self):
        entries = xml_followup.list_jobs(self.model_filter.text().strip(), self.lot_filter.text().strip())
        if entries == self.entries:
            return
        selected = self.selection_id()
        self.entries = entries
        self.table.blockSignals(True)
        self.table.setRowCount(len(entries))
        for index, row in enumerate(entries):
            values = [datetime.fromtimestamp(row['created']).isoformat(' ', timespec='seconds'),
                      row['model'], row['lot'], _(KIND_LABELS.get(row['kind'], '후속 XML 검증')), _(STATUS[row['status']]),
                      datetime.fromtimestamp(row['updated']).isoformat(' ', timespec='seconds')]
            for column, value in enumerate(values):
                self.table.setItem(index, column, QTableWidgetItem(value))
        if entries:
            self.table.selectRow(next((i for i, row in enumerate(entries) if row['id'] == selected), 0))
        self.table.blockSignals(False)
        self.show_details()

    def selection_id(self):
        row = self.table.currentRow()
        return self.entries[row]['id'] if 0 <= row < len(self.entries) else None

    def open_strip_transfer(self):
        from core.strip_transfer import strip_list
        from ui.strip_transfer_dialog import StripTransferDialog

        row = self.table.currentRow()
        if not 0 <= row < len(self.entries):
            QMessageBox.information(self, self.strip_transfer.text(), _('이력에서 검증할 LOT를 선택하세요.'))
            return
        selected = self.entries[row]
        model, lot = selected['model'], selected['lot']
        kind = xml_followup.REPORT_STRIP_JOB
        entry = xml_followup.read_job(selected['id'])
        baseline = json.loads(entry['baseline']) if entry else {}
        if selected['kind'] == kind:
            snapshot = baseline or None
        elif selected['kind'] is None and 'processes' in baseline and isinstance(baseline.get('strips'), list):
            # Older full XML verification jobs kept the exact exported TXT population.
            snapshot = strip_list(model, lot, baseline['strips'])
        else:
            identity = xml_followup.latest_job_id(model, lot, kind)
            report = xml_followup.read_job(identity) if identity else None
            snapshot = json.loads(report['baseline']) if report else None
        self.strip_transfer_dialog = StripTransferDialog(model, lot, snapshot, self)
        self.strip_transfer_dialog.show()

    def open_selected_request(self, kind):
        title = self.download_buttons[kind].text()
        row = self.table.currentRow()
        if not 0 <= row < len(self.entries):
            model, lot = self.model_filter.text().strip(), self.lot_filter.text().strip()
            if kind == xml_followup.CODE_IMAGE_JOB and model and lot:
                from core.rework_scope import load

                scope = xml_followup.image_scope({'rework_scope': load(model, lot)})
                self.open_code_request({'model': model, 'lot': lot}, {'scope': scope})
                return
            QMessageBox.information(self, title, _('이력에서 LOT를 선택하거나 수율 계산 화면에서 이미지를 여세요.'))
            return
        selected = self.entries[row]
        identity = selected['id'] if selected['kind'] == kind else (
            xml_followup.latest_job_id(selected['model'], selected['lot'], kind))
        if not identity and kind == xml_followup.CODE_IMAGE_JOB:
            self.open_image_request(selected['id'], request_kind=kind)
            return
        if not identity and kind == xml_followup.IMAGE_JOB and not selected['kind']:
            identity = selected['id']
        if not identity:
            QMessageBox.information(self, title,
                                    _('수율 계산에서 이 LOT의 데이터를 불러와 계산한 뒤 다운로드 버튼을 누르세요.'))
            return
        self.open_image_request(identity)

    def open_image_request(self, identity, *, request_kind=None):
        from ui.image_range import FollowupImageRequestDialog

        if self.worker and self.worker.isRunning():
            return
        entry = xml_followup.read_job(identity)
        if not entry:
            return
        if not any(row['id'] == identity for row in self.entries):
            self.model_filter.setText(entry['model'])
            self.lot_filter.setText(entry['lot'])
            self.refresh()
        for index, row in enumerate(self.entries):
            if row['id'] == identity:
                self.table.selectRow(index)
                break

        baseline = json.loads(entry['baseline'])
        kind = request_kind or baseline.get('kind')
        title = self.download_buttons.get(kind, self.high_download).text()
        if kind == xml_followup.CODE_IMAGE_JOB:
            self.open_code_request(entry, baseline)
            return
        codes = xml_followup.image_codes(baseline)
        if not codes:
            QMessageBox.information(self, title, _('선택한 유형에 다운로드할 불량 코드가 없습니다.'))
            return
        self.range_dialog = FollowupImageRequestDialog(title, codes, parent=self)
        self.range_dialog.submitted.connect(
            lambda quantities: self.start_download(entry, baseline, quantities, title=title))
        self.range_dialog.show()

    def open_code_request(self, entry, baseline):
        from ui.image_range import CodeImageRequestDialog

        title = self.code_download.text()
        self.range_dialog = CodeImageRequestDialog(title, entry['model'], entry['lot'],
                                                   xml_followup.image_codes(baseline), parent=self)
        self.range_dialog.submitted.connect(
            lambda code, size, face: self.start_download(
                entry, {**baseline, 'raw_image_code': code, 'browse_originals': not code, 'image_face': face},
                {code: size}, title=title))
        self.range_dialog.show()

    def start_download(self, entry, baseline, quantities, *, title=None):
        from workers.ivs_workers import FollowupImageDownloadThread

        directory = QFileDialog.getExistingDirectory(self, _('이미지 저장 폴더'))
        if not directory or (self.worker and self.worker.isRunning()):
            return
        self.download_sources.hide()
        self.download_gallery.hide()
        self.worker = FollowupImageDownloadThread({}, quantities, directory, job=entry, baseline=baseline, title=title)
        self.worker.completed.connect(self.show_download_result)
        self.worker.failed.connect(self.show_download_error)
        self.worker.finished.connect(self.download_finished)
        self.set_download_active(True)
        self.set_download_status(_('이미지 다운로드 중') + ' · ' + entry['lot'])
        start_worker(self, self.worker, stop_button=self.stop_download)

    def set_download_status(self, message):
        self.download_status.setText(message)
        self.download_status.show()

    def set_download_active(self, active):
        for button in self.download_buttons.values():
            button.setEnabled(not active)
        self.stop_download.setEnabled(active)

    def cancel_download(self):
        if self.worker and self.worker.isRunning():
            self.worker.stop()
            self.stop_download.setEnabled(False)
            self.set_download_status(_('이미지 다운로드 중지 중'))

    def download_finished(self):
        self.set_download_active(False)

    def show_download_result(self, saved, cancelled):
        if cancelled:
            title = _('이미지 다운로드가 중지되었습니다.')
        elif saved == self.worker.quantities:
            title = _('다운로드 완료')
        else:
            title = _('일부 이미지 저장') if any(saved.values()) else _('저장한 이미지 없음')
        lines = [f'{title} · {self.worker.job["lot"]}']
        ranked = not self.worker.raw_code and not self.worker.browse_originals
        for code, count in saved.items():
            requested = self.worker.quantities[code]
            label = code or _('FC·BC 원본 이미지')
            line = f"{label} · {_('요청 세트')} {requested} · {_('저장 세트')} {count}"
            report_units = self.worker.report_counts.get(code)
            if report_units is not None:
                line += f" · {_('성적서 불량 Unit')} {report_units:,}"
            if count < requested:
                if ranked:
                    line += f" · {_('성적서 조회 좌표')} {self.worker.report_targets.get(code, 0):,}"
                candidate = _('원본 이미지 후보') if self.worker.browse_originals else _('원본 코드 일치 후보')
                line += (f" · {candidate} {self.worker.checked[code]}"
                         f" · {_('조명 부족 또는 읽기 실패')} {self.worker.unavailable[code]}")
            lines.append(line)
            bc = (f"{label} · {_('BC 후보 세트')} {self.worker.bc_checked.get(code, 0):,}"
                  f" · {_('BC 저장 세트')} {self.worker.bc_saved.get(code, 0):,}")
            if ranked:
                bc += f" · {_('성적서 좌표 일치 저장 세트')} {self.worker.report_matched.get(code, 0):,}"
            lines.append(bc)
            if count < requested and (processes := self.worker.process_counts.get(code)):
                breakdown = ' · '.join(f'{process} {units:,}' for process, units in processes.items())
                lines.append(f"{code} · {_('성적서 공정별 불량 Unit')} · {breakdown}")
        if not self.worker.browse_originals:
            lines.append(f"{_('조회한 XML')} {len(self.worker.xml_checked):,} · "
                         f"{_('BC XML 발견')} {len(self.worker.bc_xml_found):,} · "
                         f"{_('BC XML 조회')} {len(self.worker.bc_xml_checked):,} · "
                         f"{_('XML 읽기 또는 파싱 실패')} {len(self.worker.xml_failed):,}")
        excluded = self.worker.bc_xml_found - self.worker.bc_xml_eligible
        if excluded:
            lines.append(f"{_('조회 범위에서 제외된 BC XML')} {len(excluded):,}")
        if self.worker.bc_missing_barcode:
            lines.append(f"{_('BC 바코드 미확인')} {len(self.worker.bc_missing_barcode):,}")
        scope = self.worker.baseline.get('scope', {})
        if scope.get('enabled') and scope.get('date'):
            lines.append(f"{_('XML 재작업 기준일')} {scope['date']}")
        self.show_source_status(lines)

    def show_download_error(self, message):
        self.show_source_status([_('다운로드 실패') + ' · ' + message.splitlines()[-1]])

    def show_source_status(self, lines):
        has_images = bool(self.worker.source_rows)
        self.download_sources.setText(_('원본 이미지 경로 보기') if self.worker.browse_originals else _('원본 XML 경로 보기'))
        self.download_sources.setVisible(has_images)
        self.download_gallery.setVisible(has_images)
        if self.worker.source_index:
            label = _('원본 이미지 경로 목록') if self.worker.browse_originals else _('원본 XML 경로 목록')
            lines.append(label + ' · ' + self.worker.source_index.name)
        self.set_download_status('\n'.join(lines))

    def show_saved_images(self):
        from ui.image_range import SavedImageSetsDialog

        self.gallery_dialog = SavedImageSetsDialog(self.worker.directory, self.worker.source_rows, self)
        self.gallery_dialog.show()

    def show_download_sources(self):
        rows = self.worker.source_rows
        self.source_dialog = dialog = QDialog(self)
        dialog.setWindowTitle(self.download_sources.text())
        layout = QVBoxLayout(dialog)
        index = self.worker.source_index
        if index:
            layout.addWidget(QLabel(index.name))
        if len(rows) > 50:
            layout.addWidget(QLabel(_('처음 50개 파일을 표시합니다. 전체 경로는 CSV에 저장됩니다.')))
        paths = QTextEdit()
        paths.setReadOnly(True)
        paths.setProperty('dmt_literal_text', True)
        paths.setPlainText('\n\n'.join(
            f"{row['output_file']}\n{row['nas_host']} · {row['source_xml'] or row['original_image']}\n"
            f"ivs_1={row['ivs_1']} · {row['xml_element']} · {row['strip_id']} · "
            f"unit_idx={row['unit_idx']} · def_side={row['def_side']} · img_merge_idx={row['img_merge_idx']}"
            for row in rows[:50]))
        layout.addWidget(paths)
        close = QPushButton(_('닫기'))
        close.clicked.connect(dialog.reject)
        layout.addWidget(close)
        dialog.resize(850, 450)
        dialog.show()

    def show_details(self):
        identity = self.selection_id()
        entry = xml_followup.read_job(identity) if identity else None
        if not entry:
            self.detail.clear()
            return
        details = json.loads(entry['details'])
        baseline = json.loads(entry['baseline'])
        kind = baseline.get('kind')
        image_job = kind in xml_followup.IMAGE_JOB_KINDS
        codes = xml_followup.image_codes(baseline)
        targets = xml_followup.image_target_strips(baseline, codes)
        status = xml_followup.image_history_status(entry['status'], baseline, details, entry['xml'])
        label = _(STATUS[status])
        self.table.item(self.table.currentRow(), 4).setText(label)
        strip_count = baseline.get('strip_count', len(baseline.get('strips', [])))
        lines = [label,
                 _('성적서 집계 Strip / Unit') + f": {strip_count} / {baseline.get('total_units', 0)}"]
        if kind == xml_followup.REPORT_STRIP_JOB:
            lines.append(baseline['report_file'])
        if baseline.get('raw_image_code') == xml_followup.EN00:
            lines.append(_('선택한 LOT의 원본 검사 XML에서 EN00을 조회합니다.'))
        elif kind == xml_followup.CODE_IMAGE_JOB:
            lines.append(_('목록에서 선택하거나 원본 XML의 불량 코드를 직접 입력하세요.'))
        elif image_job:
            lines.append(_('이미지 대상 Strip') + f": {len(targets)}")
        if kind == xml_followup.TOP_IMAGE_JOB:
            lines.append(_('TOP 3 불량 Unit 수') + ': ' + ', '.join(
                f'{code}: {count:,}' for code, count in baseline['ranking'] if followup_code(code)))
        groups = [('xml_only', 'XML에만 있는 Strip'), ('txt_only', 'TXT에만 있는 Strip'),
                  ('older_txt', '최신 XML보다 오래된 공정 TXT'), ('xml_only_coords', 'XML에만 기록된 불량 좌표')]
        for key, label in groups:
            if key in details:
                found = details[key]
                lines.append(_(label) + f': {len(found)}')
                lines.extend(found)
        unmatched = [strip for strip in details.get('image_unmatched_strips', []) if strip in targets]
        if unmatched:
            lines.append(_('이전 조회에서 후보를 찾지 못한 대상 Strip') + f': {len(unmatched)}')
            lines.extend(unmatched)
        if targets and details.get('image_unidentified_folders'):
            lines.append(_('바코드를 확인하지 못한 폴더') + f": {details['image_unidentified_folders']}")
        counts = {code: count for code, count in details.get('image_counts', {}).items() if code in codes}
        if counts:
            lines.append(_(CANDIDATE_LABELS.get(kind, '3% 이상 불량 이미지 후보')) + ': ' +
                         ', '.join(f'{code}: {count}' for code, count in counts.items()))
            if status == 'images_ready':
                lines.append(_('저장된 후보는 다운로드할 때 원본 XML 코드로 확인합니다.'))
        if details.get('error'):
            lines.append(details['error'])
        self.detail.setPlainText('\n'.join(lines))
