"""Phrase drops move image boundaries, never source phrases or audio."""
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

from bs4 import BeautifulSoup
import pytest

from artifact_editor.images.phrase_assignment import assign_phrase

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('assignment_timeline', ROOT / 'src/artifact_editor/chapter/timeline.py')
timeline = importlib.util.module_from_spec(spec)
spec.loader.exec_module(timeline)


@pytest.fixture
def chapter(monkeypatch):
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.timeline', timeline)
    soup = BeautifulSoup('''<chapter><paragraph index="0">
      <image index="42" sequence_seed="123" src="img_42_base.png" animated_src="img_42_base.mp4"/>
      <phrase index="133" speaker="Narrator" frames="30" duration="3" src="a.wav">First.</phrase>
      <phrase index="134" speaker="Narrator" frames="10" duration="1" src="b.wav">Second.</phrase>
      <phrase index="135" speaker="Narrator" frames="20" duration="2" src="c.wav">She asks.</phrase>
      </paragraph><paragraph index="1">
      <image index="43" sequence_parent="42" src="img_43_base.png" animated_src="img_43_base.mp4"/>
      <phrase index="136" speaker="Mombi" frames="10" duration="1" src="d.wav">Question.</phrase>
      <phrase index="137" speaker="Jack" frames="20" duration="2" src="e.wav">Answer.</phrase>
      <image index="44"/>
      <phrase index="138" speaker="Jack" frames="10" duration="1" src="f.wav">More.</phrase>
      <phrase index="139" speaker="Narrator" frames="10" duration="1" src="g.wav">Last.</phrase>
      <image index="45"/><phrase index="140" frames="10" duration="1">End.</phrase>
      </paragraph></chapter>''', 'xml')
    timeline.update_image_frames(soup)
    return SimpleNamespace(get_xml=lambda: soup, save_timeline=Mock(),
        get_paragraph_dir=lambda index: f'p{index}')


def phrases(chapter):
    return [str(tag) for tag in chapter.get_xml().find_all('phrase')]


def test_drop_preceding_phrase_starts_extension_earlier_without_moving_audio(chapter, tmp_path):
    before = phrases(chapter)
    assert assign_phrase(chapter, 135, 43, tmp_path)
    soup = chapter.get_xml()
    assert phrases(chapter) == before
    assert soup.find('phrase', index='135').find_previous('image')['index'] == '43'
    assert soup.find('image', index='43').find_parent('paragraph')['index'] == '0'
    assert soup.find('phrase', index='136').find_parent('paragraph')['index'] == '1'
    assert soup.find('image', index='42')['frames'] == '40'
    assert soup.find('image', index='43')['frames'] == '50'
    assert soup.find('image', index='42').get('animation_invalidated_ns')
    assert 'animated_src' not in soup.find('image', index='43').attrs
    chapter.save_timeline.assert_called_once()


def test_shared_boundary_includes_intervening_phrases(chapter, tmp_path):
    before = phrases(chapter)
    assign_phrase(chapter, 134, 43, tmp_path)
    soup = chapter.get_xml()
    assert phrases(chapter) == before
    assert [soup.find('phrase', index=index).find_previous('image')['index'] for index in ('134', '135', '136')] == ['43'] * 3
    assert soup.find('image', index='42')['frames'] == '30'


def test_drop_following_phrase_extends_range_through_that_phrase(chapter, tmp_path):
    before = phrases(chapter)
    assign_phrase(chapter, 138, 43, tmp_path)
    soup = chapter.get_xml()
    assert phrases(chapter) == before
    assert soup.find('phrase', index='138').find_previous('image')['index'] == '43'
    assert soup.find('phrase', index='139').find_previous('image')['index'] == '44'
    assert soup.find('image', index='43')['frames'] == '40'
    assert soup.find('image', index='44')['frames'] == '10'


def test_same_segment_drop_is_noop(chapter):
    before = str(chapter.get_xml())
    assert not assign_phrase(chapter, 136, 43)
    assert str(chapter.get_xml()) == before
    chapter.save_timeline.assert_not_called()


@pytest.mark.parametrize('phrase_index, message', [(133, 'at least one'), (139, 'at least one'), (140, 'adjacent'), (999, 'no longer exists')])
def test_rejected_drops_leave_timeline_unchanged(chapter, phrase_index, message):
    before = str(chapter.get_xml())
    with pytest.raises(ValueError, match=message):
        assign_phrase(chapter, phrase_index, 43)
    assert str(chapter.get_xml()) == before
    chapter.save_timeline.assert_not_called()


def test_scene_boundaries_cannot_be_crossed(chapter):
    soup = chapter.get_xml()
    soup.find('image', index='43').insert_before(soup.new_tag('scene', index='2'))
    with pytest.raises(ValueError, match='scene boundary'):
        assign_phrase(chapter, 135, 43)
    chapter.save_timeline.assert_not_called()


def test_cross_paragraph_cut_copies_image_assets_but_never_audio(chapter, tmp_path):
    old, new = tmp_path / 'p1', tmp_path / 'p0'
    old.mkdir()
    for name in ('img_43_base.png', 'img_43_variant.png', 'img_43_base.mp4', 'd.wav'):
        (old / name).write_bytes(name.encode())
    assign_phrase(chapter, 135, 43, tmp_path)
    assert (new / 'img_43_base.png').read_bytes() == b'img_43_base.png'
    assert (new / 'img_43_variant.png').is_file()
    assert (new / 'img_43_base.mp4').is_file()
    assert not (new / 'd.wav').exists()
    assert (old / 'd.wav').is_file()


def test_asset_conflict_does_not_move_boundary(chapter, tmp_path):
    old, new = tmp_path / 'p1', tmp_path / 'p0'
    old.mkdir()
    new.mkdir()
    (old / 'img_43_base.png').write_bytes(b'one')
    (new / 'img_43_base.png').write_bytes(b'two')
    before = str(chapter.get_xml())
    with pytest.raises(ValueError, match='assets conflict'):
        assign_phrase(chapter, 135, 43, tmp_path)
    assert str(chapter.get_xml()) == before
    chapter.save_timeline.assert_not_called()


def test_extension_indentation_tracks_the_updated_phrase_range(chapter, tmp_path):
    from flask import Flask, render_template

    app = Flask(__name__, template_folder=str(ROOT / 'src/artifact_editor/chapter/templates'))
    app.jinja_env.globals['url_for'] = lambda *args, **kwargs: '/action'
    chapter.config, chapter.kwargs = {}, {}
    chapter.timeline = lambda: [dict(type='phrase', timing=None,
        phrase=SimpleNamespace(index=tag['index'], phrase_xml=tag, simple_text=lambda tag=tag: tag.get_text()))
        for tag in chapter.get_xml().find_all('phrase')]
    with app.app_context():
        before = BeautifulSoup(render_template('chapter_phrase_list.html', chapter=chapter, speakers=[]), 'html.parser')
        assert not before.select_one('#phrase_135').has_attr('data-sequence-extension')
        assert before.select_one('#phrase_136').has_attr('data-sequence-extension')
        assign_phrase(chapter, 135, 43, tmp_path)
        after = BeautifulSoup(render_template('chapter_phrase_list.html', chapter=chapter, speakers=[]), 'html.parser')
    assert after.select_one('#phrase_135').has_attr('data-sequence-extension')
    assert after.select_one('#phrase_135')['data-image-segment'] == '43'
    assert not after.select_one('#phrase_134').has_attr('data-sequence-extension')
    assert not after.select_one('#phrase_138').has_attr('data-sequence-extension')
    assert after.select_one('#phrase_135 [data-phrase-drag-handle]')['draggable'] == 'true'


def test_silence_is_indented_only_when_owned_by_an_extension(chapter):
    from flask import Flask, render_template

    soup = chapter.get_xml()
    extension_pause = soup.new_tag('silence', attrs={'index': '0', 'duration': '0.5', 'frames': '5'})
    base_pause = soup.new_tag('silence', attrs={'index': '1', 'duration': '0.5', 'frames': '5'})
    soup.find('phrase', index='136').insert_before(extension_pause)
    soup.find('phrase', index='135').insert_before(base_pause)
    chapter.kwargs = {}
    app = Flask(__name__, template_folder=str(ROOT / 'src/artifact_editor/chapter/templates'))
    app.jinja_env.globals['url_for'] = lambda *args, **kwargs: '/action'
    with app.app_context():
        inside = BeautifulSoup(render_template('chapter_timeline_silence.html',
            chapter=chapter, silence=extension_pause, timing=None), 'html.parser')
        outside = BeautifulSoup(render_template('chapter_timeline_silence.html',
            chapter=chapter, silence=base_pause, timing=None), 'html.parser')
    assert inside.select_one('#timeline-silence-0').has_attr('data-sequence-extension')
    assert inside.select_one('#timeline-silence-0')['data-image-segment'] == '43'
    assert not outside.select_one('#timeline-silence-1').has_attr('data-sequence-extension')
