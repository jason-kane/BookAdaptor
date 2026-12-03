"""Character appearances are resolved at workflow export, never saved into prompts."""
import ast
import json
import os
from copy import deepcopy
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

from bs4 import BeautifulSoup
import pytest

@pytest.fixture(autouse=True)
def independent_of_plot_outline(monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "artifact_editor.chapter.plot_outline",
                        SimpleNamespace(ensure_plot_outline=lambda *args: [], shot_plot_context=lambda *args, **kwargs: ""))


from artifact_editor.images.animation_prompt import expand_character_references


@pytest.fixture
def character_catalog(monkeypatch):
    path = Path(__file__).parents[1] / 'src/artifact_editor/characters/characters.py'
    names = {'name_to_tag', 'character_names', 'resolve_character_tag',
             '_appearance_description', 'character_description_at'}
    nodes = [node for node in ast.parse(path.read_text()).body
             if isinstance(node, ast.FunctionDef) and node.name in names]
    scope = {}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), 'exec'), scope)
    catalog = {'Mombi': {'name': 'Mombi', 'description': 'An old sorceress.',
                        'description_timeline': [dict(chapter=1, phrase=10, description='A black cloak.') ]},
               'Jack_Pumpkinhead': {'name': 'Jack Pumpkinhead', 'description': 'A pumpkin head.'}}
    module = SimpleNamespace(**{name: scope[name] for name in names},
                             get_all_characters=lambda chapter, is_global=False:
                             deepcopy(catalog) if is_global else {'Mombi': {'alias': ['Old Mombi']}})
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters.characters', module)
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters', SimpleNamespace(characters=module))
    return catalog


def test_current_appearance_names_aliases_and_saved_prompt(character_catalog):
    image = BeautifulSoup('<chapter><image animation_prompt="[MOMBI] meets [Jack Pumpkinhead] and [old mombi]."/>'
                          '<phrase index="12"/></chapter>', 'xml').image
    before = dict(image.attrs)
    prompt = expand_character_references(SimpleNamespace(number=1), image, image['animation_prompt'])
    assert prompt == 'Mombi (A black cloak.) meets Jack Pumpkinhead (A pumpkin head.) and Mombi (A black cloak.).'
    assert image.attrs == before
    character_catalog['Mombi']['description_timeline'][0]['description'] = 'A red cloak.'
    assert 'A red cloak.' in expand_character_references(SimpleNamespace(number=1), image, image['animation_prompt'])


def test_baseline_scene_override_unknown_empty_and_single_pass(character_catalog):
    image = BeautifulSoup('<chapter><image/><phrase index="2"/></chapter>', 'xml').image
    chapter = SimpleNamespace(number=1)
    assert expand_character_references(chapter, image, '[MOMBI] [camera pan]') == 'Mombi (An old sorceress.) [camera pan]'
    image['Mombi_description'] = 'A witch holding [Jack Pumpkinhead].'
    assert expand_character_references(chapter, image, '[MOMBI]') == 'Mombi (A witch holding [Jack Pumpkinhead].)'
    character_catalog['Jack_Pumpkinhead']['description'] = ''
    assert expand_character_references(chapter, image, '[Jack_Pumpkinhead]') == '[Jack_Pumpkinhead]'


def test_plain_prompt_does_not_load_catalog():
    assert expand_character_references(None, None, 'The camera pans.') == 'The camera pans.'


@pytest.mark.parametrize('override', [False, True])
def test_workflow_field_export_uses_current_character_without_saving(tmp_path, character_catalog, override):
    path = Path(__file__).parents[1] / 'src/artifact_editor/chapter/chapter.py'
    method = next(node for node in ast.walk(ast.parse(path.read_text()))
                  if isinstance(node, ast.FunctionDef) and node.name == 'get_workflow_by_filename')
    scope = dict(json=json, os=os, Tag=object, as_int=int, log=Mock(),
                 const=SimpleNamespace(FPS=25, COMFY_DIRS={'artifactserver': {'WORKFLOWS_DIR': str(tmp_path)}}))
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(path), 'exec'), scope)
    template = tmp_path / 'ui.i2v.test.json'
    template.write_text(json.dumps({'nodes': [{'type': 'PrimitiveStringMultiline', 'title': 'ANIMATION_PROMPT'}]}))
    image = BeautifulSoup('<chapter><image index="3" animation_prompt="[MOMBI] waves."/>'
                          '<phrase index="12"/></chapter>', 'xml').image
    chapter = SimpleNamespace(number=1, nice='test', get_image_filename=lambda _: None,
                              get_image=lambda _: None, get_image_frames=lambda _: 25)
    before = dict(image.attrs)
    environment = {'ANIMATION_PROMPT': '[old mombi] turns.'} if override else {}
    filename = scope['get_workflow_by_filename'](chapter, image, str(template), template_environment=environment)
    node = json.loads((tmp_path / filename).read_text())['nodes'][0]
    expected = 'Mombi (A black cloak.) ' + ('turns.' if override else 'waves.')
    assert node['widgets_values'] == [expected]
    assert node['widgets_values_named'] == {'value': expected}
    assert image.attrs == before
    assert environment == ({'ANIMATION_PROMPT': '[old mombi] turns.'} if override else {})
