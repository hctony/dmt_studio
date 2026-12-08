import csv
import io
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from dataclasses import asdict, replace
from core.nas_cache import ScanSftp,XmlStore
from core.nas import read_barcode_from_xml
from core.ivs import parse_ivs_xml,build_summary
from core.models import TrialContext,DefectRecord
from core.image_catalog import ImageCatalog


class LocalSftp:
    def __init__(self,root,latency=0):self.root=Path(root);self.reads=0;self.lists=0;self.stats=0;self.latency=latency
    def local(self,path):return self.root/str(path).lstrip('/')
    def open(self,path,mode='rb'):
        self.reads+=1;time.sleep(self.latency);return self.local(path).open(mode)
    def listdir_attr(self,path):
        self.lists+=1;time.sleep(self.latency)
        return [SimpleNamespace(filename=p.name,st_mode=p.stat().st_mode,st_mtime=p.stat().st_mtime,st_size=p.stat().st_size) for p in self.local(path).iterdir()]
    def stat(self,path):self.stats+=1;time.sleep(self.latency);return self.local(path).stat()
    def close(self):pass


class NasPerformanceTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name)
        self.file=self.root/'trial/1/one_ivs.xml';self.file.parent.mkdir(parents=True)
        self.file.write_text('<Root barcode="RX-01" rows="2" columns="2"><Unit>'+''.join(f'<P{i} unit_idx="{i}" ivs_1="SM03"/>' for i in range(4))+'</Unit></Root>')
        os.utime(self.file,(1000000000,1000000000));self.ctx=TrialContext('A','M','RX-','T','/trial')
    def session(self,namespace='test',latency=0):
        raw=LocalSftp(self.root,latency);s=ScanSftp(raw,XmlStore(namespace,self.root/'cache'));self.addCleanup(s.close);return s
    def test_scan_uses_xml_metadata_but_performs_zero_image_file_probes(self):
        s=self.session();s._dmt_lazy_images=True
        records=parse_ivs_xml('/trial/1/one_ivs.xml',s,self.ctx,'1')
        self.assertEqual(len(records),4);self.assertTrue(all(len(r.images)==3 for r in records))
        self.assertEqual(s.raw.reads,1);self.assertEqual(s.raw.stats,2);self.assertEqual(s.raw.lists,0)
    def test_xml_cache_survives_new_connection_and_keeps_same_summary(self):
        first=self.session();first._dmt_lazy_images=True;records=parse_ivs_xml('/trial/1/one_ivs.xml',first,self.ctx,'1');first.close()
        second=self.session();second._dmt_lazy_images=True;again=parse_ivs_xml('/trial/1/one_ivs.xml',second,self.ctx,'1')
        self.assertEqual(build_summary(records,4),build_summary(again,4));self.assertEqual(second.raw.reads,0)
        self.assertEqual(second.metrics['xml_cache_hits'],1)
        self.assertEqual(read_barcode_from_xml('/trial/1/one_ivs.xml',second),'RX-01')
    def test_changed_deleted_and_force_read_never_use_old_xml_body(self):
        first=self.session();self.assertEqual(read_barcode_from_xml('/trial/1/one_ivs.xml',first),'RX-01');first.close()
        self.file.write_text('<Root barcode="RX-02"/>');os.utime(self.file,(1000000100,1000000100))
        second=self.session();self.assertEqual(read_barcode_from_xml('/trial/1/one_ivs.xml',second),'RX-02');self.assertEqual(second.raw.reads,1);second.close()
        forced=self.session();forced.bypass_xml_cache=True
        self.assertEqual(read_barcode_from_xml('/trial/1/one_ivs.xml',forced),'RX-02');self.assertEqual(forced.raw.reads,1);forced.close()
        self.file.unlink();deleted=self.session();self.assertIsNone(read_barcode_from_xml('/trial/1/one_ivs.xml',deleted))
    def test_cache_is_isolated_by_nas_identity_and_recovers_from_corrupt_database(self):
        first=self.session('one');read_barcode_from_xml('/trial/1/one_ivs.xml',first);first.close()
        other=self.session('two');read_barcode_from_xml('/trial/1/one_ivs.xml',other);self.assertEqual(other.raw.reads,1);other.close()
        # A separate broken store must fall back to a direct NAS read.
        bad=self.root/'broken';bad.mkdir();(bad/'nas-xml.sqlite').write_bytes(b'not a sqlite database')
        s=ScanSftp(LocalSftp(self.root),XmlStore('one',bad));self.addCleanup(s.close)
        self.assertEqual(read_barcode_from_xml('/trial/1/one_ivs.xml',s),'RX-01')
    def test_images_resolve_actual_extension_only_when_requested_with_one_folder_listing(self):
        folder=self.root/'trial/1/Unit/U1/FC';folder.mkdir(parents=True)
        names = ('P0_SUB2.JPG', 'p0.jpg', 'p0_Sub1.JPEG')
        for name in names:
            (folder / name).write_bytes(b'image')
        s=self.session()
        for suffix, name in zip(('_Sub2', '', '_Sub1'), names):
            self.assertEqual(s.resolve_image('/trial/1/Unit/U1/FC/p0'+suffix+'.bmp'),
                             '/trial/1/Unit/U1/FC/' + name)
        self.assertEqual(s.raw.lists,1);self.assertEqual(s.raw.stats,0)
    def test_mid_read_file_change_is_not_persisted(self):
        s=self.session();original=s.raw.open
        def opened(path,mode):
            file=original(path,mode);os.utime(self.file,(1000000200,1000000200));return file
        s.raw.open=opened;s.read_xml('/trial/1/one_ivs.xml');s.close()
        again=self.session();again.read_xml('/trial/1/one_ivs.xml');self.assertEqual(again.raw.reads,1)
    def test_cache_cannot_bypass_cancellation_or_cache_currently_written_xml(self):
        from core.cancellation import OperationCancelled
        first=self.session();first.read_xml('/trial/1/one_ivs.xml');first.close()
        stopped=self.session();stopped.should_stop=lambda:True
        with self.assertRaises(OperationCancelled):stopped.read_xml('/trial/1/one_ivs.xml')
        os.utime(self.file,None);live=self.session();live.read_xml('/trial/1/one_ivs.xml');live.close()
        again=self.session();again.read_xml('/trial/1/one_ivs.xml');self.assertEqual(again.raw.reads,1)

    def test_real_worker_counts_all_units_and_exports_cold_and_warm_scan_metrics(self):
        from workers.ivs_workers import IvsScanThread
        payloads=[]
        for run in range(2):
            s=self.session();worker=IvsScanThread('M','RX-',units_per_strip=4);results=[];errors=[]
            worker.finished.connect(results.append);worker.failed.connect(errors.append)
            with patch('workers.ivs_workers.connect',return_value=(SimpleNamespace(close=lambda:None),s)),patch('workers.ivs_workers.list_lot_trials',return_value=[self.ctx]),patch('workers.ivs_workers.load_valid_bundle_indexes',return_value={1}):worker.run()
            self.assertEqual(errors,[]);payloads.append(results[0])
        self.assertEqual(payloads[0]['summary'],payloads[1]['summary'])
        self.assertEqual(payloads[1]['population']['total_units'],4)
        self.assertEqual(payloads[0]['scan_metrics']['xml_reads'],1)
        self.assertEqual(payloads[1]['scan_metrics']['xml_reads'],0)
        self.assertEqual(payloads[1]['scan_metrics']['xml_cache_hits'],1)

    def test_large_xml_prefetch_has_a_bounded_request_count(self):
        self.file.write_bytes(b'<Root>'+b' '*300000+b'</Root>');os.utime(self.file,(1000000000,1000000000))
        s=self.session();calls=[]
        class File(io.BytesIO):
            def prefetch(self,**kwargs):calls.append(kwargs)
        s.raw.open=lambda *args:File(self.file.read_bytes())
        self.assertEqual(len(s.read_xml('/trial/1/one_ivs.xml')),self.file.stat().st_size)
        self.assertEqual(calls,[{'file_size':self.file.stat().st_size,'max_concurrent_requests':4}])

    def test_four_separate_connections_share_cache_without_sharing_sftp_or_sqlite_handles(self):
        from concurrent.futures import ThreadPoolExecutor
        def read_one(_):
            s=ScanSftp(LocalSftp(self.root),XmlStore('parallel',self.root/'parallel-cache'))
            try:return read_barcode_from_xml('/trial/1/one_ivs.xml',s)
            finally:s.close()
        with ThreadPoolExecutor(max_workers=4) as pool:self.assertEqual(list(pool.map(read_one,range(4))),['RX-01']*4)
        warm=ScanSftp(LocalSftp(self.root),XmlStore('parallel',self.root/'parallel-cache'));self.addCleanup(warm.close)
        self.assertEqual(read_barcode_from_xml('/trial/1/one_ivs.xml',warm),'RX-01');self.assertEqual(warm.raw.reads,0)

    def test_image_lookup_reads_only_latest_target_xml_in_full(self):
        from core.xml_image_lookup import lookup_images

        latest = TrialContext('B', 'M', 'RX-', '6', '/latest')
        for name, barcode, stamp, idx, code in (
            ('3/front_ivs.xml', 'RX-01', 1000000040, 0, '9998'),
            ('3/back_ivs.xml', 'RX-01', 1000000020, 1, 'OT06'),
            ('4/unrelated_ivs.xml', 'RX-02', 1000000050, 0, 'SM03'),
        ):
            file = self.root / 'latest' / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(f'<Root barcode="{barcode}"><Unit><P0 unit_idx="{idx}" ivs_1="{code}"/>'
                            '<P1 unit_idx="3" ivs_1="SM03"/></Unit>' + ' ' * 20000 + '</Root>')
            os.utime(file, (stamp, stamp))
        baseline = {'scope': {}, 'high': ['OT06'], 'evidence': {'RX-01': {'width': 4}},
                    'image_assignments': {'RX-01': [[1, 1, 'OT06'], [2, 1, 'OT06']]}}
        with patch('core.xml_image_lookup.list_lot_trials', return_value=[self.ctx, latest]), patch(
                'core.xml_image_lookup.load_valid_bundle_indexes', return_value={1, 3, 4}):
            cold = self.session()
            with patch.object(cold.raw, 'open', wraps=cold.raw.open) as opened:
                records, details = lookup_images(cold, 'M', 'RX-', baseline, lambda: False, lambda *_: None)
            self.assertEqual({record['source_xml'] for record in records},
                             {'/latest/3/front_ivs.xml', '/latest/3/back_ivs.xml'})
            self.assertEqual([record['ivs_1'] for record in records], ['OT06', 'OT06'])
            self.assertEqual(details['image_counts'], {'OT06': 2})
            self.assertEqual(details['scan_metrics']['xml_reads'], 2)
            self.assertEqual(details['scan_metrics']['barcode_bytes'], 3 * 16 * 1024)
            self.assertEqual({call.args[0] for call in opened.call_args_list},
                             {'/latest/3/front_ivs.xml', '/latest/3/back_ivs.xml', '/latest/4/unrelated_ivs.xml'})
            cold.close()

            warm = self.session()
            again, details = lookup_images(warm, 'M', 'RX-', baseline, lambda: False, lambda *_: None)
            self.assertEqual(again, records)
            self.assertEqual(warm.raw.reads, 0)
            self.assertEqual(details['scan_metrics']['barcode_cache_hits'], 3)

    def test_newer_fc_only_strip_does_not_use_old_defect_images(self):
        from core.xml_image_lookup import lookup_images

        file = self.root / 'trial/2/2_fc.xml'
        file.parent.mkdir()
        file.write_text('<Root barcode="RX-01"/>', encoding='utf-16')
        os.utime(file, (1000000040, 1000000040))
        baseline = {'scope': {}, 'high': ['SM03'], 'evidence': {'RX-01': {'width': 4}},
                    'image_assignments': {'RX-01': [[1, 1, 'SM03']]}}
        sftp = self.session()
        with patch('core.xml_image_lookup.list_lot_trials', return_value=[self.ctx]), patch(
                'core.xml_image_lookup.load_valid_bundle_indexes', return_value={1, 2}):
            records, details = lookup_images(sftp, 'M', 'RX-', baseline, lambda: False, lambda *_: None)
        self.assertEqual(records, [])
        self.assertEqual(details['image_unmatched_strips'], ['RX-01'])
        self.assertEqual(details['scan_metrics']['xml_reads'], 0)
        self.assertEqual(details['scan_metrics']['barcode_reads'], 1)

    def test_barcode_free_bc_uses_paired_fc_in_scan_and_image_lookup(self):
        import json
        from PySide6.QtGui import QColor, QImage
        from PySide6.QtWidgets import QApplication
        from core.xml_image_lookup import iter_image_samples, lookup_images
        from workers.ivs_workers import FollowupImageDownloadThread, IvsScanThread, StripDefectSearchThread

        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)
        trial = '/data/AFVI2/M/RX-/4'
        root = self.root / trial.lstrip('/')
        expected = {}
        for folder, strip, unit in (('0269', 'RX-0109', 7), ('0270', 'RX-0502', 15)):
            local = root / folder
            photos = local / f'Unit/U{unit}/BC'
            photos.mkdir(parents=True)
            front = local / f'S{folder}_FC_IVS.xml'
            if folder == '0269':
                front_points = '<U2 mergecnt="0" defectcnt="0"><P0 unit_idx="1" ivs_1="0"/></U2>'
                # The matching FC_IVS header takes priority over separate folder metadata.
                (local / f'S{folder}_fc.xml').write_text('<Root barcode="RX-OLD"/>', encoding='utf-16')
                back_points = ''.join(f'<P{i} unit_idx="{unit}" ivs_1="EN02" def_side="B" '
                                      f'img_merge_idx="1" img_pt_y="{i * 10}"/>'
                                      for i in (1, 2))
            else:
                front_points = f'<P0 unit_idx="{unit}" ivs_1="SM03" def_side="F"/>'
                back_points = f'<P1 unit_idx="{unit}" ivs_1="EN02" img_merge_idx="1"/>'
            front.write_text(f'<Root barcode=" {strip.lower()} "><Unit>{front_points}</Unit></Root>')
            back = local / f'S{folder}_BC_IVS.xml'
            back.write_text(f'<Root><Unit><U{unit + 1}>{back_points}</U{unit + 1}></Unit></Root>')
            os.utime(front, (1000000000, 1000000000))
            os.utime(back, (1050000000, 1050000000))
            for suffix, color in zip(('_Sub2', '', '_Sub1'), ('red', 'green', 'blue')):
                image = QImage(64, 64, QImage.Format_RGB32)
                image.fill(QColor(color))
                self.assertTrue(image.save(str(photos / f'p1{suffix}.bmp')))
            expected[strip] = (str(unit), f'{trial}/{folder}/{back.name}')
        (root / 'bundle.ini').write_text('ViaMCName=AFVI2\nIndex=269,270\n')
        baseline = {'scope': {'enabled': True, 'date': '2002-01-01'}, 'high': ['EN02'],
                    'image_assignments': {'RX-0109': [[8, 1, 'EN02']], 'RX-0502': [[16, 1, 'EN02']]},
                    'evidence': {strip: {'width': 16} for strip in expected}}
        ssh = SimpleNamespace(close=lambda: None)
        payloads, failures = [], []
        with patch('core.nas.NAS_ROOT', '/data'), patch('core.nas.MACHINES', ['AFVI2']), patch(
                'workers.ivs_workers.connect', side_effect=lambda **options: (ssh, self.session())):
            scan = IvsScanThread('M', 'RX-', units_per_strip=64, verification_scope={})
            scan.finished.connect(payloads.append)
            scan.failed.connect(failures.append)
            scan.run()
            self.assertEqual(failures, [])
            scan_results, = payloads
            self.assertEqual(scan_results['population']['strip_ids'], sorted(expected))
            self.assertTrue(scan_results['strip_history']['complete'])
            self.assertEqual(len(scan_results['records']), 4)
            self.assertEqual(scan_results['summary']['total_defect_units_excluding_rework_dummy'], 2)
            self.assertEqual({rec['strip_id']: (rec['unit_idx'], rec['source_xml'])
                              for rec in scan_results['records'] if rec['face'] == 'BC'}, expected)

            detail = StripDefectSearchThread('M', 'RX-', 'RX-0502')
            detail.finished.connect(payloads.append)
            detail.failed.connect(failures.append)
            detail.run()
            self.assertEqual(failures, [])
            self.assertEqual({rec['strip_id'] for rec in payloads[-1]['nas_defects']}, {'RX-0502'})
            self.assertIn('BC', {rec['face'] for rec in payloads[-1]['nas_defects']})

            queue_sftp = self.session()
            found, details = lookup_images(queue_sftp, 'M', 'RX-', baseline, lambda: False, lambda *_: None)
            self.assertEqual(details['image_counts'], {'EN02': 2})
            self.assertEqual(details['image_unmatched_strips'], [])
            self.assertEqual({rec['strip_id']: (rec['unit_idx'], rec['source_xml']) for rec in found}, expected)

            for mode, plan, cached in (
                    ('report', baseline, False), ('raw', {**baseline, 'raw_image_code': 'EN02'}, False),
                    ('cached', baseline, True)):
                with self.subTest(mode=mode):
                    job = {'model': 'M', 'lot': 'RX-', 'id': 'previous', 'xml': cached}
                    worker = FollowupImageDownloadThread({}, {'EN02': 2}, self.root / mode,
                                                         job=job, baseline=plan)
                    worker.failed.connect(failures.append)
                    with patch('core.xml_followup.read_job', return_value={'xml': json.dumps(scan_results)}), patch(
                            'core.xml_image_lookup.iter_image_samples', wraps=iter_image_samples) as cold_lookup:
                        if cached:
                            cold_lookup.return_value = ()
                        worker.run()
                    self.assertEqual(failures, [])
                    self.assertEqual({row['strip_id']: (row['unit_idx'], row['source_xml'])
                                      for row in worker.source_rows}, expected)
                    self.assertTrue(all(row['face'] == 'BC' and '/BC/' in row['light_0_path']
                                        for row in worker.source_rows))
                    self.assertEqual({row['light_0_path'] for row in worker.source_rows},
                                     {f'{trial}/0269/Unit/U7/BC/p1_Sub2.bmp',
                                      f'{trial}/0270/Unit/U15/BC/p1_Sub2.bmp'})
                    self.assertEqual(len(list((self.root / mode).rglob('*.bmp'))), 6)

    def test_bga_download_joins_unit_barcodes_and_stops_after_the_requested_originals(self):
        from PySide6.QtGui import QColor, QImage
        from workers.ivs_workers import FollowupImageDownloadThread

        model, lot = '7A66-QA', 'QABGA23'
        trial = self.root / f'data/AFVI2/{model}/{lot}/4'
        for index, barcode in enumerate(('U5', 'U3', lot+'_U1', lot+'_OTHER'), start=1):
            folder = f'{index:04d}'
            bundle = trial / folder
            photos = bundle / 'Unit/U7/BC'
            photos.mkdir(parents=True)
            (bundle / f'S{folder}_FC_IVS.xml').write_text(f'<Root barcode="{barcode}"/>')
            (bundle / f'S{folder}_BC_IVS.xml').write_text(
                '<Root><Unit><P1 unit_idx="7" ivs_1="EN02" img_merge_idx="1"/></Unit></Root>')
            for suffix, color in zip(('_Sub2', '', '_Sub1'), ('red', 'green', 'blue')):
                image = QImage(16, 16, QImage.Format_RGB32)
                image.fill(QColor(color))
                self.assertTrue(image.save(str(photos / f'p1{suffix}.bmp')))
            os.utime(bundle, (1000000000+index, 1000000000+index))

        saved, failures = [], []
        worker = FollowupImageDownloadThread(
            {}, {'EN02':2}, self.root/'bga-images', job={'model':model, 'lot':lot},
            baseline={'raw_image_code':'EN02', 'bga_unit_barcodes':{'U1','U3','U5'}}, save_sources=False,
        )
        worker.completed.connect(lambda result, cancelled: saved.append((result,cancelled)))
        worker.failed.connect(failures.append)
        with patch('core.nas.NAS_ROOT', '/data'), patch('core.nas.MACHINES', ['AFVI2']), patch(
                'workers.ivs_workers.connect', return_value=(SimpleNamespace(close=lambda:None), self.session())):
            worker.run()
        self.assertEqual(failures, [])
        self.assertEqual(saved, [({'EN02':2}, False)])
        self.assertEqual({row['strip_id'] for row in worker.source_rows}, {lot+'_U1','U3'})
        self.assertEqual({row['face'] for row in worker.source_rows}, {'BC'})
        self.assertEqual(len(list(worker.directory.rglob('*.bmp'))), 6)
        self.assertEqual(list(worker.directory.rglob('*.csv')), [])
        self.assertFalse(any('/0001/' in xml for xml in worker.xml_checked))

    def test_bc_barcode_fallback_checks_same_folder_and_preserves_explicit_identity(self):
        for folder, barcode in (('1', 'RX-02'), ('2', '')):
            local = self.root / 'trial' / folder
            local.mkdir(exist_ok=True)
            (local / 'back_ivs.xml').write_text(f'<Root barcode="{barcode}"><Unit>'
                                               '<P0 unit_idx="1" ivs_1="EN02" def_side="B"/></Unit></Root>')
        (self.root / 'trial/1/1_fc.xml').write_text('<Root barcode="RX-01"/>')
        session = self.session()
        session._dmt_lazy_images = True
        explicit, = parse_ivs_xml('/trial/1/back_ivs.xml', session, self.ctx, '1', barcode_hint='RX-01')
        unknown, = parse_ivs_xml('/trial/2/back_ivs.xml', session, self.ctx, '2')
        self.assertEqual((explicit.strip_id, unknown.strip_id), ('RX-02', 'UNKNOWN'))

    def test_download_saves_three_original_files_per_complete_set_and_stops_at_quantity(self):
        from PySide6.QtGui import QColor, QImage
        from PySide6.QtWidgets import QApplication
        from workers.ivs_workers import FollowupImageDownloadThread

        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)
        base = DefectRecord('RX-01', 'A', 'M', 'RX-', 'T', '1', 'Unit', 'FC', '0', '0',
                            'SM03', 'SM03', '', 'F', 0, 0, 0, 0, 'data.xml', [])
        candidates = []
        skipped = self.root / 'lighting'
        skipped.mkdir()
        colors = ['red', 'green', 'blue']
        for index in range(4):
            images = [f'/lighting/p{index}{suffix}.bmp' for suffix in ('_Sub2', '', '_Sub1')]
            candidates.append(replace(base, images=images, img_merge_idx=str(index)))
            for path, color in zip(images[:2] if index == 0 else images, colors):
                image = QImage(128, 128, QImage.Format_RGB32)
                image.fill(QColor(color))
                self.assertTrue(image.save(str(self.root / path.lstrip('/'))))
        sftp = self.session()
        worker = FollowupImageDownloadThread({'SM03': candidates, 'OT12': [replace(candidates[0], ivs_1='OT12')]},
                                            {'SM03': 2, 'OT12': 1}, self.root / 'export')
        counts, errors = [], []
        worker.completed.connect(lambda saved, cancelled: counts.append((saved, cancelled)))
        worker.failed.connect(errors.append)
        with patch('workers.ivs_workers.connect', return_value=(SimpleNamespace(close=lambda: None), sftp)):
            worker.run()
        self.assertEqual(errors, [])
        self.assertEqual(counts, [({'SM03': 2, 'OT12': 0}, False)])
        self.assertEqual(sftp.raw.reads, 6)
        with worker.source_index.open(encoding='utf-8-sig', newline='') as file:
            rows = list(csv.DictReader(file))
        self.assertEqual([row['light'] for row in rows], ['0', '1', '2'] * 2)
        self.assertEqual(len(list(worker.directory.rglob('*.bmp'))), 6)
        for row in rows:
            file = worker.directory / row['output_file']
            source = self.root / row['original_image'].lstrip('/')
            self.assertEqual(file.read_bytes(), source.read_bytes())
            self.assertIn(f"_LIGHT_{row['light']}", file.name)

    def test_cold_download_stops_before_other_trials_and_machines(self):
        from PySide6.QtGui import QColor, QImage
        from PySide6.QtWidgets import QApplication
        from workers.ivs_workers import FollowupImageDownloadThread

        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)
        lot_dir = self.root / 'data/AFVI1/M/RX-'
        newest = lot_dir / '9/2'
        newest.mkdir(parents=True)
        (lot_dir / '1').mkdir()
        (lot_dir / '9/1').mkdir()
        (self.root / 'data/AFVI2/M/RX-/1').mkdir(parents=True)
        (lot_dir / '9/bundle.ini').write_text('ViaMCName=AFVI1\nIndex=1,2\n')
        (newest / 'sample_ivs.xml').write_text('<Root barcode="RX-01"><Unit><P0 unit_idx="0" ivs_1="SM03"/></Unit></Root>')
        photos = newest / 'Unit/U0/FC'
        photos.mkdir(parents=True)
        for suffix, color in zip(('_Sub2', '', '_Sub1'), ('red', 'green', 'blue')):
            image = QImage(64, 64, QImage.Format_RGB32)
            image.fill(QColor(color))
            self.assertTrue(image.save(str(photos / f'p0{suffix}.bmp')))
        for path, stamp in ((lot_dir / '1', 1000000000), (lot_dir / '9/1', 1000000000),
                            (lot_dir / '9', 1000000400), (newest, 1000000400)):
            os.utime(path, (stamp, stamp))

        baseline = {'scope': {}, 'evidence': {'RX-01': {'width': 4}},
                    'image_assignments': {'RX-01': [[1, 1, 'SM03']]}}
        job = {'model': 'M', 'lot': 'RX-'}
        session = self.session()
        worker = FollowupImageDownloadThread({}, {'SM03': 1}, self.root / 'export',
                                            job=job, baseline=baseline)
        saved, errors = [], []
        worker.completed.connect(lambda counts, _: saved.append(counts))
        worker.failed.connect(errors.append)
        with patch('core.nas.NAS_ROOT', '/data'), patch('core.nas.MACHINES', ['AFVI1', 'AFVI2']), patch(
                'workers.ivs_workers.connect', return_value=(SimpleNamespace(close=lambda: None), session)), patch.object(
                session.raw, 'listdir_attr', wraps=session.raw.listdir_attr) as listed, patch.object(
                session.raw, 'stat', wraps=session.raw.stat) as stats:
            worker.run()
        self.assertEqual(errors, [])
        self.assertEqual(saved, [{'SM03': 1}])
        visited = {call.args[0] for call in listed.call_args_list + stats.call_args_list}
        self.assertFalse(any('AFVI2' in p or '/RX-/1' in p or '/RX-/9/1' in p for p in visited), visited)
        self.assertEqual(len(list((self.root / 'export').rglob('*.bmp'))), 3)

    def test_selected_code_uses_literal_xml_evidence_and_stops_at_quota(self):
        from PySide6.QtGui import QColor, QImage
        from PySide6.QtWidgets import QApplication
        from workers.ivs_workers import FollowupImageDownloadThread

        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)
        trial = self.root / 'data/AFVI2/M/RX-/4'
        (trial / '1').mkdir(parents=True)
        (trial / 'bundle.ini').write_text('ViaMCName=AFVI2\nIndex=1,269,270,271,272\n')
        (self.root / 'data/AFVI3/M/RX-/9').mkdir(parents=True)
        for number, barcode, code in ((272, 'RX-ANOTHER-0509', 'OT06'), (271, 'RX-0508', '170'),
                                       (270, 'RX-0507', ''), (269, 'RX-0509', 'ot06')):
            folder = trial / f'{number:04d}'
            photos = folder / 'Unit/U13/FC'
            photos.mkdir(parents=True)
            (folder / 'sample_ivs.xml').write_text(
                f'<Root barcode="{barcode}"><Unit><P7 unit_idx="13" ivs_1="{code}" code_main="OT06" '
                'img_merge_idx="1" def_side="F" img_pt_x="17.5"/></Unit></Root>' if code else '<invalid')
            for name, color in zip(('p1_Sub2.BMP', 'p1.bmp', 'p1_Sub1.bmp'), ('red', 'green', 'blue')):
                image = QImage(64, 64, QImage.Format_RGB32)
                image.fill(QColor(color))
                self.assertTrue(image.save(str(photos / name)))
            os.utime(folder, (1000000000 + number, 1000000000 + number))
        os.utime(trial / '1', (1000000000, 1000000000))

        baseline = {'scope': {}, 'code_counts': {'OT06': 400}, 'raw_image_code': 'OT06'}
        job = {'model': 'M', 'lot': 'RX-'}
        session = self.session()
        worker = FollowupImageDownloadThread({}, {'OT06': 1}, self.root / 'export',
                                             job=job, baseline=baseline)
        saved, errors = [], []
        worker.completed.connect(lambda counts, _cancelled: saved.append(counts))
        worker.failed.connect(errors.append)
        with patch('core.nas.NAS_ROOT', '/data'), patch('core.nas.MACHINES', ['AFVI2', 'AFVI3']), patch(
                'workers.ivs_workers.connect', return_value=(SimpleNamespace(close=lambda: None), session)), patch.object(
                session.raw, 'open', wraps=session.raw.open) as opened, patch.object(
                session.raw, 'listdir_attr', wraps=session.raw.listdir_attr) as listed, patch.object(
                session.raw, 'stat', wraps=session.raw.stat) as stats:
            worker.run()
        self.assertEqual(errors, [])
        self.assertEqual(saved, [{'OT06': 1}])
        sample = '/data/AFVI2/M/RX-/4/0269'
        photo_paths = [call.args[0] for call in opened.call_args_list if call.args[0].lower().endswith('.bmp')]
        self.assertEqual(photo_paths, [f'{sample}/Unit/U13/FC/{name}' for name in ('p1_Sub2.BMP', 'p1.bmp', 'p1_Sub1.bmp')])
        visited = {call.args[0] for call in listed.call_args_list + stats.call_args_list}
        self.assertFalse(any('AFVI3' in p or '/RX-/4/1' in p for p in visited), visited)
        self.assertEqual(len(worker.xml_checked), 4)
        self.assertEqual(worker.xml_failed, {'/data/AFVI2/M/RX-/4/0270/sample_ivs.xml'})
        with worker.source_index.open(encoding='utf-8-sig', newline='') as file:
            rows = list(csv.DictReader(file))
        self.assertEqual([row['original_image'] for row in rows], photo_paths)
        for row in rows:
            output = worker.directory / row['output_file']
            original = self.root / row['original_image'].lstrip('/')
            self.assertIn('RX-0509_U13_FC_p1_AFVI2_T4_0269', output.name)
            self.assertEqual(output.suffix, original.suffix)
            self.assertEqual(output.read_bytes(), original.read_bytes())
            self.assertEqual(row['source_xml'], f'{sample}/sample_ivs.xml')
            self.assertEqual(row['ivs_1'], 'ot06')
            self.assertEqual(row['xml_element'], 'P7')
            self.assertEqual(row['img_pt_x'], '17.5')

    def test_report_download_includes_original_bc_code_outside_the_report_coordinates(self):
        import json
        from PySide6.QtGui import QColor, QImage
        from PySide6.QtWidgets import QApplication
        from core import xml_followup
        from workers.ivs_workers import FollowupImageDownloadThread

        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)
        trial = '/data/AFVI1/M/RX-/9'
        folder = self.root / trial.lstrip('/') / '1'
        folder.mkdir(parents=True)
        (folder.parent / 'bundle.ini').write_text('ViaMCName=AFVI1\nIndex=1\n')
        front = f'{trial}/1/S0001_FC_IVS.xml'
        back = f'{trial}/1/S0001_BC_IVS.xml'
        (folder / 'S0001_FC_IVS.xml').write_text('<Root barcode="RX-01"><Unit>'
            '<P0 unit_idx="0" ivs_1="CP08"/><P1 unit_idx="1" ivs_1="EN02"/></Unit></Root>')
        (folder / 'S0001_BC_IVS.xml').write_text('<Root barcode="0000"><Unit>'
            '<P2 unit_idx="2" ivs_1="EN02" def_side="B"/><P3 unit_idx="3" ivs_1="EN02" def_side="B"/></Unit></Root>')
        old_candidates = []
        for unit in range(4):
            face = 'BC' if unit >= 2 else 'FC'
            source = back if face == 'BC' else front
            pictures = folder / f'Unit/U{unit}/{face}'
            pictures.mkdir(parents=True)
            filenames = ['p0_Sub2.bmp', 'p0.bmp', 'p0_Sub1.bmp']
            for name in filenames[:2] if unit == 2 else filenames:
                image = QImage(64, 64, QImage.Format_RGB32)
                image.fill(QColor('red'))
                self.assertTrue(image.save(str(pictures / name)))
            old_candidates.append(DefectRecord(
                'RX-01', 'AFVI1', 'M', 'RX-', '9', '1', 'Unit', face, str(unit), '0',
                'EN02', '', '', face[0], 0, 0, 0, 0, source,
                [f'{trial}/1/Unit/U{unit}/{face}/{name}' for name in filenames]))
        payload = json.dumps({'schema': 'dmt-studio-ivs-v1', 'records': [asdict(record) for record in old_candidates]})
        baseline = {'kind': xml_followup.TOP_IMAGE_JOB, 'scope': {}, 'evidence': {'RX-01': {'width': 4}},
                    'image_assignments': {'RX-01': [[1, 1, 'EN02'], [2, 1, 'EN02'], [3, 1, 'EN02']]}}
        session = self.session()
        worker = FollowupImageDownloadThread({}, {'EN02': 3}, self.root / 'export',
                                             job={'id': 'old', 'model': 'M', 'lot': 'RX-', 'xml': True}, baseline=baseline)
        saved, errors = [], []
        worker.completed.connect(lambda counts, _cancelled: saved.append(counts))
        worker.failed.connect(errors.append)
        with patch('core.nas.NAS_ROOT', '/data'), patch('core.nas.MACHINES', ['AFVI1']), patch(
                'core.xml_followup.read_job', return_value={'xml': payload}), patch(
                'workers.ivs_workers.connect', return_value=(SimpleNamespace(close=lambda: None), session)), patch.object(
                session.raw, 'open', wraps=session.raw.open) as opened:
            worker.run()
        self.assertEqual(errors, [])
        self.assertEqual(saved, [{'EN02': 2}])
        self.assertEqual(worker.checked, {'EN02': 3})
        self.assertEqual(worker.unavailable, {'EN02': 1})
        self.assertEqual(worker.bc_xml_checked, {back})
        self.assertEqual(worker.bc_checked, {'EN02': 2})
        self.assertEqual(worker.bc_saved, {'EN02': 1})
        self.assertEqual(worker.report_matched, {'EN02': 1})
        photo_paths = [call.args[0] for call in opened.call_args_list if call.args[0].endswith('.bmp')]
        self.assertEqual(len(photo_paths), 6)
        self.assertTrue(all('/U1/FC/' in path or '/U3/BC/' in path for path in photo_paths))
        outputs = list((self.root / 'export' / 'EN02').glob('*.bmp'))
        self.assertEqual(len(outputs), 6)
        self.assertEqual([(row['source_xml'], row['unit_idx'], row['report_coordinate_match'])
                          for row in worker.source_rows[::3]], [(front, '1', 'yes'), (back, '3', 'no')])

        manual = FollowupImageDownloadThread({}, {'EN02': 2}, self.root / 'manual',
                                             job={'model': 'M', 'lot': 'RX-'},
                                             baseline={**baseline, 'raw_image_code': 'EN02'})
        with patch('core.nas.NAS_ROOT', '/data'), patch('core.nas.MACHINES', ['AFVI1']), patch(
                'workers.ivs_workers.connect', return_value=(SimpleNamespace(close=lambda: None), self.session())):
            manual.run()
        self.assertEqual(sorted(row['unit_idx'] for row in manual.source_rows[::3]), ['1', '3'])

    def test_original_folder_mode_saves_both_faces_without_any_defect_xml(self):
        from PySide6.QtGui import QColor, QImage
        from workers.ivs_workers import FollowupImageDownloadThread

        for folder_name in ('AFVI2/M/RX-/4/0269/Unit/U15/BC', 'AFVI1/M/RX-/9/0162/Unit/U13/FC'):
            folder = self.root / 'data' / folder_name
            folder.mkdir(parents=True)
            for name, color in zip(('p1_Sub2.BMP', 'p1.jpg', 'p1_Sub1.jpeg'), ('blue', 'green', 'red')):
                image = QImage(64, 64, QImage.Format_RGB32)
                image.fill(QColor(color))
                self.assertTrue(image.save(str(folder / name)))
        (self.root / 'data/AFVI3/M/RX-/7').mkdir(parents=True)
        for face, wanted in (('', 2), ('BC', 1)):
            session = self.session()
            worker = FollowupImageDownloadThread({}, {'': wanted}, self.root / ('bc' if face else 'both'),
                                                 job={'model': 'M', 'lot': 'RX-'},
                                                 baseline={'browse_originals': True, 'image_face': face})
            counts, errors = [], []
            worker.completed.connect(lambda saved, _: counts.append(saved))
            worker.failed.connect(errors.append)
            with patch('core.nas.NAS_ROOT', '/data'), patch('core.nas.MACHINES', ['AFVI1', 'AFVI2', 'AFVI3']), patch(
                    'workers.ivs_workers.connect', return_value=(SimpleNamespace(close=lambda: None), session)), patch.object(
                    session.raw, 'listdir_attr', wraps=session.raw.listdir_attr) as listed:
                worker.run()
            self.assertEqual(errors, [])
            self.assertEqual(counts, [{'': wanted}])
            self.assertEqual(len(worker.source_rows), wanted * 3)
            self.assertEqual({row['face'] for row in worker.source_rows}, {'BC'} if face else {'BC', 'FC'})
            self.assertEqual(worker.source_rows[0]['unit_idx'], '15')
            self.assertFalse(any('AFVI3' in call.args[0] for call in listed.call_args_list))
            for row in worker.source_rows:
                self.assertEqual(row['source_xml'], '')
                self.assertEqual(row['ivs_1'], '')
                output = worker.directory / row['output_file']
                source = self.root / row['original_image'].lstrip('/')
                self.assertEqual(output.suffix, source.suffix)
                self.assertEqual(output.read_bytes(), source.read_bytes())

    def test_image_lookup_accepts_only_verified_bc_pairs_outside_the_bundle(self):
        from core.xml_image_lookup import iter_image_samples

        trial = self.root / 'data/AFVI2/M/RX-/4'
        for folder, front, back in (
                ('0269', 'RX-0509', ''), ('0270', 'RX-0510', 'RX-0511'), ('0271', '', 'RX-0512'),
                ('0272', 'OTHER-0509', '')):
            local = trial / folder
            local.mkdir(parents=True)
            if front:
                (local / f'S{folder}_FC_IVS.xml').write_text(f'<Root barcode="{front}"/>')
            (local / f'S{folder}_BC_IVS.xml').write_text(
                f'<Root barcode="{back}"><U16><P1 unit_idx="15" ivs_1="EN02" def_side="B"/></U16></Root>')
        with patch('core.nas.NAS_ROOT', '/data'), patch('core.nas.MACHINES', ['AFVI2']):
            records = list(iter_image_samples(self.session(), 'M', 'RX-', {}, {'EN02'}, lambda: False, lambda _: None))
        record, = records
        self.assertEqual((record.strip_id, record.unit_idx, record.face), ('RX-0509', '15', 'BC'))
        self.assertEqual(record.source_xml, '/data/AFVI2/M/RX-/4/0269/S0269_BC_IVS.xml')


class ImageCatalogTests(unittest.TestCase):
    def records(self):
        base=DefectRecord('RX-01','A','M','RX-','T','1','Unit','FC','0','0','SM03','SM03','','F',1,1,0,0,'xml',[])
        return [replace(base,strip_id=f'RX-{i:03d}',unit_idx=str(i),ivs_1=code,images=[f'/{code}/{i}/p0{suffix}.bmp' for suffix in ('_Sub2','','_Sub1')]) for code in ('SM03','OT12') for i in range(30)]
    def test_first_ten_per_code_do_not_reduce_counts_or_download_range(self):
        records=self.records();before=build_summary(records,120);catalog=ImageCatalog(records)
        self.assertEqual(catalog.counts(),{'OT12':30,'SM03':30});self.assertEqual(len(catalog.visible(records)),20)
        self.assertEqual(catalog.candidate_files(),180);self.assertEqual(build_summary(records,120),before)
        catalog.add_view_range('SM03',11,20)
        self.assertEqual(len(catalog.visible([r for r in records if r.ivs_1=='SM03'])),20)
        selected=catalog.download_records('SM03',21,30)
        self.assertEqual([r.unit_idx for r in selected],[str(i) for i in range(20,30)])
    def test_duplicates_and_invalid_ranges_never_duplicate_download_or_fetch_all(self):
        records=self.records();records.append(replace(records[0],source_xml='duplicate.xml'))
        catalog=ImageCatalog(records);self.assertEqual(catalog.counts()['SM03'],30)
        self.assertEqual(len(catalog.download_records('SM03',1,1)),1)
        for start,end in ((0,3),(2,1),(1,31)):
            with self.assertRaises(ValueError):catalog.select_range('SM03',start,end)
