import numpy as np
import pytest

from neuromotion.optical_quality import optical_fit
from neuromotion.stimulus_sync import TTLTrace, StimulusSyncError


def simulate(bad, wide=True, step=False):
    master = np.r_[.5,2.,3.,3.5,np.arange(4.,35.,.5)]
    levels = 1-np.arange(len(master))%2
    pts = np.arange(3600)/100+.005
    if wide:
        for j in bad:
            pts = pts[~((pts>master[j]) & (pts<master[j]+.04))]
    edges = np.searchsorted(pts, master)
    video = (pts[edges-1]+pts[edges])/2
    if not wide:
        video[bad] += .02
    if step:
        master[21:] += .03
    return optical_fit(TTLTrace(video,levels), TTLTrace(master,levels),pts,edges,.01,1000)


@pytest.mark.parametrize('bad', [[20],[20,21]])
def test_local_repair(bad):
    fit = simulate(bad)
    assert fit.report['grade']=='B'
    assert [a['edge'] for a in fit.report['excluded_edges']]==bad
    pts = np.arange(1,34,.01)
    np.testing.assert_allclose(fit.map(pts),pts,atol=1e-10)


@pytest.mark.parametrize('bad,wide,step', [([20],False,False),([20],True,True),
                                           ([20,21,22],True,False),([5],True,False)])
def test_refuse(bad,wide,step):
    with pytest.raises(StimulusSyncError):
        simulate(bad,wide,step)


def test_review_windows():
    from neuromotion.trial_dataset import review_intervals
    sync = dict(correction_intervals=[dict(id='C1',common_s=[1,2])],
                video_gaps=[dict(id='G1',common_s=[1.4,1.6]),dict(id='G2',common_s=None)])
    assert not review_intervals(sync,0,1)['sync_review_required']
    assert not review_intervals(sync,2,3)['sync_review_required']
    assert review_intervals(sync,1.5,1.5)['gap_ids']==['G1']
    assert review_intervals(sync,1.3,1.7)['correction_ids']==['C1']
    assert review_intervals(sync,1.6,2.1)['sync_review_required']
    assert not review_intervals(sync,1.6,2.1)['motion_review_required']
