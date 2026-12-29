"""Video mode: a scene keeps one room and one outfit for each person, in the prompts and in what is drawn."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

from bs4 import BeautifulSoup
import pytest

from artifact_editor.directors.video import scene, script
from artifact_editor.images import cast_quality as quality
from artifact_editor.images import jobs

TREE = '''<c><scene index="3" script_scene="s" script_heading="INT. KITCHEN" description="A dark kitchen." src="scene_3.png" image_version="a"/>
<image index="50" src="a.png" still_checked="a.png" still_verdict="flag" script_see="He looks." scene_characters="Noah" Noah_description="grey t-shirt, sweatpants"/>
<image index="51" src="b.png" still_checked="b.png" still_verdict="checking" script_see="He turns." scene_characters="Noah" Noah_description="grey t-shirt, sweatpants"/>
<image index="52" src="c.png" script_see="He is in a robe." scene_characters="Noah" Noah_description="bathrobe"/></c>'''


@pytest.fixture
def tree():
    return BeautifulSoup(TREE, 'xml')


@pytest.fixture
def chapter(tmp_path, monkeypatch):
    import const
    monkeypatch.setattr(const, 'LIBRARY_DIR', str(tmp_path), raising=False)
    (tmp_path / 'scenes').mkdir()
    (tmp_path / 'scenes' / 'scene_3.png').write_bytes(b'x')
    for name in 'abc':
        (tmp_path / f'{name}.png').write_bytes(b'x')
    return SimpleNamespace(chapterdir='', save_scene=Mock(), get_image_filename=lambda image: str(tmp_path / image['src']))


def settled(chapter, tree):
    ask = Mock(return_value={'outfits': [{'number': 1, 'wears': 'grey t-shirt, grey sweatpants'}, {'number': 2, 'wears': 'blue bathrobe'}]})
    look_at = Mock(return_value='Olive green cabinets under a small window.')
    scene.settle(chapter, tree.find_all('image'), ask=ask, look_at=look_at)
    return ask, look_at


def test_a_scene_is_settled_once_and_looked_at_again_when_its_picture_is_replaced(chapter, tree):
    ask, look_at = settled(chapter, tree)
    scene.settle(chapter, tree.find_all('image'), ask=ask, look_at=look_at)
    assert ask.call_count == look_at.call_count == 1
    tree.scene['image_version'] = 'b'
    scene.settle(chapter, tree.find_all('image'), ask=ask, look_at=look_at)
    assert look_at.call_count == 2 and ask.call_count == 1


def test_clothes_change_only_where_the_script_changes_them(chapter, tree):
    settled(chapter, tree)
    first, second, robe = tree.find_all('image')
    assert scene.outfit(first, 'Noah') == scene.outfit(second, 'Noah') == 'grey t-shirt, grey sweatpants'
    assert scene.outfit(robe, 'Noah') == 'blue bathrobe'
    assert 'Olive green cabinets' in scene.told(first) and 'Noah wears grey t-shirt, grey sweatpants.' in scene.told(first)


@pytest.mark.parametrize('answer', [{'outfits': [{'number': 1, 'wears': 'black jeans'}]}, {'outfits': []}, 'no'])
def test_an_outfit_that_loses_the_scripts_words_is_not_used(chapter, tree, answer):
    scene.settle(chapter, [tree.image], ask=Mock(return_value=answer), look_at=Mock(return_value='A room with walls.'))
    assert scene.outfit(tree.image, 'Noah') == 'grey t-shirt, sweatpants'


def test_a_settled_colour_or_cabinet_is_not_a_stray(chapter, tree):
    settled(chapter, tree)
    assert script.strays(tree.image, 'He stands at the olive green cabinets in grey sweatpants.') == []


def answers(monkeypatch, *replies):
    chat = Mock(side_effect=[json.dumps(reply) for reply in replies])
    monkeypatch.setitem(__import__('sys').modules, 'llama_inference', SimpleNamespace(chat_completion=chat))
    return chat


ROOM = {'about': 'room', 'thing': 'cabinets', 'in_the_still': 'brown wood', 'should_be': 'olive green', 'clear': True}


@pytest.mark.parametrize('first, judgement, kinds', [
    (ROOM, 'different', ['mismatch_room']),
    (ROOM, 'same', []),
    (ROOM, 'cannot tell', []),
    ({**ROOM, 'clear': False}, None, []),
    ({**ROOM, 'about': 'hair', 'thing': 'hair'}, 'different', ['mismatch_hair']),
])
def test_only_a_clear_difference_seen_twice_counts(chapter, tree, monkeypatch, first, judgement, kinds):
    settled(chapter, tree)
    second = {'number': 1, 'in_the_first_picture': 'x', 'in_the_other_pictures': 'y', 'judgement': judgement}
    chat = answers(monkeypatch, {'differences': [first]}, {'answers': [second]})
    result = scene.compare(chapter, tree.find_all('image')[1], 'b.png')
    assert [row['kind'] for row in result['defects']] == kinds
    assert len(chat.call_args.kwargs['reference_image_paths']) == 2  # The room, and the shot before.
    if judgement:
        assert 'brown wood' not in chat.call_args.args[1]  # The second look isn't told what the first one saw.


def test_other_clothes_or_an_unusable_answer_say_nothing(chapter, tree, monkeypatch):
    settled(chapter, tree)
    robe = tree.find_all('image')[2]
    assert scene.neighbours(chapter, robe) == []
    answers(monkeypatch, 'nonsense')
    assert scene.compare(chapter, robe, 'c.png')['defects'] == []


CONTRACT = {'characters': {'Noah': {'name': 'Noah', 'description': 'A man.', 'clothes': '', 'must_be_seen': True}}}
COUNT = {'certain': True, 'subjects': [{'character_tag': 'Noah'}]}
UNLIKE = [{'kind': 'mismatch_room', 'location': 'cabinets', 'evidence': 'brown', 'fix': 'olive'}]


def judged(unlike=(), *defects):
    verdict = quality.still_verdict(CONTRACT, COUNT, {'verdict': 'fix', 'defects': list(defects)}, (), unlike)
    return {**verdict, 'contract': CONTRACT, 'inventory': COUNT, 'remedy': {'instruction': 'x', 'also': []} if unlike else None}


def attempts(*rows):
    return [{'file': str(number), 'how': how, 'kinds': list(kinds)} for number, (how, *kinds) in enumerate(rows)]


def test_a_still_unlike_its_scene_is_edited_from_the_last_whole_drawing_three_times_at_most():
    unlike = judged(UNLIKE)
    assert unlike['verdict'] == 'fix' and unlike['score'] > judged()['score']
    assert jobs.next_try(unlike, attempts(('first drawing', 'mismatch_room')))['from'] == '0'
    rows = [('first drawing', 'mismatch_room'), ('edit', 'mismatch_room'), ('edit', 'mismatch_room')]
    assert jobs.next_try(unlike, attempts(*rows))['from'] == '0'
    assert jobs.next_try(unlike, attempts(*rows, ('edit', 'mismatch_room'))) is None


def test_an_edit_that_matches_is_not_thrown_away_over_clothes():
    clothes = judged((), {'kind': 'wrong_clothes', 'evidence': 'too large'})
    assert jobs.next_try(clothes, attempts(('first drawing', 'mismatch_room'), ('edit', 'wrong_clothes'))) is None


def test_the_edit_gets_the_room_and_an_earlier_shot(chapter, tree):
    settled(chapter, tree)
    plan = scene.remedy(chapter, tree.find_all('image')[1], {'mismatch_room', 'mismatch_clothes'})
    assert [path.rsplit('/', 1)[1] for _, _, path in plan['also']] == ['scene_3.png', 'a.png'] and json.dumps(plan)
    assert '<image2>' in plan['instruction'] and '<image3>' in plan['instruction'] and 'grey sweatpants' in plan['instruction']


def test_an_edit_that_lost_only_the_age_is_edited_again_and_a_drawing_is_drawn_again():
    aged = {'verdict': 'fix', 'act_on': [{'kind': 'wrong_identity', 'about': 'age'}], 'contract': CONTRACT, 'inventory': COUNT,
            'older': scene.older(CONTRACT, {'Noah': {'name': 'Noah', 'age': 'sixty-three years old'}}, [('Noah', 'noah.png')])}
    plan = jobs.next_try(aged, attempts(('edit', 'wrong_identity')))
    assert plan['how'] == 'edit' and 'from' not in plan and plan['also'] == [('characters', 'Noah', 'noah.png')]
    assert 'sixty-three years old' in plan['instruction']
    assert jobs.next_try(aged, attempts(('first drawing', 'wrong_identity')))['how'] == 'prompt'
    assert jobs.next_try(aged, attempts(*[('edit', 'wrong_identity')] * 4)) is None
