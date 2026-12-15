"""Prop submission must persist independently of a WebSocket connection."""
import ast
from contextlib import nullcontext
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock
import uuid

from flask import Flask, Blueprint, abort, g, request
import pytest


@pytest.fixture
def submission(monkeypatch):
    app = Flask(__name__)
    bp = Blueprint('props', __name__)
    client = Mock()
    saved = {}

    def enqueue(_client, queue, task, **options):
        saved.setdefault(task['job_id'], options['status'])

    client.hgetall.side_effect = lambda key: saved.get(key.split(':')[1], {})
    queue = Mock(side_effect=enqueue)
    startup, guard = Mock(), Mock()
    monkeypatch.setitem(sys.modules, 'cpu_queue', SimpleNamespace(connection=lambda: nullcontext(client)))
    monkeypatch.setitem(sys.modules, 'task_queue', SimpleNamespace(enqueue_task=queue, VIDEO_QUEUE='video', VIDEO_EVENTS='events'))
    monkeypatch.setitem(sys.modules, 'worker_startup', SimpleNamespace(ensure_worker_services=startup))
    monkeypatch.setitem(sys.modules, 'artifact_editor.library.storage', SimpleNamespace(guard_task=guard))
    chapter = SimpleNamespace(author=SimpleNamespace(name='Author'), title='Book', number=1, language='english')
    path = Path(__file__).parents[1] / 'src/artifact_editor/props/views.py'
    node = next(n for n in ast.parse(path.read_text()).body if isinstance(n, ast.FunctionDef) and n.name == 'generate_image')
    namespace = dict(bp=bp, uuid=uuid, g=g, abort=abort, request=request,
                     props=SimpleNamespace(get_all_props=lambda _: {'board': {}}))
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), 'exec'), namespace)
    app.register_blueprint(bp)

    @app.before_request
    def bind():
        g.chapter = chapter

    return app.test_client(), queue, saved, startup


def test_http_submission_persists_identity_description_status_and_retry_nonce(submission):
    client, queue, saved, startup = submission
    identity = uuid.uuid4().hex
    for _ in range(2):
        response = client.post('/board/generate_image', data={'job_id': identity, 'description': 'A chess board'})
        assert response.status_code == 200
        assert identity.encode() in response.data
    task = queue.call_args.args[2]
    assert task['action'] == 'prop_image'
    assert task['prop_tag'] == 'board'
    assert task['description'] == 'A chess board'
    assert task['author'] == 'Author' and task['chapter_number'] == 1
    assert queue.call_args.kwargs['submission_nonce'] == identity
    assert saved[identity]['state'] == 'queued'
    assert startup.call_count == 2


@pytest.mark.parametrize('tag, data, code', [
    ('unknown', {'job_id': uuid.uuid4().hex, 'description': 'Board'}, 404),
    ('board', {'job_id': 'invalid', 'description': 'Board'}, 400),
    ('board', {'job_id': uuid.uuid4().hex, 'description': '  '}, 400),
])
def test_rejected_requests_never_enter_queue(submission, tag, data, code):
    client, queue, _, startup = submission
    assert client.post(f'/{tag}/generate_image', data=data).status_code == code
    queue.assert_not_called()
    startup.assert_not_called()
