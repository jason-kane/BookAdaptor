"""Character source evidence stays separate from optional adaptation choices."""
from copy import deepcopy
from unittest.mock import Mock

import pytest

from artifact_editor.characters.text_description import extract, text_batches, reference_description


PASSAGES = [dict(chapter=1, paragraph=0, text='An old man sat with his son. His name was White.'),
            dict(chapter=1, paragraph=1, text='Mr. White wore a brown coat.')]
EVIDENCE = dict(chapter=1, paragraph=1, quote='Mr. White wore a brown coat.', kind='appearance')
DESIGN = dict(description='A brown coat.', visual_design='An older man with a brown coat and gray hair.',
              missing_traits=['Hair color'])


def test_verifiable_evidence_and_separate_design_are_retained():
    model = Mock(side_effect=[{'evidence': [EVIDENCE, EVIDENCE]}, DESIGN])
    result = extract('Mr. White', ['Father'], PASSAGES, model)
    assert result == {**DESIGN, 'evidence': [EVIDENCE]}
    assert 'An old man sat with his son' in model.call_args_list[0].args[0]
    assert 'Father' in model.call_args_list[0].args[0]


@pytest.mark.parametrize('change', [{'quote': 'A tall blond man'}, {'chapter': 4}, {'paragraph': 200},
                                  {'kind': 'guess'}, {'quote': ''}])
def test_fabricated_or_mislocated_quotes_are_rejected(change):
    model = Mock(return_value={'evidence': [{**EVIDENCE, **change}]})
    with pytest.raises(ValueError):
        extract('White', [], PASSAGES, model)
    assert model.call_count == 1


def test_straight_quotes_match_and_preserve_source_typography():
    source = 'Rowan said, “We’ll leave at dawn.”'
    passage = dict(chapter=1, paragraph=5, text=source)
    item = dict(chapter=1, paragraph=5, quote='Rowan said, "We\'ll leave at dawn."', kind='context')
    model = Mock(side_effect=[{'evidence': [item]}, DESIGN])
    result = extract('Rowan', [], [passage], model)
    assert result['evidence'] == [{**item, 'quote': source}]


def test_context_alone_can_support_proposal_but_never_becomes_physical_fact():
    context = dict(chapter=1, paragraph=0, quote='His name was White.', kind='context')
    model = Mock(side_effect=[{'evidence': [context]}, DESIGN])
    result = extract('White', [], PASSAGES, model)
    assert result['description'] == ''
    assert result['visual_design'] == DESIGN['visual_design']


def test_no_identity_evidence_does_not_invent_a_design():
    model = Mock(return_value={'evidence': []})
    assert extract('Unknown', [], PASSAGES, model) == {
        'description': '', 'visual_design': '', 'missing_traits': [], 'evidence': []}
    assert model.call_count == 1


def test_bounded_batches_cover_every_passage_even_without_name_matches():
    passages = [dict(chapter=1, paragraph=i, text=str(i) * 30) for i in range(10)]
    batches = list(text_batches(passages, limit=80))
    assert {p['paragraph'] for b in batches for p in b} == set(range(10))
    assert all(sum(len(p['text']) for p in b) <= 80 for b in batches)
    long = [dict(chapter=3, paragraph=2, text='a' * 250)]
    assert sum(len(p['text']) for b in text_batches(long, limit=80) for p in b) >= 250


@pytest.mark.parametrize('enabled', [False, True])
def test_only_enabled_designs_feed_reference_images(enabled, monkeypatch):
    import sys
    from types import SimpleNamespace
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters.characters', SimpleNamespace(
        _appearance_description=lambda text: text.strip() if text else ''))
    character = dict(description='Brown coat.', visual_design='Gray hair.', visual_design_enabled=enabled)
    before = deepcopy(character)
    result = reference_description(character)
    assert ('Gray hair.' in result) is enabled
    assert 'Brown coat.' in result
    assert character == before


def test_extraction_saves_evidence_and_proposal_without_overwriting_existing_design(tmp_path, monkeypatch):
    import ast
    import os
    import sys
    from pathlib import Path
    from types import SimpleNamespace
    from bs4 import BeautifulSoup
    from artifact_editor.characters import text_description
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters.text_description', text_description)
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters.narrator', SimpleNamespace(narrator_is_character=lambda _: False))
    record = dict(name='White', description='Authored facts.', visual_design='Edited design.', visual_design_enabled=True)
    result = {**DESIGN, 'evidence': [EVIDENCE]}
    monkeypatch.setattr(text_description, 'extract', Mock(return_value=result))
    changes = Mock()
    chapter = SimpleNamespace(bookdir='book', number=1, get_xml=lambda: BeautifulSoup(
        '<chapter><paragraph><phrase>An old man sat with his son.</phrase></paragraph></chapter>', 'xml'))
    path = Path(__file__).parents[1] / 'src/artifact_editor/characters/characters.py'
    definition = next(n for n in ast.parse(path.read_text()).body if isinstance(n, ast.FunctionDef) and n.name == 'generate_description')
    scope = dict(__package__='artifact_editor.characters', os=os, const=SimpleNamespace(LIBRARY_DIR=str(tmp_path)),
                 get_book_character=lambda *_: deepcopy(record), _appearance_description=lambda text: text.strip(),
                 update_book_character=changes, llm=Mock())
    exec(compile(ast.Module(body=[definition], type_ignores=[]), str(path), 'exec'), scope)
    assert scope['generate_description'](chapter, 'White') == DESIGN['description']
    saved = changes.call_args.args[2]
    assert saved['description'] == DESIGN['description']
    assert saved['attributes']['description_evidence'] == [EVIDENCE]
    assert 'visual_design' not in saved['attributes']
    assert 'An old man' in text_description.extract.call_args.args[2][0]['text']
    # A concurrent edit rejects the stale extraction without writing anything.
    changes.reset_mock()
    text_description.extract.side_effect = lambda *args: (record.update(description='New edit.') or result)
    with pytest.raises(ValueError, match='changed during extraction'):
        scope['generate_description'](chapter, 'White')
    changes.assert_not_called()


def test_visual_design_endpoint_saves_separately_and_rejects_empty_enabled_design(monkeypatch):
    import ast
    from pathlib import Path
    from types import SimpleNamespace
    from flask import Flask, g, request
    record = dict(description='Original book notes.', visual_design='Proposal', voices=['Keep voice'])
    def save(chapter, tag, patch):
        record.update(patch['attributes'])
        return deepcopy(record)
    update = Mock(side_effect=save)
    path = Path(__file__).parents[1] / 'src/artifact_editor/characters/views.py'
    definition = next(n for n in ast.parse(path.read_text()).body if isinstance(n, ast.FunctionDef) and n.name == 'update_visual_design')
    definition.decorator_list = []
    scope = dict(g=g, request=request, characters=SimpleNamespace(
        get_book_character=lambda *_: deepcopy(record), update_book_character=update),
        htmx=SimpleNamespace(character_design_panel=lambda *_: 'Design saved'))
    exec(compile(ast.Module(body=[definition], type_ignores=[]), str(path), 'exec'), scope)
    app = Flask(__name__)
    @app.before_request
    def bind():
        g.chapter = 'chapter'
    app.add_url_rule('/design', view_func=lambda: scope['update_visual_design']('White'), methods=['POST'])
    client = app.test_client()
    assert client.post('/design', data={'visual_design': 'Gray hair.', 'visual_design_enabled': 'true'}).status_code == 200
    assert record == dict(description='Original book notes.', visual_design='Gray hair.',
                          visual_design_enabled=True, voices=['Keep voice'])
    assert client.post('/design', data={'visual_design': '', 'visual_design_enabled': 'true'}).status_code == 400
    assert update.call_count == 1


@pytest.mark.parametrize('wrap_evidence,wrap_design', [(False, True), (True, False), (True, True)])
def test_singleton_object_arrays_are_accepted_with_schema_constraints(wrap_evidence, wrap_design):
    evidence = {'evidence': [EVIDENCE]}
    model = Mock(side_effect=[[evidence] if wrap_evidence else evidence,
                              [DESIGN] if wrap_design else DESIGN])
    assert extract('Mr. White', [], PASSAGES, model)['description'] == 'A brown coat.'
    for call in model.call_args_list:
        assert call.kwargs['schema']['type'] == 'object'
        assert call.kwargs['schema']['required']


@pytest.mark.parametrize('value', [[], [DESIGN, DESIGN], [None]])
def test_ambiguous_or_invalid_response_arrays_are_not_silently_applied(value):
    model = Mock(side_effect=[{'evidence': [EVIDENCE]}, value])
    with pytest.raises(ValueError, match='separate text evidence'):
        extract('Mr. White', [], PASSAGES, model)


def test_singleton_array_description_reaches_character_persistence(tmp_path, monkeypatch):
    import ast
    import os
    import sys
    from pathlib import Path
    from types import SimpleNamespace
    from bs4 import BeautifulSoup
    from artifact_editor.characters import text_description
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters.text_description', text_description)
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters.narrator', SimpleNamespace(narrator_is_character=lambda _: False))
    record = dict(name='Mr. White', description='', aliases=[])
    saved = Mock()
    model = Mock(side_effect=[{'evidence': [EVIDENCE]}, [DESIGN]])
    chapter = SimpleNamespace(bookdir='book', number=1, get_xml=lambda: BeautifulSoup(
        '<chapter><paragraph><phrase>An old man sat with his son. His name was White.</phrase></paragraph>'
        '<paragraph><phrase>Mr. White wore a brown coat.</phrase></paragraph></chapter>', 'xml'))
    path = Path(__file__).parents[1] / 'src/artifact_editor/characters/characters.py'
    node = next(n for n in ast.parse(path.read_text()).body if isinstance(n, ast.FunctionDef) and n.name == 'generate_description')
    scope = dict(__package__='artifact_editor.characters', os=os, const=SimpleNamespace(LIBRARY_DIR=str(tmp_path)),
                 get_book_character=lambda *_: deepcopy(record), _appearance_description=lambda text: text.strip(),
                 update_book_character=saved, llm=SimpleNamespace(json_prompt=model))
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), 'exec'), scope)
    assert scope['generate_description'](chapter, 'Mr_White') == 'A brown coat.'
    patch = saved.call_args.args[2]
    assert patch['description'] == 'A brown coat.'
    assert patch['attributes']['visual_design'] == DESIGN['visual_design']
    assert patch['attributes']['visual_design_enabled'] is False
    assert model.call_args.kwargs['response_schema']['type'] == 'object'


def test_fanciful_saves_design_and_keeps_source_description(monkeypatch):
    import ast
    import json
    from pathlib import Path
    from types import SimpleNamespace
    from bs4 import BeautifulSoup
    record = {'name': 'White', 'description': 'A grey beard.', 'visual_design': 'Old design.', 'visual_design_enabled': True}
    model = Mock(return_value='A man with a grey beard wearing a wool coat.')
    update = Mock()
    chapter = SimpleNamespace(get_xml=lambda: BeautifulSoup('<chapter><phrase>A cold cottage.</phrase></chapter>', 'xml'))
    path = Path(__file__).parents[1] / 'src/artifact_editor/characters/characters.py'
    node = next(n for n in ast.parse(path.read_text()).body if isinstance(n, ast.FunctionDef) and n.name == 'fanciful_description')
    scope = dict(json=json, get_book_character=lambda *_: deepcopy(record),
                 _appearance_description=lambda value: value.strip(), llm=SimpleNamespace(str_prompt=model), update_book_character=update)
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), 'exec'), scope)
    assert scope['fanciful_description'](chapter, 'White', 'A grey beard.') == model.return_value
    assert update.call_args.args[2] == {'attributes': {'visual_design': model.return_value}}
    assert 'A grey beard.' in model.call_args.kwargs['prompt']
    assert 'A cold cottage.' in model.call_args.kwargs['prompt']
    update.reset_mock()
    model.side_effect = lambda **kwargs: (record.update(visual_design='New edit') or 'stale result')
    with pytest.raises(ValueError, match='changed during generation'):
        scope['fanciful_description'](chapter, 'White')
    update.assert_not_called()
