"""Phrase segmentation survives every later import failure until explicit reset."""
import ast
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

from bs4 import BeautifulSoup
import pytest

ROOT = Path(__file__).parents[1]


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location('artifact_editor.chapter.import_state',
        ROOT / 'src/artifact_editor/chapter/import_state.py')
    state = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(state)
    monkeypatch.setitem(sys.modules, spec.name, state)
    reset_spec = importlib.util.spec_from_file_location('artifact_editor.chapter.director_reset',
        ROOT / 'src/artifact_editor/chapter/director_reset.py')
    reset = importlib.util.module_from_spec(reset_spec)
    reset_spec.loader.exec_module(reset)
    monkeypatch.setitem(sys.modules, reset_spec.name, reset)
    projection_spec = importlib.util.spec_from_file_location('artifact_editor.chapter.phrase_boundaries',
        ROOT / 'src/artifact_editor/chapter/phrase_boundaries.py')
    projection = importlib.util.module_from_spec(projection_spec)
    projection_spec.loader.exec_module(projection)
    monkeypatch.setitem(sys.modules, projection_spec.name, projection)
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path)))
    sections = [{'section_type': 'chapter_text', 'typesetting_method': 'plain',
                 'ops': [{'insert': 'Keep the saved phrase.\n'}]}]
    soup = BeautifulSoup('<chapter><paragraph><phrase index="0">Keep the saved phrase.</phrase></paragraph></chapter>', 'xml')
    chapter = SimpleNamespace(language='english', chapterdir='Author/Book/chapter/0001',
        get_chapterdir=lambda: 'Author/Book/chapter/0001', get_xml=lambda: soup,
        replace_content=Mock(), save_timeline=Mock())
    chapter.replace_content.side_effect = lambda value: setattr(chapter, 'get_xml', lambda: value)
    monkeypatch.setitem(sys.modules, 'artifact_editor.book.pages', SimpleNamespace(
        load_sections=lambda _: sections, prepare_sections=lambda c, sections: sections,
        validate_sections=lambda s: s))
    monkeypatch.setitem(sys.modules, 'artifact_editor.textoviva.workflow',
                        SimpleNamespace(default_image_workflow=Mock()))
    workflow = SimpleNamespace(begin_step=Mock(), complete_step=Mock(), _path=lambda c: state._path(c).with_name('workflow.json'),
                               _save=lambda p, done: p.write_text(json.dumps({'completed': list(done)})))
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.workflow', workflow)
    invalidate = Mock()
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.media_invalidation',
                        SimpleNamespace(invalidate_chapter_video=invalidate))
    path = ROOT / 'src/artifact_editor/chapter/views.py'
    node = next(n for n in ast.parse(path.read_text()).body
                if isinstance(n, ast.FunctionDef) and n.name == 'import_chapter_content')
    scope = dict(__package__='artifact_editor.chapter', BeautifulSoup=BeautifulSoup,
                 json=json, os=__import__('os'), const=sys.modules['const'],
                 sentence_pipeline=Mock(side_effect=AssertionError('NLP must not repeat')),
                 enqueue_typesetting=Mock(), finish_chapter_import=Mock(return_value=True))
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), 'exec'), scope)
    fingerprint = hashlib.sha256(json.dumps(sections, ensure_ascii=False, sort_keys=True,
                                           separators=(',', ':')).encode()).hexdigest()
    state.remember_split(chapter, fingerprint)
    return SimpleNamespace(state=state, chapter=chapter, sections=sections, scope=scope,
                           fingerprint=fingerprint, invalidate=invalidate)


def test_split_is_reused_without_typesetting_or_planning(prepared):
    p = prepared
    assert p.scope['import_chapter_content'](p.chapter, split_only=True) is False
    p.scope['sentence_pipeline'].assert_not_called()
    p.scope['enqueue_typesetting'].assert_not_called()
    p.scope['finish_chapter_import'].assert_not_called()


def test_split_revision_tracks_persisted_split(prepared):
    p = prepared
    assert p.state.split_revision(p.chapter)
    p.state.split_path(p.chapter).unlink()
    assert p.state.split_revision(p.chapter) is None
    p.state.remember_split(p.chapter, p.fingerprint)
    assert p.state.split_revision(p.chapter)


@pytest.mark.parametrize('failure', ['enqueue_typesetting', 'finish_chapter_import'])
def test_failed_import_can_retry_without_splitting_even_after_timeline_edit(prepared, failure):
    p = prepared
    p.scope[failure].side_effect = ValueError('Later stage failed')
    with pytest.raises(ValueError, match='Later stage failed'):
        p.scope['import_chapter_content'](p.chapter, require_split=True)
    assert p.state.split_fingerprint(p.chapter) == p.fingerprint
    p.chapter.get_xml().phrase['speaker'] = 'Mel'
    p.scope[failure].side_effect = None
    p.scope['import_chapter_content'](p.chapter, require_split=True)
    p.scope['sentence_pipeline'].assert_not_called()
    assert p.chapter.get_xml().phrase['speaker'] == 'Mel'


def test_changed_source_requires_explicit_reset(prepared):
    p = prepared
    p.sections[0]['ops'][0]['insert'] += 'New words.'
    with pytest.raises(ValueError, match='Remove all Phrases'):
        p.scope['import_chapter_content'](p.chapter, split_only=True)
    p.scope['sentence_pipeline'].assert_not_called()


def test_formatting_edits_reuse_the_existing_words(prepared):
    p = prepared
    p.sections[0]['ops'][0]['attributes'] = {'bold': True}
    p.scope['import_chapter_content'](p.chapter, split_only=True)
    assert p.state.split_fingerprint(p.chapter) != p.fingerprint
    p.scope['sentence_pipeline'].assert_not_called()


def test_legacy_matching_phrases_are_adopted_without_splitting(prepared):
    p = prepared
    p.state.split_path(p.chapter).unlink()
    p.scope['import_chapter_content'](p.chapter, split_only=True)
    assert p.state.split_fingerprint(p.chapter) == p.fingerprint
    p.scope['sentence_pipeline'].assert_not_called()
    p.scope['enqueue_typesetting'].assert_not_called()


def test_import_requires_split_and_reset_retains_source(prepared):
    p = prepared
    directory = p.state.split_path(p.chapter).parent
    source = directory / 'chapter.sections.json'
    source.write_text(json.dumps(p.sections))
    preview = directory / 'chapter.rainbow-1.png'
    preview.touch()
    image = p.chapter.get_xml().new_tag('image', index='3', src='keep.png')
    p.chapter.get_xml().paragraph.insert(0, image)
    p.state.remember_prepared_import(p.chapter, p.fingerprint)
    p.state.remove_all_phrases(p.chapter)
    assert p.chapter.get_xml().find('phrase') is None
    assert p.chapter.get_xml().image['src'] == 'keep.png'
    assert p.state.split_fingerprint(p.chapter) is None
    assert not p.state._path(p.chapter).exists()
    assert not preview.exists()
    assert json.loads(source.read_text()) == p.sections
    assert json.loads((directory / 'workflow.json').read_text()) == {'completed': []}
    p.invalidate.assert_called_once_with(p.chapter)
    with pytest.raises(ValueError, match='Split into phrases first'):
        p.scope['import_chapter_content'](p.chapter, require_split=True)
    p.scope['sentence_pipeline'].assert_not_called()


def test_phrase_removal_clears_director_work_but_noop_split_preserves_it(prepared):
    p = prepared
    directory = p.state.split_path(p.chapter).parent
    media = directory / 'director-media.json'
    media.write_text(json.dumps({'pending': {'3': {'animation': True}}, 'scenes': {}}))
    p.scope['import_chapter_content'](p.chapter, split_only=True)
    assert json.loads(media.read_text())['pending']
    p.state.remove_all_phrases(p.chapter)
    assert json.loads(media.read_text())['pending'] == {}
    assert (directory / 'director-changes-generation.json').exists()
