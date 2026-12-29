"""Scenes written as film scripts, with the fixtures and fake model of the other StoryBuilder tests."""
from copy import deepcopy
import json
from pathlib import Path
import re

import pytest

from test_story_builder_store import (HTMX, SECRET, Room, client, draft_season, engine, library, reply, season, settings,  # noqa: F401
                                      web)
from story_builder import (catalog, drafting, estimate, fullness, intake, jobs, live, render, script, script_import, steps, store,
                           worker, writing)

KEY = 'part1_scene1'
PLAN = 'The lamp is found lit. Bea says “Who left this burning?” Nobody owns up.'


@pytest.fixture
def scripted(season):  # noqa: F811
    with store.changing(season) as story:
        store.save_item(story, f'beat:{KEY}', PLAN)
        store.save_item(story, 'beat:part1_scene2', 'They count the matches. One is short.')
        store.add_entry(story, catalog.of(story).lines, 'Bea Marsh', 'Head keeper. Blunt.')
        store.save_item(story, f'beat:{KEY}', PLAN, told_from='Bea')
        store.add_entry(story, 'fact', 'The bell', 'The bell always speaks. It is always absolutely fair and ethical.')
    return season


def words(count, start='We counted the lamps twice'):
    return ' '.join([*start.split(), *['and'] * count][:count])


def scene(asked, **changes):
    """A script that nothing is wrong with, for whatever was asked."""
    now = asked['write_now']
    rows, count = [], len(now['steps'])
    pairs = round(now['seconds'] / 12)
    for number in range(pairs):
        covers = [step for step in range(1, count) if step == number + 1]
        rows.append({'kind': 'action', 'see': f'Bea lifts lamp {number} to the window.', 'framing': 'medium_shot', 'seconds': 4, 'gag': False,
                     'who': [{'name': 'Bea', 'doing': 'lifting a lamp', 'pose': 'standing'}], 'covers': covers, 'joke': ''})
        quoted = re.findall('“([^”]+)”', now['steps'][number]['plan']) if number < count else []  # The last step is the last line.
        rows.append({'kind': 'line', 'speaker': 'Bea', 'mode': 'on_screen', 'delivery': '', 'covers': [count] if number == pairs - 1 else [],
                     'text': words(20, quoted[0] if quoted else 'We counted the lamps twice'), 'joke': ''})
    return {'heading': {'place': 'Lamp room', 'inside': 'interior', 'time': 'night'}, 'set': 'Round white walls.',
            'light': {'direction': 'side', 'source': 'candlelight', 'quality': 'dim'}, 'props': ['a brass lamp'],
            'wears': [{'name': 'Bea', 'clothes': 'a grey coat'}], 'elements': rows, 'invented': ['A brass lamp'], **changes}


class Crew(Room):
    """The fake model, writing scripts. ``wrong`` changes its first try at each scene."""
    def __init__(self, wrong=None, **answers):
        super().__init__(**answers)
        self.wrong = wrong

    def draft(self, asked):
        found = scene(asked)
        if self.wrong and 'problems' not in asked:
            self.wrong(found)
        return found


def current(story_id, key=KEY):
    with store.reading(story_id) as story:
        draft = script.current(story, store.find_item(story, f'beat:{key}'))
        return draft and (draft.number, draft.origin, deepcopy(draft.script), draft.text, script.token(draft))


def found_in(story_id, written, key=KEY):
    with store.reading(story_id) as story:
        return script.problems(story, catalog.of(story).passage[key], script.tidy(written))


def good(story_id):
    with store.reading(story_id) as story:
        passage = catalog.of(story).passage[KEY]
        return scene(json.loads(script.request(story, passage, {}, [])))


def test_an_episode_is_written_as_scripts_and_carried_forward(scripted, client):  # noqa: F811
    _, crew = draft_season(client, scripted, 'chapter:1', Crew())
    first, second = crew.of('draft', 1)
    assert first['write_now']['steps'][0] == {'step': 1, 'plan': 'The lamp is found lit.'}
    assert first['write_now']['seconds'] == 150 and first['write_now']['people'] == ['Bea', 'Narrator']
    assert SECRET not in json.dumps(first)
    number, origin, written, text, _ = current(scripted)
    assert (number, origin) == (1, 'ai') and written['elements'][1]['speaker'] == 'Bea'
    assert text.startswith('INT. Lamp room, night') and 'Bea (on screen): Who left this burning?' in text
    # The next scene, the summary, and the check read the plain copy.
    assert text in json.dumps(second, ensure_ascii=False).replace('\\n', '\n')
    assert text in crew.of('check', 1)[0]['prose'] and crew.of('summary', 1)
    with store.reading(scripted) as story:
        state = drafting.chapter_state(story, 1)
        assert state.done == 2 and state.check == 'done' and state.words == 480
        assert fullness.parts(story, fullness.settings(story))[0].scenes[0].drafted == pytest.approx(2.4)
    # The text pane holds dialogue, with the other elements in the timeline.
    with store.reading(scripted) as story:
        assert 'INT.' not in drafting.whole_text(drafting.chapter_state(story, 1))
        assert drafting.ready(story, 1).done == 2


def test_script_import_preserves_timeline_and_detects_visual_edits(scripted, client, web, monkeypatch):
    from story_builder import books
    from artifact_editor.author.profile import read_json, write_json
    from artifact_editor.book.pages import load_sections

    monkeypatch.setenv('CHAPTER_STORAGE', 'postgres')
    draft_season(client, scripted, 'chapter:1', Crew())
    with store.changing(scripted) as story:
        link = books.find_book(story.id, story.book_author, story.book_title)
        book_config = books._chapter_path(link, 1).parents[1] / 'config.json'
        write_json(book_config, {**read_json(book_config), 'title_page_delta': {'ops': [{'insert': 'Book title\n'}]}})
        beat = store.find_item(story, f'beat:{KEY}')
        draft = beat.drafts[-1]
        source = deepcopy(draft.script)
        next(row for row in source['elements'] if row['kind'] == 'line')['text'] = 'Who left this burning?'
        source['elements'][0:0] = [
            script.element({'kind': 'sound', 'see': 'A door creaks.'}),
            script.element({'kind': 'pause', 'seconds': 7}),
        ]
        drafting._add(beat, script.readable(source), 'person', [], script=source)
        drafting.mark_checked(story, 1)
    base = f'/story-builder/{scripted}/chapters/1/book'
    assert 'Put in the book' in page(web, scripted).get_data(as_text=True)
    response = web.post(base, headers=headers(scripted))
    assert response.status_code == 200
    assert 'Open episode 1 in the book' in response.get_data(as_text=True)

    with store.changing(scripted) as story:
        link = books.find_book(story.id, story.book_author, story.book_title)
        state = drafting.chapter_state(story, 1)
        assert state.in_book == 'same'
        with books.chapter_open(link, 1) as chapter:
            tree = chapter.get_xml()
            assert [section['section_type'] for section in load_sections(chapter)] == ['chapter_text']
            assert [tag.name for tag in tree.paragraph.find_all(True)][:7] == [
                'scene', 'image', 'sound', 'silence', 'silence', 'image', 'silence',
            ]
            assert tree.scene['lighting_source'] == 'candlelight'
            assert tree.sound['requested_description'] == 'A door creaks.'
            assert [pause['duration'] for pause in tree.find_all('silence')[:2]] == ['5.000', '2.000']
            assert tree.phrase['speaker'] == 'Bea'
            assert tree.phrase['speaker_source'] == 'manual'
            assert tree.phrase.get_text() == 'Who left this burning?'
            assert books.chapter_text(chapter) == drafting.whole_text(state)
        beat = store.find_item(story, f'beat:{KEY}')
        source['elements'][2]['see'] = 'Bea raises the lamp to her face.'
        drafting._add(beat, script.readable(source), 'person', [], script=source)
        assert drafting.chapter_state(story, 1).in_book == 'older'


def test_published_script_edits_open_the_sync_warning(scripted, client, web, monkeypatch):
    monkeypatch.setenv('CHAPTER_STORAGE', 'postgres')
    draft_season(client, scripted, 'chapter:1', Crew())
    base = f'/story-builder/{scripted}'
    web.post(f'{base}/chapters/1/book', headers=headers(scripted))
    result = web.post(f'{base}/scripts/{KEY}', headers=headers(scripted), data={
        'action': 'scene', 'part': 'scene', 'place': 'Lantern room', 'inside': 'interior',
        'time': 'night', 'seen': current(scripted)[4],
    })

    html = result.get_data(as_text=True)
    assert 'Update episode 1 in BookAdaptor?' in html
    assert 'Estimated re-render time' in html
    assert current(scripted)[2]['heading']['place'] == 'Lantern room'
    with store.reading(scripted) as story:
        assert drafting.chapter_state(story, 1).in_book == 'older'


def test_script_wording_sync_keeps_other_recordings_and_shots(scripted, client, web, monkeypatch):
    import const
    from story_builder import books, replace

    monkeypatch.setenv('CHAPTER_STORAGE', 'postgres')
    draft_season(client, scripted, 'chapter:1', Crew())
    base = f'/story-builder/{scripted}'
    web.post(f'{base}/chapters/1/book', headers=headers(scripted))
    with store.reading(scripted) as story:
        link = books.find_book(story.id, story.book_author, story.book_title)
    chapter = replace._chapter(link, 1)
    original = chapter.get_xml()
    first, second = original.find_all('phrase')[:2]
    first.attrs.update(src='first.wav', frames='24', duration='1')
    second.attrs.update(src='second.wav', frames='48', duration='2', latex_rainbow='second-cache')
    original.image.attrs.update(src='shot.png', animated_src='shot.mp4', animation_prompt='Existing shot')
    chapter.save_timeline()
    directory = Path(const.LIBRARY_DIR) / chapter.get_paragraph_dir(0)
    for filename in ('first.wav', 'second.wav', 'shot.png', 'shot.mp4'):
        (directory / filename).write_bytes(filename.encode())
    second_index = second['index']
    previous = current(scripted)
    row_index = next(index for index, row in enumerate(previous[2]['elements']) if row['kind'] == 'line')
    line = previous[2]['elements'][row_index]
    new_text = line['text'].replace('counted', 'checked', 1)
    assert new_text != line['text']

    result = web.post(f'{base}/scripts/{KEY}', headers=headers(scripted), data={
        'action': 'save', 'part': row_index, 'kind': 'line', 'seen': previous[4],
        'speaker': line['speaker'], 'mode': line['mode'], 'delivery': line['delivery'],
        'text': new_text,
    })
    html = result.get_data(as_text=True)
    assert 'Update phrases in episode 1?' in html and 'will change 1 of ' in html
    assert 'Estimated re-render time' in html
    assert replace._chapter(link, 1).get_xml().phrase['src'] == 'first.wav'

    confirmed = web.post(f'{base}/chapters/1/replace', headers=headers(scripted), data={
        'seen': re.search(r'name="seen" value="(\w+)"', html)[1],
        'draft_revision': re.search(r'name="draft_revision" value="(\w+)"', html)[1],
        'updating': '1', 'scope': 'phrases',
    })
    assert 'The edits are in the existing timeline' in confirmed.get_data(as_text=True)
    updated = replace._chapter(link, 1).get_xml()
    assert updated.phrase.get_text() == new_text
    assert updated.phrase['index'] == first['index'] and not updated.phrase.get('src')
    assert updated.phrase['speaker'] == first['speaker']
    unchanged = updated.find('phrase', index=second_index)
    assert unchanged['src'] == 'second.wav' and unchanged['frames'] == '48'
    assert unchanged['latex_rainbow'] == 'second-cache'
    assert updated.image['src'] == 'shot.png' and updated.image['animated_src'] == 'shot.mp4'
    assert updated.image['animation_prompt'] == 'Existing shot'
    for filename in ('second.wav', 'shot.png', 'shot.mp4'):
        assert (directory / filename).read_bytes() == filename.encode()


def test_shot_description_sync_invalidates_only_the_matched_shot():
    from bs4 import BeautifulSoup
    from story_builder.phrase_sync import _shots

    timeline = BeautifulSoup('<chapter><paragraph><scene script_scene="scene1"/>'
                             '<image index="0" description="Old view" src="first.png" animated_src="first.mp4"/>'
                             '<image index="1" description="Wide view" src="second.png" animated_src="second.mp4"/>'
                             '</paragraph></chapter>', 'xml')
    assert _shots(timeline, [('scene1', 'Old view', 'New view')]) == [
        ('0', 'Old view', 'New view', 'first.png', 'first.mp4'),
    ]
    changed, unchanged = timeline.find_all('image')
    assert changed['description'] == 'New view' and not changed.get('src') and not changed.get('animated_src')
    assert unchanged['src'] == 'second.png' and unchanged['animated_src'] == 'second.mp4'


def test_a_script_is_corrected_once_and_the_better_one_kept(scripted, client):  # noqa: F811
    def rude(found):
        found['elements'][3]['text'] = words(20, 'Damn the lamp')
    _, crew = draft_season(client, scripted, f'beat:{KEY}', Crew(rude))
    asked = crew.of('draft', 1)
    assert len(asked) == 2 and 'Damn' in json.dumps(asked[1]['last_version'])
    assert any('“Damn” isn’t allowed' in problem for problem in asked[1]['problems'])
    assert 'Damn' not in current(scripted)[3]

    class Worse(Crew):
        def draft(self, asked):
            found = scene(asked)
            rude(found)
            if 'problems' in asked:
                found['elements'][5]['speaker'] = 'Zebulon'
                found['elements'][1]['text'] = words(20)
            return found
    crew = Worse()
    draft_season(client, scripted, 'beat:part1_scene2', crew)
    assert len(crew.of('draft', 1)) == 2 and 'Zebulon' not in current(scripted, 'part1_scene2')[3]

    class Broken(Crew):
        def __call__(self, client, prompt, **options):
            asked = json.loads(prompt)
            return 'not json' if 'problems' in asked else super().__call__(client, prompt, **options)
    before = current(scripted)
    draft_season(client, scripted, f'beat:{KEY}', Broken(rude))
    assert current(scripted)[0] == before[0] + 1 and 'Damn' in current(scripted)[3]  # Usable, and the page says what's wrong.


def test_each_check_finds_its_own_problem(scripted):
    clean = good(scripted)
    assert found_in(scripted, clean) == []
    with store.changing(scripted) as story:
        match = next(entry for entry in story.entries if entry.name == 'The burnt match')
        store.save_item(story, match.ref, match.value, match.name, details={
            'payoff': 'The ferry was sold for scrap in the spring.', 'planted_in': 1, 'pays_off_in': 3})

    def after(change):
        written = deepcopy(clean)
        change(written['elements'], written)
        return {problem['kind'] for problem in found_in(scripted, written)}
    line = {'kind': 'line', 'speaker': 'Bea', 'mode': 'on_screen', 'delivery': '', 'text': 'And then some.', 'covers': [], 'joke': ''}
    assert 'length' in after(lambda rows, _: rows.__delitem__(slice(4, 14)))
    assert 'silence' in after(lambda rows, _: [row.update(seconds=0) for row in rows if row['kind'] == 'action'])
    assert after(lambda rows, _: rows[0].update(seconds=9)) >= {'picture'}
    assert 'picture' in after(lambda rows, _: rows.__delitem__(4))
    assert 'name' in after(lambda rows, _: rows[3].update(speaker='Zebulon'))
    assert 'name' not in after(lambda rows, _: rows[3].update(speaker='Narrator', mode='aside'))
    assert 'aside' in after(lambda rows, _: [row.update(speaker='Narrator', mode='aside') for row in rows[3:9:2]])
    assert after(lambda _, whole: whole.update(wears=[])) == {'clothes'}
    assert after(lambda rows, _: rows[3].update(text=words(20))) == {'words'}
    assert after(lambda rows, _: rows[5].update(text=words(20, 'Who left this burning?'))) == {'words'}
    assert 'secret' in after(lambda rows, _: rows[2].update(see='A notice: the ferry was sold for scrap in the spring.'))
    assert after(lambda _, whole: whole.update(set='A naked bulb.')) == {'clean'}
    assert 'clean' not in after(lambda rows, _: rows[5].update(text=words(20, 'Hello, assassin, pass the shell')))
    assert after(lambda rows, _: rows[0].update(covers=[])) == {'plan'}
    assert 'ending' in after(lambda rows, _: rows.append(line))


def test_someone_who_is_always_fair_never_mocks_or_hides(scripted):
    with store.changing(scripted) as story:
        store.add_entry(story, catalog.of(story).lines, 'The Bell', 'A voice from the tower.')
    written = good(scripted)
    written['elements'][5] |= {'speaker': 'The Bell', 'mode': 'off_screen', 'text': words(20, 'You should have asked')}
    assert {problem['kind'] for problem in found_in(scripted, written)} == {'fair'}
    written['elements'][5]['speaker'] = 'Bea'
    assert found_in(scripted, written) == []


def test_reserved_lines_and_own_words(scripted):
    with store.changing(scripted) as story:
        store.save_item(story, 'beat:part2_scene1', 'Bea says “I counted every match myself.”')
        bea = next(entry for entry in story.entries if entry.name == 'Bea Marsh')
        store.save_item(story, bea.ref, bea.value, bea.name, lines='I counted every match myself.')
        beat = store.find_item(story, f'beat:{KEY}')
        drafting._add(beat, 'Mine: the lamp was lit.\nNobody would say.', 'person', [])
    written = good(scripted)
    written['elements'][5]['text'] = words(20, 'I counted every match myself')
    assert {problem['kind'] for problem in found_in(scripted, written)} == {'reserved'}
    with store.reading(scripted) as story:
        asked = json.loads(script.request(story, catalog.of(story).passage[KEY], {}, []))
        assert asked['write_now']['own_words'].startswith('Mine: the lamp was lit.')
        assert script.current(story, store.find_item(story, f'beat:{KEY}')) is None  # It still needs its script.


def test_a_script_is_read_strictly():
    asked = {'write_now': {'seconds': 60, 'steps': [{'step': 1, 'plan': 'x'}]}}
    fine, invented = script.read(json.dumps(scene(asked)))
    assert invented == ['A brass lamp'] and script.tidy(fine) == fine
    for wrong in ({'elements': []}, {'elements': 'x'}, {'invented': None}, {'elements': [{'kind': 'song'}] * 3},
                  {'elements': [{'kind': 'action', 'see': ''}] * 3}, {'heading': {}}):
        with pytest.raises(intake.BadResult):
            script.read(json.dumps(scene(asked, **wrong)))
    ghost = scene(asked)
    ghost['elements'][1]['speaker'] = 'A voice'
    assert [row['mode'] for row in script.read(json.dumps(ghost))[0]['elements'] if row['kind'] == 'line'][:2] == ['off_screen', 'on_screen']
    odd = script.element({'kind': 'action', 'see': 'x', 'who': [{'name': 'A', 'pose': 'cartwheel'}, 3], 'framing': 'nope',
                          'seconds': 1e99, 'covers': 'all', 'gag': 'yes'})
    assert odd == {'kind': 'action', 'see': 'x', 'who': [{'name': 'A', 'doing': '', 'pose': 'standing'}], 'framing': 'medium_shot',
                   'seconds': 0, 'gag': False, 'covers': []}


def page(web, story_id, number=1):  # noqa: F811
    return web.get(f'/story-builder/{story_id}/scripts/{number}')


def headers(story_id, number=1):
    return {**HTMX, 'HX-Current-URL': f'http://localhost/story-builder/{story_id}/scripts/{number}'}


def test_every_line_can_be_edited_and_stays_the_persons(scripted, client, web):  # noqa: F811
    draft_season(client, scripted, 'chapter:1', Crew())
    body = page(web, scripted).get_data(as_text=True)
    assert body.count('story-line story-speech') == 24 and 'INT. Lamp room, night' in body and 'Bea wears: a grey coat' in body
    base, seen = f'/story-builder/{scripted}/scripts/{KEY}', current(scripted)[4]
    form = web.get(f'{base}/edit?part=3&seen={seen}', headers=headers(scripted)).get_data(as_text=True)
    assert 'What is said' in form and 'Who left this burning?' in form
    sent = {'action': 'save', 'part': '3', 'kind': 'line', 'seen': seen, 'text': 'Who <b>left</b> this burning?',
            'speaker': 'Bea', 'mode': 'voice_over', 'delivery': 'flat'}
    answer = web.post(base, data=sent, headers=headers(scripted))
    text = answer.get_data(as_text=True)
    assert answer.status_code == 200 and 'Who &lt;b&gt;left&lt;/b&gt; this burning?' in text and '<b>left' not in text
    assert f'id="story-script-{KEY}"' in text and 'story-script-part1_scene2' not in text
    number, origin, written, _, now = current(scripted)
    assert (number, origin) == (2, 'person') and written['elements'][3]['yours'] and written['elements'][3]['mode'] == 'voice_over'
    # The old page's copy can't overwrite it, and what was typed is kept.
    late = web.post(base, data={**sent, 'text': 'Typed later'}, headers=headers(scripted))
    assert 'This changed while you were editing' in late.get_data(as_text=True) and 'Typed later' in late.get_data(as_text=True) and current(scripted)[4] == now
    # More edits in one sitting share the version.
    for data in ({'action': 'add', 'part': '2', 'kind': 'pause', 'seconds': '2'},
                 {'action': 'down', 'part': '2', 'kind': 'pause'}, {'action': 'delete', 'part': '3', 'kind': 'pause'},
                 {'action': 'scene', 'part': 'scene', 'place': 'Stairs', 'inside': 'interior', 'time': 'dawn', 'set': 'Steps.',
                  'light_direction': 'top', 'light_source': 'natural', 'light_quality': 'soft', 'props': 'a bell\na rope', 'wears': 'Bea: a red coat'}):
        assert web.post(base, data={**data, 'seen': current(scripted)[4]}, headers=headers(scripted)).status_code == 200
    number, _, written, _, now = current(scripted)
    assert number == 2 and len(written['elements']) == 24 and written['heading']['place'] == 'Stairs'
    assert written['props'] == ['a bell', 'a rope'] and written['wears'] == [{'name': 'Bea', 'clothes': 'a red coat'}]
    # Neither a redraft nor asking for the scene touches it, until the person sets it aside.
    draft_season(client, scripted, 'again:1', Crew())
    assert current(scripted)[4] == now
    with pytest.raises(store.Invalid):
        drafting.submit(client, scripted, f'beat:{KEY}')
    assert web.post(base, data={'action': 'aside', 'seen': now}, headers=headers(scripted)).status_code == 200
    assert current(scripted) is None
    back = web.post(f'/story-builder/{scripted}/drafts/{KEY}', data={'version': 3, 'number': 2}, headers=headers(scripted))
    assert back.status_code == 200 and current(scripted)[1:3] == ('person', written)


def test_actions_are_edited_with_who_is_in_them(scripted, client, web):  # noqa: F811
    draft_season(client, scripted, f'beat:{KEY}', Crew())
    base = f'/story-builder/{scripted}/scripts/{KEY}'
    web.post(base, headers=headers(scripted), data={
        'action': 'save', 'part': '0', 'kind': 'action', 'seen': current(scripted)[4], 'see': 'Two people wait.', 'framing': 'wide_shot',
        'seconds': '4', 'who_0': 'Bea', 'pose_0': 'sitting', 'doing_0': 'waiting', 'gone_0': '1', 'who_1': 'The%20Bell', 'pose_1': 'leaning',
        'doing_1': 'ringing', 'gag': '1'})
    row = current(scripted)[2]['elements'][0]
    assert row['who'] == [{'name': 'The Bell', 'doing': 'ringing', 'pose': 'leaning'}] and row['gag'] and row['covers'] == [1]
    empty = web.post(base, headers=headers(scripted), data={'action': 'save', 'part': '0', 'kind': 'action', 'see': ' ', 'seen': current(scripted)[4]})
    assert 'can’t be empty' in empty.get_data(as_text=True)
    for part in ('99', '-1', 'x', '²'):
        assert web.get(f'{base}/edit?part={part}&seen={current(scripted)[4]}', headers=HTMX).status_code == 404


def test_a_scene_can_be_written_without_the_ai(scripted, web):  # noqa: F811
    base = f'/story-builder/{scripted}/scripts/{KEY}'
    assert 'No script yet.' in page(web, scripted).get_data(as_text=True)
    assert web.get(f'{base}/edit?part=scene&seen=', headers=HTMX).status_code == 200
    web.post(base, data={'action': 'scene', 'part': 'scene', 'seen': '', 'place': 'Pier', 'inside': 'exterior', 'time': 'dawn'}, headers=headers(scripted))
    web.post(base, data={'action': 'add', 'part': '0', 'kind': 'action', 'seen': current(scripted)[4], 'see': 'A boat.', 'seconds': '3'},
             headers=headers(scripted))
    assert current(scripted)[1] == 'person' and 'EXT. Pier, dawn' in current(scripted)[3]
    body = page(web, scripted)
    assert body.status_code == 200 and 'A boat.' in body.get_data(as_text=True)


def test_older_prose_stays_readable_and_is_never_a_script(scripted, client, web):  # noqa: F811
    with store.changing(scripted) as story:
        drafting._add(store.find_item(story, f'beat:{KEY}'), 'OLD PROSE', 'ai', [])
    for body in (page(web, scripted), web.get(f'/story-builder/{scripted}/')):
        assert 'OLD PROSE' in body.get_data(as_text=True)
    with store.reading(scripted) as story:
        assert writing.texts(story) == {} and not drafting.chapter_state(story, 1).done
    with store.changing(scripted) as story, pytest.raises(store.Invalid):
        drafting.bring_back(story, KEY, 1, 1)
    with store.changing(scripted) as story, pytest.raises(store.Invalid):
        drafting.save(story, KEY, 'New prose', 1)
    draft_season(client, scripted, 'chapter:1', Crew())
    assert current(scripted)[0] == 2
    versions = web.get(f'/story-builder/{scripted}/drafts/{KEY}', headers=headers(scripted)).get_data(as_text=True)
    assert 'Version 1, prose, by the AI' in versions and 'OLD PROSE' in versions


def test_buttons_name_the_script_and_wait_for_a_new_enough_worker(scripted, client, web):  # noqa: F811
    body = web.get(f'/story-builder/{scripted}/').get_data(as_text=True)
    assert 'Next: write the script of episode 1' in body and 'Write this episode’s script' in body and 'Draft this' not in body
    client.values[jobs.VERSION_KEY] = 'one:3'
    body = web.get(f'/story-builder/{scripted}/').get_data(as_text=True)
    assert 'can’t write scripts until video_worker is restarted' in body
    with pytest.raises(jobs.NotReady):
        drafting.submit(client, scripted, 'chapter:1', agreed=True)
    with store.reading(scripted) as story:
        assert jobs.ai_help(client).within(catalog.of(story)).ready  # Suggestions still work.


def test_the_estimate_counts_the_correction(scripted, client, web):  # noqa: F811
    store.set_provider('hosted')
    worker.announce(client, settings(), 'worker-1')
    with store.reading(scripted) as story:
        found = estimate.of(story, 'chapter:1', jobs.ai_help(client))
        sizes = list(estimate._sizes(story, catalog.of(story), drafting.work(story, 'chapter:1'), {}))
    assert [kind for kind, _, _ in sizes].count('script') == 4 and found.passages == 2
    assert found.usual < found.most
    body = web.get(f'/story-builder/{scripted}/drafts/estimate?scope=chapter:1', headers=HTMX).get_data(as_text=True)
    assert 'one correction for each scene' in body and 'Start writing' in body


def test_a_script_page_is_kept_up_to_date_over_the_socket(scripted, client):  # noqa: F811
    from flask import Flask
    from simple_websocket import ConnectionClosed
    sent = []

    class Socket:
        def receive(self, timeout=None):
            if sent:
                raise ConnectionClosed()
        def send(self, text): sent.append(json.loads(text))

    class PubSub:
        def subscribe(self, *_): pass
        def close(self): pass
    client.pubsub = PubSub
    with Flask('x').test_request_context('/story-builder-ws?script=1'):
        live.stream(Socket(), client, scripted)
    with store.reading(scripted) as story:
        assert {part['id'] for part in sent[0]['items']} <= set(render.script_fragments(story, jobs.ai_help(client), 1))
        with pytest.raises(store.NotFound):
            render.script_fragments(story, jobs.ai_help(client), 9)


def test_a_story_written_as_prose_has_no_script_page(library, web):  # noqa: F811
    story_id = store.create('Notes', 'Test Prose')
    assert page(web, story_id).status_code == 404
    with store.reading(story_id) as story:
        assert catalog.of(story).script is None
    assert steps.SCRIPT_KINDS['rule'] and reply({})


# From a script to the book's timeline

def test_long_lines_split_where_a_speaker_breathes_and_keep_every_word():
    from story_builder.script_import import LONGEST, phrases_of

    text = ('Mr. Marsh kept the light for forty years, and he never missed a night. “Not one!” he would say; '
            'then he would count the matches again, slowly, as if they were his children, and put the box away.')
    parts = phrases_of(text)
    assert ' '.join(parts) == text and len(parts) > 2
    assert all(3 <= len(part.split()) <= LONGEST for part in parts)
    assert not any(part.endswith('Mr.') for part in parts)
    assert phrases_of('Who left this burning?') == ['Who left this burning?']
    unbroken = words(30)
    assert phrases_of(unbroken) == [unbroken]  # No natural place, so it isn't cut in the middle of a thought.


def staged(*elements):
    from types import SimpleNamespace

    written = {'heading': {'place': 'Lamp room', 'inside': 'interior', 'time': 'night'}, 'set': 'Round white walls.',
               'light': {'direction': 'side', 'source': 'candlelight', 'quality': 'dim'}, 'props': [], 'wears': [],
               'elements': [script.element(row) for row in elements]}
    return [(SimpleNamespace(key=KEY), None, SimpleNamespace(script=written))]


def test_pauses_stay_with_their_picture_and_ordinary_pauses_do_not_move():
    from artifact_editor.chapter.timeline import image_timings
    from story_builder.script_import import timeline

    look = {'kind': 'action', 'framing': 'medium_shot', 'who': []}
    line = {'kind': 'line', 'speaker': 'Bea', 'mode': 'on_screen', 'delivery': '', 'text': 'Who lit it?'}
    tree = timeline(staged({**look, 'see': 'The lamp.', 'seconds': 2}, line, {**look, 'see': 'The stairs.', 'seconds': 4},
                           {'kind': 'sound', 'see': 'A step.'}, line, {'kind': 'pause', 'seconds': 1}), {'Bea': 'Bea'}, 24)
    for phrase in tree.find_all('phrase'):
        phrase.attrs.update(duration='1', frames='24')
    assert [int(shot['duration']) for shot in image_timings(tree).values()] == [3, 6]
    for pause in tree.find_all('silence'):
        del pause['script_pause']
    assert [int(shot['duration']) for shot in image_timings(tree).values()] == [7, 2]


def test_the_scripts_short_name_is_used_until_the_full_one_is_said():
    from bs4 import BeautifulSoup
    from artifact_editor.images.script_shots import plain
    from story_builder.script_import import short_names, timeline

    line = {'kind': 'line', 'speaker': 'Bea', 'mode': 'on_screen', 'delivery': '', 'text': 'Who lit it?'}
    secret, speakers, shown = staged(line), {'Bea': 'Bea_Anna_Marsh', 'Bea Marsh': 'Bea_Anna_Marsh'}, {'Bea_Anna_Marsh': 'Bea Anna Marsh'}
    names = short_names(secret, speakers, shown)
    assert names == {'Bea Anna Marsh': 'Bea', 'Bea_Anna_Marsh': 'Bea'}
    assert short_names(staged({**line, 'text': 'Or my name isn’t Bea Anna Marsh!'}), speakers, shown) == {}
    image = timeline(secret, speakers, 24, names).image
    assert plain(image, 'Bea Anna Marsh’s lamp. Bea_Anna_Marsh waits.') == 'Bea’s lamp. Bea waits.'
    ordinary = BeautifulSoup('<chapter><scene/><image index="0"/></chapter>', 'xml').image
    assert plain(ordinary, 'Bea Anna Marsh waits.') == 'Bea Anna Marsh waits.'


def test_voice_over_and_speech_by_one_person_are_told_apart():
    from artifact_editor.images.extensions import segment_animation_prompt
    from artifact_editor.images.h3_reference import cast_and_speakers
    from artifact_editor.images.script_shots import voice_note
    from story_builder.script_import import timeline

    def event(number, **marks):
        return {'kind': 'phrase', 'speaker': 'Bea', 'phrase': str(number), 'start': number, 'duration': 1, 'text': 'Words', **marks}
    plan = {'images': [{'kind': 'characters', 'tag': 'Bea', 'name': 'Bea', 'label': '<Picture 2>'}]}
    found = cast_and_speakers({**plan, 'events': [event(0, script_mode='on_screen'), event(1, script_mode='voice_over'),
                                                  event(2, script_mode='aside')]})
    assert [cue['delivery'] for cue in found['speech_cues']] == ['on_screen_dialogue', 'off_screen_voice', 'on_screen_dialogue']
    assert [(voice['speaker_id'], voice['speaker'], voice['picture']) for voice in found['speaker_bindings']] == [
        ('S1', 'Bea', '<Picture 2>'), ('S2', 'Bea', None)]
    ordinary = cast_and_speakers({**plan, 'events': [event(0), event(1)]})
    assert len(ordinary['speaker_bindings']) == 1 and all('delivery' not in cue for cue in ordinary['speech_cues'])

    said = {'kind': 'line', 'speaker': 'Bea', 'delivery': ''}
    tree = timeline(staged({'kind': 'action', 'see': 'The lamp.', 'framing': 'medium_shot', 'seconds': 0, 'who': []},
                           {**said, 'mode': 'voice_over', 'text': 'Forty years of this.'},
                           {**said, 'mode': 'on_screen', 'text': 'Who lit it?'}), {'Bea': 'Bea'}, 24)
    tree.image['sequence_seed'] = '1'
    prompt = segment_animation_prompt(tree.image, 'Hold.')
    spoken, heard = prompt.split('VOICE-OVER AND OFF-SCREEN LINES')
    assert 'Who lit it?' in spoken and 'Forty years' not in spoken
    assert 'Forty years' in heard and 'lips naturally closed' in heard
    for phrase in tree.find_all('phrase'):
        del phrase['script_mode']
    assert voice_note(tree.image) == ''


def test_assigning_characters_leaves_a_scripts_speakers_alone():
    from types import SimpleNamespace
    from bs4 import BeautifulSoup
    from artifact_editor.characters.speaker_assignment import assign_speakers

    def chapter(marks):
        tree = BeautifulSoup(f'<chapter><paragraph><phrase index="0" speaker="Bea" speaker_source="manual"{marks}>I was here, she said.</phrase>'
                             '</paragraph></chapter>', 'xml')
        return tree, SimpleNamespace(get_xml=lambda: tree, save_phrases=lambda phrases=None: None)
    asked = []

    def model(prompt, **kwargs):
        asked.append(prompt)
        return {'assignments': []}
    records = {'Bea': {'tag': 'Bea', 'name': 'Bea'}, 'Tom': {'tag': 'Tom', 'name': 'Tom'}}
    tree, written = chapter(' script_mode="on_screen"')
    assert assign_speakers(written, records, model, lambda phrase: '/nowhere', str, reassign_all=True) == 0
    assert tree.phrase['speaker'] == 'Bea' and tree.phrase['speaker_source'] == 'manual' and not asked


def test_a_script_is_shown_before_it_goes_in_the_book(scripted, client, web, monkeypatch):  # noqa: F811
    from artifact_editor.characters import characters
    from story_builder import books, replace

    monkeypatch.setenv('CHAPTER_STORAGE', 'postgres')
    draft_season(client, scripted, 'chapter:1', Crew())
    base = f'/story-builder/{scripted}/chapters/1/book'
    assert f'hx-get="{base}"' in page(web, scripted).get_data(as_text=True)
    shown = web.get(base, headers=headers(scripted)).get_data(as_text=True)
    assert 'Bea: already in the book' in shown and 'INT. Lamp room, night' in shown
    assert 'Bea lifts lamp 0 to the window.' in shown and 'Pause, 4.0 s' in shown
    with store.reading(scripted) as story:
        link = books.find_book(story.id, story.book_author, story.book_title)
        state = drafting.chapter_state(story, 1)
        assert state.in_book == 'no'
    chapter = replace._chapter(link, 1)
    with monkeypatch.context() as patch:
        patch.setattr(characters, 'get_book_catalog', lambda chapter: {})
        patch.setattr(characters, 'create_book_character', lambda *_: pytest.fail('Looking must add nobody'))
        voices = script_import.preview(chapter, state.passages, 150)['voices']
    assert [voice['name'] for voice in voices if voice['new']] == ['Bea']

    revision = re.search(r'name="draft_revision" value="(\w+)"', shown)[1]
    stale = web.post(base, headers=headers(scripted), data={'draft_revision': 'older'}).get_data(as_text=True)
    assert 'The script changed after you opened this' in stale
    with store.reading(scripted) as story:
        assert drafting.chapter_state(story, 1).in_book == 'no'
    web.post(base, headers=headers(scripted), data={'draft_revision': revision})
    assert 'The book has this version of the script.' in page(web, scripted).get_data(as_text=True)


def test_an_older_conversion_is_put_right_and_keeps_its_recordings(scripted, client, web, monkeypatch):  # noqa: F811
    import const
    from artifact_editor import config
    from artifact_editor.chapter.timeline import image_timings
    from story_builder import books, replace

    monkeypatch.setenv('CHAPTER_STORAGE', 'postgres')
    draft_season(client, scripted, 'chapter:1', Crew())
    base = f'/story-builder/{scripted}'
    web.post(f'{base}/chapters/1/book', headers=headers(scripted))
    with store.reading(scripted) as story:
        link = books.find_book(story.id, story.book_author, story.book_title)
    chapter = replace._chapter(link, 1)
    tree, directory = chapter.get_xml(), Path(const.LIBRARY_DIR)
    good = [int(shot['frames']) for shot in image_timings(tree).values()]

    # As the first converter left it, after recording, “Assign Characters”, and prompts.
    for tag in tree.find_all(['scene', 'phrase', 'silence']):
        for mark in ('script_names', 'script_speaker', 'script_pause'):
            tag.attrs.pop(mark, None)
    for phrase in tree.find_all('phrase'):
        phrase.attrs.update(src=f"ph_{phrase['index']}_x.wav", duration='1', frames='24')
        path = directory / chapter.get_paragraph_dir(int(phrase.find_parent('paragraph')['index'])) / phrase['src']
        path.write_bytes(b'voice')
    wrong, picked = tree.find_all('phrase')[1:3]
    wrong.attrs.update(speaker='Narrator', speaker_source='llm')
    picked.attrs.update(speaker='Narrator', speaker_source='manual')
    added = tree.new_tag('silence', attrs={'index': '900', 'duration': '3.300', 'frames': '79'})
    tree.find_all('phrase')[-1].insert_after(added)
    for image in tree.find_all('image'):
        image.attrs.update(src='still.png', prompt='A lamp.', animation_prompt='Hold.', focus_character='Narrator')
        del image['script_see']
        image.attrs.pop('script_gag', None)
    changed = tree.image  # What a review for books made of a shot, and a picture it put between two others.
    said = changed['description']
    changed['description'] = 'Nothing moves in the lamp room.'
    tree.find_all('phrase')[2].insert_before(tree.new_tag('image', attrs={'index': '700', 'description': 'A petrol station.', 'src': 'x.png'}))
    chapter.save_timeline()
    loop = directory / chapter.chapterdir / 'english' / 'six-shooter.json'
    loop.write_text('{"status": "paused", "rounds": 20, "completed": ["import"]}')
    own = config.get_config(chapter.chapterdir)
    del own['story_script_layout']
    config.save_config(chapter.chapterdir, own)

    assert 'See what putting it right changes' in page(web, scripted).get_data(as_text=True)
    shown = web.get(f'{base}/chapters/1/repair', headers=headers(scripted)).get_data(as_text=True)
    count = len(tree.find_all('phrase'))
    assert '1 line gets its script speaker back' in shown and f'{count - 1} recordings' in shown
    assert '1 speaker you chose by hand stays' in shown and 'The paused Score run is closed' in shown
    done = web.post(f'{base}/chapters/1/repair', headers=headers(scripted), data={
        name: re.search(rf'name="{name}" value="(\w+)"', shown)[1] for name in ('seen', 'draft_revision')}).get_data(as_text=True)
    assert 'The timeline now follows the script' in done

    fixed = replace._chapter(link, 1)
    after, folder = fixed.get_xml(), directory / fixed.get_paragraph_dir(0)
    phrases = after.find_all('phrase')
    assert [phrase.get_text() for phrase in phrases] == [phrase.get_text() for phrase in tree.find_all('phrase')]
    assert phrases[1]['speaker'] == 'Bea' and not phrases[1].get('src') and phrases[2]['speaker'] == 'Narrator'
    assert not (folder / 'ph_1_x.wav').exists() and (folder / 'ph_2_x.wav').read_bytes() == b'voice'
    assert sum(bool(phrase.get('src')) for phrase in phrases) == count - 1
    images = after.find_all('image')
    assert images[0]['description'] == images[0]['script_see'] == said and not images[0].get('src')
    assert not after.find('image', index='700') and not after.find('image', description='A petrol station.')
    assert all(image['src'] == 'still.png' for image in images[1:] if image.get('script_see'))
    assert not any(image.get('animation_prompt') or image.get('focus_character') for image in images)
    assert not loop.exists()
    assert not after.find('silence', duration='3.300').get('script_pause')
    assert all(pause.get('script_pause') for pause in after.find_all('silence') if pause['duration'] != '3.300')
    assert not good or 'See what putting it right changes' not in page(web, scripted).get_data(as_text=True)
    with store.changing(scripted) as story:
        store.chapter(story, 1).checked_text_hash = 'older'  # Converting the same words again needs no new check.
        assert replace.ready(story, 1).check == 'needed'
    again = web.get(f'{base}/chapters/1/replace', headers=headers(scripted)).get_data(as_text=True)
    assert 'Replace it with this draft' in again and 'It becomes 24 pictures and' in again
    copy = re.search(r'chapter-backups/([\w-]+)', done)[1]
    with store.changing(scripted) as story:
        replace.restore(story, 1, copy)
    assert replace._chapter(link, 1).get_xml().find_all('phrase')[1]['speaker'] == 'Narrator'
    assert (folder / 'ph_1_x.wav').read_bytes() == b'voice'


def test_saving_a_script_unchanged_in_the_books_editor_is_not_an_edit(scripted, client, web, monkeypatch):  # noqa: F811
    from artifact_editor.book import pages
    from story_builder import books, replace

    monkeypatch.setenv('CHAPTER_STORAGE', 'postgres')
    draft_season(client, scripted, 'chapter:1', Crew())
    web.post(f'/story-builder/{scripted}/chapters/1/book', headers=headers(scripted))
    with store.reading(scripted) as story:
        chapter = replace._chapter(books.find_book(story.id, story.book_author, story.book_title), 1)
    section, = pages.load_sections(chapter)
    saved = {**section, 'template': '', 'ops': [{'insert': section['ops'][0]['insert'] + '\n'}]}
    monkeypatch.setattr(pages, 'load_sections', lambda chapter: [saved])
    assert not books.sections_edited(chapter)
    saved['ops'].insert(0, {'insert': 'Bold', 'attributes': {'bold': True}})
    assert books.sections_edited(chapter)


def test_words_added_where_a_long_line_was_split_still_update_in_place():
    from story_builder.phrase_sync import _edits
    from story_builder.script_import import timeline

    first, second = 'I counted every lamp twice before the storm came in.', 'Then I counted them again because nobody believed me.'
    line = {'kind': 'line', 'speaker': 'Bea', 'mode': 'on_screen', 'delivery': '', 'text': f'{first} {second}'}
    phrases = timeline(staged(line), {'Bea': 'Bea'}, 24).find_all('phrase')
    assert [phrase.get_text() for phrase in phrases] == [first, second]
    assert _edits(phrases, f'{first} Truly. {second}')
    del phrases[0]['script_mode']
    assert _edits(phrases, f'{first} Truly. {second}') is None  # Prose is as careful as it was.


def test_an_episodes_script_is_one_plain_button_away(scripted, client, web, monkeypatch):  # noqa: F811
    monkeypatch.setenv('CHAPTER_STORAGE', 'postgres')
    base = f'/story-builder/{scripted}'
    before = web.get(f'{base}/').get_data(as_text=True)
    assert 'Open script' not in before and f'<a href="{base}/scripts/1">Write it yourself</a>' in before
    draft_season(client, scripted, 'chapter:1', Crew())
    web.post(f'{base}/chapters/1/book', headers=headers(scripted))
    season = web.get(f'{base}/').get_data(as_text=True)
    button = rf'<wa-button [^>]*href="{base}/scripts/1"[^>]*><wa-icon[^>]*></wa-icon>Open script'
    assert len(re.findall(button + '</wa-button>', season)) == 2  # On the Episodes and Script tabs.
    assert len(re.findall(button + ' of episode 1</wa-button>', season)) == 1  # Beside every tab.
    assert 'The AI writes a new script.' in season and season.count('Put all of it in again') == 2
    shown = page(web, scripted).get_data(as_text=True)
    assert 'Back to the season' in shown and f'<a href="{base}/scripts/2">Script of episode 2</a>' in shown


# The same editor on the chapter page's Script tab

def in_the_book(web, client, story_id, monkeypatch):  # noqa: F811
    """Episode 1 written, and put in its book."""
    from story_builder import books, replace
    monkeypatch.setenv('CHAPTER_STORAGE', 'postgres')
    draft_season(client, story_id, 'chapter:1', Crew())
    assert web.post(f'/story-builder/{story_id}/chapters/1/book', headers=headers(story_id)).status_code == 200
    with store.reading(story_id) as story:
        link = books.find_book(story.id, story.book_author, story.book_title)
    return replace._chapter(link, 1)


def on_chapter(chapter):
    """What htmx sends from the Script tab: the chapter's own address, and the script's number."""
    return {**HTMX, 'HX-Current-URL': f'http://localhost/library/{chapter.author.name}/{chapter.title}/1/english/', 'X-Story-Script': '1'}


def test_the_chapter_page_saves_through_the_script_page(scripted, client, web, monkeypatch):  # noqa: F811
    chapter = in_the_book(web, client, scripted, monkeypatch)
    base, before = f'/story-builder/{scripted}', str(chapter.get_xml())
    number = next(at for at, row in enumerate(current(scripted)[2]['elements']) if row['kind'] == 'line')
    line = current(scripted)[2]['elements'][number]
    saved = web.post(f'{base}/scripts/{KEY}', headers=on_chapter(chapter), data={
        'action': 'save', 'part': number, 'kind': 'line', 'seen': current(scripted)[4], 'speaker': line['speaker'], 'mode': line['mode'],
        'delivery': line['delivery'], 'text': line['text'].replace('counted', 'checked', 1)})
    text = saved.get_data(as_text=True)
    # The script's own parts come back, with the question about the book, which nothing has touched yet.
    assert f'id="story-script-{KEY}"' in text and 'id="story-script-head"' in text and 'Update phrases in episode 1?' in text
    assert 'HX-Trigger' not in saved.headers and str(chapter.get_xml()) == before
    answer = web.post(f'{base}/chapters/1/replace', headers=on_chapter(chapter), data={
        **dict(re.findall(r'name="(seen|draft_revision)" value="(\w+)"', text)), 'updating': '1', 'scope': 'phrases'})
    assert answer.headers['HX-Trigger'] == 'story-book-changed' and 'Reload this page' in answer.get_data(as_text=True)


def test_the_chapter_page_gets_its_own_script_and_no_other(scripted, client, web, monkeypatch):  # noqa: F811
    from types import SimpleNamespace
    from story_builder import embed
    chapter = in_the_book(web, client, scripted, monkeypatch)
    view = embed.script_view(chapter)
    assert (view['number'], str(view['story_id'])) == (1, str(scripted)) and f'story-script-{KEY}' in view['scenes']
    assert set(view['scenes']) < set(view['parts']) and all(view['parts'][name] in page(web, scripted).get_data(as_text=True)
                                                            for name in view['scenes'])

    def like(**changes):
        return SimpleNamespace(**{'config': chapter.config, 'author': chapter.author, 'title': chapter.title, 'number': 1,
                                  'language': 'english', 'get_xml': chapter.get_xml, **changes})
    assert embed.script_view(like(config={'story_id': str(scripted)})) is None and embed.script_view(like(language='french')) is None
    for moved in ({'number': 2}, {'title': 'A copy'}):
        with pytest.raises(embed.Unavailable, match='isn’t this chapter'):
            embed.script_view(like(**moved))
    with pytest.raises(embed.Unavailable, match='no longer in StoryBuilder'):
        embed.script_view(like(config={**chapter.config, 'story_id': '00000000-0000-0000-0000-000000000000'}))


def test_the_script_tab_replaces_text_only_in_video_mode(scripted, client, web, monkeypatch):  # noqa: F811
    from artifact_editor.app import create_app
    chapter = in_the_book(web, client, scripted, monkeypatch)
    pages = create_app().test_client()

    def shown(**changes):
        path = Path(chapter.config_filename) if hasattr(chapter, 'config_filename') else None
        own = path or next(Path(__import__('const').LIBRARY_DIR).glob('*/*/chapter/0001/config.json'))
        own.write_text(json.dumps({**json.loads(own.read_text()), **changes}))
        answer = pages.get(f'/library/{chapter.author.name}/{chapter.title}/1/english/')
        assert answer.status_code == 200
        return answer.get_data(as_text=True)
    body = shown()
    assert '<wa-tab panel="text">Script</wa-tab>' in body and 'data-column-label="Script"' in body and 'Collapse Script column' in body
    assert body.count('id="story-builder"') == body.count('id="story-editor"') == 1 and 'story-line story-speech' in body
    assert '<div id="chapter-sections" class="wa-stack" hidden>' in body and 'id="reflow_btn"' not in body
    # Prose, whatever its mode, keeps the text editor.
    prose = shown(story_script=False)
    assert '<wa-tab panel="text">Text</wa-tab>' in prose and 'Script' not in re.sub(r'(?s)<script.*?</script>', '', prose)
    assert 'story-builder' not in prose and '<div id="chapter-sections" class="wa-stack"></div>' in prose and 'id="reflow_btn"' in prose
