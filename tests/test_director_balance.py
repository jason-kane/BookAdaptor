"""A saved sound cue may require different cuts, but never different audio."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from bs4 import BeautifulSoup

import const
from artifact_editor.chapter import director_balance, director_media, timeline


class Chapter:
    chapterdir = 'case'
    language = 'english'

    def __init__(self, xml):
        self.soup = BeautifulSoup(f'<chapter><paragraph index="0">{xml}</paragraph></chapter>', 'xml')
        self.save_timeline = Mock()
        self.load_xml = Mock()

    def get_xml(self):
        return self.soup

    def images(self):
        return self.soup.find_all('image')

    def get_image(self, index):
        return self.soup.find('image', index=str(index))


@pytest.fixture
def rose(monkeypatch, tmp_path):
    monkeypatch.setattr(const, 'FPS', 25)
    monkeypatch.setattr(const, 'LIBRARY_DIR', str(tmp_path))
    return Chapter('''<scene index="0"/><image index="0" style="paint" animation_prompt="long" src="a.png"/>
        <phrase index="2" frames="76" duration="3.04">One</phrase>
        <phrase index="3" frames="69" duration="2.76">Two</phrase>
        <sound index="0" src="flute.mp3" frames="75" duration="3" clip_duration="205" hold="3" fade="15"/>
        <phrase index="4" frames="125" duration="5">Three</phrase>
        <silence index="2" frames="12" duration="0.48"/>
        </paragraph><paragraph index="1">
        <image index="2" sequence_parent="0" extension_source_image="0" extension_source_frame="displayed_end"/>
        <phrase index="5" frames="137" duration="5.48">More</phrase>
        <scene index="1"/><image index="11"/><phrase index="6" frames="50" duration="2">Other</phrase>''')


def test_preview_keeps_audio_and_reconnects_the_last_displayed_frame(rose):
    original = str(rose.soup)
    preview = director_balance.plan(rose)
    assert str(rose.soup) == original
    assert not rose.save_timeline.called
    assert set(preview['pending']) == {'0', '12', '13', '2'}
    draft = preview['soup']
    audio = ['phrase', 'silence', 'sound']
    assert draft.find_all(audio) == rose.soup.find_all(audio)
    assert [int(i['frames']) for i in draft.find_all('image')] == [76, 144, 137, 137, 50]
    assert [i.get('extension_source_image') for i in draft.find_all('image')] == [None, '0', '12', '13', None]
    assert draft.find('image', index='12')['style'] == 'paint'
    assert all(not t['exceeds_animation_duration'] for t in timeline.image_timings(draft).values())
    rose.soup = draft
    assert director_balance.plan(rose) is None


def test_slide_neighbor_before_adding_a_continuation(rose):
    chapter = Chapter('''<image index="0"/><phrase index="1" frames="120"/>
        <sound index="1" frames="75"/><phrase index="2" frames="50"/>
        <image index="1"/><phrase index="3" frames="120"/>''')
    result = director_balance.plan(chapter)
    images = result['soup'].find_all('image')
    assert [i['index'] for i in images] == ['0', '1']
    assert [i['frames'] for i in images] == ['195', '170']
    assert set(result['pending']) == {'0','1'}


def test_protected_stills_parallel_tails_and_impossible_wait(rose):
    rose.soup.image['do_not_animate'] = '1'
    assert director_balance.plan(rose) is None
    del rose.soup.image['do_not_animate']
    rose.soup.image['source_image'] = 'source.png'
    assert director_balance.plan(rose) is None
    del rose.soup.image['source_image']
    rose.soup.sound['frames'] = '0'
    assert director_balance.plan(rose) is None
    rose.soup.sound['frames'] = '225'
    with pytest.raises(ValueError, match='Shorten its narration delay'):
        director_balance.plan(rose)
    rose.save_timeline.assert_not_called()


def test_rebuild_only_touched_branch_and_reject_stale_preview(rose, tmp_path, monkeypatch):
    from artifact_editor.chapter import media_invalidation, sound_effects
    from artifact_editor.images import animation_source, extensions, jobs
    from artifact_editor.chapter import scenes
    preview = director_balance.plan(rose)
    rose.soup.sound['fade'] = '12'
    with pytest.raises(ValueError, match='chapter changed'):
        director_balance.apply(rose, preview['revision'])
    rose.save_timeline.assert_not_called()
    preview = director_balance.plan(rose)
    saved = tmp_path / 'still.png'
    saved.touch()
    rose.get_image_filename = lambda image: str(saved)
    rose.get_image_style = lambda image: 'paint'
    rose.get_paragraph_dir = lambda index: str(index)
    events = []
    rose.textoviva = SimpleNamespace(generate_missing_animations=lambda regenerate_image_index, **kw:
                                     events.append(('animation', regenerate_image_index)))
    monkeypatch.setattr(jobs, 'generate_timeline_image', lambda chapter, index, force: events.append(('image', index)))
    monkeypatch.setattr(scenes, 'ensure_scene_reference', Mock())
    monkeypatch.setattr(extensions, 'is_stale', lambda *args: False)
    monkeypatch.setattr(animation_source, 'animation_filename', lambda *args: 'video.mp4')
    monkeypatch.setattr(animation_source, 'animation_frame_count', lambda *args: 200)
    monkeypatch.setattr(media_invalidation, 'invalidate_chapter_video', Mock())
    monkeypatch.setattr(sound_effects, 'missing_sounds', lambda *args: [])
    director_media._write(director_media._path(rose), {'pending': {'11': {'image': True}}})
    director_media.rebuild_director_media(rose, balance_revision=preview['revision'])
    assert events == [(kind, i) for i in (0, 12, 13, 2) for kind in ('image', 'animation')]
    assert set(director_media._read(director_media._path(rose))['pending']) == {'11'}
    rose.save_timeline.assert_called_once()
    media_invalidation.invalidate_chapter_video.assert_called_once_with(rose)


def test_dialogue_change_without_sound_is_rebalanced(rose, monkeypatch):
    from artifact_editor.chapter import sound_effects
    rose.soup.sound.decompose()
    before = director_balance.timing(rose)
    rose.soup.phrase['frames'] = '90'
    generate = Mock()
    commit = Mock()
    monkeypatch.setattr(sound_effects, 'generate_missing_sounds', generate)
    monkeypatch.setattr(director_balance, 'apply', commit)
    director_balance.reconcile_timing(rose, before, Mock(), lambda: True)
    generate.assert_called_once()
    assert commit.call_args.kwargs['changed_shots'] == {'0'}
    director_balance.reconcile_timing(rose, director_balance.timing(rose), Mock(), lambda: True)
    commit.assert_called_once()
    generate.assert_called_once()


def test_long_sequence_preview_keeps_audio_and_limits_extensions(monkeypatch):
    from artifact_editor.textoviva import workflow
    from collections import Counter
    monkeypatch.setattr(workflow, 'default_image_workflow', lambda *_: 'still')
    chapter = Chapter('<image index="0"/>' + ''.join(
        f'<image index="{i}" sequence_parent="0" extension_source_image="{i-1}"/>'
        f'<phrase index="{i}" frames="75"/>' for i in range(1, 25)))
    preview = director_balance.split_plan(chapter)
    assert preview['bases'] == ['11', '22']
    assert max(Counter(i.get('sequence_parent') for i in preview['soup'].find_all('image')).values()) == 10
    assert preview['soup'].find_all('phrase') == chapter.soup.find_all('phrase')
    chapter.save_timeline.assert_not_called()
