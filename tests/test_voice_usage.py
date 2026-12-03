"""Reuse markers distinguish a specific voice from a dramatic cast."""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import sys
from unittest.mock import Mock

import flask
import pytest
from bs4 import BeautifulSoup

from artifact_editor.characters.voice_usage import assignments, usage_label
from artifact_editor.book import source

spec = importlib.util.spec_from_file_location('voice_test_helpers', Path(__file__).parent / 'ui/test_phrase_ipa_regeneration.py')
helpers = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helpers)


def test_assignments_mark_solo_and_specific_elevenlabs_but_not_cast(tmp_path, monkeypatch):
    records = {
        'A': {'name': 'Alice', 'tts_engine': 'elevenlabs', 'elevenlabs_voice_id': 'v1'},
        'B': {'name': 'Bob', 'tts_engine': 'elevenlabs', 'elevenlabs_voice_id': 'v2'},
        'C': {'name': 'Carol', 'tts_engine': 'source:Solo'},
        'D': {'name': 'Dan', 'tts_engine': 'source:Drama'},
        'E': {'name': 'Eve', 'tts_engine': 'kokoro', 'elevenlabs_voice_id': 'v1'},
        'F': {'name': 'Fred', 'has_voice': False, 'tts_engine': 'source:Solo'},
    }
    chapter = SimpleNamespace(bookdir='Book', chapterdir='Book/chapter/0001')
    book = SimpleNamespace(bookdir=tmp_path / 'Book')
    for name, cast in [('Solo', [{'performer': 'One', 'character': 'Narrator'}]),
                       ('Drama', [{'performer': 'One', 'character': 'Narrator'}, {'performer': 'Two', 'character': 'Dan'}])]:
        path = book.bookdir / 'source/audio' / name / '1.mp3'
        path.parent.mkdir(parents=True)
        path.touch()
        sidecar = source.citation_path(book, str(path.relative_to(book.bookdir / 'source')))
        sidecar.parent.mkdir(exist_ok=True)
        sidecar.write_text(json.dumps({'cast': cast}))
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path)))
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters.characters',
                        SimpleNamespace(get_all_characters=lambda c, is_global=False: records if is_global else {}))
    usage = assignments(chapter)
    assert usage == {'elevenlabs:v1': {'A': 'Alice'}, 'elevenlabs:v2': {'B': 'Bob'}, 'source:Solo': {'C': 'Carol'}}
    assert usage_label(usage, 'elevenlabs:v1', 'B') == ' · Used by Alice'
    assert usage_label(usage, 'elevenlabs:v1', 'A') == ''
    assert usage_label(usage, 'source:Drama', 'A') == ''


def test_elevenlabs_options_preserve_values_and_remain_selectable(monkeypatch):
    from markupsafe import escape
    monkeypatch.setitem(sys.modules, 'artifact_editor.tts.elevenlabs', SimpleNamespace(list_voices=lambda: [
        {'voice_id': 'v1', 'name': 'Voice one', 'category': 'cloned'},
        {'voice_id': 'v2', 'name': 'Voice two', 'category': 'cloned'}]))
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters.voice_usage', SimpleNamespace(
        assignments=lambda c: {'elevenlabs:v1': {'A': 'Alice & Bob'}}, usage_label=usage_label))
    route = helpers.function('src/artifact_editor/characters/views.py', 'elevenlabs_voices',
        escape=escape, url_for=lambda *a, **k: '/update',
        characters=SimpleNamespace(get_character=lambda *a: {'elevenlabs_voice_id': 'v2'}))
    with flask.Flask(__name__).test_request_context():
        flask.g.chapter = SimpleNamespace(kwargs={})
        markup = BeautifulSoup(route('B'), 'html.parser')
    used = markup.find('wa-option', value='v1')
    assert used.get_text() == 'Voice one · cloned · Used by Alice & Bob'
    assert not used.has_attr('disabled')
    assert markup.find('wa-select')['value'] == 'v2'
    assert 'Used by' not in markup.find('wa-option', value='v2').get_text()


def test_source_options_show_other_users_and_refresh_after_assignments(monkeypatch):
    from markupsafe import escape
    monkeypatch.setitem(sys.modules, 'artifact_editor.tts.source_audio', SimpleNamespace(sources=lambda *a: ['Solo', 'Drama']))
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters.voice_usage', SimpleNamespace(
        assignments=lambda c: {'source:Solo': {'A': 'Alice'}}, usage_label=usage_label))
    render = helpers.function('src/artifact_editor/characters/htmx.py', 'tts_engine_selector',
        escape=escape, url_for=lambda endpoint, **k: '/' + endpoint.rsplit('.', 1)[-1])
    markup = BeautifulSoup(render(SimpleNamespace(kwargs={}), {'tts_engine': 'elevenlabs'}, 'B'), 'html.parser')
    assert markup.div['hx-trigger'] == 'voiceAssignmentsChanged from:body'
    assert markup.find('wa-option', value='source:Solo').get_text() == 'Solo · Used by Alice'
    assert markup.find('wa-option', value='source:Drama').get_text() == 'Drama'
    assert markup.find('wa-select')['value'] == 'elevenlabs'
    assert not markup.find_all(attrs={'disabled': True})
