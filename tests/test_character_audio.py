"""Assigned speakers own persistent voices; regeneration is scoped to one speaker."""
import importlib.util
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import random
import sys

from bs4 import BeautifulSoup
import pytest

spec = importlib.util.spec_from_file_location('audio_helpers', Path(__file__).parent / 'ui/test_phrase_ipa_regeneration.py')
helpers = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helpers)


def test_missing_voice_is_persisted_and_reused_without_llm(monkeypatch):
    record = {'tag': 'Sad_man', 'name': 'Sad man', 'voices': []}
    chars = SimpleNamespace(get_character=lambda *a: record, save_character=Mock(),
                            generate_gender_and_age=Mock())
    voices = {'male': {'id': 'am_adam', 'name': 'Adam', 'gender': 'male', 'accent': 'american'},
              'female': {'id': 'bf_emma', 'name': 'Emma', 'gender': 'female', 'accent': 'british'}}
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters.voices', SimpleNamespace(KOKORO_VOICES=voices))
    configure = helpers.function('src/artifact_editor/llm.py', 'configure_character_voice',
                                 characters=chars, random=random)
    result = configure(object(), 'Sad_man', infer_demographics=False)
    assert sum(v['strength'] for v in result['voices']) == 100
    original = result['voices'][:]
    configure(object(), 'Sad_man', infer_demographics=False)
    assert result['voices'] == original
    assert chars.save_character.call_count == 1
    chars.generate_gender_and_age.assert_not_called()


def test_assignment_creates_voice_before_saving_speaker(tmp_path):
    phrase = BeautifulSoup('<phrase index="2" speaker="Narrator"/>', 'xml').phrase
    audio = tmp_path / 'old.wav'
    audio.write_bytes(b'old voice')
    voice = Mock(side_effect=lambda *a, **kw: None)
    chapter = SimpleNamespace(get_phrase=lambda _: phrase, save_phrase=Mock())
    assign = helpers.function('src/artifact_editor/phrases/phrases.py', 'save_speaker',
        name_to_tag=lambda s: s.replace(' ', '_'), get_wavfile_filename=lambda *a: str(audio),
        llm=SimpleNamespace(configure_character_voice=voice))
    assert assign(chapter, 2, 'Sad man')
    voice.assert_called_once_with(chapter, 'Sad_man', infer_demographics=False)
    assert phrase['speaker'] == 'Sad_man'
    assert not audio.exists()


def test_voice_failure_does_not_change_speaker():
    phrase = BeautifulSoup('<phrase index="2" speaker="Narrator"/>', 'xml').phrase
    chapter = SimpleNamespace(get_phrase=lambda _: phrase, save_phrase=Mock())
    assign = helpers.function('src/artifact_editor/phrases/phrases.py', 'save_speaker',
        name_to_tag=lambda s: s, llm=SimpleNamespace(configure_character_voice=Mock(side_effect=ValueError('no voice'))))
    with pytest.raises(ValueError):
        assign(chapter, 2, 'Sad_man')
    assert phrase['speaker'] == 'Narrator'
    chapter.save_phrase.assert_not_called()


def test_filtered_generation_does_not_speak_other_characters(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters.characters',
                        SimpleNamespace(get_character=lambda *args: {'tts_engine': 'kokoro'}))
    xml = BeautifulSoup('<chapter><paragraph><phrase index="1" speaker="Sad_man">Hello</phrase><phrase index="2" speaker="Narrator">Other</phrase><phrase index="3" speaker="Sad_man" type="dinkus">***</phrase><phrase index="4" speaker="Sad_man"/><phrase index="5" speaker="Sad_man">. </phrase></paragraph></chapter>', 'xml')
    phrase = xml.find('phrase')
    wav = tmp_path / 'speech.wav'
    wav.write_bytes(b'old speech')
    def speak(*a, **kw):
        wav.write_bytes(b'new speech')
    generate = Mock(side_effect=speak)
    chapter = SimpleNamespace(chapterdir="Book/chapter/0001", get_xml=lambda: xml, get_phrase=lambda _: phrase,
                              save_phrase=Mock(), save_timing=Mock())
    all_audio = Mock()
    run = helpers.function('src/artifact_editor/phrases/phrases.py', 'generate_all_audio',
        name_to_tag=lambda s: s, get_wavfile_filename=lambda *a: str(wav),
        llm=SimpleNamespace(text_2_audio=generate), const=SimpleNamespace(FPS=25,
        COMFY_DIRS={'artifactserver': {'OUTPUT_DIR':str(tmp_path)}}),
        wav_pad_to_frame=Mock(), get_wav_duration=lambda _: 1,
        generate_audio=all_audio, recalculate_image_frames=Mock())
    run(chapter, force=True, speaker_tags={'Sad_man'})
    generate.assert_called_once()
    assert generate.call_args.args[2] == 'Sad_man'
    assert generate.call_args.kwargs['force'] is True
    all_audio.assert_not_called()
    chapter.save_timing.assert_called_once()


def test_failed_recorded_audio_keeps_the_existing_clip(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters.characters',
                        SimpleNamespace(get_character=lambda *args: {'tts_engine': 'source:Paul Harvey'}))
    xml = BeautifulSoup('<chapter><phrase index="1" speaker="Tip">Edited text</phrase></chapter>', 'xml')
    wav = tmp_path / 'speech.wav'
    wav.write_bytes(b'existing audio')
    chapter = SimpleNamespace(chapterdir='Book/chapter/0001', get_xml=lambda: xml,
                              get_phrase=lambda _: xml.phrase)
    run = helpers.function('src/artifact_editor/phrases/phrases.py', 'generate_all_audio',
        get_wavfile_filename=lambda *a: str(wav), llm=SimpleNamespace(
            text_2_audio=Mock(side_effect=ValueError('unmatched passage'))))
    with pytest.raises(ValueError, match='unmatched'):
        run(chapter, force=True)
    assert wav.read_bytes() == b'existing audio'


def test_recorded_narrator_regeneration_replaces_existing_wav_and_preserves_other_character(tmp_path, monkeypatch):
    import json
    import wave
    from artifact_editor.tts.source_audio import fingerprint

    def pcm(path, sample, frames):
        with wave.open(str(path), 'wb') as output:
            output.setparams((1, 2, 24000, 0, 'NONE', 'not compressed'))
            output.writeframes(sample * frames)

    source_root = tmp_path / 'Author/Book/source/audio/Paul Harvey'
    alignment = source_root / 'alignment'
    alignment.mkdir(parents=True)
    source = source_root / 'chapter1.mp3'
    pcm(source, b'\x10\x10', 48000)
    stat = source.stat()
    (alignment / '0001.json').write_text(json.dumps({
        'voice': 'Paul Harvey', 'audio': str(source.relative_to(tmp_path / 'Author/Book')),
        'audio_size': stat.st_size, 'audio_mtime_ns': stat.st_mtime_ns,
        'audio_sha256': fingerprint(source), 'duration': 2,
        'phrases': {'1': {'tokens': ['hello'], 'start': .5, 'end': 1.25}}}))
    narrator = tmp_path / 'narrator.wav'
    other = tmp_path / 'tip.wav'
    pcm(narrator, b'\x20\x20', 24000)
    pcm(other, b'\x30\x30', 24000)
    previous_other = other.read_bytes()
    xml = BeautifulSoup('<chapter><paragraph><phrase index="1" speaker="Narrator" '
        'src="narrator.wav">Hello</phrase><phrase index="2" speaker="Tip" '
        'src="tip.wav">Other speech</phrase></paragraph></chapter>', 'xml')
    chapter = SimpleNamespace(bookdir='Author/Book', number=1, chapterdir='Author/Book/chapter/0001',
        get_xml=lambda: xml, get_phrase=lambda index: xml.find('phrase', index=str(index)),
        save_phrase=Mock(), save_timing=Mock())
    config = SimpleNamespace(LIBRARY_DIR=str(tmp_path), FPS=24,
        COMFY_DIRS={'artifactserver': {'OUTPUT_DIR': str(tmp_path / 'unused')}})
    monkeypatch.setitem(sys.modules, 'const', config)
    monkeypatch.setitem(sys.modules, 'artifact_editor.phrases.phrases',
                        SimpleNamespace(clean_latex=lambda text: text))
    record = {'tts_engine': 'source:Paul Harvey'}
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters.characters',
                        SimpleNamespace(get_character=lambda *args: record))
    speak = helpers.function('src/artifact_editor/llm.py', 'text_2_audio',
        configure_character_voice=lambda *args: record)
    def duration(path):
        with wave.open(str(path)) as audio:
            return audio.getnframes() / audio.getframerate()
    run = helpers.function('src/artifact_editor/phrases/phrases.py', 'generate_all_audio',
        name_to_tag=lambda name: name, get_wavfile_filename=lambda phrase, _: str(tmp_path / phrase['src']),
        llm=SimpleNamespace(text_2_audio=speak), const=config, wav_pad_to_frame=Mock(),
        get_wav_duration=duration, recalculate_image_frames=Mock())
    run(chapter, force=True, batch=True, speaker_tags={'Narrator'})
    with wave.open(str(narrator)) as clip:
        assert clip.readframes(4) == b'\x10\x10' * 4
        assert clip.getnframes() == 18000
    assert other.read_bytes() == previous_other
    assert xml.find('phrase', index='1')['src'] == 'narrator.wav'
    assert float(xml.find('phrase', index='1')['duration']) == .75
    assert int(xml.find('phrase', index='1')['frames']) == 18
    chapter.save_phrase.assert_called_once()


def test_recorded_character_regeneration_processes_matches_and_reports_omissions(tmp_path, monkeypatch):
    (tmp_path / 'Book/chapter/0001').mkdir(parents=True)
    xml = BeautifulSoup('<chapter><phrase index="1" speaker="Tip">Recorded</phrase>'
                        '<phrase index="2" speaker="Tip">Edited</phrase></chapter>', 'xml')
    record = {'tag': 'Tip', 'name': 'Tip', 'tts_engine': 'source:Paul Harvey'}
    chapter = SimpleNamespace(number=1, author='Author', title='Book', language='english',
        bookdir='Book', chapterdir='Book/chapter/0001', load_xml=Mock(), get_xml=lambda: xml)
    generate = Mock()
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.chapter', SimpleNamespace(Chapter=Mock()))
    monkeypatch.setitem(sys.modules, 'artifact_editor.phrases.phrases', SimpleNamespace(generate_all_audio=generate))
    monkeypatch.setitem(sys.modules, 'artifact_editor.llm', SimpleNamespace(configure_character_voice=lambda *a, **k: record))
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.media_invalidation', SimpleNamespace(
        invalidate_chapter_video=Mock(), invalidate_insufficient_animations=Mock()))
    def locate(chapter, phrase, voice):
        if phrase['index'] == '2':
            raise ValueError('Edited passage')
        return 'recording.mp3', 1, 2
    monkeypatch.setitem(sys.modules, 'artifact_editor.tts.source_audio', SimpleNamespace(locate=locate, tokens=lambda text: text.split()))
    chars = SimpleNamespace(get_book_catalog=lambda *a, **k: {'Tip': record},
        character_names=lambda *a: ['Tip'], resolve_character_tag=lambda *a: 'Tip', name_to_tag=lambda s: s)
    run = helpers.function('src/artifact_editor/characters/audio.py', 'regenerate_character_audio',
        characters=chars, const=SimpleNamespace(LIBRARY_DIR=str(tmp_path)), Path=Path,
        nullcontext=nullcontext, FileLock=lambda path: nullcontext())
    with pytest.raises(ValueError, match='Regenerated 1 tracks.*1 unmatched'):
        run(chapter, 'Tip')
    assert generate.call_args.kwargs['phrase_indices'] == {'1'}


@pytest.mark.parametrize("generation_fails", [False, True])
def test_book_regeneration_visits_only_matching_chapters(tmp_path, monkeypatch, generation_fails):
    root = tmp_path / 'Book/chapter'
    for number in [1, 2, 3]:
        (root / f'{number:04}').mkdir(parents=True)
    record = {'tag': 'Sad_man', 'name': 'Sad man', 'alias': ['Stranger']}
    xmls = {1: '<phrase speaker="Sad_man">one</phrase>',
            2: '<phrase speaker="Narrator">other</phrase>',
            3: '<phrase speaker="Stranger">three</phrase>'}
    chapters = {n: SimpleNamespace(number=n, author='Author', title='Book', language='english',
                    bookdir='Book', chapterdir=f'Book/chapter/{n:04}', load_xml=Mock(),
                    get_xml=lambda n=n: BeautifulSoup(xmls[n], 'xml')) for n in xmls}
    generate = Mock(side_effect=RuntimeError("audio failed") if generation_fails else None)
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.chapter',
                        SimpleNamespace(Chapter=lambda a, t, n, language: chapters[n]))
    monkeypatch.setitem(sys.modules, 'artifact_editor.phrases.phrases', SimpleNamespace(generate_all_audio=generate))
    monkeypatch.setitem(sys.modules, 'artifact_editor.llm', SimpleNamespace(configure_character_voice=lambda *a, **k: record))
    invalidation_events = []
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.media_invalidation', SimpleNamespace(
        invalidate_chapter_video=lambda chapter: invalidation_events.append(('video', chapter.number)),
        invalidate_insufficient_animations=lambda chapter: invalidation_events.append(('animations', chapter.number))))
    chars = SimpleNamespace(get_book_catalog=lambda *a, **k: {'Sad_man':record},
        character_names=lambda *a: ['Sad_man','Sad man','Stranger'],
        resolve_character_tag=lambda records, name: 'Sad_man', name_to_tag=lambda s:s.replace(' ','_'))
    run = helpers.function('src/artifact_editor/characters/audio.py', 'regenerate_character_audio',
                           characters=chars, const=SimpleNamespace(LIBRARY_DIR=str(tmp_path)),
                           Path=Path, nullcontext=nullcontext, FileLock=lambda path:nullcontext())
    if generation_fails:
        with pytest.raises(RuntimeError, match='audio failed'):
            run(chapters[1], 'Sad_man')
        assert invalidation_events == [('video',1),('animations',1)]
    else:
        assert run(chapters[1], 'Sad_man') == 2
        assert [call.args[0].number for call in generate.call_args_list] == [1,3]
        assert invalidation_events == [('video',1),('animations',1),('video',3),('animations',3)]
    for call in generate.call_args_list:
        assert call.kwargs['force'] is True
        assert call.kwargs['batch'] is True
        assert call.kwargs['speaker_tags'] == {'Sad_man','Stranger'}


@pytest.mark.parametrize('ready', [True, False])
@pytest.mark.parametrize('engine', ['kokoro', 'source:Paul Harvey'])
def test_regenerate_button_queues_only_when_worker_supports_it(monkeypatch, ready, engine):
    import flask
    monkeypatch.setitem(sys.modules, 'artifact_editor.tts.source_audio',
        SimpleNamespace(sources=lambda *args: ['Paul Harvey']))
    chapter = SimpleNamespace(author=SimpleNamespace(name='Author'), title='Book',
                              number=1, language='english')
    client = SimpleNamespace(get=lambda _: '1' if ready else None, close=Mock())
    enqueue = Mock()
    monkeypatch.setitem(sys.modules, 'redis', SimpleNamespace(Redis=lambda **kw:client))
    monkeypatch.setitem(sys.modules, 'task_queue', SimpleNamespace(VIDEO_QUEUE='video', enqueue_task=enqueue))
    startup = Mock()
    monkeypatch.setitem(sys.modules, 'worker_startup', SimpleNamespace(ensure_worker_services=startup))
    route = helpers.function('src/artifact_editor/characters/views.py','regenerate_audio',
        characters=SimpleNamespace(get_character=lambda *a:{'tag':'Sad_man','name':'Sad man', 'tts_engine':engine}),
        htmx=SimpleNamespace(regenerate_audio_control=lambda chapter,tag,message:message))
    app = flask.Flask(__name__)
    nonce = '00000000000000000000000000000001'
    with app.test_request_context(method='POST',data={'nonce':nonce}):
        flask.g.chapter = chapter
        response = route('Sad_man')
    assert enqueue.call_count == int(ready)
    if ready:
        task = enqueue.call_args.args[2]
        assert task['action'] == 'character_regenerate_audio'
        assert task['character_tag'] == 'Sad_man'
        assert enqueue.call_args.kwargs['submission_nonce'] == nonce
        assert 'Queued' in response
    else:
        assert 'Waiting' in response
    client.close.assert_called_once()
    if engine.startswith('source:'):
        if ready:
            startup.assert_not_called()
        else:
            startup.assert_called_once_with(render_only=True)
    else:
        startup.assert_called_once_with()


def test_regenerate_startup_error_is_shown_without_http_500_or_enqueuing(monkeypatch):
    import flask
    monkeypatch.setitem(sys.modules, 'artifact_editor.tts.source_audio',
        SimpleNamespace(sources=lambda *args: ['Paul Harvey']))
    chapter = SimpleNamespace(author=SimpleNamespace(name='Author'), title='Book',
                              number=1, language='english')
    client = SimpleNamespace(get=lambda _: None, close=Mock())
    enqueue = Mock()
    monkeypatch.setitem(sys.modules, 'redis', SimpleNamespace(Redis=lambda **kw: client))
    monkeypatch.setitem(sys.modules, 'task_queue', SimpleNamespace(VIDEO_QUEUE='video', enqueue_task=enqueue))
    monkeypatch.setitem(sys.modules, 'worker_startup', SimpleNamespace(
        ensure_worker_services=Mock(side_effect=RuntimeError('Unable to start generation services.'))))
    route = helpers.function('src/artifact_editor/characters/views.py', 'regenerate_audio',
        characters=SimpleNamespace(get_character=lambda *a: {'tag': 'Narrator', 'tts_engine': 'source:Paul Harvey'}),
        htmx=SimpleNamespace(regenerate_audio_control=lambda chapter, tag, message: message))
    app = flask.Flask(__name__)
    with app.test_request_context(method='POST', data={'nonce': '00000000000000000000000000000001'}):
        flask.g.chapter = chapter
        assert 'Unable to start generation services' in route('Narrator')
    enqueue.assert_not_called()
    client.close.assert_called_once()


@pytest.mark.parametrize('available', [True, False])
def test_recorded_preview_uses_matching_alias_skips_unaligned_and_other_speakers(tmp_path, monkeypatch, available):
    (tmp_path / 'Book/chapter/0001').mkdir(parents=True)
    xml = BeautifulSoup('<chapter><phrase index="1" speaker="Other">Other voice</phrase>'
        '<phrase index="2" speaker="Sad man">Edited passage</phrase>'
        '<phrase index="3" speaker="Stranger">Recorded passage</phrase></chapter>', 'xml')
    record = {'tag': 'Sad_man', 'tts_engine': 'source:Dramatic Reading'}
    chapter = SimpleNamespace(number=1, bookdir='Book', chapterdir='Book/chapter/0001', get_xml=lambda: xml)
    chars = SimpleNamespace(get_character=lambda *a: record, get_book_catalog=lambda *a, **k: {'Sad_man': record},
        resolve_character_tag=lambda records, name: 'Sad_man' if name in ['Sad man', 'Stranger'] else 'Other')
    def locate(local, phrase, voice):
        assert phrase['speaker'] != 'Other'
        assert voice == 'Dramatic Reading'
        if phrase['index'] != '3' or not available:
            raise ValueError('Not aligned')
    extract = Mock(side_effect=lambda local, phrase, path, voice: Path(path).write_bytes(b'recorded clip'))
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.chapter', SimpleNamespace(Chapter=Mock()))
    monkeypatch.setitem(sys.modules, 'artifact_editor.tts.source_audio',
        SimpleNamespace(locate=locate, extract=extract, tokens=str.split))
    run = helpers.function('src/artifact_editor/characters/audio.py', 'recorded_preview',
        characters=chars, const=SimpleNamespace(LIBRARY_DIR=str(tmp_path)), Path=Path)
    if available:
        filename = run(chapter, 'Sad_man')
        assert (tmp_path / chapter.chapterdir / 'audio_temp_cache' / filename).read_bytes() == b'recorded clip'
        assert extract.call_args.args[1]['index'] == '3'
    else:
        with pytest.raises(ValueError, match='No aligned recording'):
            run(chapter, 'Sad_man')
        extract.assert_not_called()


@pytest.mark.parametrize('available', [True, False])
def test_recorded_preview_route_returns_player_or_helpful_empty_state(monkeypatch, available):
    import flask
    from markupsafe import escape
    preview = Mock(return_value='random.wav', side_effect=None if available else ValueError('No aligned recording'))
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters.audio', SimpleNamespace(recorded_preview=preview))
    route = helpers.function('src/artifact_editor/characters/views.py', 'recorded_audio_preview',
        escape=escape, url_for=lambda *a, **k: '/sample/' + k['filename'])
    app = flask.Flask(__name__)
    with app.test_request_context():
        flask.g.chapter = SimpleNamespace(kwargs={})
        body, status, headers = route('Sad_man')
    assert status == 200
    assert headers['Cache-Control'] == 'no-store'
    assert ('controls' in body and '/sample/random.wav' in body) if available else 'No aligned recording' in body


def test_missing_narrator_uses_book_default_without_creating_other_speakers():
    narrator = {'tag': 'Narrator', 'voices': [{'id': 'bm_daniel', 'strength': 79}]}
    chapter = object()
    chars = SimpleNamespace(get_character=Mock(side_effect=[None, narrator, None]),
                            add_character=Mock(return_value=narrator))
    configure = helpers.function('src/artifact_editor/llm.py', 'configure_character_voice',
                                 characters=chars)
    assert configure(chapter, 'Narrator') is narrator
    assert configure(chapter, 'Narrator') is narrator
    with pytest.raises(ValueError, match='Unknown could not be loaded'):
        configure(chapter, 'Unknown')
    chars.add_character.assert_called_once_with(chapter, 'Narrator')
