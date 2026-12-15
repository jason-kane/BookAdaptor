"""Per-effect volume is validated before saving and applied in the actual mix."""
import array
from types import SimpleNamespace
from unittest.mock import Mock
import sys
import wave
import pytest
from bs4 import BeautifulSoup
from artifact_editor.chapter import sound_effects


def test_volume_configuration_is_atomic(tmp_path, monkeypatch):
    (tmp_path / 'effect.wav').write_bytes(b'audio')
    monkeypatch.setattr(sound_effects, 'audio_duration', lambda path: 1)
    monkeypatch.setattr(sound_effects, 'invalidate_sound_outputs', Mock())
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.timeline', SimpleNamespace(update_image_frames=Mock()))
    soup = BeautifulSoup('<chapter><sound index="0"/></chapter>', 'xml')
    chapter = SimpleNamespace(get_xml=lambda: soup, save_timing=Mock())
    sound_effects.configure_sound(chapter, soup.sound, tmp_path, 'effect.wav', 0, '', False, 25, volume=25)
    assert soup.sound['volume'] == '0.25'
    before = str(soup.sound)
    for invalid in ('nan', 'inf', -1, 101, 'loud'):
        with pytest.raises(ValueError, match='Volume'):
            sound_effects.configure_sound(chapter, soup.sound, tmp_path, 'effect.wav', 0, '', False, 25, volume=invalid)
        assert str(soup.sound) == before


@pytest.mark.parametrize('volume,expected', [('1', 3000), ('0.25', 1500), ('0', 1000)])
def test_saved_volume_changes_real_mix_without_attenuating_narration(tmp_path, monkeypatch, volume, expected):
    def tone(path, level):
        with wave.open(str(path), 'wb') as output:
            output.setparams((1, 2, 8000, 0, 'NONE', 'not compressed'))
            output.writeframes(level.to_bytes(2, 'little', signed=True) * 8000)
    tone(tmp_path / 'narration.wav', 1000)
    tone(tmp_path / 'effect.wav', 2000)
    def assemble(tracks, output):
        import shutil
        shutil.copyfile(tracks[0], output)
    monkeypatch.setitem(sys.modules, 'artifact_editor.phrases.phrases', SimpleNamespace(assemble=assemble))
    soup = BeautifulSoup(f'<chapter><sound index="0" src="effect.wav" start="0" stop="1" '
                         f'clip_duration="1" duration="0" volume="{volume}"/><phrase duration="1"/></chapter>', 'xml')
    chapter = SimpleNamespace(get_xml=lambda: soup, chapterdir='chapter')
    mixed = sound_effects.mix_sound_tracks(chapter, [tmp_path / 'narration.wav'], tmp_path, tmp_path)
    with wave.open(mixed[0], 'rb') as source:
        samples = array.array('h', source.readframes(source.getnframes()))
    assert samples[4000] == expected


def test_fade_and_partial_block_use_trimmed_clock(tmp_path, monkeypatch):
    """An effect opening alone can continue at a lower level over spoken audio."""
    import const
    from artifact_editor.chapter.timeline import chapter_audio_tracks
    rate = 8000
    def write(path, seconds, level):
        with wave.open(str(path), 'wb') as f:
            f.setparams((1, 2, rate, 0, 'NONE', 'not compressed'))
            f.writeframes(array.array('h', [level] * round(rate * seconds)).tobytes())
    def assemble(tracks, output):
        with wave.open(str(output), 'wb') as target:
            target.setparams((1, 2, rate, 0, 'NONE', 'not compressed'))
            for track in tracks:
                with wave.open(track, 'rb') as src:
                    target.writeframes(src.readframes(src.getnframes()))
    monkeypatch.setattr(const, 'SOUND_DIR', str(tmp_path))
    monkeypatch.setattr(sound_effects, 'invalidate_sound_outputs', Mock())
    monkeypatch.setitem(sys.modules, 'artifact_editor.phrases.phrases', SimpleNamespace(assemble=assemble))
    write(tmp_path/'music.wav', 20, 2000)
    write(tmp_path/'voice.wav', 13, 1000)
    xml = BeautifulSoup('<chapter><paragraph index="0"><image index="0"/><sound index="0"/>'
                        '<phrase index="0" duration="13" frames="325" src="voice.wav">Hello</phrase>'
                        '</paragraph></chapter>', 'xml')
    chapter = SimpleNamespace(get_xml=lambda: xml, chapterdir='test', save_timing=Mock(),
                              get_paragraph_dir=lambda index: '')
    sound_effects.configure_sound(chapter, xml.sound, tmp_path, 'music.wav', 2, 18, False, 25,
                                  volume=100, end_volume=20, hold=3, fade=10, cue='fade')
    assert xml.sound['frames'] == '75' and xml.image['frames'] == '400'
    assert xml.sound['clip_duration'] == '16.0'
    mixed = chapter_audio_tracks(chapter, tmp_path, lambda path, delay, outfile: write(path, delay, 0))
    with wave.open(mixed[0], 'rb') as src:
        samples = array.array('h', src.readframes(src.getnframes()))
    assert len(samples) == 16 * rate
    assert [samples[t * rate] for t in (1, 3, 8, 14)] == pytest.approx([2000, 3000, 2200, 1400], abs=1)
    sound_effects.configure_sound(chapter, xml.sound, tmp_path, 'music.wav', 2, 18, False, 25,
                                  end_volume=20, hold=3, fade=10, delay=1.52, cue='custom')
    assert xml.sound['frames'] == '38' and xml.image['frames'] == '363'
    before = str(xml)
    for args in [dict(fade=17), dict(hold=10, fade=7), dict(delay=17), dict(end_volume=-1),
                 dict(hold=-1), dict(fade='nan'), dict(cue='custom', delay='inf')]:
        with pytest.raises(ValueError):
            sound_effects.configure_sound(chapter, xml.sound, tmp_path, 'music.wav', 2, 18, False, 25, **args)
        assert str(xml) == before


def test_mixer_save_returns_updated_controls_and_director_shortcut(tmp_path, monkeypatch):
    """Exercise the posted form and the replacement panel without a live book."""
    from pathlib import Path
    import flask
    import const
    from artifact_editor.chapter import views
    from artifact_editor.phrases import htmx
    from sound_factory import catalog
    soup = BeautifulSoup('<chapter><paragraph index="0"><image index="0"/>'
                         '<sound index="0" src="effect.wav" frames="0" duration="0"/>'
                         '<phrase index="0" frames="150" duration="6">Words</phrase>'
                         '</paragraph></chapter>', 'xml')
    chapter = SimpleNamespace(get_xml=lambda: soup, save_timing=Mock(), kwargs={})
    (tmp_path / 'effect.wav').touch()
    monkeypatch.setattr(const, 'SOUND_DIR', str(tmp_path))
    monkeypatch.setattr(const, 'FPS', 25)
    monkeypatch.setattr(sound_effects, 'audio_duration', lambda path: 22)
    monkeypatch.setattr(sound_effects, 'invalidate_sound_outputs', Mock())
    monkeypatch.setattr(catalog, 'choices', lambda: {'effect.wav': 'Rain'})
    monkeypatch.setattr(htmx, 'chapter_timing_updates', lambda chapter: '')
    app = flask.Flask(__name__, template_folder=str(Path(views.__file__).parent / 'templates'))
    app.jinja_env.globals['url_for'] = lambda endpoint, **kwargs: '/test'
    with app.test_request_context(method='POST', data=dict(sound_file='effect.wav', start='2', stop='20',
                                  volume='85', end_volume='20', hold='3', fade='10', cue='fade')):
        flask.g.chapter = chapter
        response = views.update_timeline_sound(0)
    chapter.save_timing.assert_called_once()
    panel = BeautifulSoup(response, 'html.parser')
    assert panel.select_one('[name=volume]')['value'] == '85.0'
    assert panel.select_one('[name=end_volume]')['value'] == '20.0'
    assert panel.select_one('[data-cue=fade]')['aria-pressed'] == 'true'
    assert panel.select_one('[data-review-timing]')['href'].endswith('#sound-timing')
    assert panel.select_one('[data-saved]').text == 'Sound effect saved'
    assert soup.image['frames'] == '225'


@pytest.mark.parametrize('length,stop', [(1, 1), (3, 3), (6, 6), (10, 6)])
def test_stable_audio_defaults_only_on_assignment(tmp_path, monkeypatch, length, stop):
    from sound_factory.stable_audio import MODEL
    import json
    (tmp_path / 'flight.wav').touch()
    (tmp_path / 'flight.wav.json').write_text(json.dumps({'model': MODEL}))
    monkeypatch.setattr(sound_effects, 'audio_duration', lambda path: length)
    monkeypatch.setattr(sound_effects, 'invalidate_sound_outputs', Mock())
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.timeline', SimpleNamespace(update_image_frames=Mock()))
    soup = BeautifulSoup('<chapter><sound index="1"/></chapter>', 'xml')
    chapter = SimpleNamespace(get_xml=lambda: soup, save_timing=Mock())
    sound_effects.configure_sound(chapter, soup.sound, tmp_path, 'flight.wav', 0, '', False, 25)
    assert float(soup.sound['stop']) == stop
    assert soup.sound['frames'] == '25' and soup.sound['duration'] == '1.0'
    assert soup.sound['volume'] == '1.0' and soup.sound['end_volume'] == '0.5'
    assert 'gte(t,1.0)' in sound_effects.volume_filter(soup.sound)
    sound_effects.configure_sound(chapter, soup.sound, tmp_path, 'flight.wav', 0, 1, False, 25, volume=30)
    assert soup.sound['volume'] == '0.3' and soup.sound['frames'] == '0'


def test_generate_missing_sounds_rechecks_edits_and_skips_assigned(tmp_path, monkeypatch):
    import const
    import worker_client
    monkeypatch.setattr(const, 'SOUND_DIR', str(tmp_path))
    (tmp_path / 'keep.wav').touch()
    soup = BeautifulSoup('<chapter><sound index="0" src="keep.wav"/>'
                         '<sound index="1" requested_description="Wing beats"/></chapter>', 'xml')
    chapter = SimpleNamespace(get_xml=lambda: soup, load_xml=Mock())
    worker = Mock(return_value='flight.wav')
    monkeypatch.setattr(worker_client, 'call_worker', worker)
    configure = Mock()
    monkeypatch.setattr(sound_effects, 'configure_sound', configure)
    sound_effects.generate_missing_sounds(chapter, Mock())
    worker.assert_called_once_with('stable_audio_3', prompt='Wing beats', duration=6)
    assert configure.call_args.args[1]['index'] == '1'
    assert configure.call_args.args[3] == 'flight.wav'
    def edit(*args, **kwargs):
        chapter.get_xml = lambda: BeautifulSoup('<chapter><sound index="1" src="keep.wav"/></chapter>', 'xml')
        return 'edited.wav'
    worker.side_effect = edit
    with pytest.raises(ValueError, match='edits were kept'):
        sound_effects.generate_missing_sounds(chapter, Mock())
    configure.assert_called_once()
