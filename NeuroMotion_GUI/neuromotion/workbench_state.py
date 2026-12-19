from pathlib import Path
import math

from .experiment_run import stage_paths, read_json, checkpoint
from .session import file_info
from .trial_dataset import DEFAULT_WINDOW_S


def preflight(blocks, settings, steps, output, cancel=None):
    intr = file_info(Path(settings['intrinsics']).resolve()) if settings.get('intrinsics') else None
    checks = {}
    for b in blocks:
        checkpoint(cancel)
        opts = settings['blocks'].get(b.key,settings['blocks'].get(b.name,{}))
        result = checks[b.key] = dict(errors=[], reuse=[], notes=[], paths={})
        errors, notes = result['errors'], result['notes']
        try:
            paths, _, _ = stage_paths(output/'cache',b,opts,intr,steps)
            result['paths'] = paths
            for name,path in paths.items():
                report = path/'result.json'
                if report.is_file():
                    read_json(report)
                    result['reuse'].append(name)
                elif name not in steps:
                    errors.append('请补选 TTL 对齐' if name == 'sync' else '请补选 '+name)
            if 'video' in paths:
                seeds = opts.get('keyframes',{})
                if not opts.get('led_roi') and ('sync' in paths or not seeds):
                    errors.append('请框选 LED')
                if any(len(group)!=5 for group in seeds.values()):
                    errors.append('请补齐或清空未完成的五点')
                if not seeds:
                    notes.append('无运动点位')
                elif not opts.get('seeds_confirmed'):
                    notes.append('点位未核对')
                notes.append('尝试毫米标定' if intr and seeds else '无毫米坐标')
            if 'dataset' in steps:
                a,z = (float(opts.get(key, DEFAULT_WINDOW_S)) for key in ('before_s','after_s'))
                if not all(math.isfinite(v) and v>=0 for v in (a,z)):
                    errors.append('时间窗无效')
                notes.append(f'前 {a:g} s / 后 {z:g} s')
        except (ValueError, OSError, TypeError) as exc:
            errors.append(str(exc))
    return checks
