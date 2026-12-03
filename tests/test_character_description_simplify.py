"""Simplify uses the edited field and preserves unrelated/concurrent character data."""
import ast
from copy import deepcopy
import json
from pathlib import Path
import sys
import textwrap
from types import SimpleNamespace
from unittest.mock import Mock

from flask import Flask, g, request
import pytest

ROOT = Path(__file__).parents[1] / 'src/artifact_editor/characters'


def load_function(path, namespace):
    node = next(n for n in ast.parse(path.read_text()).body
                if isinstance(n, ast.FunctionDef) and n.name == 'simplify_description')
    node.decorator_list = []
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), 'exec'), namespace)
    return namespace['simplify_description']


@pytest.fixture
def endpoint(monkeypatch):
    record = {'tag': 'Jack', 'name': 'Jack Pumpkinhead', 'description': 'Original notes.',
              'voices': [{'id': 'voice'}], 'description_timeline': [{'chapter': 1, 'phrase': 130}]}
    clean = Mock(return_value='A pumpkin-headed figure with a bark body.')
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters.description_cleanup', SimpleNamespace(simplify_description=clean))
    save = Mock()
    model = SimpleNamespace(get_character=Mock(side_effect=lambda *_: deepcopy(record)), save_character=save)
    fn = load_function(ROOT / 'views.py', dict(__package__='artifact_editor.characters', characters=model,
        request=request, g=g, log=Mock(), htmx=SimpleNamespace(character_description_response=lambda _c, _t, desc: desc)))
    app = Flask(__name__)
    app.config['TESTING'] = True
    @app.before_request
    def context():
        g.chapter = 'chapter'
    app.add_url_rule('/Jack/simplify', view_func=lambda: fn('Jack'), methods=['POST'])
    return app.test_client(), record, clean, model, save


def test_uses_current_field_and_preserves_metadata(endpoint):
    client, record, clean, _, save = endpoint
    response = client.post('/Jack/simplify', data={'description': 'Edited notes with repeats.'})
    assert response.status_code == 200
    clean.assert_called_once_with('Jack Pumpkinhead', 'Edited notes with repeats.')
    written = save.call_args.args[2]
    assert written['description'] == clean.return_value
    assert written['voices'] == record['voices']
    assert written['description_timeline'] == record['description_timeline']


def test_missing_form_field_uses_saved_description(endpoint):
    client, _, clean, _, _ = endpoint
    assert client.post('/Jack/simplify').status_code == 200
    clean.assert_called_once_with('Jack Pumpkinhead', 'Original notes.')


def test_blank_field_is_not_replaced_with_saved_notes(endpoint):
    client, _, clean, _, save = endpoint
    assert client.post('/Jack/simplify', data={'description': ' '}).status_code == 400
    clean.assert_not_called()
    save.assert_not_called()


def test_model_failure_preserves_existing_description(endpoint):
    client, _, clean, _, save = endpoint
    clean.side_effect = RuntimeError('Unavailable')
    assert client.post('/Jack/simplify').status_code == 502
    save.assert_not_called()


def test_description_edited_during_generation_is_not_overwritten(endpoint):
    client, record, clean, _, save = endpoint
    clean.side_effect = lambda *_: (record.update(description='Newer edit.') or 'Cleaned earlier text.')
    assert client.post('/Jack/simplify').status_code == 409
    save.assert_not_called()


def test_other_metadata_edited_during_generation_is_preserved(endpoint):
    client, record, clean, _, save = endpoint
    clean.side_effect = lambda *_: (record.update(voices=[{'id': 'new voice'}]) or 'Cleaned text.')
    assert client.post('/Jack/simplify').status_code == 200
    assert save.call_args.args[2]['voices'] == [{'id': 'new voice'}]


def test_unknown_character_does_not_call_model(endpoint):
    client, _, clean, model, save = endpoint
    model.get_character.side_effect = None
    model.get_character.return_value = None
    assert client.post('/Jack/simplify').status_code == 404
    clean.assert_not_called()
    save.assert_not_called()


@pytest.mark.parametrize('result', [None, '', '  ', 'No description found.'])
def test_unusable_model_output_is_rejected(result):
    completion = Mock(return_value=result)
    simplify = load_function(ROOT / 'description_cleanup.py', dict(llm=SimpleNamespace(str_prompt=completion), json=json, textwrap=textwrap))
    with pytest.raises(RuntimeError):
        simplify('Jack', 'Existing description.')


def test_blank_source_does_not_call_model():
    completion = Mock()
    simplify = load_function(ROOT / 'description_cleanup.py', dict(llm=SimpleNamespace(str_prompt=completion), json=json, textwrap=textwrap))
    with pytest.raises(ValueError):
        simplify('Jack', '')
    completion.assert_not_called()
