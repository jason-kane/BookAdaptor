"""Interrupted GPU calls must wake their waiting coordinator after restart."""
import json
from unittest.mock import Mock

import pytest

from gpu_tasks import fail_interrupted_request, wait


def test_restart_delivers_error_to_waiter_and_reports_failure(monkeypatch):
    import gpu_tasks
    from styler import queue_history
    client = Mock()
    client.get.return_value = json.dumps({'job_id': 'lost', 'action': 'gpu_llama',
                                          'arguments': {'prompt': 'private source text'}})
    client.eval.return_value = 1
    publish = Mock()
    monkeypatch.setattr(queue_history, 'publish_queue_event', publish)
    assert fail_interrupted_request(client)
    call = client.eval.call_args.args
    assert call[2] == 'gpu_result:lost'
    error = json.loads(call[3])
    assert 'restarted' in error['error']
    assert 'arguments' not in publish.call_args.args[2]
    client.blpop.return_value = ('gpu_result:lost', json.dumps(error))
    monkeypatch.setattr(gpu_tasks.redis, 'Redis', lambda **kwargs: client)
    with pytest.raises(RuntimeError, match='worker restarted'):
        wait({'result_key': 'gpu_result:lost', 'timeout': 30})
    client.close.assert_called_once()


def test_restart_preserves_a_result_already_delivered(monkeypatch):
    from styler import queue_history
    client = Mock()
    client.get.return_value = json.dumps({'job_id': 'done', 'action': 'gpu_llama'})
    client.eval.return_value = 0
    publish = Mock()
    monkeypatch.setattr(queue_history, 'publish_queue_event', publish)
    assert not fail_interrupted_request(client)
    publish.assert_not_called()


@pytest.mark.parametrize('raw', [None, 'invalid', '1', '{}',
    json.dumps({'job_id': 'other', 'action': 'chapter_character_appearances'})])
def test_restart_ignores_non_gpu_running_markers(raw):
    client = Mock()
    client.get.return_value = raw
    assert not fail_interrupted_request(client)
    client.eval.assert_not_called()


def test_startup_reclaims_only_previous_session_before_accepting_work(monkeypatch):
    import gpu_tasks
    import gpu_service
    client = Mock()
    client.get.return_value = 'previous-instance'
    release = Mock()
    settle = Mock()
    monkeypatch.setattr(gpu_service, 'release_interrupted_worker_lock', release)
    monkeypatch.setattr(gpu_tasks, 'fail_interrupted_request', settle)
    monkeypatch.setenv('GPU_WORKER_INSTANCE', 'old')
    identity = gpu_tasks.start_worker_session(client)
    release.assert_called_once_with(client, 'previous-instance')
    settle.assert_called_once_with(client)
    assert gpu_tasks.os.environ['GPU_WORKER_INSTANCE'] == identity
    client.set.assert_called_once_with('gpu:worker-instance', identity)


def test_unidentified_old_lock_is_not_reclaimed():
    from gpu_service import release_interrupted_worker_lock
    client = Mock()
    for identity in (None, '', b'unknown', 1):
        assert not release_interrupted_worker_lock(client, identity)
    client.eval.assert_not_called()
