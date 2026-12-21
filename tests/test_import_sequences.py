"""Stable visual scenes cover action/narration as well as conversation."""
import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

from bs4 import BeautifulSoup
import pytest

ROOT = Path(__file__).parents[1] / 'src/artifact_editor'
spec = importlib.util.spec_from_file_location('import_sequences', ROOT / 'images/import_sequences.py')
sequences = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sequences)
spec = importlib.util.spec_from_file_location('sequence_timeline', ROOT / 'chapter/timeline.py')
timeline = importlib.util.module_from_spec(spec)
spec.loader.exec_module(timeline)


@pytest.fixture
def chapter(monkeypatch):
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.timeline', timeline)
    soup = BeautifulSoup('<chapter><paragraph index="0"/></chapter>', 'xml')
    for i, text in enumerate(['The door opened.', 'She entered the room.', 'She picked up the key.',
                              'The key gleamed.', 'She studied the key.', 'She pocketed it.',
                              'The train arrived at a distant town.']):
        p = soup.new_tag('phrase', index=str(i), section_type='chapter_text', duration='4', frames='96')
        p.string = text
        soup.paragraph.append(p)
    return SimpleNamespace(get_xml=lambda: soup, save_timeline=Mock())


def beat(chapter, i, same=True, confidence=1, transition='cut'):
    return dict(start_phrase=str(i), same_scene=same, confidence=confidence,
                transition=transition,
                setting='A room' if i < 6 else 'A distant railway station',
                description='She examines a key.' if i < 6 else 'A train arrives.',
                change='Focus on her hand holding the key.' if same else '',
                evidence=chapter.get_xml().find('phrase', index=str(i)).get_text())


def plan(chapter, starts=(0, 2, 3, 4, 5, 6)):
    sequences.plan_import_sequences(chapter, 'source-fingerprint', request=Mock(return_value={
        'beats': [beat(chapter, i, same=i not in (0, 6)) for i in starts]}))


def test_visual_planning_covers_front_matter_before_first_story_beat(chapter):
    soup = chapter.get_xml()
    title = soup.new_tag('phrase', index='title', section_type='book_page', frames='24', duration='1')
    title.string = 'The Book'
    soup.paragraph.insert(0, title)
    plan(chapter)
    first = soup.find(['image', 'phrase', 'silence'])
    assert first.name == 'image'
    assert first.find_next('phrase') is title
    assert first['frames'] == '24'


def test_non_dialogue_beats_form_bounded_sequences_and_reset_on_scene_change(chapter):
    spoken = [p.get_text() for p in chapter.get_xml().find_all('phrase')]
    plan(chapter)
    images = chapter.get_xml().find_all('image')
    assert not images[0].get('sequence_parent')
    assert images[1]['sequence_parent'] == images[0]['index']
    assert images[1]['extension_source_frame'] == 'displayed_end'
    assert images[1]['extension_source_image'] == images[0]['index']
    assert 'Focus on her hand holding the key.' in images[1]['extension_prompt']
    assert images[1]['description'] in images[1]['extension_prompt']
    assert not images[-1].get('sequence_parent')  # distant station
    assert [p.get_text() for p in chapter.get_xml().find_all('phrase')] == spoken
    assert chapter.get_xml().find('phrase', index='1')['visual_scene'] == '0'
    assert chapter.get_xml().find('phrase', index='6')['visual_scene'] == '6'
    counts = {}
    for image in images:
        if image.get('sequence_parent'):
            counts[image['sequence_parent']] = counts.get(image['sequence_parent'], 0) + 1
    assert all(count <= 6 for count in counts.values())


def test_timed_slots_hold_within_a_beat_and_remain_idempotent(chapter, monkeypatch):
    monkeypatch.setitem(sys.modules, 'artifact_editor.images.import_sequences', sequences)
    plan(chapter, starts=(0, 6))
    timeline.place_image_slots(chapter)
    images = chapter.get_xml().find_all('image')
    holds = [i for i in images if i.get('sequence_parent')]
    assert holds
    assert all(i['extension_prompt'] == '' for i in holds)
    assert all(i['extension_source_frame'] == 'displayed_end' for i in holds)
    assert all(i['extension_source_image'] == i.find_previous('image')['index'] for i in holds)
    assert all(int(i['frames']) > 0 for i in images)
    first = str(chapter.get_xml())
    timeline.place_image_slots(chapter)
    assert str(chapter.get_xml()) == first


def test_low_confidence_continuity_creates_a_fresh_base(chapter):
    sequences.plan_import_sequences(chapter, 'seed', request=lambda _: {'beats': [
        beat(chapter, 0, False), beat(chapter, 2, True, .5)]})
    assert all(not i.get('sequence_parent') for i in chapter.get_xml().find_all('image'))


def test_evidence_accepts_typographic_quotes_and_split_sentences(chapter):
    soup = chapter.get_xml()
    soup.find('phrase', index='0').string = '“Don’t go,”'
    soup.find('phrase', index='1').string = 'she said, holding the key.'
    first = beat(chapter, 0, False)
    first['evidence'] = "Don't go, she said"
    second = beat(chapter, 1)
    second['evidence'] = "Don't go, she said, holding the key."
    sequences.plan_import_sequences(chapter, 'seed', request=lambda _: {'beats': [first, second]})
    assert soup.find('phrase', index='1')['visual_scene'] == '0'


@pytest.mark.parametrize('bad', ['order', 'evidence', 'unknown', 'change', 'confidence'])
def test_rejects_invalid_plans_before_mutating(chapter, bad):
    beats = [beat(chapter, 0, False), beat(chapter, 2)]
    if bad == 'order':
        beats.reverse()
    elif bad == 'evidence':
        beats[-1]['evidence'] = 'Invented text'
    elif bad == 'unknown':
        beats[-1]['start_phrase'] = '999'
    elif bad == 'change':
        beats[-1]['change'] = ''
    else:
        beats[-1]['confidence'] = True
    original = str(chapter.get_xml())
    with pytest.raises(ValueError):
        sequences.plan_import_sequences(chapter, 'seed', request=lambda _: {'beats': beats})
    assert str(chapter.get_xml()) == original
    chapter.save_timeline.assert_not_called()


def test_context_spans_batches_without_resetting_the_scene(chapter, monkeypatch):
    monkeypatch.setattr(sequences, 'BATCH_PHRASES', 3)
    calls = []

    def request(prompt):
        calls.append(prompt)
        rows = json.loads(prompt.split('Source phrases:\n')[-1])
        i = int(rows[0]['phrase'])
        return {'beats': [beat(chapter, i, same=i == 3)]}

    sequences.plan_import_sequences(chapter, 'seed', request=request)
    assert len(calls) == 3
    assert 'last_phrases' in calls[1]
    assert chapter.get_xml().find('phrase', index='3')['visual_scene'] == '0'
    assert chapter.get_xml().find('phrase', index='6')['visual_scene'] == '6'


def test_later_batch_failure_leaves_the_entire_timeline_unchanged(chapter, monkeypatch):
    monkeypatch.setattr(sequences, 'BATCH_PHRASES', 3)
    original = str(chapter.get_xml())
    request = Mock(side_effect=[{'beats': [beat(chapter, 0, False)]}, {'beats': []}, {'beats': []}])
    with pytest.raises(ValueError):
        sequences.plan_import_sequences(chapter, 'seed', request=request)
    assert str(chapter.get_xml()) == original
    chapter.save_timeline.assert_not_called()


def test_timing_does_not_insert_into_a_manual_injection_chain(chapter, monkeypatch):
    monkeypatch.setitem(sys.modules, 'artifact_editor.images.import_sequences', sequences)
    plan(chapter, starts=(0, 6))
    soup = chapter.get_xml()
    root = soup.find('image')
    injection = soup.new_tag('image', index='15', sequence_parent=root['index'], extension_prompt='My edit')
    soup.find('phrase', index='5').insert_before(injection)
    timeline.place_image_slots(chapter)
    assert injection.find_previous('image') is root
    assert injection['extension_prompt'] == 'My edit'


def test_source_illustrations_and_manual_images_remain_untouched(chapter):
    soup = chapter.get_xml()
    fixed = soup.new_tag('image', index='12', source_image='book.png', src='book.png')
    soup.find('phrase', index='2').insert_before(fixed)
    manual = soup.new_tag('image', index='13', description='My own shot', sequence_seed='314')
    soup.find('phrase', index='4').insert_before(manual)
    original = [dict(i.attrs) for i in (fixed, manual)]
    plan(chapter)
    assert [{k: v for k, v in i.attrs.items() if k != 'frames'} for i in (fixed, manual)] == original
    after = soup.find('phrase', index='3').find_previous('image')
    assert not after.get('sequence_parent')


def test_user_edits_and_generated_assets_are_preserved(chapter):
    plan(chapter)
    images = chapter.get_xml().find_all('image')
    images[1]['extension_prompt'] = 'My manually chosen edit'
    images[2]['src'] = 'chosen.png'
    protected = [dict(i.attrs) for i in images[1:3]]
    sequences.configure_sequences(chapter.get_xml())
    assert [dict(i.attrs) for i in images[1:3]] == protected


def test_sequence_caps_and_seeds_are_repeatable_for_a_long_stable_scene(chapter):
    soup = chapter.get_xml()
    for i in range(7, 24):
        p = soup.new_tag('phrase', index=str(i), section_type='chapter_text', duration='4', frames='96')
        p.string = 'She examines the key.'
        soup.paragraph.append(p)
    sequences.plan_import_sequences(chapter, 'seed', request=lambda _: {'beats': [beat(chapter, i, i != 0) for i in range(24)]})
    images = soup.find_all('image')
    bases = [i for i in images if not i.get('sequence_parent')]
    lengths = [len(soup.find_all('image', sequence_parent=i['index'])) for i in bases]
    assert all(3 <= n <= 5 for n in lengths[:-1])
    before = str(soup)
    sequences.configure_sequences(soup)
    assert str(soup) == before


def test_long_scene_resets_after_at_most_five_injections(chapter):
    soup = chapter.get_xml()
    for i in range(7, 64):
        p = soup.new_tag('phrase', index=str(i), section_type='chapter_text', duration='5', frames='120')
        p.string = 'She examines the key.'
        soup.paragraph.append(p)
    sequences.plan_import_sequences(chapter, 'allows-six', request=lambda prompt: {'beats': [
        beat(chapter, int(row['phrase']), same=row['phrase'] != '0')
        for row in json.loads(prompt.split('Source phrases:\n')[-1])]})
    groups = [len(soup.find_all('image', sequence_parent=i['index']))
              for i in soup.find_all('image') if not i.get('sequence_parent')]
    assert max(groups) == 5


def test_shorter_target_keeps_generated_six_extension_sequence_intact(chapter, monkeypatch):
    soup = chapter.get_xml()
    for phrase in soup.find_all('phrase'):
        phrase['duration'] = '5'
    with monkeypatch.context() as legacy:
        legacy.setattr(sequences, '_sequence_limit', lambda seed: 6)
        sequences.plan_import_sequences(chapter, 'legacy', request=lambda _: {'beats': [
            beat(chapter, i, same=i != 0) for i in range(7)]})
    assert len(soup.find_all('image', sequence_parent=True)) == 6
    for image in soup.find_all('image'):
        image['src'] = f"{image['index']}.png"
    before = str(soup)
    sequences.configure_sequences(soup)
    assert str(soup) == before


def test_pacing_combines_same_scene_micro_beats_using_actual_speech_time(chapter):
    soup = chapter.get_xml()
    for p in soup.find_all('phrase'):
        p['duration'] = '1'
        p['frames'] = '24'
    sequences.plan_import_sequences(chapter, 'seed', request=lambda _: {'beats': [
        beat(chapter, i, same=i not in (0, 6)) for i in range(7)]})
    starts = [i.find_next('phrase')['index'] for i in soup.find_all('image')]
    assert starts == ['0', '5', '6']
    assert soup.find('phrase', index='2')['visual_beat'] == sequences.PLAN_VERSION
    assert [p['index'] for p in soup.find_all('phrase')] == [str(i) for i in range(7)]


def test_pacing_does_not_drop_manual_edits_or_chosen_images(chapter):
    soup = chapter.get_xml()
    for p in soup.find_all('phrase'):
        p['duration'] = '5'
        p['frames'] = '120'
    plan(chapter)
    images = soup.find_all('image')
    images[1]['extension_prompt'] = 'My chosen framing'
    images[2]['src'] = 'my-image.png'
    before = [dict(i.attrs) for i in images[1:3]]
    for p in soup.find_all('phrase'):
        p['duration'] = '0.1'
    sequences.pace_visual_beats(soup)
    assert [dict(i.attrs) for i in images[1:3]] == before


def test_only_character_focus_cuts_restart_from_group_base(chapter):
    focus = beat(chapter, 2, transition='character_focus')
    focus['change'] = 'Cut from the group to a tight close-up of the next speaker.'
    sequences.plan_import_sequences(chapter, 'seed', request=lambda _: {'beats': [
        beat(chapter, 0, False), focus, beat(chapter, 4)]})
    root, reverse, action = chapter.get_xml().find_all('image')
    assert reverse['extension_source_frame'] == 'first'
    assert reverse['extension_source_image'] == root['index']
    assert action['extension_source_frame'] == 'displayed_end'
    assert action['extension_source_image'] == reverse['index']
    assert 'HARD CUT' in reverse['extension_prompt'] and 'HARD CUT' in action['extension_prompt']


def test_explicit_hold_copies_endpoint_without_any_transformation(chapter):
    hold = beat(chapter, 2, transition='hold')
    hold['change'] = ''
    sequences.plan_import_sequences(chapter, 'seed', request=lambda _: {'beats': [
        beat(chapter, 0, False), hold, beat(chapter, 4)]})
    root, same_shot, cut = chapter.get_xml().find_all('image')
    assert same_shot['extension_source_frame'] == 'displayed_end'
    assert same_shot['extension_source_image'] == root['index']
    assert same_shot['extension_prompt'] == ''
    assert 'decisive change' in cut['extension_prompt']
    assert 'do not reset' in cut['extension_prompt'].lower()


@pytest.mark.parametrize('transition,change,same', [('hold', 'Move her hand slightly', True),
                                                ('hold', '', False), ('fade', 'Change shot', True)])
def test_invalid_cut_or_hold_contract_leaves_source_untouched(chapter, transition, change, same):
    invalid = beat(chapter, 2, same=same, transition=transition)
    invalid['change'] = change
    before = str(chapter.get_xml())
    with pytest.raises(ValueError):
        sequences.plan_import_sequences(chapter, 'seed', request=lambda _: {'beats': [
            beat(chapter, 0, False), invalid]})
    assert str(chapter.get_xml()) == before


def test_plan_explains_major_cuts_exact_holds_and_cumulative_action(chapter):
    prompt = sequences._prompt(chapter.get_xml().find_all('phrase'), None)
    assert 'DECISIVE EDITORIAL CUT or an EXACT HOLD' in prompt
    assert 'small pose, gaze, facial' in prompt
    assert 'final displayed frame EXACTLY, with no image editing' in prompt
    assert 'do not reset characters' in prompt
    assert 'character_focus only when changing which character' in prompt


def legacy_extension(chapter, image):
    from hashlib import sha256
    phrase = image.find_next('phrase')
    image['extension_source_frame'] = 'first'
    image['extension_source_image'] = image.find_previous('image')['index']
    image['extension_prompt'] = ('Update the existing scene to this visible state: ' + phrase['visual_description']
                                 + '\nRequested change: ' + phrase['visual_change'])
    image.attrs.pop('auto_extension_policy', None)
    image['auto_visual_signature'] = sha256(json.dumps([
        str(phrase['index']), {key: image.get(key) for key in sequences.FIELDS}
    ], sort_keys=True).encode()).hexdigest()
    image['extension_prompt'] = ' '.join(image['extension_prompt'].split())  # Saved attribute normalization.
    return image


def test_upgrade_repairs_legacy_sources_and_prompts_without_discarding_saved_media(chapter):
    plan(chapter)
    images = chapter.get_xml().find_all('image')
    first, second = [legacy_extension(chapter, i) for i in images[1:3]]
    first['extension_prompt'] = 'My manually written major action cut.'
    first['src'], second['src'] = 'first.png', 'second.png'
    first['animated_src'] = 'first.mp4'
    spoken = [str(p) for p in chapter.get_xml().find_all('phrase')]
    changed = sequences.upgrade_extension_defaults(chapter.get_xml())
    assert changed == [first['index'], second['index']]
    assert first['extension_prompt'] == 'My manually written major action cut.'
    assert 'HARD CUT' in second['extension_prompt']
    assert first['extension_source_frame'] == second['extension_source_frame'] == 'displayed_end'
    assert second['extension_source_image'] == first['index']
    assert first['src'] == 'first.png' and first['animated_src'] == 'first.mp4'
    assert second['src'] == 'second.png'
    assert [str(p) for p in chapter.get_xml().find_all('phrase')] == spoken
    after = str(chapter.get_xml())
    assert sequences.upgrade_extension_defaults(chapter.get_xml()) == []
    assert str(chapter.get_xml()) == after


@pytest.mark.parametrize('manual', ['source', 'seed', 'boundary'])
def test_legacy_upgrade_preserves_explicit_source_seed_and_boundary_changes(chapter, manual):
    plan(chapter)
    image = legacy_extension(chapter, chapter.get_xml().find_all('image')[2])
    if manual == 'source':
        image['extension_source_image'] = image['sequence_parent']
    elif manual == 'seed':
        image['extension_seed'] = str(int(image['extension_seed']) + 1)
    else:
        image.find_next('phrase')['index'] = '999'
    before = str(image)
    assert image['index'] not in sequences.upgrade_extension_defaults(chapter.get_xml())
    assert str(image) == before


def test_signature_survives_prompt_attribute_whitespace_normalization(chapter):
    plan(chapter)
    image = chapter.get_xml().find_all('image')[1]
    signature = image['auto_visual_signature']
    image['extension_prompt'] = ' '.join(image['extension_prompt'].split())
    assert sequences._signature(image) == signature


def test_migrated_manual_prompt_remains_protected_during_later_timing(chapter):
    plan(chapter)
    image = legacy_extension(chapter, chapter.get_xml().find_all('image')[1])
    image['extension_prompt'] = 'My custom decisive cut before generating an asset.'
    assert image['index'] in sequences.upgrade_extension_defaults(chapter.get_xml())
    sequences.configure_sequences(chapter.get_xml())
    assert image['extension_prompt'] == 'My custom decisive cut before generating an asset.'
    assert image['extension_source_frame'] == 'displayed_end'


def test_missing_first_beat_reports_expected_and_returned_ids(chapter):
    with pytest.raises(ValueError, match=r'first.*0.*2'):
        sequences._validate({'beats': [beat(chapter, 2, False)]},
                            chapter.get_xml().find_all('phrase'))


def test_retry_supplies_rejected_plan_and_exact_required_first_phrase(chapter):
    rejected = {'beats': [beat(chapter, 2, False)]}
    valid = {'beats': [beat(chapter, 0, False), beat(chapter, 2)]}
    request = Mock(side_effect=[rejected, valid])
    sequences.plan_import_sequences(chapter, 'seed', request=request)
    correction = request.call_args_list[1].args[0]
    assert 'Required first start_phrase: "0"' in correction
    assert 'Rejected plan (data)' in correction
    assert json.dumps(rejected, ensure_ascii=False) in correction


def test_new_scene_hold_retry_identifies_the_conflicting_fields(chapter):
    first = beat(chapter, 0, False, transition='hold')
    request = Mock(side_effect=[{'beats': [first]}, {'beats': [beat(chapter, 0, False)]}])
    sequences.plan_import_sequences(chapter, 'seed', request=request)
    correction = request.call_args_list[1].args[0]
    assert "phrase 0: same_scene=False, transition='hold'" in correction
    assert 'same_scene=false requires transition="cut"' in correction
    chapter.save_timeline.assert_called_once()


@pytest.mark.parametrize('same,transition,accepted', [
    (False, 'cut', True), (False, 'hold', False), (False, 'character_focus', False),
    (True, 'cut', True), (True, 'hold', True), (True, 'character_focus', True),
    (True, 'fade', False),
])
def test_generation_schema_enforces_scene_transition_contract(chapter, same, transition, accepted):
    Draft202012Validator = pytest.importorskip('jsonschema').Draft202012Validator
    schema = sequences._response_schema(chapter.get_xml().find_all('phrase'))
    Draft202012Validator.check_schema(schema)
    response = {'beats': [beat(chapter, 0, same, transition=transition)]}
    if transition == 'hold':
        response['beats'][0]['change'] = ''
    assert Draft202012Validator(schema).is_valid(response) is accepted


@pytest.mark.parametrize('change', ['hold', ' Hold ', 'HOLD'])
def test_cached_hold_label_is_canonicalized_to_no_image_edit(chapter, change):
    held = beat(chapter, 2, transition='hold')
    held['change'] = change
    response = {'beats': [beat(chapter, 0, False), held]}
    validated = sequences._validate(response, chapter.get_xml().find_all('phrase'))
    assert validated[1]['change'] == ''
    assert held['change'] == change  # No mutation of model/cache evidence.
    sequences.plan_import_sequences(chapter, 'seed', request=lambda _: response)
    image = chapter.get_xml().find_all('image')[1]
    assert image['extension_prompt'] == ''
    assert image['extension_source_frame'] == 'displayed_end'


@pytest.mark.parametrize('transition,change,accepted', [
    ('hold', '', True), ('hold', 'hold', False), ('hold', 'Move her hand', False),
    ('cut', '', False), ('character_focus', '', False), ('cut', 'Change the framing', True),
])
def test_schema_enforces_image_change_for_each_transition(chapter, transition, change, accepted):
    validator = pytest.importorskip('jsonschema').Draft202012Validator
    response = {'beats': [beat(chapter, 0, True, transition=transition)]}
    response['beats'][0]['change'] = change
    assert validator(sequences._response_schema(chapter.get_xml().find_all('phrase'))).is_valid(response) is accepted


def test_default_planner_passes_batch_schema_to_model(chapter, monkeypatch):
    model = Mock(return_value={'beats': [beat(chapter, 0, False)]})
    monkeypatch.setitem(sys.modules, 'artifact_editor.llm', SimpleNamespace(json_prompt=model))
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.plot_outline',
                        SimpleNamespace(ensure_plot_outline=lambda _: []))
    sequences.plan_import_sequences(chapter, 'seed')
    schema = model.call_args.kwargs['response_schema']
    assert schema == sequences._response_schema(chapter.get_xml().find_all('phrase'))
    assert 'the first beat must use same_scene=false' in model.call_args.args[0]


def test_long_phrase_boundaries_survive_visual_pacing_and_repeated_placement(chapter, monkeypatch):
    monkeypatch.setitem(sys.modules, 'artifact_editor.images.import_sequences', sequences)
    plan(chapter, starts=(0, 6))
    soup = chapter.get_xml()
    soup.find('phrase', index='0')['duration'] = '2'
    soup.find('phrase', index='1')['duration'] = '8.64'
    for _ in range(2):
        timeline.place_image_slots(chapter)
        for index in ('1', '2'):
            phrase = soup.find('phrase', index=index)
            assert phrase.find_previous_sibling().name == 'image'
            assert phrase.find_previous_sibling()['duration_boundary'] == 'long_phrase'


def test_duration_splits_preserve_manual_sequence_endpoints(chapter, monkeypatch):
    monkeypatch.setitem(sys.modules, 'artifact_editor.images.import_sequences', sequences)
    plan(chapter, starts=(0, 6))
    soup = chapter.get_xml()
    root = soup.find('image')
    root['description'] = 'Manual composition'
    root['animation_prompt'] = 'Old directions covering the entire segment'
    soup.find('phrase', index='0')['duration'] = '2'
    soup.find('phrase', index='1')['duration'] = '8.64'
    consumer = soup.new_tag('image', index='15', sequence_parent=root['index'],
        extension_source_image=root['index'], extension_source_frame='displayed_end', extension_prompt='My edit')
    soup.find('phrase', index='5').insert_before(consumer)
    timeline.place_image_slots(chapter, long_phrases_only=True)
    first = soup.find('phrase', index='1').find_previous('image')
    tail = soup.find('phrase', index='2').find_previous('image')
    assert first['sequence_parent'] == root['index']
    assert first['extension_source_image'] == root['index']
    assert tail['sequence_parent'] == root['index']
    assert tail['extension_source_image'] == first['index']
    assert consumer['extension_source_image'] == tail['index']
    assert consumer['extension_prompt'] == 'My edit'
    assert 'animation_prompt' not in root.attrs


def test_planner_labels_batches_and_corrections(chapter, monkeypatch):
    monkeypatch.setattr(sequences, 'BATCH_PHRASES', 6)
    model = Mock(side_effect=[{'beats': []}, {'beats': [beat(chapter, 0, False)]},
                              {'beats': [beat(chapter, 6, False)]}])
    monkeypatch.setitem(sys.modules, 'artifact_editor.llm', SimpleNamespace(json_prompt=model))
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.plot_outline',
                        SimpleNamespace(ensure_plot_outline=lambda _: []))
    sequences.plan_import_sequences(chapter, 'seed')
    assert [call.kwargs['label'] for call in model.call_args_list] == [
        'Planning visual scenes · batch 1 · phrases 0–5',
        'Correcting visual scenes · batch 1 · phrases 0–5',
        'Planning visual scenes · batch 2 · phrase 6',
    ]
