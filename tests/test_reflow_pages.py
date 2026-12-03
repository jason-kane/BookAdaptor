"""Paragraph reflow preserves authored book and chapter page layout."""
import ast
from copy import deepcopy
import json
import os
from pathlib import Path
from types import SimpleNamespace

import flask


def test_reflow_changes_body_only_and_keeps_page_operations(tmp_path):
    page_ops = [
        {'insert': 'Title', 'attributes': {'bold': True}},
        {'insert': '\n\n', 'attributes': {'align': 'center'}},
        {'insert': 'by ', 'attributes': {'italic': True}},
        {'insert': '\n', 'attributes': {'align': 'center'}},
        {'insert': 'Author'},
        {'insert': '\n\n\n', 'attributes': {'align': 'center'}},
    ]
    sections = [
        dict(section_type=role, typesetting_method='plain', ops=deepcopy(page_ops))
        for role in ('book_page', 'chapter_page')
    ] + [dict(section_type='chapter_text', typesetting_method='plain', ops=[
        {'insert': 'First line'}, {'insert': '\n'},
        {'insert': 'second line\n\n\nNext paragraph\n', 'attributes': {'italic': True}},
    ])]
    before = deepcopy(sections)
    path = tmp_path / 'chapter' / 'english' / 'chapter.sections.json'
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(sections))
    source = Path(__file__).parents[1] / 'src/artifact_editor/chapter/views.py'
    node = next(n for n in ast.parse(source.read_text()).body
                if isinstance(n, ast.FunctionDef) and n.name == 'reflow_paragraphs')
    node.decorator_list = []
    scope = dict(os=os, json=json, flask=flask, g=flask.g,
                 const=SimpleNamespace(LIBRARY_DIR=str(tmp_path)))
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(source), 'exec'), scope)
    app = flask.Flask(__name__)
    with app.test_request_context(method='PUT'):
        flask.g.chapter = SimpleNamespace(get_chapterdir=lambda: 'chapter', language='english')
        response = scope['reflow_paragraphs']()
    assert response.status_code == 200
    result = json.loads(path.read_text())
    assert result[:2] == before[:2]
    assert result[2]['ops'] == [
        {'insert': 'First line'}, {'insert': ' '},
        {'insert': 'second line\n\nNext paragraph\n', 'attributes': {'italic': True}},
    ]


def test_reflow_preserves_consecutive_dinkus_lines(tmp_path):
    operations = [
        {'insert': 'First\nsecond\n\n'},
        {'insert': '\n\n', 'attributes': {'dinkus': 'fleuron'}},
        {'insert': '\nAfter\nline\n'},
    ]
    sections = [dict(section_type='chapter_text', typesetting_method='plain', ops=operations)]
    path = tmp_path / 'chapter/english/chapter.sections.json'
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(sections))
    source = Path(__file__).parents[1] / 'src/artifact_editor/chapter/views.py'
    node = next(n for n in ast.parse(source.read_text()).body
                if isinstance(n, ast.FunctionDef) and n.name == 'reflow_paragraphs')
    node.decorator_list = []
    scope = dict(os=os, json=json, flask=flask, g=flask.g,
                 const=SimpleNamespace(LIBRARY_DIR=str(tmp_path)))
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(source), 'exec'), scope)
    with flask.Flask(__name__).test_request_context(method='PUT'):
        flask.g.chapter = SimpleNamespace(get_chapterdir=lambda: 'chapter', language='english')
        assert scope['reflow_paragraphs']().status_code == 200
    result = json.loads(path.read_text())[0]['ops']
    assert result[0]['insert'] == 'First second\n\n'
    assert result[1] == operations[1]
    assert result[2]['insert'] == '\nAfter line\n'
