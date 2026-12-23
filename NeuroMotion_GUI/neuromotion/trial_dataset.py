"""Replay, export and package a hierarchical experiment dataset."""
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

import numpy as np

from .dataset_layout import VERSION, collect_pulses, read_json, read_manifest, trial_directory, within, write_block
from .dataset_timeline import read_timeline, write_timeline
from .experiment import VIDEO_SUFFIXES
from .marker_edits import apply_points
from .session import file_info, write_json


DEFAULT_WINDOW_S = 1


def dataset_destination(output):
    candidate = output/'dataset'
    return output/'dataset_v2' if (candidate/'manifest.json').is_file() else candidate


def review_intervals(sync, left, right):
    def hits(name):
        return [item['id'] for item in sync.get(name, [])
                if item['common_s'] and left < item['common_s'][1] and right > item['common_s'][0]]
    corrected, gaps = hits('correction_intervals'), hits('video_gaps')
    return dict(sync_review_required=bool(corrected), motion_review_required=bool(gaps),
                correction_ids=corrected, gap_ids=gaps)


def publish_block(root, block, options, intrinsics, source, imported, visual, video, sync_path, sync,
                  *, cancel_event=None):
    before, after = (float(options.get(key, DEFAULT_WINDOW_S)) for key in ('before_s','after_s'))
    if not np.isfinite([before, after]).all() or min(before, after) < 0:
        raise ValueError('Trial window durations must be finite and nonnegative')
    arrays = {name: np.load(sync_path/f'{name}.npy', allow_pickle=False)
              for name in ('common', 'led', 'bl_state')}
    arrays['frames'] = np.load(visual/'video/cache/video_trace.npy', allow_pickle=False)
    track_path = visual/'video/cache/tracking.npy'
    calibration = {}
    if track_path.is_file():
        tracking = np.load(track_path, allow_pickle=False).reshape(-1, 5)
        arrays.update(pixel=np.stack([tracking['u_px'],tracking['v_px']], axis=-1).astype('float32'),
                      mm=np.stack([tracking['X_mm'],tracking['Y_mm']], axis=-1).astype('float32'),
                      quality=tracking['quality'])
        if intrinsics:
            calibration['intrinsics.json'] = intrinsics
        if video['metric']:
            calibration['plane.json'] = visual/'plane.json'
    common = arrays['common']
    finite = np.flatnonzero(np.isfinite(common))
    times = common[finite]
    quality = arrays.get('quality')
    meta = dict(video=source, coordinate_system=video['coordinate_system'], metric=video['metric'],
                seeds_confirmed=options.get('seeds_confirmed', False), coverage=video['coverage'],
                calibration_issue=video['calibration_issue'], role='rest' if not imported['trials'] and
                any('静息' in row['notes'] for row in block.parameters) else 'stimulus',
                issues=imported['issues'], parameter_source=file_info(block.table),
                bl_source=imported['source'], frame_count=len(common), sync=sync,
                video_timing=video['video'])
    trials = []
    usable = 0
    for original in imported['trials']:
        trial = {**original, 'issues': [*original['issues'],*imported['issues']]}
        pulses = [dict(p, common_time_s=p['bl_time_s']-sync['bl_zero_s']) for p in trial['pulses']]
        first, last = pulses[0]['common_time_s'], pulses[-1]['common_time_s']
        left, right = first-before, last+after
        begin = int(np.searchsorted(times, left))
        end = int(np.searchsorted(times, right, side='right'))
        start_frame, stop_frame = (int(finite[begin]), int(finite[end-1])+1) if end > begin else (None,None)
        covered = bool(len(times) and sync['coverage_s'][0] <= first <= last <= sync['coverage_s'][1])
        truncated = bool(not len(times) or left < sync['coverage_s'][0] or right > sync['coverage_s'][1])
        if not covered:
            trial['issues'].append('刺激在可信同步范围之外')
        has_points = bool(quality is not None and start_frame is not None and
                          np.all(np.any(quality[start_frame:stop_frame] == 1, axis=0)))
        trial.update(review_intervals(sync, left, right))
        if trial['sync_review_required']:
            trial['issues'].append('局部同步校正，待复核')
        eligible = bool(covered and not truncated and has_points and meta['seeds_confirmed'] and not trial['issues'])
        usable += eligible
        trial.update(pulses=pulses, onset_s=first, last_pulse_s=last, requested_s=[left,right],
                     actual_s=[float(common[start_frame]),float(common[stop_frame-1])] if start_frame is not None else None,
                     truncated=truncated, eligible=eligible, motion_available=has_points)
        trials.append(dict(trial, frame_start=start_frame, frame_stop_exclusive=stop_frame))
    ids = dict(key=block.key, subject=block.subject, session=block.session, name=block.name)
    records = collect_pulses(trials, imported.get('orphan', []), sync['bl_zero_s'])
    if sync.get('grade'):
        flags = np.where(np.isfinite(common), 0, -1).astype('i1')
        arrays['sync_corrected'] = flags
        arrays['video_gap'] = np.zeros(len(common), dtype='i1')
        for item in sync['video_gaps']:
            arrays['video_gap'][item['frames'][0]] = 1
        for item in sync['correction_intervals']:
            left, right = item['common_s']
            flags[(common>left) & (common<right)] = 1
        for pulse in records:
            time = pulse['common_time_s']
            if sync['coverage_s'][0] <= time <= sync['coverage_s'][1]:
                hit = review_intervals(sync, time, time)
                pulse.update(sync_corrected=int(hit['sync_review_required']),
                             video_gap=int(hit['motion_review_required']))
    item = write_block(root, ids, meta, arrays, trials, records, calibration, cancel_event=cancel_event)
    return dict(trials=len(trials), eligible=usable, role=meta['role'], metric=video['metric'],
                sync_review_trials=[t['trial'] for t in trials if t['sync_review_required']],
                motion_review_trials=[t['trial'] for t in trials if t['motion_review_required']],
                needs_review=item['status'] != 'complete', directory=str(root/item['directory']))


class TrialDataset:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self._timeline_cache = None
        self._verified_videos = {}
        header = self.root/'dataset.json'
        if not header.is_file() or not (self.root/'manifest.csv').is_file():
            raise ValueError('请选择含 dataset.json 和 manifest.csv 的分层数据集根目录。')
        self.version = read_json(header).get('schema_version')
        if self.version != VERSION:
            raise ValueError(f'数据集版本 {self.version} 不受支持，需要 v{VERSION}。')

    def blocks(self):
        return read_manifest(self.root)

    def trials(self, key):
        assets, _ = self.block(key)
        rows = []
        for path in assets.glob('trial-*/trial_metadata.json'):
            trial = read_json(within(assets, path))
            rows.append(dict(id=trial['trial'], metadata=json.dumps(trial, ensure_ascii=False)))
        return sorted(rows, key=lambda row: (len(row['id']),row['id']))

    def block(self, key):
        entry = next((row for row in self.blocks() if row['key'] == key), None)
        if entry is None:
            raise KeyError(key)
        assets = within(self.root,self.root/entry['directory'])
        meta = read_json(assets/'block_metadata.json')
        if meta['key'] != key:
            raise ValueError('Block metadata does not match the dataset index')
        return assets,meta

    def _trial(self, assets, key, trial_id):
        path = within(assets, trial_directory(assets,trial_id)/'trial_metadata.json')
        if not path.is_file():
            raise KeyError(trial_id)
        data = read_json(path)
        if (data['trial'] != trial_id or data['key'] != key
                or (path.parent/data['timeline_path']).resolve() != (assets/'timeline.csv').resolve()):
            raise ValueError('Trial metadata does not reference this Block')
        return data

    def _timeline(self, assets, meta):
        path = assets/'timeline.csv'
        stat = path.stat()
        fingerprint = (path, stat.st_mtime_ns, stat.st_size, stat.st_ino, meta['frame_count'], meta['tracked'])
        if self._timeline_cache is None or self._timeline_cache[0] != fingerprint:
            self._timeline_cache = (fingerprint, *read_timeline(path,meta['frame_count'],meta['tracked']))
        return self._timeline_cache[1:]

    def load(self, key, trial_id=None):
        assets, meta = self.block(key)
        start, stop = 0, meta['frame_count']
        trial = None
        if trial_id is not None:
            trial = self._trial(assets,key,trial_id)
            start,stop = trial['frame_start'],trial['frame_stop_exclusive']
            if start is None and stop is None:
                start = stop = 0
            if type(start) is not int or type(stop) is not int or not 0 <= start <= stop <= meta['frame_count']:
                raise ValueError('Invalid Trial frame range')
        selection = slice(start,stop)
        full, pulses = self._timeline(assets,meta)
        arrays = {name: values[selection].copy() for name, values in full.items()}
        if trial is not None:
            trial['pulses'] = [dict(p) for p in pulses if p['trial_id'] == trial_id]
        edits = apply_points(assets, meta, arrays, start, stop)
        coords = arrays.get('mm' if meta['metric'] else 'pixel')
        mask = arrays['quality'] == 1 if coords is not None else None
        body = np.where((mask & mask[:, :1])[..., None], coords-coords[:, :1], np.nan) if coords is not None else None
        return dict(assets=assets, block=meta, trial=trial, indices=np.arange(start,stop),
                    relative_s=arrays['common']-trial['onset_s'] if trial else arrays['common'],
                    body=body, mask=mask, edits=edits, **arrays)

    def relocate(self, key, path):
        assets, meta = self.block(key)
        current = file_info(path)
        if meta['video']['sha256'] != current['sha256']:
            raise ValueError('Selected video does not match the source fingerprint')
        meta['video'] = current
        write_json(assets/'block_metadata.json', meta)

    def package(self, target, *, progress=print, cancel_event=None):
        from .experiment_run import checkpoint

        target = Path(target).resolve()
        if target.exists() or self.root in target.parents:
            raise ValueError('Select a new folder outside the dataset')
        target.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=target.parent, prefix='dataset-') as temporary:
            staged = Path(temporary)/'package'
            staged.mkdir()
            for name in ('dataset.json','manifest.csv','README.md'):
                shutil.copy2(self.root/name, staged/name)
            for entry in self.blocks():
                checkpoint(cancel_event)
                name = entry['name']
                assets, meta = self.block(entry['key'])
                destination = staged/assets.relative_to(self.root)
                shutil.copytree(assets, destination, ignore=shutil.ignore_patterns(*('video'+ext for ext in VIDEO_SUFFIXES)))
                shutil.copy2(assets.parent/'session_metadata.json', destination.parent/'session_metadata.json')
                original = self.video_path(meta)
                if original.stat().st_size != meta['video']['size_bytes']:
                    raise ValueError(f'Video size changed: {name}')
                checkpoint(cancel_event)
                progress(name)
                copied = destination/('video'+original.suffix.lower())
                shutil.copy2(original, copied)
                if file_info(copied)['sha256'] != meta['video']['sha256']:
                    raise ValueError(f'Video fingerprint changed: {name}')
                meta['video']['path'] = copied.relative_to(staged).as_posix()
                write_json(destination/'block_metadata.json',meta)
            checkpoint(cancel_event)
            staged.rename(target)
        return dict(status='experiment_package_complete', directory=str(target))

    def export_trial(self, key, trial_id, output):
        view = self.load(key, trial_id)
        output = Path(output).resolve()
        if output.exists():
            raise FileExistsError(output)
        coverage = (view['block'].get('sync') or {}).get('coverage_s')
        with TemporaryDirectory(dir=output.parent, prefix='trial-') as temporary:
            staged = Path(temporary)/output.name
            write_timeline(staged, view, view['trial']['pulses'], coverage, relative_zero=view['trial']['onset_s'])
            staged.rename(output)
        return output

    def video_path(self, metadata):
        path = Path(metadata['video']['path'])
        if path.is_absolute():
            return path
        relative = (self.root/path).resolve()
        if not relative.is_relative_to(self.root):
            raise ValueError('Invalid relative video path')
        return relative

    def verified_video_path(self, metadata):
        source = metadata['video']
        path = self.video_path(metadata)
        stat = path.stat()
        fingerprint = (stat.st_mtime_ns, stat.st_size, stat.st_ino, source['sha256'])
        if self._verified_videos.get(path) != fingerprint:
            if stat.st_size != source['size_bytes'] or file_info(path)['sha256'] != source['sha256']:
                raise ValueError('Video does not match the recorded source fingerprint')
            self._verified_videos[path] = fingerprint
        return path
