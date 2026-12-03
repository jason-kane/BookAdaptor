"""Source alignment exposes execution time through the shared task event stream."""
import ast
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from task_queue import VIDEO_EVENTS


@pytest.mark.parametrize('state', ['running', 'complete', 'failed'])
def test_source_alignment_publishes_timed_task_updates(state):
    source = Path(__file__).parents[1] / 'src/source_audio_worker.py'
    node = next(node for node in ast.walk(ast.parse(source.read_text()))
                if isinstance(node, ast.FunctionDef) and node.name == 'update')
    client = Mock()
    job = {'id': 'alignment-job'}
    scope = dict(job=job, client=client, key='source-key', json=json,
                 time=SimpleNamespace(time=lambda: 1601), started_at=1000)
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(source), 'exec'), scope)
    scope['update'](state, 'Alignment status')
    channel, raw = client.publish.call_args.args
    event = json.loads(raw)
    assert channel == VIDEO_EVENTS
    assert event['job_id'] == 'alignment-job'
    assert event['action'] == 'source_audio_align'
    assert event['state'] == state
    assert event['duration_seconds'] == 601
    assert ('completed_at' in job) is (state != 'running')
