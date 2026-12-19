"""Discover experiment blocks and reconcile recorded stimulation with the session table."""
from __future__ import annotations

import csv
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
import re

from .bl422 import BURST, STIMULATE, csv_encoding


VIDEO_SUFFIXES = ('.mp4', '.avi')
VIDEO_FILE_TYPES = [('视频 (MP4 / AVI)', ' '.join('*'+ext for ext in VIDEO_SUFFIXES))]


TABLE = re.compile(r'Subject(\d{8}#[^_]+)_Session(\d{8})', re.I)
SHORT_BLOCK = re.compile(r'B\d+', re.I)
DIRECTION_LABELS = {'forward': '向前运动', 'backward': '向后运动',
                    'no_significant_response': '无显著运动响应'}
COLUMNS = dict(zip(
    ('block', 'trial', 'mode', 'kind', 'current_ma', 'width_ms', 'gap_ms', 'frequency_hz', 'count', 'channel', 'notes'),
    ('组别Block', '试次Trail', '刺激模式', '刺激方式（单/串）', '幅度/步进（mA）', '波宽（ms）',
     '波间隔（ms）', '刺激频率/步进（Hz）', '串长（个）', '刺激通道', '备注'),
))


@dataclass(frozen=True)
class Block:
    subject: str
    session: str
    name: str
    video: Path
    csv: Path
    table: Path
    parameters: list[dict]

    @property
    def key(self):
        return f'{self.subject}/{self.session}/{self.name}'


def block_names(name, session):
    """The exact stem and its short/dated counterpart for this Session only."""
    prefix = f'{session[:4]}-{session[4:6]}-{session[6:8]}_'
    if SHORT_BLOCK.fullmatch(name):
        return name, prefix+name
    short = name.removeprefix(prefix)
    if short != name and SHORT_BLOCK.fullmatch(short):
        return name, short
    return (name,)


def discover(folder: Path, tables=None):
    folder = Path(folder).resolve()
    paths = [Path(p).resolve() for p in tables] if tables else sorted(
        p for p in folder.glob('*.csv') if TABLE.fullmatch(p.stem))
    candidates = {}
    for path in sorted(folder.iterdir()):
        if path.suffix.lower() in VIDEO_SUFFIXES and path.is_file():
            candidates.setdefault(path.stem, []).append(path)
    videos = {stem: paths[0] for stem, paths in candidates.items()}
    records = {p.stem: p for p in folder.glob('*.csv') if not TABLE.fullmatch(p.stem)}
    media = videos.keys() | records.keys()
    groups, ambiguities, issues = {}, {}, []
    for table in paths:
        match = TABLE.fullmatch(table.stem)
        if not match:
            raise ValueError(f'Invalid parameter table name: {table.name}')
        subject, session = match.groups()
        with table.open(encoding=csv_encoding(table), newline='') as stream:
            reader = csv.DictReader(stream)
            if not set(COLUMNS.values()).issubset(reader.fieldnames or ()):
                raise ValueError(f'Unexpected parameter headers: {table.name}')
            for row in reader:
                values = {key: (row[col] or '').strip() for key, col in COLUMNS.items()}
                name = values.pop('block')
                if not name or Path(name).name != name or any(c in name for c in ':\\/'):
                    raise ValueError(f'Invalid block in {table.name}:{reader.line_num}')
                if name in media and not SHORT_BLOCK.fullmatch(name):
                    matches = [name]
                else:
                    matches = [stem for stem in block_names(name, session) if stem in media]
                for stem in matches or [name]:
                    groups.setdefault(stem, {}).setdefault((subject, session, table), []).append(
                        dict(values, table_block=name, source_row=reader.line_num))
                    if len(matches) > 1:
                        ambiguities[stem] = matches
    blocks = []
    for name in sorted(videos.keys() | records.keys() | groups.keys()):
        choices = groups.get(name, {})
        duplicate = len(candidates.get(name, [])) > 1
        if duplicate or name not in videos or name not in records or len(choices) != 1 or name in ambiguities:
            issue = dict(block=name, video=name in videos, csv=name in records,
                         tables=[str(item[2]) for item in choices])
            if name in ambiguities:
                issue.update(reason='Block 简称对应多个文件名', candidates=ambiguities[name])
            if duplicate:
                files = [p.name for p in candidates[name]]
                issue.update(reason='同名视频冲突，请只保留一个版本：'+'、'.join(files), candidates=files)
            issues.append(issue)
            continue
        (subject, session, table), rows = next(iter(choices.items()))
        blocks.append(Block(subject, session, name, videos[name], records[name], table, rows))
    return blocks, issues


def select_blocks(blocks, selected):
    if selected is None:
        return blocks
    keys = set()
    for selector in selected:
        matches = [b for b in blocks if selector == b.key or selector == b.name]
        if not matches:
            matches = [b for b in blocks if selector in block_names(b.name, b.session)]
        if len(matches) > 1:
            raise ValueError(f'Block {selector} 对应多个记录，请使用完整 Subject/Session/Block 标识。')
        if not matches:
            raise ValueError(f'找不到配对的 Block {selector}')
        keys.add(matches[0].key)
    return [b for b in blocks if b.key in keys]


def sweep(text):
    """Expand decimal settings with both endpoints and the supplied step direction."""
    if text in ('', '/'):
        return [None]
    try:
        if '~' not in text:
            value = Decimal(text)
            if not value.is_finite():
                raise ValueError(f'Nonfinite value: {text}')
            return [value]
        start, rest = text.split('~')
        stop, step = rest.split('/')
        a, b, d = map(Decimal, (start, stop, step))
        if not all(x.is_finite() for x in (a, b, d)) or d == 0:
            raise ValueError(f'Invalid sweep: {text}')
        n = (b-a)/d
        if n != n.to_integral_value() or not 0 <= n <= 10000:
            raise ValueError(f'Invalid sweep endpoints or direction: {text}')
        return [a+i*d for i in range(int(n)+1)]
    except InvalidOperation as exc:
        raise ValueError(f'Invalid numeric setting: {text}') from exc


def group_trials(events, fs):
    trials, orphan = [], []
    active = None
    for event in events:
        raw = event['raw_event_text']
        burst = BURST.fullmatch(raw)
        head = burst or STIMULATE.fullmatch(raw)
        if head:
            active = dict(trial=f'T{len(trials)+1:02d}', current_ma=float(head[1]),
                          frequency_hz=float(burst[2]) if burst else None,
                          declared_count=int(burst[3]) if burst else 1,
                          kind='串' if burst else '单', pulses=[event], issues=[])
            trials.append(active)
        elif raw.casefold() == 'stimulate':
            if active and active['kind'] == '串' and len(active['pulses']) < active['declared_count']:
                active['pulses'].append(event)
            else:
                orphan.append(event)
                if active:
                    active['issues'].append('额外脉冲')
        elif raw.casefold().startswith('stimulate'):
            orphan.append(event)
    for trial in trials:
        pulses = trial['pulses']
        if len(pulses) != trial['declared_count']:
            trial['issues'].append('串长与脉冲数不符')
        hz = trial['frequency_hz']
        if hz is not None and (hz <= 0 or any(
                abs(b['bl_time_s']-a['bl_time_s']-1/hz) > max(2/fs, .002/hz)
                for a, b in zip(pulses, pulses[1:]))):
            trial['issues'].append('组内脉冲间距异常')
    return trials, orphan


def bind_parameters(trials, rows):
    """Attach table evidence only where the sequence can be reconciled."""
    expected = []
    issues = []
    direction_block = any((row.get('notes') or '').strip().casefold() in ('forward', 'backward') for row in rows)
    for row in rows:
        kind = row['kind']
        if not trials and kind in ('', '/'):
            continue
        current, hz = sweep(row['current_ma']), sweep(row['frequency_hz'])
        explicit = row['trial'] not in ('', '/')
        if explicit and max(len(current), len(hz)) != 1:
            raise ValueError(f"Explicit trial cannot specify a sweep: {row['trial']}")
        if len(current) > 1 and len(hz) > 1:
            raise ValueError('A simultaneous current and frequency sweep needs explicit trial rows')
        for index in range(max(len(current), len(hz))):
            item = dict(raw=row, current_ma=current[index % len(current)],
                        frequency_hz=hz[index % len(hz)])
            expected.append(item)
    repeated_fixed = len(expected) == 1 and all(
        '~' not in expected[0]['raw'][k] for k in ('current_ma', 'frequency_hz')
    ) and expected[0]['raw']['trial'] in ('', '/')
    if repeated_fixed:
        expected *= len(trials)
    if len(trials) != len(expected):
        issues.append(f'参数表期望 {len(expected)} 个 Trial，实际 {len(trials)} 个')
    keys = [x['raw']['trial'] for x in expected if x['raw']['trial'] not in ('', '/')]
    if len(set(keys)) != len(keys):
        issues.append('参数表 Trial 编号重复')
    for i, trial in enumerate(trials):
        if issues:
            trial['issues'].extend(issues)
            continue
        item = expected[i]
        row = item['raw']
        if row['trial'] not in ('', '/', trial['trial']):
            trial['issues'].append('Trial 序号不符')
        for key in ('current_ma', 'frequency_hz'):
            target = item[key]
            value = trial[key]
            if target is not None and (value is None or abs(float(target)-value) > 1e-6):
                trial['issues'].append(f'{key} 与参数表不符')
        if row['kind'] not in ('', '/', trial['kind']):
            trial['issues'].append('刺激方式不符')
        if row['count'] not in ('', '/') and int(row['count']) != trial['declared_count']:
            trial['issues'].append('参数表串长不符')
        trial['parameters'] = {**row,
                               'planned_current_ma': float(item['current_ma']) if item['current_ma'] is not None else None,
                               'planned_frequency_hz': float(item['frequency_hz']) if item['frequency_hz'] is not None else None,
                               'pulse_width_ms': float(sweep(row['width_ms'])[0]) if row['width_ms'] not in ('', '/') else None,
                               'pulse_gap_ms': float(sweep(row['gap_ms'])[0]) if row['gap_ms'] not in ('', '/') else None}
        if direction_block:
            note = (row.get('notes') or '').strip().casefold()
            if note in ('forward', 'backward', '-'):
                trial['parameters']['response_direction'] = 'no_significant_response' if note == '-' else note
    return issues
