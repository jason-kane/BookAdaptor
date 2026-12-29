"""One flow, two directors: the Book Director as it always was, and the Video Director that films a script."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from bs4 import BeautifulSoup
import pytest

from artifact_editor import directors
from artifact_editor.directors.base import Director
from artifact_editor.directors.video import movement, pictures, review, script


def stand_in(tree=None, **config):
    tree = tree or BeautifulSoup('<chapter/>', 'xml')
    return SimpleNamespace(config=config, chapterdir='x', get_xml=lambda: tree, images=lambda: tree.find_all('image'),
                           save_image=Mock(), save_timeline=Mock(), kwargs={})


SCRIPT = '''<chapter><paragraph index="0">
<scene index="0" description="A narrow hall at night." tod="night" script_heading="INT. HALL - NIGHT"
  script_props='["umbrella stand", "vacuum"]' script_names='{"Bea Anna Marsh": "Bea", "Bea_Anna_Marsh": "Bea"}'/>
<image index="0" camera="wide_shot" scene_characters="Bea_Anna_Marsh" Bea_Anna_Marsh_description="striped pyjamas"
  Bea_Anna_Marsh_action="holding a lamp" Bea_Anna_Marsh_pose="standing" script_gag="1"
  description="The umbrella stand topples and the vacuum skids away by itself."
  script_see="The umbrella stand topples and the vacuum skids away by itself."/>
<silence index="0" duration="2" frames="48" script_pause="1"/>
<phrase index="0" duration="4" frames="96" speaker="Bea_Anna_Marsh" script_mode="voice_over" script_delivery="flat">There was a dog on our street once.</phrase>
<phrase index="1" duration="4" frames="96" speaker="Bea_Anna_Marsh" script_mode="voice_over" script_delivery="flat">It drove a red tractor.</phrase>
<phrase index="2" duration="3" frames="72" speaker="Bea_Anna_Marsh" script_mode="on_screen" script_delivery="shouting">Stop that!</phrase>
<image index="1" camera="close_up" scene_characters="" description="A picture falls off the wall." script_see="A picture falls off the wall."/>
<phrase index="3" duration="2" frames="48" speaker="Bea_Anna_Marsh" script_mode="voice_over" script_delivery="">Mother.</phrase>
</paragraph></chapter>'''


@pytest.fixture
def tree():
    return BeautifulSoup(SCRIPT, 'xml')


# Which one

def test_a_script_gets_the_video_director_and_everything_else_the_book_director():
    assert isinstance(directors.of(stand_in(story_script=True)), directors.VideoDirector)
    assert isinstance(directors.of(stand_in()), directors.BookDirector)
    assert isinstance(directors.of(SimpleNamespace()), directors.BookDirector)
    assert isinstance(directors.of(stand_in(story_script=True, director='book')), directors.BookDirector)
    assert isinstance(directors.of(stand_in(director='nobody')), directors.BookDirector)
    assert all(issubclass(kind, Director) for kind in directors.KINDS.values())


def test_the_flow_has_no_question_about_which_director_it_is():
    source = Path(directors.base.__file__).read_text()
    flow = source[source.index('    def score('):]
    assert 'kind' not in flow and 'script' not in flow and 'video' not in flow.replace("checkpoint('video'", '').casefold().replace('whole video', '')


def test_the_choice_is_kept_and_a_started_run_keeps_its_director(tmp_path, monkeypatch, tree):
    from artifact_editor import config
    from artifact_editor.chapter import six_shooter
    saved, state = {'story_script': True}, {}
    monkeypatch.setattr(config, 'get_config', lambda _: dict(saved))
    monkeypatch.setattr(config, 'save_config', lambda _, value: saved.update(value))
    monkeypatch.setattr(six_shooter, 'read', lambda _: state)
    chapter = stand_in(tree, story_script=True)
    assert directors.choose(chapter, 'book').kind == 'book' == saved['director'] == directors.of(chapter).kind
    assert [other.kind for other in directors.others(chapter)] == ['video']
    state.update(status='paused')
    with pytest.raises(ValueError, match='keeps the director'):
        directors.choose(chapter, 'video')
    with pytest.raises(ValueError, match='didn’t come from one'):
        directors.VideoDirector(stand_in()).check()
    assert directors.others(stand_in()) == []


def keeper(tmp_path, state=None):
    file = tmp_path / 'run.json'
    if state:
        file.write_text(json.dumps(state))
    return SimpleNamespace(path=lambda _: file, read=lambda _: json.loads(file.read_text()) if file.exists() else {},
                           save=lambda _, value: file.write_text(json.dumps(value)))


def test_an_old_paused_run_cannot_go_on_with_the_video_director(tmp_path, tree):
    director = directors.of(stand_in(tree, story_script=True))
    old = {'status': 'paused', 'rounds': 20, 'completed': ['import'], 'sections': 'old text'}
    director._make = Mock()
    with pytest.raises(directors.RunBelongsElsewhere, match='Put it right'):
        director.score({'action': 'textoviva_score', 'job_id': 'j'}, Mock(), Mock(), keeper(tmp_path, old))
    director._make.assert_not_called()
    assert json.loads((tmp_path / 'run.json').read_text()) == old
    assert 'Book Director' in director.obstacle(old) and director.obstacle({}) == ''
    assert directors.BookDirector(stand_in()).obstacle(old) == ''


def test_a_run_remembers_its_director_and_resumes_where_it_stopped(tmp_path, tree):
    director, store = directors.of(stand_in(tree, story_script=True)), keeper(tmp_path)
    seen = []

    def make(run, assets):
        run.checkpoint('one', lambda: seen.append('one'))
        if len(seen) == 1 and not seen.append('stop'):
            raise ValueError('stopped')
        run.checkpoint('two', lambda: seen.append('two'))
    director._make = make
    task = {'action': 'textoviva_score', 'job_id': 'j', 'sections': 'words'}
    with pytest.raises(ValueError, match='stopped'):
        director.score(task, Mock(), Mock(), store)
    assert store.read(None)['director'] == 'video' and store.read(None)['status'] == 'paused'
    director.score({**task, 'sections': 'later'}, Mock(), Mock(), store)
    assert seen == ['one', 'stop', 'two'] and store.read(None)['sections'] == 'words' and store.read(None)['status'] == 'complete'
    with pytest.raises(ValueError, match='doesn’t make this run'):
        director.score({'action': 'textoviva_six_shooter', 'job_id': 'j'}, Mock(), Mock(), store)


def test_the_book_director_calls_what_was_always_called(monkeypatch):
    from artifact_editor.chapter import timeline
    from artifact_editor.images import images
    calls = []
    for module, name in ((timeline, 'place_image_slots'), (images, 'generate_missing_metadata'), (images, 'generate_metadata_from_text'),
                         (images, 'generate_image_description'), (images, 'generate_animation_prompt')):
        monkeypatch.setattr(module, name, lambda *a, name=name, **k: calls.append((name, a, k)))
    chapter, image = stand_in(), object()
    book = directors.of(chapter)
    book.place_pictures()
    book.describe_pictures()
    book.describe(image)
    book.movement(image, draft=True)
    assert calls == [
        ('place_image_slots', (chapter,), {}), ('generate_missing_metadata', (chapter,), {'progress': None}),
        ('generate_metadata_from_text', (chapter, image), {'force_all': True, 'progress': None}),
        ('generate_image_description', (image,), {'force': True, 'chapter': chapter}),
        ('generate_animation_prompt', (), {'chapter': chapter, 'image_xml': image, 'draft': True})]
    assert {action: rounds for action, (_, rounds) in book.runs.items()} == {'textoviva_six_shooter': 6, 'textoviva_score': 20}
    assert book.scene_notes(image) == {} and book.outlines


# Pictures

def test_a_long_shot_is_cut_to_another_angle_on_the_same_moment(tree):
    added = pictures.place(tree, first=40)
    assert [image['index'] for image in added] == ['40']
    image, = added
    assert image.find_next('phrase')['index'] == '1'  # Six seconds in, as late as a clip can last.
    assert image['script_continues'] == '0' and image['scene_characters'] == 'Bea_Anna_Marsh'
    assert image['Bea_Anna_Marsh_description'] == 'striped pyjamas'
    assert pictures.SIZES[image['camera']] == 'middle'  # Between a wide shot and a close-up.
    assert pictures.place(tree) == []


def test_an_added_picture_is_written_from_its_shot_and_not_from_what_is_talked_about(tree):
    image, = pictures.place(tree)
    asked = []

    def generate(prompt, schema):
        asked.append(prompt)
        assert schema['properties']['people']['items']['properties']['name']['enum'] == ['Bea']
        what = 'A dog looks up at a red tractor.' if len(asked) == 1 else 'Bea clutches her lamp beside the toppled umbrella stand.'
        return {'description': what, 'people': [{'name': 'Bea', 'pose': 'standing', 'doing': 'clutching her lamp'}]}
    pictures.complete(stand_in(tree), image, generate=generate)
    assert 'vacuum skids away by itself' in asked[0] and 'A narrow hall at night.' in asked[0] and 'A picture falls' in asked[0]
    assert 'dog' in asked[1].split('Your last answer')[1]
    assert image['description'].startswith('Bea clutches') and image['Bea_Anna_Marsh_action'] == 'clutching her lamp'
    pictures.complete(stand_in(tree), image, generate=Mock(side_effect=AssertionError))  # Already written.


def test_a_shot_keeps_the_scripts_words_and_nobody_is_the_focus_of_an_empty_one(tree):
    shot, empty = tree.find_all('image')
    for image in (shot, empty):
        pictures.complete(stand_in(tree), image, again=True, generate=Mock(side_effect=AssertionError))
    assert shot['description'] == shot['script_see'] and shot['focus_character'] == 'Bea_Anna_Marsh'
    assert empty['focus_character'] == '' and 'FOCUS_CHARACTER' not in empty['meta_prompt']
    notes = pictures.notes(shot)
    assert 'topples' in notes['visual_constraints'] and notes['interpretation_priority']
    assert pictures.notes(BeautifulSoup('<chapter><scene/><image index="0"/></chapter>', 'xml').image) == {}


def test_a_picture_somebody_chose_is_left_alone(tree):
    image = tree.image
    image.attrs.update(source_image='mine.png')
    before = dict(image.attrs)
    pictures.complete(stand_in(tree), image, again=True, generate=Mock(side_effect=AssertionError))
    assert image.attrs == before and pictures.place(tree) == []


# Movement

GOOD = 'The umbrella stand topples over and the vacuum skids away by itself as the camera pushes in.'
STILL = 'The hall is entirely still. The umbrella stand rests by the wall, and the scene is unchanged.'


def test_movement_is_told_the_whole_action_its_lines_and_that_it_is_a_joke(tree):
    told = movement.direction(tree.image)
    assert 'topples and the vacuum skids away by itself' in told and 'visual joke' in told and 'flat' in told
    added, = pictures.place(tree)
    added['description'] = 'Bea looks down.'
    told = movement.direction(added)
    assert 'CARRIES ON FROM ANOTHER ANGLE' in told and 'THIS PART OF IT: Bea looks down.' in told and 'visual joke' not in told


def test_movement_that_freezes_a_shot_is_written_again(tree):
    shot, problems = tree.image, []

    def rewrite(problem):
        problems.append(problem)
        return GOOD
    assert movement.performed(shot, STILL, rewrite) == GOOD and 'topples' in problems[0]
    assert movement.performed(shot, GOOD, Mock(side_effect=AssertionError)) == GOOD
    assert movement.performed(shot, 'The umbrella stand topples, the vacuum waits.', lambda _: STILL).startswith('The umbrella stand topples')


def test_a_script_that_asks_for_stillness_gets_it(tree):
    shot = tree.image
    shot['script_see'] = 'Everything stops. The umbrella stand is motionless.'
    assert not script.lost(shot, 'Everything stops at once. The umbrella stand is motionless and the hall is still.')


# Review

def fix(picture='0', where='movement', kind='stray_thing', wrong='a brown dog', text='No dog is in the hall.'):
    return {'picture': picture, 'where': where, 'kind': kind, 'wrong': wrong, 'fix': text}


@pytest.mark.parametrize('row, allowed', [
    (fix(), True),
    (fix(where='still', wrong='umbrella stand', text='A lamp.'), False),  # The script says what a shot shows.
    (fix(wrong='The umbrella stand topples over', text='The stand is upright.'), False),  # The script's own action.
    (fix(wrong='the vacuum skids away by itself', text='The vacuum is by the wall.'), False),  # The payoff.
    (fix(text='Hold a static shot instead.'), False),
    (fix(text='Keep the movement subtle and ambient.'), False),
    (fix(wrong='a purple cat'), False),  # Not in the text at all.
    (fix(kind='missing_action', wrong='topples', text='The stand topples.'), False),  # It is all there.
])
def test_a_review_can_only_ask_for_what_puts_a_mistake_right(tree, row, allowed):
    tree.image['animation_prompt'] = GOOD + ' On the floor a brown dog sleeps.'
    assert bool(review.refusal(tree.image, row)) is not allowed


def test_still_turning_is_not_a_wish_for_stillness(tree):
    tree.image['animation_prompt'] = GOOD + ' On the floor a brown dog sleeps.'
    assert not review.refusal(tree.image, fix(text='The stand is still toppling and there is no dog.'))
    assert review.refusal(tree.image, fix(text='The hall is still.'))


def test_a_correction_filed_under_the_wrong_text_still_counts(tree):
    shot = tree.image
    shot['animation_prompt'] = GOOD + ' On the floor a brown dog sleeps.'
    found = review.find([shot], lambda *_: {'mistakes': [fix(where='still')]})
    assert [(row['where'], row['refused']) for row in found][:1] == [('movement', '')]


def test_an_added_picture_shows_nobody_who_is_not_in_it(tree):
    image = tree.new_tag('image', attrs={'index': '9', 'script_continues': '1', 'camera': 'wide_shot', 'scene_characters': ''})
    tree.find('phrase', index='3').insert_before(image)
    answers = iter([{'description': 'Bea looks at the fallen picture.', 'people': []},
                    {'description': 'The fallen picture lies in the hall.', 'people': []}])
    asked = []
    pictures._describe(image, [], '', lambda prompt, _: asked.append(prompt) or next(answers))
    assert image['description'] == 'The fallen picture lies in the hall.' and 'had Bea' in asked[1]
    assert not pictures.script.speakers(image)


def test_movement_knows_where_the_shot_is_and_starts_at_once(tree):
    first, second = tree.find_all('image')
    assert 'This opens the scene.' in movement.direction(first)
    told = movement.direction(second)
    assert first['script_see'] in told and 'Nobody is seen' in told and 'first second' in told


def test_a_review_mends_a_mistake_and_never_loses_the_action(tree, monkeypatch):
    chapter, saved = stand_in(tree), Mock()
    monkeypatch.setattr(review, '_redraw', Mock())
    shot, second = tree.find_all('image')
    shot.attrs.update(animation_prompt=GOOD + ' On the floor a brown dog sleeps.', prompt='x')
    second.attrs.update(animation_prompt='A picture falls off the wall and smashes.', prompt='x')
    asked = []

    def ask(question, schema):
        asked.append(question)
        return {'mistakes': [fix()] if len(asked) == 1 else []}

    def write(chapter, image, draft):
        assert 'No dog is in the hall.' in image['script_correction']
        image['animation_prompt'] = GOOD
    state = review.run(chapter, {}, saved, 3, Mock(), ask=ask, write=write)
    assert shot['animation_prompt'] == GOOD and state['finished'] and len(asked) == 2
    assert 'PICTURE 1' in asked[0] and 'PICTURE 1' not in asked[1]  # Then only what changed.
    assert review.told(state) == 'Video Director: 1 picture put right.'

    shot['animation_prompt'] = before = GOOD + ' On the floor a brown dog sleeps.'
    state = review.run(chapter, {}, saved, 3, Mock(), ask=lambda *_: {'mistakes': [fix()]},
                       write=lambda chapter, image, draft: image.attrs.update(animation_prompt=STILL))
    assert shot['animation_prompt'] == before and 'script_correction' in shot.attrs
    assert 'turned down to keep the script' in review.told(state)


def test_a_review_goes_on_after_a_pause_without_asking_again(tree):
    chapter, state = stand_in(tree), {}
    for image in tree.find_all('image'):
        image['animation_prompt'] = GOOD if image['index'] == '0' else 'A picture falls off the wall.'
    second = BeautifulSoup(SCRIPT.replace('index="0"', 'index="10"', 3).replace('index="1" camera', 'index="11" camera'), 'xml')
    for image in second.find_all('image'):
        image['animation_prompt'] = GOOD if image['index'] == '10' else 'A picture falls off the wall.'
    tree.chapter.append(second.paragraph)
    asked = []

    def ask(question, schema):
        asked.append(question)
        if len(asked) == 2:
            raise RuntimeError('paused')
        return {'mistakes': []}
    with pytest.raises(RuntimeError):
        review.run(chapter, state, Mock(), 3, Mock(), ask=ask)
    review.run(chapter, state, Mock(), 3, Mock(), ask=ask)
    assert len(asked) == 3 and asked[1] == asked[2] != asked[0]


def test_what_the_code_can_see_is_mended_even_if_the_model_misses_it(tree):
    tree.image['animation_prompt'] = STILL
    found = review.find([tree.image], ask=lambda *_: {'mistakes': []})
    assert [row['kind'] for row in found] == ['missing_action'] and not found[0]['refused']


# The first director's look at the notes, before anything is drawn

DROPPED = ('flipping the dead light switch and standing in the dark doorframe, holding the closet rod (dropped) — holding nothing, '
           'jacket open, staring at the switch.')


def test_a_thing_already_dropped_leaves_the_note(tree):
    from artifact_editor.directors.video import notes
    shot = tree.image
    shot['Bea_Anna_Marsh_action'] = DROPPED
    found = review.find([shot], lambda *_: {'mistakes': []}, noted=True)
    (row,) = [row for row in found if row['where'] == 'note']
    assert row['wrong'] == 'holding the closet rod (dropped)' and not row['refused']
    assert review._notes_right(shot, [row])
    assert shot['Bea_Anna_Marsh_action'] == ('flipping the dead light switch and standing in the dark doorframe, holding nothing, '
                                             'jacket open, staring at the switch.')
    assert notes.problems(shot) == [] and 'prompt' not in shot.attrs


@pytest.mark.parametrize('note', ['holding a lamp', 'holding nothing', 'holding the door open, one hand empty', 'carrying the lamp out'])
def test_an_ordinary_note_is_left_alone(tree, note):
    from artifact_editor.directors.video import notes
    tree.image['Bea_Anna_Marsh_action'] = note
    assert notes.problems(tree.image) == []


def test_notes_are_only_reviewed_in_video_mode(tree):
    tree.image['Bea_Anna_Marsh_action'] = DROPPED
    tree.image['prompt'] = 'Bea in a hall.'
    asked = []

    def ask(question, schema):
        asked.append((question, json.dumps(schema)))
        return {'mistakes': []}
    review.find([tree.image], ask)
    review.find([tree.image], ask, noted=True)
    assert 'closet rod' not in asked[0][0] and '"note"' not in asked[0][1]
    assert 'NOTE ON Bea' in asked[1][0] and 'STILL PROMPT: Bea in a hall.' in asked[1][0] and '"note"' in asked[1][1]


def test_a_note_correction_cannot_change_the_script_or_bring_somebody_in(tree):
    shot = tree.find_all('image')[0]
    shot['Bea_Anna_Marsh_action'] = 'The umbrella stand topples, holding a lamp'
    assert review.refusal(shot, fix(where='note', wrong='The umbrella stand topples', text='nothing'))
    assert review.refusal(shot, fix(where='note', wrong='holding a lamp', text='holding a brown dog'))
    assert review.refusal(shot, fix(where='note', wrong='holding a kettle', text='nothing'))
    assert not review.refusal(shot, fix(where='note', wrong='holding a lamp', text='nothing'))


def test_a_look_before_drawing_happens_once_for_the_same_picture(tree, monkeypatch):
    chapter, shot = stand_in(tree, story_script=True), tree.image
    shot.attrs.update(Bea_Anna_Marsh_action=DROPPED, prompt='Bea holds the closet rod.')
    monkeypatch.setattr(review, '_prompt', lambda chapter, image: image.attrs.setdefault('prompt', 'Bea stands.'))
    monkeypatch.setattr(review.scene, 'settle', lambda *args, **options: None)
    ask = Mock(return_value={'mistakes': [], 'people': []})
    review.before_drawing(chapter, [shot], ask=ask)
    review.before_drawing(chapter, [shot], ask=ask)
    assert ask.call_count == 2 and shot['prompt'] == 'Bea stands.' and 'closet rod' not in shot['Bea_Anna_Marsh_action']


def test_a_stranger_in_the_still_prompt_has_it_written_again(tree):
    from artifact_editor.directors.video import notes
    second = tree.find_all('image')[1]
    second['prompt'] = 'Bea watches the picture fall.'
    assert notes.strangers(second) == ['Bea'] and notes.strangers(tree.image) == []
    assert review._notes_right(second, []) and 'prompt' not in second.attrs
