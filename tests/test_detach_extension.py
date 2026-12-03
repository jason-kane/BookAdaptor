"""Detaching a still preserves its media, timing and dependent source branches."""
import ast
import html
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

from bs4 import BeautifulSoup
import flask
import pytest

from artifact_editor.images.extensions import detach_extension, selected_segment, sequence_root


def make_chapter(xml):
    soup = BeautifulSoup(xml, 'xml')
    return SimpleNamespace(get_xml=lambda: soup, get_image=lambda index: soup.find('image', index=str(index)),
                           save_timeline=Mock(), load_xml=Mock(), speakers=lambda: {})


def test_detach_splits_only_descendants_and_preserves_all_media_and_phrases():
    chapter = make_chapter('''<chapter><paragraph index="0">
        <image index="1" sequence_seed="123" src="base.png"/>
        <image index="2" sequence_parent="1" extension_source_image="1" extension_seed="34"
            extension_prompt="Replace" extension_source_signature="old" workflow_image_template="extend"
            auto_visual_plan="1" auto_visual_signature="old" auto_extension_policy="old"
            src="chosen.png" animated_src="chosen.mp4" animation_prompt="Move" frames="25"/>
        <phrase index="0" duration="1" frames="25">Hello</phrase>
        <image index="3" sequence_parent="1" src="child.png"/>
        <image index="4" sequence_parent="1" extension_source_image="1" src="sibling.png"/>
        <image index="5" sequence_parent="1" src="sibling-child.png"/>
        </paragraph></chapter>''')
    soup = chapter.get_xml()
    phrases = [str(p) for p in soup.find_all('phrase')]
    media = [{k: i.get(k) for k in ('index', 'src', 'animated_src', 'animation_prompt', 'frames')}
             for i in soup.find_all('image')]
    image = detach_extension(chapter, 2, 't2i.normal')
    assert not image.has_attr('sequence_parent')
    assert not any(key.startswith('extension_') for key in image.attrs)
    assert not any(key.startswith('auto_') for key in image.attrs)
    assert image['workflow_image_template'] == 't2i.normal'
    assert image['sequence_seed'] == '123'
    assert sequence_root(chapter.get_image(3)) == '2'
    assert selected_segment(chapter, chapter.get_image(3)) is image
    assert sequence_root(chapter.get_image(4)) == sequence_root(chapter.get_image(5)) == '1'
    assert selected_segment(chapter, chapter.get_image(4)) is chapter.get_image(1)
    assert selected_segment(chapter, chapter.get_image(5)) is chapter.get_image(4)
    assert [str(p) for p in soup.find_all('phrase')] == phrases
    assert [{k: i.get(k) for k in ('index', 'src', 'animated_src', 'animation_prompt', 'frames')}
            for i in soup.find_all('image')] == media
    chapter.save_timeline.assert_called_once()


def test_detach_last_extension_removes_sequence_and_preserves_custom_workflow():
    chapter = make_chapter('<chapter><image index="1" sequence_seed="1"/>'
                           '<image index="2" sequence_parent="1" workflow_image_template="t2i.custom"/></chapter>')
    image = detach_extension(chapter, 2, 't2i.normal')
    assert not chapter.get_image(1).has_attr('sequence_seed')
    assert not image.has_attr('sequence_seed')
    assert image['workflow_image_template'] == 't2i.custom'
    before = str(chapter.get_xml())
    with pytest.raises(ValueError, match='Choose an extension'):
        detach_extension(chapter, 2, 't2i.normal')
    assert str(chapter.get_xml()) == before


def test_detach_route_refreshes_timeline_and_reopens_image(monkeypatch):
    chapter = make_chapter('<chapter><image index="1"/><image index="2" sequence_parent="1"/></chapter>')
    cache = SimpleNamespace(clear=Mock())
    monkeypatch.setitem(sys.modules, 'artifact_editor.cache', SimpleNamespace(cache=cache))
    monkeypatch.setitem(sys.modules, 'artifact_editor.textoviva.workflow',
                        SimpleNamespace(default_image_workflow=lambda *_: 't2i.normal'))
    path = Path(__file__).parents[1] / 'src/artifact_editor/chapter/views.py'
    node = next(n for n in ast.parse(path.read_text()).body
                if isinstance(n, ast.FunctionDef) and n.name == 'detach_timeline_extension')
    node.decorator_list = []
    scope = dict(g=SimpleNamespace(chapter=chapter), const=SimpleNamespace(DEFAULT_IMAGE_TEMPLATE='default'),
                 flask=flask, html=html, json=json, render_template=Mock(return_value='timeline'))
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), 'exec'), scope)
    with flask.Flask(__name__).app_context():
        response = scope['detach_timeline_extension'](2)
    assert response.get_data(as_text=True) == 'timeline'
    assert json.loads(response.headers['HX-Trigger-After-Settle']) == {'chapter:image-detached': {'index': '2'}}
    cache.clear.assert_called_once()
