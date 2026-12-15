"""Exercise Add All orchestration without loading models or generating assets."""
import ast
from contextlib import nullcontext
from pathlib import Path
from threading import Lock
from types import SimpleNamespace
from unittest.mock import Mock
import sys

import pytest


def run_pipeline(monkeypatch, failures=(), director_error=False):
    path = Path(__file__).resolve().parents[1] / 'src/websocket/server.py'
    tree = ast.parse(path.read_text())
    branch = next(n for n in ast.walk(tree) if isinstance(n, ast.If)
                  and ast.unparse(n.test) == "task.get('action') == 'chapter_add_all'")
    function = ast.FunctionDef(name='run', args=ast.arguments(posonlyargs=[], args=[],
        kwonlyargs=[], kw_defaults=[], defaults=[]), body=branch.body, decorator_list=[])
    calls = []
    def operation(name, result=None):
        def perform(*args, **kwargs):
            calls.append((name, kwargs))
            if name == 'director' and director_error:
                raise ValueError('Director found unresolved narrative errors')
            if kwargs.get('progress'):
                kwargs['progress'](50, name)
            return result
        return perform
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters.characters', SimpleNamespace(
        extract_characters=operation('characters'), assign_phrase_speakers=operation('assign'),
        extract_all_description_timelines=operation('appearances', {'failures': failures})))
    monkeypatch.setitem(sys.modules, 'artifact_editor.props.props', SimpleNamespace(extract_props=operation('props')))
    monkeypatch.setitem(sys.modules, 'artifact_editor.images.images', SimpleNamespace(generate_missing_metadata=operation('metadata')))
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director_changes', SimpleNamespace(prepare_and_process=operation('director')))
    monkeypatch.setitem(sys.modules, 'artifact_editor.images.source_layout', SimpleNamespace(prepare_chapter_sources=Mock()))
    monkeypatch.setitem(sys.modules, 'artifact_editor.phrases.phrases', SimpleNamespace(generate_all_audio=operation('audio')))
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.timeline', SimpleNamespace(place_image_slots=operation('slots')))
    import importlib.util
    spec = importlib.util.spec_from_file_location('test_workflow_stages', path.parents[1] / 'artifact_editor/chapter/workflow.py')
    workflow = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(workflow)
    ACTIONS = workflow.ACTIONS
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.workflow', SimpleNamespace(ACTIONS=ACTIONS, complete_step=Mock()))
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director_media', SimpleNamespace(
        generate_missing_media=lambda chapter, kind, progress=None: getattr(chapter.textoviva,
            'generate_missing_images' if kind == 'image' else 'generate_missing_animations')(
                progress=progress, **({'regenerate_insufficient': True} if kind == 'animation' else {}))))
    monkeypatch.setitem(sys.modules, 'gpu_tasks', SimpleNamespace(task_label=lambda _: nullcontext()))
    progress = Mock()
    scope = dict(chapter=SimpleNamespace(textoviva=SimpleNamespace(
        generate_missing_images=operation('images'), generate_missing_animations=operation('animations'))),
        client=object(), job_id='test', report_progress=progress, Lock=Lock)
    helper = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'run_chapter_add_all')
    exec(compile(ast.fix_missing_locations(ast.Module(body=[helper, function], type_ignores=[])), str(path), 'exec'), scope)
    return scope['run'], calls, progress


def test_add_all_prepares_all_assets_in_order_without_assembling_video(monkeypatch):
    run, calls, progress = run_pipeline(monkeypatch)
    run()
    assert [name for name, _ in calls] == [
        'characters', 'assign', 'appearances', 'audio', 'slots', 'props', 'metadata', 'director', 'images', 'animations']
    animation_calls = [options for name, options in calls if name == 'animations']
    assert len(animation_calls) == 1
    assert 'prepare_prompts_only' not in animation_calls[0]
    options = dict(calls)
    assert options['assign']['reassign_all'] is True
    assert options['audio']['force'] is False
    assert options['audio']['batch'] is True
    assert not options['metadata'].get('skip_existing_images', False)
    assert options['animations']['regenerate_insufficient'] is True
    percentages = [call.args[2] for call in progress.call_args_list]
    assert percentages == sorted(percentages)
    assert percentages[-1] == 100
    assert progress.call_args.args[-1] == 'complete'
    assert 'separately' in progress.call_args.args[-2]


def test_appearance_failure_stops_before_audio_and_does_not_report_success(monkeypatch):
    run, calls, progress = run_pipeline(monkeypatch, failures=['Jack: model failed'])
    with pytest.raises(RuntimeError, match='Jack: model failed'):
        run()
    assert [name for name, _ in calls] == ['characters', 'assign', 'appearances']
    assert all(call.args[-1] != 'complete' for call in progress.call_args_list)


def test_unresolved_director_review_stops_before_any_visual_generation(monkeypatch):
    run, calls, progress = run_pipeline(monkeypatch, director_error=True)
    with pytest.raises(ValueError, match='unresolved narrative errors'):
        run()
    assert calls[-1][0] == 'director'
    assert not any(name in {'images', 'animations'} for name, _ in calls)
