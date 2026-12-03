from array import array
import copy
import json
import math
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import wave

import pytest

from artifact_editor.tts.focused_alignment import BOUNDARY_ERROR, DRIFT_ERROR, refine_gaps, retry_windows
from artifact_editor.tts.gap_audio import RATE, apply_fallback, center_audio
from artifact_editor.tts.source_audio import extract, fingerprint


def silence(seconds):
    return array('h', [0]) * round(seconds * RATE)


def tone(seconds):
    return array('h', (round(5000 * math.sin(i * 2 * math.pi * 440 / RATE))
                       for i in range(round(seconds * RATE))))


def write_wav(path, samples):
    with wave.open(str(path), 'wb') as output:
        output.setparams((1, 2, RATE, 0, 'NONE', 'not compressed'))
        output.writeframes(samples.tobytes())


def read_pcm(path):
    with wave.open(str(path), 'rb') as clip:
        assert (clip.getnchannels(), clip.getsampwidth(), clip.getframerate()) == (1, 2, RATE)
        return array('h', clip.readframes(clip.getnframes()))


def test_edge_silence_is_trimmed_and_centered_without_removing_internal_pauses(tmp_path):
    source, target = tmp_path / 'source.wav', tmp_path / 'centered.wav'
    write_wav(source, silence(1) + tone(.25) + silence(.5) + tone(.25) + silence(3))
    metadata = center_audio(source, target, 5)
    samples = read_pcm(target)
    assert len(samples) == 5 * RATE
    assert metadata['silence_before'] == pytest.approx(metadata['silence_after'], abs=1 / RATE)
    assert metadata['content_duration'] == pytest.approx(1.1)
    assert not any(samples[:round(1.9 * RATE)])
    assert any(samples[round(2.05 * RATE):round(2.2 * RATE)])
    assert not any(samples[round(2.3 * RATE):round(2.7 * RATE)])
    assert any(samples[round(2.8 * RATE):round(2.95 * RATE)])
    assert not any(samples[round(3.1 * RATE):])


def test_an_all_silent_fragment_still_fills_the_original_gap(tmp_path):
    source, target = tmp_path / 'silence.wav', tmp_path / 'assigned.wav'
    write_wav(source, silence(4))
    metadata = center_audio(source, target, 4)
    assert metadata['content_duration'] == 0
    assert metadata['silence_before'] == metadata['silence_after'] == 2
    assert len(read_pcm(target)) == 4 * RATE


def test_quiet_speech_is_not_discarded_as_silence(tmp_path):
    source, target = tmp_path / 'quiet.wav', tmp_path / 'assigned.wav'
    quiet = array('h', (round(value / 200) for value in tone(1)))
    write_wav(source, silence(1) + quiet + silence(3))
    metadata = center_audio(source, target, 5)
    assert metadata['content_duration'] == pytest.approx(1.1)
    assert any(read_pcm(target)[2 * RATE:3 * RATE])


@pytest.mark.parametrize('drift', [False, True])
def test_failed_or_drifting_alignment_assigns_playable_gap_audio_and_caches_it(tmp_path, monkeypatch, drift):
    book = tmp_path / 'Writer/Book'
    root = book / 'source/audio/Paul Harvey'
    output = root / 'alignment'
    output.mkdir(parents=True)
    original = root / 'chapter.mp3'
    write_wav(original, tone(2) + silence(1) + tone(1) + silence(3) + tone(2))
    stat = original.stat()
    data = {'voice': 'Paul Harvey', 'audio': 'source/audio/Paul Harvey/chapter.mp3',
        'audio_sha256': fingerprint(original), 'audio_size': stat.st_size,
        'audio_mtime_ns': stat.st_mtime_ns, 'duration': 9, 'phrases': {
            'a': {'tokens': ['he', 'waited'], 'start': 0, 'end': 2},
            'b': {'tokens': ['she', 'crossed', 'the', 'room'], 'error': DRIFT_ERROR if drift else BOUNDARY_ERROR},
            'c': {'tokens': ['he', 'smiled'], 'start': 7, 'end': 9}},
        'words': [{'text': 'chapter', 'start': 0, 'end': 1}]}
    baseline = copy.deepcopy(data)
    def run(command):
        command = list(map(str, command))
        if command[0] == 'mfa':
            assert not drift, 'Drift assignment unnecessarily launched MFA'
            raise subprocess.CalledProcessError(1, command)
        subprocess.run(command, check=True, capture_output=True)
    def save(path, value):
        path.write_text(json.dumps(value))
    refine_gaps({1: data}, book, output, {1}, run, save, retry=True)
    assigned = data['phrases']['b']
    assert assigned['match_type'] == 'gap_audio' and 'error' not in assigned
    assert (assigned['start'], assigned['end']) == (2, 7)
    assert assigned['fallback_audio']['silence_before'] == pytest.approx(1.95)
    assert data['phrases']['a'] == baseline['phrases']['a']
    assert data['phrases']['c'] == baseline['phrases']['c']
    assert data['words'] == baseline['words']
    # Cached fallback assignments require neither ASR nor another MFA process.
    cached = copy.deepcopy(baseline)
    def no_process(command):
        pytest.fail('Cached assignment launched a process')
    refine_gaps({1: cached}, book, output, {1}, no_process, save, retry=False)
    assert cached['phrases']['b'] == assigned
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path)))
    (output / '0001.json').write_text(json.dumps(data))
    chapter = SimpleNamespace(bookdir='Writer/Book', number=1)
    phrase = SimpleNamespace(get=lambda key: 'b' if key == 'id' else None,
                             get_text=lambda _: 'she crossed the room')
    destination = tmp_path / 'playback.wav'
    extract(chapter, phrase, destination, 'Paul Harvey')
    assert read_pcm(destination) == read_pcm(book / assigned['fallback_audio']['path'])
    # Multiple text slices cover the complete padded gap without duplicating or
    # losing sound, and put internal boundaries within the speech, not padding.
    split = copy.deepcopy(baseline)
    split['phrases']['b']['tokens'] = ['she']
    split['phrases']['b2'] = {'tokens': ['crossed', 'the', 'room'], 'error': BOUNDARY_ERROR}
    plan = dict(retry_windows(baseline, 'Book', 'Writer')[0], keys=['b', 'b2'])
    assert apply_fallback(split, plan, assigned['fallback_audio'], book)
    first, second = split['phrases']['b'], split['phrases']['b2']
    assert first['end'] == second['start']
    assert first['fallback_audio']['end'] == second['fallback_audio']['start']
    assert 1.95 < first['fallback_audio']['end'] < 3.05
    asset = book / assigned['fallback_audio']['path']
    asset.write_bytes(b'corrupted')
    with pytest.raises(ValueError, match='gap audio is missing or changed'):
        extract(chapter, phrase, destination, 'Paul Harvey')
