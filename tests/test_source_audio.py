import json
from pathlib import Path
import sys
from types import SimpleNamespace
import wave
import xml.etree.ElementTree as ET

import pytest

from artifact_editor.tts.source_audio import (
    alignment_tokens, extract, fingerprint, index_phrases, matches_numbered_heading, tokens, reuse_title_author,
)


def test_editing_a_heading_reuses_only_a_verified_number_only_recording():
    from bs4 import BeautifulSoup

    chapter = SimpleNamespace(number=1)
    phrase = BeautifulSoup('<phrase section_type="chapter_page">1</phrase>', 'xml').phrase
    record = {'tokens': ['chapter', '1'], 'recorded_text': 'one', 'heading_match': {'chapter': 1}}
    assert matches_numbered_heading(chapter, phrase, record)
    assert not matches_numbered_heading(chapter, phrase, dict(record, recorded_text='chapter one'))
    assert not matches_numbered_heading(chapter, phrase, dict(record, heading_match={'chapter': 2}))
    assert not matches_numbered_heading(chapter, phrase, dict(record, reuse_from={'chapter': 0}))
    phrase['section_type'] = 'chapter_text'
    assert not matches_numbered_heading(chapter, phrase, record)


def test_repeated_phrases_and_missing_passages_keep_chapter_order():
    phrases = ET.fromstring('''<chapter><phrase id="a">Hello Jack.</phrase>
        <phrase id="b">He waited.</phrase><phrase id="c">Hello Jack.</phrase>
        <phrase id="d">An omitted sentence.</phrase></chapter>''')
    words = [{'text': text, 'start': i * .3, 'end': i * .3 + .25}
             for i, text in enumerate('Hello Jack He waited Hello Jack'.split())]
    result = index_phrases(list(phrases), words)
    assert result['a']['start'] == 0
    assert result['c']['start'] == pytest.approx(1.2)
    assert 'error' in result['d']


def test_small_reading_variations_are_accepted_but_large_drift_is_rejected():
    phrase = ET.fromstring('<phrase id="a">Hello Jack</phrase>')
    words = [{'text': 'hello', 'start': 0, 'end': .3},
             {'text': 'dear', 'start': .4, 'end': .6},
             {'text': 'jack', 'start': .7, 'end': 1}]
    result = index_phrases([phrase], words)['a']
    assert (result['start'], result['end']) == (0, 1)
    assert result['match_type'] == 'estimated'
    words.pop(1)
    words[-1].update(start=10, end=11)
    assert 'error' in index_phrases([phrase], words)['a']


def timed_words(text):
    return [{'text': word, 'start': i * .3, 'end': (i + 1) * .3}
            for i, word in enumerate(text.split())]


def test_preface_is_excluded_and_sentence_order_is_preserved():
    preface = 'This is a public domain recording read by Paul Harvey'.split()
    phrases = ET.fromstring('<chapter><phrase id="a">Tip walked into the room.</phrase>'
        '<phrase id="b">Hello Jack.</phrase><phrase id="c">They sat beside the window.</phrase></chapter>')
    words = timed_words(' '.join(preface) + ' Tip walked into the room Hello dear Jack They sat beside the window')
    result = index_phrases(list(phrases), words)
    assert result['a']['start'] == pytest.approx(len(preface) * .3)
    assert result['b']['match_type'] == 'estimated'
    assert result['a']['end'] <= result['b']['start'] <= result['b']['end'] <= result['c']['start']


def test_missing_word_gets_rough_boundaries_within_an_anchored_sentence():
    phrases = ET.fromstring('<chapter><phrase id="a">Tip carefully walked</phrase>'
        '<phrase id="b">over the old wooden bridge.</phrase><phrase id="c">He stopped beside the gate.</phrase></chapter>')
    result = index_phrases(list(phrases), timed_words(
        'Tip carefully walked the old wooden bridge He stopped beside the gate'))
    assert all('error' not in p for p in result.values())
    assert result['b']['match_type'] == 'estimated'
    assert result['b']['sentence_anchor_coverage'] > .8
    assert result['a']['end'] <= result['b']['start'] <= result['b']['end'] <= result['c']['start']


def test_wholly_unmatched_sentence_is_not_filled_from_neighboring_sentences():
    phrases = ET.fromstring('<chapter><phrase id="a">He entered the old house.</phrase>'
        '<phrase id="b">A terrible storm destroyed the valley.</phrase>'
        '<phrase id="c">He walked toward the window.</phrase></chapter>')
    result = index_phrases(list(phrases), timed_words('He entered the old house He walked toward the window'))
    assert 'error' not in result['a'] and 'error' not in result['c']
    assert 'error' in result['b']


def test_compound_names_and_bounded_spelling_variants_preserve_original_tokens():
    phrases = ET.fromstring('<chapter><phrase id="a">When you met us?</phrase>'
                           '<phrase id="b">Tip asked the Woggle Bug.</phrase>'
                           '<phrase id="c">Nowhere in particular.</phrase></chapter>')
    result = index_phrases(list(phrases), timed_words(
        'when you met us tipp asked the wagglebug nowhere in particular'))
    assert 'error' not in result['b']
    assert result['b']['tokens'] == ['tip', 'asked', 'the', 'woggle', 'bug']
    assert result['b']['matched_variants'] == [
        {'expected': 'tip', 'recorded': 'tipp'}, {'expected': 'wogglebug', 'recorded': 'wagglebug'}]


def test_omitted_narrator_tag_does_not_disable_fully_recorded_dialogue():
    phrases = ET.fromstring('<chapter><phrase id="a">Will you go?</phrase>'
                           '<phrase id="b">“Certainly,” </phrase>'
                           '<phrase id="c">answered the Gump.</phrase>'
                           '<phrase id="d">I prefer the air.</phrase></chapter>')
    result = index_phrases(list(phrases), timed_words('will you go certainly i prefer the air'))
    assert 'error' not in result['b']
    assert 'error' in result['c']


def test_omitted_opening_interjection_does_not_disable_recorded_exclamation():
    phrases = ET.fromstring('<chapter><phrase id="a">Addressing the soldier.</phrase>'
                           '<phrase id="b">“Oh! Your Majesty! The city is conquered!”</phrase>'
                           '<phrase id="c">He gasped.</phrase></chapter>')
    result = index_phrases(list(phrases), timed_words(
        'addressing the soldier your majesty the city is conquered he gasped'))
    assert 'error' not in result['b']


def test_contractions_do_not_require_identical_wording():
    phrase = ET.fromstring('<phrase id="a">I am sorry to say.</phrase>')
    result = index_phrases([phrase], timed_words("I'm sorry to say"))['a']
    assert 'error' not in result
    assert result['start'] == 0 and result['end'] == pytest.approx(1.2)


def test_initials_and_titles_do_not_create_zero_coverage_sentences():
    phrases = ET.fromstring('<chapter><phrase id="a">Mr. H. M. Woggle Bug T. E.</phrase>'
                           '<phrase id="b">He quickly crossed the room.</phrase></chapter>')
    result = index_phrases(list(phrases), timed_words('mr h m woggle bug t he quickly crossed the room'))
    assert all('error' not in record for record in result.values())
    assert result['a']['sentence_anchor_coverage'] > .5


def test_unrecorded_headings_do_not_reduce_coverage_of_heading_or_story():
    phrases = ET.fromstring('''<chapter>
        <phrase id="title">The Marvelous Land of Oz\n</phrase>
        <phrase id="author">by L. Frank Baum\n\n</phrase>
        <phrase id="heading">Chapter 5\nThe Awakening of the Saw-Horse\n\n</phrase>
        <phrase id="a">The Saw-Horse, </phrase>
        <phrase id="b">finding himself alive, </phrase>
        <phrase id="c">seemed even more astonished than Tip.</phrase>
        </chapter>''')
    result = index_phrases(list(phrases), timed_words(
        'chapter five the awakening of the sawhorse '
        'the sawhorse finding himself alive seemed even more astonished than tip'))
    assert 'error' in result['title'] and 'error' in result['author']
    assert all('error' not in result[k] for k in ('heading', 'a', 'b', 'c'))
    assert result['heading']['sentence_anchor_coverage'] == 1
    assert result['a']['tokens'] == ['the', 'saw', 'horse']
    assert result['a']['recorded_text'] == 'the sawhorse'
    assert result['a']['end'] <= result['b']['start']


def test_blank_line_inside_one_phrase_separates_sentence_coverage():
    phrase = ET.fromstring('<phrase id="a">Missing heading\n\nActual story sentence.</phrase>')
    result = index_phrases([phrase], timed_words('Actual story sentence'))['a']
    assert result['sentence_anchor_coverage'] == 0
    assert 'error' in result


@pytest.mark.parametrize('number', ['ii', 'two', '2'])
def test_missing_book_title_cannot_steal_words_from_spoken_chapter_heading(number):
    phrases = ET.fromstring('''<chapter>
        <phrase id="title">The Marvelous Land of Oz\n</phrase>
        <phrase id="author">by L. Frank Baum\n\n</phrase>
        <phrase id="heading">Chapter 2\nThe Marvelous Powder of Life\n\n</phrase>
        <phrase id="story">After considering the matter carefully.</phrase>
        </chapter>''')
    words = timed_words('preface material chapter ' + number +
                        ' the marvelous pouter of life after considering the matter carefully')
    result = index_phrases(list(phrases), words)
    heading = result['heading']
    assert 'error' not in heading
    assert heading['anchor_coverage'] == .857
    assert heading['start'] == words[2]['start']
    assert heading['end'] == words[8]['end']
    assert result['title']['anchor_coverage'] == 0
    assert result['author']['anchor_coverage'] == 0
    assert result['story']['start'] == words[9]['start']
    assert heading['tokens'] == tokens('Chapter 2 The Marvelous Powder of Life')


def test_spoken_book_title_is_preserved_before_chapter_boundary():
    phrases = ET.fromstring('''<chapter>
        <phrase id="title">The Marvelous Land of Oz\n\n</phrase>
        <phrase id="heading">Chapter 2\nThe Marvelous Powder of Life\n\n</phrase>
        <phrase id="story">After considering the matter carefully.</phrase>
        </chapter>''')
    words = timed_words('a recording of the marvelous land of oz chapter ii '
                        'the marvelous powder of life after considering the matter carefully')
    result = index_phrases(list(phrases), words)
    assert all('error' not in p for p in result.values())
    assert result['title']['start'] == words[3]['start']
    assert result['title']['end'] <= result['heading']['start']


def test_final_spelling_variant_uses_only_its_word_interval_before_credits():
    phrase = ET.fromstring('<phrase id="a">They went to play a game of quoits.</phrase>')
    words = timed_words('They went to play a game of quites End Chapter seven')
    result = index_phrases([phrase], words)['a']
    assert 'error' not in result
    assert result['end'] == words[7]['end']
    assert result['match_type'] == 'estimated'
    assert result['matched_variants'] == [{'expected': 'quoits', 'recorded': 'quites'}]
    assert 'End' not in result['recorded_text']


def test_final_story_variant_before_unrecorded_printed_ending_excludes_credits():
    phrases = ET.fromstring('<chapter><phrase id="a">The riches of content.</phrase>'
                           '<phrase id="b">The End</phrase></chapter>')
    words = timed_words('the riches of contents')
    result = index_phrases(list(phrases), words)
    assert 'error' not in result['a']
    assert result['a']['end'] == words[-1]['end']
    assert 'error' in result['b']


def test_final_word_split_by_asr_stops_before_closing_chapter_announcement():
    phrase = ET.fromstring('<phrase id="a">He was soon fast asleep.</phrase>')
    words = timed_words('he was soon fast to sleep end of chapter five')
    result = index_phrases([phrase], words)['a']
    assert 'error' not in result
    assert result['end'] == words[5]['end']
    assert result['matched_variants'] == [{'expected': 'asleep', 'recorded': 'to sleep'}]


@pytest.mark.parametrize('ending', ['oh', 'o o h'])
def test_stretched_exclamations_match_spoken_oh_with_original_text_preserved(ending):
    text = '“O--h! O-o-o-o-o! Ouch! Murder! Fire! O-o-h!” '
    phrases = ET.fromstring('<chapter><phrase id="a">he gasped;</phrase>'
        '<phrase id="b" speaker="Tip">' + text + '</phrase>'
        '<phrase id="c">and here he rolled upon the bottom of the nest.</phrase></chapter>')
    words = timed_words('he gasped oh oh ouch murder fire ' + ending +
                        ' and here he rolled upon the bottom of the nest')
    result = index_phrases(list(phrases), words)
    record = result['b']
    assert 'error' not in record
    assert record['anchor_coverage'] == record['sentence_anchor_coverage'] == 1
    assert record['tokens'] == tokens(text)
    assert record['speaker'] == 'Tip'
    assert record['start'] == words[2]['start']
    assert record['end'] == result['c']['start']
    assert result['a']['end'] <= record['start']


def test_plain_initials_are_not_normalized_as_stretched_exclamations():
    assert alignment_tokens('O. H. Henry') == ['o', 'h', 'henry']
    phrase = ET.fromstring('<phrase id="a">Oh! O. H. Henry.</phrase>')
    assert 'error' not in index_phrases([phrase], timed_words('oh o h henry'))['a']


def test_reference_correction_does_not_turn_spoken_oh_into_letter_names():
    import importlib.util
    spec = importlib.util.spec_from_file_location('align_exclamations',
        Path(__file__).resolve().parents[1] / 'scripts/align_source_audio.py')
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    phrase = ET.fromstring('<phrase>he gasped painfully O--h! And here he rolled.</phrase>')
    words = timed_words('he gasped painfully oh and here he rolled')
    corrected, audit = script.reference_words({'segments': [{'words': words}]}, [phrase])
    assert corrected == words
    assert audit == []


def test_standalone_roman_chapter_numeral_is_given_to_mfa_as_spoken_number():
    import importlib.util
    spec = importlib.util.spec_from_file_location('align_roman_heading',
        Path(__file__).resolve().parents[1] / 'scripts/align_source_audio.py')
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    words = [{'text': 'xiv', 'start': 14, 'end': 15}]
    corrected, _ = script.spoken_reference_words(words, heading_number=14)
    assert corrected[0]['text'] == 'fourteen'
    untouched, _ = script.spoken_reference_words(words, heading_number=15)
    assert untouched[0]['text'] == 'xiv'
    pronoun, _ = script.spoken_reference_words([{'text': 'i', 'start': 20, 'end': 21}], heading_number=1)
    assert pronoun[0]['text'] == 'i'


def test_mfa_reference_expands_separate_roman_chapter_word_and_keeps_intervals():
    import importlib.util
    spec = importlib.util.spec_from_file_location('align_spoken_reference',
        Path(__file__).resolve().parents[1] / 'scripts/align_source_audio.py')
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    words = timed_words('chapter xx the scarecrow appeals to glinda')
    corrected, audit = script.spoken_reference_words(words)
    assert corrected[1] == dict(words[1], text='twenty')
    assert corrected[0] == words[0]
    assert corrected[2:] == words[2:]
    assert words[1]['text'] == 'xx'
    assert audit == [{'heard': 'xx', 'reference': 'twenty', 'start': words[1]['start'],
                      'end': words[1]['end'], 'reason': 'spoken_form'}]


@pytest.mark.parametrize('number,spoken', [('20', 'twenty'), ('21', 'twenty one'),
                                        ('22', 'twenty two'), ('23', 'twenty three'), ('24', 'twenty four')])
def test_spoken_chapter_numbers_from_mfa_match_the_numeric_book_heading(number, spoken):
    phrase = ET.fromstring('<phrase id="a">Chapter ' + number + '\nThe Journey\n\n</phrase>')
    words = timed_words('chapter ' + spoken + ' the journey')
    result = index_phrases([phrase], words)['a']
    assert 'error' not in result
    assert result['start'] == 0 and result['end'] == words[-1]['end']
    assert result['anchor_coverage'] == 1


@pytest.mark.parametrize('closing', ['End Chapter seven', 'End of Chapter seven'])
def test_closing_announcement_cannot_supply_missing_opening_heading(closing):
    phrases = ET.fromstring('''<chapter>
        <phrase id="heading">Chapter 7 His Majesty the Scarecrow\n\n</phrase>
        <phrase id="story">I suppose every reader knows what a scarecrow is.</phrase>
        <phrase id="last">They went to play a game of quoits.</phrase></chapter>''')
    words = timed_words('I suppose every reader knows what a scarecrow is '
                        'They went to play a game of quites ' + closing)
    result = index_phrases(list(phrases), words)
    assert 'error' in result['heading']
    assert 'error' not in result['story']
    assert 'error' not in result['last']
    assert result['story']['start'] == 0
    assert result['last']['end'] < words[-1]['end']


@pytest.mark.parametrize('last,gap', [('credits', 0), ('quites', 4), ('chapter', 0)])
def test_final_word_cannot_expand_into_unrelated_or_distant_closing_material(last, gap):
    phrase = ET.fromstring('<phrase id="a">They went to play a game of quoits.</phrase>')
    words = timed_words('They went to play a game of ' + last)
    words[-1]['start'] += gap
    words[-1]['end'] += gap
    assert 'error' in index_phrases([phrase], words)['a']


def test_opening_recovery_uses_unfiltered_crop_and_preserves_later_words():
    import importlib.util
    spec = importlib.util.spec_from_file_location('align_opening',
        Path(__file__).resolve().parents[1] / 'scripts/align_source_audio.py')
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    phrases = [ET.fromstring('<phrase>Chapter 7 His Majesty the Scarecrow\n\n</phrase>')]
    def segment(text, start, end):
        return {'text': text, 'start': start, 'end': end,
                'words': [{'text': text, 'start': start, 'end': end}]}
    later = segment('Later story.', 40, 42)
    original = {'duration': 650, 'segments': [segment('I suppose.', 24, 31), later]}
    calls = []
    def transcribe(path, vad):
        calls.append(vad)
        return [segment('Chapter seven His Majesty the Scarecrow.', 17, 22),
                segment('I suppose.', 24, 31)]
    recovered = script.recover_opening(original, phrases, 'chapter.mp3', transcribe,
                                       lambda args: None)
    assert calls == [False]
    assert recovered['segments'][0]['start'] == 17
    assert recovered['segments'][-1] == later
    assert original['segments'][0]['start'] == 24
    assert script.recover_opening(recovered, phrases, 'chapter.mp3', transcribe,
                                  lambda args: None) is recovered
    assert calls == [False]
    # A crop without a recovered heading must never replace the original ASR.
    assert script.recover_opening(original, phrases, 'chapter.mp3',
        lambda *_: [segment('Public domain recording.', 0, 3)], lambda _: None) is original


def test_opening_recovery_probes_numeral_context_after_long_crop_misses_chapter():
    import importlib.util
    spec = importlib.util.spec_from_file_location('align_focused_opening',
        Path(__file__).resolve().parents[1] / 'scripts/align_source_audio.py')
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    def segment(text, start, end):
        return {'text': text, 'start': start, 'end': end,
                'words': [{'text': text, 'start': start, 'end': end}]}
    original = {'duration': 100, 'segments': [segment('Public domain.', 1, 7),
                segment('XIV', 10.6, 11), segment('Later story.', 40, 42)]}
    phrases = [ET.fromstring('<phrase>Chapter 14</phrase>')]
    responses = iter([[segment('XIV', 10.6, 11), segment('They soon discovered.', 15.5, 17)],
                      [segment('Chapter fourteen', 1.5, 2.5)]])
    commands = []
    result = script.recover_opening(original, phrases, 'recording.mp3',
        lambda *_: next(responses), commands.append)
    assert len(commands) == 2
    assert commands[1][commands[1].index('-ss') + 1] == pytest.approx(7.6)
    assert result['segments'][0] == original['segments'][0]
    assert result['segments'][1]['start'] == pytest.approx(9.1)
    assert result['segments'][2]['text'] == 'They soon discovered.'
    assert result['segments'][-1] == original['segments'][-1]


def test_sentence_coverage_can_be_relaxed_in_measured_steps_but_not_disabled():
    phrase = ET.fromstring('<phrase id="a">start one a long missing middle portion someday ends here.</phrase>')
    words = timed_words('start one x y z q r s ends here')
    strict = index_phrases([phrase], words, minimum_sentence_coverage=.5)['a']
    relaxed = index_phrases([phrase], words, minimum_sentence_coverage=.4)['a']
    assert strict['sentence_anchor_coverage'] == .4
    assert strict['error'].startswith('Too few')
    assert 'error' not in relaxed
    with pytest.raises(ValueError, match='greater than zero'):
        index_phrases([phrase], words, minimum_sentence_coverage=0)


def test_only_missing_title_and_author_reuse_nearest_earlier_native_recording():
    def missing(text):
        return {'tokens': tokens(text), 'error': 'not in this recording'}
    def native(text, start):
        return dict(tokens=tokens(text), start=start, end=start + 1, match_type='exact')
    def chapter(voice='Paul Harvey', title=None):
        return {'voice': voice, 'phrases': {
            'title': title or missing('Book Title'), 'author': missing('By Writer'),
            'chapter': missing('Chapter One'), 'story': missing('Book Title')}}
    data = {1: chapter(title=native('Book Title', 1)), 2: chapter(),
            3: chapter(title=native('Book Title', 9)), 4: chapter(), 5: chapter('Other narrator')}
    data[1]['phrases']['author'] = native('By Writer', 3)
    reuse_title_author(data, 'Book Title', 'Writer')
    assert data[2]['phrases']['title']['reuse_from'] == {'chapter': 1, 'phrase': 'title'}
    assert data[4]['phrases']['title']['reuse_from']['chapter'] == 3
    assert data[4]['phrases']['author']['reuse_from']['chapter'] == 1
    assert 'reuse_from' not in data[3]['phrases']['title']
    assert all('error' in data[n]['phrases']['chapter'] and 'error' in data[n]['phrases']['story'] for n in data)
    assert 'error' in data[5]['phrases']['title']
    # Removing the original author match invalidates borrowers, rather than
    # promoting a previously borrowed clip into a chain of references.
    data[1]['phrases']['author'] = missing('By Writer')
    reuse_title_author(data, 'Book Title', 'Writer')
    assert 'error' in data[2]['phrases']['author'] and 'error' in data[4]['phrases']['author']


def test_a_future_chapter_is_not_used_for_an_earlier_missing_heading():
    data = {1: {'voice': 'Paul Harvey', 'phrases': {'t': {'tokens': ['book'], 'error': 'missing'}}},
            2: {'voice': 'Paul Harvey', 'phrases': {'t': {'tokens': ['book'], 'start': 0, 'end': 1}}}}
    reuse_title_author(data, 'Book', 'Writer')
    assert 'error' in data[1]['phrases']['t']


def test_title_and_author_can_be_split_differently_across_chapters():
    data = {1: {'voice': 'Paul Harvey', 'words': timed_words('Book Title By Writer'),
                'phrases': {'t': {'tokens': ['book', 'title'], 'start': 0, 'end': .6},
                            'a': {'tokens': ['by', 'writer'], 'start': .6, 'end': 1.2}}},
            2: {'voice': 'Paul Harvey', 'phrases': {
                't': {'tokens': ['book', 'title', 'by'], 'error': 'missing'},
                'a': {'tokens': ['writer'], 'error': 'missing'}}}}
    reuse_title_author(data, 'Book Title', 'Writer')
    title = data[2]['phrases']['t']
    author = data[2]['phrases']['a']
    assert title['reuse_from'] == {'chapter': 1, 'heading': 'book title by'}
    assert author['reuse_from'] == {'chapter': 1, 'heading': 'writer'}
    assert title['start'] == 0 and title['end'] == pytest.approx(.9)
    assert author['start'] == pytest.approx(.9) and author['end'] == pytest.approx(1.2)


def test_unicode_and_pronunciation_markup_normalize():
    assert tokens('“Don’t,” [Tip](/tɪp/) said.') == ["don't", 'tip', 'said']
    assert tokens('ìIím hungry,î said Tip. ìIt wonít work.î') == ["i'm", 'hungry', 'said', 'tip', 'it', "won't", 'work']
    assert tokens('�I�m afraid,� he said.') == ["i'm", 'afraid', 'he', 'said']


def test_empty_and_punctuation_only_fragments_are_absent_from_alignment():
    phrases = ET.fromstring('<chapter><phrase id="a">He waited.</phrase>'
        '<phrase id="empty"/><phrase id="punct">. — “ ”</phrase>'
        '<phrase id="b">Then he left.</phrase></chapter>')
    result = index_phrases(list(phrases), timed_words('He waited Then he left'))
    assert set(result) == {'a', 'b'}
    assert all('error' not in p for p in result.values())


def test_reference_corrections_keep_unmatched_passages_and_audit_changes():
    import importlib.util
    path = Path(__file__).parents[1] / 'scripts/align_source_audio.py'
    spec = importlib.util.spec_from_file_location('align_source_audio', path)
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    heard = 'a public domain introduction the old witch momby went back home'.split()
    transcript = {'segments': [{'words': [dict(text=text, start=i, end=i + .8)
                                         for i, text in enumerate(heard)]}]}
    phrases = [ET.fromstring('<phrase>The old witch Mombi went back home</phrase>')]
    corrected, audit = script.reference_words(transcript, phrases)
    assert [w['text'] for w in corrected] == 'a public domain introduction the old witch mombi went back home'.split()
    assert audit[0]['heard'] == 'momby'
    assert audit[0]['reference'] == 'mombi'


def test_extract_actual_pcm_and_reject_edited_text_or_audio(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path)))
    root = tmp_path / 'Author/Book/source/audio/Paul Harvey'
    root.mkdir(parents=True)
    source = root / 'chapter.mp3'
    # ffmpeg detects input by contents, so use a short deterministic PCM fixture.
    with wave.open(str(source), 'wb') as audio:
        audio.setparams((1, 2, 24000, 0, 'NONE', 'not compressed'))
        audio.writeframes(b'\x00\x10' * 48000)
    alignment = root / 'alignment'
    alignment.mkdir()
    stat = source.stat()
    data = {'voice': 'Paul Harvey', 'audio': 'source/audio/Paul Harvey/chapter.mp3', 'audio_size': stat.st_size,
            'audio_mtime_ns': stat.st_mtime_ns, 'audio_sha256': fingerprint(source), 'duration': 2,
            'phrases': {'a': {'tokens': ['hello'], 'start': .5, 'end': 1.25}}}
    (alignment / '0001.json').write_text(json.dumps(data))
    chapter = SimpleNamespace(bookdir='Author/Book', number=1)
    phrase = SimpleNamespace(get=lambda key: 'a' if key == 'id' else None,
                             get_text=lambda separator: 'hello')
    target = tmp_path / 'clip.wav'
    extract(chapter, phrase, target, 'Paul Harvey')
    with wave.open(str(target)) as clip:
        assert clip.getnframes() / clip.getframerate() == pytest.approx(.75)
        assert clip.getframerate() == 24000
    # The second recording is shorter than the borrowed clip. Validation must
    # use the donor recording's identity and duration.
    second = root / 'chapter2.mp3'
    with wave.open(str(second), 'wb') as audio:
        audio.setparams((1, 2, 24000, 0, 'NONE', 'not compressed'))
        audio.writeframes(b'\x00\x00' * 2400)
    second_stat = second.stat()
    (alignment / '0002.json').write_text(json.dumps({
        'voice': 'Paul Harvey', 'audio': 'source/audio/Paul Harvey/chapter2.mp3',
        'audio_size': second_stat.st_size, 'audio_mtime_ns': second_stat.st_mtime_ns,
        'audio_sha256': fingerprint(second), 'duration': .1,
        'phrases': {'a': {'tokens': ['hello'], 'start': .5, 'end': 1.25,
                          'reuse_from': {'chapter': 1, 'phrase': 'a'}}}}))
    borrowed_chapter = SimpleNamespace(bookdir='Author/Book', number=2)
    extract(borrowed_chapter, phrase, target, 'Paul Harvey')
    with wave.open(str(target)) as clip:
        assert clip.getnframes() / clip.getframerate() == pytest.approx(.75)
        assert clip.readframes(4) == b'\x00\x10' * 4
    phrase.get_text = lambda separator: 'edited'
    with pytest.raises(ValueError, match='changed'):
        extract(chapter, phrase, target, 'Paul Harvey')
    phrase.get_text = lambda separator: 'hello'
    source.write_bytes(b'changed')
    with pytest.raises(ValueError, match='recording has changed'):
        extract(chapter, phrase, target, 'Paul Harvey')
    with pytest.raises(ValueError, match='recording has changed'):
        extract(borrowed_chapter, phrase, target, 'Paul Harvey')


def test_opening_recovery_restores_title_and_byline_without_a_chapter_heading():
    import importlib.util
    spec = importlib.util.spec_from_file_location('align_book_opening',
        Path(__file__).resolve().parents[1] / 'scripts/align_source_audio.py')
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)

    def segment(text, start, end):
        return {'text': text, 'start': start, 'end': end,
                'words': [{'text': text, 'start': start, 'end': end}]}

    phrases = [ET.fromstring('<phrase>Casey at the Bat</phrase>'),
               ET.fromstring('<phrase>By Ernest Lawrence Thayer</phrase>')]
    title = segment('Casey at the Bat by Ernest Lawrence Thayer', 1, 5)
    later = segment('It looked extremely rocky.', 9, 12)
    original = {'duration': 100, 'segments': [later], 'opening_recovery': {'version': 2}}
    result = script.recover_opening(original, phrases, 'recording.mp3',
        lambda _, vad: [title] if vad is False else [], lambda _: None,
        title='Casey at the Bat', author='Ernest Lawrence Thayer')
    assert result['segments'] == [title, later]


def test_trailing_display_heading_can_use_adjacent_recording_opening():
    from artifact_editor.tts.source_audio import reuse_adjacent_headings
    import copy
    heading = 'THE TALE OF THE LOST LAND\n\n'
    failed = {'tokens': tokens(heading), 'error': 'Too few matching words'}
    manifests = {1: {'voice': 'Reader', 'duration': 100, 'phrases': {
        'before': {'tokens': ['read', 'as', 'follows'], 'start': 85, 'end': 90}, 'heading': failed}},
        2: {'voice': 'Reader', 'words': timed_words('chapter one the tale of the lost land'),
            'phrases': {'chapter': {'tokens': ['chapter', 'one'], 'start': 0, 'end': .6},
                        'story': {'tokens': ['story', 'begins'], 'start': 5, 'end': 6}}}}
    snapshots = {1: {'phrases': [{'id': 'heading', 'text': heading}]}}
    original = copy.deepcopy(manifests)
    reuse_adjacent_headings(manifests, snapshots)
    result = manifests[1]['phrases']['heading']
    assert result['reuse_from'] == {'chapter': 2, 'heading': 'boundary:1:heading', 'adjacent_heading': True}
    assert (result['start'], result['end']) == pytest.approx((.6, 2.4))
    assert result['local_match'] == failed
    assert manifests[2]['heading_clips']['boundary:1:heading']['boundary_for'] == 1
    # Story sentences, distant material, other voices and unknown words stay errors.
    for mutation in ('sentence', 'late', 'voice', 'unknown'):
        current = copy.deepcopy(original)
        snapshot = copy.deepcopy(snapshots)
        if mutation == 'sentence': snapshot[1]['phrases'][0]['text'] = heading.lower()
        if mutation == 'late': current[2]['words'] = [dict(w, start=w['start'] + 100, end=w['end'] + 100) for w in current[2]['words']]
        if mutation == 'voice': current[2]['voice'] = 'Other'
        if mutation == 'unknown': current[2]['words'][3]['unknown'] = True
        reuse_adjacent_headings(current, snapshot)
        assert current[1]['phrases']['heading'].get('error')


def test_adjacent_heading_extraction_uses_verified_next_recording(tmp_path, monkeypatch):
    from artifact_editor.tts.source_audio import locate
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path)))
    root = tmp_path / 'Author/Book/source/audio/Reader'
    alignment = root / 'alignment'
    alignment.mkdir(parents=True)
    for n, frames in [(1, 2400), (2, 48000)]:
        path = root / f'chapter_{n:04d}.wav'
        with wave.open(str(path), 'wb') as audio:
            audio.setparams((1, 2, 24000, 0, 'NONE', 'not compressed'))
            audio.writeframes(b'\x00\x10' * frames)
        info = path.stat()
        manifest = dict(voice='Reader', audio=str(path.relative_to(tmp_path/'Author/Book')),
                        duration=frames/24000, audio_size=info.st_size,
                        audio_mtime_ns=info.st_mtime_ns, audio_sha256=fingerprint(path), phrases={})
        if n == 1:
            manifest['phrases']['a'] = dict(tokens=['lost', 'land'], start=.5, end=1.25,
                reuse_from=dict(chapter=2, heading='boundary:1:a', adjacent_heading=True))
        else:
            manifest['heading_clips'] = {'boundary:1:a': dict(tokens=['lost', 'land'], start=.5, end=1.25, boundary_for=1)}
            donor = manifest
        (alignment/f'{n:04d}.json').write_text(json.dumps(manifest))
    chapter = SimpleNamespace(bookdir='Author/Book', number=1)
    phrase = SimpleNamespace(get=lambda key, *args: 'a' if key == 'id' else None,
                             get_text=lambda separator: 'lost land')
    path, start, end = locate(chapter, phrase, 'Reader')
    assert path == root/'chapter_0002.wav'
    assert (start, end) == (.5, 1.25)
    donor['heading_clips']['boundary:1:a']['boundary_for'] = 99
    (alignment/'0002.json').write_text(json.dumps(donor))
    with pytest.raises(ValueError, match='heading has changed'):
        locate(chapter, phrase, 'Reader')


def test_metadata_recovery_retries_a_short_announcement_without_later_preface():
    import importlib.util
    spec = importlib.util.spec_from_file_location('align_short_opening',
        Path(__file__).resolve().parents[1] / 'scripts/align_source_audio.py')
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    def segment(text, start, end):
        return dict(text=text,start=start,end=end,words=[dict(text=text,start=start,end=end)])
    later = segment('Preface',20,21)
    original = dict(duration=100,segments=[later])
    announcement = segment('Story by Writer',1,5)
    results = iter([[later], [announcement]])
    commands=[]
    recovered=script.recover_opening(original,
        [ET.fromstring('<phrase>Story</phrase>'), ET.fromstring('<phrase>By Writer</phrase>')],
        'audio.mp3', lambda *args: next(results), commands.append, title='Story', author='Writer')
    assert recovered['segments'] == [announcement,later]
    assert commands[-1][commands[-1].index('-t')+1] == 12
    assert recovered['opening_recovery']['version'] == 4


@pytest.mark.parametrize(('number', 'roman', 'spoken'), [(2, 'II', 'Two'), (3, 'III', 'Three')])
def test_standalone_chapter_heading_matches_only_beside_story_anchor(number, roman, spoken):
    phrases = ET.fromstring(f'<chapter><phrase id="title">The Story</phrase>'
        f'<phrase id="heading" type="chapter_title">{roman}.</phrase>'
        '<phrase id="story">Morning light filled the room.</phrase></chapter>')
    words = timed_words('The Story')
    words += [{'text': spoken, 'start': 691.2, 'end': 691.5}]
    words += [dict(w, start=w['start'] + 693, end=w['end'] + 693)
              for w in timed_words('Morning light filled the room')]
    result = index_phrases(list(phrases), words, chapter_number=number)
    heading = result['heading']
    assert heading['tokens'] == [roman.lower()]
    assert heading['spoken_tokens'] == [str(number)]
    assert heading['start'] == 691.2
    assert heading['sentence_anchor_coverage'] == 1
    assert heading['heading_match']['chapter'] == number
    assert result['story']['start'] == 693
    # An omitted heading must not inherit title coverage or become interpolated.
    missing = index_phrases(list(phrases), [w for w in words if w['start'] != 691.2],
                            chapter_number=number)['heading']
    assert 'error' in missing
    assert missing['sentence_anchor_coverage'] == 0


def test_heading_detection_requires_structure_number_and_isolated_unique_audio():
    phrases = ET.fromstring('<chapter><phrase id="heading" type="chapter_title">II.</phrase>'
                            '<phrase id="story">Morning light filled the room.</phrase></chapter>')
    words = [{'text': 'two', 'start': 8, 'end': 8.3}]
    words += [dict(w, start=w['start'] + 10, end=w['end'] + 10)
              for w in timed_words('Morning light filled the room')]
    for number in (None, 3):
        assert 'error' in index_phrases(list(phrases), words, chapter_number=number)['heading']
    phrases[0].attrib.pop('type')
    assert 'error' in index_phrases(list(phrases), words, chapter_number=2)['heading']
    phrases[0].set('type', 'chapter_title')
    for additions in ([{'text': 'two', 'start': 6, 'end': 6.3}],
                      [{'text': 'wanted', 'start': 7.7, 'end': 7.95}],
                      [{'text': 'people', 'start': 8.35, 'end': 8.6}]):
        heard = sorted(words + additions, key=lambda w: w['start'])
        assert 'error' in index_phrases(list(phrases), heard, chapter_number=2)['heading']
    far = [dict(words[0], start=0, end=.3), *words[1:]]
    assert 'error' in index_phrases(list(phrases), far, chapter_number=2)['heading']


def test_zero_duration_asr_word_is_kept_for_mfa():
    import importlib.util
    spec = importlib.util.spec_from_file_location('source_alignment_script',
        Path(__file__).resolve().parents[1] / 'scripts/align_source_audio.py')
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    words = [{'text': 'by', 'start': 2.66, 'end': 3.26},
             {'text': 'w', 'start': 3.26, 'end': 3.56},
             {'text': 'w', 'start': 3.56, 'end': 4.28},
             {'text': 'Jacobs', 'start': 4.86, 'end': 4.86}]
    intervals = script.utterance_intervals(words, 10)
    assert len(intervals) == 1
    assert intervals[0][2] == 'by w w Jacobs'
    assert intervals[0][0] < 2.66 and intervals[0][1] > 4.86


def test_number_only_audio_can_supply_structured_chapter_one_heading():
    phrases = ET.fromstring('<chapter><phrase id="h">Chapter 1</phrase>'
                            '<phrase id="s">Without the night was cold.</phrase></chapter>')
    words = [{'text': 'One', 'start': 23.86, 'end': 24.42}]
    words += [dict(w, start=w['start'] + 25.9, end=w['end'] + 25.9)
              for w in timed_words('Without the night was cold')]
    record = index_phrases(list(phrases), words, chapter_number=1)['h']
    assert record['tokens'] == ['chapter', '1']
    assert record['spoken_tokens'] == ['1']
    assert record['start'] == 23.86
    assert record['end'] == 24.42


def test_recording_reindexes_only_unchanged_chapter_words(tmp_path):
    from artifact_editor.tts.source_audio import _retimed_phrases

    manifest = tmp_path / '0001.json'
    saved = {'0': {'tokens': ['she', 'said']}, '1': {'tokens': ['hello', 'again']}}
    manifest.write_text(json.dumps(dict(phrases=saved, words=timed_words('she said hello again'))))
    rows = (('0', 'She said hello', ''), ('1', 'again.', ''))
    records = _retimed_phrases(str(manifest), 1, 1, 1, rows)
    assert records['0']['end'] == pytest.approx(.9)
    assert records['1']['start'] == pytest.approx(.9)
    assert _retimed_phrases(str(manifest), 1, 1, 1, (rows[0], ('1', 'today.', ''))) is None
    saved['1']['fallback_audio'] = {'path': 'reviewed.wav'}
    manifest.write_text(json.dumps(dict(phrases=saved, words=timed_words('she said hello again'))))
    assert _retimed_phrases(str(manifest), 2, 1, 1, rows) is None


def test_locate_retries_changed_boundaries_once_and_preserves_manifest(tmp_path, monkeypatch):
    from bs4 import BeautifulSoup
    from artifact_editor.tts import source_audio
    from unittest.mock import Mock

    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path)))
    monkeypatch.setattr(source_audio, 'sources', lambda *_: ['Reader'])
    root = tmp_path / 'Book/source/audio/Reader'
    (root / 'alignment').mkdir(parents=True)
    audio = root / 'chapter.mp3'
    audio.write_bytes(b'recording')
    manifest = root / 'alignment/0001.json'
    original = json.dumps(dict(
        audio='source/audio/Reader/chapter.mp3', duration=2,
        audio_size=audio.stat().st_size, audio_mtime_ns=audio.stat().st_mtime_ns,
        words=timed_words('she said hello again'),
        phrases={'0': {'tokens': ['she', 'said']}, '1': {'tokens': ['hello', 'again']}}))
    manifest.write_text(original)
    soup = BeautifulSoup('<chapter><phrase index="0">She said hello</phrase>'
                         '<phrase index="1">again.</phrase></chapter>', 'xml')
    chapter = SimpleNamespace(bookdir='Book', number=1, get_xml=lambda: soup)
    retry = Mock(wraps=source_audio.index_phrases)
    monkeypatch.setattr(source_audio, 'index_phrases', retry)
    first, second = soup.find_all('phrase')
    assert source_audio.locate(chapter, first, 'Reader')[2] == pytest.approx(.9)
    assert source_audio.locate(chapter, second, 'Reader')[1] == pytest.approx(.9)
    retry.assert_called_once()
    second.string = 'today.'
    with pytest.raises(ValueError, match='Re-align'):
        source_audio.locate(chapter, second, 'Reader')
    assert manifest.read_text() == original
