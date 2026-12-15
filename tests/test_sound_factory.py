"""Catalog edits preserve provenance; Director selection cannot invent assets."""
import json
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from bs4 import BeautifulSoup
from sound_factory import catalog
from artifact_editor.chapter.sound_effects import missing_sounds, parse_freesound


def test_catalog_update_preserves_import_details_and_rejects_unsafe_urls(tmp_path):
    (tmp_path / 'rain.mp3').write_bytes(b'audio')
    sidecar = tmp_path / 'rain.mp3.json'
    sidecar.write_text(json.dumps({'download_url': 'https://cdn.freesound.org/example', 'source_duration': 12}))
    result = catalog.update(tmp_path, 'rain.mp3', {'title': 'Rain', 'creator': 'Recorder', 'source_date': '2020-01-01'})
    assert result['download_url'] == 'https://cdn.freesound.org/example'
    assert catalog.inventory(tmp_path)[0]['source_date'] == '2020-01-01'
    before = sidecar.read_text()
    with pytest.raises(ValueError):
        catalog.update(tmp_path, 'rain.mp3', {'source_url': 'javascript:alert(1)'})
    assert sidecar.read_text() == before
    with pytest.raises(ValueError):
        catalog.update(tmp_path, '../rain.mp3', {})


def test_no_matching_sound_and_invalid_selection(tmp_path):
    model = SimpleNamespace(json_prompt=Mock(return_value={'filename': ''}))
    assert catalog.choose(model, 'A door slams', tmp_path) == ''
    model.json_prompt.assert_not_called()
    (tmp_path / 'rain.wav').write_bytes(b'audio')
    assert catalog.choose(model, 'A door slams', tmp_path) == ''
    model.json_prompt.return_value = {'filename': 'invented.wav'}
    with pytest.raises(ValueError, match='unknown sound'):
        catalog.choose(model, 'A door slams', tmp_path)


def test_missing_sounds_blocks_only_containing_image(tmp_path, monkeypatch):
    import const
    monkeypatch.setattr(const, 'SOUND_DIR', str(tmp_path))
    soup = BeautifulSoup('<chapter><image index="0"/><sound index="3"/><image index="1"/><sound index="4" src="rain.wav"/></chapter>', 'xml')
    (tmp_path / 'rain.wav').write_bytes(b'audio')
    chapter = SimpleNamespace(get_xml=lambda: soup)
    assert [s['index'] for s in missing_sounds(chapter)] == ['3']
    assert missing_sounds(chapter, soup.find('image', index='1')) == []
    assert len(missing_sounds(chapter, soup.find('image', index='0'))) == 1


def test_freesound_source_date_from_public_page():
    html = '''<meta property="og:audio:artist" content="Creator"><meta property="og:audio:title" content="Rain">
    <div class="bw-sound-page__user"><p class="text-grey">September 26th, 2018</p></div>
    <div data-static-file-url="https://cdn.freesound.org/previews/441/441319_123-hq.mp3"></div>
    <a href="http://creativecommons.org/publicdomain/zero/1.0/">CC0</a>'''
    assert parse_freesound(html, 'https://freesound.org/people/Creator/sounds/441319/')['source_date'] == 'September 26th, 2018'


def test_director_unmatched_request_is_persisted_and_retry_preserves_user_edits(tmp_path, monkeypatch):
    import const
    from artifact_editor.chapter.director_sounds import resolve_events
    monkeypatch.setattr(const, 'SOUND_DIR', str(tmp_path))
    soup = BeautifulSoup('<chapter><paragraph index="0"><image index="0"/><phrase index="3">The door slammed.</phrase></paragraph></chapter>', 'xml')
    chapter = SimpleNamespace(get_xml=lambda: soup, save_timeline=Mock())
    llm = SimpleNamespace(json_prompt=Mock(return_value={'description': 'One heavy wooden door slamming shut.'}))
    result = resolve_events(chapter, [{'source_quote': 'The door slammed.'}], llm)
    assert result[0]['filename'] == ''
    sound = soup.find('sound')
    assert sound.find_next('phrase')['index'] == '3'
    sound['requested_description'] = 'User edited request'
    resolve_events(chapter, [{'source_quote': 'The door slammed.'}], llm)
    assert len(soup.find_all('sound')) == 1
    assert sound['requested_description'] == 'User edited request'
    assert llm.json_prompt.call_count == 1


def test_director_sound_marker_rejects_ambiguous_source(tmp_path, monkeypatch):
    from artifact_editor.chapter.director_sounds import resolve_events
    soup = BeautifulSoup('<chapter><phrase index="0">Bang.</phrase><phrase index="1">Bang.</phrase></chapter>', 'xml')
    chapter = SimpleNamespace(get_xml=lambda: soup, save_timeline=Mock())
    model = SimpleNamespace(json_prompt=Mock())
    with pytest.raises(ValueError, match='one narration phrase'):
        resolve_events(chapter, [{'source_quote': 'Bang.'}], model)
    assert soup.find('sound') is None
    model.json_prompt.assert_not_called()


def test_catalog_api_patch_and_audio_range(tmp_path, monkeypatch):
    import const
    from flask import Flask
    from sound_factory.views import bp
    monkeypatch.setattr(const, 'SOUND_DIR', str(tmp_path))
    (tmp_path / 'rain.mp3').write_bytes(b'0123456789')
    (tmp_path / 'rain.mp3.json').write_text(json.dumps({'creator': 'Recorder', 'title': 'Rain'}))
    app = Flask(__name__)
    app.register_blueprint(bp, url_prefix='/sound-factory')
    client = app.test_client()
    response = client.patch('/sound-factory/api/sounds/rain.mp3', json={'title': 'Heavy rain'})
    assert response.status_code == 200
    assert response.json['creator'] == 'Recorder'
    assert client.get('/sound-factory/api/sounds').json['sounds'][0]['title'] == 'Heavy rain'
    response = client.get('/sound-factory/audio/rain.mp3', headers={'Range': 'bytes=2-5'})
    assert response.status_code == 206
    assert response.data == b'2345'
    assert client.patch('/sound-factory/api/sounds/rain.mp3', json=[]).status_code == 400


def test_director_sound_analysis_preserves_concurrent_timeline_edit(tmp_path, monkeypatch):
    import const
    from artifact_editor.chapter.director_sounds import resolve_events
    monkeypatch.setattr(const, 'SOUND_DIR', str(tmp_path))
    soup = BeautifulSoup('<chapter><phrase index="0">The door slammed.</phrase></chapter>', 'xml')
    def reload(**kwargs):
        soup.phrase['speaker'] = 'User choice'
    chapter = SimpleNamespace(get_xml=lambda: soup, save_timeline=Mock(), load_xml=reload)
    model = SimpleNamespace(json_prompt=Mock(return_value={'description': 'A door slams.'}))
    with pytest.raises(ValueError, match='plan changed during sound analysis'):
        resolve_events(chapter, [{'source_quote': 'The door slammed.'}], model)
    assert soup.phrase['speaker'] == 'User choice'
    assert soup.find('sound') is None
    chapter.save_timeline.assert_not_called()


def test_director_reports_unplaceable_markers_and_continues(tmp_path, monkeypatch):
    import const
    from artifact_editor.chapter.director_sounds import resolve_events
    monkeypatch.setattr(const, 'SOUND_DIR', str(tmp_path))
    soup = BeautifulSoup('<chapter><paragraph index="0"><phrase index="0">Bang.</phrase>'
                         '<phrase index="1">Bang.</phrase><phrase index="2">A bell rang.</phrase>'
                         '</paragraph></chapter>', 'xml')
    chapter = SimpleNamespace(get_xml=lambda: soup, save_timeline=Mock())
    model = SimpleNamespace(json_prompt=Mock(return_value={'description': 'Bell ringing'}))
    skipped = []
    events = [{'source_quote': q} for q in ('A faint wet slithering sound.', 'Bang.', 'A bell rang.')]
    sounds = resolve_events(chapter, events, model, skipped=skipped)
    assert skipped == [dict(events[0], reason='unsupported'), dict(events[1], reason='ambiguous')]
    assert len(sounds) == 1
    assert soup.sound.find_next('phrase')['index'] == '2'
    model.json_prompt.assert_called_once()


def test_generate_sound_api_and_form(monkeypatch):
    from flask import Flask
    from sound_factory.views import bp
    app = Flask(__name__)
    app.register_blueprint(bp, url_prefix='/sound-factory')
    client = app.test_client()
    worker = Mock(return_value='bell.wav')
    monkeypatch.setattr('worker_client.call_worker', worker)
    url = '/sound-factory/api/sounds/generate'
    for body in ([], {}, {'prompt': ' '}, {'prompt': 'bell', 'duration': 'nan'},
                 {'prompt': 'bell', 'duration': 31}):
        assert client.post(url, json=body).status_code == 400
    worker.assert_not_called()
    response = client.post(url, json={'prompt': ' bell '})
    assert response.status_code == 201 and response.json == {'filename': 'bell.wav'}
    worker.assert_called_once_with('stable_audio_3', prompt='bell', duration=5)
    response = client.post('/sound-factory/generate', data={'prompt': 'bell', 'duration': '2.5'})
    assert response.location.endswith('/sound-factory/#bell.wav')
    worker.side_effect = RuntimeError('missing model')
    assert client.post(url, json={'prompt': 'bell'}).status_code == 503


def test_generated_stereo_recording(tmp_path, monkeypatch):
    import wave
    import numpy as np
    import worker_operations
    from sound_factory import stable_audio
    monkeypatch.setattr('const.SOUND_DIR', str(tmp_path))
    monkeypatch.setattr(stable_audio, 'check_model', lambda: None)
    pipe = Mock(return_value=SimpleNamespace(audios=np.array([[[1., 0.], [-1., .5]]])))
    pipe.vae.config.sampling_rate = 44100
    monkeypatch.setattr(stable_audio, 'load_pipeline', lambda: pipe)
    name = worker_operations.execute('stable_audio_3', dict(prompt='A bell', duration=2))
    pipe.assert_called_once_with(prompt='A bell', duration=2, output_type='np')
    with wave.open(str(tmp_path / name)) as audio:
        assert (audio.getframerate(), audio.getnchannels()) == (44100, 2)
        assert np.frombuffer(audio.readframes(2), '<i2').tolist() == [32767, -32767, 0, 16384]
    record, = catalog.inventory(tmp_path)
    assert record['description'] == 'A bell'
    assert record['model'] == 'stabilityai/stable-audio-3-medium'
