"""CSV representation of decoded frames and recorded BL stimulus marks."""
from __future__ import annotations

import csv
from heapq import merge
import math

import numpy as np

from .named_tracking import POINTS
from .video import LED_DTYPE


POSE_FIELDS = tuple(f'{point}_{part}' for point in POINTS for part in
                    ('x_px', 'y_px', 'x_mm', 'y_mm', 'quality'))
FRAME_FIELDS = ('frame_index', 'video_pts_s', 'led_mean', 'led_max', 'led_score', 'video_led_raw',
                'video_led', 'bl_ttl', 'stim_pulse_count', *POSE_FIELDS)
PULSE_FIELDS = ('trial_id', 'pulse_index', 'bl_time_s', 'source_sequence', 'source_row',
                'nearest_frame_index', 'event_id', 'event_kind', 'raw_event_text',
                'commanded_current_ma', 'pulse_width_ms', 'notes', 'parameters_source',
                'absolute_onset_validated')
QUALITY_FIELDS = ('sync_corrected', 'video_gap')
FIELDS = ('row_type', 'block_time_s', 'sync_covered', *FRAME_FIELDS, *PULSE_FIELDS)


def _number(value):
    return float(value) if np.isfinite(value) else None


def _flag(value):
    return int(value) if value >= 0 else None


def write_timeline(path, arrays, pulses, coverage, *, relative_zero=None, cancel_event=None):
    """Write in common-time order, with unmapped frames appended in source order."""
    frames, common = arrays['frames'], np.asarray(arrays['common'])
    n = len(frames)
    if len(common) != n or not np.array_equal(np.diff(frames['frame_index']), np.ones(max(n-1, 0))):
        raise ValueError('Invalid source frame index or time array')
    valid_indices = np.flatnonzero(np.isfinite(common))
    times = common[valid_indices]
    if np.any(np.diff(times) <= 0):
        raise ValueError('Synchronized video time must strictly increase')
    pulse_rows = sorted(pulses, key=lambda p: (p['common_time_s'], p.get('source_sequence') or 0))
    pulse_times = np.asarray([p['common_time_s'] for p in pulse_rows], dtype=float)
    if not np.isfinite(pulse_times).all():
        raise ValueError('Stimulus timestamps must be finite')
    counts = np.full(n, -1, dtype=int)
    valid_intervals = np.flatnonzero(np.isfinite(common[:-1]) & np.isfinite(common[1:]))
    bounds = np.searchsorted(pulse_times, common, side='left')
    counts[valid_intervals] = bounds[valid_intervals+1]-bounds[valid_intervals]
    # A Trial export may retain the final interval's count from the complete Block.
    if 'stim_pulse_count' in arrays:
        counts = arrays['stim_pulse_count']

    fields = (*FIELDS, *QUALITY_FIELDS)
    if relative_zero is not None:
        fields += ('trial_time_s',)
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()

        def put(row, time):
            if relative_zero is not None and time is not None:
                row['trial_time_s'] = time-relative_zero
            writer.writerow(row)

        def frame_row(i):
            frame = frames[i]
            time = _number(common[i])
            row = dict(row_type='frame', block_time_s=time, sync_covered=int(time is not None),
                       frame_index=int(frame['frame_index']), video_pts_s=float(frame['time_s']),
                       led_mean=_number(frame['mean']), led_max=_number(frame['max']),
                       led_score=_number(frame['score']), video_led_raw=_flag(frame['state']),
                       video_led=_flag(arrays['led'][i]), bl_ttl=_flag(arrays['bl_state'][i]),
                       stim_pulse_count=_flag(counts[i]))
            for field in QUALITY_FIELDS:
                if field in arrays:
                    row[field] = _flag(arrays[field][i])
            if 'quality' in arrays:
                for number, point in enumerate(POINTS):
                    x, y = arrays['pixel'][i, number]
                    X, Y = arrays['mm'][i, number]
                    row.update({f'{point}_x_px': _number(x), f'{point}_y_px': _number(y),
                                f'{point}_x_mm': _number(X), f'{point}_y_mm': _number(Y),
                                f'{point}_quality': int(arrays['quality'][i, number])})
            put(row, time)

        frames_in_time = ((float(common[i]), 0, int(i)) for i in valid_indices)
        pulses_in_time = ((float(t), 1, i) for i, t in enumerate(pulse_times))
        for count, (time, kind, i) in enumerate(merge(frames_in_time, pulses_in_time)):
            if cancel_event is not None and count % 4096 == 0 and cancel_event.is_set():
                raise InterruptedError('Timeline export cancelled')
            if kind == 0:
                frame_row(i)
                continue
            p = pulse_rows[i]
            covered = coverage is not None and coverage[0] <= time <= coverage[1]
            nearest = None
            if covered and len(times):
                j = int(np.searchsorted(times, time))
                candidates = (max(0, j-1), min(len(times)-1, j))
                closest = min(candidates, key=lambda k: abs(times[k]-time))
                nearest = int(frames['frame_index'][valid_indices[closest]])
            if relative_zero is not None:
                covered, nearest = p.get('sync_covered', covered), p.get('nearest_frame_index', nearest)
            row = {field: p.get(field) for field in (*PULSE_FIELDS, *QUALITY_FIELDS)}
            row.update(row_type='pulse', block_time_s=time, sync_covered=int(covered),
                       nearest_frame_index=nearest, absolute_onset_validated=int(bool(p.get('absolute_onset_validated'))))
            put(row, time)
        for i in np.flatnonzero(~np.isfinite(common)):
            if cancel_event is not None and i % 4096 == 0 and cancel_event.is_set():
                raise InterruptedError('Timeline export cancelled')
            frame_row(i)


def _float(text, missing=None):
    if text == '':
        return missing
    value = float(text)
    if not math.isfinite(value):
        raise ValueError('Timeline contains a nonfinite numeric field')
    return value


def _int(text, missing=None):
    return int(text) if text != '' else missing


def read_timeline(path, frame_count, tracked):
    """Rebuild frame arrays in decoded order and return the original pulse rows."""
    arrays = dict(frames=np.empty(frame_count, dtype=LED_DTYPE), common=np.full(frame_count, np.nan),
                  led=np.full(frame_count, -1, dtype='i1'), bl_state=np.full(frame_count, -1, dtype='i1'),
                  stim_pulse_count=np.full(frame_count, -1, dtype='i4'))
    for field in QUALITY_FIELDS:
        arrays[field] = np.full(frame_count, -1, dtype='i1')
    if tracked:
        arrays.update(pixel=np.full((frame_count, 5, 2), np.nan, dtype='f4'),
                      mm=np.full((frame_count, 5, 2), np.nan, dtype='f4'),
                      quality=np.zeros((frame_count, 5), dtype='i1'))
    seen = np.zeros(frame_count, dtype=bool)
    pulses = []
    with path.open(encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream)
        if not set(FIELDS).issubset(reader.fieldnames or ()):
            raise ValueError('Timeline is missing required columns')
        for row in reader:
            time = _float(row['block_time_s'], np.nan)
            if row['row_type'] == 'pulse':
                if not np.isfinite(time) or not row['bl_time_s']:
                    raise ValueError('Pulse requires BL and common time')
                pulse = {field: row[field] for field in (*PULSE_FIELDS, *QUALITY_FIELDS)}
                for field in ('pulse_index', 'source_sequence', 'source_row', 'nearest_frame_index'):
                    pulse[field] = _int(row[field])
                for field in ('bl_time_s', 'commanded_current_ma', 'pulse_width_ms'):
                    pulse[field] = _float(row[field])
                for field in QUALITY_FIELDS:
                    pulse[field] = _int(row.get(field, ''))
                pulse.update(common_time_s=time, sync_covered=bool(_int(row['sync_covered'], 0)),
                             absolute_onset_validated=bool(_int(row['absolute_onset_validated'], 0)))
                pulses.append(pulse)
                continue
            if row['row_type'] != 'frame':
                raise ValueError(f"Unexpected timeline row type: {row['row_type']}")
            i = int(row['frame_index'])
            if not 0 <= i < frame_count or seen[i]:
                raise ValueError(f'Invalid or repeated frame index: {i}')
            seen[i] = True
            for field in QUALITY_FIELDS:
                arrays[field][i] = _int(row.get(field, ''), -1)
            arrays['frames'][i] = (i, float(row['video_pts_s']), *(_float(row[k], np.nan) for k in
                ('led_mean', 'led_max', 'led_score')), _int(row['video_led_raw'], -1))
            arrays['common'][i] = time
            arrays['led'][i] = _int(row['video_led'], -1)
            arrays['bl_state'][i] = _int(row['bl_ttl'], -1)
            arrays['stim_pulse_count'][i] = _int(row['stim_pulse_count'], -1)
            if tracked:
                for number, point in enumerate(POINTS):
                    for key, suffix in (('pixel', 'px'), ('mm', 'mm')):
                        arrays[key][i, number] = [_float(row[f'{point}_{axis}_{suffix}'], np.nan) for axis in ('x', 'y')]
                    arrays['quality'][i, number] = _int(row[f'{point}_quality'], 0)
    if not seen.all():
        raise ValueError('Timeline misses one or more decoded frames')
    pts = arrays['frames']['time_s']
    common = arrays['common'][np.isfinite(arrays['common'])]
    if not np.isfinite(pts).all() or np.any(np.diff(pts) <= 0) or np.any(np.diff(common) <= 0):
        raise ValueError('Timeline frame times must strictly increase')
    return arrays, pulses
