import io
import json
from pathlib import Path
from types import SimpleNamespace

from PIL import Image
import pytest
from werkzeug.datastructures import FileStorage

from artifact_editor.book import source


def test_single_chapter_recording_ignores_collection_track_and_bitrate(tmp_path):
    book = SimpleNamespace(bookdir=str(tmp_path))
    (tmp_path / 'config.json').write_text(json.dumps({'SINGLE_CHAPTER': True}))
    (tmp_path / 'chapter/0001').mkdir(parents=True)
    directory = tmp_path / 'source/audio/Mariquita'
    directory.mkdir(parents=True)
    audio = directory / 'robertburns_15_myluveredrose_burns_64kb.mp3'
    audio.touch()
    assert source.recording_chapter(tmp_path, audio) == 1
    assert source.inventory(book)[1]['Mariquita'][0]['chapter'] == 1


def test_recording_mapping_keeps_multichapter_and_multiple_file_behavior(tmp_path):
    directory = tmp_path / 'source/audio/Narrator'
    directory.mkdir(parents=True)
    audio = directory / 'chapter_0015.mp3'
    audio.touch()
    assert source.recording_chapter(tmp_path, audio) == 15
    (tmp_path / 'config.json').write_text(json.dumps({'SINGLE_CHAPTER': True}))
    (tmp_path / 'chapter/0001').mkdir(parents=True)
    (directory / 'chapter_0016.mp3').touch()
    assert source.recording_chapter(tmp_path, audio) == 15


def image_upload(name='page.png'):
    stream = io.BytesIO()
    Image.new('RGB', (8, 8), 'blue').save(stream, format='PNG')
    stream.seek(0)
    return FileStorage(stream=stream, filename=name)


def test_uploaded_images_can_be_browsed_and_existing_files_are_preserved(tmp_path):
    book = SimpleNamespace(bookdir=str(tmp_path))
    assert source.upload(book, [image_upload()], 'images') == 1
    assert source.inventory(book) == (['images/page.png'], {})
    assert source.media_path(book, 'images/page.png').is_file()
    with pytest.raises(ValueError, match='already exists'):
        source.upload(book, [image_upload()], 'images')


def test_bad_batch_does_not_publish_its_valid_images(tmp_path):
    book = SimpleNamespace(bookdir=str(tmp_path))
    bad = FileStorage(stream=io.BytesIO(b'not an image'), filename='bad.png')
    with pytest.raises(ValueError, match='not a readable image'):
        source.upload(book, [image_upload(), bad], 'images')
    assert not list((tmp_path / 'source/images').glob('*.png'))


def test_source_paths_cannot_escape_through_traversal_or_symlinks(tmp_path):
    book = SimpleNamespace(bookdir=str(tmp_path / 'book'))
    base = tmp_path / 'book/source'
    base.mkdir(parents=True)
    outside = tmp_path / 'private.png'
    outside.write_bytes(b'secret')
    (base / 'link.png').symlink_to(outside)
    for name in ('../../private.png', str(outside), 'link.png'):
        with pytest.raises(ValueError, match='not found'):
            source.media_path(book, name)
    for voice in ('../other', '/tmp', 'a/b', '..'):
        with pytest.raises(ValueError):
            source.voice_name(voice)


def test_recordings_are_grouped_by_narrator_and_chapter(tmp_path):
    book = SimpleNamespace(bookdir=str(tmp_path))
    directory = tmp_path / 'source/audio/Paul Harvey'
    directory.mkdir(parents=True)
    (directory / 'marvelous_land_of_oz_24_baum.mp3').touch()
    (directory / 'chapter_0001.wav').touch()
    _, voices = source.inventory(book)
    assert [x['chapter'] for x in voices['Paul Harvey']] == [1, 24]


def test_real_audio_upload_assigns_an_explicit_chapter(tmp_path):
    import wave
    stream = io.BytesIO()
    with wave.open(stream, 'wb') as output:
        output.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
        output.writeframes(b'\x00\x10' * 1600)
    stream.seek(0)
    book = SimpleNamespace(bookdir=str(tmp_path))
    source.upload(book, [FileStorage(stream=stream, filename='reading.wav')], 'audio', 'Paul Harvey', '3')
    assert source.inventory(book)[1]['Paul Harvey'][0]['chapter'] == 3


def test_citations_roundtrip_per_file_and_can_be_cleared(tmp_path):
    book = SimpleNamespace(bookdir=str(tmp_path))
    source.upload(book, [image_upload()], 'images')
    audio = tmp_path / 'source/audio/Reader/page.wav'
    audio.parent.mkdir(parents=True)
    audio.touch()
    values = {key: f' Crédit {label} ' for key, label in source.CITATION_FIELDS}
    values['show_citation'] = 'true'
    source.save_citation(book, 'images/page.png', values)
    saved = source.citation(book, 'images/page.png')
    assert saved['artist'] == 'Crédit Artist'
    assert saved['show_citation'] is True
    assert source.citation(book, 'audio/Reader/page.wav')['artist'] == ''
    source.save_citation(book, 'audio/Reader/page.wav', values)
    assert source.citation(book, 'audio/Reader/page.wav')['show_citation'] is False
    source.save_citation(book, 'images/page.png', {})
    assert not any(source.citation(book, 'images/page.png').values())
    assert source.citation(book, 'audio/Reader/page.wav')['artist'] == 'Crédit Artist'
    assert source.inventory(book) == (['images/page.png'], {'Reader': [
        {'path': 'audio/Reader/page.wav', 'name': 'page.wav', 'chapter': None}]})


def test_citations_reject_outside_paths_and_non_media(tmp_path):
    book = SimpleNamespace(bookdir=str(tmp_path / 'book'))
    base = tmp_path / 'book/source'
    base.mkdir(parents=True)
    (tmp_path / 'outside.png').touch()
    (base / 'link.png').symlink_to(tmp_path / 'outside.png')
    (base / 'timings.json').write_text('{}')
    for name in ('../../outside.png', 'link.png', 'missing.png', 'timings.json'):
        with pytest.raises(ValueError):
            source.save_citation(book, name, {'artist': 'A'})
    assert not (base / '.citations').exists()


def test_citation_overlay_visibility_and_bottom_right_position():
    from artifact_editor.images.citation import overlay
    canvas = Image.new('RGB', (640, 480), 'blue')
    overlay(canvas, {'artist': 'Reader', 'show_citation': False})
    assert canvas.getpixel((630, 470)) == (0, 0, 255)
    overlay(canvas, {'artist': 'Artist', 'title': 'Artwork', 'show_citation': True})
    assert canvas.getpixel((630, 470)) == (255, 255, 255)
    assert canvas.getpixel((10, 10)) == (0, 0, 255)


def test_audio_cast_credits_roundtrip_and_survive_other_citation_edits(tmp_path):
    book = SimpleNamespace(bookdir=str(tmp_path))
    audio = tmp_path / 'source/audio/Ensemble/chapter_01.mp3'
    audio.parent.mkdir(parents=True)
    audio.touch()
    name = 'audio/Ensemble/chapter_01.mp3'
    text = 'Narrator: Reader One\nTownsperson: Reader Two\nTownsperson: Reader Three'
    source.save_citation(book, name, {'artist': 'Ensemble', 'cast': text})
    credits = source.citation(book, name)
    assert credits['cast'] == [
        {'character': 'Narrator', 'performer': 'Reader One'},
        {'character': 'Townsperson', 'performer': 'Reader Two'},
        {'character': 'Townsperson', 'performer': 'Reader Three'},
    ]
    assert credits['cast_text'] == text
    source.save_citation(book, name, {'artist': 'Updated ensemble'})
    assert source.citation(book, name)['cast_text'] == text
    with pytest.raises(ValueError, match='Character: Performer'):
        source.save_citation(book, name, {'cast': 'invalid credit'})
    assert source.citation(book, name)['cast_text'] == text
    source.save_citation(book, name, {'cast': ''})
    assert source.citation(book, name)['cast'] == []


def test_root_owned_book_uses_nearest_nonroot_library_owner(tmp_path, monkeypatch):
    bookdir = tmp_path / 'Writer' / 'Book'
    bookdir.mkdir(parents=True)
    real_stat = Path.stat
    def ownership(path, *args, **kwargs):
        if path == bookdir:
            return SimpleNamespace(st_uid=0, st_gid=0)
        if path == bookdir.parent:
            return SimpleNamespace(st_uid=1234, st_gid=2345)
        return real_stat(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'stat', ownership)
    owner = source.source_owner(SimpleNamespace(bookdir=str(bookdir)))
    assert (owner.st_uid, owner.st_gid) == (1234, 2345)


def test_source_directory_preparation_repairs_existing_root_owned_parents(tmp_path, monkeypatch):
    book = SimpleNamespace(bookdir=str(tmp_path))
    alignment = tmp_path / 'source/audio/Reader/alignment'
    alignment.mkdir(parents=True)
    from unittest.mock import Mock
    chown = Mock()
    real_stat = Path.stat
    root_stat = real_stat(alignment)
    def ownership(path, *args, **kwargs):
        info = real_stat(path, *args, **kwargs)
        if path.is_relative_to(tmp_path / 'source'):
            values = list(info)
            values[4] = 0
            values[5] = 0
            return type(root_stat)(values)
        return info
    monkeypatch.setattr(Path, 'stat', ownership)
    monkeypatch.setattr(source, 'source_owner', lambda _: SimpleNamespace(st_uid=1234, st_gid=2345))
    monkeypatch.setattr(source.os, 'geteuid', lambda: 0)
    monkeypatch.setattr(source.os, 'chown', chown)
    source.prepare_source_directory(book, alignment)
    assert {call.args for call in chown.call_args_list} == {
        (path, 1234, 2345) for path in [alignment, alignment.parent, alignment.parent.parent, tmp_path / 'source']}
    with pytest.raises(ValueError, match='outside'):
        source.prepare_source_directory(book, tmp_path / 'elsewhere')


def test_alignment_submission_repairs_private_root_config_without_opening_permissions(tmp_path, monkeypatch):
    from unittest.mock import Mock
    book = SimpleNamespace(bookdir=str(tmp_path), author=SimpleNamespace(name='Writer'), title='Book')
    config = tmp_path / 'config.json'
    config.write_text('{}')
    config.chmod(0o600)
    real_stat = Path.stat
    def ownership(path, *args, **kwargs):
        info = real_stat(path, *args, **kwargs)
        if path == config:
            values = list(info)
            values[4] = 0
            values[5] = 0
            return type(info)(values)
        return info
    monkeypatch.setattr(Path, 'stat', ownership)
    monkeypatch.setattr(source, 'inventory', lambda _: ([], {'Reader': [{'chapter': 1}]}))
    monkeypatch.setattr(source, 'prepare_source_directory', Mock())
    monkeypatch.setattr(source, 'source_owner', lambda _: SimpleNamespace(st_uid=1234, st_gid=2345))
    monkeypatch.setattr(source.os, 'geteuid', lambda: 0)
    chown = Mock()
    monkeypatch.setattr(source.os, 'chown', chown)
    client = Mock()
    client.eval.return_value = 1
    job = source.enqueue(client, book, 'Reader')
    assert job['state'] == 'queued'
    chown.assert_called_once_with(config, 1234, 2345)
    assert config.stat().st_mode & 0o777 == 0o600


def test_alignment_submission_starts_stopped_worker_and_queues_during_startup(tmp_path, monkeypatch):
    from unittest.mock import Mock
    import worker_startup
    book = SimpleNamespace(bookdir=str(tmp_path), author=SimpleNamespace(name='Writer'), title='Book')
    monkeypatch.setattr(source, 'inventory', lambda _: ([], {'Reader': [{'chapter': 1}]}))
    monkeypatch.setattr(source, 'prepare_source_directory', Mock())
    start = Mock()
    monkeypatch.setattr(worker_startup, 'ensure_worker_services', start)
    client = Mock()
    client.exists.return_value = False
    client.eval.return_value = 1
    assert source.enqueue(client, book, 'Reader')['state'] == 'queued'
    start.assert_called_once_with(aligner_only=True)
    client.eval.assert_called_once()
    start.side_effect = RuntimeError('offline')
    client.eval.reset_mock()
    import pytest
    with pytest.raises(ValueError, match='Unable to start the timing worker'):
        source.enqueue(client, book, 'Reader')
    client.eval.assert_not_called()
