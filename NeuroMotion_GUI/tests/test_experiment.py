import csv
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import cv2
import numpy as np

from neuromotion.bl422 import load_bl422
from neuromotion.calibration import calibrate_intrinsics_video, calibrate_plane
from neuromotion.experiment import COLUMNS, bind_parameters, discover, group_trials, select_blocks, sweep


class ExperimentTests(unittest.TestCase):
    def test_reordered_headers_and_contact_observations(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            table = folder/'Subject20261207#1_Session20261207.csv'
            fields = list(COLUMNS.values())
            fields[5], fields[6] = fields[6], fields[5]
            notes = ['Forward', 'Backward', '-', '']
            contacts = ['1+2-', '1+3-', '1+4-', '1-2+']
            with table.open('w', encoding='gb18030', newline='') as stream:
                writer = csv.writer(stream)
                writer.writerow(fields)
                for i, (contact, note) in enumerate(zip(contacts, notes), 1):
                    writer.writerow(['B02',f'T{i:02}','A','串','-1','5','0.25','/','10',contact,note])
            stem = '2026-12-07_B02'
            for extension in ('.mp4','.csv'):
                (folder/(stem+extension)).touch()
            blocks, issues = discover(folder)
            self.assertEqual(issues, [])
            block, = blocks
            for selection in ('B02', stem, block.key):
                self.assertEqual(select_blocks(blocks,[selection]), [block])
            trials = [dict(trial=f'T{i:02}',issues=[],kind='串',current_ma=-1,
                           frequency_hz=190.5,declared_count=10) for i in range(1,5)]
            self.assertFalse(bind_parameters(trials,block.parameters))
            params = [trial['parameters'] for trial in trials]
            self.assertEqual([p['channel'] for p in params],contacts)
            self.assertEqual([p['notes'] for p in params],notes)
            self.assertEqual([p.get('response_direction') for p in params],
                             ['forward','backward','no_significant_response',None])
            self.assertTrue(all((p['pulse_width_ms'],p['pulse_gap_ms'])==(0.25,5) for p in params))
            unrelated_row = {**block.parameters[0], 'notes':'-'}
            self.assertFalse(bind_parameters(trials[:1],[unrelated_row]))
            self.assertNotIn('response_direction',trials[0]['parameters'])

    def test_short_block_uses_session_date_and_reports_ambiguous_stems(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for date in ('2026-12-07','2026-12-08'):
                session = date.replace('-','')
                table = folder/f'Subject{session}#1_Session{session}.csv'
                with table.open('w', encoding='utf-8-sig', newline='') as stream:
                    writer = csv.writer(stream)
                    writer.writerow(COLUMNS.values())
                    writer.writerow(['B02']+['/']*10)
                for extension in ('.csv','.mp4'):
                    (folder/(date+'_B02'+extension)).touch()
            blocks, issues = discover(folder)
            self.assertFalse(issues)
            self.assertEqual([(b.name,b.session) for b in blocks],
                             [('2026-12-07_B02','20261207'),('2026-12-08_B02','20261208')])
            with self.assertRaisesRegex(ValueError,'多个'):
                select_blocks(blocks,['B02'])
            for extension in ('.csv','.mp4'):
                (folder/('B02'+extension)).touch()
            blocks, issues = discover(folder)
            self.assertFalse(blocks)
            self.assertTrue(all('candidates' in issue for issue in issues))
            self.assertEqual({issue['block'] for issue in issues},{'B02','2026-12-07_B02','2026-12-08_B02'})

    def test_unquoted_burst_report_and_matching(self):
        with TemporaryDirectory() as tmp:
            source = Path(tmp)/'export.csv'
            source.write_text(
                '导出数据的原始文件:export.tmen\n总共4个数据点，采样率：1000Hz\n'
                '序号,时间,1通道,事件\n,, TTL,\n,,(mV),\n'
                '1,00:00.000,0,Stimulate: -1.50mA, 500Hz, 2c\n'
                '2,00:00.001,0,\n3,00:00.002,0,Stimulate\n4,00:00.003,1,Stimulate: 0.00mA\n',
                encoding='gb18030')
            with load_bl422(source) as recording:
                trials, orphan = group_trials(recording.events,1000)
                assert not orphan
                assert recording.metadata['rejoined_event_rows'] == [6]
                self.assertEqual([(x['declared_count'], x['current_ma']) for x in trials],[(2,-1.5),(1,0)])
                incomplete,_ = group_trials(recording.events[:1],1000)
                self.assertIn('串长与脉冲数不符',incomplete[0]['issues'])
                rows = [dict.fromkeys(k for k in COLUMNS if k!='block') for _ in trials]
                for row in rows:
                    row.update({k:'/' for k in row})
                rows[0].update(trial='T01',current_ma='-1.5',count='2',kind='串',frequency_hz='500',source_row=2)
                rows[1].update(trial='T02',current_ma='0',kind='单',source_row=3)
                self.assertFalse(bind_parameters(trials,rows))
                self.assertTrue(all(not t['issues'] for t in trials))
                self.assertTrue(bind_parameters(trials,rows[:1]))
        self.assertEqual(len(sweep('0~-3/-0.1')),31)
        with self.assertRaises(ValueError):
            sweep('0~-3/0.1')

    def test_small_checkerboard_video_calibration(self):
        board = ((np.indices((9, 12)).sum(axis=0) % 2)*255).astype(np.uint8)
        board = cv2.resize(board, (480, 360), interpolation=cv2.INTER_NEAREST)
        pixels = np.float32([[0,0],[480,0],[480,360],[0,360]])
        corners = np.column_stack((pixels/40 - [6,4.5], np.zeros(4)))
        camera = np.array([[480.,0,240],[0,480.,160],[0,0,1.]])
        for suffix, codec in [('.avi', 'MJPG'), ('.mp4', 'mp4v')]:
            with self.subTest(codec=codec), TemporaryDirectory() as tmp:
                path = Path(tmp)/('board'+suffix)
                intr = Path(tmp)/'intr.json'
                writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*codec), 120, (480,320))
                try:
                    for i in range(9):
                        rotation = np.array([.24*np.sin(i), .25*np.cos(i), .05*i])
                        translation = np.array([6*(i%3-1), 5*(i//3-1), 34.+i])
                        target, _ = cv2.projectPoints(corners, rotation, translation, camera, None)
                        transform = cv2.getPerspectiveTransform(pixels, target.astype(np.float32))
                        image = cv2.warpPerspective(board, transform, (480,320), borderValue=160)
                        writer.write(cv2.cvtColor(image, cv2.COLOR_GRAY2BGR))
                finally:
                    writer.release()
                result = calibrate_intrinsics_video(path, intr)
                self.assertLess(result['rms_reprojection_px'], .6)
                plane = calibrate_plane(path, intr, Path(tmp)/'plane.json', frame_index=4)
                self.assertLess(plane['rms_reprojection_mm'], .2)
