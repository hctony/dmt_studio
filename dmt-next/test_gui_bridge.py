import os
import sys
import json
import tempfile
import unittest
import time
from contextlib import closing
from unittest.mock import patch
from pathlib import Path

os.environ['QT_QPA_PLATFORM']='offscreen'
_settings=tempfile.TemporaryDirectory()
os.environ['DMT_DATA_DIR']=_settings.name
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from PySide6 import QtWidgets as W, QtCore as C
C.QSettings.setDefaultFormat(C.QSettings.IniFormat)
C.QSettings.setPath(C.QSettings.IniFormat,C.QSettings.UserScope,_settings.name)
from gui_bridge import Controller


class GuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.app=W.QApplication.instance() or W.QApplication([])
    def setUp(self):
        self.events=[];self.c=Controller(self.app,self.events.append)
        self.answers={};self.dialogs=[]
        def ask(kind,data):
            self.dialogs.append((kind,data))
            answer=self.answers.get(kind)
            if callable(answer):return answer(data)
            return answer if answer is not None else W.QMessageBox.Ok.value if kind=='message' else ''
        self.c.ask=ask
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
    def tearDown(self): self.c.timer.stop();self.c.window.close();self.c.window.deleteLater();self.app.processEvents();self.temp.cleanup()
    def tab(self,i):
        tabs=self.c.window.centralWidget();tabs.setCurrentIndex(i);self.app.processEvents();return tabs.widget(i)
    def action(self,w,kind,value=None,**extra):
        self.c.handle({'id':99,'method':'gui.action','args':dict(id=self.c.register(w),action=kind,value=value,**extra)})
        errors=[e for e in self.events if e.get('id')==99 and 'error' in e]
        self.assertFalse(errors,errors)
    def fixture(self):
        txt=self.root/'gather.txt';txt.write_text('1,RX1234-,RX1234-01\nRX1234-,RX1234-01,1,1,T,SM03\nRX1234-,RX1234-01,EOS\n',encoding='utf-8')
        ids=self.root/'strip.json';ids.write_text(json.dumps({'lot_id':'RX1234-','strip_ids':['RX1234-01']}))
        return txt,ids
    def test_all_eleven_tabs_serialize_original_controls(self):
        def walk(w):
            if not w:return []
            return [w]+sum([walk(c) for c in w.get('children',[])],[])+walk(w.get('content'))
        total=0
        for i in range(12):
            self.tab(i);s=self.c.snapshot();nodes=walk(s['root']['content'])
            self.assertTrue(any(w['type']=='button' for w in nodes),i)
            total+=sum(w['type']=='button' for w in nodes)
            self.assertEqual(s['root']['index'],i)
        self.assertGreater(total,45)

    def test_background_image_download_leaves_other_tabs_usable_and_cancels(self):
        from threading import Event
        from types import SimpleNamespace

        from core import xml_followup
        from core.cancellation import check_cancelled

        entered, released = Event(), Event()
        ssh = SimpleNamespace(close=released.set)
        sftp = SimpleNamespace(close=lambda: None)

        def connect(*, on_client):
            on_client(ssh)
            return ssh, sftp

        def lookup(sftp, model, lot, baseline, remaining, should_stop, progress, **options):
            entered.set()
            released.wait(5)
            check_cancelled(should_stop)
            return ()

        summary = {'lot_id': 'RX-IMAGES-', 'units_per_strip': 4, 'total_units': 4, 'xml_followup_inputs': {'IVS': {}},
                   'xml_followup_evidence': {'RX-IMAGES-01': {'width': 2}}, 'report_trace': {
                       'selected_strip_ids': ['RX-IMAGES-01'],
                       'groups': [{'strip_id': 'RX-IMAGES-01', 'code': 'SM03', 'coords': [[1, 1]]}]}}
        with patch.dict(os.environ, {'DMT_CACHE_DIR': str(self.root / 'cache')}), patch(
                'workers.ivs_workers.connect', side_effect=connect), patch(
                'core.xml_image_lookup.iter_image_samples', side_effect=lookup):
            history = self.tab(11)
            identity = xml_followup.enqueue('MODEL', summary, ['SM03 25.0%'])
            history.refresh()
            self.assertFalse(entered.is_set())
            self.action(history.high_download, 'click')
            self.assertFalse(entered.is_set())
            self.answers['directory'] = str(self.root / 'images')
            dialog = history.range_dialog
            submit = next(button for button in dialog.findChildren(W.QPushButton) if button.text() == '다운로드')
            self.action(dialog.quantities['SM03'], 'input', '1')
            self.action(submit, 'click')
            try:
                self.assertTrue(entered.wait(2))
                self.assertFalse(self.c.snapshot()['busy'])
                task = self.c.task_progress()[0]
                self.assertEqual(task['stage'], '3% 이상 불량 이미지 다운로드')
                self.action(self.c.window.centralWidget(), 'tab', 6)
                self.action(self.tab(6).model_in, 'input', 'OTHER-MODEL')
                self.assertEqual(self.tab(6).model_in.text(), 'OTHER-MODEL')
                self.assertFalse(history.stop_download.isVisible())
                result = self.c.stop_task(task['stopTask'])
                self.assertEqual(result, {'applied': True, 'background': True})
                self.assertTrue(history.worker.wait(3000))
                self.assertFalse(self.c.stop_task(task['stopTask'])['applied'])
                self.assertEqual(xml_followup.read_job(identity)['status'], 'pending_images')
                self.assertFalse(self.c.busy())
            finally:
                history.stop_background()
                released.set()
                history.worker.wait(5000)

    def test_top_images_backfills_only_selected_lot_and_registers_new_low_rate_report(self):
        from core import xml_followup, yield_handoff
        from openpyxl import Workbook

        with patch.object(yield_handoff, 'DATA_DIR', self.root), patch.dict(os.environ, {
                'DMT_CACHE_DIR': str(self.root / 'cache')}):
            bbt_folder = self.root / 'MODEL&0075'
            bbt_folder.mkdir()
            for lot in ('OLDER-', 'NEWEST-'):
                strip = lot + '01'
                ski = self.root / f'{lot}.ski'
                ski.write_text(f'{strip},1,1\n')
                gather = f'1,{lot},{strip}\n{lot},{strip},1,1,T,SM03\n{lot},{strip},EOS\n{lot},EOL\n'
                self.assertTrue(yield_handoff.remember('MODEL', lot, kind='VRS', output=gather, config={
                    'x_count': 22, 'y_count': 4, 'allowance': 18, 'ski_path': str(ski),
                    'skipdata_path': str(bbt_folder)}))

            tab = self.tab(6)
            self.assertTrue(tab.btn_download_top_images.isVisible())
            self.assertTrue(tab.btn_download_high_images.isVisible())
            self.assertTrue(tab.btn_download_code_images.isVisible())
            history = self.tab(11)
            self.assertTrue(history.top_download.isVisible())
            self.assertTrue(history.high_download.isVisible())
            self.tab(6)
            self.answers['item'] = 'MODEL / OLDER-'
            self.action(tab.btn_previous_lot, 'click')
            self.assertIn('OLDER-', tab.handoff_status.text())
            self.action(tab.btn_calc, 'click')
            self.assertEqual(tab.summary['lot_id'], 'OLDER-')
            self.assertEqual(xml_followup.list_jobs(), [])
            self.action(tab.btn_top_images, 'click')
            self.assertEqual([row['lot'] for row in xml_followup.list_jobs()], ['OLDER-'])

            self.action(tab.btn_workflow_inputs, 'click')
            self.action(tab.btn_calc, 'click')
            self.assertEqual(tab.summary['lot_id'], 'NEWEST-')
            report = self.root / 'newest.xlsx'
            self.answers['save'] = str(report)
            self.action(tab.btn_export_excel, 'click')
            self.assertTrue(report.exists(), self.dialogs)
            self.assertIn('MODEL#0075.xlsx', [dialog['path'] for kind, dialog in self.dialogs if kind == 'save'])
            entries = xml_followup.list_jobs()
            self.assertCountEqual([(row['lot'], row['kind']) for row in entries], [
                ('NEWEST-', xml_followup.REPORT_STRIP_JOB),
                ('NEWEST-', xml_followup.TOP_IMAGE_JOB), ('NEWEST-', xml_followup.CODE_IMAGE_JOB),
                ('OLDER-', xml_followup.TOP_IMAGE_JOB)])
            self.assertIsNone(xml_followup.claim())
            identity = next(row['id'] for row in entries if row['lot'] == 'NEWEST-' and row['kind'] == xml_followup.TOP_IMAGE_JOB)
            self.action(tab.btn_download_top_images, 'click')
            self.assertIs(self.c.window.centralWidget().currentWidget(), history)
            self.assertEqual(history.selection_id(), identity)
            self.assertTrue(history.top_download.isVisible())
            self.assertTrue(history.high_download.isVisible())
            self.assertIsNone(history.worker)
            dialog = history.range_dialog
            self.assertEqual(dialog.windowTitle(), 'TOP 3 불량 이미지 다운로드')
            self.assertEqual(dialog.quantities['SM03'].text(), '10')
            submit = next(button for button in dialog.findChildren(W.QPushButton) if button.text() == '다운로드')
            with patch.object(history, 'start_download') as save:
                self.action(dialog.quantities['SM03'], 'input', '-1')
                self.action(submit, 'click')
                save.assert_not_called()
                self.action(dialog.quantities['SM03'], 'input', '1')
                self.action(submit, 'click')
                self.assertEqual(save.call_args.args[2:], ({'SM03': 1},))
            old = json.loads(xml_followup.read_job(identity)['baseline'])
            old.update(kind=xml_followup.IMAGE_JOB, high=['OT06', 'SM03'])
            high_id = xml_followup.store_job('MODEL', 'NEWEST-', old, 'pending_images')
            history.refresh()
            self.action(history.high_download, 'click')
            self.assertEqual(history.selection_id(), high_id)
            self.assertEqual(history.range_dialog.windowTitle(), '3% 이상 불량 이미지 다운로드')
            self.assertEqual(list(history.range_dialog.quantities), ['SM03'])
            history.range_dialog.reject()
            self.tab(6)
            self.action(tab.btn_download_code_images, 'click')
            dialog = history.range_dialog
            self.assertEqual(dialog.windowTitle(), '불량 코드 선택 다운로드')
            self.assertEqual([dialog.code.itemText(i) for i in range(dialog.code.count())], ['SM03'])
            dialog.reject()

            self.action(history.strip_transfer, 'click')
            transfer = history.strip_transfer_dialog
            self.assertEqual(transfer.snapshot['strip_ids'], ['NEWEST-01'])
            self.assertEqual(transfer.snapshot['report_file'], report.name)
            self.assertIn('성적서 Strip ID 1', transfer.report_status.text())
            self.assertIn(transfer.windowTitle(), [dialog.windowTitle() for dialog in self.c.open_dialogs()])

            workbook = self.root / 'transfer.xlsx'
            with closing(Workbook()) as book:
                book.active.append(['NEWEST-01', None, None, '2026-12-01 15:00'])
                complete = book.create_sheet('Updated')
                complete.append(['NEWEST-01', None, None, '2026-12-01 15:00', '2026-12-01 15:05'])
                book.save(workbook)
            self.answers['file'] = str(workbook)
            self.action(transfer.open_workbook, 'click')
            self.assertTrue(transfer.worker.wait(5000))
            self.app.processEvents()
            self.assertIn('D·E 중 공백 있음 1', transfer.result_status.text())
            self.assertEqual(transfer.table.item(0, 0).text(), 'NEWEST-01')
            self.assertEqual(transfer.table.item(0, 1).text(), 'E열 공백')
            self.action(transfer.sheet, 'select', 1)
            self.assertTrue(transfer.worker.wait(5000))
            self.app.processEvents()
            self.assertIn('D·E 시간 확인 1', transfer.result_status.text())
            self.assertEqual(transfer.table.rowCount(), 0)
            transfer.reject()

    def test_strip_transfer_extracts_old_exact_history_and_can_load_a_yield_result(self):
        from core import xml_followup

        with patch.dict(os.environ, {'DMT_CACHE_DIR': str(self.root / 'cache')}):
            history = self.tab(11)
            legacy = xml_followup.store_job('MODEL', 'OLD-', {
                'strips': ['OLD-01', 'OLD-02'], 'processes': {'IVS': {}}, 'total_units': 176,
            }, 'verified')
            history.refresh()
            row = next(i for i, entry in enumerate(history.entries) if entry['id'] == legacy)
            self.action(history.table, 'table', row=row)
            self.action(history.strip_transfer, 'click')
            self.assertEqual(history.strip_transfer_dialog.snapshot['strip_ids'], ['OLD-01', 'OLD-02'])
            history.strip_transfer_dialog.reject()

            image = xml_followup.store_job('MODEL', 'TEST-', {'kind': xml_followup.TOP_IMAGE_JOB, 'ranking': []},
                                           'pending_images')
            history.refresh()
            row = next(i for i, entry in enumerate(history.entries) if entry['id'] == image)
            self.action(history.table, 'table', row=row)
            self.action(history.strip_transfer, 'click')
            transfer = history.strip_transfer_dialog
            self.assertFalse(transfer.open_workbook.isEnabled())
            summary = self.root / 'old-yield.json'
            payload = {'schema': 'dmt-studio-yield-summary-v1', 'summary': {
                'lot_id': 'TEST-', 'total_strips': 3,
                'report_trace': {'selected_strip_ids': ['TEST-01', 'TEST-02', 'TEST-05']}}}
            summary.write_text(json.dumps(payload), encoding='utf-8')
            self.answers['file'] = str(summary)
            self.action(transfer.load_json, 'click')
            self.assertTrue(transfer.open_workbook.isEnabled())
            output = self.root / 'strip-id.json'
            self.answers['save'] = str(output)
            self.action(transfer.save_json, 'click')
            self.assertEqual(json.loads(output.read_text(encoding='utf-8'))['strip_ids'],
                             ['TEST-01', 'TEST-02', 'TEST-05'])

            workbook = Path(__file__).with_name('fixtures') / 'strip-transfer.xls'
            self.answers['file'] = str(workbook)
            self.action(transfer.open_workbook, 'click')
            picker = next(data for kind, data in reversed(self.dialogs) if kind == 'file')
            self.assertEqual(picker['filter'], 'Excel (*.xlsx *.xls)')
            self.assertTrue(transfer.worker.wait(5000))
            self.app.processEvents()
            self.assertIn('D·E 시간 확인 1', transfer.result_status.text())
            self.assertEqual([transfer.table.item(i, 1).text() for i in range(transfer.table.rowCount())],
                             ['E열 공백', 'A열에서 찾을 수 없음'])
            transfer.reject()

    def test_prior_top_lookup_translation_error_becomes_retryable(self):
        from core import xml_followup

        baseline = {
            'kind': xml_followup.TOP_IMAGE_JOB, 'strip_count': 20, 'total_units': 1600,
            'scope': {}, 'ranking': [['OT06', 40], ['SM03', 12], ['EN02', 8]],
            'high': ['OT06', 'SM03', 'EN02'],
            'image_assignments': {'TEST-01': [[1, 1, 'OT06'], [2, 1, 'SM03'], [3, 1, 'EN02']]},
            'evidence': {'TEST-01': {'width': 20}},
        }
        with patch.dict(os.environ, {'DMT_CACHE_DIR': str(self.root / 'cache')}), patch(
                'workers.ivs_workers.connect') as connect:
            unrelated = xml_followup.store_job('MODEL', 'OTHER-', baseline, 'images_failed')
            xml_followup.finish(unrelated, 'images_failed', {'error': 'NAS authentication failed'})
            failed = xml_followup.store_job('MODEL', 'TEST-', baseline, 'images_failed')
            xml_followup.finish(failed, 'images_failed', {
                'error': "cannot access local variable '_' where it is not associated with a value",
            })
            history = self.tab(11)
            history.server = True
            history.recovered = False
            history.tick()
            history.table.selectRow(next(i for i, row in enumerate(history.entries) if row['id'] == failed))
            detail = history.detail.toPlainText()
            self.assertIn('다운로드 요청 가능', detail)
            self.assertIn('SM03: 12, EN02: 8', detail)
            self.assertNotIn('OT06', detail)
            self.assertNotIn('cannot access', detail)
            self.assertEqual(xml_followup.read_job(unrelated)['status'], 'images_failed')
            self.assertIsNone(xml_followup.claim())
            self.action(history.top_download, 'click')
            self.assertEqual(list(history.range_dialog.quantities), ['SM03', 'EN02'])
            connect.assert_not_called()
            history.range_dialog.reject()

    def test_code_selection_accepts_codes_outside_an_old_history(self):
        from core import xml_followup

        baseline = {'kind': xml_followup.IMAGE_JOB, 'strip_count': 20, 'total_units': 1600,
                    'scope': {}, 'high': ['OT06'], 'image_assignments': {'TEST-01': [[1, 1, 'OT06']]},
                    'evidence': {'TEST-01': {'width': 20}}}
        details = {'image_counts': {'OT06': 3}, 'image_unmatched_strips': ['TEST-01']}
        payload = {'schema': 'dmt-studio-ivs-v1', 'records': []}
        with patch.dict(os.environ, {'DMT_CACHE_DIR': str(self.root / 'cache')}), patch(
                'workers.ivs_workers.connect') as connect:
            identity = xml_followup.store_job('MODEL', 'TEST-', baseline, 'images_ready')
            xml_followup.finish(identity, 'images_ready', details, payload)
            history = self.tab(11)
            history.server = True
            history.recovered = False
            history.tick()
            detail = history.detail.toPlainText()
            self.assertIn('3% 이상 대상 없음', detail)
            self.assertIn('이미지 대상 Strip: 0', detail)
            self.assertNotIn('이미지 후보 준비 완료', detail)
            self.assertNotIn('저장된 이미지 후보 있음', detail)
            self.assertNotIn('후보를 찾지 못한', detail)
            self.assertNotIn('TEST-01', detail)
            row = xml_followup.read_job(identity, include_xml=True)
            self.assertEqual(row['status'], 'images_skipped')
            self.assertEqual(json.loads(row['details']), details)
            self.assertEqual(json.loads(row['xml']), payload)
            self.action(history.code_download, 'click')
            dialog = history.range_dialog
            self.assertEqual(dialog.windowTitle(), '불량 코드 선택 다운로드')
            self.assertTrue(dialog.code.isEditable())
            submit = next(button for button in dialog.findChildren(W.QPushButton) if button.text() == '다운로드')
            with patch.object(history, 'start_download') as start:
                self.action(dialog.code, 'edit-select', '../CP08')
                self.action(submit, 'click')
                start.assert_not_called()
                self.action(dialog.code, 'edit-select', 'cp08')
                self.action(dialog.quantity, 'input', '3')
                self.action(submit, 'click')
                job, request, amounts = start.call_args.args
                self.assertEqual(job['id'], identity)
                self.assertEqual(request['raw_image_code'], 'CP08')
                self.assertEqual(amounts, {'CP08': 3})
                self.assertFalse(request['browse_originals'])
                self.action(history.code_download, 'click')
                originals = history.range_dialog
                self.action(originals.originals, 'check', True)
                self.action(originals.face, 'select', 1)
                self.action(originals.quantity, 'input', '2')
                submit = next(button for button in originals.findChildren(W.QPushButton) if button.text() == '다운로드')
                self.action(submit, 'click')
                _, request, amounts = start.call_args.args
                self.assertTrue(request['browse_originals'])
                self.assertEqual(request['image_face'], 'BC')
                self.assertEqual(amounts, {'': 2})
            connect.assert_not_called()

    def test_original_image_request_opens_without_a_report_or_history(self):
        with patch.dict(os.environ, {'DMT_CACHE_DIR': str(self.root / 'cache')}):
            history = self.tab(11)
            self.action(history.model_filter, 'input', 'MODEL')
            self.action(history.lot_filter, 'input', 'NEW-LOT-')
            self.assertEqual(history.entries, [])
            self.action(history.code_download, 'click')
            dialog = history.range_dialog
            self.action(dialog.originals, 'check', True)
            submit = next(button for button in dialog.findChildren(W.QPushButton) if button.text() == '다운로드')
            with patch.object(history, 'start_download') as start:
                self.action(submit, 'click')
            self.action(history.model_filter, 'input', '')
            self.action(history.lot_filter, 'input', '')
            entry, plan, amounts = start.call_args.args
            self.assertEqual(entry, {'model': 'MODEL', 'lot': 'NEW-LOT-'})
            self.assertTrue(plan['browse_originals'])
            self.assertEqual(amounts, {'': 10})

    def test_partial_image_result_labels_requested_and_saved_sets_separately(self):
        from types import SimpleNamespace

        history = self.tab(11)
        history.worker = SimpleNamespace(job={'lot': 'TEST-'}, quantities={'EN02': 22},
                                         checked={'EN02': 1}, unavailable={'EN02': 0},
                                         raw_code='', browse_originals=False,
                                         report_counts={'EN02': 413}, report_targets={'EN02': 390},
                                         process_counts={'EN02': {'FVI': 400, 'IVS': 13}},
                                         xml_checked={'/a.xml', '/b.xml'}, xml_failed={'/b.xml'}, baseline={},
                                         bc_xml_found={'/b.xml','/c.xml'}, bc_xml_eligible={'/b.xml'},
                                         bc_xml_checked={'/b.xml'}, bc_missing_barcode=set(),
                                         bc_checked={'EN02': 1}, bc_saved={'EN02': 1}, report_matched={},
                                         source_rows=[{'output_file': 'EN02/U13.png', 'nas_host': 'nas',
                                                       'source_xml': '/data/AFVI2/M/TEST-/4/0269/sample_ivs.xml',
                                                       'ivs_1': 'EN02', 'xml_element': 'P7', 'strip_id': 'TEST-0509',
                                                       'unit_idx': '13', 'def_side': 'F', 'img_merge_idx': '1'}],
                                         source_index=Path('DMT-image-sources-111.csv'))
        history.show_download_result({'EN02': 1}, cancelled=False)
        status = history.download_status.text()
        self.assertIn('일부 이미지 저장 · TEST-', status)
        self.assertIn('EN02 · 요청 세트 22 · 저장 세트 1 · 성적서 불량 Unit 413', status)
        self.assertIn('성적서 조회 좌표 390 · 원본 코드 일치 후보 1 · 조명 부족 또는 읽기 실패 0', status)
        self.assertIn('성적서 공정별 불량 Unit · FVI 400 · IVS 13', status)
        self.assertIn('BC 후보 세트 1 · BC 저장 세트 1 · 성적서 좌표 일치 저장 세트 0', status)
        self.assertIn('조회한 XML 2 · BC XML 발견 2 · BC XML 조회 1 · XML 읽기 또는 파싱 실패 1', status)
        self.assertIn('조회 범위에서 제외된 BC XML 1', status)
        self.assertIn('DMT-image-sources-111.csv', status)
        self.action(history.download_sources, 'click')
        self.assertIn('/data/AFVI2/M/TEST-/4/0269/sample_ivs.xml', history.source_dialog.findChild(W.QTextEdit).toPlainText())
        history.source_dialog.reject()

    def test_saved_image_gallery_shows_three_files_and_moves_between_sets(self):
        from types import SimpleNamespace
        from PySide6.QtGui import QColor, QImage

        history = self.tab(11)
        rows = []
        for index, side in enumerate(('BC', 'FC')):
            for light, color in enumerate(('red', 'green', 'blue')):
                file = self.root / f'{side}-{light}.bmp'
                image = QImage(64, 64, QImage.Format_RGB32)
                image.fill(QColor(color))
                self.assertTrue(image.save(str(file)))
                rows.append({'image_set': side, 'output_file': file.name, 'light': light, 'face': side,
                             'strip_id': 'TEST-01', 'strip_folder': '0269', 'unit_idx': str(index),
                             'img_merge_idx': '1', 'machine': 'AFVI2', 'trial': '4', 'ivs_1': ''})
        history.worker = SimpleNamespace(directory=self.root, source_rows=rows)
        history.download_gallery.show()
        self.action(history.download_gallery, 'click')
        gallery = history.gallery_dialog
        self.assertIn('1 / 2 · TEST-01 · U0 · BC', gallery.caption.text())
        self.assertEqual([self.c.widget(photo)['type'] for photo in gallery.photos], ['image'] * 3)
        self.action(gallery.next, 'click')
        self.assertIn('2 / 2 · TEST-01 · U1 · FC', gallery.caption.text())
        self.assertFalse(gallery.next.isEnabled())
        self.action(gallery.previous, 'click')
        self.assertEqual(gallery.index, 0)
        gallery.reject()

    def test_stale_disabled_and_reentrant_clicks_refresh_without_running_twice(self):
        tab = self.tab(6)
        button = tab.btn_its_coordinates
        control_id = self.c.register(button)
        clicks = []
        button.clicked.disconnect(tab.show_its_coordinates)
        def send(request_id):
            self.c.handle({'id':request_id, 'method':'gui.action', 'args':{'id':control_id,'action':'click'}})
        def clicked():
            clicks.append(True)
            send(702)
        button.clicked.connect(clicked)
        with patch.object(self.c.workflow.history,'record') as record:
            button.setEnabled(False)
            send(700)
            button.setEnabled(True)
            send(701)
            self.tab(0)
            send(703)
        replies = {event['id']:event.get('result') for event in self.events if event.get('id') in range(700,704)}
        self.assertEqual(replies,{700:{'applied':False,'reason':'control-disabled'},701:True,
                                  702:{'applied':False,'reason':'control-running'},703:{'applied':False,'reason':'control-stale'}})
        self.assertEqual(clicks,[True])
        self.assertEqual([call.kwargs['reason'] for call in record.call_args_list if call.args[0]=='gui_action_skipped'],
                         ['control-disabled','control-running','control-stale'])
    def test_operator_history_tab_search_selection_and_original_download(self):
        import hashlib
        from core.inspection_history import record_file
        with patch.dict(os.environ,{'DMT_CACHE_DIR':str(self.root/'cache')}):
            txt,ids=self.fixture();body=txt.read_bytes()
            record_file(dict(object=str(txt),path=str(self.root/'M_RX1234-_admin_2026-11-18 132845.txt'),
                sha256=hashlib.sha256(body).hexdigest(),size=len(body),mtime_ns=txt.stat().st_mtime_ns),'RX1234-','VRS')
            tab=self.tab(10);self.action(tab.strip_in,'input','RX1234-01')
            self.action(tab.btn_search,'click')
            self.assertEqual(tab.table.rowCount(),1);self.assertIn('SM03',tab.detail.toPlainText())
            self.assertEqual(tab.table.item(0,3).text(),'admin')
            self.assertTrue(self.c.widget(tab.table)['literalCells'])
            self.assertTrue(self.c.widget(tab.detail)['literal'])
            output=self.root/'download.txt';self.answers['save']=str(output)
            self.action(tab.btn_export,'click');self.assertEqual(output.read_bytes(),body)

    def test_mismatch_dialog_requires_confirmation_to_publish_all_strips_as_one_vrs_file(self):
        txt, _ids = self.fixture()
        txt.write_text(txt.read_text()+'1,RX1234-,RX1234-02\nRX1234-,RX1234-02,3,1,B,EN02\nRX1234-,RX1234-02,EOS\n')
        ski = self.root / 'final.ski'
        ski.write_text('RX1234-01,2,1\nRX1234-02,2,1\n')
        backup = self.root / 'BDM_KINSUS' / 'BDM_Backup'
        backup.mkdir(parents=True)
        tab = self.tab(6)
        tab.model_in.setText('MODEL-1')
        for name in ('txt_in', 'fvi_txt_in', 'ivs_txt_in', 'ivs_json_in', 'strip_json_in', 'skipdata_in'):
            getattr(tab, name).clear()
        tab.vrs_txt_in.setText(str(txt))
        tab.ski_in.setText(str(ski))
        tab.units_per_strip_in.setText('4')
        tab.xout_limit_in.setText('3')
        tab.chk_excel_vrs.setChecked(True)
        with patch.dict(os.environ, {'DMT_CACHE_DIR':str(self.root/'cache')}):
            self.action(tab.btn_calc, 'click')
        self.action(tab.btn_its_coordinates, 'click')
        dialog = tab.its_coordinates_dialog
        self.assertTrue(dialog.export_mismatches.isEnabled())
        def wait():
            end = time.monotonic()+5
            while dialog.transfer_pending and time.monotonic()<end:
                self.app.processEvents()
                time.sleep(.01)
            self.assertFalse(dialog.transfer_pending)
        with patch('core.vrs_mismatch_export.configured_roots',return_value={'VRS':[backup]}):
            self.answers['message'] = W.QMessageBox.No.value
            self.action(dialog.export_mismatches, 'click')
            wait()
            self.assertEqual(list(backup.parent.glob('*.txt')),[])
            self.answers['message'] = W.QMessageBox.Yes.value
            self.action(dialog.export_mismatches, 'click')
            wait()
        path, = backup.parent.glob('*.txt')
        self.assertIn('_999_', path.name)
        raw = path.read_bytes()
        self.assertIn(b'RX1234-,RX1234-01,1,1,T,SM03',raw)
        self.assertIn(b'RX1234-,RX1234-02,3,1,B,EN02',raw)
        self.assertTrue(raw.endswith(b'RX1234-,EOL\r\n'))
        self.assertEqual(tab.summary['vrs_correction_output'],str(path))
        self.assertFalse(dialog.export_mismatches.isEnabled())
        self.action(dialog, 'reject')

    def test_yield_original_calculation_and_excel_export(self):
        txt,ids=self.fixture();tab=self.tab(6)
        for field in ('vrs_txt_in','fvi_txt_in','ivs_txt_in','ivs_json_in','skipdata_in','ski_in'):getattr(tab,field).clear()
        tab.txt_in.setText(str(txt));tab.strip_json_in.setText(str(ids));tab.units_per_strip_in.setText('4');tab.xout_limit_in.setText('3')
        self.action(tab.btn_calc,'click')
        self.assertEqual(tab.summary['total_units'],4)
        self.assertEqual(tab.summary['good_units'],3)
        target=self.root/'report.xlsx';self.answers['save']=str(target);self.answers['file']=''
        self.action(tab.btn_export_excel,'click')
        self.assertTrue(target.is_file(),self.dialogs)
        from openpyxl import load_workbook
        self.assertTrue(load_workbook(target).sheetnames)

    def test_yield_reports_strip_id_errors_from_the_selected_process_txt(self):
        from core.gather_txt import STRIP_ID_WARNING

        txt, _ids = self.fixture()
        txt.write_bytes(txt.read_bytes() + b'0,RX1234-,RX1234-002\nRX1234-,RX1234-002,EOS\n0,RX1234-,\nRX1234-,,EOS\n')
        ski = self.root / 'final.ski'
        ski.write_text('RX1234-01,1,1\n')
        tab = self.tab(6)
        for field in ('txt_in', 'vrs_txt_in', 'ivs_txt_in', 'ivs_json_in', 'strip_json_in', 'skipdata_in'):
            getattr(tab, field).clear()
        tab.model_in.setText('MODEL')
        tab.chk_excel_fvi.setChecked(True)
        tab.fvi_txt_in.setText(str(txt))
        tab.ski_in.setText(str(ski))
        tab.units_per_strip_in.setText('4')
        tab.xout_limit_in.setText('3')
        self.action(tab.btn_calc, 'click')
        alert, = [data for kind, data in self.dialogs if kind == 'message' and data['title'] == STRIP_ID_WARNING]
        self.assertIn(str(txt), alert['text'])
        self.assertIn('FVI', alert['text'])
        self.assertIn('Strip ID 공백 2 · L6, L7', alert['text'])
        self.assertIn('Strip ID 자릿수 불일치', alert['text'])
        self.assertIn('RX1234-002 (L4)', alert['text'])
        self.assertIn(str(txt), tab.result.toPlainText())

    def test_yield_calculates_fvi_only_and_ignores_disabled_vrs_input(self):
        txt, ids = self.fixture()
        ski = self.root / 'final.ski'
        ski.write_text('RX1234-01,1,1\n')
        vrs = self.root / 'missing-vrs.txt'
        vrs.with_suffix('.txt.its.json').write_text('{bad export receipt')
        tab = self.tab(6)
        for name in ('txt_in', 'ivs_txt_in', 'ivs_json_in', 'skipdata_in'):
            getattr(tab, name).clear()
        tab.vrs_txt_in.setText(str(vrs))
        tab.fvi_txt_in.setText(str(txt))
        tab.strip_json_in.setText(str(ids))
        tab.ski_in.setText(str(ski))
        tab.units_per_strip_in.setText('4')
        tab.xout_limit_in.setText('3')
        tab.chk_excel_vrs.setChecked(False)
        tab.chk_excel_ivs.setChecked(False)
        tab.chk_excel_fvi.setChecked(True)
        self.action(tab.btn_calc, 'click')
        self.assertEqual(tab.summary['report_process_code_distribution'], {'FVI:SM03':1})
        self.assertEqual((tab.summary['vrs_strip_count'], tab.summary['fvi_strip_count']), (0, 1))
        self.assertNotIn(str(vrs), tab.summary['report_trace']['file_versions'])
        self.assertFalse(tab.summary['collection_validation']['enabled'])
        # A coordinate count discrepancy must also work with the VRS key absent.
        txt.write_text(txt.read_text().replace('RX1234-,RX1234-01,EOS',
                                              'RX1234-,RX1234-01,2,1,T,OT07\nRX1234-,RX1234-01,EOS'))
        with patch.dict(os.environ, {'DMT_CACHE_DIR':str(self.root / 'cache')}):
            self.action(tab.btn_calc, 'click')
        self.assertEqual(set(tab.summary['ski_gather_xout_mismatch_rows'][0]['processes']), {'FVI'})
        self.assertFalse(any(item.get('title') == '계산 실패' for _, item in self.dialogs))
        tab.chk_excel_fvi.setChecked(False)
        self.action(tab.btn_calc, 'click')
        self.assertIn('TXT가 지정된', self.dialogs[-1][1]['text'])

    def test_9999_has_no_unresolved_popup_and_can_export_excel(self):
        from openpyxl import load_workbook
        txt,ids=self.fixture();txt.write_text(txt.read_text().replace('SM03','9999'))
        tab=self.tab(6)
        for field in ('vrs_txt_in','fvi_txt_in','ivs_txt_in','ivs_json_in','txt_in','strip_json_in','skipdata_in','ski_in'):getattr(tab,field).clear()
        tab.vrs_txt_in.setText(str(txt));tab.strip_json_in.setText(str(ids));tab.units_per_strip_in.setText('4');tab.xout_limit_in.setText('3')
        self.action(tab.btn_calc,'click')
        self.assertFalse(any(d.get('title')=='미분류 불량 코드' for k,d in self.dialogs if k=='message'))
        target=self.root/'9999.xlsx';self.answers['save']=str(target);self.action(tab.btn_export_excel,'click')
        self.assertTrue(target.exists(),self.dialogs)
        book=load_workbook(target);sheet=book.active
        self.assertEqual(sheet['H3'].value,1)
        self.assertIn(('9999',1),[(sheet.cell(1,c).value,sheet.cell(3,c).value) for c in range(10,sheet.max_column+1)]);book.close()

    def test_whole_strip_conflict_requests_refresh_and_exports_the_archived_txt(self):
        from zipfile import ZipFile
        txt, _ids = self.fixture()
        lot, strip = 'RX1234-', 'RX1234-01'
        txt.write_text(f'1,{lot},{strip}\n' + ''.join(
            f'{lot},{strip},{x},{y},T,170\n' for x, y in [(1, 1), (1, 2), (2, 1), (2, 2)]
        ) + f'{lot},{strip},EOS\n')
        ski = self.root / 'final.ski'
        ski.write_text(f'{strip},1,1\n{strip},2,1\n{strip},1,2\n')
        tab = self.tab(6)
        for field in ('fvi_txt_in', 'ivs_txt_in', 'ivs_json_in', 'txt_in', 'strip_json_in', 'skipdata_in'):
            getattr(tab, field).clear()
        tab.vrs_txt_in.setText(str(txt))
        tab.ski_in.setText(str(ski))
        tab.units_per_strip_in.setText('4')
        tab.xout_limit_in.setText('3')
        archive = self.root / 'evidence.zip'
        self.answers['save'] = str(archive)
        with patch.dict(os.environ, {'DMT_CACHE_DIR':str(self.root / 'cache')}):
            self.action(tab.btn_calc, 'click')
            self.assertTrue(any(d.get('title') == 'Skipdata 갱신 필요' for _, d in self.dialogs))
            self.assertFalse(tab.btn_scrap_evidence.isEnabled())
            self.action(tab.btn_export_excel, 'click')
            self.assertFalse(archive.exists())
            stat = ski.stat()
            os.utime(ski, ns=(stat.st_atime_ns, stat.st_mtime_ns + 2_000_000_000))
            self.action(tab.btn_calc, 'click')
            self.assertTrue(tab.btn_scrap_evidence.isEnabled())
            self.action(tab.btn_scrap_evidence, 'click')
            with ZipFile(archive) as evidence:
                row = json.loads(evidence.read('review.json'))[0]
                self.assertEqual(evidence.read('TXT/' + row['backup']), txt.read_bytes())

    def test_its_coordinate_alert_appears_once_and_coordinates_remain_available(self):
        from core.collection import write_export
        txt, ids = self.fixture()
        body = txt.read_text() + (
            '2,RX1234-,RX1234-02\nRX1234-,RX1234-02,4,1,T,OT07\nRX1234-,RX1234-02,EOS\n'
            '3,RX1234-,RX1234-03\nRX1234-,RX1234-03,1,1,T,DR01\nRX1234-,RX1234-03,EOS\n'
        )
        original = str(self.root/'machine-source.txt')
        write_export(txt, body, {'RX1234-01': {'source_mtime':txt.stat().st_mtime, 'sources':[original]}})
        ski = self.root / 'final.ski'
        ski.write_text('RX1234-01,2,1\nRX1234-01,3,1\nRX1234-02,1,1\nRX1234-03,1,1\n')
        skip = self.root / 'skipdata'
        skip.mkdir()
        (skip/'RX1234-01.rpt').write_text('X:003 Y:001 = 1 - OT14\n')
        tab = self.tab(6)
        for field in ('fvi_txt_in', 'ivs_txt_in', 'ivs_json_in', 'txt_in'):
            getattr(tab, field).clear()
        tab.vrs_txt_in.setText(str(txt))
        tab.ski_in.setText(str(ski))
        tab.skipdata_in.setText(str(skip))
        tab.strip_json_in.setText(str(ids))
        tab.units_per_strip_in.setText('4')
        tab.xout_limit_in.setText('3')
        with patch.dict(os.environ, {'DMT_CACHE_DIR':str(self.root / 'cache')}):
            self.action(tab.btn_calc, 'click')
            self.action(tab.btn_calc, 'click')
        alerts = [d for _, d in self.dialogs if d.get('title') == 'ITS 게더링 확인 필요']
        self.assertEqual(len(alerts), 1)
        tab.radio_table_mismatch.setChecked(True)
        self.assertEqual(tab.strip_table.item(0,0).text(), 'RX1234-01')
        self.action(tab.strip_table, 'table', row=0, column=0)
        dialog = tab.its_coordinates_dialog
        self.assertTrue(any(item['title']=='불일치 좌표 확인' for item in self.c.snapshot()['dialogs']))
        self.assertIn('1/2', dialog.position.text())
        self.assertIn('X:002 Y:001', dialog.ski_view.toPlainText())
        self.assertIn('X:003 Y:001', dialog.ski_view.toPlainText())
        self.assertIn('RX1234-,RX1234-01,1,1,T,SM03', dialog.txt_view.toPlainText())
        self.assertIn(str(txt), dialog.txt_view.toPlainText())
        self.assertIn(original, dialog.txt_view.toPlainText())
        self.assertFalse(dialog.previous.isEnabled())
        self.action(dialog.next, 'click')
        self.assertIn('2/2', dialog.position.text())
        self.assertIn('RX1234-,RX1234-02,4,1,T,OT07', dialog.txt_view.toPlainText())
        self.assertFalse(dialog.next.isEnabled())
        self.action(dialog.previous, 'click')
        self.assertIn('RX1234-01', dialog.position.text())
        self.action(dialog, 'reject')

    def test_ivs_json_loading_and_list_checkbox(self):
        from core.models import DefectRecord
        from core.ivs import records_to_json
        record=DefectRecord(strip_id='RX1234-01',machine='AFVI1',model='M',lot='RX1234-',trial='T',strip_folder='1',container='Unit',face='T',unit_idx='1',img_merge_idx='0',ivs_1='SM03',code_main='SM03',code_sub='',def_side='F',strip_pt_x=1,strip_pt_y=1,img_pt_x=0,img_pt_y=0,source_xml='',images=[])
        file=self.root/'ivs.json';file.write_text(json.dumps(records_to_json('M','RX1234-',[record])))
        self.answers['file']=str(file);tab=self.tab(0)
        self.action(tab.btn_load,'click');self.assertEqual(len(tab.records),1)
        self.action(tab.download_group_list,'list-check',False,row=0)
        self.assertEqual(tab.download_group_list.item(0).checkState(),C.Qt.Unchecked)

    def test_ivs_result_transfer_requires_confirmation_and_uses_the_chosen_vrs_station(self):
        txt, _ids = self.fixture()
        from core.collection import write_export
        share = self.root / 'bdm_kinsus'
        folder = share / 'BDM_BACKUP'
        first = self.root / 'vrs1'
        second = self.root / 'vrs2'
        for path in (folder, first, second):
            path.mkdir(parents=True)
        source = share / 'original.TXT'
        strip = 'RX1234-01'
        body = ('1,RX1234-,RX1234-01\r\n' + ''.join(
            f'RX1234-,{strip},{x},{y},T,SM03\r\n' for y in range(1,6) for x in range(1,18)
        ) + f'RX1234-,{strip},EOS\r\n').encode()
        source.write_bytes(body)
        write_export(txt, body.decode(), {strip: {'source_mtime':source.stat().st_mtime, 'sources':[str(source)]}})
        ski = self.root / 'final.ski'
        ski.write_text(f'{strip},16,2\n{strip},13,5\n{strip},14,5\n')
        bbt = self.root / 'rpt'
        bbt.mkdir()
        (bbt / f'{strip}.rpt').write_text('X:016 Y:002 = 1 - OT14\nX:013 Y:005 = 1 - OT14\n')
        tab = self.tab(6)
        for name in ('txt_in', 'vrs_txt_in', 'fvi_txt_in', 'ivs_json_in', 'strip_json_in', 'skipdata_in'):
            getattr(tab, name).clear()
        tab.ivs_txt_in.setText(str(txt))
        tab.ski_in.setText(str(ski))
        tab.skipdata_in.setText(str(bbt))
        tab.units_per_strip_in.setText('85')
        tab.xout_limit_in.setText('17')
        tab.chk_excel_ivs.setChecked(True)
        with patch.dict(os.environ, {'DMT_CACHE_DIR':str(self.root/'cache')}):
            self.action(tab.btn_calc, 'click')
            self.assertEqual(tab.summary['whole_strip_review'][0]['status'], 'awaiting_ski')
            self.assertEqual(tab.summary['its_gathering_differences'], [])
            self.assertEqual(len(tab.summary['ski_txt_differences'][0]['ivs_txt_only']),82)
            self.action(tab.btn_its_coordinates, 'click')
            self.assertTrue(tab.its_coordinates_dialog.move.isEnabled())
            self.action(tab.its_coordinates_dialog, 'reject')
            original_time = ski.stat()
            os.utime(ski, ns=(original_time.st_atime_ns, original_time.st_mtime_ns+2_000_000_000))
            self.action(tab.btn_calc, 'click')
        self.assertEqual(tab.summary['whole_strip_review'][0]['status'], 'archived')
        self.assertEqual(len(tab.summary['ski_txt_differences'][0]['ivs_txt_only']),82)
        self.action(tab.btn_its_coordinates, 'click')
        dialog = tab.its_coordinates_dialog
        self.assertTrue(dialog.move.isEnabled())
        self.answers['item'] = lambda data:data['items'][1]
        self.answers['message'] = W.QMessageBox.No.value
        roots = {'IVS':[folder], 'VRS':[first,second]}
        def wait_for_finished():
            end = time.monotonic()+5
            while dialog.transfer_pending and time.monotonic()<end:
                self.app.processEvents()
                time.sleep(.01)
            self.assertFalse(dialog.transfer_pending)
        with patch('ui.its_coordinate_compare.configured_roots',return_value=roots):
            self.action(dialog.move, 'click')
            wait_for_finished()
            self.assertTrue(source.exists())
            self.answers['message'] = W.QMessageBox.Yes.value
            self.action(dialog.move, 'click')
            wait_for_finished()
        self.assertFalse(source.exists())
        self.assertFalse((first/source.name).exists())
        self.assertEqual((second/source.name).read_bytes(),body)
        self.assertTrue(txt.exists())
        self.assertTrue(tab.summary['ivs_transfer_requires_recalculation'])
        self.assertFalse(dialog.move.isEnabled())
        self.action(dialog, 'reject')
    def test_lm_preview_cancel_then_execute_with_backup(self):
        tab=self.tab(8);smk=self.root/'smk';pmk=self.root/'pmk';smk.mkdir();pmk.mkdir()
        (smk/'S1.smk').write_text('sample');(pmk/'x_Master.pmk').write_text('S1\nS2\n')
        data=self.root/'validation.json';data.write_text(json.dumps({'lot_id':'RX1234-','strip_ids':{'ski_only_strips':['S1']}}))
        tab.json_in.setText(str(data));tab.smk_folder_in.setText(str(smk));tab.pmk_folder_in.setText(str(pmk))
        self.action(tab.btn_preview,'click');self.assertEqual(tab.last_preview['smk_move_count'],1)
        self.answers['message']=W.QMessageBox.No.value;self.action(tab.btn_execute,'click');self.assertTrue((smk/'S1.smk').exists())
        self.answers['message']=W.QMessageBox.Yes.value;self.action(tab.btn_execute,'click')
        self.assertTrue((smk/'BK'/'S1.smk').exists());self.assertEqual((pmk/'x_Master.pmk').read_text(),'S2\n');self.assertTrue(list((pmk/'BK').glob('*.bak')))
    def test_duplicate_dialog_can_still_render_in_electron(self):
        from ui.tabs.gathering_tab import GatherDuplicateDialog
        duplicate=GatherDuplicateDialog({'strip_id':'S1'},1,1,self.c.window);duplicate.show();self.app.processEvents()
        self.action(duplicate.radio_merge,'check',True);duplicate.accept();self.assertEqual(duplicate.choice,'merge')
    def test_table_pagination_and_input_persistence(self):
        table=W.QTableWidget(450,1,self.c.window);table.show()
        for i in range(450):table.setItem(i,0,W.QTableWidgetItem(str(i)))
        self.action(table,'page',400);s=self.c.widget(table);self.assertEqual(s['rows'][0],['400']);self.assertEqual(s['total'],450)
        table.setSortingEnabled(True)
        self.action(table,'sort',True,column=0);self.action(table,'page',0)
        self.assertEqual(self.c.widget(table)['rows'][0],['99'])
        self.assertTrue(self.c.widget(table)['sortable'])
        tab=self.tab(1);self.action(tab.model_in,'input','TEST-MODEL')
        self.assertIn('TEST-MODEL',self.c.input_path.read_text(encoding='utf-8'))
    def test_original_test_registry(self):
        from ui.tabs.test_tab import TESTS,_FUNC_MAP
        for _,label,name in TESTS:
            with self.subTest(label=label):_FUNC_MAP[name]()
    def test_sixty_ski_matching_duplicates_use_one_review_dialog(self):
        from core.models import GatherStrip
        from core.gather import build_gather_duplicate_conflict
        from core.duplicate_review import build_review_plan
        from ui.tabs.gathering_tab import GatherReviewDialog
        conflicts=[]
        for i in range(60):
            key=f'S{i}'
            strip=GatherStrip('L',key,[f'L,{key},1,1,T,OT12'])
            conflicts.append(build_gather_duplicate_conflict(strip,strip,{}, {key:{(1,1)}}))
        dialog=GatherReviewDialog(build_review_plan(conflicts),self.c.window)
        dialog.show();self.app.processEvents()
        self.assertEqual(dialog.strip_list.count(),60)
        self.assertTrue(all(c==0 for c in dialog.choices))
        self.action(dialog.strip_list,'list',37)
        self.assertIn('S37',dialog.details.toPlainText())
        self.assertEqual(len(self.c.snapshot()['dialogs']),1)
        dialog.accept()
        self.assertEqual(dialog.result(),W.QDialog.Accepted)
        from ui.tabs.gathering_tab import GatheringModePage
        page=next(w for w in self.tab(3).findChildren(GatheringModePage) if w.mode=='VRS')
        strips=[GatherStrip('L',f'S{i}',[f'L,S{i},1,1,T,OT12']) for i in range(60)]
        with patch.object(GatherReviewDialog,'exec',side_effect=AssertionError('Exact matches must not open review')):
            final,output,summary=page.apply_duplicate_choices(strips,'',{'duplicate_conflicts':conflicts})
        self.assertEqual(summary['auto_duplicate_selection_count'],60)
        self.assertEqual(len(final),60)

    def test_bulk_duplicate_selection_only_applies_checked_rows(self):
        from core.models import GatherStrip
        from core.gather import build_gather_duplicate_conflict
        from core.duplicate_review import build_review_plan
        from ui.tabs.gathering_tab import GatherReviewDialog
        conflicts=[]
        for key in ('A','B'):
            strip=GatherStrip('L',key,[f'L,{key},1,1,T,OT12'])
            other=GatherStrip('L',key,[f'L,{key},2,1,T,OT12'])
            conflicts.append(build_gather_duplicate_conflict(strip,other,{}, {key:{(3,1)}}))
        dialog=GatherReviewDialog(build_review_plan(conflicts),self.c.window)
        dialog.set_checked(False)
        dialog.strip_list.item(0).setCheckState(C.Qt.Checked)
        dialog.apply_checked(True)
        self.assertEqual(dialog.choices,['auto',None])
        dialog.apply_checked(False)
        self.assertEqual(dialog.choices,['auto',None])
        dialog.set_checked(True)
        dialog.apply_checked(True)
        self.assertEqual(dialog.choices,['auto','auto'])
        dialog.reject()
    def test_image_list_dedup_preserves_summary_and_different_directories(self):
        from core.models import DefectRecord
        from core.ivs import build_summary
        from dataclasses import replace
        tab=self.tab(0)
        record=DefectRecord('S','A','M','L','T','1','Unit','T','1','0','SM03','SM03','','F',1,1,0,0,'xml',['/one/p1.bmp'])
        tab.records=[record,replace(record,source_xml='other.xml'),replace(record,unit_idx='2',images=['/two/p1.bmp'])]
        before=build_summary(tab.records)
        tab.refresh_view()
        self.assertEqual(tab.defect_list.count(),2)
        self.assertEqual([len(group) for group in tab.image_record_groups],[2,1])
        self.assertEqual(build_summary(tab.records),before)
        with patch('ui.tabs.ivs_tab.ImageLoaderThread') as loader:
            loader.return_value.isRunning.return_value=False
            for direction,expected in [(1,0),(1,1),(1,1),(-1,0),(-1,0)]:
                self.c.handle({'id':71,'method':'gui.image-step','args':{'direction':direction}})
                self.assertEqual(tab.defect_list.currentRow(),expected)
            self.assertEqual(json.loads(tab.info.toPlainText())['image_record_count'],2)

    def test_image_samples_more_dialog_and_download_range_keep_full_summary(self):
        from core.models import DefectRecord
        from core.ivs import build_summary
        from dataclasses import replace
        tab=self.tab(0)
        base=DefectRecord('S','A','M','L','T','1','Unit','FC','0','0','SM03','SM03','','F',1,1,0,0,'xml',[])
        tab.records=[replace(base,unit_idx=str(i)) for i in range(35)]
        before=build_summary(tab.records);tab.refresh_view()
        self.assertEqual(tab.defect_list.count(),10);self.assertEqual(tab.summary_table.item(0,1).text(),'35')
        self.action(tab.btn_more_images,'click');dlg=tab.image_range_dialog
        self.assertEqual(dlg.total.text(),'35');self.assertEqual(dlg.start.text(),'11')
        self.action(dlg.start,'input','11');self.action(dlg.end,'input','20')
        button=next(b for b in dlg.findChildren(W.QPushButton) if b.text()=='추가로 보기');self.action(button,'click')
        self.assertEqual(tab.defect_list.count(),20);self.assertEqual(build_summary(tab.records),before)
        captured=[]
        class Download(C.QObject):
            progress=C.Signal(str);finished=C.Signal(int);failed=C.Signal(str)
            def __init__(self,records,folder,code):super().__init__();captured.append((records,folder,code))
            def start(self):pass
            def isRunning(self):return False
        self.answers['directory']=str(self.root)
        with patch('ui.tabs.ivs_tab.DownloadThread',Download):
            self.action(tab.btn_download,'click');dlg=tab.download_range_dialog
            self.action(dlg.start,'input','26');self.action(dlg.end,'input','30')
            button=next(b for b in dlg.findChildren(W.QPushButton) if b.text()=='다운로드');self.action(button,'click')
        self.assertEqual([r.unit_idx for r in captured[0][0]],['25','26','27','28','29'])
        self.assertEqual(captured[0][2],'SM03');self.assertEqual(build_summary(tab.records),before)
    def test_gathering_lot_input_auto_and_lookup_all_resolve_legacy_paths(self):
        from ui.common_widgets import finish_line_edit_lot_lookup
        tab=self.tab(3)
        with patch('core.utils.auto_find_bbt_skipdata_path',return_value='D:/test/BBT') as bbt, patch('core.utils.auto_find_ski_file_path',return_value='D:/test/final.ski') as ski:
            self.action(tab.lot_in,'input','LOT-MANUAL')
            bbt.assert_called_with('LOT-MANUAL');ski.assert_called_with('LOT-MANUAL')
            with patch('ui.tabs.gathering_tab.infer_lot_id_from_values',return_value='LOT-AUTO'):
                tab.auto_lot()
            bbt.assert_called_with('LOT-AUTO');ski.assert_called_with('LOT-AUTO')
            with patch('ui.common_widgets.QInputDialog.getItem',return_value=('LOT-SEARCH',True)):
                finish_line_edit_lot_lookup(tab,'MODEL',tab.lot_in,'gathering/lot',[],None,['LOT-SEARCH'])
            bbt.assert_called_with('LOT-SEARCH');ski.assert_called_with('LOT-SEARCH')
            self.assertEqual(tab.skipdata_in.text(),'D:/test/BBT')
            self.assertEqual(tab.ski_in.text(),'D:/test/final.ski')
    def test_defect_summary_opens_full_resolution_image_and_clears_old_images(self):
        from core.models import DefectRecord
        from PySide6.QtGui import QPixmap, QImage
        import base64
        tab=self.tab(0)
        record=DefectRecord('S','A','M','L','T','1','Unit','T','1','0','SM03','SM03','','F',1,1,0,0,'xml',['a.png'])
        tab.records=[record];tab.refresh_view()
        pix=QPixmap(1200,600);pix.fill(C.Qt.red);data=C.QByteArray();buffer=C.QBuffer(data);buffer.open(C.QIODevice.WriteOnly);pix.save(buffer,'PNG')
        class Loader(C.QObject):
            finished=C.Signal(list,list);failed=C.Signal(str)
            def __init__(self,paths):super().__init__();self.paths=paths
            def isRunning(self):return False
            def start(self):self.finished.emit(self.paths,[bytes(data)])
        with patch('ui.tabs.ivs_tab.ImageLoaderThread',Loader):
            self.action(tab.summary_table,'table',row=0,column=1)
            image=self.c.widget(tab.image_labels[0])
            self.assertEqual(image['type'],'image')
            decoded=QImage.fromData(base64.b64decode(image['src'].split(',',1)[1]))
            self.assertEqual(decoded.width(),1200)
            record.images=[];tab.on_record_selected()
            self.assertEqual(self.c.widget(tab.image_labels[0])['type'],'label')
            self.assertIn('경로 없음',tab.image_labels[0].text())

    def test_old_image_response_cannot_replace_new_selection(self):
        from core.models import DefectRecord
        from dataclasses import replace
        tab=self.tab(0);record=DefectRecord('S','A','M','L','T','1','Unit','T','1','0','SM03','SM03','','F',1,1,0,0,'xml',['a.png'])
        tab.records=[record,replace(record,strip_id='OTHER',images=[])];tab.refresh_view()
        class Loader(C.QObject):
            finished=C.Signal(list,list);failed=C.Signal(str)
            def __init__(self,paths):super().__init__()
            def isRunning(self):return True
            def start(self):pass
        with patch('ui.tabs.ivs_tab.ImageLoaderThread',Loader):
            tab.defect_list.setCurrentRow(0);old=tab.loader_thread
            tab.defect_list.setCurrentRow(1);old.failed.emit('old failure')
            old.finished.emit(['old'],[b'invalid'])
            self.assertIn('경로 없음',tab.image_labels[0].text())
    def test_running_progress_is_exposed_and_removed_when_done(self):
        worker=C.QThread();self.c.window.progress_test_worker=worker
        worker.dmt_progress={'stage':'현재 Trial 진행률','value':2,'max':4,'detail':'Trial 1/2 · XML 3'}
        with patch.object(worker,'isRunning',return_value=True):
            task=self.c.snapshot()['tasks'][0]
            self.assertEqual((task['value'],task['max']),(2,4))
            self.assertIn('elapsed',task)
        self.assertEqual(self.c.snapshot()['tasks'],[])
        del self.c.window.progress_test_worker

    def test_ivs_progress_counts_completed_folders_not_started_files(self):
        from workers.ivs_workers import IvsScanThread
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        worker=IvsScanThread('M','L');observed=[];errors=[]
        worker.failed.connect(errors.append)
        context=SimpleNamespace(path='/trial',machine='A',trial='T')
        def parse(*args):observed.append(dict(worker.dmt_progress));return []
        with patch('workers.ivs_workers.connect',return_value=(MagicMock(),MagicMock())), patch('workers.ivs_workers.list_lot_trials',return_value=[context]), patch('workers.ivs_workers.load_valid_bundle_indexes',return_value={1,2}), patch('workers.ivs_workers.iter_dirs',return_value=['1','2']), patch('workers.ivs_workers.find_ivs_files',return_value=['file.xml']), patch('workers.ivs_workers.parse_ivs_xml',side_effect=parse):
            worker.run()
        self.assertEqual(errors,[])
        self.assertEqual([p['value'] for p in observed],[0,1])
        self.assertEqual(worker.dmt_progress['value'],2)
        self.assertEqual(worker.dmt_progress['max'],2)

    def test_old_ivs_json_latest_zero_clears_ng_and_saves_history(self):
        from core.models import DefectRecord
        from core.ivs import records_to_json
        record=DefectRecord('RX-01','A','M','RX-','99','1','Unit','T','1','0','SM03','SM03','','F',1,1,0,0,'old.xml',[])
        payload=records_to_json('M','RX-',[record],{'strip_ids':['RX-01'],'strip_count':1,'units_per_strip':8,'complete':True,'total_units':8,'scope':'lot'})
        payload['strip_history']={'schema':'dmt-its-history-v1','complete':True,'events':[
            {'strip_id':'RX-01','machine':'A','trial':'99','strip_folder':'1','source_xml':'old.xml','source_mtime':100},
            {'strip_id':'RX-01','machine':'C','trial':'1','strip_folder':'2','source_xml':'zero.xml','source_mtime':200}]}
        source=self.root/'old.json';source.write_text(json.dumps(payload));self.answers['file']=str(source)
        tab=self.tab(0);self.action(tab.btn_load,'click');self.assertEqual(tab.records,[])
        self.assertIn('Barcode별 최신 작업 반영',tab.summary_label.text())
        target=self.root/'new.json';self.answers['save']=str(target);self.action(tab.btn_save,'click')
        self.assertTrue(target.exists(),self.dialogs)
        saved=json.loads(target.read_text(encoding='utf-8'));self.assertEqual(saved['records'],[]);self.assertEqual(len(saved['history_records']),1)
        self.assertEqual(saved['latest_selection']['selected']['RX-01']['machine'],'C')
    def test_model_import_merges_backs_up_and_restores_after_restart(self):
        import config
        path=self.root/'yield_model_settings.json'
        path.write_text(json.dumps({'KEEP':{'xout_limit':'2'},'MODEL':{'units_per_strip':'88','ski_path':'old.ski'}}))
        self.c.input_path=self.root/'gui-inputs.json'
        tab=self.tab(6);tab.model_in.setText('MODEL');tab.xout_limit_in.setText('13')
        tab.vrs_txt_in.setText('previous-lot.txt');self.c.save_inputs()
        old_inputs=self.c.input_path.read_bytes()
        with patch.object(config,'YIELD_MODEL_SETTINGS_PATH',path):
            result=self.c.model_profiles.import_data({'MODEL':{'xout_limit':18,'x_count':11,'y_count':8,'vrs_txt_paths':r'Z:\Taiwan\LOT01.txt','ivs_json_paths':''}})
            stored=json.loads(path.read_text())
            self.assertIn('KEEP',stored);self.assertEqual(stored['MODEL']['ski_path'],'old.ski')
            self.assertEqual(tab.xout_limit_in.text(),'18');self.assertEqual(tab.vrs_txt_in.text(),r'Z:\Taiwan\LOT01.txt')
            self.assertEqual((Path(result['backup'])/'gui-inputs.json').read_bytes(),old_inputs)
            self.assertEqual(json.loads((Path(result['backup'])/'yield_model_settings.json').read_text())['MODEL']['ski_path'],'old.ski')
            tab.xout_limit_in.setText('0');tab.vrs_txt_in.clear();self.c.restore_inputs()
            self.assertEqual(tab.xout_limit_in.text(),'18');self.assertEqual(tab.vrs_txt_in.text(),r'Z:\Taiwan\LOT01.txt')
            gather=self.tab(3);gather.allowance_in.setText('5');gather.x_count_in.setText('22');gather.y_count_in.setText('4')
            self.c.model_profiles.apply('MODEL');self.assertEqual(gather.allowance_in.text(),'5')
            self.c.model_profiles.apply('MODEL',True);self.assertEqual(gather.allowance_in.text(),'18')
            self.assertEqual((gather.x_count_in.text(),gather.y_count_in.text()),('11','8'))

    def test_invalid_or_busy_model_import_leaves_files_unchanged(self):
        import config
        path=self.root/'yield_model_settings.json';path.write_text('{"KEEP":{"xout_limit":"2"}}')
        before=path.read_bytes()
        with patch.object(config,'YIELD_MODEL_SETTINGS_PATH',path):
            for payload in ({},[],{'BAD':{'xout_limit':-1}},{'BAD':{'xout_limit':True}},{'BAD':{'vrs_txt_paths':[]}}, {'GOOD':{'xout_limit':'3'},'BAD':{'units_per_strip':'0'}}):
                with self.assertRaises(ValueError):self.c.model_profiles.import_data(payload)
                self.assertEqual(path.read_bytes(),before)
            self.c.action_depth=1
            with self.assertRaises(ValueError):self.c.model_profiles.import_data({'GOOD':{'xout_limit':'3'}})
            self.c.action_depth=0
            self.assertEqual(path.read_bytes(),before)

    def test_model_switch_respects_explicit_blank_instead_of_stale_cache(self):
        tab=self.tab(6);tab.model_in.setText('BLANK');tab.vrs_txt_in.setText('previous-lot.txt')
        with patch('ui.tabs.yield_tab.load_yield_model_settings',return_value={'BLANK':{'vrs_txt_paths':'','xout_limit':'0'}}), patch('ui.tabs.yield_tab.setting_text',return_value='stale-cache'):
            tab.restore_model_units()
        self.assertEqual(tab.vrs_txt_in.text(),'');self.assertEqual(tab.xout_limit_in.text(),'0')
    def test_workflow_recommendation_apply_preserves_existing_and_does_not_execute(self):
        from workflow_assistant import WorkflowHistory
        self.c.workflow.history=WorkflowHistory(self.root)
        tab=self.tab(6);tab.model_in.setText('M1')
        key=next(k for k,w in self.c.input_widgets() if w is tab.vrs_txt_in)
        history=self.c.workflow.history
        for lot in ['AA01-','AA02-','AA03-']:
            history.start('M1',lot,'test');history.record('action',{key:f'D:\\data\\{lot}.txt'});history.finish('success')
        tab.vrs_txt_in.setText('manual.txt')
        result=self.c.workflow.handle('apply',dict(model='M1',lot='AA04-',keys=[key]))
        self.assertEqual(result['applied'],[]);self.assertEqual(tab.vrs_txt_in.text(),'manual.txt')
        with patch.object(tab,'calculate') as calculate:
            result=self.c.workflow.handle('apply',dict(model='M1',lot='AA04-',keys=[key],overwrite=True))
            self.assertEqual(tab.vrs_txt_in.text(),'D:\\data\\AA04-.txt');calculate.assert_not_called()
        tab.model_in.setText('OTHER');tab.vrs_txt_in.clear()
        self.assertEqual(self.c.workflow.handle('apply',dict(model='M1',lot='AA04-',keys=[key]))['applied'],[])
    def test_workflow_records_action_and_blocks_finish_during_work(self):
        from workflow_assistant import WorkflowHistory
        self.c.workflow.history=WorkflowHistory(self.root)
        tab=self.tab(8)
        self.c.workflow.handle('start',dict(model='M1',lot='AA01-',version='test'))
        self.action(tab.btn_preview,'click')
        self.assertTrue(any(e['event']=='action' for e in self.c.workflow.history.active['events']))
        self.c.action_depth=1
        with self.assertRaises(ValueError):self.c.workflow.handle('finish',dict(outcome='success'))
        self.c.action_depth=0
        self.c.workflow.handle('finish',dict(outcome='failed',note='validation expected'))
        self.assertEqual(self.c.workflow.history.recommend('M1','AA04-'),[])
    def test_nested_dialog_protocol(self):
        # Restore the real event-loop handshake, not the fixture's canned response.
        self.c.ask=Controller.ask.__get__(self.c)
        C.QTimer.singleShot(20,lambda:self.c.handle({'id':100,'method':'dialog.reply','args':{'id':1,'value':W.QMessageBox.Yes.value}}))
        value=self.c.ask('message',{'title':'Confirm','text':'Test','buttons':[]})
        self.assertEqual(value,W.QMessageBox.Yes.value)

    def test_gather_uses_latest_complete_txt_per_process_without_date_dialog(self):
        from workers.gather_workers import GatheringWorker
        from core import rework_scope
        sources = {}
        for mode, replacement in [('IVS', ''), ('VRS', 'RX1234-,RX1234-01,2,1,T,OT12\n')]:
            folder = self.root / mode
            folder.mkdir()
            old = folder / 'M_RX1234-_op_2026-01-01 120000.txt'
            new = folder / 'M_RX1234-_op_2026-01-03 120000.txt'
            old.write_text('1,RX1234-,RX1234-01\nRX1234-,RX1234-01,1,1,T,SM03\nRX1234-,RX1234-01,EOS\n'
                           '1,RX1234-,RX1234-02\nRX1234-,RX1234-02,1,2,T,SM03\nRX1234-,RX1234-02,EOS\n')
            new.write_text('1,RX1234-,RX1234-01\nRX1234-,RX1234-01,1,1,T,DR01\nRX1234-,RX1234-01,EOS\n'
                           '1,RX1234-,RX1234-01\n' + replacement + 'RX1234-,RX1234-01,EOS\n')
            os.utime(old, (time.time(), time.time()))
            os.utime(new, (time.time()-60, time.time()-60))
            sources[mode]=folder

        def gather(mode):
            worker = GatheringWorker(mode,'1','unused','M','RX1234-',2,2,10,'170',set(),set())
            worker.build_paths = lambda: [sources[mode]]
            result, errors = [], []
            worker.finished.connect(lambda strips, output, summary: result.append((strips, summary)))
            worker.failed.connect(errors.append)
            worker.run()
            self.assertFalse(errors,errors)
            strips,summary = result[0]
            return {strip.strip_id: strip.defect_lines for strip in strips},summary

        with patch.dict(os.environ, {'DMT_CACHE_DIR': str(self.root/'cache')}), patch('core.collection.enabled', return_value=False):
            ivs, summary = gather('IVS')
            vrs, _ = gather('VRS')
            self.assertEqual(ivs['RX1234-01'], [])
            self.assertEqual(vrs['RX1234-01'], ['RX1234-,RX1234-01,2,1,T,OT12'])
            self.assertIn('RX1234-02', ivs)
            self.assertEqual(summary['auto_duplicate_selection_count'],2)
            rework_scope.save('M','RX1234-',True,'2026-01-02',False)
            ivs, _ = gather('IVS')
            self.assertEqual(ivs, {'RX1234-01': []})

    def test_bga_tab_uses_cached_server_paths_and_requests_images_for_the_selected_units(self):
        self.c.input_path = self.root/'gui-inputs.json'
        stats = self.tab(5)
        stats.ivs_unit_ip_in.setText('192.0.2.4')
        stats.ivs_unit_path_in.setText('BGA_TEST')
        stats.vrs_path_in.clear()
        tab = self.tab(12)
        self.assertEqual(self.c.window.centralWidget().tabText(12), 'BGA TXT 집계')
        self.assertEqual(set(tab.findChildren(W.QLineEdit)), {tab.model_in,tab.lot_in})
        tab.model_in.setText('7N02-QA')
        tab.lot_in.setText('QABGA-')
        self.c.publish_work_roots()
        manifest = self.root/'network-work-roots.json'
        self.assertIn(r'\\192.0.2.4\BGA_TEST' + '\\', json.loads(manifest.read_text(encoding='utf-8')))
        # An existing client session uses the same A-PC root, even with different local preferences.
        stats.ivs_unit_path_in.setText('LOCAL_OLD_PATH')
        result = {'matched':3, 'total_defective':2, 'units_by_code':{'EN02':{'U1','U2'}, 'SM03':{'U1'}},
                  'reports':[{'complete':True}], 'scope':{}}
        self.answers['directory'] = str(self.root/'images')
        with patch.dict(os.environ, {'DMT_REMOTE_SESSION':'1','DMT_WORK_ROOTS_FILE':str(manifest)}), \
             patch('core.collection.enabled', return_value=True), \
             patch('core.bga_txt.collect_unit_defects', return_value=result) as gather, \
             patch('workers.ivs_workers.connect') as connect:
            self.action(tab.search_button, 'click')
            deadline = time.monotonic()+4
            while tab.running and time.monotonic()<deadline:
                self.app.processEvents()
                time.sleep(.01)
            self.assertFalse(tab.running)
            paths, model, lot, *_ = gather.call_args.args
            self.assertEqual(paths, {'IVS':[Path(r'\\192.0.2.4\BGA_TEST')], 'VRS':[]})
            self.assertEqual((model,lot), ('7N02-QA','QABGA-'))
            self.assertEqual(tab.total.text(), '불량 Unit 합계 · 2')
            self.assertEqual((tab.counts.item(0,0).text(),tab.counts.item(0,1).text()), ('EN02','2'))
            connect.assert_not_called()
            self.action(tab.image_button, 'click')
            dialog = tab.quantity_dialog
            self.assertEqual(set(dialog.quantities), {'EN02'})
            self.action(dialog.quantities['EN02'], 'input', '2')
            download = next(button for button in dialog.findChildren(W.QPushButton) if button.text()=='다운로드')
            with patch('ui.tabs.bga_txt_tab.start_worker') as launch, patch('ui.tabs.bga_txt_tab.DATA_DIR', self.root):
                self.action(download, 'click')
                launch.assert_called_once_with(tab, tab.image_worker, stop_button=tab.stop_button)
                tab.finish()
            self.assertEqual(tab.image_worker.quantities, {'EN02':2})
            self.assertEqual(tab.image_worker.baseline['bga_unit_barcodes'], {'U1','U2'})
            self.assertEqual(tab.image_worker.directory,self.root/'outputs'/'BGA'/'7N02-QA'/'QABGA-')
        tab.lot_in.setText('QABGB-')
        self.assertEqual(tab.counts.rowCount(), 0)
        self.assertFalse(tab.image_button.isEnabled())

    def test_ami_gathers_only_its_path_with_live_vrs_ips(self):
        from core.yield_handoff import latest
        from workers.gather_workers import GatheringWorker

        tab = self.tab(3)
        ami, vrs = (tab.process_pages[mode] for mode in ('AMI', 'VRS'))
        self.assertFalse(tab.chk_ami.isChecked())
        vrs.ip_in.setText('172.16.20.101-102')
        vrs.path_in.setText(r'VRSData\VRS\{model}')
        ami.path_in.setText(r'VRSData\VRS')
        self.assertFalse(ami.validate_paths('TEST-AMI'))
        self.assertIn('검색 폴더가 서로 겹칩니다', self.dialogs[-1][1]['text'])
        ami.path_in.setText(r'AMIData\AMI\{model}')
        vrs.ip_in.setText('172.16.20.106-107')
        self.assertEqual(ami.shared_ip.text(), vrs.ip_in.text())
        tab.model_in.setText('TEST-AMI')
        paths = [row['path'] for row in self.c.gathering_roots() if row['mode']=='AMI']
        self.assertEqual(paths, [rf'\\172.16.20.{host}\AMIData\AMI\TEST-AMI' for host in (106,107)])
        inputs = {}
        for mode, code in [('AMI', 'SM03'), ('VRS', 'EN02')]:
            folder = self.root / mode
            folder.mkdir()
            (folder/'source.txt').write_text(f'1,RXAMI-,RXAMI-01\nRXAMI-,RXAMI-01,1,1,T,{code}\nRXAMI-,RXAMI-01,EOS\n')
            inputs[mode] = folder
        output = self.root/'output'
        output.mkdir()
        tab.lot_in.setText('RXAMI-')
        tab.exclude_json_in.clear()
        tab.skipdata_in.clear()
        tab.ski_in.clear()
        tab.x_count_in.setText('2')
        tab.y_count_in.setText('2')
        tab.allowance_in.setText('3')
        for check in (tab.chk_fvi, tab.chk_ivs):
            check.setChecked(False)
        tab.chk_vrs.setChecked(True)
        tab.chk_ami.setChecked(True)
        self.answers['directory'] = str(output)
        self.c.input_path = self.root/'gui-inputs.json'
        build_paths = GatheringWorker.build_paths

        def source_roots(worker):
            if worker.mode not in inputs:
                return build_paths(worker)
            self.assertEqual(worker.ip_list_str, '172.16.20.106-107')
            if worker.mode == 'AMI':
                self.assertEqual(worker.base_path_template, r'AMIData\AMI\{model}')
            return [inputs[worker.mode]]

        with patch('core.yield_handoff.DATA_DIR', self.root), \
             patch('core.utils.find_batch_lot_folder', return_value=''), \
             patch('ui.tabs.gathering_tab.save_line_edit'), \
             patch.object(GatheringWorker, 'build_paths', source_roots):
            self.action(tab.btn_batch_export,'click')
            deadline = time.monotonic()+8
            while not tab.btn_batch_export.isEnabled() and time.monotonic()<deadline:
                self.app.processEvents()
                time.sleep(.01)
            self.assertTrue(tab.btn_batch_export.isEnabled())
            tab.batch_dialog.close()
            ami_result = (output/'Gather_AMI_RXAMI-.txt').read_text()
            vrs_result = (output/'Gather_VRS_RXAMI-.txt').read_text()
            self.assertIn('SM03', ami_result)
            self.assertNotIn('EN02', ami_result)
            self.assertIn('EN02', vrs_result)
            self.assertIn('vrs_txt_in', latest()['fields'])
            self.assertNotIn('ami_txt_in', latest()['fields'])

    def test_three_process_batch_export(self):
        from core.gather_txt import STRIP_ID_WARNING
        from workers.gather_workers import GatheringWorker
        txt,_=self.fixture();inputs=self.root/'inputs';inputs.mkdir();source=inputs/'data.txt'
        source.write_bytes(txt.read_bytes() + b'0,RX1234-,RX1234-002\nRX1234-,RX1234-002,EOS\n')
        output=self.root/'output';output.mkdir();tab=self.tab(3)
        tab.lot_in.setText('RX1234-');tab.exclude_json_in.clear();tab.skipdata_in.clear();tab.ski_in.clear();tab.x_count_in.setText('2');tab.y_count_in.setText('2');tab.allowance_in.setText('3')
        self.answers['directory']=str(output)
        with patch('core.yield_handoff.DATA_DIR', self.root), patch.object(GatheringWorker,'build_paths',return_value=[inputs]):
            self.action(tab.btn_batch_export,'click')
            deadline=time.monotonic()+8
            while not tab.btn_batch_export.isEnabled() and time.monotonic()<deadline:self.app.processEvents();time.sleep(.01)
            self.assertTrue(tab.btn_batch_export.isEnabled())
            alert, = [data for kind, data in self.dialogs if kind == 'message' and data['title'] == STRIP_ID_WARNING]
            self.assertEqual(alert['text'].count(str(source)), 3)
            self.assertIn('RX1234-002 (L4)', tab.batch_dialog.log_edit.toPlainText())
            yield_tab = self.tab(6)
            for mode in ('VRS','FVI','IVS'):
                self.assertEqual(Path(getattr(yield_tab,mode.lower()+'_txt_in').text()).read_text(),(output/f'Gather_{mode}_RX1234-.txt').read_text())
            self.assertEqual(yield_tab.units_per_strip_in.text(),'4')
            self.assertEqual(yield_tab.xout_limit_in.text(),'3')
            self.assertEqual(yield_tab.strip_json_in.text(),'')
        for mode in ('VRS','FVI','IVS'):self.assertTrue((output/f'Gather_{mode}_RX1234-.txt').is_file())

    def test_batch_saves_in_matched_model_lot_folder_and_keeps_previous_export(self):
        from workers.gather_workers import GatheringWorker
        inputs = self.root / 'input'
        inputs.mkdir()
        (inputs/'source.txt').write_text('1,RXTEST-,RXTEST-01\nRXTEST-,RXTEST-01,EOS\n')
        backup = self.root / 'Backup'
        correct = backup / 'MODEL-Q&0075'
        other = backup / 'OTHER&0001'
        correct.mkdir(parents=True)
        other.mkdir()
        for folder in (correct, other):
            (folder/'RXTEST-01.rpt').write_text('')
        existing = correct/'Gather_VRS_RXTEST-.txt'
        existing.write_text('previous result')
        tab = self.tab(3)
        tab.model_in.setText('MODEL-Q')
        tab.lot_in.setText('RXTEST-')
        tab.skipdata_in.setText(str(other))
        tab.exclude_json_in.clear()
        tab.ski_in.clear()
        for flag in (tab.chk_vrs, tab.chk_fvi, tab.chk_ivs):
            flag.setChecked(True)
        with patch('core.utils.BBT_LOOKUP_ROOT', str(backup)), patch('core.yield_handoff.DATA_DIR', self.root), \
             patch.object(GatheringWorker, 'build_paths', return_value=[inputs]):
            self.action(tab.btn_batch_export, 'click')
            deadline = time.monotonic()+8
            while not tab.btn_batch_export.isEnabled() and time.monotonic()<deadline:
                self.app.processEvents()
                time.sleep(.01)
            self.assertTrue(tab.btn_batch_export.isEnabled())
            tab.batch_dialog.close()
            self.assertEqual(tab.batch_out_dir, correct.resolve())
            self.assertEqual(Path(tab.batch_config['skipdata_path']), correct.resolve())
            self.assertFalse(any(kind=='directory' for kind, _data in self.dialogs))
            for mode in ('VRS','FVI','IVS'):
                target = correct/f'Gather_{mode}_RXTEST-{tab.batch_export_suffix}.txt'
                self.assertIn('RXTEST-01', target.read_text())
                self.assertTrue(target.with_suffix('.txt.its.json').is_file())
            self.assertEqual(existing.read_text(),'previous result')
            yield_tab = self.tab(6)
            self.assertEqual(yield_tab.xout_limit_in.text(), '')
            self.action(yield_tab.btn_calc, 'click')
            self.assertTrue(any(data.get('title')=='허용수 입력 필요' for kind,data in self.dialogs if kind=='message'))

    def test_batch_progress_stops_current_process_and_keeps_completed_export(self):
        from threading import Event
        from core.gather import parse_gather_file
        from workers.gather_workers import GatheringWorker

        inputs = self.root / 'inputs'
        output = self.root / 'outputs'
        output.mkdir()
        for mode in ('VRS', 'FVI', 'IVS'):
            station = inputs / mode
            station.mkdir(parents=True)
            (station / 'result.txt').write_text('0,RXSTOP-,RXSTOP-01\nRXSTOP-,RXSTOP-01,EOS\n', encoding='utf-8')
        entered = {mode: Event() for mode in ('VRS', 'FVI')}
        released = {mode: Event() for mode in entered}
        started = []

        def source_paths(worker):
            return [inputs / worker.mode]

        def parse(path, *args, **kwargs):
            mode = path.parent.name
            started.append(mode)
            if mode in entered:
                entered[mode].set()
                released[mode].wait(5)
            return parse_gather_file(path, *args, **kwargs)

        def wait_for(predicate):
            deadline = time.monotonic() + 5
            while not predicate() and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(.01)
            self.assertTrue(predicate())

        tab = self.tab(3)
        for check in (tab.chk_vrs, tab.chk_fvi, tab.chk_ivs):
            check.setChecked(True)
        tab.model_in.setText('MODEL')
        tab.lot_in.setText('RXSTOP-')
        for field in (tab.skipdata_in, tab.ski_in, tab.exclude_json_in):
            field.clear()
        tab.x_count_in.setText('2')
        tab.y_count_in.setText('2')
        tab.allowance_in.clear()
        self.answers['directory'] = str(output)
        with (
            patch('core.utils.find_batch_lot_folder', return_value=''),
            patch('core.collection.enabled', return_value=False),
            patch('core.yield_handoff.DATA_DIR', self.root),
            patch('workers.gather_workers.find_parent_gather_hits', return_value=[]),
            patch('workers.gather_workers.parse_gather_file', side_effect=parse),
            patch.object(GatheringWorker, 'build_paths', source_paths),
        ):
            self.action(tab.btn_batch_export, 'click')
            try:
                wait_for(entered['VRS'].is_set)
                modal = tab.batch_dialog
                self.assertTrue(modal.btn_stop.isVisible())
                stop_task = self.c.widget(modal.btn_stop)['stopTask']
                released['VRS'].set()
                wait_for(entered['FVI'].is_set)
                self.assertEqual(self.c.widget(modal.btn_stop)['stopTask'], stop_task)
                self.c.handle({'id': 101, 'method': 'gui.action', 'args': {'id': stop_task, 'action': 'stop-task'}})
                self.assertTrue(next(e['result']['applied'] for e in self.events if e.get('id') == 101))
                self.assertFalse(modal.btn_stop.isEnabled())
                self.assertFalse(modal.btn_close.isEnabled())
                self.assertTrue(any(task.get('stopTask') == stop_task and task['stopping']
                                    for task in self.c.task_progress()))
                self.assertFalse(self.c.stop_task(stop_task)['applied'])
                released['FVI'].set()
                wait_for(modal.btn_close.isEnabled)
                self.assertTrue(tab.btn_batch_export.isEnabled())
                self.assertEqual(modal.lbl_status.text(), '공정 일괄 추출을 중지했습니다.')
                self.assertEqual(started, ['VRS', 'FVI'])
                self.assertEqual([path.name for path in output.glob('*.txt')], ['Gather_VRS_RXSTOP-.txt'])
                self.assertFalse(self.c.stop_task(stop_task)['applied'])
                self.action(modal.btn_close, 'click')
            finally:
                tab.batch_worker.stop()
                for release in released.values():
                    release.set()
                tab.batch_worker.wait(5000)
                tab.batch_dialog.close()

    def test_batch_error_displays_incomplete_host_and_keeps_only_draft(self):
        from ui.tabs.gathering_tab import BatchProgressDialog
        tab = self.tab(3)
        tab.batch_modes = ['IVS']
        tab.batch_current_idx = 0
        tab.batch_run_context = {'model': 'MODEL', 'lot': 'RX-'}
        tab.batch_out_dir = self.root
        tab.batch_dialog = BatchProgressDialog(['IVS'], tab)
        collection = {'mode': 'IVS', 'complete': False, 'receipt': {'id': 'fixture'}, 'hosts': [
            {'path': 'offline-share', 'state': 'incomplete', 'errors': ['access denied']},
            {'path': 'online-share', 'state': 'complete', 'matched_strips': 0},
        ]}
        with patch('core.yield_handoff.remember') as remember:
            tab._on_batch_finished([], '', {'collection': collection})
        log = tab.batch_dialog.log_edit.toPlainText()
        self.assertTrue(remember.called)
        self.assertIn('offline-share', log)
        self.assertIn('access denied', self.dialogs[-1][1]['text'])
        self.assertNotIn('online-share', log)
        self.assertTrue(tab.batch_dialog.btn_close.isEnabled())
        self.assertFalse(list(self.root.glob('Gather_*')))

    def test_gathering_geometry_follows_model_and_survives_yield_save(self):
        settings = self.root / 'yield_model_settings.json'
        settings.write_text(json.dumps({
            'MODEL-A': {'x_count': '12', 'y_count': '5', 'units_per_strip': '60', 'xout_limit': '9'},
            'LEGACY': {'units_per_strip': '88', 'xout_limit': 0},
        }), encoding='utf-8')
        gather = self.tab(3)
        with patch('ui.settings_helper.YIELD_MODEL_SETTINGS_PATH', settings):
            self.action(gather.model_in, 'input', 'MODEL-A')
            self.assertEqual([w.text() for w in (gather.x_count_in,gather.y_count_in,gather.allowance_in)], ['12','5',''])
            gather.lot_in.setText('RXTEST-')
            gather.exclude_json_in.clear()
            self.assertIsNone(gather.read_config()['allowance'])
            gather.allowance_in.setText('9')
            config = gather.read_config()
            self.assertEqual((config['x_count'],config['y_count'],config['allowance'],config['fill_code']), (12,5,9,'170'))
            yield_tab = self.c.window.centralWidget().widget(6)
            yield_tab.model_in.setText('MODEL-A')
            yield_tab.restore_model_units()
            yield_tab.save_model_yield_settings()
            self.assertEqual(json.loads(settings.read_text())['MODEL-A']['x_count'], '12')
            self.action(gather.model_in, 'input', 'LEGACY')
            self.assertEqual([w.text() for w in (gather.x_count_in,gather.y_count_in,gather.allowance_in)], ['','',''])

    def test_nas_handler_sets_coordinates_and_leaves_allowance_blank(self):
        from core.nas_geometry import lookup
        repository = self.root / 'PxRepository'
        handler = repository / '7TEST-P93' / '2.0' / 'Line' / 'Top' / 'Top_handler.txt'
        handler.parent.mkdir(parents=True)
        handler.write_text('UnitRowNum=22\nUnitColNum=4\n', encoding='utf-16')
        expected = {'x_count': 22, 'y_count': 4, 'units_per_strip': 88}
        self.assertEqual(lookup('7TEST-P93', repository), (expected, str(handler)))
        tab = self.tab(3)
        tab.model_in.setText('7TEST-P93')
        settings = self.root / 'yield_model_settings.json'
        from functools import partial
        with patch('core.nas_geometry.lookup', side_effect=partial(lookup, repository=repository)), \
             patch('ui.settings_helper.YIELD_MODEL_SETTINGS_PATH', settings):
            self.action(tab.btn_nas_geometry,'click')
            deadline = time.monotonic() + 3
            while tab.geometry_worker.isRunning() and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(.01)
            self.app.processEvents()
            self.assertEqual([tab.x_count_in.text(),tab.y_count_in.text(),tab.allowance_in.text()], ['22','4',''])
            self.assertEqual(json.loads(settings.read_text())['7TEST-P93']['units_per_strip'], '88')

    def test_server_work_roots_use_local_inputs_and_legacy_ivs_range(self):
        from ui.tabs.gathering_tab import GatheringModePage
        tab = self.tab(3)
        for page in tab.findChildren(GatheringModePage):
            if page.mode == 'IVS':
                page.ip_in.setText('108')
                page.path_in.setText(r'bdm_kinsus\BDM_BACKUP')
        data = self.root / 'server'
        self.c.input_path = data / 'gui-inputs.json'
        output = self.root / 'work'
        output.mkdir()
        tab.skipdata_in.setText(str(output))
        self.c.publish_work_roots()
        manifest = data / 'network-work-roots.json'
        roots = json.loads(manifest.read_text(encoding='utf-8'))
        self.assertIn(str(output), roots)
        for station in range(101,111):
            self.assertIn(r'\\110.15.136.' + str(station) + '\\bdm_kinsus\\', roots)
        with patch.dict(os.environ,{'DMT_REMOTE_SESSION':'1','DMT_DATA_DIR':str(self.root/'remote'),
                                    'DMT_ALLOWED_ROOTS':'[]','DMT_WORK_ROOTS_FILE':str(manifest)}):
            from remote_paths import allowed_path
            self.assertTrue(allowed_path(output/'result.txt'))
            self.assertFalse(allowed_path(output/'.env'))
            tab.skipdata_in.setText(str(self.root/'unapproved'))
            self.c.publish_work_roots()
            self.assertFalse(allowed_path(self.root/'unapproved'/'result.txt'))

    def test_ski_diagnosis_and_validation_json_export(self):
        txt,ids=self.fixture();folder=self.root/'bbt';folder.mkdir();ski=self.root/'final.ski';ski.write_text('RX1234-01,1,1\n')
        tab=self.tab(7);tab.strip_json_in.setText(str(ids));tab.txt_in.setText(str(txt));tab.skipdata_in.setText(str(folder));tab.ski_in.setText(str(ski))
        self.action(tab.btn_ski_validate,'click');self.assertEqual(tab.ski_validation_summary['total_strips'],1)
        output=self.root/'validation.json';self.answers['save']=str(output);self.action(tab.btn_save_ski_lists,'click');self.assertIn('strip_ids',json.loads(output.read_text(encoding='utf8')))

    def test_nas_xml_scans_and_image_download_using_local_transport(self):
        from workers.ivs_workers import IvsScanThread,DownloadThread
        from workers.strip_workers import StripIdThread,FullXmlBarcodeScanThread
        from core.ivs import load_records_from_payload
        from PySide6.QtGui import QImage,QColor
        from types import SimpleNamespace
        trial='/Pixel/ResultData/Data/AFVI1/M/RX1234-/trial1'
        local=self.root/trial.lstrip('/');strip=local/'0001';strip.mkdir(parents=True)
        (local/'Bundle1.ini').write_text('Index=1\nViaMCName=AFVI1\n')
        xml='<Root barcode="RX1234-01"><Unit><P0 ivs_1="SM03" unit_idx="1" def_side="F" strip_pt_x="1" strip_pt_y="1"/></Unit></Root>'
        (strip/'fc.xml').write_text('<Root barcode="RX1234-01"/>');(strip/'data_ivs.xml').write_text(xml)
        image_dir=strip/'Unit'/'U1'/'FC';image_dir.mkdir(parents=True)
        image=QImage(64,64,QImage.Format_RGB32);image.fill(QColor('red'))
        for suffix in ('_Sub2','','_Sub1'):image.save(str(image_dir/f'p0{suffix}.bmp'))
        root=self.root
        class Sftp:
            def resolve(self,p):return root/str(p).lstrip('/')
            def open(self,p,mode='rb'):return self.resolve(p).open(mode)
            def stat(self,p):return self.resolve(p).stat()
            def listdir(self,p):return [x.name for x in self.resolve(p).iterdir()]
            def listdir_attr(self,p):return [SimpleNamespace(filename=x.name,st_mode=x.stat().st_mode) for x in self.resolve(p).iterdir()]
            def close(self):pass
        transport=lambda:(SimpleNamespace(close=lambda:None),Sftp())
        payloads=[]
        with patch('workers.ivs_workers.connect',side_effect=transport),patch('workers.strip_workers.connect',side_effect=transport):
            for cls in (IvsScanThread,StripIdThread,FullXmlBarcodeScanThread):
                results=[];errors=[];worker=cls('M','RX1234-',trial);worker.finished.connect(results.append);worker.failed.connect(errors.append);worker.run();self.assertFalse(errors,errors);self.assertTrue(results);payloads.append(results[0])
            self.assertEqual(payloads[1]['strip_ids'],['RX1234-01']);self.assertEqual(payloads[2]['duplicate_strip_count'],1)
            records=load_records_from_payload(payloads[0]);self.assertEqual(len(records),1)
            dest=self.root/'images';result=[];worker=DownloadThread(records,str(dest),'SM03');worker.finished.connect(result.append);worker.run();self.assertEqual(result,[3]);self.assertEqual(len(list(dest.rglob('*.bmp'))),3)

    def test_code_preview_compares_original_xml_ski_and_selected_txt_in_gui(self):
        from core.models import DefectRecord
        from core.ivs import records_to_json
        txt,ids=self.fixture();txt.write_text(txt.read_text().replace('SM03','1111'))
        ski=self.root/'final.ski';ski.write_text('RX1234-01,1,1\nRX1234-01,2,1\n')
        xml=self.root/'original.xml';xml.write_text('<Root barcode="RX1234-01"><Unit><P0 unit_idx="0" ivs_1="1111"/></Unit></Root>')
        record=DefectRecord('RX1234-01','A','M','RX1234-','T','1','Unit','T','0','0','1111','1111','','F',1,1,0,0,str(xml),[])
        ivs=self.root/'ivs.json';ivs.write_text(json.dumps(records_to_json('M','RX1234-',[record])))
        tab=self.tab(6)
        for field in ('vrs_txt_in','fvi_txt_in','ivs_txt_in','ivs_json_in','txt_in','strip_json_in','skipdata_in','ski_in'):getattr(tab,field).clear()
        tab.vrs_txt_in.setText(str(txt));tab.strip_json_in.setText(str(ids));tab.ivs_json_in.setText(str(ivs));tab.ski_in.setText(str(ski));tab.units_per_strip_in.setText('4');tab.xout_limit_in.setText('3')
        self.action(tab.btn_calc,'click');self.action(tab.btn_code_preview,'click');dialog=tab.report_preview_dialog
        try:
            self.assertEqual(dict(dialog.codes),{'UNKNOWN':1,'OT06':1})
            index=next(i for i,item in enumerate(dialog.codes) if item[0]=='OT06')
            self.action(dialog.code_table,'table',row=index,column=0)
            end=time.monotonic()+3
            while 'ivs_1="1111"' not in dialog.xml_view.toPlainText() and time.monotonic()<end:self.app.processEvents();time.sleep(.01)
            self.assertIn('ivs_1="1111"',dialog.xml_view.toPlainText());self.assertIn('▶ L1:',dialog.ski_view.toPlainText());self.assertIn('1111',dialog.txt_view.toPlainText())
            self.assertIn(str(txt),dialog.proof.toPlainText());self.assertTrue(self.c.snapshot()['dialogs'])
            current=dialog.xml_view.toPlainText();dialog.apply_source(dialog._generation-1,{'xml':'stale'});self.assertEqual(dialog.xml_view.toPlainText(),current)
        finally:
            dialog.reject()
            for worker in list(getattr(dialog,'_live_workers',())):worker.stop();worker.wait(2000)
            self.app.processEvents()
        tab.units_per_strip_in.setText('8');self.action(tab.btn_code_preview,'click')
        self.assertTrue(any('입력이 변경' in data.get('text','') for kind,data in self.dialogs if kind=='message'))

    def test_remote_preview_is_bounded_but_original_image_and_full_logs_stay_in_backend(self):
        from PySide6.QtGui import QPixmap,QImage
        import base64
        tab=self.tab(0);pix=QPixmap(3200,1600);pix.fill(C.Qt.red);label=tab.image_labels[0];label.setProperty('dmt_full_pixmap',pix)
        data=self.c.widget(label)['src'];preview=QImage.fromData(base64.b64decode(data.split(',',1)[1]));self.assertEqual(preview.width(),1600);self.assertEqual(label.property('dmt_full_pixmap').width(),3200)
        text='a'*80000;tab.info.setPlainText(text);view=self.c.widget(tab.info);self.assertEqual(len(view['text']),50000);self.assertTrue(view['truncated']);self.assertEqual(tab.info.toPlainText(),text)

    def test_partial_collection_displays_host_status_and_blocks_official_txt(self):
        from ui.tabs.gathering_tab import GatheringModePage
        page=self.tab(3).findChildren(GatheringModePage)[0]
        host={'path':'offline-pc','state':'incomplete','found':0,'processed':0,'errors':['NETWORK_OFFLINE'],'matched_strips':0}
        summary={'total_strips':0,'excluded_strip_count':0,'discarded_strip_count':0,'xout_distribution':{},'collection':{'complete':False,'mode':'VRS','hosts':[host]}}
        page.on_finished([], '', summary)
        self.assertFalse(page.btn_export.isEnabled());self.assertEqual(page.status_table.columnCount(),8)
        self.assertEqual(page.status_table.item(0,0).text(),'offline-pc')
        self.assertIn('NETWORK_OFFLINE',page.result.toPlainText())
        self.answers['save']=str(self.root/'forbidden.txt');page.export_txt()
        self.assertFalse((self.root/'forbidden.txt').exists())

    def test_ot14_preview_shows_coordinates_and_exact_rpt_lines(self):
        from core.yield_calc import calculate_yield_summary_by_process
        txt, _ids = self.fixture()
        rpt = self.root / 'rpt'
        rpt.mkdir()
        (rpt / 'RX1234-01.rpt').write_text('X:001 Y:001 = 1 - BBT\n')
        tab = self.tab(6)
        for field in ('vrs_txt_in','fvi_txt_in','ivs_txt_in','ivs_json_in','txt_in','strip_json_in','skipdata_in','ski_in'):
            getattr(tab,field).clear()
        tab.summary = calculate_yield_summary_by_process([txt],[],[],[],None,4,3,rpt)
        with patch.dict(os.environ,{'DMT_REMOTE_SESSION':'1','DMT_ALLOWED_ROOTS':json.dumps([str(self.root)])}):
            self.action(tab.btn_ot14_preview,'click')
            dialog = tab.ot14_preview
            try:
                self.assertEqual(dialog.table.rowCount(),1)
                self.assertEqual(dialog.table.item(0,3).text(),'1')
                self.action(dialog.kind,'select',2)
                self.assertEqual(dialog.table.item(0,6).text(),'X:001 Y:001 = 1 - BBT')
                self.action(dialog.strip_filter,'input','OTHER')
                self.assertEqual(dialog.table.rowCount(),0)
            finally:
                dialog.reject()

    def test_report_mismatch_guard_ignores_radio_filter_and_review_allows_export(self):
        from core.report_review import mismatch_rows
        txt,ids=self.fixture();txt.write_text(txt.read_text().replace('SM03','UNKNOWN'))
        ski=self.root/'final.ski';ski.write_text('RX1234-01,1,1\n')
        tab=self.tab(6)
        for field in ('vrs_txt_in','fvi_txt_in','ivs_txt_in','ivs_json_in','txt_in','strip_json_in','skipdata_in','ski_in'):getattr(tab,field).clear()
        tab.vrs_txt_in.setText(str(txt));tab.strip_json_in.setText(str(ids));tab.ski_in.setText(str(ski));tab.units_per_strip_in.setText('4');tab.xout_limit_in.setText('3')
        target=self.root/'report.xlsx';self.answers['save']=str(target)
        with patch('core.report_review.DATA_DIR',self.root):
            self.action(tab.btn_calc,'click')
            self.assertEqual(tab.summary['report_code_distribution'], {'UNKNOWN':1})
            self.action(tab.btn_code_preview,'click');dialog=tab.report_preview_dialog
            try:
                self.action(dialog.review_code,'input','SM03');self.action(dialog.review_note,'input','Checked original XML')
                dialog.unit_table.selectRow(0);self.action(dialog.classify_selected,'click')
                self.assertEqual(tab.summary['report_code_distribution'],{'SM03':1})
            finally:
                dialog.reject()
                for worker in list(getattr(dialog,'_live_workers',())):worker.stop();worker.wait(2000)
            # The export uses precisely the same row predicate as the filter.
            tab.radio_table_all.setChecked(True)
            tab.summary['per_strip_rows'][0]['final_xout']=2
            self.assertEqual(len(mismatch_rows(tab.summary)),1)
            self.assertFalse(tab.radio_table_mismatch.isChecked())
            self.action(tab.btn_export_excel,'click');self.assertFalse(target.exists())
            self.action(tab.radio_table_mismatch,'check',True)
            self.assertEqual(tab.strip_table.rowCount(),2) # mismatch + sum
            tab.summary['per_strip_rows'][0]['final_xout']=1;tab.refresh_result()
            self.assertEqual(tab.strip_table.rowCount(),1) # sum only, zero mismatches
            self.action(tab.btn_export_excel,'click');self.assertTrue(target.exists(),self.dialogs)

    def test_partial_collection_or_unknown_prevents_official_excel(self):
        tab=self.tab(6);self.answers['save']=str(self.root/'forbidden.xlsx')
        for complete,unknown in ((False,0),(True,1)):
            tab.summary={'collection_validation':{'enabled':True,'complete':complete},'report_code_distribution':{'UNKNOWN':unknown}}
            tab._report_input_snapshot=None
            self.action(tab.btn_export_excel,'click')
            self.assertFalse((self.root/'forbidden.xlsx').exists())
            self.assertIn('UNKNOWN',self.dialogs[-1][1]['text'])

    def test_report_unit_table_supports_browser_ctrl_and_shift_selection(self):
        table=W.QTableWidget(4,2,self.c.window);table.setProperty('dmt_multi_select',True)
        table.setSelectionMode(W.QAbstractItemView.ExtendedSelection);table.setSelectionBehavior(W.QAbstractItemView.SelectRows)
        for row in range(4):table.setItem(row,0,W.QTableWidgetItem(str(row)))
        table.show();self.app.processEvents()
        table.selectRow(0)
        self.action(table,'table',row=1,column=0,ctrl=True)
        self.assertEqual(sorted(self.c.widget(table)['selectedRows']),[0,1])
        self.action(table,'table',row=3,column=0,shift=True)
        self.assertEqual(sorted(self.c.widget(table)['selectedRows']),[1,2,3])

    def test_remote_revalidates_inherited_paths_and_locks_busy_inputs(self):
        tab=self.tab(6)
        for field in ('vrs_txt_in','fvi_txt_in','ivs_txt_in','ivs_json_in','txt_in','strip_json_in','skipdata_in','ski_in'):
            getattr(tab,field).clear()
        tab.vrs_txt_in.setText(str(self.root.parent/'outside-approved-folder.txt'))
        with patch.dict(os.environ,{'DMT_REMOTE_SESSION':'1','DMT_ALLOWED_ROOTS':json.dumps([str(self.root)])}):
            self.c.handle({'id':801,'method':'gui.action','args':{'id':self.c.register(tab.btn_calc),'action':'click'}})
            errors=[event for event in self.events if event.get('id')==801 and event.get('error')]
            self.assertTrue(errors)
            self.assertIn('허용',errors[0]['error'])
            with patch.object(self.c,'busy',return_value=True):
                self.c.handle({'id':802,'method':'gui.action','args':{'id':self.c.register(tab.units_per_strip_in),'action':'input','value':'999'}})
            self.assertTrue(any(event.get('id')==802 and 'error' in event for event in self.events))
            self.assertNotEqual(tab.units_per_strip_in.text(),'999')

    def test_cleanup_roots_use_current_process_settings_and_reject_remote(self):
        from ui.tabs.gathering_tab import GatheringModePage
        tab=self.tab(3)
        pages=tab.findChildren(GatheringModePage)
        for page in pages:
            if page.mode != 'AMI':
                page.ip_in.setText('101-102')
                page.path_in.setText('TEST_BACKUP')
        self.c.handle({'id':901,'method':'gui.cleanup-roots'})
        result=next(e['result'] for e in self.events if e.get('id')==901)
        self.assertEqual(len(result),6);self.assertEqual({r['mode'] for r in result},{'IVS','FVI','VRS'})
        self.assertTrue(all('TEST_BACKUP' in r['path'] for r in result))
        with patch.dict(os.environ,{'DMT_REMOTE_SESSION':'1'}):self.c.handle({'id':902,'method':'gui.cleanup-roots'})
        self.assertTrue(any(e.get('id')==902 and 'error' in e for e in self.events))

if __name__=='__main__':unittest.main()
