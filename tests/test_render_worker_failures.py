"""Chapter jobs that fail outside the inner job handler keep their traceback."""
import json
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

import render_worker


class Stop(BaseException):
    """Leaves the coordinator's endless loop."""


@pytest.fixture
def publish(monkeypatch):
    publish = Mock()
    monkeypatch.setitem(sys.modules, 'websocket.server', SimpleNamespace(
        publish_progress=publish, run_video_job=Mock()))
    return publish


def assert_traceback_published(publish, client, function):
    publish.assert_called_once()
    assert publish.call_args.args == (client, 'job', 0, 'Broken chapter', 'failed', 'textoviva_rerender')
    details = publish.call_args.kwargs['debug_details']
    assert details.startswith('Traceback (most recent call last)')
    assert f'in {function}' in details and 'ValueError: Broken chapter' in details


def test_failure_while_loading_the_chapter_keeps_its_traceback(monkeypatch, publish):
    def load_broken_chapter(*args):
        raise ValueError('Broken chapter')

    variable = SimpleNamespace(set=Mock(), reset=Mock())
    for name, module in {
        'artifact_editor.author.author': SimpleNamespace(Author=Mock()),
        'artifact_editor.chapter.chapter': SimpleNamespace(Chapter=load_broken_chapter),
        'gpu_tasks': SimpleNamespace(gpu_task_priority=variable, render_context=variable),
        'const': SimpleNamespace(LIBRARY_DIR='/unused'),
        'task_timing': SimpleNamespace(prepare=Mock(), safe_record=Mock()),
    }.items():
        monkeypatch.setitem(sys.modules, name, module)
    client = MagicMock()
    client.hgetall.return_value = {}
    render_worker.run_job(client, dict(job_id='job', action='textoviva_rerender', author='Author',
                                       title='Book', chapter_number=1, language='english'))
    assert_traceback_published(publish, client, 'load_broken_chapter')


def test_coordinator_failure_keeps_its_traceback_and_acknowledges_the_job(monkeypatch, publish):
    def start_broken_process(client, task):
        raise ValueError('Broken chapter')

    payload = json.dumps(dict(job_id='job', action='textoviva_rerender'))
    client = MagicMock()
    client.rpoplpush.return_value = None
    client.brpoplpush.side_effect = [payload, Stop]
    monkeypatch.setenv('RENDER_WORKER_PROCESS', '')
    monkeypatch.setattr(render_worker, 'connection', lambda: client)
    monkeypatch.setattr(render_worker, 'cancellation_requested', lambda *args: False)
    monkeypatch.setattr(render_worker, 'run_supervised_job', start_broken_process)
    monkeypatch.setattr(render_worker.threading, 'Thread', Mock())
    with pytest.raises(Stop):
        render_worker.main()
    assert_traceback_published(publish, client, 'start_broken_process')
    client.lrem.assert_called_once_with(render_worker.PROCESSING, 1, payload)
