"""Workflow prerequisites survive reloads and invalidate stale later steps."""
from types import SimpleNamespace
import sys

from bs4 import BeautifulSoup
import pytest

import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location('artifact_editor.chapter.workflow', Path(__file__).resolve().parents[1] / 'src/artifact_editor/chapter/workflow.py')
workflow = importlib.util.module_from_spec(spec)
spec.loader.exec_module(workflow)


@pytest.fixture
def chapter(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path)))
    state_spec = importlib.util.spec_from_file_location('artifact_editor.chapter.import_state',
        Path(__file__).resolve().parents[1] / 'src/artifact_editor/chapter/import_state.py')
    state = importlib.util.module_from_spec(state_spec)
    state_spec.loader.exec_module(state)
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.import_state', state)
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.readiness', SimpleNamespace(
        has_missing_audio=lambda _: True,
        has_missing_images=lambda c: 'chapter_missing_images' not in workflow.completed_steps(c),
        video_prerequisite=lambda *a, **kw: None))
    return SimpleNamespace(chapterdir='author/book/chapter/0001', language='english',
        get_xml=lambda: BeautifulSoup('<chapter/>', 'xml'))


def test_unimported_chapter_blocks_every_preparation_action(chapter):
    for action in [*workflow.ACTIONS[1:-1], 'chapter_add_all']:
        if action == 'chapter_missing_animations':
            continue
        assert workflow.prerequisite_message(chapter, action) == 'Must split into phrases first'
    assert workflow.prerequisite_message(chapter, 'chapter_split_phrases') is None
    with pytest.raises(ValueError, match='Must split into phrases first'):
        workflow.begin_step(chapter, 'chapter_missing_characters')
    assert workflow.completed_steps(chapter) == set()


def test_legacy_text_unlocks_characters_but_does_not_guess_extraction_success(chapter):
    chapter.get_xml = lambda: BeautifulSoup('<chapter><phrase>Text</phrase></chapter>', 'xml')
    assert workflow.prerequisite_message(chapter, 'chapter_missing_characters') is None
    assert workflow.prerequisite_message(chapter, 'chapter_add_all') is None
    assert workflow.prerequisite_message(chapter, 'chapter_assign_characters') == 'Must add missing characters first'


def test_successive_steps_unlock_next_and_reruns_invalidate_later_steps(chapter):
    for position, action in enumerate(workflow.ACTIONS):
        assert workflow.prerequisite_message(chapter, action) is None
        workflow.begin_step(chapter, action)
        assert action not in workflow.completed_steps(chapter)
        workflow.complete_step(chapter, action)
        if action == 'chapter_split_phrases':
            sys.modules['artifact_editor.chapter.import_state'].remember_split(chapter, 'source')
        # Fresh chapter objects read persisted completion, including no-op steps.
        reloaded = SimpleNamespace(**vars(chapter))
        assert set(workflow.ACTIONS[:position + 1]) == workflow.completed_steps(reloaded)
    workflow.begin_step(chapter, 'chapter_assign_characters')
    assert workflow.completed_steps(chapter) == set(workflow.ACTIONS[:3])
    assert workflow.prerequisite_message(chapter, 'chapter_missing_audio') == 'Must assign characters first'
    workflow.begin_step(chapter, 'chapter_import')
    assert workflow.completed_steps(chapter) == set(workflow.ACTIONS[:3])


def test_add_all_keeps_import_and_clears_later_completion(chapter):
    for action in workflow.ACTIONS:
        workflow.complete_step(chapter, action)
    workflow.begin_step(chapter, 'chapter_add_all')
    assert workflow.completed_steps(chapter) == {'chapter_split_phrases', 'chapter_import'}
    chapter.language = 'french'
    assert workflow.completed_steps(chapter) == set()


def test_disabled_button_has_exact_hover_message_and_unlocks_after_import(monkeypatch, chapter):
    import ast
    from markupsafe import escape
    path = Path(__file__).resolve().parents[1] / 'src/artifact_editor/chapter/htmx.py'
    node = next(n for n in ast.parse(path.read_text()).body
                if isinstance(n, ast.FunctionDef) and n.name == 'missing_asset_button')
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.workflow', workflow)
    scope = {'__package__': 'artifact_editor.chapter', 'escape': escape, 'websocket_url': lambda: 'ws://localhost/ws'}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), 'exec'), scope)
    chapter.author, chapter.title, chapter.number = SimpleNamespace(name='Writer'), 'Book', 1
    def button():
        return BeautifulSoup(scope['missing_asset_button'](chapter, 'chapter_missing_characters', 'Add Missing Characters'), 'html.parser')
    blocked = button()
    assert blocked.find('wa-button').has_attr('disabled')
    assert blocked.find('wa-button')['title'] == 'Must split into phrases first'
    assert blocked.find('div')['title'] == 'Must split into phrases first'
    workflow.complete_step(chapter, 'chapter_import')
    assert not button().find('wa-button').has_attr('disabled')


def test_missing_audio_requires_assigned_characters_but_not_appearance_changes(chapter):
    for action in workflow.ACTIONS[:4]:
        workflow.complete_step(chapter, action)
    assert 'chapter_character_appearances' not in workflow.completed_steps(chapter)
    assert workflow.prerequisite_message(chapter, 'chapter_missing_audio') is None
    workflow.begin_step(chapter, 'chapter_missing_audio')
    workflow.complete_step(chapter, 'chapter_missing_audio')
    assert workflow.prerequisite_message(chapter, 'textoviva_time_align') is None
    assert workflow.prerequisite_message(chapter, 'chapter_missing_images') == 'Must process appearance changes for all characters first'


def test_missing_audio_still_requires_character_assignment(chapter):
    for action in workflow.ACTIONS[:3]:
        workflow.complete_step(chapter, action)
    assert workflow.prerequisite_message(chapter, 'chapter_missing_audio') == 'Must assign characters first'


@pytest.mark.parametrize('target', ['chapter_missing_props', 'chapter_missing_images'])
def test_visual_generation_does_not_require_missing_audio_to_finish(chapter, target):
    for action in workflow.ACTIONS[:workflow.ACTIONS.index(target)]:
        if action != 'chapter_missing_audio':
            workflow.complete_step(chapter, action)
    assert 'chapter_missing_audio' not in workflow.completed_steps(chapter)
    assert workflow.prerequisite_message(chapter, target) is None
    workflow.begin_step(chapter, target)
    workflow.complete_step(chapter, target)
    assert target in workflow.completed_steps(chapter)
    assert 'chapter_missing_audio' not in workflow.completed_steps(chapter)
    assert workflow.prerequisite_message(chapter, 'textoviva_time_align') == 'Must add missing audio first'
