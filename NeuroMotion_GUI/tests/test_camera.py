from contextlib import contextmanager
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from neuromotion.camera import recorder
from neuromotion.camera.nori import Mode, Packet
from neuromotion.camera.recording import verify
from neuromotion.experiment import discover, COLUMNS


@pytest.mark.parametrize('fps,size', [(120,(1280,960)),(60,(800,600)),(30,(640,480)),(100,(320,240))])
def test_capture_modes(monkeypatch,tmp_path,fps,size):
    native = Mode(cv2.VideoWriter_fourcc(*'MJPG'),*size,120)
    r = recorder.Recorder(0,size,fps,tmp_path,"B01",False)
    calls = []
    @contextmanager
    def device():
        @contextmanager
        def stream(mode,trigger,hz,cb):
            calls.append((mode.fps,trigger,hz))
            yield
        @contextmanager
        def manual(us,gain):
            calls.append((us,gain))
            yield
        yield SimpleNamespace(modes=[native],stream=stream,manual=manual,settings=lambda:{},device={})
    monkeypatch.setattr(recorder,'Camera',device)
    r.quit.set()
    r.capture()
    assert calls[0]==(120,'free',None) if fps==120 else calls==[(120,'software',fps),(1000,110)]
    assert r.mode.fps==fps
    r.state='ready'
    start = recorder.Request('START')
    r.handle(start)
    assert not start.reply.get()['ok']
    r.fps=fps
    path=tmp_path/'B01.csv'
    path.write_text('BL')
    (tmp_path/'Subject20261214#1_Session20261214.csv').write_text(
        ','.join(COLUMNS.values())+'\nB01,'+','.join(['x']*(len(COLUMNS)-1)),encoding='utf8')
    start=recorder.Request('START')
    r.handle(start)
    assert start.reply.get()['ok']
    for i in range(5):
        raw=cv2.imencode('.jpg',np.full((size[1],size[0],3),30*i,np.uint8))[1].tobytes()
        r.process(Packet(start.when+round(i*1e9/fps),None,None,None,raw))
    r.finish('stop')
    assert r.status['state']=='ready' and r.status['last_result']['frames']==5
    assert verify(r.last_video)['ok']
    assert path.read_text()=='BL'
    blocks,issues=discover(tmp_path)
    assert len(blocks)==1 and not issues
    duplicate=recorder.Request('START')
    r.handle(duplicate)
    assert not duplicate.reply.get()['ok']


@pytest.mark.parametrize('kwargs',[dict(name='../unsafe'),dict(name='dir\\name'),dict(fps=0),
                                   dict(fps=121),dict(pad_ms=-1),dict(pad_ms=2001)])
def test_invalid(kwargs):
    with pytest.raises(ValueError):
        recorder.Recorder(**kwargs)


@pytest.mark.parametrize('fps',[30,60,100,120])
def test_native_clip_ttl(tmp_path, fps):
    from neuromotion.video import Rect, scan_video_led
    from neuromotion.optical_quality import optical_fit
    from neuromotion.stimulus_sync import TTLTrace
    from neuromotion.camera.recording import Clip
    edges = np.r_[.5, 2., 3., 3.5, np.arange(4.,12.,.5)]
    master = TTLTrace(edges, 1-np.arange(len(edges))%2)
    mode = Mode(cv2.VideoWriter_fourcc(*'MJPG'), 64,48,fps)
    clip = Clip(tmp_path/'B01',mode,0)
    images = [cv2.imencode('.jpg',np.full((48,64,3),v,np.uint8))[1].tobytes() for v in (10,240)]
    times = np.arange(fps*12)/fps
    levels = np.searchsorted(edges,times,side='right')%2
    for t,level in zip(times,levels):
        clip.append(Packet(round(t*1e9),None,None,None,images[level]))
    clip.close()
    trace = scan_video_led(clip.video, Rect(4,4,20,20),threshold=125)
    try:
        pts = trace.time_s
        np.testing.assert_allclose(pts,times,atol=1e-8,rtol=0)
        np.testing.assert_array_equal(trace.led_state,levels)
        e = np.flatnonzero(np.diff(trace.led_state))+1
        optical = TTLTrace((pts[e]+pts[e-1])/2,trace.led_state[e])
        fit = optical_fit(optical,master,pts,e,1/fps,1000)
        assert fit.report['grade']=='A'
        assert np.nanmax(abs(fit.map(pts)-pts)) <= 1/fps
    finally:
        trace.close()
