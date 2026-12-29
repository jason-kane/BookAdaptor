"""Expired GPU requests never load a model, and waiting for LoRA training is not a timeout."""
import json
import os
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import gpu_service
import gpu_tasks
import training_clock
import worker_client
from test_gpu_interactive_dispatch import server_function

HOUR = 3600


class Clock:
    """Both clocks move only when the fake Redis is waited on."""
    def __init__(self, monkeypatch):
        self.now = 1_000_000.0
        for module in (gpu_tasks, training_clock, worker_client):
            monkeypatch.setattr(module, 'time', SimpleNamespace(
                time=lambda: self.now, monotonic=lambda: self.now))


class Redis:
    """The few Redis commands these paths use. ``training`` lists the hours that are counted."""
    def __init__(self, clock, training=(0, 0), answer_at=None, answer=None):
        self.clock, self.started = clock, clock.now
        self.training, self.answer_at, self.answer = training, answer_at, answer
        self.values, self.queued = {}, []

    def elapsed(self):
        return self.clock.now - self.started

    def get(self, key):
        if key == training_clock.KEY:
            start, end = (edge * HOUR for edge in self.training)
            return str(500 + max(0, min(self.elapsed(), end) - start))
        return self.values.get(key)

    def blpop(self, keys, timeout=0):
        self.clock.now += 60
        if self.answer_at is not None and self.elapsed() >= self.answer_at * HOUR:
            return (keys if isinstance(keys, str) else keys[0]), json.dumps(self.answer)

    def delete(self, *keys):
        pass

    def close(self):
        pass


@pytest.fixture
def clock(monkeypatch):
    return Clock(monkeypatch)


def connect(monkeypatch, client):
    monkeypatch.delenv('VIDEO_WORKER_PROCESS', raising=False)
    monkeypatch.setattr(gpu_tasks.redis, 'Redis', lambda **kwargs: client)
    monkeypatch.setattr(gpu_tasks, 'enqueue_task', lambda _, queue, task, **kwargs: client.queued.append(task))
    return client


def ask():
    return gpu_tasks.submit('gpu_workflow', {'workflow': {}}, label='Draw')


def test_wait_through_training_longer_than_the_limit_survives(monkeypatch, clock):
    client = connect(monkeypatch, Redis(clock, training=(0, 4.4), answer_at=4.5, answer={'result': 'done'}))
    assert ask() == 'done'
    # The worker applies the same allowance, so it runs the request it receives.
    assert not training_clock.expired(client, client.queued[0])


def test_batch_survives_training_too(monkeypatch, clock):
    connect(monkeypatch, Redis(clock, training=(0, 6), answer_at=6.5, answer={'result': 'done'}))
    assert gpu_tasks.submit_many([{'action': 'gpu_workflow'}]) == ['done']


def test_render_worker_rpc_survives_training(monkeypatch, clock):
    client = connect(monkeypatch, Redis(clock, training=(0, 4), answer_at=4.1, answer={'job_id': 'rpc', 'result': 7}))
    import cpu_queue
    import task_queue
    monkeypatch.setattr(cpu_queue, 'connection', lambda: client)
    monkeypatch.setattr(cpu_queue, 'cancellation_requested', lambda *_: False)
    monkeypatch.setattr(task_queue, 'enqueue_task', lambda *_, **__: None)
    monkeypatch.setattr(worker_client.uuid, 'uuid4', lambda: SimpleNamespace(hex='rpc'))
    assert worker_client.call_worker_via_queue('sentences', {}) == 7


def test_only_the_training_time_is_added(monkeypatch, clock):
    client = connect(monkeypatch, Redis(clock, training=(0.5, 2.5)))
    with pytest.raises(TimeoutError, match='timed out: Draw'):
        ask()
    assert client.elapsed() == pytest.approx(3 * HOUR, abs=61)
    assert training_clock.expired(client, client.queued[0])


def test_normal_hour_long_stall_still_fails(monkeypatch, clock):
    client = connect(monkeypatch, Redis(clock))
    with pytest.raises(TimeoutError):
        ask()
    assert client.elapsed() == pytest.approx(HOUR, abs=61)


def test_leftover_training_mode_does_not_extend_the_limit(monkeypatch, clock):
    client = connect(monkeypatch, Redis(clock))
    client.values['gpu:active-service'] = 'training'
    with pytest.raises(TimeoutError):
        ask()
    assert client.elapsed() == pytest.approx(HOUR, abs=61)


def test_requests_queued_before_this_change_keep_their_plain_limit(clock):
    client = Redis(clock, training=(0, 4))
    clock.now += 2 * HOUR
    assert training_clock.expired(client, {'deadline': clock.now - 1})
    assert not training_clock.expired(client, {'deadline': clock.now + 1})
    assert not training_clock.expired(client, {})


@pytest.mark.parametrize('mode, silent_for, counted', [
    ('training', 10, True),        # advancing
    ('training', 1000, False),     # hung: the log stopped
    ('comfy', 10, False),          # training no longer holds the GPU
    (None, 10, False),
])
def test_trainer_counts_only_while_training_advances(monkeypatch, tmp_path, mode, silent_for, counted):
    now = SimpleNamespace(time=lambda: 5000.0, monotonic=lambda: 102.0)
    monkeypatch.setattr(training_clock, 'time', now)
    log = tmp_path / 'training.log'
    log.write_text('step')
    os.utime(log, (5000 - silent_for,) * 2)
    client = Mock()
    client.get.return_value = mode
    assert training_clock.count(client, log, 100.0) == 102.0
    assert client.incrbyfloat.call_args_list == ([((training_clock.KEY, 2.0),)] if counted else [])


def test_counting_never_breaks_training(tmp_path):
    client = Mock()
    client.get.side_effect = ConnectionError('Redis is away')
    training_clock.count(client, tmp_path / 'missing.log', 0)
    training_clock.count(None, tmp_path / 'missing.log', 0)


def dispatch(monkeypatch, clock, task):
    switch, enqueue, callback = Mock(return_value=nullcontext()), Mock(), Mock()
    monkeypatch.setattr(gpu_service, 'service_switching_enabled', lambda: True)
    monkeypatch.setattr(gpu_service, 'use_gpu_service', switch)
    monkeypatch.setitem(__import__('sys').modules, 'styler.queue_history',
                        SimpleNamespace(clear_failed_job=Mock(), publish_queue_event=Mock()))
    monkeypatch.setitem(__import__('sys').modules, 'task_timing', SimpleNamespace(prepare=lambda _: {}))
    run = server_function('run_tracked_task', _active_task_provider=lambda _: 'comfyui',
                          _has_queued_provider_task=lambda *_: False, enqueue_task=enqueue,
                          PRIORITY_QUEUE='priority', VIDEO_QUEUE='video', TAG_QUEUE='tags', IDLE_QUEUE='idle',
                          mark_activity=Mock(), json=json, time=clock_time(clock), log=Mock())
    client = Mock()
    client.get.return_value = None
    run(client, callback, client, task)
    return switch, enqueue, callback


def clock_time(clock):
    return SimpleNamespace(time=lambda: clock.now)


@pytest.mark.parametrize('action', ['gpu_llama', 'worker_rpc'])
@pytest.mark.parametrize('priority', [False, True])
def test_expired_request_is_dropped_without_a_switch(monkeypatch, clock, action, priority):
    task = {'job_id': 'old', 'action': action, 'provider': 'llama_context',
            'operation': 'sentences', 'deadline': clock.now - 1, 'priority': priority}
    monkeypatch.setattr('task_queue.with_task_provider', lambda task: task)
    switch, enqueue, callback = dispatch(monkeypatch, clock, task)
    switch.assert_not_called()
    enqueue.assert_not_called()
    callback.assert_called_once()   # the handler answers "expired"


def test_live_request_still_switches(monkeypatch, clock):
    task = {'job_id': 'live', 'action': 'gpu_llama', 'provider': 'llama_context', 'deadline': clock.now + 60}
    monkeypatch.setattr('task_queue.with_task_provider', lambda task: task)
    switch, enqueue, callback = dispatch(monkeypatch, clock, task)
    assert switch.call_args.args[1] == 'llama_context'
    enqueue.assert_called_once()
    callback.assert_not_called()


def test_expired_request_is_answered_without_running(monkeypatch, clock):
    import styler.queue_history as history
    import comfy
    monkeypatch.setattr(history, 'publish_queue_event', Mock())
    monkeypatch.setattr('cpu_queue.cancellation_requested', lambda *_: False)
    ran = Mock()
    monkeypatch.setattr(comfy, 'run_workflow', ran)
    client = Mock()
    client.get.return_value = None
    pipe = Mock()
    client.pipeline.return_value = nullcontext(pipe)
    gpu_tasks.run_job(client, {'job_id': 'old', 'action': 'gpu_workflow', 'arguments': {}, 'deadline': clock.now - 1})
    ran.assert_not_called()
    assert 'expired' in json.loads(pipe.rpush.call_args.args[1])['error']
