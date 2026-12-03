"""Stale editor tabs cannot overwrite repaired authoritative text sections."""
import ast
import importlib.util
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

from bs4 import BeautifulSoup
import flask
import pytest

from artifact_editor.book import pages


@pytest.fixture
def editor(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path)))
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.phrase_boundaries',
                        SimpleNamespace(apply_projection=Mock()))
    book = SimpleNamespace(title='Book', author=SimpleNamespace(name='Author', pretty_name='Author'), config={})
    monkeypatch.setattr(pages, 'book_for', lambda _: book)
    chapter = SimpleNamespace(get_chapterdir=lambda: 'Book/chapter/0002', language='english',
        number=2, chapter_title='A chapter', title='Book', author=book.author,
        get_xml=lambda: BeautifulSoup('<chapter><paragraph><phrase index="0">Story text.</phrase></paragraph></chapter>', 'xml'),
        save_phrases=Mock())
    path = pages.sections_path(chapter)
    path.parent.mkdir(parents=True)
    sections = [{'section_type': 'chapter_text', 'typesetting_method': 'plain', 'ops': [{'insert': 'Story text.\n'}]}]
    path.write_text(json.dumps(sections))
    source = Path('src/artifact_editor/chapter/views.py')
    node = next(n for n in ast.parse(source.read_text()).body
                if isinstance(n, ast.FunctionDef) and n.name == 'chapter_sections')
    node.decorator_list = []
    scope = dict(g=flask.g, request=flask.request, flask=flask, json=json, os=os,
                 __name__='artifact_editor.chapter.views',
                 const=SimpleNamespace(LIBRARY_DIR=str(tmp_path)),
                 t=SimpleNamespace(ops_to_internal_representation=lambda _: SimpleNamespace(render_tree=lambda **_: 'text')))
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(source), 'exec'), scope)
    app = flask.Flask(__name__)
    app.config['TESTING'] = True
    @app.before_request
    def context():
        flask.g.chapter = chapter
    app.add_url_rule('/sections', view_func=scope['chapter_sections'], methods=['GET', 'POST'])
    return SimpleNamespace(client=app.test_client(), path=path, sections=sections, chapter=chapter)


def test_stale_editor_cannot_restore_fragmented_sections_after_repair(editor):
    loaded = editor.client.get('/sections')
    old_revision = loaded.headers.get('ETag', 'old-editor')
    repaired = [dict(editor.sections[0], ops=[{'insert': 'Repaired story text.\n'}])]
    editor.path.write_text(json.dumps(repaired))
    before = editor.path.read_bytes()
    response = editor.client.post('/sections', headers={'If-Match': old_revision},
                                  data={'sections': json.dumps(editor.sections)})
    assert response.status_code == 409, 'Stale editor silently overwrites the repaired text sections'
    assert editor.path.read_bytes() == before
    editor.chapter.save_phrases.assert_not_called()


def test_old_editor_without_revision_cannot_overwrite_sections(editor):
    before = editor.path.read_bytes()
    response = editor.client.post('/sections', data={'sections': json.dumps(editor.sections)})
    assert response.status_code == 409
    assert editor.path.read_bytes() == before


def test_current_editor_can_save_explicit_section_changes_and_get_new_revision(editor):
    loaded = editor.client.get('/sections')
    revision = loaded.headers.get('ETag')
    assert revision, 'Editor load must return a revision for safe saves'
    updated = [dict(editor.sections[0], typesetting_method='verse')]
    response = editor.client.post('/sections', headers={'If-Match': revision}, data={'sections': json.dumps(updated)})
    assert response.status_code == 200
    assert response.headers['ETag'] != revision
    assert json.loads(editor.path.read_text()) == updated


def test_first_save_from_legacy_delta_also_has_a_revision(editor):
    editor.path.unlink()
    editor.chapter.load_delta = lambda: {'ops': [{'insert': 'Story text.\n'}]}
    editor.chapter.load_txt = lambda: 'Story text.\n'
    loaded = editor.client.get('/sections')
    assert loaded.status_code == 200
    response = editor.client.post('/sections', headers={'If-Match': loaded.headers['ETag']},
                                  data={'sections': json.dumps(loaded.json)})
    assert response.status_code == 200
    assert json.loads(editor.path.read_text()) == loaded.json


def test_timeline_split_does_not_create_sections_or_change_typesetting(editor, monkeypatch):
    source = Path('src/artifact_editor/chapter/phrase_boundaries.py')
    spec = importlib.util.spec_from_file_location('section_boundary_guard', source)
    boundaries = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(boundaries)
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.timeline',
                        SimpleNamespace(update_image_frames=Mock()))
    translator = SimpleNamespace(ops_to_internal_representation=lambda _: SimpleNamespace(render_tree=lambda **_: 'text'))
    monkeypatch.setitem(sys.modules, 'ncdeltaprocess',
                        SimpleNamespace(TranslatorQuillJS=lambda: translator))
    chapter = editor.chapter
    chapter.soup = chapter.get_xml()
    chapter.get_xml = lambda: chapter.soup
    chapter.save_timeline = Mock()
    original = editor.path.read_bytes()
    boundaries.save_boundary_change(chapter, 0, 'split', 1)
    assert [p.get_text().strip() for p in chapter.soup.find_all('phrase')] == ['Story', 'text.']
    assert editor.path.read_bytes() == original
    assert all(p['typesetting_method'] == 'plain' for p in chapter.soup.find_all('phrase'))
