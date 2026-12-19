import csv
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from neuromotion.dataset_layout import block_directory, read_json, read_manifest, write_block
from neuromotion.dataset_timeline import read_timeline
from neuromotion.trial_dataset import TrialDataset
from neuromotion.video import LED_DTYPE


class DatasetLayoutTests(unittest.TestCase):
    def test_player_requires_hierarchical_dataset(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'manifest.json').write_text('{"schema_version":1}',encoding='utf-8')
            (root/'index.sqlite3').touch()
            with self.assertRaisesRegex(ValueError,'dataset.json'):
                TrialDataset(root)
            (root/'dataset.json').write_text('{"schema_version":3}',encoding='utf-8')
            (root/'manifest.csv').touch()
            with self.assertRaisesRegex(ValueError,'版本'):
                TrialDataset(root)

    def test_unified_rows_and_trial_metadata(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            common = np.array([np.nan, 0., .05, np.nan, .1, .16])
            frames = np.zeros(len(common), dtype=LED_DTYPE)
            frames['frame_index'] = np.arange(len(common))
            frames['time_s'] = np.arange(len(common)) / 30
            pixel = np.arange(60, dtype='f4').reshape(6, 5, 2)
            pixel[0, 2] = np.nan
            arrays = dict(frames=frames, common=common, led=np.zeros(6, dtype='i1'),
                          bl_state=np.where(np.isfinite(common), 1, -1), pixel=pixel,
                          mm=pixel/3, quality=np.isfinite(pixel[..., 0]).astype('i1'))
            pulses = [dict(common_time_s=t, bl_time_s=t+2, trial_id='T01', pulse_index=i,
                           source_sequence=i+10, commanded_current_ma=0)
                      for i,t in enumerate((-.01, 0., .005, .05, .101, .3), 1)]
            ids = dict(key='subject/session/B01', subject='20261130#1', session='20261130', name='date_B01')
            trial = dict(trial='T01', frame_start=1, frame_stop_exclusive=6, eligible=False)
            meta = dict(frame_count=6, sync={'coverage_s':[0,.16]}, seeds_confirmed=False)
            item = write_block(root, ids, meta, arrays, [trial], pulses, {})
            directory = root/block_directory(ids)
            self.assertEqual(read_manifest(root)[0]['directory'],item['directory'])
            self.assertEqual(read_json(directory/'trial-T01/trial_metadata.json')['frame_stop_exclusive'],6)
            self.assertFalse((directory/'trials.csv').exists())
            with (directory/'timeline.csv').open(encoding='utf-8-sig',newline='') as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual([q['row_type'] for q in rows if q['block_time_s']=='0.0'], ['frame','pulse'])
            self.assertEqual([q['frame_index'] for q in rows[-2:]], ['0','3'])
            decoded, events = read_timeline(directory/'timeline.csv',6,True)
            np.testing.assert_equal(decoded['common'],common)
            np.testing.assert_equal(decoded['pixel'],pixel)
            np.testing.assert_equal(decoded['mm'],arrays['mm'])
            self.assertEqual(decoded['stim_pulse_count'].tolist(),[-1,2,-1,-1,1,-1])
            self.assertEqual([p['pulse_index'] for p in events],list(range(1,7)))
            self.assertTrue(all(p['commanded_current_ma']==0 for p in events))
            self.assertIsNone(events[0]['nearest_frame_index'])
            self.assertIsNone(events[-1]['nearest_frame_index'])
            self.assertEqual(events[3]['nearest_frame_index'],2)
            with self.assertRaisesRegex(ValueError, 'Conflicting'):
                write_block(root, {**ids, 'name':'another_B01','key':'different'}, meta, arrays, [trial], pulses, {})
            self.assertEqual(len(read_manifest(root)),1)
