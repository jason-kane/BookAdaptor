import json
from contextlib import nullcontext
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import bookadaptor_control as control


@pytest.fixture
def library(tmp_path, monkeypatch):
    root = tmp_path / 'Author/Book'
    (root / 'chapter/0001').mkdir(parents=True)
    (root / 'characters.json').write_text(json.dumps({'Narrator': {
        'tag': 'Narrator', 'tts_engine': 'source:Paul Harvey', 'private': 'not exposed'}}))
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path)))
    monkeypatch.setattr('artifact_editor.library.storage.guard_task', lambda task: None)
    return root


def test_unknown_commands_and_invalid_arguments_cannot_reach_operations():
    for request in ({'operation': 'eval', 'arguments': {'code': 'anything'}},
                    {'operation': 'get_queue_status', 'arguments': {'key': 'private'}},
                    {'operation': 'list_books', 'arguments': [], 'extra': True}):
        with pytest.raises((ValueError, TypeError)):
            control.dispatch(request)


@pytest.mark.parametrize('name', ['../Book', '/Book', '', '.', '..', 'a\\b', 'a\0b'])
def test_names_cannot_escape_the_library(name):
    with pytest.raises(ValueError):
        control.component(name)


def test_book_and_chapter_discovery_and_public_character_fields(library, monkeypatch):
    assert control.list_books()['books'] == [{'author': 'Author', 'title': 'Book', 'chapters': [1]}]
    assert control.chapter_identity('Author', 'Book', 1).number == 1
    with pytest.raises(ValueError):
        control.chapter_identity('Author', 'Book', True)
    with pytest.raises(ValueError):
        control.chapter_identity('Author', 'Book', 2)
    class CharacterRecord(dict):
        def as_dict(self): return dict(self)
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters.characters',
        SimpleNamespace(get_book_catalog=lambda _: {'Narrator': CharacterRecord(
            tag='Narrator', name='Narrator', tts_engine='source:Paul Harvey', private='not exposed')}))
    record = control.list_characters('Author', 'Book')['characters'][0]
    assert record['tts_engine'] == 'source:Paul Harvey'
    assert 'private' not in record


def test_review_omits_successful_reuse_diagnostics(library):
    folder = library / 'source/audio/Paul Harvey/alignment'
    folder.mkdir(parents=True)
    (folder / '0001.json').write_text(json.dumps({'phrases': {
        '1': {'tokens': ['title'], 'reuse_from': {'chapter': 1},
              'local_match': {'error': 'not locally recorded'}},
        '2': {'tokens': ['story'], 'error': 'unmatched'},
        '3': {'tokens': [], 'error': 'noise'}}}))
    result = control.get_alignment_review('Author', 'Book', 'Paul Harvey', 1)
    assert result['total'] == 1 and result['items'][0]['phrase_index'] == '2'


def test_character_submission_calls_the_shared_web_command(library, monkeypatch):
    import artifact_editor.characters.jobs as jobs
    submit = Mock(return_value={'job_id': 'queued'})
    monkeypatch.setattr(jobs, 'enqueue_audio_regeneration', submit)
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters.characters',
        SimpleNamespace(get_book_character=lambda _, tag: {'tag': 'Narrator', 'tts_engine': 'source:Paul Harvey'} if tag == 'Narrator' else None))
    redis = Mock()
    redis.__enter__ = Mock(return_value=redis)
    redis.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(control, 'client', lambda: redis)
    nonce = '00000000000000000000000000000001'
    assert control.regenerate_character_audio('Author', 'Book', 1, 'Narrator', request_id=nonce) == {'job_id': 'queued'}
    assert submit.call_args.args[2]['tts_engine'] == 'source:Paul Harvey'
    assert submit.call_args.args[3] == nonce
    with pytest.raises(ValueError):
        control.regenerate_character_audio('Author', 'Book', 1, 'Unknown')


def test_chapter_actions_are_allowlisted_before_book_or_queue_access():
    with pytest.raises(ValueError, match='Unsupported'):
        control.queue_chapter_job('Author', 'Book', 1, 'delete_everything')


def test_shared_voice_command_validates_before_saving(library, monkeypatch):
    from artifact_editor.characters.jobs import set_voice
    class CharacterRecord(dict):
        def as_dict(self): return dict(self)
    record = CharacterRecord(tag='Narrator', tts_engine='kokoro')
    save = Mock(side_effect=lambda chapter, tag, changes: (record.update(changes), record)[1])
    get = Mock(return_value=record)
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters.characters',
        SimpleNamespace(get_book_character=get, update_book_character=save))
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters.audio',
        SimpleNamespace(invalidate_changed_voice=Mock()))
    monkeypatch.setitem(sys.modules, 'artifact_editor.tts.source_audio',
        SimpleNamespace(sources=lambda _, tag=None: ['Paul Harvey']))
    ch = control.chapter_identity('Author', 'Book', 1)
    with pytest.raises(ValueError):
        set_voice(ch, 'Narrator', 'source:Missing')
    get.assert_called_once_with(ch, 'Narrator')
    save.assert_not_called()
    result = set_voice(ch, 'Narrator', 'source:Paul Harvey')
    assert result['tts_engine'] == 'source:Paul Harvey'
    save.assert_called_once_with(ch, 'Narrator', {'tts_engine': 'source:Paul Harvey'})


def test_job_lookup_skips_heartbeat_and_pending_keys(monkeypatch):
    nonce = '00000000000000000000000000000001'
    key = 'source_audio:' + 'a' * 64
    redis = SimpleNamespace(hgetall=Mock(return_value={}),
        scan_iter=Mock(return_value=['source_audio:worker', key + ':pending', key]),
        get=Mock(return_value=json.dumps({'id': nonce, 'state': 'complete'})))
    monkeypatch.setattr(control, 'client', lambda: nullcontext(redis))
    assert control.get_job_status(nonce)['state'] == 'complete'
    redis.get.assert_called_once_with(key)
    assert control.get_job_status('00000000000000000000000000000002')['state'] == 'not_found'


def test_unresolved_author_credit_is_reviewed_even_when_marked_diagnostic(library):
    folder = library / 'source/audio/Paul Harvey/alignment'
    folder.mkdir(parents=True)
    (folder / '0001.json').write_text(json.dumps({'phrases': {
        '1': {'tokens': ['by', 'author'], 'error': 'missing boundary', 'diagnostic': True}}}))
    result = control.get_alignment_review('Author', 'Book', 'Paul Harvey', 1)
    assert result['total'] == 1
    assert result['items'][0]['phrase_index'] == '1'
