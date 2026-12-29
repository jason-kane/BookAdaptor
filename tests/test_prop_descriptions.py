"""Prop descriptions must stay attached to the requested object and cited source."""
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock
from bs4 import BeautifulSoup
import pytest


@pytest.fixture
def description_case(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path)))
    spec = importlib.util.spec_from_file_location('isolated_prop_descriptions',
        Path(__file__).parents[1] / 'src/artifact_editor/props/props.py')
    props = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(props)
    source = BeautifulSoup('<chapter><paragraph><phrase section_type="book_page">The Monkeys Paw</phrase></paragraph>'
        '<paragraph><phrase>The blinds were drawn and the fire burned brightly.</phrase></paragraph>'
        '<paragraph><phrase>The paw was dried to a mummy.</phrase></paragraph></chapter>', 'xml')
    chapter = SimpleNamespace(chapterdir='book/chapter/0001', get_xml=lambda: source)
    props.save_props(chapter, {'blinds': {'name': 'Blinds', 'description': 'Previously saved', 'alias': []}})
    model = Mock(return_value=dict(object_name='Blinds', description='Blinds: Window coverings drawn closed.',
        evidence_quotes=['The blinds were drawn']))
    monkeypatch.setitem(sys.modules, 'artifact_editor', SimpleNamespace(llm=SimpleNamespace(json_prompt=model)))
    return props, chapter, source, model


def test_description_excludes_title_and_unrelated_object_passages(description_case):
    props, chapter, _, model = description_case
    assert props.generate_description(chapter, 'blinds') == 'Blinds: Window coverings drawn closed.'
    prompt = model.call_args.args[0]
    assert 'The blinds were drawn' in prompt
    assert 'The Monkeys Paw' not in prompt
    assert 'The paw was dried' not in prompt
    assert 'Previously saved' not in prompt
    assert props.get_all_props(chapter)['blinds']['description'] == 'Blinds: Window coverings drawn closed.'


@pytest.mark.parametrize('bad', [
    dict(object_name='Paw', description='A dried paw.', evidence_quotes=['The blinds were drawn']),
    dict(object_name='Blinds', description='A dried paw.', evidence_quotes=['The blinds were drawn']),
    dict(object_name='Blinds', description='Blinds: Made of gold.', evidence_quotes=['The golden blinds']),
    dict(object_name='Blinds', description='Blinds: Fire.', evidence_quotes=['the fire burned brightly.']),
])
def test_wrong_object_or_invalid_evidence_preserves_saved_description(description_case, bad):
    props, chapter, _, model = description_case
    model.return_value = bad
    with pytest.raises(ValueError, match='valid source evidence'):
        props.generate_description(chapter, 'blinds')
    assert props.get_all_props(chapter)['blinds']['description'] == 'Previously saved'


def test_absent_object_does_not_generate_from_book_knowledge(description_case):
    props, chapter, source, model = description_case
    source.find_all('paragraph')[1].decompose()
    assert props.generate_description(chapter, 'blinds') == 'No description found.'
    model.assert_not_called()


def test_aliases_use_whole_words(description_case):
    props, chapter, source, _ = description_case
    source.find_all('paragraph')[1].phrase.string = 'A warm room with curtains drawn.'
    passages, _ = props.description_passages(chapter, ['arm'])
    assert passages == []
    passages, _ = props.description_passages(chapter, ['blinds', 'curtains'])
    assert passages == ['A warm room with curtains drawn.']


def test_compound_object_can_be_established_across_shortened_mentions(description_case):
    props, chapter, source, model = description_case
    source.clear()
    source.append(BeautifulSoup('<chapter><paragraph><phrase>Father and son were at chess.</phrase></paragraph>'
        '<paragraph><phrase>He surveyed the board.</phrase></paragraph>'
        '<paragraph><phrase>The paw was dried to a mummy.</phrase></paragraph></chapter>', 'xml').chapter)
    props.save_props(chapter, {'board': {'name': 'chess board', 'description': '', 'alias': []}})
    model.return_value = dict(object_name='chess board', description='Chess board: An eight-by-eight grid of alternating light and dark squares.',
        evidence_quotes=['Father and son were at chess.', 'He surveyed the board.'])
    assert props.generate_description(chapter, 'board').startswith('Chess board:')
    prompt = model.call_args.args[0]
    assert 'Father and son were at chess.' in prompt and 'He surveyed the board.' in prompt
    assert 'The paw was dried' not in prompt
    assert 'Basic defining features' in prompt


def test_compound_evidence_must_cover_every_name_component(description_case):
    props, chapter, source, model = description_case
    source.clear()
    source.append(BeautifulSoup('<chapter><paragraph><phrase>They played chess.</phrase></paragraph>'
        '<paragraph><phrase>He surveyed the board.</phrase></paragraph></chapter>', 'xml').chapter)
    props.save_props(chapter, {'board': {'name': 'chess board', 'description': 'Existing', 'alias': []}})
    model.return_value = dict(object_name='chess board', description='Chess board: A grid.',
        evidence_quotes=['He surveyed the board.'])
    with pytest.raises(ValueError, match='valid source evidence'):
        props.generate_description(chapter, 'board')
    assert props.get_all_props(chapter)['board']['description'] == 'Existing'


def test_prop_extraction_refreshes_only_invalid_cached_chunk(description_case, monkeypatch):
    props, chapter, _, model = description_case
    monkeypatch.setattr(props, 'character_exclusions', lambda c: ['Narrator'])
    paw = dict(name='Paw', description='A dried paw', evidence='The paw was dried')
    model.side_effect = [[], {'type': 'object', 'properties': {'result': {'type': 'array'}}}, [paw]]
    assert props.extract_props(chapter) == 1
    first, invalid, retry = model.call_args_list
    assert first.args != invalid.args == retry.args
    assert [call.kwargs.get('force', False) for call in model.call_args_list] == [False, False, True]
    for call in model.call_args_list:
        schema = call.kwargs['response_schema']
        assert schema['type'] == 'array'
        assert set(schema['items']['required']) == {'name', 'description', 'evidence'}
    assert {item['name'] for item in props.get_all_props(chapter).values()} == {'Blinds', 'Paw'}


def test_prop_extraction_splits_persistently_malformed_chunk(description_case, monkeypatch):
    props, chapter, source, model = description_case
    monkeypatch.setattr(props, 'character_exclusions', lambda c: [])
    source.find_all('paragraph')[1].phrase.string = 'The blinds were drawn. ' * 24
    paw = dict(name='Paw', description='A dried paw', evidence='The paw was dried')
    model.side_effect = [[{'name': 'Incomplete'}], {}, [], paw, []]
    assert props.extract_props(chapter) == 1
    assert model.call_count == 5
    assert len(model.call_args_list[2].args[0]) < len(model.call_args_list[0].args[0])


def test_invalid_prop_list_cannot_silently_finish_or_overwrite_props(description_case, monkeypatch):
    props, chapter, _, model = description_case
    monkeypatch.setattr(props, 'character_exclusions', lambda c: [])
    before = props.get_all_props(chapter)
    model.return_value = [{'type': 'object'}]
    with pytest.raises(props.InvalidPropList):
        props.extract_props(chapter)
    assert model.call_count == 2
    assert props.get_all_props(chapter) == before
