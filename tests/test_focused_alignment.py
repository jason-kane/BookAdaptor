import copy
import json

import pytest

from artifact_editor.tts.focused_alignment import (
    BOUNDARY_ERROR, DRIFT_ERROR, LOW_COVERAGE_ERROR, apply_ending, apply_retry,
    read_retry_words, retry_windows, spoken_text,
    speech_supports_plan,
    ending_boundary_fragment,
)


def example():
    return {'audio_sha256': 'identity', 'duration': 100, 'phrases': {
        'a': {'tokens': ['he', 'waited'], 'start': 0, 'end': 2},
        'b': {'tokens': ['she', 'crossed', 'the', 'room'], 'error': BOUNDARY_ERROR},
        'c': {'tokens': ['he', 'smiled'], 'start': 7, 'end': 9}},
        'words': [{'text': t, 'start': a, 'end': b, 'unknown': False}
                  for t, a, b in [('he', 0, 1), ('waited', 1, 2), ('wrong', 3, 4),
                                  ('he', 7, 8), ('smiled', 8, 9)]]}


def test_ending_allows_omitted_article_and_excludes_chapter_announcement():
    data = {'duration': 30, 'phrases': {
        'story': {'tokens': ['content'], 'start': 1, 'end': 10},
        'ending': {'tokens': ['the', 'end'], 'error': 'Too few matching words'}}}
    words = [{'text': 'End', 'start': 11, 'end': 11.5, 'probability': .86},
             {'text': 'Chapter', 'start': 11.5, 'end': 12, 'probability': .9}]
    assert apply_ending(data, words)
    assert data['phrases']['ending']['end'] == 11.5
    assert data['phrases']['ending']['tokens'] == ['the', 'end']
    assert data['phrases']['ending']['omitted_tokens'] == ['the']


@pytest.mark.parametrize('words', [
    [{'text': 'Credits', 'start': 11, 'end': 12},
     {'text': 'End', 'start': 13, 'end': 14, 'probability': .9}],
    [{'text': 'End', 'start': 11, 'end': 12, 'probability': .2}],
    [{'text': 'End', 'start': 21, 'end': 22, 'probability': .9}],
])
def test_ending_does_not_search_credits_or_accept_uncertain_words(words):
    data = {'duration': 30, 'phrases': {
        'story': {'start': 1, 'end': 10},
        'ending': {'tokens': ['the', 'end'], 'error': 'unmatched'}}}
    assert not apply_ending(data, words)
    assert data['phrases']['ending']['error'] == 'unmatched'


def test_confident_end_is_trimmed_before_the_rest_of_a_closing_announcement():
    data = {'duration': 30, 'phrases': {'story': {'end': 10},
            'ending': {'tokens': ['the', 'end'], 'error': 'unmatched'}}}
    assert apply_ending(data, [{'text': 'End', 'start': 11, 'end': 12, 'probability': .95},
                              {'text': 'of', 'start': 12.1, 'end': 12.3},
                              {'text': 'chapter', 'start': 12.3, 'end': 12.7}])
    assert data['phrases']['ending']['end'] == 12


def test_ending_retry_only_skips_short_uncertain_syllable_at_crop_boundary():
    assert ending_boundary_fragment([{'text': 'sense', 'start': 10, 'end': 10.18, 'probability': .24}], 10)
    assert not ending_boundary_fragment([{'text': 'credits', 'start': 11, 'end': 12, 'probability': .99}], 10)
    assert not ending_boundary_fragment([{'text': 'End', 'start': 10, 'end': 10.2, 'probability': .2}], 10)


def test_low_probability_initial_end_requires_corresponding_confident_chapter_announcement():
    data = {'duration': 30, 'audio': 'source/audio/Voice/chapter_0024.mp3', 'phrases': {
        'story': {'end': 10}, 'ending': {'tokens': ['the', 'end'], 'error': 'unmatched'}}}
    words = [{'text': t, 'start': 11 + i * .5, 'end': 11.5 + i * .5, 'probability': p}
             for i, (t, p) in enumerate([('End', .01), ('of', .97), ('chapter', .68), ('24', .95)])]
    wrong = copy.deepcopy(data)
    wrong['audio'] = 'source/audio/Voice/chapter_0023.mp3'
    assert not apply_ending(wrong, words)
    assert apply_ending(data, words)
    assert data['phrases']['ending']['end'] == 11.5
    assert data['phrases']['ending']['ending_retry']['confidence_evidence'] == 'matching_chapter_announcement'


def test_window_uses_adjacent_local_anchors_and_the_expected_interval_text():
    data = example()
    plan, = retry_windows(data, 'Book', 'Writer')
    assert (plan['start'], plan['end'], plan['keys']) == (2, 7, ['b'])
    assert plan['text'] == 'she crossed the room'
    assert (plan['left_anchor'], plan['right_anchor']) == ('a', 'c')


@pytest.mark.parametrize('text,start,end', [
    ('heh', 181.28, 183.92), ('ah', 125.20, 126.92),
])
def test_short_unmatched_interjection_gets_focused_retry_between_local_anchors(text, start, end):
    data = example()
    data['phrases']['b'].update(tokens=[text], error=LOW_COVERAGE_ERROR)
    data['phrases']['a']['end'] = start
    data['phrases']['c'].update(start=end, end=end + 1.4)
    data['duration'] = 200
    plan, = retry_windows(data, 'Book', 'Writer')
    assert (plan['start'], plan['end'], plan['text']) == (start, end, text)
    assert not plan['fallback_direct']
    assert (plan['left_anchor'], plan['right_anchor']) == ('a', 'c')


def test_low_coverage_retry_requires_short_text_and_two_nearby_anchors():
    data = example()
    data['phrases']['b'].update(tokens=['heh'], error=LOW_COVERAGE_ERROR)
    data['phrases']['c']['start'] = 9
    assert retry_windows(data, 'Book', 'Writer') == []
    data['phrases']['c']['start'] = 7
    data['phrases']['b']['tokens'] = 'a whole unanchored sentence is missing'.split()
    assert retry_windows(data, 'Book', 'Writer') == []
    data['phrases']['b']['tokens'] = ['heh']
    del data['phrases']['a']
    assert retry_windows(data, 'Book', 'Writer') == []
    del data['phrases']['c']
    assert retry_windows(data, 'Book', 'Writer') == []


def test_borrowed_heading_times_cannot_anchor_a_different_recording():
    data = {'audio_sha256': 'identity', 'duration': 800, 'phrases': {
        '1': {'tokens': ['by', 'writer'], 'start': 14.57, 'end': 16.02,
              'reuse_from': {'chapter': 1, 'phrase': '1'}},
        '2': {'tokens': ['chapter', '2', 'the', 'marvelous', 'powder', 'of', 'life'], 'error': BOUNDARY_ERROR},
        '3': {'tokens': ['after', 'considering'], 'start': 24.17, 'end': 26.11}},
        'words': [{'text': 'chapter', 'start': 17.34, 'end': 17.89},
                  {'text': 'after', 'start': 24.17, 'end': 24.58}]}
    plan, = retry_windows(data, 'Book', 'Writer')
    assert plan['start'] == pytest.approx(16.59)
    assert plan['start'] != 16.02 and plan['left_anchor'] is None
    assert plan['end'] == 24.17 and plan['keys'] == ['2']


def test_long_low_coverage_gap_requires_independent_transcript_support():
    data = example()
    data['phrases']['b'].update(tokens='a whole unanchored sentence is missing'.split(),
                                error=LOW_COVERAGE_ERROR)
    heard = [{'text': t, 'start': 2.5 + i * .4, 'end': 2.9 + i * .4}
             for i, t in enumerate(data['phrases']['b']['tokens'])]
    assert retry_windows(data, 'Book', 'Writer') == []
    plan, = retry_windows(data, 'Book', 'Writer', transcript_words=heard)
    assert plan['keys'] == ['b']
    data['phrases']['c']['start'] = 2.5
    assert retry_windows(data, 'Book', 'Writer', transcript_words=heard) == []


def test_omitted_chapter_label_uses_spoken_number_to_exclude_preface():
    data = {'audio_sha256': 'identity', 'duration': 100, 'phrases': {
        'heading': {'tokens': ['chapter', '14'], 'error': BOUNDARY_ERROR},
        'title': {'tokens': ['old', 'mombi'], 'start': 15.5, 'end': 17}},
        'words': [{'text': 'librivox', 'start': 1, 'end': 2},
                  {'text': 'fourteen', 'start': 14, 'end': 15}]}
    plan, = retry_windows(data, 'Book', 'Writer')
    assert plan['start'] == 13.25
    assert plan['end'] == 15.5


def test_focused_speech_probe_recovers_exclamations_without_inventing_missing_passage():
    data = example()
    data['phrases']['b'].update(tokens='oh oh ouch murder fire oh'.split(), error=LOW_COVERAGE_ERROR)
    data['phrases']['c']['start'] = 8.72
    plan, = retry_windows(data, 'Book', 'Writer', probe_unmatched=True)
    assert plan['requires_speech_evidence']
    spoken = [{'text': t, 'probability': .9} for t in 'oh ouch murder fire oh'.split()]
    assert speech_supports_plan(plan, spoken)
    assert not speech_supports_plan(plan, [{'text': 'unrelated speech', 'probability': .99}])
    assert not speech_supports_plan(plan, [dict(w, probability=.1) for w in spoken])
    data['phrases']['b']['tokens'] = 'as he rode jack noticed the grass and trees were bright emerald green'.split()
    data['phrases']['c']['start'] = 2.71
    assert retry_windows(data, 'Book', 'Writer', probe_unmatched=True) == []


def test_retry_uses_spoken_forms_instead_of_turning_stretched_cries_into_letters():
    data = example()
    data['phrases']['b'].update(tokens='o h o o o ouch murder fire o h'.split(),
        spoken_tokens='oh oh ouch murder fire oh'.split(), error=LOW_COVERAGE_ERROR)
    data['phrases']['c']['start'] = 8.72
    plan, = retry_windows(data, 'Book', 'Writer', probe_unmatched=True)
    assert plan['text'] == 'oh oh ouch murder fire oh'
    assert spoken_text(plan['text']) == plan['text']
    assert speech_supports_plan(plan, [{'text': t, 'probability': .9}
                                     for t in 'oh oh ouch murder fire oh'.split()])


def test_unbounded_tiny_or_excessive_gaps_are_not_retried():
    data = example()
    data['phrases']['c']['start'] = 3
    assert retry_windows(data, 'Book', 'Writer') == []
    data['phrases']['c']['start'] = 80
    assert retry_windows(data, 'Book', 'Writer') == []
    del data['phrases']['c']
    assert retry_windows(data, 'Book', 'Writer') == []


def test_drift_uses_direct_gap_assignment_even_for_a_short_bounded_fragment():
    data = example()
    data['phrases']['b']['error'] = DRIFT_ERROR
    data['phrases']['c']['start'] = 2.5
    plan, = retry_windows(data, 'Book', 'Writer')
    assert plan['fallback_direct'] is True
    assert plan['start'] == 2 and plan['end'] == 2.5
    data['phrases']['c']['start'] = 80
    assert retry_windows(data, 'Book', 'Writer') == []
    del data['phrases']['c']
    assert retry_windows(data, 'Book', 'Writer') == []


def test_fragment_word_times_are_converted_back_to_recording_offsets(tmp_path):
    plan = {'start': 16, 'end': 24, 'text': 'chapter 2'}
    output = tmp_path / 'result.json'
    output.write_text(json.dumps({'tiers': {'words': {'entries': [[1, 1.5, 'chapter'], [2, 2.5, 'two']]}}}))
    words = read_retry_words(output, plan)
    assert words[0]['start'] == 17 and words[-1]['end'] == 18.5
    assert spoken_text('Chapter 2') == 'chapter two'
    plan['text'] = 'unrelated sentence'
    with pytest.raises(ValueError, match='expected interval text'):
        read_retry_words(output, plan)


def test_successful_retry_replaces_only_the_failed_passage_and_window_words():
    data = example()
    old = copy.deepcopy(data)
    plan, = retry_windows(data, 'Book', 'Writer')
    words = [{'text': t, 'start': 2.5 + i * .5, 'end': 3 + i * .5, 'unknown': False}
             for i, t in enumerate(['she', 'crossed', 'the', 'room'])]
    assert apply_retry(data, plan, words)
    assert data['phrases']['a'] == old['phrases']['a']
    assert data['phrases']['c'] == old['phrases']['c']
    assert data['phrases']['b']['match_type'] == 'focused'
    assert data['phrases']['b']['start'] == 2.5 and data['phrases']['b']['end'] == 4.5
    outside = lambda ws: [w for w in ws if w['end'] <= 2 or w['start'] >= 7]
    assert outside(data['words']) == outside(old['words'])


def test_failed_retry_keeps_original_matches_unchanged():
    data = example()
    old = copy.deepcopy(data)
    plan, = retry_windows(data, 'Book', 'Writer')
    assert not apply_retry(data, plan, [{'text': 'unrelated', 'start': 3, 'end': 4}])
    assert data == old


def test_forced_labels_cannot_claim_success_while_cutting_off_independently_heard_speech():
    data = example()
    old = copy.deepcopy(data)
    plan, = retry_windows(data, 'Book', 'Writer')
    plan['speech_bounds'] = [2.5, 6.5]
    words = [{'text': t, 'start': 2.5 + i * .2, 'end': 2.7 + i * .2}
             for i, t in enumerate('she crossed the room'.split())]
    assert not apply_retry(data, plan, words)
    assert data == old


def test_multiword_spoken_chapter_numbers_keep_original_book_tokens(tmp_path):
    data = example()
    data['phrases']['b']['tokens'] = ['chapter', '23']
    plan, = retry_windows(data, 'Book', 'Writer')
    result = tmp_path / 'result.json'
    result.write_text(json.dumps({'tiers': {'words': {'entries': [
        [.5, 1, 'chapter'], [1, 1.3, 'twenty'], [1.3, 1.6, 'three']]}}}))
    words = read_retry_words(result, plan)
    assert apply_retry(data, plan, words)
    assert data['phrases']['b']['tokens'] == ['chapter', '23']


@pytest.mark.parametrize('text,expected', [
    ('Chapter XX', 'chapter twenty'), ('Chapter 20', 'chapter twenty'),
    ('Chapter XXIV', 'chapter twenty four'), ('O--h! O-o-o!', 'oh oh'),
    ('Mr. H. M. Woggle Bug', 'mr h m wogglebug'),
])
def test_mfa_text_uses_spoken_chapter_numbers_without_changing_initials(text, expected):
    assert spoken_text(text) == expected


@pytest.mark.parametrize('compound', [['saw', 'horse'], ['sawhorse']])
def test_chapter_heading_retry_accepts_equivalent_compound_spellings(tmp_path, compound):
    data = example()
    original = ['chapter', '5', 'the', 'awakening', 'of', 'the', 'saw', 'horse']
    data['phrases']['b']['tokens'] = original
    plan, = retry_windows(data, 'Book', 'Writer')
    result = tmp_path / 'result.json'
    spoken = ['chapter', 'five', 'the', 'awakening', 'of', 'the', *compound]
    result.write_text(json.dumps({'tiers': {'words': {'entries': [
        [.3 + i * .3, .6 + i * .3, word] for i, word in enumerate(spoken)]}}}))
    words = read_retry_words(result, plan)
    assert apply_retry(data, plan, words)
    heading = data['phrases']['b']
    assert heading['tokens'] == original
    assert heading['anchor_coverage'] == 1
    assert heading['start'] >= plan['start'] and heading['end'] < plan['end']


def test_retry_cache_changes_when_compound_interpretation_changes():
    import hashlib
    data = example()
    data['phrases']['b']['tokens'] = ['saw', 'horse']
    plan, = retry_windows(data, 'Book', 'Writer')
    old_key = hashlib.sha256(json.dumps([
        data['audio_sha256'], plan['start'], plan['end'],
        [('b', ['saw', 'horse'])]], sort_keys=True).encode()).hexdigest()
    assert plan['cache_key'] != old_key


def test_spoken_author_credit_retry_is_bounded_by_transcript_evidence():
    data = {'audio_sha256': 'identity', 'duration': 60, 'phrases': {
        'title': {'tokens': ['story'], 'start': .5, 'end': 2},
        'author': {'tokens': ['by', 'w', 'w', 'jacobs'], 'error': BOUNDARY_ERROR,
                   'diagnostic': True},
        'chapter': {'tokens': ['chapter', '1'], 'start': 27, 'end': 28}},
        'words': [{'text': 'by', 'start': 3, 'end': 3.3}]}
    heard = [{'text': t, 'start': a, 'end': b} for t,a,b in
             [('by',2.66,3.26),('W',3.26,3.56),('W',3.56,4.28),('Jacobs',4.86,4.86)]]
    plans = retry_windows(data, 'Story', 'W. W. Jacobs', transcript_words=heard)
    assert len(plans) == 1
    assert plans[0]['keys'] == ['author']
    assert plans[0]['start'] == pytest.approx(2.51)
    assert plans[0]['end'] == pytest.approx(5.01)
    assert not retry_windows(data, 'Story', 'W. W. Jacobs', transcript_words=heard[:-1])
