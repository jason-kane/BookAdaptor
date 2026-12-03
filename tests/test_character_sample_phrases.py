import importlib.util
from pathlib import Path
from types import SimpleNamespace
import sys

from bs4 import BeautifulSoup
import flask
from markupsafe import escape
import pytest

from artifact_editor.characters.sample_phrases import random_character_phrase

spec = importlib.util.spec_from_file_location('sample_helpers', Path(__file__).parent / 'ui/test_phrase_ipa_regeneration.py')
helpers = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helpers)


def test_random_phrase_uses_book_dialogue_and_aliases_without_repeating_current(tmp_path, monkeypatch):
    for number in (1, 2):
        (tmp_path / f'Book/chapter/{number:04}').mkdir(parents=True)
    xmls = {
        1: '<chapter><phrase speaker="Tip">Current</phrase><phrase speaker="Other">Wrong</phrase></chapter>',
        2: '<chapter><phrase speaker="Alias">Another &amp; &quot;quoted&quot; phrase</phrase>'
           '<phrase speaker="Tip" type="dinkus">Skip</phrase><phrase speaker="Tip">...</phrase></chapter>',
    }
    chapters = {n: SimpleNamespace(number=n, bookdir='Book', author='Author', title='Book', language='english',
        get_xml=lambda n=n: BeautifulSoup(xmls[n], 'xml')) for n in xmls}
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path)))
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.chapter',
        SimpleNamespace(Chapter=lambda a, t, n, language: chapters[n]))
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters.characters', SimpleNamespace(
        get_character=lambda *a: {'tag': 'Tip'}, get_all_characters=lambda *a, **k: {'Tip': {}},
        resolve_character_tag=lambda records, speaker: 'Tip' if speaker in ('Tip', 'Alias') else 'Other'))
    assert random_character_phrase(chapters[1], 'Tip', 'Current') == 'Another & "quoted" phrase'


@pytest.mark.parametrize('phrase', [None, 'A "quote" & <tag>'])
def test_random_phrase_route_preserves_current_on_empty_and_escapes_text(monkeypatch, phrase):
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters.sample_phrases',
        SimpleNamespace(random_character_phrase=lambda *a: phrase))
    textarea = helpers.function('src/artifact_editor/characters/htmx.py', 'sample_textarea', escape=escape)
    route = helpers.function('src/artifact_editor/characters/views.py', 'random_sample_phrase',
        htmx=SimpleNamespace(sample_textarea=textarea))
    with flask.Flask(__name__).test_request_context('/?sample_sentence=Keep+this'):
        flask.g.chapter = object()
        body, status, headers = route('Tip')
    field = BeautifulSoup(body, 'html.parser').find('wa-textarea')
    assert field['value'] == (phrase or 'Keep this')
    assert field['id'] == 'Tip_sample'
    assert bool(field['hint']) == (phrase is None)
    assert status == 200 and headers['Cache-Control'] == 'no-store'
