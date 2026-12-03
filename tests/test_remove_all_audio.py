"""Audio removal stays within one chapter and leaves story and visual assets intact."""
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

from bs4 import BeautifulSoup
import pytest


@pytest.fixture
def removal(tmp_path, monkeypatch):
    path = Path(__file__).parents[1] / 'src/artifact_editor/chapter/timeline.py'
    spec = importlib.util.spec_from_file_location('artifact_editor.chapter.audio_removal_timeline', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    video, steps = Mock(), Mock()
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path)))
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.media_invalidation',
                        SimpleNamespace(invalidate_chapter_video=video, _invalidate_steps=steps))
    root = tmp_path / 'book/chapter/0029'
    directory = root / 'paragraphs/0'
    directory.mkdir(parents=True)
    soup = BeautifulSoup('''<chapter><paragraph index="0"><image index="1" src="picture.png" animated_src="movie.mp4"/>
        <phrase index="0" src="narration.wav" duration="2" frames="50" speaker="Fox" pronunciation_override="keep" audio_generation_id="old">Keep these words.</phrase>
        <silence index="0" duration="1" frames="25"/>
        <phrase index="1" type="dinkus" src="ph_1_0.75.wav" duration="0.75" frames="19">*</phrase>
        </paragraph></chapter>''', 'xml')
    for name in ('narration.wav', 'narration.wav.pronunciation', 'ph_old.wav', 'ph_1_0.75.wav', 'picture.png', 'movie.mp4'):
        (directory / name).touch()
    for name in ('audio.wav', 'audio_cache.json'):
        (root / name).touch()
    chapter = SimpleNamespace(chapterdir='book/chapter/0029', get_xml=lambda: soup,
                              get_paragraph_dir=lambda _: 'book/chapter/0029/paragraphs/0', save_phrases=Mock())
    return module, chapter, root, directory, video, steps


def test_removes_generated_speech_and_cache_preserving_text_speakers_and_visuals(removal):
    module, chapter, root, directory, video, steps = removal
    image = str(chapter.get_xml().image)
    silence = str(chapter.get_xml().silence)
    module.remove_all_audio(chapter)
    assert sorted(p.name for p in directory.iterdir()) == ['movie.mp4', 'picture.png']
    assert not (root / 'audio.wav').exists()
    assert not (root / 'audio_cache.json').exists()
    phrase = chapter.get_xml().phrase
    assert phrase.get_text() == 'Keep these words.'
    assert phrase['speaker'] == 'Fox' and phrase['pronunciation_override'] == 'keep'
    assert 'src' not in phrase.attrs and 'duration' not in phrase.attrs and phrase['frames'] == '0'
    assert 'audio_generation_id' not in phrase.attrs
    assert chapter.get_xml().find('phrase', type='dinkus')['duration'] == '0.75'
    assert str(chapter.get_xml().image) == image
    assert str(chapter.get_xml().silence) == silence
    chapter.save_phrases.assert_called_once()
    video.assert_called_once_with(chapter)
    steps.assert_called_once_with(chapter, {'chapter_missing_audio'})


def test_rejects_outside_paragraph_before_removing_any_files(removal):
    module, chapter, _, directory, video, _ = removal
    chapter.get_paragraph_dir = lambda _: 'another-book'
    with pytest.raises(ValueError, match='inside this chapter'):
        module.remove_all_audio(chapter)
    assert (directory / 'narration.wav').exists()
    chapter.save_phrases.assert_not_called()
    video.assert_not_called()
