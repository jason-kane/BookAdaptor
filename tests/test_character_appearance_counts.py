from pathlib import Path
from types import SimpleNamespace
import sys
from unittest.mock import Mock

from bs4 import BeautifulSoup
from flask import Flask
import pytest

from artifact_editor.characters.appearance_counts import appearance_counts, appearance_summary


@pytest.fixture
def story(tmp_path, monkeypatch):
    records = {'Tip': {'name': 'Tip', 'visual_appearances': 999, 'audio_appearances': 999},
               'Jack': {'name': 'Jack Pumpkinhead'}, 'Narrator': {'name': 'Narrator'}}
    first = BeautifulSoup('''<chapter>
        <phrase speaker="Tip">One</phrase><phrase speaker="Alias">Two</phrase>
        <phrase speaker="Tip" type="dinkus">***</phrase><phrase speaker="Tip">...</phrase>
        <phrase speaker="Tip"/><phrase>Narration</phrase><phrase speaker="ambiguous">Skip</phrase>
        <image scene_characters="Tip,Alias, Jack, Tip"/>
        <image scene_characters="Tip, Jack"/><image scene_characters=""/>
        </chapter>''', 'xml')
    second = BeautifulSoup('''<chapter><phrase speaker="Alias">Three</phrase>
        <phrase speaker="Jack">Four</phrase><image scene_characters="Alias,Jack"/></chapter>''', 'xml')
    for number in ('0001', '0002'):
        (tmp_path / 'Book/chapter' / number).mkdir(parents=True)
    (tmp_path / 'Book/chapter/0003').touch()  # Not a chapter directory.
    other = SimpleNamespace(get_xml=Mock(return_value=second))
    chapter = SimpleNamespace(bookdir='Book', number=1, author='Author', title='Book', language='english',
                              get_xml=Mock(return_value=first))
    def resolve(records, name):
        if name == 'ambiguous':
            raise ValueError('Ambiguous')
        return 'Tip' if name == 'Alias' else name if name in records else None
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path)))
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters.characters', SimpleNamespace(
        get_all_characters=Mock(return_value=records), resolve_character_tag=resolve))
    factory = Mock(return_value=other)
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.chapter', SimpleNamespace(Chapter=factory))
    return chapter, first, factory


def test_counts_use_current_xml_aliases_and_scene_membership(story):
    chapter, _, factory = story
    assert appearance_counts(chapter) == {
        'Tip': {'visual': 2, 'audio': 2}, 'Jack': {'visual': 2, 'audio': 0},
        'Narrator': {'visual': 0, 'audio': 1}}
    assert appearance_summary(chapter, 'Tip') == 'Chapter 1: 2 visual appearances · 2 spoken phrases'
    factory.assert_not_called()


def test_book_counts_sum_chapters_and_scope_is_explicit(story):
    chapter, _, factory = story
    assert appearance_counts(chapter, True)['Tip'] == {'visual': 3, 'audio': 3}
    assert appearance_summary(chapter, 'Jack', True) == 'Whole book: 3 visual appearances · 1 spoken phrases'
    assert appearance_summary(chapter, 'Absent') == 'Chapter 1: 0 visual appearances · 0 spoken phrases'
    factory.assert_called_with('Author', 'Book', 2, language='english')


def test_request_cache_is_shared_between_cards_and_refreshes_next_request(story):
    chapter, xml, _ = story
    app = Flask(__name__)
    with app.test_request_context():
        assert appearance_counts(chapter)['Tip']['audio'] == 2
        appearance_summary(chapter, 'Jack')
        chapter.get_xml.assert_called_once()
    xml.append(BeautifulSoup('<phrase speaker="Tip">New dialogue</phrase>', 'xml').phrase)
    with app.test_request_context():
        assert appearance_counts(chapter)['Tip']['audio'] == 3
    assert chapter.get_xml.call_count == 2


def test_has_voice_defaults_to_spoken_phrases_in_displayed_scope(story):
    from artifact_editor.characters.appearance_counts import character_has_voice
    chapter, _, _ = story
    assert character_has_voice(chapter, {'tag': 'Tip'}) is True
    assert character_has_voice(chapter, {'tag': 'Jack'}) is False
    assert character_has_voice(chapter, {'tag': 'Jack'}, book_scope=True) is True
    assert character_has_voice(chapter, {'tag': 'Absent'}) is False
    assert character_has_voice(chapter, {'tag': 'Absent', 'has_voice': True}) is True
    assert character_has_voice(chapter, {'tag': 'Tip', 'has_voice': False}) is False


def test_is_visible_uses_visual_appearances_and_explicit_override(story):
    from artifact_editor.characters.appearance_counts import character_is_visible
    chapter, _, _ = story
    assert character_is_visible(chapter, {'tag': 'Tip'}) is True
    assert character_is_visible(chapter, {'tag': 'Narrator'}) is False
    assert character_is_visible(chapter, {'tag': 'Absent'}) is False
    assert character_is_visible(chapter, {'tag': 'Absent', 'is_visible': True}) is True
    assert character_is_visible(chapter, {'tag': 'Tip', 'is_visible': False}) is False


def test_tab_order_weights_current_visual_and_spoken_appearances(story):
    from artifact_editor.characters.appearance_counts import sort_character_tabs
    chapter, xml, _ = story
    # Tip has more spoken phrases, but the extra visual appearances put Jack first.
    xml.append(BeautifulSoup('<image scene_characters="Jack"/>', 'xml').image)
    catalog = {'Narrator': {'name': 'Narrator'}, 'Tip': {'name': 'Tip', 'visual_appearances': 999},
               'Jack': {'name': 'Jack'}, 'ZeroZ': {'name': 'Zed'}, 'ZeroA': {'name': 'Alpha'}}
    assert list(sort_character_tabs(chapter, catalog, book_scope=True)) == ['Jack', 'Tip', 'Narrator', 'ZeroA', 'ZeroZ']
