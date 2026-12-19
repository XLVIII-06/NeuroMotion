"""Validate optical TTL pairs without changing either recorded edge sequence."""
import numpy as np

from .stimulus_sync import StimulusSyncError, fit_bl_clock, protocol

POLICY = dict(version=1, long=1.5, short=.5, max_run=2, fraction=.02,
              max_total=10, trend=8, min_support=2, min_keep=10, span=3.25)


def _reject(reason, **details):
    raise StimulusSyncError('局部同步校正失败 · '+reason, 'unsafe_repair', **details)


def _trend(x, y, center):
    if len(x) < POLICY['min_support']:
        _reject('可靠边沿不足')
    return np.polyfit(x-center, y, 1)[1]


def _candidates(source, master, widths, limit):
    ia = protocol(source)['stable_indices']
    ib = protocol(master, allow_inversion=False)['stable_indices']
    n = min(len(ia), len(ib))
    ia = ia[:n]
    x, y = source.times[ia], master.times[ib[:n]]
    half = np.median(np.diff(y))
    wide = widths[ia] > POLICY['long']*limit
    indices = np.flatnonzero(wide)
    groups = np.split(indices, np.flatnonzero(np.diff(indices)>1)+1)
    rejected, ranges = [], []
    for group in groups:
        if not len(group):
            continue
        l, r = int(group[0])-1, int(group[-1])+1
        if l < 0 or r >= n:
            _reject('首末边沿缺少双侧约束')
        predicted = np.interp(x[group], x[[l,r]], y[[l,r]])
        residual = y[group]-predicted
        if np.max(abs(residual)) <= limit:
            continue
        if (len(group)>POLICY['max_run'] or y[r]-y[l]>POLICY['span']*half
                or np.max(widths[ia[group]]) >= half/2):
            _reject('连续异常过长或可能漏沿')
        # Do not cross another wide edge to obtain local support.
        before = max([l-POLICY['trend']+1, 0]+[int(i)+1 for i in indices if i<l])
        after = min([r+POLICY['trend'], n]+[int(i) for i in indices if i>r])
        mid = (x[l]+x[r])/2
        jump = _trend(x[before:l+1],y[before:l+1],mid)-_trend(x[r:after],y[r:after],mid)
        if abs(jump)>limit:
            _reject('双侧时钟趋势不一致', jump_s=float(jump))
        ranges.append(dict(id=f'C{len(ranges)+1}', video_s=[float(x[l]),float(x[r])],
                           master_s=[float(y[l]),float(y[r])], trend_difference_s=float(jump)))
        for k, error in zip(group,residual):
            rejected.append(dict(pair=int(k), edge=int(ia[k]), residual_s=float(error),
                                 master_s=float(y[k]), supports=[l,r], interval=ranges[-1]['id']))
    if not rejected or len(rejected)>min(POLICY['max_total'], max(2,int(n*POLICY['fraction']))) or n-len(rejected)<POLICY['min_keep']:
        _reject('无可校正的长帧边沿或剔除数量超限', excluded_count=len(rejected))
    return rejected, ranges


def optical_fit(source, master, pts, edges, limit, sample_rate):
    dt = np.diff(pts)
    if not len(dt) or not np.isfinite(pts).all() or np.any(dt<=0):
        _reject('无效视频时间戳')
    options = dict(rms_limit_s=limit, max_limit_s=limit, optical_source=True)
    excluded, intervals = [], []
    try:
        fit = fit_bl_clock(source, master, **options)
        baseline = dict(affine=fit.report['affine_leave_one_out'],
                        piecewise=fit.report['piecewise_leave_one_out'])
    except StimulusSyncError as exc:
        baseline = exc.diagnostics
        if baseline['reason'] != 'residual':
            raise
        try:
            excluded, intervals = _candidates(source, master, dt[edges-1], limit)
            fit = fit_bl_clock(source, master, exclude=[e['pair'] for e in excluded], **options)
            for item in excluded:
                k = item['edge']
                i = int(edges[k])
                bounds = pts[i-1:i+1]
                lo, hi = fit.map(bounds)
                if not lo-1/sample_rate <= item['master_s'] <= hi+1/sample_rate:
                    _reject('BL 翻转在视频观测区间外', edge=k)
                item.update(frames=[i-1,i], video_s=bounds.tolist(), width_s=float(dt[i-1]),
                            level=int(source.levels[k]), reason='long_interval')
        except StimulusSyncError as failure:
            failure.diagnostics.update(baseline=baseline, excluded_edges=excluded)
            raise
    zero = fit.report['master_start_s']
    for item in intervals:
        item['common_s'] = [v-zero for v in item['master_s']]
        item['frames'] = np.searchsorted(pts,item['video_s']).tolist()
    gaps = []
    for j in np.flatnonzero(dt>POLICY['long']*limit):
        i = int(j)
        bounds = pts[i:i+2]
        mapped = fit.map(bounds)-zero
        gaps.append(dict(id=f'G{len(gaps)+1}', frames=[i,i+1], video_s=bounds.tolist(),
                         common_s=mapped.tolist() if np.isfinite(mapped).all() else None))
    retained = fit.report['matched_stable_edges']
    fit.report.update(grade='B' if excluded else 'A', quality_version=POLICY['version'],
                      policy=POLICY, baseline=baseline, excluded_edges=excluded,
                      matched_stable_edges=retained+len(excluded), retained_edges=retained,
                      short_intervals=int(np.sum(dt<POLICY['short']*limit)),
                      correction_intervals=intervals, video_gaps=gaps)
    return fit
