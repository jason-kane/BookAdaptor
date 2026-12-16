"""GPU provider admission without live Redis, Home, or container operations."""
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import gpu_service


class GPUServiceAdmissionTests(unittest.TestCase):
    def test_active_provider_holds_lock_until_workload_finishes(self):
        for service in ('llama', 'comfy', 'python'):
            for stored in (service, service.encode()):
                with self.subTest(service=service, stored=stored):
                    client = Mock()
                    client.get.return_value = stored
                    client.exists.return_value = False
                    lock = client.lock.return_value
                    lock.local.token = 'test-token'
                    with patch.dict(os.environ, GPU_SERVICE_SWITCHING='1'), patch(
                            'gpu_service._switch_with_task') as switch:
                        with gpu_service.use_gpu_service(client, service):
                            self.assertEqual(gpu_service._active_service.get(), service)
                            lock.acquire.assert_called_once()
                            lock.release.assert_not_called()
                    lock.release.assert_called_once()
                    switch.assert_not_called()
                    self.assertIsNone(gpu_service._active_service.get())

    def test_python_always_takes_exclusive_lock_and_checks_free_gpu(self):
        client = Mock()
        client.get.return_value = 'python'
        client.lock.return_value.acquire.return_value = True
        client.lock.return_value.local.token = 'python-token'
        with patch.dict(os.environ, GPU_SERVICE_SWITCHING='1'), patch(
                'gpu_service._home_provider_status',
                return_value={'running_providers': []}), patch(
                'gpu_service._switch_with_task') as switch:
            with gpu_service.use_gpu_service(client, 'python'):
                pass
        client.lock.return_value.acquire.assert_called_once()
        switch.assert_not_called()
        client.lock.return_value.release.assert_called_once()

    def test_worker_rpc_uses_python_provider(self):
        from task_queue import task_provider
        for operation in ('sentences', 'whisper_ipa'):
            self.assertEqual(task_provider({'action': 'worker_rpc', 'operation': operation}), 'python')
        self.assertEqual(task_provider({'provider': 'python'}), 'python')

    def test_active_provider_exception_restores_local_context(self):
        client = Mock()
        client.get.return_value = 'llama'
        client.exists.return_value = False
        client.lock.return_value.local.token = 'test-token'
        with patch.dict(os.environ, GPU_SERVICE_SWITCHING='1'):
            with self.assertRaisesRegex(ValueError, 'request failed'):
                with gpu_service.use_gpu_service(client, 'llama'):
                    raise ValueError('request failed')
        self.assertIsNone(gpu_service._active_service.get())
        client.lock.return_value.release.assert_called_once()

    def test_provider_handoff_still_acquires_exclusive_lock(self):
        client = Mock()
        client.get.return_value = 'comfy'
        client.exists.return_value = False
        client.lock.return_value.acquire.return_value = True
        client.lock.return_value.local.token = 'test-token'
        with patch.dict(os.environ, GPU_SERVICE_SWITCHING='1'), patch(
                'gpu_service._switch_with_task') as switch:
            with gpu_service.use_gpu_service(client, 'llama'):
                pass
        client.lock.return_value.acquire.assert_called_once()
        switch.assert_called_once_with(
            client, 'comfy', 'llama', transition_task=None,
        )
        client.lock.return_value.release.assert_called_once()

    def test_automatic_handoff_waits_for_running_workload(self):
        client = Mock()
        task = {'job_id': 'auto-switch'}
        values = {
            'gpu:active-service': 'comfy',
            gpu_service.TRANSITION_KEY: json.dumps(task),
        }
        client.get.side_effect = values.get
        lock = client.lock.return_value
        lock.acquire.side_effect = [False, True]
        lock.local.token = 'test-token'

        def switch_after_acquiring(*args, **kwargs):
            self.assertEqual(lock.acquire.call_count, 2)

        with patch.dict(os.environ, GPU_SERVICE_SWITCHING='1'), patch.multiple(
            gpu_service, MANUAL_SWITCH_LOCK_WAIT_SECONDS=0,
            LOCK_STATUS_POLL_SECONDS=float('inf'),
        ), patch('gpu_service._switch_with_task', side_effect=switch_after_acquiring) as switch:
            with gpu_service.use_gpu_service(client, 'llama_context', transition_task=task):
                switch.assert_called_once_with(client, 'comfy', 'llama_context', transition_task=task)

    def test_transition_in_progress_prevents_active_provider_fast_path(self):
        client = Mock()
        client.get.return_value = 'llama'
        client.exists.return_value = True
        client.lock.return_value.acquire.return_value = True
        client.lock.return_value.local.token = 'test-token'
        with patch.dict(os.environ, GPU_SERVICE_SWITCHING='1'), patch(
                'gpu_service._home_provider_status',
                return_value={'running_providers': ['llama']}), patch(
                'gpu_service._wait_until_ready'):
            with gpu_service.use_gpu_service(client, 'llama'):
                pass
        client.lock.return_value.acquire.assert_called_once()


if __name__ == '__main__':
    unittest.main()


def test_recent_switch_does_not_delay_next_handoff():
    import time
    client = Mock()
    client.get.return_value = str(time.time())
    with patch('gpu_service._publish_switch_progress'), patch('gpu_service._switch') as switch, \
            patch('gpu_service.time.sleep') as sleep, \
            patch('styler.queue_history.publish_queue_event'):
        gpu_service._switch_with_task(client, 'llama', 'comfy')
    switch.assert_called_once()
    sleep.assert_not_called()


def test_context_cold_start_reports_progress_past_old_timeout():
    progress = Mock()
    clock = [0]

    def advance(seconds):
        clock[0] += seconds

    with patch('gpu_service.time.monotonic', side_effect=lambda: clock[0]), \
            patch('gpu_service.time.sleep', side_effect=advance), \
            patch('gpu_service.httpx.Client'), \
            patch('gpu_service._ready', side_effect=lambda *_: clock[0] >= 222):
        gpu_service._wait_until_ready('llama_context', progress)
    assert any('210s of' in call.args[0] for call in progress.call_args_list)
    progress.assert_called_with('Llama Context is ready')


def test_failed_handoff_invalidates_stopped_provider_and_allows_retry():
    import pytest
    client = Mock()
    state = {'gpu:active-service': 'llama'}
    client.get.side_effect = state.get
    client.delete.side_effect = lambda key: state.pop(key, None)
    client.set.side_effect = lambda key, value, **kw: state.update({key: value})
    with patch('gpu_service._release_sibling_vram'), patch('gpu_service.httpx.post') as post, \
            patch('gpu_service._log_switch_vram'), patch('styler.queue_history.publish_queue_event'), \
            patch('gpu_service._wait_until_ready', side_effect=[TimeoutError('cold start'), None]):
        post.return_value.is_error = False
        with pytest.raises(TimeoutError):
            gpu_service._switch_with_task(client, 'llama', 'llama_context')
        assert 'gpu:active-service' not in state
        assert gpu_service.TRANSITION_KEY not in state
        gpu_service._switch_with_task(client, None, 'llama')
        assert post.call_args.kwargs['json']['stop_sibling']
        assert state['gpu:active-service'] == 'llama'


class _FakeComfy:
    """A ComfyUI whose first /free lands before its worker waits (lost wake-up)."""

    def __init__(self, honoured_request: int):
        self.honoured_request = honoured_request
        self.requests = 0

    def post(self, url, json):
        assert url.endswith('/free')
        assert json == {'unload_models': True, 'free_memory': True}
        self.requests += 1
        return Mock(raise_for_status=Mock())

    def free_gib(self):
        return 10.2 if self.requests >= self.honoured_request else 1.4


def _release_with(comfy, clock_step=1.0, timeout=120):
    clock = {'now': 0.0}

    def monotonic():
        return clock['now']

    def sleep(seconds):
        clock['now'] += clock_step

    client = Mock()
    client.post.side_effect = comfy.post
    client.__enter__ = Mock(return_value=client)
    client.__exit__ = Mock(return_value=False)
    with patch('gpu_service.httpx.Client', return_value=client), \
            patch('gpu_service._sibling_is_stopped', return_value=False), \
            patch('gpu_service._gpu_free_vram_gib', side_effect=comfy.free_gib), \
            patch('gpu_service.time.monotonic', side_effect=monotonic), \
            patch('gpu_service.time.sleep', side_effect=sleep), \
            patch.object(gpu_service, 'SIBLING_UNLOAD_TIMEOUT_SECONDS', timeout):
        gpu_service._release_sibling_vram('comfy')
    return clock['now']


def test_comfy_unload_resends_free_after_a_missed_wakeup():
    comfy = _FakeComfy(honoured_request=2)
    elapsed = _release_with(comfy)
    assert comfy.requests == 2
    assert elapsed <= gpu_service.COMFY_FREE_RESEND_SECONDS + 1


def test_comfy_unload_sends_free_once_when_it_is_honoured():
    comfy = _FakeComfy(honoured_request=1)
    assert _release_with(comfy) == 0.0
    assert comfy.requests == 1


def test_comfy_unload_timeout_reports_the_last_measured_free_memory():
    comfy = _FakeComfy(honoured_request=10_000)
    try:
        _release_with(comfy, timeout=10)
    except TimeoutError as exc:
        assert 'last measured free 1.40 GiB' in str(exc)
        assert 'need 8.0 GiB' in str(exc)
    else:
        raise AssertionError('expected a timeout')
    assert comfy.requests > 1
