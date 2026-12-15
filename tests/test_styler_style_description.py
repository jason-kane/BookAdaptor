"""Historical descriptions share the same Llama provider as Styler image tags."""
import json
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from styler import style_description
from task_queue import task_provider


@pytest.fixture
def description(monkeypatch):
    style = SimpleNamespace(name='Ink', style_tag='ink', key='style:ink',
                            prompt='Ink drawing of {prompt}, on paper')
    monkeypatch.setitem(sys.modules, 'styler.styles', SimpleNamespace(Style=lambda _: style))
    monkeypatch.setitem(sys.modules, 'styler.style_duplicates',
                        SimpleNamespace(style_merge_locked=lambda *_: False))
    complete = Mock(return_value='An ink drawing.\n  Clear lines.')
    monkeypatch.setitem(sys.modules, 'llama_inference', SimpleNamespace(chat_completion=complete))
    events = Mock()
    monkeypatch.setattr(style_description, 'publish_queue_event', events)
    client = MagicMock()
    client.hmget.return_value = (None, None)
    return style, client, complete, events


def test_description_uses_llama_for_both_queue_and_inference(description):
    style, client, complete, events = description
    queued = style_description.request(client, style.style_tag)
    queue, payload = client.lpush.call_args.args
    task = json.loads(payload)
    assert queue == style_description.PRIORITY_QUEUE
    assert task['provider'] == json.loads(client.publish.call_args.args[1])['provider'] == 'llama'
    assert queued['job_id'] == task['job_id']
    style_description.run_job(client, task)
    complete.assert_called_once()
    args, kwargs = complete.call_args
    assert args[0] is client and 'Ink drawing of' in args[1] and 'on paper' in args[1]
    assert kwargs['service'] == 'llama' and kwargs['thinking_budget_tokens'] == 0
    assert 'art historian' in kwargs['system_prompt']
    pipe = client.pipeline.return_value.__enter__.return_value
    pipe.hset.assert_called_once_with(style.key, mapping={
        'historical_description': 'An ink drawing. Clear lines.',
        'historical_description_signature': task['description_signature']})
    assert events.call_args.args[2]['state'] == 'style_description_complete'
    assert events.call_args.args[2]['provider'] == 'llama'
    client.delete.assert_called_once_with('styler:description-pending:' + task['job_id'])


def test_current_description_avoids_inference_and_queue(description):
    style, client, complete, events = description
    client.hmget.return_value = ('Saved prose', style_description._source(style)[1])
    assert style_description.request(client, style.style_tag)['description'] == 'Saved prose'
    client.lpush.assert_not_called()
    complete.assert_not_called()


def test_empty_response_releases_pending_description(description):
    style, client, complete, events = description
    complete.return_value = ' '
    style_description.request(client, style.style_tag)
    task = json.loads(client.lpush.call_args.args[1])
    style_description.run_job(client, task)
    assert events.call_args.args[2]['state'] == 'style_description_failed'
    client.pipeline.assert_not_called()
    client.delete.assert_called_once_with('styler:description-pending:' + task['job_id'])


def test_legacy_descriptions_switch_to_llama_without_changing_sample_provider():
    task = {'action': 'styler_style_description'}
    assert task_provider(task) == task_provider(dict(task, provider='comfyui')) == 'llama'
    assert task_provider({'action': 'styler_sample'}) == 'comfyui'
