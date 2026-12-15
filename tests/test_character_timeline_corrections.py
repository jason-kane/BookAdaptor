"""Historical appearance corrections update the selected chapter, not the open one."""
import ast
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

from flask import Flask, abort, g, render_template, request
from bs4 import BeautifulSoup
import pytest


ROOT = Path(__file__).parents[1] / 'src/artifact_editor/characters'


def functions(path, names, namespace):
    nodes = [node for node in ast.parse(path.read_text()).body
             if isinstance(node, ast.FunctionDef) and node.name in names]
    for node in nodes:
        node.decorator_list = []
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), 'exec'), namespace)
    return namespace


@pytest.fixture
def editor():
    catalog = {'Jack': {'name': 'Jack Pumpkinhead', 'description': 'Pumpkin head.',
                       'description_timeline': [
                           {'chapter': 1, 'phrase': 7, 'description': 'Wrong character.'},
                           {'chapter': 3, 'phrase': 7, 'description': 'Later appearance.'},
                       ]}}
    saved = []
    model = functions(ROOT / 'characters.py', {
        'save_description_timeline_event', 'delete_description_timeline_event',
        '_appearance_description', 'character_description_at',
    }, {'get_book_catalog': lambda *_args, **_kwargs: deepcopy(catalog),
        'get_book_character': lambda _chapter, tag: catalog.get(tag),
        'update_book_character': lambda _chapter, tag, changes: (
            catalog[tag].update(changes.get('attributes', {})),
            saved.append(deepcopy(catalog)), catalog[tag])[2]})
    character_api = SimpleNamespace(**model)
    chapter = SimpleNamespace(number=3, bookdir=None, author='Author', title='Book', language='english',
                              kwargs=dict(author='Author', title='Book', chapter_number=3, language='english'),
                              get_phrase=lambda index: object() if int(index) == 7 else None)
    chapter.get_xml = lambda: BeautifulSoup('<chapter><phrase index="7">Current chapter text.</phrase></chapter>', 'xml')
    def make_chapter(author, title, number, language):
        index = 8 if number == 2 else 7
        return SimpleNamespace(number=number,
            get_phrase=lambda value: object() if int(value) == index else None,
            get_xml=lambda: BeautifulSoup(f'<chapter><phrase index="{index}">Chapter {number} text.</phrase></chapter>', 'xml'))
    app = Flask(__name__, template_folder=str(ROOT / 'templates'))
    app.config['TESTING'] = True
    @app.before_request
    def context():
        g.chapter = chapter
    views = functions(ROOT / 'views.py', {
        '_timeline_event_chapter', 'save_character_timeline_event', 'delete_character_timeline_event', 'appearance_location_selector',
    }, dict(characters=character_api, Chapter=make_chapter, g=g, abort=abort,
            request=request, render_template=render_template, _appearance_chapter_numbers=lambda: [1, 2, 3]))
    prefix = '/<author>/<title>/<int:chapter_number>/<language>/characters/<character_tag>/timeline'
    for name, suffix, methods in [
        ('save_character_timeline_event', '', ['PUT']),
        ('delete_character_timeline_event', '/<int:phrase_index>', ['DELETE']),
        ('extract_character_timeline', '/extract', ['POST']),
        ('appearance_location_selector', '/location', ['GET']),
    ]:
        app.add_url_rule(prefix + suffix, endpoint='library.book.chapter.characters.' + name,
                         view_func=lambda **kwargs: '', methods=methods)
        if name in views:
            func = views[name]
            app.view_functions['library.book.chapter.characters.' + name] = (
                lambda _func=func, **kwargs: _func(**{k:v for k,v in kwargs.items() if k in {'character_tag', 'phrase_index'}}))
    return app.test_client(), catalog, saved


URL = '/Author/Book/3/english/characters/Jack/timeline'


def test_edit_earlier_history_keeps_current_chapter_and_other_events(editor):
    client, catalog, saved = editor
    response = client.put(URL, data=dict(event_chapter=1, phrase=7, description='Corrected appearance.', evidence='Story quote.'))
    assert response.status_code == 200
    events = catalog['Jack']['description_timeline']
    assert events[0] == dict(chapter=1, phrase=7, description='Corrected appearance.', evidence='Story quote.')
    assert events[1]['description'] == 'Later appearance.'
    assert b'Starting appearance in this chapter:</strong> Corrected appearance.' in response.data
    assert b'Appearance change saved.' in response.data
    assert len(saved) == 1


def test_delete_misattribution_recalculates_inherited_appearance(editor):
    client, catalog, saved = editor
    response = client.delete(URL + '/7?event_chapter=1')
    assert response.status_code == 200
    assert catalog['Jack']['description_timeline'] == [dict(chapter=3, phrase=7, description='Later appearance.')]
    assert b'Starting appearance in this chapter:</strong> Pumpkin head.' in response.data
    assert b'Incorrect appearance change deleted.' in response.data
    assert len(saved) == 1


@pytest.mark.parametrize('chapter,status', [('bad',400), ('0',400), ('99',404)])
def test_invalid_history_chapter_is_rejected_without_writing(editor, chapter, status):
    client, catalog, saved = editor
    response = client.delete(URL + '/7?event_chapter=' + chapter)
    assert response.status_code == status
    assert saved == []


def test_missing_phrase_cannot_be_saved(editor):
    client, catalog, saved = editor
    response = client.put(URL, data=dict(event_chapter=1, phrase=99, description='Oops'))
    assert response.status_code == 404
    assert saved == []


def test_current_chapter_save_remains_supported_without_history_parameter(editor):
    client, catalog, saved = editor
    response = client.put(URL, data=dict(phrase=7, description='Updated current appearance.'))
    assert response.status_code == 200
    assert catalog['Jack']['description_timeline'][0]['description'] == 'Wrong character.'
    assert catalog['Jack']['description_timeline'][1]['description'] == 'Updated current appearance.'
    assert len(saved) == 1


def test_missing_event_is_reported_without_writing(editor):
    client, catalog, saved = editor
    response = client.delete(URL + '/99?event_chapter=1')
    assert response.status_code == 404
    assert saved == []


def test_location_defaults_to_open_chapter_and_labels_phrases(editor):
    client, _, _ = editor
    response = client.get(URL + '/location')
    soup = BeautifulSoup(response.data, 'html.parser')
    assert response.status_code == 200
    assert soup.select_one('[name="event_chapter"]')['value'] == '3'
    assert [option['value'] for option in soup.select('[name="event_chapter"] wa-option')] == ['1', '2', '3']
    assert [option['value'] for option in soup.select('[name="phrase"] wa-option')] == ['7']
    assert 'Current chapter text.' in soup.text


def test_switch_chapter_only_returns_its_phrases_and_resets_selection(editor):
    client, _, _ = editor
    response = client.get(URL + '/location?event_chapter=2&phrases_only=1')
    soup = BeautifulSoup(response.data, 'html.parser')
    assert response.status_code == 200
    assert soup.select_one('[name="event_chapter"]') is None
    assert [option['value'] for option in soup.select('wa-option')] == ['8']
    assert soup.select_one('[name="phrase"]').get('value', '') == ''
    assert 'Chapter 2 text.' in soup.text
    assert 'Current chapter text.' not in soup.text


def test_add_change_in_selected_chapter_without_existing_history(editor):
    client, catalog, _ = editor
    response = client.put(URL, data=dict(event_chapter=2, phrase=8, description='New chapter appearance.'))
    assert response.status_code == 200
    assert catalog['Jack']['description_timeline'][1] == dict(chapter=2, phrase=8, description='New chapter appearance.', evidence='')
    assert catalog['Jack']['description_timeline'][2]['description'] == 'Later appearance.'


def test_phrase_from_other_chapter_is_rejected(editor):
    client, _, saved = editor
    response = client.put(URL, data=dict(event_chapter=2, phrase=7, description='Wrong chapter phrase.'))
    assert response.status_code == 404
    assert saved == []


def test_location_rejects_nonexistent_chapter(editor):
    client, _, _ = editor
    assert client.get(URL + '/location?event_chapter=99').status_code == 404
