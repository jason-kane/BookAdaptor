"""Six Shooter keeps successful work and retries only the interrupted stage."""
import importlib.util
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import ANY, Mock

import pytest


@pytest.fixture
def shooter(tmp_path, monkeypatch):
    name = 'artifact_editor.chapter.six_shooter'
    spec = importlib.util.spec_from_file_location(name, Path(__file__).parents[1] / 'src/artifact_editor/chapter/six_shooter.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, 'path', lambda chapter: tmp_path / 'six-shooter.json')
    loop_state = {}
    def start(chapter, **kwargs):
        if not kwargs.get('resume'):
            loop_state.update(id='loop', status='queued', round=0, rounds=kwargs['rounds'])
        return dict(loop_state), True
    def run(*args, **kwargs):
        loop_state.update(status='complete', round=loop_state['rounds'])
        return dict(loop_state)
    loop = SimpleNamespace(read=lambda c: dict(loop_state), start=Mock(side_effect=start),
                           run=Mock(side_effect=run), ACTIVE={'running', 'queued'}, _update=Mock())
    package = ModuleType('artifact_editor.chapter')
    package.director_loop = loop
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter', package)
    operations = {}
    for suffix, functions in {
        'sound_effects': ['generate_missing_sounds'],
        'director_balance': ['plan', 'apply', 'split_plan'],
        'views': ['import_chapter_content'], 'typesetting': ['enqueue_typesetting'],
        'workflow': ['begin_step', 'complete_step'],
        'director_media': ['rebuild_director_media', 'generate_missing_media'],
    }.items():
        mod = ModuleType('artifact_editor.chapter.' + suffix)
        for function in functions:
            operations[function] = Mock()
            setattr(mod, function, operations[function])
        monkeypatch.setitem(sys.modules, mod.__name__, mod)
    operations['split_plan'].return_value = None
    operations['plan'].return_value = None
    operations['rerender_chapter'] = Mock()
    monkeypatch.setitem(sys.modules, 'artifact_editor.textoviva.jobs', SimpleNamespace(rerender_chapter=operations['rerender_chapter']))
    assets = Mock(side_effect=lambda chapter, progress, **kw: kw['checkpoint']('audio', operations.setdefault('audio', Mock())))
    return module, loop, operations, assets


def test_failure_resumes_render_without_reimporting_or_repeating_director(shooter):
    module, loop, operations, assets = shooter
    chapter = SimpleNamespace(textoviva=Mock(), images=lambda: [])
    operations['rerender_chapter'].side_effect = [ValueError('encoder stopped'), None]
    task = dict(job_id='first', sections='original text')
    with pytest.raises(ValueError, match='encoder'):
        module.run(chapter, task, assets, Mock())
    assert module.read(chapter)['phase'] == 'video'
    assert module.read(chapter)['status'] == 'paused'
    module.run(chapter, dict(job_id='retry', sections='later browser edits'), assets, Mock())
    assert module.read(chapter)['status'] == 'complete'
    loop.start.assert_called_once_with(chapter, rounds=6)
    loop.run.assert_called_once()
    operations['import_chapter_content'].assert_called_once_with(chapter, sections_json='original text', progress=ANY)
    operations['audio'].assert_called_once()
    chapter.textoviva.prepare_missing_image_prompts.assert_called_once()
    chapter.textoviva.generate_missing_animations.assert_called_once()
    operations['rebuild_director_media'].assert_called_once()
    assert operations['rerender_chapter'].call_count == 2


def test_failure_in_asset_preparation_retries_that_stage(shooter):
    module, loop, operations, assets = shooter
    chapter = SimpleNamespace(textoviva=Mock(), images=lambda: [])
    operations['audio'] = Mock(side_effect=[RuntimeError('audio unavailable'), None])
    with pytest.raises(RuntimeError):
        module.run(chapter, dict(job_id='first'), assets, Mock())
    loop.run.assert_not_called()
    module.run(chapter, dict(job_id='retry'), assets, Mock())
    assert operations['audio'].call_count == 2
    operations['enqueue_typesetting'].assert_called_once()
    loop.run.assert_called_once()


def test_rebuild_records_group_warning_and_continues(shooter):
    module, _, operations, assets = shooter
    chapter = SimpleNamespace(textoviva=Mock(), images=lambda: [])
    def rebuild(chapter, progress, on_plural_warning):
        on_plural_warning(4, 'Only one visible snake')
    operations['rebuild_director_media'].side_effect = rebuild
    module.run(chapter, dict(job_id='test'), assets, Mock())
    assert module.read(chapter)['cast_warnings'] == {'4': 'Only one visible snake'}
    operations['rerender_chapter'].assert_called_once()


def test_resolve_missing_sounds_before_rebuild_on_resume(shooter):
    module, loop, operations, assets = shooter
    chapter = SimpleNamespace(textoviva=Mock(), images=lambda: [])
    operations['generate_missing_sounds'].side_effect = [ValueError('Needs a description'), None]
    with pytest.raises(ValueError, match='description'):
        module.run(chapter, dict(job_id='first'), assets, Mock())
    operations['rebuild_director_media'].assert_not_called()
    module.run(chapter, dict(job_id='retry'), assets, Mock())
    assert operations['generate_missing_sounds'].call_count == 2
    loop.run.assert_called_once()
    operations['rebuild_director_media'].assert_called_once()


@pytest.mark.parametrize('action', ['textoviva_six_shooter', 'textoviva_score'])
def test_h3_reviews_drafts_before_rendering_even_on_resume(shooter, action):
    module, loop, operations, assets = shooter
    chapter = SimpleNamespace(textoviva=Mock())
    task = dict(job_id='first', action=action)
    chapter.textoviva.generate_missing_animations.side_effect = [RuntimeError('interrupted'), None]
    with pytest.raises(RuntimeError, match='interrupted'):
        module.run(chapter, task, assets, Mock())
    loop.run.assert_not_called()
    module.run(chapter, dict(task, job_id='retry'), assets, Mock())
    chapter.textoviva.generate_missing_images.assert_not_called()
    assert chapter.textoviva.generate_missing_animations.call_args.kwargs['prepare_prompts_only']
    operations['audio'].assert_called_once()
    loop.run.assert_called_once()


def test_score_runs_twenty_passes_before_render(shooter):
    module, loop, operations, assets = shooter
    chapter = SimpleNamespace(textoviva=Mock(), images=lambda: [])
    module.run(chapter, dict(job_id='score', action='textoviva_score'), assets, Mock())
    loop.start.assert_called_once_with(chapter, rounds=20)
    assert module.read(chapter)['status'] == 'complete'
    operations['rerender_chapter'].assert_called_once()


def test_resume_restores_deleted_slots_before_director(shooter, monkeypatch):
    from bs4 import BeautifulSoup
    module, _, operations, _ = shooter
    soup = BeautifulSoup('<chapter><phrase/></chapter>', 'xml')
    chapter = SimpleNamespace(images=lambda: soup.find_all('image'), get_xml=lambda: soup, textoviva=Mock())
    plan = SimpleNamespace(add_visual_beats=Mock(), pace_visual_beats=Mock(), configure_sequences=Mock())
    monkeypatch.setitem(sys.modules, 'artifact_editor.images.import_sequences', plan)
    module.save(chapter, dict(status='paused', rounds=20, completed=[
        'import', 'chapter_missing_audio', 'chapter_place_image_slots', 'chapter_missing_metadata']))
    calls = []
    def assets(chapter, report, checkpoint, **kwargs):
        for step in ('chapter_missing_audio', 'chapter_place_image_slots', 'chapter_missing_metadata'):
            checkpoint(step, lambda: calls.append(step))
    module.run(chapter, dict(job_id='resume', action='textoviva_score'), assets, Mock())
    operations['import_chapter_content'].assert_not_called()
    plan.pace_visual_beats.assert_called_once_with(soup, use_timing=False)
    assert calls == ['chapter_place_image_slots', 'chapter_missing_metadata']


def test_score_balances_sound_after_generation_and_before_full_rebuild(shooter):
    module, loop, operations, assets = shooter
    chapter = SimpleNamespace(textoviva=Mock())
    order = []
    operations['generate_missing_sounds'].side_effect = lambda *_: order.append('sounds')
    operations['plan'].side_effect = [dict(revision='latest', rows=[{}]), None]
    operations['apply'].side_effect = lambda *_: order.append('balance')
    operations['rebuild_director_media'].side_effect = lambda *a, **kw: order.append('rebuild')
    operations['rerender_chapter'].side_effect = [RuntimeError('interrupted'), None]
    task = dict(action='textoviva_score', job_id='first')
    with pytest.raises(RuntimeError, match='interrupted'):
        module.run(chapter, task, assets, Mock())
    module.run(chapter, dict(task, job_id='retry'), assets, Mock())
    operations['apply'].assert_called_once_with(chapter, 'latest')
    assert order == ['sounds', 'balance', 'rebuild', 'sounds']
    loop.run.assert_called_once()


def test_extra_review_only_once_before_rebuild_on_oversized_sequence(shooter):
    module, loop, operations, assets = shooter
    chapter = SimpleNamespace(textoviva=Mock())
    operations['split_plan'].side_effect = [dict(revision='old', bases=['11']), None, None, None]
    loop.extend_completed = Mock(side_effect=lambda c, identity, rounds:
                                 loop.start(c, rounds=rounds)[0])
    operations['rebuild_director_media'].side_effect = [RuntimeError('interrupted'), None]
    task = dict(action='textoviva_score', job_id='first')
    with pytest.raises(RuntimeError, match='interrupted'):
        module.run(chapter, task, assets, Mock())
    module.run(chapter, dict(task, job_id='retry'), assets, Mock())
    loop.extend_completed.assert_called_once_with(chapter, 'loop', 21)
    assert loop.run.call_count == 2
    operations['apply'].assert_called_once_with(chapter, 'old', split=True)
    operations['rerender_chapter'].assert_called_once()
