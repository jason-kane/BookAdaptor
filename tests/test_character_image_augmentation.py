"""Image evidence is reusable after description edits, rather than a permanent skip."""
import ast
from copy import deepcopy
import hashlib
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

from flask import Flask, g, request
import pytest

ROOT = Path(__file__).parents[1] / 'src/artifact_editor/characters'


def load_function(filename, name, namespace):
    node = next(n for n in ast.parse((ROOT / filename).read_text()).body
                if isinstance(n, ast.FunctionDef) and n.name == name)
    node.decorator_list = []
    exec(compile(ast.Module(body=[node], type_ignores=[]), filename, 'exec'), namespace)
    return namespace[name]


@pytest.fixture
def augmentation(tmp_path, monkeypatch):
    image = tmp_path / 'art.png'
    image.write_bytes(b'image bytes')
    digest = hashlib.sha256(image.read_bytes()).hexdigest()
    record = {'name': 'Tin Woodman', 'tag': 'Tin', 'description': '',
              'description_image_evidence': {digest: {'filename': 'art.png', 'details': 'A conical hat.'}},
              'voices': [{'id': 'original voice'}]}
    submit = Mock(return_value='A metal figure with a conical hat and riveted torso.')
    monkeypatch.setitem(sys.modules, 'artifact_editor.images.source', SimpleNamespace(source_image_path=lambda *_: image))
    monkeypatch.setitem(sys.modules, 'gpu_tasks', SimpleNamespace(submit=submit))
    monkeypatch.delenv('VIDEO_WORKER_PROCESS', raising=False)
    saved = []
    def save(_chapter, _tag, current):
        saved.append(deepcopy(current))
        record.clear()
        record.update(deepcopy(current))
    fn = load_function('characters.py', 'augment_description_from_image', dict(
        os=os, get_character=lambda *_: deepcopy(record), save_character=save))
    return fn, record, submit, saved, digest


def test_legacy_seen_image_is_not_skipped_after_description_was_cleared(augmentation):
    fn, record, submit, saved, digest = augmentation
    result = fn(None, 'Tin', 'art.png')
    assert result == submit.return_value
    submit.assert_called_once()
    assert record['description'] == result
    assert record['description_image_evidence'][digest]['description_sha256'] == hashlib.sha256(result.encode()).hexdigest()


def test_repeating_same_image_against_same_result_does_not_duplicate_or_call_model(augmentation):
    fn, record, submit, saved, _ = augmentation
    first = fn(None, 'Tin', 'art.png')
    assert fn(None, 'Tin', 'art.png') == first
    assert submit.call_count == 1
    assert len(saved) == 1


def test_description_edit_invalidates_cached_image_analysis(augmentation):
    fn, record, submit, _, _ = augmentation
    fn(None, 'Tin', 'art.png')
    record['description'] = 'A metal man.'
    submit.return_value = 'A conical hat.'
    assert fn(None, 'Tin', 'art.png') == 'A metal man. A conical hat.'
    assert submit.call_count == 2


def test_unsaved_field_is_used_instead_of_saved_description(augmentation):
    fn, record, submit, _, _ = augmentation
    record['description'] = 'Stale saved text.'
    result = fn(None, 'Tin', 'art.png', description='Edited current field.')
    assert result.startswith('Edited current field.')
    assert 'Edited current field.' in submit.call_args.args[1]['prompt']
    assert 'Stale saved text.' not in result


def test_other_metadata_changed_while_model_runs_is_preserved(augmentation):
    fn, record, submit, _, _ = augmentation
    submit.side_effect = lambda *_a, **_kw: (record.update(voices=[{'id': 'new voice'}]) or 'A conical hat.')
    fn(None, 'Tin', 'art.png')
    assert record['voices'] == [{'id': 'new voice'}]


def test_newer_description_edit_is_not_overwritten(augmentation):
    fn, record, submit, saved, _ = augmentation
    submit.side_effect = lambda *_a, **_kw: (record.update(description='New edit.') or 'A conical hat.')
    with pytest.raises(ValueError, match='description changed'):
        fn(None, 'Tin', 'art.png')
    assert saved == []
    assert record['description'] == 'New edit.'


def test_no_additions_keeps_field_and_can_recheck_after_it_changes(augmentation):
    fn, record, submit, _, _ = augmentation
    record['description'] = 'A metal figure.'
    submit.return_value = 'No additional visible details'
    assert fn(None, 'Tin', 'art.png') == 'A metal figure.'
    assert fn(None, 'Tin', 'art.png') == 'A metal figure.'
    assert submit.call_count == 1
    record['description'] = ''
    fn(None, 'Tin', 'art.png')
    assert submit.call_count == 2


def test_empty_vision_response_does_not_mark_image_processed(augmentation):
    fn, record, submit, saved, _ = augmentation
    submit.return_value = ''
    with pytest.raises(RuntimeError, match='empty'):
        fn(None, 'Tin', 'art.png')
    assert saved == []


def test_route_passes_field_text_and_reports_result():
    augment = Mock(return_value='Current field. A conical hat.')
    model = SimpleNamespace(augment_description_from_image=augment)
    fn = load_function('views.py', 'describe_from_image', dict(request=request, g=g, characters=model,
        htmx=SimpleNamespace(character_description_response=lambda *_: '<wa-textarea></wa-textarea>')))
    app = Flask(__name__)
    app.config['TESTING'] = True
    @app.before_request
    def context():
        g.chapter = 'chapter'
    app.add_url_rule('/augment', view_func=lambda: fn('Tin'), methods=['POST'])
    client = app.test_client()
    data = {'source_image': 'art.png', 'description': 'Current field.'}
    response = client.post('/augment', data=data)
    assert response.status_code == 200
    augment.assert_called_once_with('chapter', 'Tin', 'art.png', description='Current field.')
    assert b'Description updated' in response.data
    assert b'hx-swap-oob="outerHTML"' in response.data
    augment.return_value = 'Current field.'
    assert b'No additional details' in client.post('/augment', data=data).data
    augment.side_effect = RuntimeError('Vision service unavailable')
    assert client.post('/augment', data=data).status_code == 502
    augment.side_effect = ValueError('Description changed; retry')
    response = client.post('/augment', data=data)
    assert response.status_code == 400
    assert b'Description changed; retry' in response.data


def test_cached_analysis_still_saves_explicit_current_field_edits(augmentation):
    fn, record, submit, saved, _ = augmentation
    result = fn(None, 'Tin', 'art.png')
    record['description'] = 'A different stored description.'
    assert fn(None, 'Tin', 'art.png', description=result) == result
    assert record['description'] == result
    assert submit.call_count == 1
    assert len(saved) == 2
