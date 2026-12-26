"""Old test runs are removed only once newer results exist."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
import uuid

import pytest

from home import test_rotation, test_runs
from home.app import create_app

NOW = datetime.now(timezone.utc)


@pytest.fixture
def app(tmp_path):
    app = create_app({'TESTING': True, 'TEST_RUNS_DIR': str(tmp_path / 'runs'), 'TODO_DIR': str(tmp_path),
                      'TEST_RUNS_KEEP_DAYS': 0})
    with app.app_context():
        yield app


def add(kind, days_ago, state='passed'):
    run_id = uuid.uuid4().hex
    directory = test_runs.suite_dir(kind) / run_id
    directory.mkdir()
    when = (NOW - timedelta(days=days_ago)).isoformat()
    finished = None if state in test_runs.ACTIVE else when
    test_runs.write(directory / 'run.json', dict(id=run_id, state=state, started_at=when, finished_at=finished))
    (directory / 'console.log').write_text('output')
    return run_id


def kept(kind):
    return {path.name for path in test_runs.suite_dir(kind).iterdir() if path.is_dir()}


def test_removes_runs_over_two_days_older_than_the_newest(app):
    new, recent, old = add('unit', 0), add('unit', 1.9), add('unit', 2.1)
    assert test_rotation.rotate('unit', 2) == [old]
    assert kept('unit') == {new, recent}


def test_old_results_stay_when_nothing_newer_was_written(app):
    runs = {add('unit', 30), add('unit', 31)}
    assert test_rotation.rotate('unit', 2) == []
    assert kept('unit') == runs


def test_suites_are_compared_separately(app):
    add('unit', 0)
    ui = add('ui', 30)
    test_rotation.rotate_if_due(2)
    assert kept('ui') == {ui}


def test_unfinished_run_neither_counts_as_newer_nor_is_removed(app):
    old, running = add('unit', 30), add('unit', 0, 'running')
    assert test_rotation.rotate('unit', 2) == []
    stale = add('unit', 60, 'running')
    new = add('unit', 0)
    assert test_rotation.rotate('unit', 2) == [old]
    assert kept('unit') == {running, stale, new}


def test_keeps_linked_runs_and_unknown_directories(app):
    linked, new = add('unit', 30), add('unit', 0)
    directory = test_runs.suite_dir('unit')
    test_runs.write(directory / 'latest.json', {'id': linked})
    (directory / 'notes').mkdir()
    (directory / uuid.uuid4().hex).mkdir()
    before = kept('unit')
    assert test_rotation.rotate('unit', 2) == []
    assert kept('unit') == before and {linked, new} <= before


def test_finishes_an_interrupted_deletion(app):
    new = add('unit', 0)
    (test_runs.suite_dir('unit') / f'{test_rotation.TRASH}{uuid.uuid4().hex}').mkdir()
    test_rotation.rotate('unit', 2)
    assert kept('unit') == {new}


def test_runs_once_a_day(app):
    add('unit', 0)
    old = add('unit', 5)
    assert test_rotation.rotate_if_due(2) == {'unit': [old], 'ui': []}
    later = add('unit', 5)
    assert test_rotation.rotate_if_due(2) is None
    marker = test_runs.root() / 'rotation.json'
    test_runs.write(marker, {'rotated_at': (NOW - timedelta(days=1, minutes=1)).isoformat()})
    assert test_rotation.rotate_if_due(2)['unit'] == [later]


def test_home_starts_rotation_only_when_configured(tmp_path):
    base = {'TESTING': True, 'TEST_RUNS_DIR': str(tmp_path / 'runs'), 'TODO_DIR': str(tmp_path)}
    with patch('home.test_rotation.start') as start:
        create_app({**base, 'TEST_RUNS_KEEP_DAYS': 0})
        start.assert_not_called()
        app = create_app({**base, 'TEST_RUNS_KEEP_DAYS': 2})
        start.assert_called_once_with(app, 2)
