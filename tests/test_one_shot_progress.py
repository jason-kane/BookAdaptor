"""Exercise orchestration without model requests or generated assets."""
import ast
from contextlib import nullcontext
from pathlib import Path
import sys
from threading import Lock
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.mark.parametrize("six_shooter, cast", [(False, False), (False, True), (True, False)])
def test_asset_steps_report_progress_and_complete_correct_milestones(monkeypatch, six_shooter, cast):
    completed = []
    calls = []

    def operation(name):
        def run(*args, **kwargs):
            calls.append(name)
            if kwargs.get('progress'):
                kwargs['progress'](50, 'detail')
            return {'failures': []}
        return run

    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director_media', SimpleNamespace(
        generate_missing_media=lambda chapter, kind, progress=None: getattr(chapter.textoviva,
            'generate_missing_images' if kind == 'image' else 'generate_missing_animations')(
                progress=progress, **({'regenerate_insufficient': True} if kind == 'animation' else {}))))
    modules = {
        'artifact_editor.chapter.cast': {'prepare': operation('cast')},
        'artifact_editor.characters.characters': {
            'extract_characters': operation('characters'),
            'assign_phrase_speakers': operation('speakers'),
            'extract_all_description_timelines': operation('appearances')},
        'artifact_editor.props.props': {'extract_props': operation('props')},
        'artifact_editor.images.images': {'generate_missing_metadata': operation('metadata')},
        'artifact_editor.chapter.director_changes': {'prepare_and_process': operation('director')},
        'artifact_editor.images.source_layout': {'prepare_chapter_sources': Mock()},
        'artifact_editor.phrases.phrases': {'generate_all_audio': operation('audio')},
        'artifact_editor.chapter.timeline': {'place_image_slots': operation('slots')},
        'artifact_editor.chapter.workflow': {'complete_step': lambda chapter, action: completed.append(action)},
        'gpu_tasks': {'task_label': lambda label: nullcontext()},
    }
    for name, attributes in modules.items():
        module = ModuleType(name)
        module.__dict__.update(attributes)
        monkeypatch.setitem(sys.modules, name, module)
    source = Path('src/websocket/server.py').read_text()
    function = next(n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == 'run_chapter_add_all')
    namespace = {'Lock': Lock}
    exec(compile(ast.Module(body=[function], type_ignores=[]), '<workflow>', 'exec'), namespace)
    chapter = SimpleNamespace(textoviva=SimpleNamespace(
        generate_missing_images=operation('images'),
        generate_missing_animations=operation('animations')))
    report = Mock()
    saved = set()
    def checkpoint(name, operation):
        if name not in saved:
            operation()
            saved.add(name)
    namespace['run_chapter_add_all'](chapter, report, step_offset=1, total_steps=13 if cast else 12, include_cast=cast,
        include_director=not six_shooter, checkpoint=checkpoint if six_shooter or cast else None)
    assert completed == ['chapter_missing_characters', 'chapter_assign_characters',
                         'chapter_character_appearances', 'chapter_missing_audio',
                         'chapter_place_image_slots', 'chapter_missing_props',
                         'chapter_missing_metadata', 'chapter_missing_images',
                         'chapter_missing_animations']
    if six_shooter:
        assert 'director' not in calls  # Six Shooter owns its exact six passes.
        assert len(saved) == 9
    elif cast:
        assert calls[-4:] == ['director', 'cast', 'images', 'animations']
        assert 'cast' in saved
    else:
        assert calls[-3:] == ['director', 'images', 'animations']
    assert calls.index('speakers') < calls.index('audio')
    updates = [call.args for call in report.call_args_list]
    assert updates[0] == (0, f'[2/{13 if cast else 12}] Adding missing characters')
    assert updates[-1] == (100, f'[{10 if six_shooter else 11 + cast}/{13 if cast else 12}] Generating missing animations complete')
    assert any(f'[3/{13 if cast else 12}] Assigning characters — detail' == message for _, message in updates)
    assert [percent for percent, _ in updates] == sorted(percent for percent, _ in updates)


def test_one_shot_uses_cpu_coordinator_instead_of_gpu_queue():
    import json
    from task_queue import enqueue_task, VIDEO_QUEUE, RENDER_QUEUE

    client = Mock()
    enqueue_task(client, VIDEO_QUEUE, {
        'job_id': 'one-shot-routing', 'action': 'textoviva_one_shot'})
    queue, payload = client.lpush.call_args.args
    task = json.loads(payload)
    assert queue == RENDER_QUEUE
    assert task['execution_queue'] == 'render'
    assert task['provider'] == 'none'
    status = client.hset.call_args.kwargs['mapping']
    assert status['state'] == 'queued'
    assert status['action'] == 'textoviva_one_shot'


def test_six_shooter_uses_durable_cpu_coordinator():
    import json
    from task_queue import enqueue_task, VIDEO_QUEUE, RENDER_QUEUE
    client = Mock()
    enqueue_task(client, VIDEO_QUEUE, dict(job_id='six-shooter-routing', action='textoviva_six_shooter'))
    queue, payload = client.lpush.call_args.args
    assert queue == RENDER_QUEUE
    assert json.loads(payload)['execution_queue'] == 'render'
    assert client.hset.call_args.kwargs['mapping']['action'] == 'textoviva_six_shooter'
