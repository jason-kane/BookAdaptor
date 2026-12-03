"""The image editor works before scene character metadata exists."""
import ast
import html
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from bs4 import BeautifulSoup
from flask import Flask, g, request
import pytest


@pytest.mark.parametrize('scene_names,expected', [
    ('', []),
    ('  , ', []),
    ('Jack', ['Jack_Pumpkinhead']),
    ('Jack, Unknown', ['Jack_Pumpkinhead', 'Unknown']),
    ('Unknown', ['Unknown']),
])
def test_focus_character_handles_missing_and_unresolved_scene_metadata(scene_names, expected):
    path = Path(__file__).parents[1] / 'src/artifact_editor/images/scene/htmx.py'
    node = next(node for node in ast.parse(path.read_text()).body
                if isinstance(node, ast.FunctionDef) and node.name == 'focus_character')
    characters = SimpleNamespace(
        get_all_characters=lambda _: {'Jack_Pumpkinhead': {'name': 'Jack Pumpkinhead'}},
        resolve_character_tag=lambda _, name: 'Jack_Pumpkinhead' if name in ('Jack', 'Jack_Pumpkinhead') else None,
    )
    scope = {'html': html, 'characters': characters, 'url_for': lambda *args, **kwargs: '/focus'}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), 'exec'), scope)
    image = BeautifulSoup('<image index="5"/>', 'xml').image
    image['scene_characters'] = scene_names
    image['focus_character'] = 'Jack'
    markup = scope['focus_character'](SimpleNamespace(kwargs={}), image)
    soup = BeautifulSoup(markup, 'html.parser')
    if not expected:
        assert soup.select_one('#focus-character[hidden]') is not None
        assert soup.find('wa-select') is None
    else:
        assert [option['value'] for option in soup.find_all('wa-option')] == expected
        assert soup.find('wa-select')['value'] == ('Jack_Pumpkinhead' if 'Jack_Pumpkinhead' in expected else '')


def load_functions(relative, names, scope):
    path = Path(__file__).parents[1] / 'src/artifact_editor' / relative
    nodes = [node for node in ast.parse(path.read_text()).body
             if isinstance(node, ast.FunctionDef) and node.name in names]
    for node in nodes:
        node.decorator_list = []
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), 'exec'), scope)
    return SimpleNamespace(**{name: scope[name] for name in names if name in scope})


@pytest.fixture
def scene_editor():
    catalog = {
        'Jack_Pumpkinhead': {'tag': 'Jack_Pumpkinhead', 'name': 'Jack Pumpkinhead', 'alias': ['Jack']},
        'Mombi': {'tag': 'Mombi', 'name': 'Mombi'},
    }
    model = load_functions('characters/characters.py', {
        'name_to_tag', 'character_names', 'resolve_character_tag'}, {})
    characters = SimpleNamespace(get_all_characters=lambda _: catalog,
                                 resolve_character_tag=model.resolve_character_tag)
    ui = load_functions('images/scene/htmx.py', {
        'focus_character', 'characters_section', 'scene_characters'}, {
        'html': html, 'characters': characters,
        'url_for': lambda *args, **kwargs: '/focus',
        'character_breakdown': lambda *_: '<div class="character-breakdown"></div>',
    })
    stored = {'xml': '<image index="5" scene_characters="Jack_Pumpkinhead,Mombi" focus_character="Jack_Pumpkinhead"/>'}
    chapter = SimpleNamespace(kwargs={})
    def reload_image():
        chapter.image = BeautifulSoup(stored['xml'], 'xml').image
        return chapter.image
    def save_image(image):
        stored['xml'] = str(image)
    reload_image()
    chapter.get_image = lambda _: chapter.image
    chapter.save_image = Mock(side_effect=save_image)
    scene = SimpleNamespace(generate_scene_characters=Mock(return_value=['Mombi']))
    views = load_functions('images/scene/views.py', {
        'save_scene_characters', 'generate_scene_characters', '_update_scene_characters'}, {
        'g': g, 'request': request, 'log': logging.getLogger(__name__),
        'htmx': ui, 'characters': characters,
        'scene': scene,
    })
    app = Flask(__name__)
    app.config['TESTING'] = True
    @app.before_request
    def set_chapter():
        g.chapter = chapter
    app.add_url_rule('/images/5/scene/characters', view_func=lambda: views.save_scene_characters(5), methods=['PUT'])
    app.add_url_rule('/images/5/scene/characters', view_func=lambda: views.generate_scene_characters(5),
                     methods=['POST'], endpoint='generate')
    return SimpleNamespace(client=app.test_client(), chapter=chapter, reload=reload_image, ui=ui, scene=scene)


def test_removing_focused_scene_character_clears_focus_in_saved_image(scene_editor):
    response = scene_editor.client.put('/images/5/scene/characters', data={'scene_characters': ['Mombi']})
    assert response.status_code == 200
    saved = scene_editor.reload()
    assert saved['scene_characters'] == 'Mombi'
    assert not saved.get('focus_character'), 'Removed Jack remains the image focus after saving and reloading'
    scene_editor.chapter.save_image.assert_called_once()


def test_removing_focused_character_refreshes_focus_dropdown_immediately(scene_editor):
    response = scene_editor.client.put('/images/5/scene/characters', data={'scene_characters': ['Mombi']})
    rendered = BeautifulSoup(response.data, 'html.parser')
    focus = rendered.select_one('#focus-character[hx-swap-oob]')
    assert focus is not None, 'Scene save does not refresh the separate focus selector'
    assert focus.select_one('wa-select')['value'] == ''
    assert [option['value'] for option in focus.select('wa-option')] == ['Mombi']
    assert rendered.select_one('#characters_section') is not None


@pytest.mark.parametrize('selected,focus,expected', [
    (['Jack_Pumpkinhead'], 'Jack_Pumpkinhead', 'Jack_Pumpkinhead'),
    (['Jack_Pumpkinhead'], 'Jack', 'Jack_Pumpkinhead'),
    (['Jack'], 'Jack_Pumpkinhead', 'Jack_Pumpkinhead'),
    ([], 'Jack_Pumpkinhead', ''),
    (['Mombi'], '', ''),
])
def test_scene_edit_preserves_valid_focus_and_clears_only_removed_focus(scene_editor, selected, focus, expected):
    scene_editor.chapter.image['focus_character'] = focus
    response = scene_editor.client.put('/images/5/scene/characters', data={'scene_characters': selected})
    assert response.status_code == 200
    assert scene_editor.reload().get('focus_character', '') == expected


def test_remove_all_then_add_character_keeps_focus_refresh_target(scene_editor):
    response = scene_editor.client.put('/images/5/scene/characters', data={'scene_characters': []})
    empty = BeautifulSoup(response.data, 'html.parser').select_one('#focus-character[hx-swap-oob]')
    assert empty is not None
    assert empty.select_one('wa-select') is None
    assert not scene_editor.reload().get('focus_character')
    response = scene_editor.client.put('/images/5/scene/characters', data={'scene_characters': ['Mombi']})
    focus = BeautifulSoup(response.data, 'html.parser').select_one('#focus-character[hx-swap-oob]')
    assert focus.select_one('wa-select')['value'] == ''
    assert [option['value'] for option in focus.select('wa-option')] == ['Mombi']


def test_generated_scene_character_list_clears_removed_focus_too(scene_editor):
    response = scene_editor.client.post('/images/5/scene/characters')
    assert response.status_code == 200
    saved = scene_editor.reload()
    assert saved['scene_characters'] == 'Mombi'
    assert not saved.get('focus_character')
    assert BeautifulSoup(response.data, 'html.parser').select_one('#focus-character[hx-swap-oob]') is not None


def test_generated_empty_scene_clears_focus_and_persists_empty_cast(scene_editor):
    scene_editor.scene.generate_scene_characters.return_value = []
    response = scene_editor.client.post('/images/5/scene/characters')
    assert response.status_code == 200
    saved = scene_editor.reload()
    assert saved['scene_characters'] == ''
    assert not saved.get('focus_character')
    assert BeautifulSoup(response.data, 'html.parser').select_one('#focus-character[hidden]') is not None
