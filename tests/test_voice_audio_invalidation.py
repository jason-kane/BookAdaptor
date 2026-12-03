"""Voice edits retire old speech and drive actual chapter audio readiness."""
import importlib.util
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import sys

from bs4 import BeautifulSoup
import pytest

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def setup_audio(tmp_path, monkeypatch):
    record = {'tag': 'Hero', 'name': 'The Hero', 'alias': ['Old Name'],
              'tts_engine': 'kokoro', 'voices': [{'id': 'af_bella', 'strength': 100}]}
    chapters = {}
    for number in (1, 2):
        directory = f'Writer/Book/chapter/{number:04}'
        (tmp_path / directory).mkdir(parents=True)
        xml = BeautifulSoup('<chapter><paragraph index="0">'
            '<phrase index="1" speaker="Old Name" src="hero.wav">Hello</phrase>'
            '<phrase index="2" speaker="Narrator" src="other.wav">Other</phrase>'
            '</paragraph></chapter>', 'xml')
        chapter = SimpleNamespace(number=number, chapterdir=directory, bookdir='Writer/Book',
            author='Writer', title='Book', language='english', get_xml=lambda xml=xml: xml,
            get_paragraph_dir=lambda _, directory=directory: directory + '/paragraphs/000000')
        folder = tmp_path / chapter.get_paragraph_dir(0)
        folder.mkdir(parents=True)
        for filename in ('hero.wav', 'hero.pronunciation.txt', 'hero.wav.pronunciation', 'other.wav'):
            (folder / filename).write_bytes(b'audio')
        chapters[number] = chapter
    chars = SimpleNamespace(get_character=lambda *a: deepcopy(record), get_all_characters=lambda *a, **k: {'Hero': deepcopy(record)},
        resolve_character_tag=lambda records, name: 'Hero' if name in {'Hero', 'Old Name'} else name)
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path)))
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters.characters', chars)
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.chapter', SimpleNamespace(
        Chapter=lambda author, title, number, **kw: chapters[number]))
    monkeypatch.setitem(sys.modules, 'artifact_editor.phrases.phrases', SimpleNamespace(
        get_wavfile_filename=lambda phrase, ch: str(tmp_path / ch.get_paragraph_dir(0) / phrase['src'])))
    invalidation = SimpleNamespace(invalidate_chapter_video=Mock(), _invalidate_steps=Mock())
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.media_invalidation', invalidation)
    audio = load('artifact_editor.characters.audio', 'src/artifact_editor/characters/audio.py')
    monkeypatch.setattr(audio, 'characters', chars)
    return audio, record, chapters, tmp_path, invalidation


@pytest.mark.parametrize('book_wide', [True, False])
def test_voice_change_retires_only_character_speech_and_sidecars(setup_audio, book_wide):
    audio, record, chapters, root, invalidation = setup_audio
    changed = {**record, 'voices': [{'id': 'am_adam', 'strength': 100}]}
    audio.invalidate_changed_voice(chapters[1], 'Hero', record, changed, book_wide=book_wide)
    for number, chapter in chapters.items():
        folder = root / chapter.get_paragraph_dir(0)
        removed = book_wide or number == 1
        for filename in ('hero.wav', 'hero.pronunciation.txt', 'hero.wav.pronunciation'):
            assert (folder / filename).exists() != removed
        assert (folder / 'other.wav').exists()
    assert invalidation.invalidate_chapter_video.call_count == (2 if book_wide else 1)


def test_unrelated_metadata_preserves_audio(setup_audio):
    audio, record, chapters, root, invalidation = setup_audio
    audio.invalidate_changed_voice(chapters[1], 'Hero', record, {**record, 'description': 'New'}, book_wide=True)
    assert (root / chapters[1].get_paragraph_dir(0) / 'hero.wav').exists()
    invalidation.invalidate_chapter_video.assert_not_called()


def test_missing_audio_controls_disable_and_block_video(setup_audio, monkeypatch):
    _, _, chapters, root, _ = setup_audio
    chapter = chapters[1]
    chapter.config = {'character_attributions_verified': True}
    chapter.images = lambda: []
    timeline = load('audio_timeline', 'src/artifact_editor/chapter/timeline.py')
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.timeline', timeline)
    readiness = load('artifact_editor.chapter.readiness', 'src/artifact_editor/chapter/readiness.py')
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.readiness', readiness)
    workflow = load('artifact_editor.chapter.workflow', 'src/artifact_editor/chapter/workflow.py')
    completed = set(workflow.ACTIONS)
    assert workflow.prerequisite_message(chapter, 'chapter_missing_audio', completed=completed) == 'No missing audio'
    (root / chapter.get_paragraph_dir(0) / 'hero.wav').unlink()
    assert workflow.prerequisite_message(chapter, 'chapter_missing_audio', completed=completed) is None
    assert workflow.prerequisite_message(chapter, 'textoviva_rerender') == 'Must finish generating missing audio first'
    # Successful missing-audio generation restores readiness without changing milestones.
    (root / chapter.get_paragraph_dir(0) / 'hero.wav').write_bytes(b'new voice')
    assert workflow.prerequisite_message(chapter, 'chapter_missing_audio', completed=completed) == 'No missing audio'


@pytest.mark.parametrize('global_record', [True, False])
def test_character_save_invalidates_before_persisting_voice(setup_audio, monkeypatch, global_record):
    import ast
    audio, record, chapters, root, _ = setup_audio
    record['is_global'] = global_record
    stored = {'Hero': deepcopy(record)}
    saved = []
    def save(chapter, records, is_global=False):
        saved.append(deepcopy(records))
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters.audio', audio)
    node = next(n for n in ast.parse((ROOT / 'src/artifact_editor/characters/characters.py').read_text()).body
                if isinstance(n, ast.FunctionDef) and n.name == 'save_character')
    scope = {'__package__': 'artifact_editor.characters', 'log': Mock(),
             'get_all_characters': lambda *a, **k: deepcopy(stored), 'save_characters': save}
    exec(compile(ast.Module(body=[node], type_ignores=[]), '<save-character>', 'exec'), scope)
    updated = {**record, 'tts_engine': 'source:Recording'}
    scope['save_character'](chapters[1], 'Hero', updated)
    assert saved[0]['Hero']['tts_engine'] == 'source:Recording'
    assert not (root / chapters[1].get_paragraph_dir(0) / 'hero.wav').exists()


def test_add_missing_audio_regenerates_retired_voice_and_preserves_other_audio(setup_audio):
    audio, record, chapters, root, _ = setup_audio
    chapter = chapters[1]
    audio.invalidate_changed_voice(chapter, 'Hero', record,
        {**record, 'voices': [{'id': 'am_adam', 'strength': 100}]}, book_wide=True)
    helpers = load('voice_audio_test_helpers', 'tests/ui/test_phrase_ipa_regeneration.py')
    chapter.get_phrase = lambda index: chapter.get_xml().find('phrase', index=str(index))
    chapter.save_phrase = Mock()
    chapter.save_timing = Mock()
    def speak(ch, phrase, speaker, filename, **kwargs):
        Path(filename).write_bytes(b'new voice')
        return {'ready': True}
    speak = Mock(side_effect=speak)
    run = helpers.function('src/artifact_editor/phrases/phrases.py', 'generate_all_audio',
        get_wavfile_filename=lambda p, ch: str(root / ch.get_paragraph_dir(0) / p['src']),
        llm=SimpleNamespace(text_2_audio=speak), const=SimpleNamespace(FPS=25,
            COMFY_DIRS={'artifactserver': {'OUTPUT_DIR': str(root)}}),
        wav_pad_to_frame=Mock(), get_wav_duration=lambda _: 2,
        generate_audio=Mock(), recalculate_image_frames=Mock())
    run(chapter, force=False, batch=True)
    assert speak.call_count == 1
    assert speak.call_args.args[2] == 'Old Name'
    assert (root / chapter.get_paragraph_dir(0) / 'hero.wav').read_bytes() == b'new voice'
    assert (root / chapter.get_paragraph_dir(0) / 'other.wav').read_bytes() == b'audio'
    assert chapter.get_xml().find('phrase', index='1')['frames'] == '50'
