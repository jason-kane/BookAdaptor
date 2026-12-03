"""Source locations refer to usable host paths, including archived books."""
from pathlib import Path

import pytest

from artifact_editor.images import source_location


def test_most_specific_bind_mount_wins(tmp_path, monkeypatch):
    source = tmp_path / 'active' / 'Author' / 'Book' / 'source' / 'art.png'
    monkeypatch.setattr(source_location, 'container_mounts', lambda: [
        {'Type': 'bind', 'Destination': str(tmp_path), 'Source': '/host/project'},
        {'Type': 'bind', 'Destination': str(tmp_path / 'active'), 'Source': '/host/library'},
    ])
    original_exists = Path.exists
    monkeypatch.setattr(Path, 'exists', lambda p: True if str(p) == '/.dockerenv' else original_exists(p))
    assert source_location.desktop_path(source) == Path('/host/library/Author/Book/source/art.png')


def test_symlinked_book_uses_storage_mount(tmp_path, monkeypatch):
    storage = tmp_path / 'storage'
    storage.mkdir()
    active = tmp_path / 'active'
    active.symlink_to(storage, target_is_directory=True)
    monkeypatch.setattr(source_location, 'container_mounts', lambda: [
        {'Type': 'bind', 'Destination': str(storage), 'Source': '/media/External'},
    ])
    monkeypatch.setattr(Path, 'exists', lambda p: True)
    assert source_location.desktop_path(active / 'art.png') == Path('/media/External/art.png')


def test_missing_mapping_does_not_offer_container_path(monkeypatch):
    monkeypatch.setattr(Path, 'exists', lambda p: True)
    monkeypatch.setattr(source_location, 'container_mounts', lambda: [])
    with pytest.raises(ValueError, match='no desktop folder mapping'):
        source_location.desktop_path('/active/art.png')
