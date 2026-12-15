"""Prompt prose uses display names while metadata retains stable identities."""
import ast
from copy import deepcopy
import json
import logging
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from bs4 import BeautifulSoup
import pytest


ROOT = Path(__file__).parents[1] / 'src/artifact_editor'


def load_functions(path, names, scope):
    nodes = [node for node in ast.parse(path.read_text()).body
             if isinstance(node, ast.FunctionDef) and node.name in names]
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), 'exec'), scope)
    return SimpleNamespace(**{name: scope[name] for name in names})


@pytest.fixture
def prompt_builder(tmp_path):
    character_functions = load_functions(ROOT / 'characters/characters.py', {
        'name_to_tag', 'character_names', 'resolve_character_tag'}, {})
    timeline = Mock(return_value='A wooden body wearing a fresh green coat.')
    characters = SimpleNamespace(**vars(character_functions), character_description_at=timeline)
    scope = dict(os=os, json=json, const=SimpleNamespace(LIBRARY_DIR=str(tmp_path)),
                 random=SimpleNamespace(shuffle=lambda _: None), characters=characters,
                 log=logging.getLogger(__name__),
                 friendly_location=lambda value: {'DL': 'downstage left'}.get(value, value))
    functions = load_functions(ROOT / 'images/images.py', {'build_replacement_prompt'}, scope)
    return SimpleNamespace(build=functions.build_replacement_prompt, timeline=timeline, library=tmp_path)


def test_rebuilt_prompt_uses_display_name_and_preserves_tagged_metadata(prompt_builder):
    catalog = {'Jack_Pumpkinhead': {
        'name': 'Jack Pumpkinhead', 'tag': 'Jack_Pumpkinhead',
        'description': 'A wooden body with a carved pumpkin head.', 'age': 'adult', 'gender': 'male',
    }}
    image = BeautifulSoup('''<image index="7" meta_prompt="[FOCUS_CHARACTER] [CHARACTERS]"
        scene_characters="Jack_Pumpkinhead" focus_character="Jack_Pumpkinhead"
        Jack_Pumpkinhead_pose="standing" Jack_Pumpkinhead_location="DL"
        Jack_Pumpkinhead_action="waves at Mombi"/>''', 'xml').image
    metadata = deepcopy(image.attrs)
    prompt_builder.build(catalog, 'Book', image)
    prompt = image['prompt']
    assert 'The focus is Jack Pumpkinhead.' in prompt
    assert 'Jack_Pumpkinhead' not in prompt
    assert 'standing' in prompt and 'downstage left' in prompt and 'waves at Mombi' in prompt
    assert 'A wooden body with a carved pumpkin head.' in prompt
    assert {key: value for key, value in image.attrs.items() if key != 'prompt'} == metadata


@pytest.mark.parametrize('reference', ['Jack', 'Jack Pumpkinhead', 'Jack_Pumpkinhead'])
def test_aliases_resolve_to_same_character_and_scene_overrides(prompt_builder, reference):
    catalog = {'Jack_Pumpkinhead': {
        'name': 'Jack Pumpkinhead', 'alias': ['Jack'], 'description': 'Default appearance.',
    }}
    image = BeautifulSoup('''<image index="7" meta_prompt="[FOCUS_CHARACTER] [CHARACTERS]"
        Jack_Pumpkinhead_pose="kneeling" Jack_Pumpkinhead_action="reaches for a hat"
        Jack_Pumpkinhead_description="A cracked pumpkin head with a blue hat."/>''', 'xml').image
    image['scene_characters'] = image['focus_character'] = reference
    prompt_builder.build(catalog, 'Book', image)
    assert 'The focus is Jack Pumpkinhead.' in image['prompt']
    assert 'Jack_Pumpkinhead' not in image['prompt']
    assert 'kneeling' in image['prompt'] and 'reaches for a hat' in image['prompt']
    assert 'A cracked pumpkin head with a blue hat.' in image['prompt']
    assert 'Default appearance.' not in image['prompt']
    assert image['scene_characters'] == image['focus_character'] == reference


def test_display_name_change_uses_stable_tag_for_pose_and_description(prompt_builder):
    catalog = {'stableID': {'name': 'Princess Ozma', 'description': 'Emerald robes.'}}
    image = BeautifulSoup('''<image index="0" meta_prompt="[FOCUS_CHARACTER] [CHARACTERS]"
        scene_characters="stableID" focus_character="stableID" stableID_pose="sitting"/>''', 'xml').image
    prompt_builder.build(catalog, 'Book', image)
    assert 'The focus is Princess Ozma.' in image['prompt']
    assert 'stableID' not in image['prompt']
    assert 'sitting' in image['prompt'] and 'Emerald robes.' in image['prompt']


def test_known_tag_references_in_saved_prose_use_names_without_editing_metadata(prompt_builder):
    catalog = {'Jack_Pumpkinhead': {'name': 'Jack Pumpkinhead'},
               'Tin_Woodman': {'name': 'Tin Woodman'}}
    image = BeautifulSoup('''<image index="0" meta_prompt="[CHARACTERS]"
        scene_characters="Jack_Pumpkinhead" Jack_Pumpkinhead_action="looks at Tin_Woodman"
        Jack_Pumpkinhead_description="Jack_Pumpkinhead wears a hat labeled Jack_Pumpkinhead_backup."/>''', 'xml').image
    prompt_builder.build(catalog, 'Book', image)
    assert 'looks at Tin Woodman' in image['prompt']
    assert 'Jack Pumpkinhead wears a hat labeled Jack_Pumpkinhead_backup.' in image['prompt']
    assert image['Jack_Pumpkinhead_action'] == 'looks at Tin_Woodman'
    assert image['Jack_Pumpkinhead_description'].startswith('Jack_Pumpkinhead wears')


def test_unknown_character_has_readable_fallback_without_borrowing_previous_description(prompt_builder):
    catalog = {'Mombi': {'name': 'Mombi', 'description': 'A witch with a black cloak.'}}
    image = BeautifulSoup('''<image index="0" meta_prompt="[CHARACTERS]"
        scene_characters="Mombi,Unknown_Visitor" Unknown_Visitor_pose="standing"/>''', 'xml').image
    prompt_builder.build(catalog, 'Book', image)
    assert 'Unknown Visitor is standing' in image['prompt']
    assert image['prompt'].count('A witch with a black cloak.') == 1


def test_book_name_and_appearance_history_work_without_character_file(prompt_builder):
    book = prompt_builder.library / 'Book'
    book.mkdir()
    (book / 'characters.json').write_text(json.dumps({'Jack_Pumpkinhead': {
        'name': 'Jack Pumpkinhead', 'description': 'Old default.', 'is_global': True}}))
    catalog = {'Jack_Pumpkinhead': {'name': 'Jack Pumpkinhead', 'description': 'Old default.',
                                     'aliases': ['Jack']}}
    image = BeautifulSoup('''<paragraph dir="Book/chapter/0002/paragraphs/000003">
        <image index="7" meta_prompt="[FOCUS_CHARACTER] [CHARACTERS]" scene_characters="Jack"
            focus_character="Jack" Jack_Pumpkinhead_description="Jack is Old default."/>
        <phrase index="19">He waves.</phrase></paragraph>''', 'xml').image
    (book / 'characters.json').unlink()
    prompt_builder.build(catalog, 'Book', image)
    assert 'The focus is Jack Pumpkinhead.' in image['prompt']
    assert 'A wooden body wearing a fresh green coat.' in image['prompt']
    assert 'Jack Pumpkinhead' in image['prompt'] and 'Old default.' not in image['prompt']
    prompt_builder.timeline.assert_called_once_with(catalog['Jack_Pumpkinhead'], 2, 19, bookdir='Book')


def test_short_tag_does_not_expand_inside_an_existing_display_name(prompt_builder):
    catalog = {'Jack': {'name': 'Jack Pumpkinhead', 'description': 'Jack Pumpkinhead wears a hat.'}}
    image = BeautifulSoup('''<image index="0" meta_prompt="[FOCUS_CHARACTER] [CHARACTERS]"
        scene_characters="Jack" focus_character="Jack" Jack_action="Jack waves at the road"/>''', 'xml').image
    prompt_builder.build(catalog, 'Book', image)
    assert 'The focus is Jack Pumpkinhead.' in image['prompt']
    assert 'Jack Pumpkinhead Pumpkinhead' not in image['prompt']
    assert 'Jack Pumpkinhead wears a hat.' in image['prompt']
    assert 'Jack Pumpkinhead waves at the road' in image['prompt']
