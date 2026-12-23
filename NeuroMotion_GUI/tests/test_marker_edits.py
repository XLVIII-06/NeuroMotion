from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import tkinter as tk
import unittest
from unittest.mock import patch

import numpy as np

from neuromotion.dataset_layout import write_block
from neuromotion.experiment_ui import MarkerEditor, TrialPage
from neuromotion.marker_edits import save_point
from neuromotion.session import file_info, write_json
from neuromotion.trial_dataset import TrialDataset
from neuromotion.video import LED_DTYPE


class MarkerEditTests(unittest.TestCase):
    def test_trial_and_block_share_edits_preserve_raw_and_undo(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            video = folder/'video.avi'
            video.write_bytes(b'fake')
            plane = folder/'plane.json'
            write_json(plane, dict(H=np.diag([.5,.5,1]).tolist(), image_size=[320,240],
                                   coordinate_system='undistorted_full_frame'))
            root = folder/'dataset'
            ids = dict(key='sub/ses/B01', subject='subject', session='session', name='B01')
            frames = np.zeros(6, dtype=LED_DTYPE)
            frames['frame_index'] = np.arange(6)
            frames['time_s'] = np.arange(6)/30
            pixel = np.arange(60,dtype='f4').reshape(6,5,2)
            quality = np.ones((6,5),dtype='i1')
            quality[3,1] = 2
            arrays = dict(frames=frames, common=frames['time_s'], led=np.zeros(6),
                          bl_state=np.zeros(6), pixel=pixel, mm=pixel/2, quality=quality)
            meta = dict(frame_count=6, metric=True, video=file_info(video),
                        video_timing=dict(width=320,height=240), coordinate_system='undistorted_full_frame')
            trial = dict(trial='T01',frame_start=2,frame_stop_exclusive=5,onset_s=.1,
                         eligible=False,sync_review_required=True)

            def publish():
                write_block(root, ids, meta, arrays, [trial], [], {'plane.json':plane})

            publish()
            dataset = TrialDataset(root)
            key = ids['key']
            view = dataset.load(key, 'T01')
            timeline = view['assets']/'timeline.csv'
            original = timeline.read_bytes()
            self.assertFalse(view['mask'][1,1])
            for bad in ((320,40), (4,-1), (np.nan,4), pixel[3,2]):
                with self.assertRaises(ValueError):
                    save_point(dataset, view, 1, 1, bad)
            save_point(dataset, view, 1, 1, (80,90))
            with self.assertRaises(ValueError):
                save_point(dataset, view, 1, 1, (80,90))
            publish()
            block = TrialDataset(root).load(key)
            np.testing.assert_equal(block['pixel'][3,1],[80,90])
            np.testing.assert_equal(block['mm'][3,1],[40,45])
            np.testing.assert_equal(block['body'][3,1],[40,45]-pixel[3,0]/2)
            self.assertTrue(block['mask'][3,1])
            self.assertTrue(dataset.load(key, 'T01')['trial']['sync_review_required'])
            target = dataset.export_trial(key, 'T01', folder/'export.csv')
            self.assertIn('80.0', target.read_text(encoding='utf-8-sig'))
            dataset.package(folder/'copy', progress=lambda *_:None)
            packaged = TrialDataset(folder/'copy').load(key, 'T01')
            np.testing.assert_equal(packaged['pixel'][1,1],[80,90])
            save_point(dataset, block, 3, 0, None)
            missing = dataset.load(key)
            self.assertTrue(np.isnan(missing['body'][3]).all())
            save_point(dataset, missing, 3)
            meta['video']['sha256'] = 'different'
            with self.assertRaisesRegex(ValueError, '手动修正'):
                publish()
            save_point(dataset, dataset.load(key), 3)
            np.testing.assert_equal(dataset.load(key)['quality'], quality)
            self.assertEqual(original,timeline.read_bytes())

    def test_selector_and_editor_use_current_frame_and_scale(self):
        app = tk.Tk()
        app.attributes('-alpha', 0)
        try:
            page = TrialPage(app, SimpleNamespace(busy=False))
            page.pack(fill='both',expand=True)
            rows = [dict(subject=s,session=t,name=t+'_B02',key=s+'/'+t+'/B02')
                    for s,t in [('a','one'),('b','two'),('b','three')]]
            with patch('neuromotion.experiment_ui.TrialDataset') as factory, patch.object(page, 'load'):
                factory.return_value.blocks.return_value = rows
                page.open('.',rows[2]['key'])
                self.assertEqual(page.key,rows[2]['key'])
                self.assertEqual(len(page.block_pick['values']),2)
                page.subject_pick.current(0)
                page.select_subject()
                self.assertEqual(page.key,rows[0]['key'])
                self.assertEqual(len(page.block_pick['values']),1)
            page.data = dict(pixel=np.zeros((1,5,2)))
            page.pending = np.array([[False,True,False,False,False]])
            page.raw_frame = np.zeros((240,320,3),np.uint8)
            page.paint = lambda:None
            dialog = MarkerEditor(page)
            dialog.attributes('-alpha',0)
            app.update()
            self.assertEqual(dialog.joint.current(),1)
            dialog.click(SimpleNamespace(x=100,y=100))
            with patch.object(page,'commit_marker') as save:
                dialog.save()
                save.assert_called_once_with(1, (100/dialog.scale,100/dialog.scale))
        finally:
            app.destroy()
