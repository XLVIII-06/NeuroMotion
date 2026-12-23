"""Frame-by-frame tests for the manually labelled experiment markers."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import cv2
import numpy as np

from neuromotion.named_tracking import NamedTracker
from neuromotion.frame_access import TimedFrameReader


class NamedTrackingTests(unittest.TestCase):
    points = [(55, 50), (152, 65), (96, 169), (320, 159), (317, 322)]

    def track(self, trajectory, *, reseed=None):
        seeds = {0: self.points}
        if reseed is not None:
            seeds[reseed] = self.points
        with TemporaryDirectory() as folder:
            tracker = NamedTracker((500, 400), seeds, Path(folder))
            for index, toe in enumerate(trajectory):
                image = np.full((400, 500, 3), 91, np.uint8)
                for point in self.points[:-1] + [toe]:
                    if point:
                        cv2.circle(image, point, 14, (197, 197, 197), -1)
                # A white specular stripe near the old position is not a round marker.
                cv2.line(image, (337, 301), (341, 335), (250, 250, 250), 3)
                if index in (1, 2):
                    image = cv2.GaussianBlur(image, (13, 9), 3)
                tracker.process(index, image)
            output = tracker.finish()
            try:
                return output.records.copy().reshape(-1, 5)
            finally:
                output.close()

    def test_fast_motion_and_reversal_preserve_identity_without_future_frames(self):
        # The ankle lies in the recovery window and is sharper than the moving toe.
        toe = [self.points[-1], (248, 293), (191, 236), (208, 254), (314, 322)]
        rows = self.track(toe)
        self.assertTrue((rows['quality'] == 1).all(), rows['quality'])
        xy = np.stack((rows['u_px'], rows['v_px']), axis=-1)
        for i, point in enumerate(toe):
            np.testing.assert_allclose(xy[i], self.points[:-1] + [point], atol=2)

    def test_rimmed_marker_ignores_highlight_on_light_surround(self):
        with TemporaryDirectory() as folder:
            tracker = NamedTracker((500, 400), {0: self.points}, Path(folder))
            for n, toe in enumerate((self.points[-1], (341, 316), None, (385, 300))):
                image = np.full((400, 500, 3), 196, np.uint8)
                for p in self.points[:-1] + [toe]:
                    if p:
                        cv2.circle(image, p, 11, (100,)*3, -1)
                        cv2.circle(image, p, 8, (150,)*3, -1)
                        cv2.circle(image, (p[0]+3, p[1]-2), 4, (245,)*3, -1)
                if n:
                    cv2.circle(image, self.points[-1], 4, (255,)*3, -1)
                raw, quality = tracker.process(n, image)
                if toe:
                    np.testing.assert_allclose(raw[-1], toe, atol=1)
                else:
                    self.assertEqual(quality[-1], 0)
                    self.assertTrue(np.isnan(raw[-1]).all())
            tracker.abort()

    def test_partial_occlusion_is_local_and_prefers_continuity(self):
        from unittest.mock import patch
        with TemporaryDirectory() as folder:
            tracker = NamedTracker((500, 400), {0: self.points}, Path(folder))
            frame = np.full((400, 500, 3), 196, np.uint8)
            for p in self.points:
                cv2.circle(frame, p, 11, (100,)*3, -1)
                cv2.circle(frame, p, 8, (150,)*3, -1)
                cv2.circle(frame, (p[0]+3,p[1]-2), 4, (245,)*3, -1)
            tracker.process(0, frame)
            model = tracker.templates[4]
            self.assertTrue(model.textured)
            with patch.object(model, 'candidates', return_value=[((317,300),.65), ((317,322),.59)]):
                raw, quality = tracker.process(1, frame)
            np.testing.assert_equal(raw[-1], self.points[-1])
            self.assertEqual(quality[-1],2)
            _, quality = tracker.process(2, frame)
            self.assertEqual(quality[-1],1)
            tracker.abort()

    def test_missing_toe_does_not_steal_ankle_or_fabricate_samples(self):
        toe = [self.points[-1]] + [None]*8 + [self.points[-1]]*2
        rows = self.track(toe, reseed=10)
        self.assertTrue((rows['quality'][:, :4] == 1).all())
        self.assertTrue((rows['quality'][1:9, 4] == 0).all())
        self.assertTrue(np.isnan(rows['u_px'][1:9, 4]).all())
        self.assertEqual(rows['quality'][-2:, 4].tolist(), [2, 1])

    def test_competing_peaks_when_both_distal_markers_move(self):
        # Both markers leave their local search areas. The toe has the stronger peak.
        with TemporaryDirectory() as folder:
            tracker = NamedTracker((500, 400), {0: self.points}, Path(folder))
            moved = self.points[:3] + [(320, 108), (208, 248)]
            for index, points in enumerate((self.points, moved)):
                frame = np.full((400, 500, 3), 95, np.uint8)
                for x, y in points:
                    cv2.circle(frame, (x, y), 14, (180, 180, 180), -1)
                if index:
                    cv2.circle(frame, (304, 94), 5, (255, 255, 255), -1)
                raw, quality = tracker.process(index, frame)
            tracker.abort()
        np.testing.assert_array_equal(quality, 1)
        np.testing.assert_allclose(raw, moved, atol=2)


class TimedFrameTests(unittest.TestCase):
    class Capture:
        # Simulate a variable-rate video and a decoder that seeks a few frames late.
        timestamps = np.r_[np.arange(18)*33, 660, 693, 725, 758, 795] + 250
        current = -1

        def grab(self):
            self.current += 1
            return self.current < len(self.timestamps)

        def retrieve(self):
            return True, self.current

        def set(self, prop, index):
            assert prop == cv2.CAP_PROP_POS_FRAMES
            self.current = index - 1 + (3 if index else 0)
            return True

        def get(self, prop):
            assert prop == cv2.CAP_PROP_POS_MSEC
            return self.timestamps[self.current]

    def test_random_access_and_eof_seek_match_scan_pts(self):
        cap = self.Capture()
        reader = TimedFrameReader(cap)
        for n in (0, 1, 17, 18, 19, 22, 5, 21, 22, 0):
            self.assertEqual(reader.read(n, (cap.timestamps[n]-250)/1000), n)
        self.assertIsNone(reader.read(15, .515))  # No nearby substitution for a missing PTS.
