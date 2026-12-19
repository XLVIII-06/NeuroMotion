"""Resumable stages for two-source experiments. Source files are read-only."""
from functools import partial
from datetime import datetime
from itertools import count
from uuid import uuid4
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import cv2

from .bl422 import load_bl422
from .calibration import calibrate_plane, CalibrationError
from .experiment import bind_parameters, discover, group_trials, select_blocks
from .named_tracking import TRACKER_VERSION
from .session import file_info, write_json
from .stimulus_sync import TTLTrace, StimulusSyncError, analog_ttl
from .optical_quality import POLICY, optical_fit
from .video import Rect
from .video_analysis import VideoAnalysisConfig, analyze_video


STAGES = ('import', 'video', 'sync', 'dataset')


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def checkpoint(cancel):
    if cancel is not None and cancel.is_set():
        raise InterruptedError('Experiment processing cancelled')


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:24]


def stage_paths(root, block, options, intr_meta, steps):
    cache = root/_digest(block.key)
    sync = bool({'sync','dataset'} & set(steps))
    paths = {}
    source = video = None
    if 'import' in steps or sync:
        source = file_info(block.csv)
        paths['import'] = cache/('import_'+_digest([3,source,file_info(block.table),block.parameters]))
    if 'video' in steps or sync:
        video = file_info(block.video)
        fields = ('led_roi','led_threshold','keyframes','plane_frame')
        settings = {k:options[k] for k in fields if k in options}
        version = TRACKER_VERSION if settings.get('keyframes') else 2
        paths['video'] = cache/('video_'+_digest([version,video,intr_meta,settings]))
    if sync:
        paths['sync'] = cache/('sync_'+_digest([3,POLICY,paths['import'].name,paths['video'].name]))
    return paths, source, video


def _result(path, stage, build, reuse_only, progress):
    cache = path.parent
    report = path/'result.json'
    if report.is_file():
        progress(f'{stage} · 复用结果')
    elif reuse_only:
        raise ValueError(f'缺少匹配的 {stage} 结果，请先勾选该步骤')
    else:
        with TemporaryDirectory(dir=cache, prefix='stage-') as folder:
            staged = Path(folder)/'result'
            staged.mkdir()
            value = build(staged)
            write_json(staged/'result.json', value)
            try:
                staged.rename(path)
            except FileExistsError:
                if not report.is_file():
                    raise
    return path, read_json(report)


def _import(block, source, cancel):
    with load_bl422(block.csv, cancel_event=cancel) as recording:
        trials, orphan = group_trials(recording.events, recording.metadata['sample_rate_hz'])
        issues = bind_parameters(trials, block.parameters)
        if orphan:
            issues.append(f'{len(orphan)} 条未归并刺激标记')
        try:
            digit, meta = analog_ttl(recording)
        except StimulusSyncError as exc:
            digit = TTLTrace(np.array([]), np.array([], dtype='i1'))
            meta = {'error': str(exc)}
        return dict(source=source, trials=trials, orphan=orphan, events=recording.events, issues=issues,
                    bl=recording.metadata, ttl=meta, edge_times=digit.times.tolist(),
                    edge_state=digit.levels.tolist(), initial=digit.initial_level)


def _video(block, settings, intrinsics, staged, progress, cancel, marker_preview):
    roi, seeds = settings.get('led_roi'), settings.get('keyframes')
    if not roi and not seeds:
        raise ValueError('请设置 LED 区域或标记点')
    plane = None
    problem = None
    if seeds and intrinsics:
        plane = staged/'plane.json'
        try:
            result = calibrate_plane(block.video, intrinsics, plane,
                                     frame_index=int(settings.get('plane_frame', 0)))
            if result['rms_reprojection_mm'] > 1:
                raise CalibrationError('Plane reprojection RMS exceeds 1 mm')
        except CalibrationError as exc:
            problem = str(exc)
            plane = None
    config = VideoAnalysisConfig(block.video, staged/'video', Rect(*roi) if roi else None,
                                 intrinsics_path=intrinsics if seeds and intrinsics else None,
                                 homography_path=plane, marker_keyframes=seeds, led_metric='mean',
                                 led_threshold=settings.get('led_threshold'), led_threshold_strategy='otsu')
    preview = partial(marker_preview, block.name) if marker_preview is not None else None
    report = analyze_video(config, progress=progress, cancel_event=cancel, marker_preview=preview)
    return dict(video=report['video'], metric=report.get('millimeter_coordinates', False),
                coordinate_system=report.get('coordinate_system', 'raw_frame'),
                coverage=report.get('marker_coverage'), calibration_issue=problem)


def _sync(imported, visual, staged):
    if 'error' in imported['ttl']:
        raise StimulusSyncError(imported['ttl']['error'], 'invalid_bl')
    times, levels = np.array(imported['edge_times']), np.array(imported['edge_state'])
    bl = TTLTrace(times, levels, imported['initial'])
    data = np.load(visual/'video/cache/video_trace.npy', allow_pickle=False)
    edges = np.flatnonzero(np.diff(data['state']))+1
    pts = data['time_s']
    optical = TTLTrace((pts[edges-1]+pts[edges])/2, data['state'][edges], int(data['state'][0]))
    frame = float(np.median(np.diff(pts)))
    fit = optical_fit(optical, bl, pts, edges, frame, imported['bl']['sample_rate_hz'])
    zero = fit.report['master_start_s']
    mapped = fit.map(pts)-zero
    opt_state = data['state'].copy()
    if fit.report['source_inverted']:
        opt_state = 1-opt_state
    valid = np.isfinite(mapped)
    index = np.searchsorted(times-zero, mapped[valid], side='right')-1
    bl_at_frame = np.full(len(data), -1, dtype=np.int8)
    bl_at_frame[valid] = np.where(index >= 0, levels[np.maximum(index, 0)], imported['initial'])
    np.save(staged/'common.npy', mapped)
    np.save(staged/'led.npy', opt_state)
    np.save(staged/'bl_state.npy', bl_at_frame)
    return dict(fit.report, frame_interval_s=frame, bl_zero_s=zero,
                coverage_s=(fit.master[[0,-1]]-zero).tolist(), video_edge_intervals_s=np.c_[pts[edges-1],pts[edges]].tolist())


class RunCancelled(InterruptedError):
    def __init__(self, report):
        super().__init__('Experiment processing cancelled')
        self.report = report


def reserve_report(output, started):
    stem = started.strftime('run_report_%Y%m%d_%H%M%S_%f')
    for n in count():
        path = output/(stem + (f'_{n}' if n else '') + '.json')
        try:
            path.touch(exist_ok=False)
            return path
        except FileExistsError:
            continue


def run_experiment(folder, output, settings, *, selected=None, steps=STAGES, tables=None,
                   progress=print, cancel_event=None, marker_preview=None, on_stage=None, expected=None):
    from .trial_dataset import dataset_destination, publish_block

    blocks, issues = discover(Path(folder), tables)
    if not steps or set(steps)-set(STAGES):
        raise ValueError('Select valid processing stages')
    chosen = select_blocks(blocks, selected)
    if not chosen:
        raise ValueError(f'没有可处理的 Block。预检：{issues}')
    output = Path(output).resolve()
    if output == Path(folder).resolve() or Path(folder).resolve() in output.parents:
        raise ValueError('请选择实验原始目录之外的输出目录')
    root = output/'cache'
    root.mkdir(parents=True, exist_ok=True)
    intrinsics = Path(settings['intrinsics']).resolve() if settings.get('intrinsics') else None
    intr_meta = file_info(intrinsics) if intrinsics else None
    report = dict(status='running', inventory_issues=issues, blocks={})
    if 'dataset' in steps:
        destination = dataset_destination(output)
        report['dataset_directory'] = str(destination)
    started = datetime.now().astimezone()
    report_path = reserve_report(output, started)
    report.update(sync_policy=POLICY, run_id=uuid4().hex, started_at=started.isoformat(), report_path=str(report_path),
                  selected=[b.key for b in chosen], steps=list(steps))
    write_json(report_path, report)
    try:
        progress(f'运行报告 · {report_path}')
        for block in chosen:
            checkpoint(cancel_event)
            progress(block.name)
            cache = root/_digest(block.key)
            cache.mkdir(exist_ok=True)
            state = report['blocks'][block.key] = dict(published=False)
            try:
                options = settings.get('blocks', {}).get(block.key, settings.get('blocks', {}).get(block.name, {}))
                paths, source, source_video = stage_paths(root,block,options,intr_meta,steps)
                state.update(cache_keys={k:p.name for k,p in paths.items()},
                             reused=[k for k,p in paths.items() if (p/'result.json').is_file()])
                if expected is not None and paths != expected[block.key]:
                    raise ValueError('输入已变更，请重新检查')
                def stage(name):
                    if on_stage:
                        on_stage(block.key,name)
                if 'import' in paths:
                    stage('import')
                    imported_path, imported = _result(paths['import'], 'import',
                        lambda _: _import(block, source, cancel_event), 'import' not in steps, progress)
                    state['import'] = dict(path=str(imported_path), trials=len(imported['trials']),
                                           issues=imported['issues'])
                if 'video' in paths:
                    stage('video')
                    video_path, video = _result(paths['video'], 'video',
                                                lambda work: _video(block, options, intrinsics, work, progress,
                                                                    cancel_event, marker_preview),
                                                'video' not in steps, progress)
                    state['video'] = dict(path=str(video_path), **video)
                checkpoint(cancel_event)
                if 'sync' in paths:
                    stage('sync')
                    sync_path, sync = _result(paths['sync'], 'sync',
                                              lambda work: _sync(imported, video_path, work),
                                              'sync' not in steps, progress)
                    state['sync'] = dict(path=str(sync_path), **sync['validation'],
                                         **{k:sync[k] for k in ('grade','baseline','retained_edges',
                                            'excluded_edges','correction_intervals','video_gaps')})
                if 'dataset' in steps:
                    stage('dataset')
                    state['dataset'] = publish_block(destination, block, options, intrinsics,
                                                     source_video, imported, video_path, video, sync_path, sync,
                                                     cancel_event=cancel_event)
                    state['published'] = True
                state['status'] = 'complete'
                stage('complete')
            except (InterruptedError, KeyboardInterrupt):
                state['status'] = 'cancelled'
                raise
            except (OSError, ValueError, KeyError, TypeError, cv2.error) as exc:
                if on_stage:
                    on_stage(block.key,'failed')
                if isinstance(exc, StimulusSyncError):
                    state['sync'] = exc.diagnostics
                state.update(status='failed', error=str(exc))
                progress(f'{block.name} · {exc}')
            write_json(report_path, report)
        report['status'] = 'partial' if issues or any(b['status'] == 'failed' for b in report['blocks'].values()) else 'experiment_complete'
    except (InterruptedError, KeyboardInterrupt):
        report['status'] = 'cancelled'
        raise RunCancelled(report)
    except Exception as exc:
        report.update(status='failed', error=str(exc))
        raise
    finally:
        report['finished_at'] = datetime.now().astimezone().isoformat()
        write_json(report_path, report)
    return report
