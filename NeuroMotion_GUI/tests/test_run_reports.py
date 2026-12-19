import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from neuromotion.experiment_run import reserve_report, run_experiment, RunCancelled


def test_collision(tmp_path):
    now = datetime.now()
    with ThreadPoolExecutor(4) as pool:
        assert len(set(pool.map(lambda _: reserve_report(tmp_path, now), range(16)))) == 16


def test_reports(tmp_path):
    old = tmp_path/'run_report.json'
    old.write_text('old')
    event = Event()
    event.set()
    block = SimpleNamespace(key='test', name='test')
    with patch('neuromotion.experiment_run.discover', return_value=([block], [])):
        with pytest.raises(RunCancelled) as exc:
            run_experiment(tmp_path/'raw', tmp_path, {}, cancel_event=event)
        assert exc.value.report['status'] == 'cancelled'
        with patch('neuromotion.experiment_run.stage_paths', side_effect=ValueError('test')):
            assert run_experiment(tmp_path/'raw', tmp_path, {})['status'] == 'partial'
        with patch('neuromotion.experiment_run.stage_paths', side_effect=RuntimeError('test')):
            with pytest.raises(RuntimeError):
                run_experiment(tmp_path/'raw', tmp_path, {})
    assert old.read_text() == 'old'
    reports = [json.loads(p.read_text(encoding='utf8')) for p in tmp_path.glob('run_report_*.json')]
    assert sorted(r['status'] for r in reports) == ['cancelled','failed','partial']
