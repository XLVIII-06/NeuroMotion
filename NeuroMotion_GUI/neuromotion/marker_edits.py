"""Reversible point observations keyed by absolute video frame, shared across Trials."""
import numpy as np

from .calibration import PlaneTransform
from .dataset_layout import _writer_lock, marker_source, read_json
from .named_tracking import POINTS
from .session import write_json


def _history(assets, meta):
    path = assets/'marker_edits.json'
    if not path.exists():
        return []
    document = read_json(path)
    if document.get('source') != marker_source(meta):
        raise ValueError('反光点修正记录与当前视频或坐标系不匹配')
    return document['history']


def _check(meta, frame, joint, point):
    if not meta['tracked'] or not 0 <= frame < meta['frame_count'] or joint not in POINTS:
        raise ValueError('无效帧号或关节点')
    if point is not None:
        size = meta['video_timing']
        x, y = point
        if not (0 <= x < size['width'] and 0 <= y < size['height']):
            raise ValueError('请在画面范围内标记球心')


def save_point(dataset, view, position, joint=None, point=None):
    """With no joint, undo the last edit on this frame, even after reopening."""
    previous = view['block']
    frame = int(view['indices'][position])
    with _writer_lock(dataset.root):
        assets, meta = dataset.block(previous['key'])
        if marker_source(meta) != marker_source(previous):
            raise ValueError('数据已更换，请重新打开 Block')
        history = _history(assets, meta)
        if history != view['edits']:
            raise ValueError('修正记录已更新，请重新打开 Block')
        if joint is None:
            index = next((i for i in reversed(range(len(history))) if history[i]['frame'] == frame), None)
            if index is None:
                raise ValueError('本帧没有可撤销的修正')
            history.pop(index)
        else:
            name = POINTS[joint]
            xy = None if point is None else list(map(float, point))
            _check(meta, frame, name, xy)
            if xy is not None:
                others = np.delete(view['pixel'][position], joint, axis=0)
                if np.any(np.linalg.norm(others-xy, axis=1) < 2):
                    raise ValueError('与另一关节点重合，请先将误识别的点标为缺失')
            history.append(dict(frame=frame, joint=name, pixel=xy))
        write_json(assets/'marker_edits.json', dict(source=marker_source(meta), history=history))


def apply_points(assets, meta, arrays, start, stop):
    history = _history(assets, meta)
    if not history:
        return history
    size = meta['video_timing']
    plane = PlaneTransform(assets/'plane.json', (size['width'], size['height'])) if meta['metric'] else None
    manual = arrays['manual'] = np.zeros_like(arrays['quality'], dtype=bool)
    for change in history:
        frame, name, point = change['frame'], change['joint'], change['pixel']
        _check(meta, frame, name, point)
        if start <= frame < stop:
            idx = (frame-start, POINTS.index(name))
            arrays['quality'][idx] = int(point is not None)
            arrays['pixel'][idx] = point if point is not None else np.nan
            arrays['mm'][idx] = plane.apply(*point) if plane and point is not None else np.nan
            manual[idx] = True
    return history
