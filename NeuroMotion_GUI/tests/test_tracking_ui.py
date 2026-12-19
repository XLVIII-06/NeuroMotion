"""Experiment processing overlays are bounded and never modify manual seeds."""
from types import SimpleNamespace
import tkinter as tk
import unittest
from unittest.mock import patch

import numpy as np

from neuromotion.experiment_ui import ExperimentPage, TrialPage
from neuromotion.package_check import pump_until


class TrackingUITests(unittest.TestCase):
    def test_only_latest_tracking_frame_is_drawn_and_editor_is_restored(self):
        app = tk.Tk()
        app.attributes('-alpha', 0)
        app.geometry('1100x750')
        errors = []
        app.report_callback_exception = lambda kind, value, tb: errors.append(str(value))
        host = SimpleNamespace(busy=True)
        page = ExperimentPage(app, host)
        page.pack(fill='both', expand=True)
        try:
            pump_until(app, page.canvas.winfo_ismapped, 3, errors)
            sample = np.zeros((240, 320, 3), np.uint8)
            points = np.array([[40,60], [80,60], [110,80], [155,95], [np.nan,np.nan]])
            original = page.canvas.create_text(15, 30, text='seed')
            for n in range(100):
                page.tracking_frames.append(('B25', n, sample, points, np.array([1,1,1,2,0])))
            self.assertEqual(len(page.tracking_frames), 1)
            page._refresh_tracking()
            self.assertIsNotNone(page.tracking_timer)
            pump_until(app, lambda: page.overlay.winfo_ismapped() and bool(page.overlay.find_all()), 3, errors)
            labels = [page.overlay.itemcget(i,'text') for i in page.overlay.find_all()
                      if page.overlay.type(i) == 'text']
            self.assertIn('外踝?', labels)
            self.assertNotIn('趾部', labels)
            self.assertIn('第 99 帧', labels[-1])
            host.busy = False
            pump_until(app, lambda: page.tracking_timer is None, 3, errors)
            self.assertFalse(page.overlay.winfo_ismapped())
            self.assertEqual(page.canvas.itemcget(original,'text'), 'seed')
        finally:
            app.destroy()

    def test_late_playback_uses_latest_due_pts_without_skipping_a_long_interval(self):
        pts = np.array([0, .030, .061, .094, .300, .330])
        moves = []
        page = SimpleNamespace(position=0, data={'frames':{'time_s':pts}},
                               speed=SimpleNamespace(get=lambda:'1'), play_due=10.03,
                               step=moves.append, _schedule_advance=lambda:None)
        with patch('neuromotion.experiment_ui.monotonic', return_value=10.15):
            TrialPage.advance(page)
        self.assertEqual(moves, [3])
        self.assertAlmostEqual(page.play_due,10.094)
