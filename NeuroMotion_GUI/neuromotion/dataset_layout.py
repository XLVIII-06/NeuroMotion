"""The public Subject / Session / Block / Trial directory format."""
from contextlib import contextmanager
import csv
import json
import os
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory

from .dataset_timeline import write_timeline
from .named_tracking import POINTS
from .session import file_info, write_json


VERSION = 2
MANIFEST = ('key', 'subject', 'session', 'name', 'directory', 'frame_count', 'pulse_count', 'trial_count', 'status')
README = """# NeuroMotion 数据集 v2

manifest.csv 每个 Block 一行。按相对路径进入 Subject、Session、Block 和 Trial 目录。Block 的 timeline.csv 是运动与刺激的共同时间表，Trial 文件夹里的 trial_metadata.json 保存参数和帧窗口。

## 时间和索引

| 字段 | 含义 |
| --- | --- |
| row_type | frame 为一帧，pulse 为 BL 记录的一条刺激脉冲标记 |
| block_time_s | 相对于本 Block 共同 Barker 起始标志的时间（秒） |
| video_pts_s / bl_time_s | 视频原始 PTS 或 BL 原始时间（秒） |
| frame_index / nearest_frame_index | 解码顺序中的原帧索引（从 0 开始）及脉冲最近的已同步帧 |
| video_led / bl_ttl | 逻辑 TTL 状态，0 为低，1 为高 |
| stim_pulse_count | 本帧时刻至下一帧时刻的左闭右开区间内的脉冲标记数 |
| trial_id / pulse_index | 脉冲所属 Trial 和从 1 开始的串内序号 |
| sync_covered | 此行时刻处于可信同步范围为 1，否则为 0 |

同一时刻帧行优先。公共时间未知的帧在表尾按帧号排列。CSV 空字段表示不适用或缺失，数值 0 保留实际含义。无下一帧时间时脉冲数留空。BL 标记时刻使用设备导出的时间，absolute_onset_validated 记录实际输出起点的校验状态。

## 坐标和质量

手动修正保存在 Block 的 marker_edits.json 中，以视频绝对帧号和关节点名称定位。回看与导出 Trial 时按顺序应用修正，pixel 为空表示人工判定缺失。timeline.csv、覆盖率与原始审核状态保留自动处理结果。

五点为 iliac_crest（髂嵴）、greater_trochanter（大转子）、lateral_knee（膝外侧）、lateral_malleolus（外踝）和 toe（趾部）。坐标列带 px 或 mm 后缀。质量值 0 表示缺失，1 表示已观测，2 表示匹配置信度不足或重捕获后身份未确认。Block 的坐标系、标定和同步质量见 block_metadata.json。单帧分析请按各点质量筛选，Trial 的 eligible 不能代替逐帧检查。同步等级 A 为正常，B 为局部校正。sync_corrected 表示局部校正，video_gap 在帧行表示到下一帧有画面缺口，在脉冲行表示事件位于缺口中。空值表示未知。

## Trial 回看和导出

Trial 元数据的 frame_start 和 frame_stop_exclusive 是左闭右开的原帧范围。无可用范围时为 null。选帧按 frame_index，选脉冲按 trial_id。Trial 相对时间以首个刺激标记为 0。NeuroMotion 可打开整个数据集，也可在回看页按需导出单个 Trial。移动数据集时，可用回看页的便携打包复制视频，或在移动后重新定位源视频。复制与重新定位时核对源视频指纹。

Trial 元数据的 parameters.channel 和 parameters.notes 保留参数表中的刺激触点组合和人工备注。带方向标注的 Block 可读取 parameters.response_direction，取值 forward（向前运动）、backward（向后运动）或 no_significant_response（无显著运动响应）。空白备注表示未标注。
"""


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def slug(value):
    tag = re.sub(r'[^\w-]+', '-', str(value)).strip('-_')
    if not tag:
        raise ValueError(f'Invalid dataset ID: {value}')
    return tag


def block_directory(ids):
    subject = re.fullmatch(r'(\d{8})#(\d+)', ids['subject'])
    subject_id = f'{subject[1]}-{int(subject[2]):02}' if subject else slug(ids['subject'])
    block = re.search(r'_(B\d+)$', ids['name'], flags=re.I)
    name = block[1].upper() if block else slug(ids['name'])
    return Path(f'sub-{subject_id}')/f"ses-{slug(ids['session'])}"/f'block-{name}'


def trial_directory(block, trial_id):
    return block/f'trial-{slug(trial_id)}'


def within(root, path):
    path = path.resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError(f'Invalid dataset path: {path}')
    return path


def read_manifest(root):
    with (root/'manifest.csv').open(encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream)
        if tuple(reader.fieldnames or ()) != MANIFEST:
            raise ValueError('Invalid dataset manifest')
        return list(reader)


def _write_manifest(root, rows, temporary):
    path = temporary/'manifest.csv'
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=MANIFEST)
        writer.writeheader()
        writer.writerows(sorted(rows, key=lambda item: item['key']))
    path.replace(root/'manifest.csv')


@contextmanager
def _writer_lock(root):
    # The OS releases the lock when an interrupted process closes the handle.
    with (root/'.publish.lock').open('a+b') as stream:
        stream.seek(0)
        if os.name == 'nt':
            import msvcrt
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise ValueError('Dataset is being written by another process') from exc
        else:
            import fcntl
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError('Dataset is being written by another process') from exc
        yield


def marker_source(meta):
    return dict(key=meta['key'], video=meta['video']['sha256'], frames=meta['frame_count'],
                coordinates=meta['coordinate_system'],
                intrinsics=meta['calibration'].get('intrinsics.json', {}).get('sha256'))


def write_block(root, ids, metadata, arrays, trials, pulses, calibration, *, cancel_event=None):
    root = Path(root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    if (root/'manifest.json').exists():
        raise ValueError('Select a v2 destination outside the existing v1 dataset')
    target = within(root, root/block_directory(ids))
    target.parent.mkdir(parents=True, exist_ok=True)
    meta = {**metadata, **ids, 'tracked': 'quality' in arrays}
    with TemporaryDirectory(dir=root, prefix='.block-') as temporary:
        temporary = Path(temporary)
        staged = temporary/'prepared'
        staged.mkdir()
        calibration_info = {}
        for file, source in calibration.items():
            copied = staged/file
            shutil.copy2(source, copied)
            calibration_info[file] = {**file_info(copied), 'path': file}
        meta['calibration'] = calibration_info
        write_json(staged/'block_metadata.json', meta)
        coverage = (meta.get('sync') or {}).get('coverage_s')
        write_timeline(staged/'timeline.csv', arrays, pulses, coverage, cancel_event=cancel_event)
        trial_names = set()
        for trial in trials:
            directory = trial_directory(staged, trial['trial'])
            tag = directory.name.casefold()
            if tag in trial_names:
                raise ValueError(f"Repeated Trial directory: {trial['trial']}")
            trial_names.add(tag)
            write_json(directory/'trial_metadata.json', {**trial, **ids, 'timeline_path': '../timeline.csv'})

        with _writer_lock(root):
            header = root/'dataset.json'
            if header.exists() and read_json(header).get('schema_version') != VERSION:
                raise ValueError('Unsupported dataset layout version')
            rows = read_manifest(root) if (root/'manifest.csv').is_file() else []
            path = target.relative_to(root).as_posix()
            for row in rows:
                other = Path(row['directory'])
                if ((other.as_posix().casefold() == path.casefold() and row['key'] != ids['key'])
                        or (other.parts[0].casefold() == target.parent.parent.name.casefold()
                            and row['subject'] != ids['subject'])
                        or (other.parent.as_posix().casefold() == target.relative_to(root).parent.as_posix().casefold()
                            and row['session'] != ids['session'])):
                    raise ValueError(f'Conflicting dataset directory: {path}')
            status = ('needs_review' if meta.get('issues') or meta.get('calibration_issue')
                      or (meta.get('sync') or {}).get('grade') == 'B'
                      or (meta.get('sync') or {}).get('video_gaps')
                      or (meta['tracked'] and not meta.get('seeds_confirmed'))
                      or any(not t['eligible'] for t in trials) else 'complete')
            if not meta['tracked']:
                status = 'sync_only'
            item = dict(ids, directory=path, frame_count=len(arrays['frames']), pulse_count=len(pulses),
                        trial_count=len(trials), status=status)
            rows = [row for row in rows if row['key'] != ids['key']]+[item]
            if not header.is_file():
                (root/'README.md').write_text(README, encoding='utf-8')
                write_json(header, dict(schema_version=VERSION, points=POINTS, time_unit='s', manifest='manifest.csv'))
            if target.exists():
                changes = target/'marker_edits.json'
                if changes.exists():
                    document = read_json(changes)
                    if document['history']:
                        if not meta['tracked'] or document['source'] != marker_source(meta):
                            raise ValueError('已有手动修正与新视频或坐标系不匹配，请另选输出目录')
                        shutil.copy2(changes, staged/changes.name)
            session_file = target.parent/'session_metadata.json'
            session = read_json(session_file) if session_file.is_file() else {}
            session.update(subject=ids['subject'], session=ids['session'])
            by_block = session.setdefault('calibration_by_block', {})
            by_block[ids['name']] = {file: {**item, 'path': f'{target.name}/{file}'}
                                     for file, item in calibration_info.items()}
            write_json(session_file, session)
            backup = temporary/'previous'
            if target.exists():
                previous = read_json(target/'block_metadata.json')
                if previous['key'] != ids['key']:
                    raise ValueError(f'Conflicting Block path: {path}')
                target.rename(backup)
            try:
                staged.rename(target)
                _write_manifest(root, rows, temporary)
            except BaseException:
                if target.exists():
                    target.rename(staged)
                if backup.exists():
                    backup.rename(target)
                raise
    return item


def collect_pulses(trials, orphan, zero):
    """Move pulse observations from per-Trial records into the common timeline."""
    assigned = []
    for trial in trials:
        for index, pulse in enumerate(trial.pop('pulses', ()), 1):
            assigned.append({**pulse, 'trial_id': trial['trial'], 'pulse_index': index})
    assigned.extend(dict(p, common_time_s=p['bl_time_s']-zero) for p in orphan)
    return assigned
