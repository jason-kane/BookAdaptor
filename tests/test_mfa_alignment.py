"""Library punctuation must never enter Kaldi's archive specifications."""
from pathlib import Path
import subprocess

import pytest

from artifact_editor.tts.mfa_alignment import align_corpus


def test_alignment_stages_real_audio_outside_punctuated_library(tmp_path, monkeypatch):
    root = tmp_path / 'Robert Burns' / 'A Red, Red Rose' / 'Mariquita, Narrator'
    corpus = root / 'corpus'
    corpus.mkdir(parents=True)
    audio = root / 'chapter.wav'
    audio.write_bytes(b'audio')
    (corpus / 'chapter.wav').symlink_to(audio)
    (corpus / 'chapter.lab').write_text('A red rose')
    monkeypatch.setenv('TMPDIR', str(root))
    commands = []

    def run(command):
        commands.append(command)
        staged, aligned = Path(command[2]), Path(command[5])
        temporary = Path(command[command.index('--temporary_directory') + 1])
        for path in (staged, aligned, temporary):
            assert ',' not in str(path.resolve())
            assert ' ' not in str(path.resolve())
            assert path.is_relative_to('/tmp')
        assert not (staged / 'chapter.wav').is_symlink()
        assert (staged / 'chapter.wav').read_bytes() == b'audio'
        assert (staged / 'chapter.lab').read_text() == 'A red rose'
        aligned.mkdir()
        (aligned / 'chapter.json').write_text('{"tiers": {}}')

    output = root / 'aligned'
    align_corpus(corpus, output, run, threads=8)
    assert (output / 'chapter.json').read_text() == '{"tiers": {}}'
    assert commands[0][commands[0].index('--num_jobs') + 1] == '4'
    assert not Path(commands[0][2]).exists()
    assert audio.read_bytes() == b'audio'


def test_failed_alignment_cleans_scratch_and_preserves_saved_output(tmp_path):
    corpus = tmp_path / 'corpus'
    corpus.mkdir()
    output = tmp_path / 'aligned'
    output.mkdir()
    saved = output / 'chapter.json'
    saved.write_text('previous timings')
    commands = []

    def fail(command):
        commands.append(command)
        raise subprocess.CalledProcessError(1, command)

    with pytest.raises(subprocess.CalledProcessError):
        align_corpus(corpus, output, fail)
    assert saved.read_text() == 'previous timings'
    assert not Path(commands[0][2]).exists()
