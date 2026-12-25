"""Incomplete JSON is retried, never cached as a successful response."""
import ast
import json
import logging
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


def prompt_function(monkeypatch, responses, cached=None, generation_options=None):
    inference = Mock(side_effect=responses)
    monkeypatch.setitem(sys.modules, 'llama_inference', SimpleNamespace(chat_completion=inference))
    monkeypatch.setitem(sys.modules, 'gpu_tasks', SimpleNamespace(gpu_label=SimpleNamespace(get=lambda: 'test')))
    cache = Mock()
    cache_lookup = Mock(side_effect=lambda prompt, format='json', force=False:
                        None if force else cached)
    scope = dict(json=json, log=logging.getLogger(__name__),
                 get_cached_prompt=cache_lookup, set_cached_prompt=cache,
                 current_generation_options=lambda: generation_options)
    path = Path(__file__).parents[1] / 'src/artifact_editor/llm.py'
    tree = ast.parse(path.read_text())
    tree.body = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'json_prompt']
    exec(compile(tree, str(path), 'exec'), scope)
    return scope['json_prompt'], inference, cache


def test_truncated_json_retries_with_more_space_and_caches_complete_result(monkeypatch):
    run, inference, cache = prompt_function(monkeypatch, ['[{"name":"Cut off', '[{"name":"Boy"}]'])
    assert run('Extract characters', max_output_tokens=4096, label='Characters') == [{'name': 'Boy'}]
    assert [c.kwargs['max_tokens'] for c in inference.call_args_list] == [4096, 8192]
    assert [c.kwargs['label'] for c in inference.call_args_list] == ['Characters', 'Retry 1/1 · Characters']
    assert all(c.kwargs['thinking_budget_tokens'] == 0 for c in inference.call_args_list)
    assert inference.call_args.args[1].startswith('Extract characters')
    cache.assert_called_once_with('Extract characters', [{'name': 'Boy'}], format='json')


def test_repeated_malformed_json_fails_without_caching(monkeypatch):
    run, inference, cache = prompt_function(monkeypatch, ['[', '['])
    with pytest.raises(json.JSONDecodeError):
        run('Extract characters')
    assert inference.call_count == 2
    cache.assert_not_called()


def test_cached_json_does_not_run_inference(monkeypatch):
    run, inference, cache = prompt_function(monkeypatch, [], cached=[])
    assert run('Extract characters') == []
    inference.assert_not_called()
    cache.assert_not_called()


def test_requested_response_schema_reaches_inference(monkeypatch):
    run, inference, _ = prompt_function(monkeypatch, ['{"issues":[]}'])
    schema = {'type': 'object', 'properties': {'issues': {'type': 'array'}}, 'additionalProperties': False}
    assert run('Review scene', force=True, response_schema=schema) == {'issues': []}
    assert inference.call_args.kwargs['response_format']['schema'] == schema


def test_director_loop_seed_enables_sampling_and_bypasses_cached_json(monkeypatch):
    run, inference, _ = prompt_function(monkeypatch, ['{"beats":[]}'], cached={'stale': True},
                                        generation_options={'seed': 23817, 'temperature': 0.7})

    assert run('Draft plot outline') == {'beats': []}

    assert inference.call_args.kwargs['seed'] == 23817
    assert inference.call_args.kwargs['temperature'] == 0.7
    assert inference.call_args.kwargs['max_tokens'] == 2048
