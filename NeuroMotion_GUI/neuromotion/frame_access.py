"""Locate experiment frames by the same timestamps used for marker tracking."""
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np


class TimedFrameReader:
    """Read the picture that produced a dataset row, even after an approximate seek."""

    def __init__(self, capture):
        self.capture = capture
        if not capture.grab():
            raise ValueError("Cannot decode the first video frame")
        # scan_video_led subtracts the first presentation timestamp.
        self.origin_ms = capture.get(cv2.CAP_PROP_POS_MSEC)
        self.current = 0

    def read(self, index: int, time_s: float):
        cap = self.capture
        target = self.origin_ms + time_s*1000
        tolerance_ms = .01
        if self.current == index and abs(cap.get(cv2.CAP_PROP_POS_MSEC)-target) <= tolerance_ms:
            ok, picture = cap.retrieve()
            return picture if ok else None
        # Some backends convert a frame number using average FPS. They can land
        # past the wanted frame, or even beyond EOF. Back off and decode forward.
        # For a short forward skip, grab intervening pictures without an expensive
        # seek back to a compressed keyframe. Only convert the requested picture.
        start = None if self.current >= 0 and 0 < index-self.current <= 12 else max(0, index-4)
        self.current = -2
        for offset in dict.fromkeys((start, max(0, index-32), 0)):
            if offset is not None and not cap.set(cv2.CAP_PROP_POS_FRAMES, offset):
                continue
            before = False
            while cap.grab():
                delta = cap.get(cv2.CAP_PROP_POS_MSEC)-target
                if abs(delta) <= tolerance_ms:
                    ok, picture = cap.retrieve()
                    if ok:
                        self.current = index
                        return picture
                    return None
                if delta > 0:
                    if before:
                        return None  # crossed a missing timestamp, never mislabel a neighbour
                    break
                before = True
        return None


@lru_cache(maxsize=2)
def _packet_times(path, size, mtime_ns, count):
    """Index packet times without decoding a long video just to click a keyframe."""
    try:
        cap = cv2.VideoCapture(str(path), cv2.CAP_FFMPEG, [cv2.CAP_PROP_FORMAT, -1])
        try:
            if not cap.isOpened() or cap.get(cv2.CAP_PROP_FORMAT) != -1:
                return None
            times = []
            while cap.grab():
                times.append(cap.get(cv2.CAP_PROP_POS_MSEC))
        finally:
            cap.release()
    except cv2.error:
        return None
    if len(times) != count or not times:
        return None
    pts = np.sort(times)
    if not np.isfinite(pts).all() or np.any(np.diff(pts) <= 0):
        return None
    return (pts-pts[0])/1000


def indexed_frame(path, index):
    """For manual annotation, where the decoded timeline is not yet available."""
    path = Path(path)
    if index < 0:
        raise ValueError('帧号不能为负')
    cap = cv2.VideoCapture(str(path))
    try:
        if not cap.isOpened():
            raise ValueError(f'无法打开视频 {path}')
        if index > 32:
            info = path.stat()
            pts = _packet_times(path.resolve(), info.st_size, info.st_mtime_ns,
                                int(cap.get(cv2.CAP_PROP_FRAME_COUNT)))
            if pts is not None and index < len(pts):
                frame = TimedFrameReader(cap).read(index, pts[index])
                if frame is not None:
                    return frame
                cap.release()
                cap = cv2.VideoCapture(str(path))
        # Short seeks or a decoder with no reliable packet index.
        for _ in range(index):
            if not cap.grab():
                raise ValueError(f'无法读取第 {index} 帧')
        ok, frame = cap.read()
        if not ok:
            raise ValueError(f'无法读取第 {index} 帧')
        return frame
    finally:
        cap.release()
