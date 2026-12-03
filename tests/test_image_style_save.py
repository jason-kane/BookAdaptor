"""Style edits follow stable image IDs, including sparse and reordered timelines."""
import ast
from copy import deepcopy
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from bs4 import BeautifulSoup
from flask import Flask, g, request
import pytest


@pytest.fixture
def editor():
    stored = {'xml': '''<chapter><paragraph index="0">
        <image index="42" style="old-42" src="forty-two.png"/>
        <image index="7" style="old-7" src="seven.png" sequence_parent="42" extension_prompt="Close up"/>
        <image index="0" style="old-0" src="zero.png"/>
        </paragraph></chapter>'''}
    chapter = SimpleNamespace()
    chapter.soup = BeautifulSoup(stored['xml'], 'xml')
    chapter.get_xml = lambda: chapter.soup
    chapter.get_image = lambda index: chapter.soup.find('image', index=str(index))
    chapter.save_image = Mock(side_effect=lambda _: stored.update(xml=str(chapter.soup)))
    path = Path('src/artifact_editor/images/views.py')
    function = next(node for node in ast.parse(path.read_text()).body
                    if isinstance(node, ast.FunctionDef) and node.name == 'save_style')
    function.decorator_list = []
    scope = dict(g=g, request=request, log=logging.getLogger(__name__))
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(path), 'exec'), scope)
    app = Flask(__name__)
    app.config['TESTING'] = True
    @app.before_request
    def context():
        g.chapter = chapter
    app.add_url_rule('/images/<int:image_index>/style', view_func=scope['save_style'], methods=['PUT'])
    return SimpleNamespace(client=app.test_client(), chapter=chapter, stored=stored)


@pytest.mark.parametrize('index', [0, 7, 42])
def test_style_save_updates_only_the_requested_image_after_reload(editor, index):
    before = {image['index']: deepcopy(image.attrs) for image in editor.chapter.get_xml().find_all('image')}
    response = editor.client.put(f'/images/{index}/style', data={'style': 'watercolor'})
    assert response.status_code == 200
    reloaded = BeautifulSoup(editor.stored['xml'], 'xml')
    expected = deepcopy(before)
    expected[str(index)]['style'] = 'watercolor'
    assert {image['index']: image.attrs for image in reloaded.find_all('image')} == expected
    editor.chapter.save_image.assert_called_once_with(editor.chapter.get_image(index))


def test_deleted_image_returns_not_found_without_changing_another_image(editor):
    before = editor.stored['xml']
    response = editor.client.put('/images/999/style', data={'style': 'watercolor'})
    assert response.status_code == 404
    assert editor.stored['xml'] == before
    editor.chapter.save_image.assert_not_called()


def test_empty_style_can_restore_inherited_style_on_the_selected_image(editor):
    response = editor.client.put('/images/7/style', data={'style': ''})
    assert response.status_code == 200
    reloaded = BeautifulSoup(editor.stored['xml'], 'xml')
    assert reloaded.find('image', index='7')['style'] == ''
    assert reloaded.find('image', index='42')['style'] == 'old-42'
    assert reloaded.find('image', index='0')['style'] == 'old-0'


def test_missing_style_field_is_rejected_without_saving(editor):
    before = editor.stored['xml']
    response = editor.client.put('/images/7/style', data={})
    assert response.status_code == 400
    assert editor.stored['xml'] == before
    editor.chapter.save_image.assert_not_called()
