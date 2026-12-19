from neuromotion.experiment import Block
from neuromotion.workbench_state import preflight


def test_dependencies(tmp_path):
    f = tmp_path/'source'
    f.write_bytes(b'abc')
    b = Block('a','s','B25',f,f,f,[])
    opts = {'led_roi':[0,0,20,20]}
    cfg = {'blocks':{b.key:opts}}
    def check():
        return preflight([b],cfg,['dataset'],tmp_path)[b.key]
    first = check()
    assert len(first['errors']) == 3
    for folder in first['paths'].values():
        folder.mkdir(parents=True)
        (folder/'result.json').write_text('{}')
    opts.update(before_s=2, seeds_confirmed=True)
    assert not check()['errors']
    opts['led_roi'][0] += 1
    assert check()['reuse'] == ['import']
    opts['keyframes'] = {'0':[[1,2]]}
    assert len(check()['errors']) == 3
    f.write_bytes(b'changed')
    assert not check()['reuse']
