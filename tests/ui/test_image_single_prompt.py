"""Image prompt actions use a single saved prompt and preserve target identity."""
import ast
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from bs4 import BeautifulSoup
from flask import Blueprint, Flask, g, request
import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def prompt_ui(tmp_path):
    soup = BeautifulSoup('<chapter><paragraph dir="paragraphs/0" index="0">'
        '<image index="8" fragdex="0" prompt="First image"/>'
        '<phrase>Story text.</phrase><image index="3" fragdex="1" prompt="Old prompt"/>'
        '</paragraph></chapter>', 'xml')
    (tmp_path / 'paragraphs/0').mkdir(parents=True)
    chapter = SimpleNamespace(get_image=lambda index: soup.find('image', index=str(index)),
        save_image=Mock(), get_image_prompt_filename=lambda image: str(tmp_path / 'saved.prompt'))
    htmx = SimpleNamespace(prompt_panel=lambda chapter, image: image['prompt'],
        image_strip_centerpiece=lambda chapter, image, **kw: image['prompt'])
    llm = SimpleNamespace(generate_image_prompt=Mock(return_value='New prompt'),
        str_prompt=Mock(return_value='Revised prompt'))
    images = SimpleNamespace(build_replacement_prompt=Mock(side_effect=lambda catalog, image, **kw: image.attrs.update(prompt='Scene prompt')))
    bp = Blueprint('images', __name__)
    path = ROOT / 'src/artifact_editor/images/views.py'
    names = {'create_prompt', 'enhance_prompt', 'copy_previous', 'rebuild_prompt', 'condense_prompt'}
    nodes = [node for node in ast.parse(path.read_text()).body
        if isinstance(node, ast.FunctionDef) and node.name in names]
    scope = dict(bp=bp, g=g, request=request, os=os, json=json, log=Mock(), llm=llm,
        htmx=htmx, images=images, const=SimpleNamespace(LIBRARY_DIR=str(tmp_path)),
        get_text_to_next=lambda **kw: 'Story text.', get_surrounding_paragraphs=lambda *a: 'Context',
        characters=SimpleNamespace(get_book_catalog=lambda chapter: {}), get_all_props=lambda chapter: {})
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), 'exec'), scope)
    app = Flask(__name__)
    app.testing = True
    app.register_blueprint(bp, url_prefix='/images')
    @app.before_request
    def bind_chapter():
        g.chapter = chapter
    return SimpleNamespace(client=app.test_client(), soup=soup, chapter=chapter, llm=llm,
        images=images, root=tmp_path)


def test_create_prompt_saves_one_field_and_one_file(prompt_ui):
    ui = prompt_ui
    response = ui.client.post('/images/3/actions/create_prompt')
    assert response.status_code == 200 and response.text == 'New prompt'
    image = ui.chapter.get_image(3)
    assert image['prompt'] == 'New prompt'
    assert set(image.attrs) == {'index', 'fragdex', 'prompt'}
    assert json.loads((ui.root / 'paragraphs/0/img_1.prompt').read_text()) == {'prompt': 'New prompt'}
    assert ui.chapter.get_image(8)['prompt'] == 'First image'
    ui.chapter.save_image.assert_called_once_with(image)


@pytest.mark.parametrize('action,expected', [('rebuild_prompt', 'Scene prompt'),
    ('enhance_prompt', 'Revised prompt'), ('condense_prompt', 'Revised prompt'),
    ('copy_previous', 'First image')])
def test_prompt_actions_update_only_selected_stable_id(prompt_ui, action, expected):
    ui = prompt_ui
    response = ui.client.post(f'/images/3/actions/{action}')
    assert response.status_code in (200, 201) and response.text == expected
    assert ui.chapter.get_image(3)['prompt'] == expected
    assert ui.chapter.get_image(8)['prompt'] == 'First image'
    if action in {'enhance_prompt', 'condense_prompt'}:
        assert ui.llm.str_prompt.call_args.args == ('Old prompt',)


@pytest.mark.parametrize('action', ['create_prompt', 'rebuild_prompt', 'enhance_prompt',
    'condense_prompt', 'copy_previous'])
def test_missing_image_never_calls_generation_or_saves(prompt_ui, action):
    ui = prompt_ui
    assert ui.client.post(f'/images/99/actions/{action}').status_code == 404
    ui.llm.generate_image_prompt.assert_not_called()
    ui.llm.str_prompt.assert_not_called()
    ui.images.build_replacement_prompt.assert_not_called()
    ui.chapter.save_image.assert_not_called()
