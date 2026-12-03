"""Punctuation stays attached without mixing dialogue and narration."""
import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location('phrase_speech',
    Path(__file__).parents[1] / 'src/artifact_editor/chapter/speech.py')
speech = importlib.util.module_from_spec(spec)
spec.loader.exec_module(speech)


def phrase(text, run=0, **changes):
    return dict(spoken=text, delta=[{'insert': text, 'speech_run': run}],
                latex=text, section_type='chapter_text', section_index=0,
                typesetting_method='plain', **changes)


def render(ops):
    return ''.join(op['insert'] for op in ops)


@pytest.mark.parametrize('punctuation', [', ', '. ', '; ', '… ', '?! ', '— '])
def test_punctuation_after_closing_quote_joins_dialogue_and_keeps_narrator_separate(punctuation):
    phrases = [phrase('"If a program can\'t rewrite its own code"', 1),
               phrase(punctuation, 2), phrase('he asked, ', 2), phrase('"what good is it?"', 3)]
    original = ''.join(p['spoken'] for p in phrases)
    positions = speech.fold_phrase_fragments(phrases, [(3, 'later.png')], render)
    assert [p['spoken'] for p in phrases] == [
        '"If a program can\'t rewrite its own code"' + punctuation, 'he asked, ', '"what good is it?"']
    assert ''.join(p['spoken'] for p in phrases) == original
    assert positions == [(2, 'later.png')]
    assert phrases[0]['latex'] == render(phrases[0]['delta'])


def test_one_word_narration_stays_outside_dialogue():
    phrases = [phrase('“Come here,”', 1), phrase('please.', 2)]
    speech.fold_phrase_fragments(phrases, [], render)
    assert len(phrases) == 2


def test_story_of_mel_phrase_120_comma_stays_with_deck():
    phrases = [phrase('"deck"', 17), phrase(', ', 18),
               phrase('and some of the salesmen felt it was too fair, ', 18)]
    speech.fold_phrase_fragments(phrases, [], render)
    assert [p['spoken'] for p in phrases] == [
        '"deck", ', 'and some of the salesmen felt it was too fair, ']


def test_opening_quote_fragment_stays_with_following_dialogue():
    phrases = [phrase('Mel called the locations the ', 0), phrase('"', 1),
               phrase('most pessimum"', 1), phrase('.\n\n', 2)]
    speech.fold_phrase_fragments(phrases, [], render)
    assert [p['spoken'] for p in phrases] == [
        'Mel called the locations the ', '"most pessimum".\n\n']


@pytest.mark.parametrize('boundary', ['paragraph', 'section', 'method', 'illustration'])
def test_fragment_merging_respects_hard_boundaries(boundary):
    phrases = [phrase('Quoted text', 1), phrase(', ', 2)]
    images = []
    if boundary == 'paragraph':
        phrases[0]['spoken'] += '\n\n'
    elif boundary == 'section':
        phrases[1]['section_index'] = 1
    elif boundary == 'method':
        phrases[1]['typesetting_method'] = 'verse'
    else:
        images = [(1, 'source.png')]
    speech.fold_phrase_fragments(phrases, images, render)
    assert len(phrases) == 2


def test_existing_one_word_fold_preserves_words_and_layout():
    phrases = [phrase('The key '), phrase('gleamed.\n')]
    speech.fold_phrase_fragments(phrases, [], render)
    assert len(phrases) == 1
    assert phrases[0]['spoken'] == phrases[0]['latex'] == 'The key gleamed.\n'
