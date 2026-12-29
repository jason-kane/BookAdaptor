import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import render_pause


class RedisStub:
    def __init__(self, action='textoviva_score', state='running'):
        self.task = dict(job_id='abc', action=action)
        self.status = dict(state=state, percent='42')
        self.values = {}

    def get(self, key):
        return json.dumps(self.task) if key == 'running' else self.values.get(key)

    def lrange(self, *args):
        return []

    def hgetall(self, key):
        return self.status

    def set(self, key, value):
        self.values[key] = value


@pytest.fixture
def pause_modules(monkeypatch):
    publish = Mock()
    monkeypatch.setitem(sys.modules, 'cpu_queue',
                        SimpleNamespace(RENDER_RUNNING='running', RENDER_PROCESSING='processing'))
    monkeypatch.setitem(sys.modules, 'websocket.server', SimpleNamespace(publish_progress=publish))
    return publish


@pytest.mark.parametrize('action', sorted(render_pause.PAUSABLE))
def test_pause_running_workflow(action, pause_modules):
    client = RedisStub(action)
    assert render_pause.request_pause(client, 'abc')['state'] == 'pause_requested'
    assert render_pause.requested(client, client.task)
    pause_modules.assert_called_once_with(client, 'abc', '42', 'Pausing workflow…', 'pausing', action)


@pytest.mark.parametrize('action,state', [('chapter_import', 'running'), ('textoviva_score', 'complete')])
def test_rejects_other_or_finished_jobs(action, state, pause_modules):
    client = RedisStub(action, state)
    assert render_pause.request_pause(client, 'abc')['state'] == 'pause_rejected'
    assert not client.values
    pause_modules.assert_not_called()


def test_rejects_invalid_or_unknown_id(pause_modules):
    client = RedisStub()
    for job_id in (None, '', 'other'):
        assert render_pause.request_pause(client, job_id)['state'] == 'pause_rejected'
    assert not client.values


def test_one_shot_resumes_completed_stages(tmp_path, monkeypatch):
    import importlib.util
    from pathlib import Path

    name = 'artifact_editor.chapter.one_shot'
    spec = importlib.util.spec_from_file_location(name, Path('src/artifact_editor/chapter/one_shot.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, 'path', lambda chapter: tmp_path / 'one-shot.json')
    calls = {key: Mock() for key in ('import', 'typeset', 'characters', 'audio', 'video')}
    calls['audio'].side_effect = [RuntimeError('interrupted'), None]
    for suffix, attrs in {
        'views': dict(import_chapter_content=calls['import']),
        'typesetting': dict(enqueue_typesetting=calls['typeset']),
        'workflow': dict(begin_step=Mock(), complete_step=Mock()),
    }.items():
        monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.' + suffix, SimpleNamespace(**attrs))
    monkeypatch.setitem(sys.modules, 'artifact_editor.textoviva.jobs',
                        SimpleNamespace(rerender_chapter=calls['video']))

    def assets(chapter, progress, checkpoint, **kwargs):
        for key in ('characters', 'audio'):
            checkpoint(key, calls[key])

    chapter = object()
    with pytest.raises(RuntimeError, match='interrupted'):
        module.run(chapter, dict(job_id='first', sections='original'), assets, Mock())
    assert module.read(chapter)['status'] == 'paused'
    module.run(chapter, dict(job_id='second', sections='changed'), assets, Mock())
    assert module.read(chapter)['status'] == 'complete'
    assert module.read(chapter)['sections'] == 'original'
    for key in ('import', 'typeset', 'characters', 'video'):
        calls[key].assert_called_once()
    assert calls['audio'].call_count == 2
