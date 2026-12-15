"""LoRA updates are initial snapshots plus matching events, never HTTP polling."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from artifact_editor.book import lora_live


def test_socket_pushes_initial_and_changed_snapshots_only():
    value = {'state':'queued'}
    events = iter([{'author':'Other','title':'Book'}, {'author':'Writer','title':'Book'},
                   {'author':'Writer','title':'Book'}])
    sent, subscriptions, closed = [], [], []
    class Pubsub:
        def subscribe(self,*channels): subscriptions.extend(channels)
        def get_message(self,**kwargs):
            event = next(events)
            if event['author']=='Writer': value['state']='running'
            return {'type':'message','data':json.dumps(event)}
        def close(self): closed.append('pubsub')
    client = SimpleNamespace(pubsub=lambda:Pubsub(),close=lambda:closed.append('client'))
    ws = SimpleNamespace(send=sent.append,receive=lambda **kwargs:None)
    with pytest.raises(StopIteration):
        lora_live.stream(ws,client,'Writer','Book',lambda:dict(value))
    assert [json.loads(message)['state'] for message in sent] == ['queued','running']
    assert 'lora_training_events' in subscriptions
    assert 'video_render_events' in subscriptions
    assert closed == ['pubsub','client']


def test_lora_pages_have_no_status_polling():
    root=Path(__file__).parents[1]/'src/artifact_editor'
    template=(root/'book/templates/lora_creation_wizard.html').read_text()
    assert 'hx-trigger="every' not in template
    assert 'data-live-url=' in template
    character=(root/'static/js/character-lora.js').read_text()
    assert 'setTimeout(poll' not in character
    assert "searchParams.set('job_status'" not in character
    assert 'new WebSocket(' in character
    wizard=(root/'static/js/lora-wizard.js').read_text()
    assert 'setTimeout(resolve, 1200)' not in wizard
