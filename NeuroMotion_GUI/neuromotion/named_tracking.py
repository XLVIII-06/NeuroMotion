"""Manually seeded tracking with per-point validity and explicit reseeding."""
import json
from dataclasses import dataclass
from functools import lru_cache
from math import hypot
from pathlib import Path

import cv2
import numpy as np

from .calibration import PlaneTransform
from .storage import RecordBuffer
from .video import TRACK_DTYPE, TrackingData

POINTS = ('iliac_crest', 'greater_trochanter', 'lateral_knee', 'lateral_malleolus', 'toe')
LABELS = ('髂嵴', '大转子', '膝外侧', '外踝', '趾部')
TRACKER_VERSION = 5


@lru_cache(maxsize=32)
def _disk(radius):
    """Rotationally symmetric marker with a margin to measure the surround."""
    half = round(1.36 * radius)
    y, x = np.ogrid[-half:half+1, -half:half+1]
    mask = (x*x + y*y <= radius*radius).astype(np.uint8) * 255
    return cv2.GaussianBlur(mask, (5, 5), max(.7, radius/10))


@dataclass
class _Appearance:
    template: np.ndarray
    core: np.ndarray | None = None
    surround: np.ndarray | None = None
    brightness: float = 0
    min_contrast: float = 0
    textured: bool = False

    @classmethod
    def learn(cls, gray, point, radius):
        """Fit the bead near the click, without learning the pose of the limb."""
        x, y = np.rint(point).astype(int)
        best, model = .50, None
        for size in range(max(3, radius//3), 2*radius+1):
            kernel = _disk(size)
            half = len(kernel)//2
            reach = half + min(size//2+1, radius)
            left, top = max(0, x-reach), max(0, y-reach)
            region = gray[top:y+reach+1, left:x+reach+1]
            if min(region.shape) < len(kernel):
                continue
            scores = cv2.matchTemplate(region, kernel, cv2.TM_CCOEFF_NORMED)
            _, score, _, (u, v) = cv2.minMaxLoc(scores)
            if score <= best:
                continue
            patch = region[v:v+len(kernel), u:u+len(kernel)]
            core = (kernel >= 240).astype(np.uint8)
            surround = (kernel <= 15).astype(np.uint8)
            level = cv2.mean(patch, mask=core)[0]
            contrast = level - cv2.mean(patch, mask=surround)[0]
            if contrast >= 12:
                best = score
                model = cls(kernel, core, surround, level, contrast*.40)
        patch = gray[y-radius:y+radius+1, x-radius:x+radius+1].copy()
        # A tiny fitted disk on a light surround may be a highlight inside
        # a darker bead. Preserve the rim and the offset of the user's click.
        if model is not None:
            if (len(model.template)//2 < radius and patch.std() >= 10
                    and patch.mean() > .60*model.brightness):
                return cls(patch, min_contrast=float(patch.std())*.45, textured=True)
            return model
        # Preserve short-range patch tracking for non-circular manual targets.
        return cls(patch) if patch.std() >= 3 else None

    def candidates(self, gray, point, span, blocked, separation, wide):
        x, y = np.rint(point).astype(int)
        half = len(self.template)//2
        reach = span + half
        left, top = max(0, x-reach), max(0, y-reach)
        region = gray[top:y+reach+1, left:x+reach+1]
        if self.core is not None and self.brightness*1.15 < 255:
            # A specular glint beside the bead can dominate its dark ring.
            region = cv2.min(region, round(self.brightness*1.15))
        scores = cv2.matchTemplate(region, self.template, cv2.TM_CCOEFF_NORMED)
        for bx, by in blocked:
            cv2.circle(scores, (int(bx-left-half), int(by-top-half)), separation, -1, -1)
        threshold = .62 if self.core is None else (.55 if wide else .48)
        if self.textured:
            threshold = .68 if wide else .55
        # Flat background and shiny edges can have high *normalised* correlation.
        # Check the actual foreground and local contrast on independent peaks.
        for _ in range(6):
            _, score, _, (u, v) = cv2.minMaxLoc(scores)
            if score < threshold:
                break
            cx, cy = left+u+half, top+v+half
            if not wide and max(abs(cx-x), abs(cy-y)) >= span-1:
                if self.textured:
                    cv2.circle(scores, (u, v), half, -1, -1)
                    continue
                break  # re-evaluate an edge peak with the full search window
            if self.textured or self.core is not None:
                patch = region[v:v+2*half+1, u:u+2*half+1]
            if self.textured:
                if score < .58 and hypot(cx-x, cy-y) > half:
                    cv2.circle(scores, (u,v), half, -1, -1)
                    continue
                if cv2.meanStdDev(patch)[1][0,0] < self.min_contrast:
                    cv2.circle(scores, (u,v), half, -1, -1)
                    continue
            elif self.core is not None:
                level = cv2.mean(patch, mask=self.core)[0]
                contrast = level - cv2.mean(patch, mask=self.surround)[0]
                if level < self.brightness*.70 or contrast < self.min_contrast:
                    cv2.circle(scores, (u, v), half, -1, -1)
                    continue
            yield (cx, cy), score
            # A nearby, partially hidden bead can lose the strongest peak
            # to a tool edge. Rank alternatives by continuity before assigning.
            if not wide and (not self.textured or score > .80 and hypot(cx-x, cy-y) < half):
                break
            # Several moving joints can have the same best peak. Keep alternatives.
            cv2.circle(scores, (u, v), max(half, separation), -1, -1)


class NamedTracker:
    def __init__(self, size, keyframes, directory, intrinsics=None, homography=None, radius=13, search=38):
        self.width, self.height = size
        self.radius, self.search = radius, search
        self.keyframes = {}
        for frame, value in keyframes.items():
            points = np.asarray(value, dtype=float)
            if (points.shape != (5, 2) or not np.isfinite(points).all()
                    or np.any(points < radius) or np.any(points >= np.array(size)-radius)
                    or any(np.linalg.norm(a-b) < radius for i, a in enumerate(points) for b in points[i+1:])):
                raise ValueError('Every keyframe needs five distinct points within the image margins')
            self.keyframes[int(frame)] = points
        if not self.keyframes or len(self.keyframes) != len(keyframes) or min(self.keyframes) < 0:
            raise ValueError('Provide at least one valid marker keyframe')
        self.positions = None
        self.templates = []
        self.lost = np.zeros(5, dtype=int)
        self.uncertain = np.zeros(5, dtype=bool)
        self.weak = np.zeros(5, dtype=bool)
        self.coordinate_system = 'raw_frame'
        self.matrix = self.distortion = None
        self.plane = PlaneTransform(homography, size) if homography else None
        if intrinsics:
            data = json.loads(Path(intrinsics).read_text(encoding='utf-8'))
            if tuple(data['image_size']) != size or not 0 <= data['rms_reprojection_px'] <= 2:
                raise ValueError('Camera intrinsics must match video size and pass RMS checks')
            self.matrix, self.distortion = np.asarray(data['K']), np.asarray(data['dist'])
            self.coordinate_system = 'undistorted_full_frame'
        if self.plane and (self.matrix is None or not 0 <= self.plane.rms_error_mm <= 1):
            raise ValueError('Plane mapping needs valid matching camera intrinsics and RMS')
        self.buffer = RecordBuffer(TRACK_DTYPE, directory / 'tracking.bin')

    def _locate(self, gray):
        # Reserve local matches first. A wide search for a fast-moving toe must
        # not take the much sharper ankle, or invalidate its local observation.
        valid = np.zeros(5, dtype=bool)
        for wide in (False, True):
            proposals = []
            for i, (point, model) in enumerate(zip(self.positions, self.templates)):
                if valid[i] or model is None:
                    continue
                if wide and model.core is None and not model.textured:
                    continue
                span = self.search*5 if wide else self.search + min(30, int(self.lost[i])*3)
                if model.textured:
                    span = self.search*3 if wide else self.search
                for (x, y), score in model.candidates(gray, point, span, self.positions[valid], self.radius, wide):
                    distance = hypot(x-point[0], y-point[1])
                    proposals.append((score-.3*distance/span, i, x, y, score))
            for _, i, x, y, score in sorted(proposals, reverse=True):
                if valid[i] or any(hypot(x-u, y-v) < self.radius for u, v in self.positions[valid]):
                    continue
                self.positions[i] = (x, y)
                valid[i] = True
                self.weak[i] = self.templates[i].textured and score < .66
            if valid.all():
                break
        return valid

    def process(self, frame, image):
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        valid = np.zeros(5, dtype=bool)
        self.weak[:] = False
        if frame in self.keyframes:
            self.positions = self.keyframes[frame].copy()
            self.templates = [_Appearance.learn(gray, p, self.radius) for p in self.positions]
            self.lost[:] = 0
            self.uncertain[:] = False
            valid[:] = True
        elif self.positions is not None:
            valid = self._locate(gray)
            self.uncertain |= valid & (self.lost >= 6)
            self.lost = np.where(valid, 0, self.lost+1)
        # Preview overlays use raw frame coordinates. Never show an old position
        # for a missing observation or draw undistorted pixels on the raw frame.
        raw = np.full((5, 2), np.nan)
        if self.positions is not None:
            raw[valid] = self.positions[valid]
        quality = np.where(valid, 1 + (self.uncertain | self.weak), 0).astype(np.uint8)
        xy = raw.copy()
        if self.matrix is not None and np.any(valid):
            xy[valid] = cv2.undistortPoints(xy[valid, None], self.matrix, self.distortion,
                                           P=self.matrix)[:, 0]
        for i in range(5):
            x, y = xy[i] if valid[i] else (np.nan, np.nan)
            X, Y = self.plane.apply(x, y) if valid[i] and self.plane else (np.nan, np.nan)
            self.buffer.append((frame, i, x, y, X, Y, bool(valid[i]), quality[i]))
        return raw, quality

    def finish(self):
        return TrackingData(self.buffer.finish(), 5)

    def abort(self):
        self.buffer.close()
