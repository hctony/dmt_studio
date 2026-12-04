from contextlib import closing
from datetime import datetime
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from core import strip_transfer, xml_followup
from core.yield_calc import calculate_yield_summary_by_process


class XmlFollowupTests(unittest.TestCase):
    def test_report_saves_keep_the_population_of_each_export(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'DMT_CACHE_DIR': folder + '/cache'}):
            summary = {'lot_id': 'RX-', 'total_strips': 2, 'total_units': 176,
                       'report_trace': {'selected_strip_ids': ['RX-0001', 'RX-0002']}}
            older = xml_followup.register_report_strips('MODEL', summary, r'D:\Backup\MODEL#0075.xlsx')
            summary['report_trace']['selected_strip_ids'] = ['RX-0002', 'RX-0003']
            newer = xml_followup.register_report_strips('MODEL', summary, r'D:\Backup\MODEL#0076.xlsx')
            self.assertNotEqual(older, newer)
            self.assertEqual(xml_followup.latest_job_id('model', 'rx-', xml_followup.REPORT_STRIP_JOB), newer)
            older_entry = xml_followup.read_job(older)
            self.assertEqual(older_entry['status'], 'report_saved')
            previous = json.loads(older_entry['baseline'])
            self.assertEqual(previous['report_file'], 'MODEL#0075.xlsx')
            self.assertEqual(previous['strip_ids'], ['RX-0001', 'RX-0002'])
            self.assertEqual(previous['strip_count'], 2)
            self.assertIsNone(xml_followup.claim())
            self.assertEqual(strip_transfer.report_filename('RX-', r'\\server\Backup\MODEL&0075'), 'MODEL#0075.xlsx')
            self.assertEqual(strip_transfer.report_filename('RX-', 'D:/Backup/BBT'), 'RX-_1차성적서.xlsx')

    def test_strip_transfer_checks_each_unique_strip_and_preserves_the_workbook(self):
        from openpyxl import Workbook

        ids = [f'RX-{i:04d}' for i in range(1, 8)]
        snapshot = strip_transfer.strip_list('MODEL', 'RX-', [*ids, ' rx-0001 '], total=7)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'transfer.xlsx'
            with closing(Workbook()) as book:
                book.active.title = 'Index'
                data = book.create_sheet('Gathering')
                book.active = data
                for row in (
                    ['Strip ID', None, None, 'D time', 'E time'],
                    [' rx-0001 ', None, None, datetime(2026, 12, 1, 9), 0],
                    ['RX-RX-0002', None, None, '09:00'],
                    ['RX0003', None, None, None, '09:15'],
                    ['RX-0004', None, None, ' ', None],
                    ['OTHER-0005', None, None, '09:00', '09:15'],
                    ['RX-0006', None, None, '09:00'],
                    ['RX-0006', None, None, None, '09:15'],
                    ['RX-0007'],
                    ['RX-0007', None, None, '09:00', '09:15'],
                ):
                    data.append(row)
                book.save(path)

            original = path.read_bytes()
            result = strip_transfer.compare_workbook(path, snapshot)
            self.assertEqual(result['sheet'], 'Gathering')
            self.assertEqual(result['sheets'], ['Index', 'Gathering'])
            self.assertEqual((result['matched'], result['missing_a'], result['blank_time']), (2, 1, 4))
            self.assertEqual(result['rows'], [
                ('RX-0002', 'blank_e', '3', '09:00', ''),
                ('RX-0003', 'blank_d', '4', '', '09:15'),
                ('RX-0004', 'blank_de', '5', '', ''),
                ('RX-0005', 'missing_a', '', '', ''),
                ('RX-0006', 'blank_e', '7', '09:00', ''),
                ('RX-0006', 'blank_d', '8', '', '09:15'),
            ])
            self.assertEqual(strip_transfer.compare_workbook(path, snapshot, 'Index')['missing_a'], 7)
            self.assertEqual(path.read_bytes(), original)

    def test_strip_transfer_reads_legacy_xls_times_and_short_rows(self):
        fixture = Path(__file__).with_name('fixtures') / 'strip-transfer.xls'
        snapshot = strip_transfer.strip_list('MODEL', 'TEST-', [f'TEST-{i:02d}' for i in range(1, 6)])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'Gathering.XLS'
            original = fixture.read_bytes()
            path.write_bytes(original)
            result = strip_transfer.compare_workbook(path, snapshot)
            self.assertEqual(result['sheets'], ['Gathering', 'IDs only'])
            self.assertEqual(result['sheet'], 'Gathering')
            self.assertEqual((result['matched'], result['missing_a'], result['blank_time']), (1, 1, 3))
            self.assertEqual(result['rows'], [
                ('TEST-02', 'blank_e', '3', '2026-01-02 08:30:00', ''),
                ('TEST-03', 'blank_d', '4', '', '08:45:00'),
                ('TEST-04', 'blank_de', '5', '', ''),
                ('TEST-05', 'missing_a', '', '', ''),
            ])
            ids_only = strip_transfer.compare_workbook(path, snapshot, 'IDs only')
            self.assertEqual(ids_only['rows'][0], ('TEST-01', 'blank_de', '1', '', ''))
            self.assertEqual(ids_only['missing_a'], 4)
            self.assertEqual(path.read_bytes(), original)

    def test_txt_only_population_and_high_rate_filter(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
            'DMT_CACHE_DIR': str(Path(folder) / 'cache'),
        }):
            root = Path(folder)
            txt = root / 'gather.txt'
            txt.write_text(
                '1,RX-,RX-01\nRX-,RX-01,1,1,T,SM03\nRX-,RX-01,2,1,T,9998\n'
                'RX-,RX-01,3,1,T,SM03\nRX-,RX-01,EOS\n'
                '1,RX-,RX-02\nRX-,RX-02,EOS\n', encoding='utf-8',
            )
            ski = root / 'result.ski'
            ski.write_text('RX-01,1,1\nRX-01,3,1\n')
            rpt = root / 'rpt'
            rpt.mkdir()
            (rpt / 'RX-01.rpt').write_text('X:001 Y:001 = 1 - BBT\n')
            summary = calculate_yield_summary_by_process([txt], [], [], [], None, 8, 7, rpt, ski, txt_first=True)
            self.assertEqual(summary['total_strips'], 2)
            self.assertEqual(summary['gross_total_units'], 16)
            self.assertEqual(summary['report_code_distribution'], {'OT14': 1, 'SM03': 1})
            self.assertEqual(summary['ot14_excluded_units'], 1)
            self.assertIn('RX-02', summary['xml_followup_evidence'])
            self.assertIsNone(xml_followup.enqueue('MODEL', summary, []))
            self.assertIsNone(xml_followup.enqueue('MODEL', summary, ['OT06 4.0%']))
            self.assertEqual(xml_followup.list_jobs(), [])
            previous = xml_followup.enqueue('MODEL', summary, ['SM03 6.67%'])
            self.assertEqual(xml_followup.enqueue('MODEL', summary, ['SM03 6.67%']), previous)
            newest = xml_followup.enqueue('OTHER', summary, ['SM03 6.67%'])
            self.assertEqual([row['id'] for row in xml_followup.list_jobs()], [newest, previous])
            self.assertEqual([row['id'] for row in xml_followup.list_jobs('model','rx')], [previous])
            self.assertIsNone(xml_followup.claim())
            xml_followup.request_images(previous)
            xml_followup.request_images(newest)
            first = xml_followup.claim()
            self.assertEqual(first['id'], previous)
            self.assertIsNone(xml_followup.claim())
            baseline = json.loads(first['baseline'])
            self.assertEqual(baseline['kind'], xml_followup.IMAGE_JOB)
            self.assertEqual(baseline['image_assignments'], {'RX-01': [[3, 1, 'SM03']]})
            self.assertEqual(baseline['strip_count'], 2)
            self.assertEqual(set(baseline['evidence']), {'RX-01'})
            xml_followup.cancel_images(previous)
            self.assertTrue(xml_followup.is_cancelling(previous))
            self.assertIsNone(xml_followup.claim())
            xml_followup.finish(previous, 'images_ready', {'image_counts': {'SM03': 1}}, {'records': [1]})
            cancelled = xml_followup.read_job(previous, include_xml=True)
            self.assertEqual(cancelled['status'], 'pending_images')
            self.assertEqual(cancelled['xml'], '')
            self.assertEqual(xml_followup.claim()['id'], newest)

    def test_recovery_defers_old_full_scans_and_preserves_completed_history(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'DMT_CACHE_DIR': folder + '/cache'}):
            baseline = {'strips': ['RX-01', 'RX-02'], 'units': 8, 'total_units': 16, 'scope': {},
                        'evidence': {'RX-01': {'width': 4, 'coords': [[1, 1]]}},
                        'high': ['SM03'], 'image_assignments': {'RX-01': [[1, 1, 'SM03']]}}
            with closing(xml_followup.connect()) as db, db:
                for identity, state, evidence in (
                    ('active', 'running', baseline),
                    ('queued', 'queued', {**baseline, 'high': []}),
                    ('completed', 'difference', baseline),
                ):
                    db.execute('INSERT INTO jobs VALUES(?,?,?,?,?,?,?,?,?)',
                               (identity, 'MODEL', 'RX-', 1, 1, state, json.dumps(evidence), '{}', ''))
            xml_followup.recover()
            self.assertEqual(xml_followup.read_job('queued')['status'], 'images_skipped')
            self.assertEqual(xml_followup.read_job('active')['status'], 'pending_images')
            completed = xml_followup.read_job('completed')
            self.assertEqual(completed['status'], 'difference')
            self.assertEqual(json.loads(completed['baseline']), baseline)
            self.assertIsNone(xml_followup.claim())
            xml_followup.request_images('active')
            self.assertEqual(xml_followup.claim()['id'], 'active')
            xml_followup.recover()
            self.assertEqual(xml_followup.read_job('active')['status'], 'pending_images')
            self.assertIsNone(xml_followup.claim())

    def test_vrs_final_code_uses_images_from_pending_xml_coordinate(self):
        from core.models import DefectRecord
        baseline = {'image_assignments': {'RX-01': [[1, 1, 'OT06']]},
                    'evidence': {'RX-01': {'width': 4}}}
        original = DefectRecord('RX-01','A','M','RX-','T','1','Unit','T','0','0',
                                '9998','9998','','F',0,0,0,0,'data.xml',['example.bmp'])
        selected = xml_followup.image_records(baseline, [original])
        self.assertEqual([record.ivs_1 for record in selected], ['OT06'])
        self.assertEqual(original.ivs_1, '9998')
        self.assertEqual(xml_followup.image_records(baseline, [original], require_source_code=True), [])

    def test_code_selection_remembers_report_counts_without_queuing_xml(self):
        counts = {'EN00': 1, 'SM03': 500, 'OT12': 499, 'EN02': 400, 'OT06': 600}
        summary = {'lot_id': 'TEST-', 'total_strips': 250, 'total_units': 5000,
                   'rework_scope': {'reuse_xml': True}}
        report = {'final_defects_by_code_including_bbt': {code: {'count': count} for code, count in counts.items()}}
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'DMT_CACHE_DIR': folder + '/cache'}):
            identity = xml_followup.register_code_selection('MODEL', summary, report)
            row = xml_followup.read_job(identity)
            baseline = json.loads(row['baseline'])
            self.assertEqual(row['status'], 'pending_images')
            self.assertEqual(baseline['kind'], xml_followup.CODE_IMAGE_JOB)
            self.assertEqual(baseline['scope'], {})
            self.assertEqual(xml_followup.image_codes(baseline), sorted(counts))
            self.assertEqual(xml_followup.image_report_counts(baseline), counts)
            self.assertNotIn('raw_image_code', baseline)
            self.assertNotIn('image_assignments', baseline)
            self.assertIsNone(xml_followup.claim())

    def test_report_codes_remain_requestable_without_coordinate_evidence(self):
        summary = {'lot_id': 'RX-', 'units_per_strip': 64, 'total_units': 64,
                   'report_trace': {'selected_strip_ids': ['RX-01'], 'groups': []}}
        report = {'final_defects_by_code_including_bbt': {'EN02': {'count': 4}}}
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'DMT_CACHE_DIR': folder + '/cache'}):
            jobs = (xml_followup.register_top('MODEL', summary, report),
                    xml_followup.enqueue('MODEL', summary, ['EN02 6.25%'], report=report))
            for identity in jobs:
                row = xml_followup.read_job(identity)
                baseline = json.loads(row['baseline'])
                self.assertEqual(row['status'], 'pending_images')
                self.assertEqual(baseline['image_assignments'], {})
                self.assertEqual(xml_followup.image_codes(baseline), ['EN02'])
            self.assertIsNone(xml_followup.claim())

    def test_top_three_uses_report_counts_and_waits_for_an_explicit_request(self):
        from core.report_trace import SKI_UNKNOWN_ALLOCATED

        summary = {'lot_id': 'RX-', 'units_per_strip': 88, 'total_units': 1000, 'report_trace': {
            'selected_strip_ids': ['RX-01'],
            'strips': {'RX-01': {'x_count': 22}},
            'groups': [{'strip_id': 'RX-01', 'code': code, 'coords': [[x, 1]], 'reason': reason}
                       for x, code, reason in ((1, '170', 'gather'), (2, 'EN00', 'gather'), (3, 'SM03', 'gather'),
                                               (4, 'SM04', 'gather'), (5, 'SM03', SKI_UNKNOWN_ALLOCATED),
                                               (6, '1111', 'gather'), (7, 'OT14', 'bbt'))]}}
        counts = {'170': 100, '1111': 70, 'EN00': 30, 'SM03': 5, 'SM04': 5, 'OT14': 110}
        report = {'total_units': 1000,
                  'final_defects_by_code_including_bbt': {code: {'count': n} for code, n in counts.items()}}
        from core.report_codes import high_rate_report_codes, ordered_report_codes
        self.assertEqual(high_rate_report_codes(report), [('EN00', 30)])
        self.assertEqual(dict(ordered_report_codes(report))['OT06'], 170)
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'DMT_CACHE_DIR': folder + '/cache'}):
            from openpyxl import load_workbook
            from core.export_excel import export_report_to_2xlsx

            path = Path(folder) / 'report.xlsx'
            result = export_report_to_2xlsx({**report, 'ng_units': 210}, '', str(path))
            self.assertTrue(result['success'], result)
            self.assertEqual(result['high_rate_codes'], ['EN00 3.0%'])
            workbook = load_workbook(path, read_only=True)
            try:
                sheet = workbook.active
                self.assertEqual(sheet['H7'].value, 'EN00 3.0%')
                self.assertEqual(sheet['H3'].value, 210)
                self.assertIn('OT06', [cell.value for cell in next(sheet.iter_rows(max_row=1))])
            finally:
                workbook.close()
            identity = xml_followup.register_top('MODEL', summary, report)
            self.assertEqual(xml_followup.register_top('MODEL', summary, report), identity)
            self.assertEqual(xml_followup.list_jobs()[0]['kind'], xml_followup.TOP_IMAGE_JOB)
            row = xml_followup.read_job(identity)
            self.assertEqual(row['status'], 'pending_images')
            baseline = json.loads(row['baseline'])
            self.assertEqual(baseline['ranking'], [['EN00', 30], ['SM03', 5], ['SM04', 5]])
            self.assertEqual(baseline['image_assignments'], {'RX-01': [[2, 1, 'EN00'], [3, 1, 'SM03'], [4, 1, 'SM04']]})
            self.assertIsNone(xml_followup.claim())
            xml_followup.request_images(identity)
            xml_followup.recover()
            self.assertEqual(xml_followup.claim()['id'], identity)
