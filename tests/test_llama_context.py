"""Vision/context routing shares existing provider admission and durable queues."""
from contextlib import nullcontext
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
import gpu_service
import llama_inference
from task_queue import task_provider


@pytest.fixture(autouse=True)
def no_runtime_flags(monkeypatch):
    monkeypatch.delenv('RENDER_WORKER_PROCESS', raising=False)
    monkeypatch.delenv('VIDEO_WORKER_PROCESS', raising=False)
    monkeypatch.setenv('GPU_SERVICE_SWITCHING', '0')


def test_text_and_vision_choose_distinct_endpoints():
    assert llama_inference._resolve_service() == 'llama_context'
    assert llama_inference._resolve_service('scan.png') == 'llama'
    assert 'llama_context:' in llama_inference._api_url('llama_context')
    assert 'llama:' in llama_inference._api_url('llama')
    with pytest.raises(ValueError, match='vision'):
        llama_inference._resolve_service('scan.png', 'llama_context')


def test_text_inside_a_vision_workload_keeps_its_admitted_provider():
    token = gpu_service._active_service.set('llama')
    try:
        assert llama_inference._resolve_service() == 'llama'
    finally:
        gpu_service._active_service.reset(token)


@pytest.mark.parametrize('image,expected', [(None, 'llama_context'), ('scan.png', 'llama')])
def test_render_coordinator_submits_provider_and_endpoint_together(monkeypatch, image, expected):
    monkeypatch.setenv('RENDER_WORKER_PROCESS', '1')
    with patch('gpu_tasks.submit', return_value='done') as submit:
        assert llama_inference.chat_completion(None, 'Read this', image_path=image) == 'done'
    assert submit.call_args.kwargs['provider'] == expected
    assert submit.call_args.args[1]['service'] == expected
    assert submit.call_args.args[0] == 'gpu_llama'


def test_token_measurement_uses_the_same_context_queue(monkeypatch):
    monkeypatch.setenv('RENDER_WORKER_PROCESS', '1')
    with patch('gpu_tasks.submit', return_value={'prompt_tokens': 10, 'context_size': 196608}) as submit:
        assert llama_inference.prompt_token_info('Read this')['context_size'] == 196608
    assert submit.call_args.args[0] == 'gpu_llama_tokens'
    assert submit.call_args.kwargs['provider'] == 'llama_context'
    assert submit.call_args.args[1]['service'] == 'llama_context'


def test_mixed_batches_preserve_result_order_across_provider_groups():
    with patch('gpu_service.use_gpu_service', side_effect=lambda *_: nullcontext()) as admission, \
         patch('llama_inference._request_safely', side_effect=lambda request: request['prompt']):
        result = llama_inference.chat_completions(None, [
            {'prompt': 'one'}, {'prompt': 'two', 'image_path': 'scan.png'}, {'prompt': 'three'}])
    assert result == ['one', 'two', 'three']
    assert [call.args[1] for call in admission.call_args_list] == ['llama_context', 'llama']


def test_token_api_counts_chat_template_and_reads_effective_context():
    api = Mock()
    api.post.side_effect = [Mock(json=lambda: {'prompt': '<chat>Read</chat>'}),
                            Mock(json=lambda: {'tokens': [1, 2, 3]})]
    api.get.return_value.json.return_value = {'default_generation_settings': {'n_ctx': 196608}}
    with patch('llama_inference.httpx.Client') as factory:
        factory.return_value.__enter__.return_value = api
        assert llama_inference.prompt_token_info('Read') == {'prompt_tokens': 3, 'context_size': 196608}
    assert api.post.call_args_list[0].args[0].endswith('/apply-template')
    assert api.post.call_args_list[1].kwargs['json']['content'] == '<chat>Read</chat>'
    assert api.post.call_args_list[1].kwargs['json']['add_special'] is True
    assert all('llama_context' in call.args[0] for call in api.post.call_args_list)


@pytest.mark.parametrize('action,arguments,expected', [
    ('gpu_llama', {}, 'llama'),
    ('gpu_llama', {'service': 'llama_context'}, 'llama_context'),
    ('gpu_llama_tokens', {}, 'llama_context'),
])
def test_provider_survives_inference_and_retry(action, arguments, expected):
    assert task_provider({'action': action, 'arguments': arguments}) == expected
    assert task_provider({'provider': 'llama_context'}) == 'llama_context'


def test_context_provider_reuses_admission_and_cannot_nest_vision(monkeypatch):
    monkeypatch.setenv('GPU_SERVICE_SWITCHING', '1')
    client = Mock()
    client.get.return_value = 'llama_context'
    client.exists.return_value = False
    client.lock.return_value.local.token = 'test-token'
    with gpu_service.use_gpu_service(client, 'llama_context'):
        assert gpu_service.current_gpu_service() == 'llama_context'
        with pytest.raises(RuntimeError, match='inside one workload'):
            with gpu_service.use_gpu_service(client, 'llama'):
                pass
    client.lock.return_value.acquire.assert_called_once()


def test_worker_recognizes_running_context_provider(monkeypatch):
    monkeypatch.setenv('GPU_SERVICE_SWITCHING', '1')
    client = Mock()
    client.get.return_value = 'llama'
    with patch('gpu_service._home_provider_status', return_value={'running_providers': ['llama_context']}):
        assert gpu_service.initialize_active_service(client) == 'llama_context'
    client.set.assert_called_with('gpu:active-service', 'llama_context')


def test_home_stops_other_gpu_containers_before_starting_context():
    path = Path(__file__).parents[1] / 'home/programs.py'
    spec = importlib.util.spec_from_file_location('context_home', path)
    home = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(home)
    with patch.object(home, 'compose_command', return_value=['docker', 'compose']), \
         patch.object(home.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout='', stderr='')) as run:
        home.switch_gpu_provider('llama_context')
    commands = [call.args[0] for call in run.call_args_list]
    assert commands[0][-1] == 'comfyui' and 'stop' in commands[0]
    assert commands[1][-1] == 'llama' and 'stop' in commands[1]
    assert commands[2][-1] == 'llama_context' and 'up' in commands[2]


def test_ready_and_stopped_checks_use_context_identity():
    client = Mock()
    client.get.return_value.status_code = 200
    assert gpu_service._ready('llama_context', client)
    assert client.get.call_args.args[0] == 'http://llama_context:8080/health'
    with patch('gpu_service._home_provider_status', return_value={'running_providers': ['llama']}):
        assert gpu_service._sibling_is_stopped('llama_context')


def test_context_model_selection_does_not_change_vision(monkeypatch):
    monkeypatch.setenv('LLAMA_CONTEXT_MODEL_NAME', 'Gemma-4-12B-QAT-Q4_0')
    api = Mock()
    api.post.return_value.is_error = False
    api.post.return_value.json.return_value = {
        'choices': [{'message': {'content': '{"ok":true}'}, 'finish_reason': 'stop'}]}
    with patch('llama_inference.httpx.Client') as factory:
        factory.return_value.__enter__.return_value = api
        for service, expected in [('llama_context', 'Gemma-4-12B-QAT-Q4_0'),
                                  ('llama', 'Qwen3.5-9B')]:
            llama_inference._request({'prompt': 'Reply JSON', 'service': service,
                                      'thinking_budget_tokens': 0,
                                      'response_format': {'type': 'json_object'}})
            payload = api.post.call_args.kwargs['json']
            assert payload['model'] == expected
            assert payload['chat_template_kwargs'] == {'enable_thinking': False}
            assert payload['response_format'] == {'type': 'json_object'}


def test_counting_and_completion_disable_thinking_identically():
    api = Mock()
    api.post.side_effect = [Mock(json=lambda: {'prompt': 'formatted'}),
                            Mock(json=lambda: {'tokens': [1]}),
                            Mock(is_error=False, json=lambda: {'choices': [
                                {'message': {'content': '{}'}, 'finish_reason': 'stop'}]})]
    api.get.return_value.json.return_value = {'default_generation_settings': {'n_ctx': 65536}}
    with patch('llama_inference.httpx.Client') as factory:
        factory.return_value.__enter__.return_value = api
        llama_inference.prompt_token_info('Reply JSON')
        llama_inference._request({'prompt': 'Reply JSON', 'service': 'llama_context',
                                  'thinking_budget_tokens': 0})
    measured = api.post.call_args_list[0].kwargs['json']
    completed = api.post.call_args_list[2].kwargs['json']
    for key in ('reasoning_effort', 'reasoning_format', 'chat_template_kwargs'):
        assert measured[key] == completed[key]
    assert measured['chat_template_kwargs'] == {'enable_thinking': False}
