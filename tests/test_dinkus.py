"""Ornaments preserve source layout without inventing narration or losing assets."""
from copy import deepcopy
import importlib.util
import sys
from pathlib import Path

from bs4 import BeautifulSoup
import pytest

from artifact_editor.dinkus import STYLES, narration_ops, source_dinkuses, sync_dinkuses
from artifact_editor.book.pages import validate_sections

spec = importlib.util.spec_from_file_location('dinkus_boundaries', Path(__import__('artifact_editor').__file__).parent / 'chapter/phrase_boundaries.py')
boundaries = importlib.util.module_from_spec(spec)
spec.loader.exec_module(boundaries)
spec = importlib.util.spec_from_file_location('artifact_editor.chapter._dinkus_test', Path(__import__('artifact_editor').__file__).parent / 'chapter/section_latex.py')
renderer = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = renderer
spec.loader.exec_module(renderer)


def sections(styles=('fleuron',)):
    return [dict(typesetting_method='plain', section_type='chapter_text', ops=[
        {'insert': 'Before.\n'},
        *[{'insert': '\n', 'attributes': {'dinkus': style}} for style in styles],
        {'insert': 'After.\n'}])]


def soup():
    return BeautifulSoup('<chapter><paragraph index="0"><image index="0"/>'
        '<phrase index="0" src="before.wav">Before.\n</phrase>'
        '<phrase index="1" src="after.wav">After.\n</phrase></paragraph></chapter>', 'xml')


def test_ornaments_roundtrip_projection_and_preserve_spoken_assets():
    document = soup()
    source = sections(STYLES)
    validate_sections(source)
    assert sync_dinkuses(document, source)
    ornaments = document.find_all('phrase', type='dinkus')
    assert [p['style'] for p in ornaments] == list(STYLES)
    assert len({p['index'] for p in document.find_all('phrase')}) == 9
    assert not sync_dinkuses(document, source)
    projected, cleaned = boundaries.phrase_projection(document, source)
    assert [item['phrase']['src'] for item in projected] == ['before.wav', 'after.wav']
    assert len(list(source_dinkuses(cleaned))) == 7
    assert all(not op.get('attributes', {}).get('dinkus') for item in projected for op in item['ops'])
    source[0]['ops'][1]['attributes']['dinkus'] = 'closing'
    assert sync_dinkuses(document, source)
    assert document.find('phrase', type='dinkus')['style'] == 'closing'
    assert document.find('phrase', index='0')['src'] == 'before.wav'


def test_source_coordinates_ignore_illustrations_and_count_unicode_characters():
    source = sections()
    source[0]['ops'].insert(0, {'insert': '[Illustration: picture]\n\n😀\n'})
    assert list(source_dinkuses(source)) == [(8, 'fleuron', 0, 35)]


def test_narration_has_a_boundary_without_ornament_formats():
    source = sections()
    original = deepcopy(source)
    operations = narration_ops(source[0]['ops'])
    assert operations[1] == {'insert': '\n\n', 'attributes': {}}
    assert source == original


def test_midphrase_insertion_requires_resplit_without_mutating_xml():
    source = sections()
    document = BeautifulSoup('<chapter><paragraph><phrase index="0">Before. After.</phrase></paragraph></chapter>', 'xml')
    original = str(document)
    with pytest.raises(ValueError, match='Split into phrases'):
        sync_dinkuses(document, source)
    assert str(document) == original


@pytest.mark.parametrize('style', ['unknown', r'bad]\\input{secrets}', False])
def test_reject_unknown_style(style):
    with pytest.raises(ValueError, match='supported dinkus'):
        validate_sections(sections([style]))


def test_reject_inline_ornament():
    source = sections()
    source[0]['ops'][1]['insert'] = 'words\n'
    with pytest.raises(ValueError, match='whole line'):
        validate_sections(source)


@pytest.mark.parametrize('method', ['plain', 'verse'])
def test_all_styles_survive_both_latex_documents(method, tmp_path):
    import shutil
    import subprocess
    source = sections(STYLES)
    source[0]['typesetting_method'] = method
    document = soup()
    sync_dinkuses(document, source)
    for latex in renderer.render_chapter_xml(document, 1600, source):
        assert 'lua-ul,froufrou' in latex
        for style in STYLES:
            assert latex.count(r'\froufrou[' + style + ']') == 1
        assert 'Before.' in latex and 'After.' in latex
        if shutil.which('lualatex'):
            (tmp_path / 'ornaments.tex').write_text(latex)
            result = subprocess.run(['lualatex', '-interaction=nonstopmode', '-halt-on-error', 'ornaments.tex'],
                                    cwd=tmp_path, capture_output=True, text=True)
            assert result.returncode == 0, result.stdout[-3000:]
            log = (tmp_path / 'ornaments.log').read_text()
            assert 'Missing character:' not in log



def test_style_update_validates_saved_source_and_only_saves_one_record(monkeypatch):
    import ast
    from types import SimpleNamespace
    from unittest.mock import Mock
    from flask import Flask, g, request
    from artifact_editor.book import pages
    source = sections()
    document = soup()
    sync_dinkuses(document, source)
    ornament = document.find('phrase', type='dinkus')
    chapter = SimpleNamespace(get_xml=lambda: document, save_phrase=Mock())
    monkeypatch.setattr(pages, 'load_sections', lambda _: source)
    path = Path(__import__('artifact_editor').__file__).parent / 'chapter/views.py'
    node = next(n for n in ast.parse(path.read_text()).body
                if isinstance(n, ast.FunctionDef) and n.name == 'update_timeline_dinkus')
    node.decorator_list = []
    scope = dict(__package__='artifact_editor.chapter', g=g, request=request)
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), 'exec'), scope)
    app = Flask(__name__)
    for style, code in [('unknown', 400), ('closing', 409), ('fleuron', 204)]:
        with app.test_request_context(method='POST', data={'style': style}):
            g.chapter = chapter
            assert scope['update_timeline_dinkus'](int(ornament['index']))[1] == code
    assert chapter.save_phrase.call_count == 1
    assert chapter.save_phrase.call_args.args[0] is ornament


def test_removing_source_ornaments_retains_spoken_phrase_indices_and_files():
    document = soup()
    source = sections(STYLES)
    sync_dinkuses(document, source)
    source[0]['ops'] = [source[0]['ops'][0], source[0]['ops'][-1]]
    assert sync_dinkuses(document, source)
    assert [(p['index'], p['src']) for p in document.find_all('phrase')] == [('0', 'before.wav'), ('1', 'after.wav')]


def test_fresh_split_installs_ornament_without_speaking_it(monkeypatch, tmp_path):
    import ast
    import html
    import json
    import logging
    import os
    import re
    from types import SimpleNamespace
    from unittest.mock import Mock
    from typing import Any
    from artifact_editor.book import pages
    source = sections()
    monkeypatch.setattr(pages, 'prepare_sections', lambda chapter, sections: sections)
    monkeypatch.setitem(sys.modules, 'artifact_editor.textoviva.workflow', SimpleNamespace(default_image_workflow=lambda *_: 'default'))
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.import_state', SimpleNamespace(
        split_fingerprint=lambda _: None, remember_split=Mock(), can_resume_import=lambda *_: False))
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.workflow', SimpleNamespace(begin_step=Mock(), complete_step=Mock()))
    path = Path(__import__('artifact_editor').__file__).parent / 'chapter/views.py'
    names = {'compress_ops', 'apply_paragraph_alignment', 'import_chapter_content'}
    nodes = [node for node in ast.parse(path.read_text()).body if isinstance(node, ast.FunctionDef) and node.name in names]
    for node in nodes:
        node.decorator_list = []
    chapter = SimpleNamespace(soup=BeautifulSoup('<chapter/>', 'xml'), language='en',
        aspect='test', title='Test', author=SimpleNamespace(name='Author'),
        get_chapterdir=lambda: 'chapter', get_paragraph_dir=lambda i: f'paragraphs/{i}',
        save_delta=Mock(), save_timeline=Mock())
    chapter.get_xml = lambda: chapter.soup
    chapter.replace_content = lambda document: setattr(chapter, 'soup', document)
    scope = dict(__package__='artifact_editor.chapter', Any=Any, json=json, html=html, os=os, re=re,
        BeautifulSoup=BeautifulSoup, log=logging.getLogger(__name__),
        const=SimpleNamespace(LIBRARY_DIR=str(tmp_path), FPS=24, DEFAULT_IMAGE_TEMPLATE='default', GEOMETRY={'test': {'TEXT_WIDTH': 100}}),
        sentence_pipeline=lambda text: SimpleNamespace(sents=[SimpleNamespace(text_with_ws=text, text=text)] if text else []),
        t=SimpleNamespace(ops_to_internal_representation=lambda ops: SimpleNamespace(render_tree=lambda **_: ''.join(op['insert'] for op in ops))),
        render_sections=renderer.render_sections, font_preamble=renderer.font_preamble,
        video_page_geometry=renderer.video_page_geometry)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), 'exec'), scope)
    assert scope['import_chapter_content'](chapter, json.dumps(source), split_only=True)
    assert [p.get_text().strip() for p in chapter.soup.find_all('phrase') if p.get('type') != 'dinkus'] == ['Before.', 'After.']
    ornaments = chapter.soup.find_all('phrase', type='dinkus')
    assert len(ornaments) == 1 and ornaments[0]['style'] == 'fleuron'
    assert ornaments[0].find_previous('phrase').get_text().strip() == 'Before.'
    assert ornaments[0].find_next('phrase').get_text().strip() == 'After.'
    rainbow = (tmp_path / 'chapter/en/chapter.rainbow.latex').read_text()
    color = (10 + 2654435 * int(ornaments[0]['index'])) % 16777216
    assert rf'\color{{B{color:X}}}\quillCardo\froufrou[fleuron]' in rainbow


def test_legacy_ornament_does_not_swallow_preceding_text():
    document = BeautifulSoup('<chapter><paragraph><phrase index="0">Before.</phrase>'
        '<phrase index="1" type="dinkus" style="fleuron"/>'
        '<phrase index="2">After.</phrase></paragraph></chapter>', 'xml')
    for latex in renderer.render_chapter_xml(document, 1600):
        assert 'Before.' in latex and 'After.' in latex
        assert r'\froufrou[fleuron]' in latex
