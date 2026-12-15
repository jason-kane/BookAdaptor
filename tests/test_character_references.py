"""Bulk reference generation preserves authored assets and follows visibility."""
from copy import deepcopy
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from artifact_editor.characters import references


@pytest.fixture
def assets(tmp_path, monkeypatch):
    import artifact_editor.characters as package
    chapter = SimpleNamespace(bookdir='Author/Book', chapterdir='Author/Book/chapter/0001',
                              author=SimpleNamespace(name='Author'), title='Book', number=1, language='english')
    directory = tmp_path / chapter.chapterdir / 'characters'
    directory.mkdir(parents=True)
    catalog = {'Both': {'description': ''}, 'Description': {'description': 'Keep this.'},
               'Image': {'description': ''}, 'Complete': {'description': 'Already done.'},
               'Invisible': {'description': ''}, 'NoEvidence': {'description': 'No description found.'}}
    for tag in ('Image', 'Complete'):
        (directory / f'{tag}.png').write_bytes(b'keep original')
    def describe(chapter, tag, **kw):
        catalog[tag]['description'] = 'No description found.' if tag == 'NoEvidence' else 'Extracted appearance.'
    def draw(chapter, tag, **kw):
        path = directory / f'{tag}.png'
        path.write_bytes(b'new Krea reference')
        return str(path)
    store = SimpleNamespace(get_book_catalog=lambda *a, **kw: deepcopy(catalog),
        get_book_character=lambda _chapter, tag: catalog.get(tag),
        update_book_character=lambda _chapter, tag, changes: catalog[tag].update(changes.get('attributes', {})),
        _appearance_description=lambda value: '' if not value or value.startswith('No description found') else value.strip(),
        generate_description=Mock(side_effect=describe), draw_headshot=Mock(side_effect=draw),
        save_character=Mock(side_effect=lambda chapter, tag, record: catalog.__setitem__(tag, record)))
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path)))
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters.characters', store)
    monkeypatch.setattr(package, 'characters', store, raising=False)
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters.appearance_counts', SimpleNamespace(
        appearance_counts=lambda *a, **kw: {},
        character_is_visible=lambda chapter, record, whole_book=True, **kw: record['tag'] != 'Invisible'))
    monkeypatch.setitem(sys.modules, 'cpu_queue', SimpleNamespace(TaskCancelled=type('TaskCancelled', (Exception,), {})))
    return chapter, catalog, store, directory, tmp_path


def test_only_missing_visible_assets_are_generated(assets):
    chapter, catalog, store, directory, root = assets
    assert set(references.pending_references(chapter)) == {'Both', 'Description', 'Image', 'NoEvidence'}
    result = references.generate_missing_references(chapter, Mock())
    assert result['completed'] == 3
    assert len(result['failures']) == 1 and 'NoEvidence' in result['failures'][0]
    assert {call.args[1] for call in store.generate_description.call_args_list} == {'Both', 'Image', 'NoEvidence'}
    assert {call.args[1] for call in store.draw_headshot.call_args_list} == {'Both', 'Description'}
    assert catalog['Description']['description'] == 'Keep this.'
    assert (directory / 'Image.png').read_bytes() == b'keep original'
    assert not (directory / 'Invisible.png').exists()
    assert not (directory / 'NoEvidence.png').exists()
    assert (root / chapter.bookdir / 'characters/Image.png').read_bytes() == b'keep original'


def test_shared_reference_available_to_later_chapters_without_replacing_override(assets):
    chapter, _, _, _, root = assets
    references.generate_missing_references(chapter, Mock())
    later = root / chapter.bookdir / 'chapter/0005'
    shared = root / chapter.bookdir / 'characters/Both.png'
    assert references.reference_image_file(later, 'Both') == shared
    (later / 'characters').mkdir(parents=True)
    override = later / 'characters/Both.png'
    override.write_bytes(b'local costume')
    assert references.reference_image_file(later, 'Both') == override


def test_existing_art_in_another_chapter_counts_as_present(assets):
    chapter, _, store, directory, root = assets
    other = root / chapter.bookdir / 'chapter/0003/characters'
    other.mkdir(parents=True)
    (other / 'Description.png').write_bytes(b'existing later reference')
    assert 'Description' not in references.pending_references(chapter)


def test_cancellation_stops_the_bulk_job(assets):
    chapter, _, store, _, _ = assets
    cancelled = sys.modules['cpu_queue'].TaskCancelled
    store.generate_description.side_effect = cancelled('Stopped')
    with pytest.raises(cancelled):
        references.generate_missing_references(chapter, Mock())
    store.draw_headshot.assert_not_called()


def test_failure_of_one_character_does_not_stop_others(assets):
    chapter, _, store, directory, _ = assets
    original = store.draw_headshot.side_effect
    def draw(chapter, tag, **kw):
        if tag == 'Both':
            raise RuntimeError('drawing failed')
        return original(chapter, tag, **kw)
    store.draw_headshot.side_effect = draw
    result = references.generate_missing_references(chapter, Mock())
    assert any('Both: drawing failed' in failure for failure in result['failures'])
    assert (directory / 'Description.png').exists()


def test_enqueue_is_deduplicated_and_uses_coordinator(assets, monkeypatch):
    chapter, *_ = assets
    from uuid import UUID
    client = Mock()
    client.get.return_value = None
    enqueue = Mock()
    start = Mock()
    monkeypatch.setitem(sys.modules, 'task_queue', SimpleNamespace(VIDEO_QUEUE='video_render_jobs', enqueue_task=enqueue))
    monkeypatch.setitem(sys.modules, 'worker_startup', SimpleNamespace(ensure_worker_services=start))
    first = references.enqueue_references(client, chapter)
    assert UUID(first)
    task = enqueue.call_args.args[2]
    assert task['action'] == 'book_character_references'
    assert task['author'] == 'Author'
    client.get.return_value = first
    client.hgetall.return_value = {'state': 'running'}
    assert references.enqueue_references(client, chapter) == first
    assert enqueue.call_count == 1


def test_krea_character_template_and_h3_prompt(monkeypatch):
    from artifact_editor.reference_images import reference_workflow
    root = Path(__file__).parents[1]
    load = Mock(return_value=SimpleNamespace(serialize=lambda: json.loads(
        (root / 'templates/api.t2i.krea2_character_reference.json').read_text())))
    monkeypatch.setitem(sys.modules, 'comfy', SimpleNamespace(load_workflow_template=load))
    workflow, environment = reference_workflow('characters', 'A small Morgan horse with a white star.')
    load.assert_called_once_with('api', 't2i', 'krea2_character_reference')
    assert workflow['1']['inputs']['unet_name'] == 'krea2_turbo_fp8_scaled.safetensors'
    assert workflow['6']['inputs']['width'] == 768
    assert workflow['6']['inputs']['height'] == 1152
    assert environment['PROMPT'].startswith('A small Morgan horse')
    assert 'deep shadows' not in environment['PROMPT']
    assert len(environment['PROMPT'].split()) < 120
    assert 'entire head in frame' in environment['PROMPT']
    assert '10% of the image height above' in environment['PROMPT']
    assert 'natural anatomy' in environment['PROMPT']
    assert 'collage' in environment['PROMPT']
    assert 'A small Morgan horse with a white star.' in environment['PROMPT']


def test_status_is_scoped_to_book_and_refreshes_cards_at_completion(monkeypatch):
    import ast
    from flask import Flask, request
    job_id = 'a' * 32
    client = Mock()
    client.__enter__ = Mock(return_value=client)
    client.__exit__ = Mock(return_value=False)
    client.hgetall.return_value = {'job_id': job_id, 'author': 'Author', 'title': 'Book',
        'action': 'book_character_references', 'state': 'running', 'percent': '20'}
    monkeypatch.setitem(sys.modules, 'cpu_queue', SimpleNamespace(connection=lambda: client))
    path = Path(__file__).parents[1] / 'src/artifact_editor/book/views.py'
    definition = next(n for n in ast.parse(path.read_text()).body
                      if isinstance(n, ast.FunctionDef) and n.name == 'character_references_status')
    definition.decorator_list = []
    scope = dict(Author=lambda name: SimpleNamespace(name=name), request=request,
                 render_template=lambda template, **kw: json.dumps(kw['reference_job']))
    exec(compile(ast.Module(body=[definition], type_ignores=[]), str(path), 'exec'), scope)
    app = Flask(__name__)
    with app.test_request_context():
        response = scope['character_references_status']('Author', 'Book', job_id)
        assert response.status_code == 200
        assert response.headers['HX-Refresh'] == 'true'
        assert 'HX-Trigger' not in response.headers
        client.hgetall.return_value['state'] = 'complete'
        response = scope['character_references_status']('Author', 'Book', job_id)
        assert response.headers['HX-Trigger'] == 'character-references-complete'
        assert scope['character_references_status']('Author', 'Different Book', job_id)[1] == 404


def test_socket_snapshot_is_scoped_and_replays_completed_state():
    import ast
    import uuid
    path = Path(__file__).parents[1] / 'src/websocket/server.py'
    definition = next(n for n in ast.parse(path.read_text()).body
                      if isinstance(n, ast.FunctionDef) and n.name == 'character_reference_snapshot')
    scope = {'uuid': uuid}
    exec(compile(ast.Module(body=[definition], type_ignores=[]), str(path), 'exec'), scope)
    snapshot = scope['character_reference_snapshot']
    client = Mock()
    client.hgetall.return_value = {'job_id': 'a' * 32, 'action': 'book_character_references',
                                  'author': 'Author', 'title': 'Book', 'state': 'complete'}
    assert snapshot(client, 'a' * 32, 'Author', 'Book')['state'] == 'complete'
    assert snapshot(client, 'a' * 32, 'Author', 'Other') is None
    client.hgetall.reset_mock()
    assert snapshot(client, 'invalid', 'Author', 'Book') is None
    client.hgetall.assert_not_called()


def test_progress_fragment_uses_websocket_only_for_active_jobs():
    from jinja2 import Environment
    path = Path(__file__).parents[1] / 'src/artifact_editor/book/templates/character_reference_job.html'
    template = Environment(autoescape=True).from_string(path.read_text())
    for state in ('queued', 'running', 'complete', 'failed'):
        html = template.render(reference_job={'job_id': 'a' * 32, 'state': state},
                               author=SimpleNamespace(name='Author'), title='Book',
                               websocket_url=lambda: 'ws://localhost:5001/ws')
        assert 'hx-get' not in html and 'every ' not in html
        assert 'video-progress-' + 'a' * 32 in html
        assert ('ws-connect=' in html) == (state in ('queued', 'running'))
        assert ('data-character-reference-watch=' in html) == (state in ('queued', 'running'))


def test_visibility_toggle_persists_and_keeps_book_scope():
    import ast
    from flask import Flask
    path = Path(__file__).parents[1] / 'src/artifact_editor/characters/views.py'
    definition = next(n for n in ast.parse(path.read_text()).body
                      if isinstance(n, ast.FunctionDef) and n.name == 'set_is_visible')
    definition.decorator_list = []
    record = {'tag': 'Tip', 'description': 'Existing description.'}
    save = Mock()
    render = Mock(return_value='updated card')
    app = Flask(__name__)
    from flask import request
    scope = dict(characters=SimpleNamespace(get_book_character=lambda *a: record),
                 _update_book_character=lambda chapter, tag, changes: (record.update(changes['attributes']), record)[1],
                 g=SimpleNamespace(chapter='chapter'), request=request, htmx=SimpleNamespace(character_data=render))
    exec(compile(ast.Module(body=[definition], type_ignores=[]), str(path), 'exec'), scope)
    with app.test_request_context(method='POST', data={'is_visible': 'true', 'book_scope': 'true'}):
        assert scope['set_is_visible']('Tip') == 'updated card'
    assert record['is_visible'] is True
    assert record['description'] == 'Existing description.'
    render.assert_called_once_with('chapter', record)


def test_extension_draws_only_missing_selected_identity_and_reuses_it(assets, monkeypatch):
    from artifact_editor.ref2i import extension_references
    chapter, catalog, store, directory, root = assets
    store.resolve_character_tag = lambda records, name: 'Description' if name == 'Bird' else name
    monkeypatch.setitem(sys.modules, 'comfy', SimpleNamespace(workflow_progress=SimpleNamespace(get=lambda: None)))
    scene = root / 'scene.png'
    scene.touch()
    image = {'scene_characters': 'Narrator, Bird, Description, Complete'}
    args = (scene, None, directory.parent, image)
    with pytest.raises(ValueError, match='missing for characters'):
        extension_references(*args, character_catalog=catalog)
    store.draw_headshot.assert_not_called()
    for _ in range(2):
        refs = extension_references(*args, character_catalog=catalog, generation_chapter=chapter)
        assert [ref.get('tag') for ref in refs] == [None, 'Description', 'Complete']
        assert all(ref['path'].is_file() for ref in refs)
    store.draw_headshot.assert_called_once_with(chapter, 'Description', force=False, description='Keep this.')
    store.generate_description.assert_not_called()
    assert (root / chapter.bookdir / 'characters/Description.png').is_file()


def test_on_demand_reference_respects_design_approval_and_visibility(assets, monkeypatch):
    chapter, catalog, store, *_ = assets
    monkeypatch.setitem(sys.modules, 'comfy', SimpleNamespace(workflow_progress=SimpleNamespace(get=lambda: None)))
    catalog['Both']['visual_design'] = 'Unapproved'
    catalog['Invisible']['is_visible'] = False
    with pytest.raises(ValueError, match='review and enable'):
        references.ensure_character_reference(chapter, 'Both')
    with pytest.raises(ValueError, match='hidden'):
        references.ensure_character_reference(chapter, 'Invisible')
    store.draw_headshot.assert_not_called()
    store.generate_description.assert_not_called()
