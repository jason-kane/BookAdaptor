"""Sound imports retain credits; effects share the narration timeline and mix correctly."""
import importlib.util
import json
import subprocess
import sys
import types
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from bs4 import BeautifulSoup

ROOT = Path(__file__).parents[1]


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'src/artifact_editor/chapter' / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


sound = load('artifact_editor.chapter.sound_effects', 'sound_effects.py')
timeline = load('timeline', 'timeline.py')
scenes = load('scenes', 'scenes.py')


def chapter(xml):
    soup = BeautifulSoup(xml, 'xml')
    return SimpleNamespace(get_xml=lambda: soup, save_timeline=Mock(), save_timing=Mock(), chapterdir='chapter')


def wav(path, seconds=1, value=1000):
    with wave.open(str(path), 'wb') as output:
        output.setparams((1, 2, 8000, 0, 'NONE', 'not compressed'))
        output.writeframes(int(value).to_bytes(2, 'little', signed=True) * round(8000 * seconds))


def test_freesound_scrape_prefers_hq_and_retains_description_and_license():
    html = '''<meta property="og:audio:artist" content="Creator"><meta property="og:audio:title" content="Rain">
    <div id="soundDescriptionSection"><p>Rain &amp; wind</p><p>Recorded outside.</p></div>
    <div data-static-file-url="https://cdn.freesound.org/previews/883/883076_123-hq.mp3"></div>
    <a href="https://creativecommons.org/licenses/by/4.0/">Attribution 4.0</a>'''
    info = sound.parse_freesound(html, 'https://freesound.org/people/Creator/sounds/883076/')
    assert info['creator'] == 'Creator'
    assert info['description'] == 'Rain & wind\nRecorded outside.'
    assert info['license'] == 'Attribution 4.0'
    assert info['download_url'].endswith('-hq.mp3')
    with pytest.raises(ValueError, match='license'):
        sound.parse_freesound(html.replace('og:audio:artist', 'missing'), 'source')
    with pytest.raises(ValueError, match='preview'):
        sound.parse_freesound(html.replace('cdn.freesound.org', 'localhost'), 'source')


@pytest.mark.parametrize('url', ['http://freesound.org/people/a/sounds/1/',
    'https://evil.org/people/a/sounds/1/', 'https://freesound.org@localhost/people/a/sounds/1/',
    'https://freesound.org/people/a/sounds/1/?next=http://localhost/'])
def test_invalid_import_urls_do_not_fetch(tmp_path, monkeypatch, url):
    fetch = Mock(side_effect=AssertionError('must not fetch'))
    monkeypatch.setattr(sound, '_fetch', fetch)
    with pytest.raises(ValueError):
        sound.import_freesound(tmp_path, url)
    fetch.assert_not_called()


def test_scene_and_sound_insert_at_phrase_boundary_with_stable_indices():
    ch = chapter('<chapter><paragraph index="0"><image index="0"/><phrase index="4">First</phrase>'
                 '<scene index="8"/><sound index="3"/><phrase index="9">Next</phrase></paragraph></chapter>')
    scene = scenes.add_scene(ch, 4, target_type='phrase', position='above')
    effect = sound.add_sound(ch, 4)
    assert scene['index'] == '9'
    assert scene.find_next_sibling().name == 'phrase'
    assert effect['index'] == '4'
    assert effect.find_previous_sibling()['index'] == '4'
    assert [p['index'] for p in ch.get_xml().find_all('phrase')] == ['4', '9']
    assert effect['frames'] == '0'


def test_blocking_timing_advances_and_parallel_does_not():
    soup = BeautifulSoup('<chapter><image index="0"/><phrase index="0" duration="1" frames="25"/>'
        '<sound index="0" duration="2" frames="50" blocking="1"/>'
        '<sound index="1" duration="0" frames="0" blocking="0"/>'
        '<phrase index="1" duration="1" frames="25"/></chapter>', 'xml')
    timeline.update_image_frames(soup)
    assert soup.image['frames'] == '100'
    assert timeline.phrase_timings(soup)['1']['start'] == 3
    assert timeline.image_timings(soup)['0']['frames'] == 100


def test_import_download_is_cached_with_metadata(tmp_path, monkeypatch):
    fixture = tmp_path / 'source.wav'
    wav(fixture)
    info = dict(title='Tone', creator='Creator', description='Test', license='CC0',
                license_url='https://creativecommons.org/publicdomain/zero/1.0/',
                download_url='https://cdn.freesound.org/previews/1/1_1-hq.mp3', source_url='source')
    monkeypatch.setattr(sound, 'parse_freesound', lambda *args: info)
    fetch = Mock(side_effect=[b'html', fixture.read_bytes()])
    monkeypatch.setattr(sound, '_fetch', fetch)
    url = 'https://freesound.org/people/Creator/sounds/1/'
    filename = sound.import_freesound(tmp_path, url)
    assert sound.metadata(tmp_path, filename)['creator'] == 'Creator'
    assert sound.import_freesound(tmp_path, url) == filename
    assert fetch.call_count == 2
    with pytest.raises(ValueError):
        sound.sound_path(tmp_path, '../outside.wav')


def test_trim_configuration_is_atomic_and_frame_aligned(tmp_path, monkeypatch):
    wav(tmp_path / 'tone.wav', 2)
    ch = chapter('<chapter><paragraph><image index="0"/><sound index="0"/></paragraph></chapter>')
    effect = ch.get_xml().sound
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.timeline', timeline)
    monkeypatch.setattr(sound, 'invalidate_sound_outputs', Mock())
    sound.configure_sound(ch, effect, tmp_path, 'tone.wav', .2, .8, True, 25)
    assert effect['frames'] == '15'
    assert effect['duration'] == '0.6'
    assert ch.get_xml().image['frames'] == '15'
    before = str(effect)
    for start, stop in [(1, .5), (-1, 1), (0, 3), ('nan', 1), (0, 'inf')]:
        with pytest.raises(ValueError):
            sound.configure_sound(ch, effect, tmp_path, 'tone.wav', start, stop, False, 25)
        assert str(effect) == before
    sound.configure_sound(ch, effect, tmp_path, 'tone.wav', .2, .8, False, 25)
    assert effect['duration'] == '0' and effect['frames'] == '0'
    assert effect['clip_duration'] == '0.6'


def test_real_audio_mix_trim_offset_overlap_and_chapter_end(tmp_path, monkeypatch):
    # Narration: one second silence then one second at level 1000.
    wav(tmp_path / 'first.wav', 1, 0)
    wav(tmp_path / 'second.wav', 1, 1000)
    wav(tmp_path / 'effect.wav', 2, 2000)
    def assemble(tracks, outfile):
        with wave.open(str(outfile), 'wb') as output:
            output.setparams((1, 2, 8000, 0, 'NONE', 'not compressed'))
            for track in tracks:
                with wave.open(str(track), 'rb') as source:
                    output.writeframes(source.readframes(source.getnframes()))
    monkeypatch.setitem(sys.modules, 'artifact_editor.phrases.phrases', SimpleNamespace(assemble=assemble))
    ch = chapter('<chapter><phrase duration="1"/><sound index="0" src="effect.wav" start="0.5" stop="2" '
                 'clip_duration="1.5" duration="0"/><phrase duration="1"/></chapter>')
    tracks = sound.mix_sound_tracks(ch, [tmp_path / 'first.wav', tmp_path / 'second.wav'], tmp_path, tmp_path)
    import array
    with wave.open(tracks[0], 'rb') as source:
        assert source.getnframes() == 16000  # Parallel tail is clipped to chapter end.
        samples = array.array('h', source.readframes(source.getnframes()))
    assert samples[4000] == 0
    assert samples[12000] == 3000  # Narration plus effect, without automatic attenuation.


def test_sound_panel_exposes_range_playback_mode_and_escaped_credits():
    from flask import Flask, render_template
    app = Flask(__name__, template_folder=str(ROOT / 'src/artifact_editor/chapter/templates'))
    app.jinja_env.globals['url_for'] = lambda endpoint, **kwargs: '/test'
    effect = {'index': '8', 'src': 'effect.mp3', 'start': '0.2', 'stop': '1.4',
              'source_duration': '2', 'blocking': '1', 'creator': '<script>bad</script>',
              'source_url': 'https://freesound.org/people/Creator/sounds/1/',
              'license_url': 'https://creativecommons.org/licenses/by/4.0/', 'license': 'CC BY 4.0'}
    with app.app_context():
        html = render_template('chapter_timeline_sound.html', chapter=SimpleNamespace(kwargs={}),
                               sound=effect, sound_choices=['effect.mp3'], timing=None)
    panel = BeautifulSoup(html, 'html.parser')
    assert panel.select_one('[data-timeline-type=sound]')['data-timeline-index'] == '8'
    assert panel.select_one('[name=start]')['value'] == '0.2'
    assert panel.select_one('[name=stop]')['value'] == '1.4'
    assert panel.select_one('[name=blocking]').has_attr('checked')
    assert panel.select_one('audio')['data-stop'] == '1.4'
    assert panel.select_one('[name=freesound_url]') is not None
    assert '<script>bad</script>' not in html


@pytest.mark.parametrize('kind', ['scene', 'sound'])
@pytest.mark.parametrize('position,swap', [('above', 'beforebegin'), ('below', 'afterend')])
def test_insert_route_returns_panel_at_selected_phrase(monkeypatch, kind, position, swap):
    import ast
    import flask
    ch = chapter('<chapter><paragraph index="0"><image index="0"/><phrase index="4">Words</phrase></paragraph></chapter>')
    ch.kwargs = {}
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.timeline', timeline)
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.scenes', scenes)
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.sound_effects', sound)
    monkeypatch.setitem(sys.modules, 'artifact_editor.phrases.htmx', SimpleNamespace(chapter_timing_updates=lambda ch: ''))
    monkeypatch.setitem(sys.modules, 'artifact_editor.phrases.sound.sound', SimpleNamespace(list_sounds=lambda: []))
    path = ROOT / 'src/artifact_editor/chapter/views.py'
    node = next(n for n in ast.parse(path.read_text()).body if isinstance(n, ast.FunctionDef) and n.name == 'insert_timeline_item')
    node.decorator_list = []
    scope = {'__name__': 'artifact_editor.chapter.views', '__package__': 'artifact_editor.chapter',
             'request': flask.request, 'g': flask.g, 'flask': flask,
             'render_template': lambda name, **kwargs: name}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), 'exec'), scope)
    app = flask.Flask(__name__)
    with app.test_request_context(method='POST', data={'item_type': kind, 'location': position}):
        flask.g.chapter = ch
        response = scope['insert_timeline_item'](4)
    assert response.headers['HX-Retarget'] == '#phrase_4'
    assert response.headers['HX-Reswap'] == swap
    assert f'chapter_timeline_{kind}.html' in response.get_data(as_text=True)
    effect = ch.get_xml().find(kind)
    neighbor = effect.find_next_sibling() if position == 'above' else effect.find_previous_sibling()
    assert neighbor.name == 'phrase' and neighbor['index'] == '4'


@pytest.fixture(autouse=True)
def stub_scene_insertion_description(monkeypatch):
    monkeypatch.setattr(scenes, 'generate_description',
                        lambda chapter, scene, persist=True: scene.__setitem__('description', 'Generated setting'))


def test_word_cue_survives_repartition_and_plays_at_the_same_offset_as_the_editor(tmp_path, monkeypatch):
    import array
    import shutil
    from artifact_editor.chapter import timeline as clock
    ch = chapter('<chapter><paragraph><image index="0"/>'
                 '<phrase index="4" duration="2" frames="50">tap tap tap tap</phrase>'
                 '<silence index="0" duration="1" frames="25"/></paragraph></chapter>')
    monkeypatch.setattr(sound, 'invalidate_sound_outputs', Mock())
    wav(tmp_path / 'effect.wav', 1, 2000)
    wav(tmp_path / 'voice.wav', 3, 0)
    effect = sound.add_sound(ch, 4, 'above', word_index=2)
    sound.configure_sound(ch, effect, tmp_path, 'effect.wav', 0, '', True, 25)
    assert effect['duration'] == '0' and effect['frames'] == '0'
    assert ch.get_xml().image['frames'] == '75'
    timing = clock.sound_timings(ch.get_xml(), ch)['0']
    assert (timing['start'], timing['duration'], timing['anchor_word']) == (1, 1, 2)
    assert timing['estimated']
    phrase = ch.get_xml().phrase
    phrase.string = 'tap tap'
    phrase.attrs.update(index='0', duration='1', frames='25')
    phrase.insert_after(BeautifulSoup('<phrase index="1" duration="1" frames="25">tap tap</phrase>', 'xml').phrase)
    timing = clock.sound_timings(ch.get_xml(), ch)['0']
    assert (timing['start'], timing['anchor_phrase'], timing['anchor_word']) == (1, '1', 0)
    monkeypatch.setitem(sys.modules, 'artifact_editor.phrases.phrases',
                        SimpleNamespace(assemble=lambda tracks, outfile: shutil.copyfile(tracks[0], outfile)))
    mixed = sound.mix_sound_tracks(ch, [tmp_path / 'voice.wav'], tmp_path, tmp_path)
    with wave.open(mixed[0], 'rb') as stream:
        samples = array.array('h', stream.readframes(stream.getnframes()))
    assert len(samples) == 24000
    assert [samples[i] for i in (7999, 8000, 15999, 16000)] == [0, 2000, 2000, 0]


def test_move_sound_preserves_legacy_wait_and_rejects_bad_words(monkeypatch):
    ch = chapter('<chapter><paragraph><image index="0"/>'
                 '<sound index="1" duration="1" frames="25" clip_duration="3"/>'
                 '<phrase index="0" duration="4" frames="100">ready go</phrase></paragraph></chapter>')
    monkeypatch.setattr(sound, 'invalidate_sound_outputs', Mock())
    soup = ch.get_xml()
    before = str(soup)
    with pytest.raises(ValueError, match='word'):
        sound.move_sound(ch, 1, 'phrase', 0, 'before', word_index=2)
    assert str(soup) == before
    sound.move_sound(ch, 1, 'phrase', 0, 'before', word_index=1)
    assert soup.silence['frames'] == '25' and soup.sound['frames'] == '0'
    assert timeline.phrase_timings(soup)['0']['start'] == 1
    timing = timeline.sound_timings(soup)['1']
    assert (timing['word'], timing['start'], timing['end']) == ('go', 3, 5)
    monkeypatch.setattr(timeline, 'recorded_word_offset', lambda *args: 1.25)
    timing = timeline.sound_timings(soup, ch)['1']
    assert timing['start'] == 2.25 and not timing['estimated']


def test_image_cut_waits_for_phrase_across_silence_and_paragraphs():
    soup = chapter('<chapter><paragraph><image index="1"/>'
                   '<phrase index="0" duration="2" frames="50">First</phrase><image index="2"/>'
                   '<silence index="0" duration="1" frames="25"/></paragraph>'
                   '<paragraph><phrase index="1" duration="4" frames="100">Second</phrase>'
                   '</paragraph></chapter>').get_xml()
    timeline.update_image_frames(soup)
    assert [i['frames'] for i in soup.find_all('image')] == ['75', '100']
    assert timeline.image_timings(soup)['2']['start'] == timeline.phrase_timings(soup)['1']['start'] == 3


@pytest.mark.parametrize('src', ['', 'deleted.wav'])
def test_missing_sound_links_and_marker_identify_the_requested_cue(src):
    from flask import Flask, render_template
    app = Flask(__name__, template_folder=str(ROOT / 'src/artifact_editor/chapter/templates'))
    app.jinja_env.globals['url_for'] = lambda endpoint, **kwargs: '/test'
    cue = {'index': '15', 'requested_description': 'soft cough <quiet> & short', 'src': src}
    with app.app_context():
        html = render_template('chapter_timeline_sound.html', chapter=SimpleNamespace(kwargs={}),
                               sound=cue, sound_choices={}, timing=None)
        links = render_template('chapter_missing_sounds.html', missing_sound_effects=[cue, {'index': '0'}],
                                sound_chapter_url='/chapter/')
    panel = BeautifulSoup(html, 'html.parser').select_one('#timeline-sound-15')
    assert panel['data-sound-ready'] == 'false'
    assert panel.select_one('.sound-number').text == 'Missing #15'
    assert panel.select_one('.sound-clip-label').text == cue['requested_description']
    assert panel.select_one('.sound-source[open]') and not panel.select_one('sound-mixer')
    anchors = BeautifulSoup(links, 'html.parser').select('[data-missing-sound-link]')
    assert [a['href'] for a in anchors] == ['/chapter/#timeline-sound-15', '/chapter/#timeline-sound-0']
    assert anchors[0].text == 'Missing sound #15 · soft cough <quiet> & short'
    assert anchors[1].text == 'Missing sound #0'
