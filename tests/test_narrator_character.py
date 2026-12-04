"""Book opt-in controls narrator visuals independently of its voice and saved assets."""
import ast
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

from bs4 import BeautifulSoup
from flask import Flask, request
import pytest

from artifact_editor.characters.narrator import narrator_is_character
from artifact_editor.characters.appearance_counts import character_is_visible

ROOT = Path(__file__).parents[1]


@pytest.fixture
def policy(monkeypatch):
    import artifact_editor
    settings = {}
    load = Mock(side_effect=lambda directory: dict(settings))
    module = SimpleNamespace(get_config=load)
    monkeypatch.setitem(sys.modules, 'artifact_editor.config', module)
    monkeypatch.setattr(artifact_editor, 'config', module, raising=False)
    chapter = SimpleNamespace(bookdir='Author/Book', config={'narrator_is_character': True})
    return chapter, settings, load


def test_default_is_off_and_book_setting_is_read_fresh(policy):
    chapter, settings, load = policy
    assert narrator_is_character(chapter) is False
    settings['narrator_is_character'] = True
    assert narrator_is_character(chapter) is True
    settings['narrator_is_character'] = False
    assert narrator_is_character(chapter) is False
    assert all(call.args == ('Author/Book',) for call in load.call_args_list)


def test_book_toggle_gates_visibility_even_with_old_appearances_or_override(policy):
    chapter, settings, _ = policy
    narrator = {'tag': 'Narrator', 'is_visible': True}
    counts = {'Narrator': {'visual': 5}}
    assert not character_is_visible(chapter, narrator, True, counts)
    settings['narrator_is_character'] = True
    assert character_is_visible(chapter, narrator, True, counts)
    assert character_is_visible(chapter, {'tag': 'Narrator'}, True, counts)
    assert not character_is_visible(chapter, {'tag': 'Narrator'}, True, {})
    assert not character_is_visible(chapter, {**narrator, 'is_visible': False}, True, counts)


def test_bulk_generation_requires_narrator_book_opt_in(policy, tmp_path, monkeypatch):
    from artifact_editor.characters import appearance_counts, references
    chapter, settings, _ = policy
    chapter.chapterdir = 'Author/Book/chapter/0001'
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path)))
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters.characters', SimpleNamespace(
        get_book_catalog=lambda *a, **kw: {'Narrator': {'name': 'Narrator', 'is_visible': True}},
        _appearance_description=lambda value: value or ''))
    monkeypatch.setattr(appearance_counts, 'appearance_counts', lambda *a, **kw: {'Narrator': {'visual': 5}})
    assert references.pending_references(chapter) == []
    settings['narrator_is_character'] = True
    assert references.pending_references(chapter) == ['Narrator']


@pytest.mark.parametrize('value, expected', [('true', True), ('false', False)])
def test_toggle_saves_boolean_in_book_config_without_changing_other_fields(value, expected):
    path = ROOT / 'src/artifact_editor/book/views.py'
    node = next(n for n in ast.parse(path.read_text()).body
                if isinstance(n, ast.FunctionDef) and n.name == 'set_narrator_is_character')
    node.decorator_list = []
    book = SimpleNamespace(config={'default_style': 'existing'}, save_config=Mock())
    panel = Mock(return_value='updated book panel')
    scope = dict(request=request, Book=Mock(return_value=book), Author=lambda name: name, characters_panel=panel,
                 character_store=SimpleNamespace(get_book_character=lambda *args: object()))
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), 'exec'), scope)
    with Flask(__name__).test_request_context(method='POST', data={'narrator_is_character': value}):
        assert scope['set_narrator_is_character']('Author', 'Book') == 'updated book panel'
    assert book.config == {'default_style': 'existing', 'narrator_is_character': expected}
    book.save_config.assert_called_once()
    panel.assert_called_once_with('Author', 'Book')
    book.save_config.reset_mock()
    with Flask(__name__).test_request_context(method='POST', data={'narrator_is_character': 'yes'}):
        assert scope['set_narrator_is_character']('Author', 'Book')[1] == 400
    book.save_config.assert_not_called()


def test_reference_export_omits_narrator_by_default_and_includes_only_when_enabled(tmp_path):
    from artifact_editor.ref2i import reference_inputs
    (tmp_path / 'characters').mkdir()
    (tmp_path / 'characters.json').write_text(json.dumps({'Narrator': {'name': 'Narrator'}}))
    scene = tmp_path / 'scene.png'
    scene.write_bytes(b'existing scene')
    image = BeautifulSoup('<image scene_characters="Narrator"/>', 'xml').image
    assert len(reference_inputs(scene, tmp_path, image)) == 1
    with pytest.raises(ValueError, match='missing'):
        reference_inputs(scene, tmp_path, image, allow_narrator=True)
    (tmp_path / 'characters/Narrator.png').write_bytes(b'existing narrator reference')
    assert len(reference_inputs(scene, tmp_path, image, allow_narrator=True)) == 2
    assert len(reference_inputs(scene, tmp_path, image)) == 1
    assert (tmp_path / 'characters/Narrator.png').read_bytes() == b'existing narrator reference'


def test_scene_generation_allows_narrator_only_with_book_opt_in(policy):
    chapter, settings, _ = policy
    path = ROOT / 'src/artifact_editor/images/scene/scene.py'
    node = next(n for n in ast.parse(path.read_text()).body
                if isinstance(n, ast.FunctionDef) and n.name == 'generate_scene_characters')
    catalog = {'Narrator': {'name': 'Narrator'}, 'Tip': {'name': 'Tip'}}
    llm = Mock()
    llm.json_prompt.return_value = ['Narrator', 'Tip']
    scope = dict(Tag=object, get_image_narration_context=lambda _: 'Context',
                 get_text_to_next=lambda **kw: 'Excerpt', llm=llm, log=Mock(),
                 characters=SimpleNamespace(get_book_catalog=lambda _: catalog,
                     resolve_character_tag=lambda records, name: name if name in records else None))
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), 'exec'), scope)
    image = BeautifulSoup('<image index="0"/>', 'xml').image
    assert scope['generate_scene_characters'](chapter, image) == ['Tip']
    settings['narrator_is_character'] = True
    assert scope['generate_scene_characters'](chapter, image) == ['Narrator', 'Tip']
    assert 'narrating a scene alone does not establish presence' in llm.json_prompt.call_args.args[0]
