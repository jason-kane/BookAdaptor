"""Video mode: ages and hands reach the model that writes a still's prompt, and a wrong one is drawn again."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

from bs4 import BeautifulSoup
import pytest

from artifact_editor.directors.video import people
from artifact_editor.images import cast_quality as quality
from artifact_editor.images import jobs, still_prompt

CONTRACT = {'characters': {'Noah': {'name': 'Noah', 'description': 'A sixty-three-year-old man. A salesman.', 'clothes': 'A jacket.',
                                    'must_be_seen': True}}}
COUNT = {'certain': True, 'subjects': [{'character_tag': 'Noah', 'position': 'left', 'appearance': 'a man'}]}


def known(holds=(), named=('fridge', 'bottle'), years=63):
    return {'Noah': {'name': 'Noah', 'age': 'sixty-three years old', 'years': years, 'holds': None if holds is None else list(holds),
                     'named': list(named), 'seen': True}}


def seen(*rows):
    return {'verdict': 'fix', 'defects': [{'kind': kind, 'location': 'left', 'evidence': evidence, 'fix': 'x'} for kind, evidence in rows]}


def again(age=60, left='nothing', right='nothing', face=True, name='Noah'):
    return [{'name': name, 'face_visible': face, 'looks_age': age, 'left_hand': left, 'right_hand': right}]


YOUNG = ('wrong_identity', 'He looks to be in his 30s, but Noah is 63 years old.')
ROD = ('wrong_held_object', 'Noah is holding a long metal rod.')


def judge(comparison, second, facts=None):
    facts = facts or known()
    return {**quality.still_verdict(CONTRACT, COUNT, comparison, quality.confirmed(comparison, second, facts)),
            'contract': CONTRACT, 'inventory': COUNT, 'facts': facts}


@pytest.mark.parametrize('text, words, years', [
    ('A sixty-three-year-old human man, retired.', 'sixty-three years old', 63),
    ('A boy, 12 years old.', '12 years old', 12),
    ('A nineteen year old clerk.', 'nineteen years old', 19),
    ('A woman in her late forties.', 'in her late forties', 48),
    ('An elderly woman.', 'elderly', None),
    ('A tall man with a coat.', None, None),
    ('A man with his six-year-old daughter.', None, None),
    ('', None, None),
])
def test_an_age_is_read_from_a_description_and_never_made_up(text, words, years):
    assert people.age(text) == (words, years)


@pytest.mark.parametrize('comparison, second, verdict', [
    (seen(YOUNG), again(32), 'fix'),
    (seen(YOUNG), again(58), 'unsure'),  # Only one look finds him young.
    (seen(YOUNG), again(32, face=False), 'unsure'),
    (seen(YOUNG), [], 'unsure'),
    (seen(('wrong_identity', 'His hair is red.')), again(32), 'unsure'),
    (seen(ROD), again(right='thin metal rod'), 'fix'),
    (seen(ROD), again(), 'flag'),  # Only one look finds the rod.
    (seen(('wrong_held_object', 'He holds a green bottle.')), again(left='green bottle'), 'flag'),  # The shot has it.
    (seen(('wrong_held_object', 'His hands are empty, not holding the cork.')), again(), 'flag'),
    (seen(('wrong_framing', 'Too wide.')), again(20, right='rod'), 'flag'),
])
def test_a_wrong_age_or_thing_in_hand_counts_only_when_both_looks_have_it(comparison, second, verdict):
    assert judge(comparison, second)['verdict'] == verdict


def test_a_wrong_age_is_drawn_again_with_the_age_said_and_a_thing_in_hand_only_once():
    first = [{'file': 'a', 'how': 'first drawing', 'kinds': ['wrong_identity']}]
    plan = jobs.next_try(judge(seen(YOUNG), again(32)), first)
    assert plan['how'] == 'prompt' and 'sixty-three-year-old' in plan['correction']

    rod = judge(seen(ROD), again(right='metal rod'))
    held = {'file': 'a', 'how': 'first drawing', 'kinds': ['wrong_held_object']}
    assert jobs.next_try(rod, [held])['correction'] == 'Noah holds nothing. Both hands are empty.'
    assert jobs.next_try(rod, [held, {**held, 'how': 'prompt'}]) is None


def test_of_two_as_good_the_one_who_looks_his_age_is_better():
    young, wrong_place = judge(seen(YOUNG), again(55)), judge(seen(('wrong_place', 'The light is on.')), [])
    assert wrong_place['score'] < young['score']


def shot(action='looking up at the shapes', see='Several flat shapes stop at the bright line.'):
    return BeautifulSoup(f'<c><image index="51" script_see="{see}" scene_characters="Noah" Noah_action="{action}"/></c>', 'xml').image


def test_hands_are_asked_about_once_and_only_things_of_the_shot_are_kept(monkeypatch):
    image = shot(action='sawing at the cork of the bottle with a pocket knife')
    ask = Mock(return_value={'people': [{'picture': '51', 'person': 'Noah', 'holds': ['pocket knife', 'closet rod', 'bottle']}]})
    assert people.hands(image) is None
    people.ask_hands([image], ask)
    assert people.hands(image) == {'Noah': ['pocket knife', 'bottle']}
    image['Noah_action'] = 'standing'
    assert people.hands(image) is None  # Another shot, another question.


def test_an_unusable_answer_about_hands_claims_nothing(monkeypatch):
    image = shot()
    people.ask_hands([image], Mock(return_value='no'))
    monkeypatch.setattr('artifact_editor.characters.characters.get_book_catalog',
                        lambda chapter: {'Noah': {'name': 'Noah', 'description': 'A sixty-three-year-old man.'}})
    facts = people.facts(None, image)
    assert facts['Noah']['holds'] is None and people.told(facts) == 'Noah is sixty-three years old.'


def test_the_writers_and_the_encoder_get_the_facts(monkeypatch):
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(COMFY_DIRS={'comfyui': {'OUTPUT_DIR': '/out/'}}))
    path = next((Path(__file__).parents[1] / 'templates').glob('ui.t2i.krea2-references_*.json'))
    workflow, plain = json.loads(path.read_text()), json.loads(path.read_text())
    still_prompt.for_video(workflow, name='shot', people=known())
    for title in still_prompt.WRITERS:
        node = next(node for node in workflow['nodes'] if node.get('title') == title)
        assert 'Noah is sixty-three years old. Noah holds nothing. Both hands are empty.' in node['widgets_values'][0]
        assert node['widgets_values_named']['string'] == node['widgets_values'][0]
    assert any(node.get('widgets_values', [None])[0] == 'Noah is sixty-three years old.'
               for graph in workflow['definitions']['subgraphs'] for node in graph['nodes'] if node['type'] == 'StringConcatenate')
    still_prompt.for_video(plain, name='shot', people={})
    assert 'FACTS ABOUT THIS PICTURE' not in json.dumps(plain)


def test_somebody_out_of_view_is_not_drawn_in_by_an_age():
    facts = known()
    facts['Noah']['seen'] = False
    assert people.ages(facts) == '' and 'sixty-three' in people.told(facts)
