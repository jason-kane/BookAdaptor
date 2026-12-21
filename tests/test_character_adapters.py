"""Character LoRA page: per-adapter samples and removal of obsolete adapters."""
import json
import sys
from types import SimpleNamespace

import pytest


@pytest.fixture
def book(tmp_path, monkeypatch):
    from artifact_editor import cache, loras as catalog_module
    from artifact_editor.characters import adapters, characters
    monkeypatch.setenv('CHAPTER_STORAGE', 'xml')
    lora_dir = tmp_path / 'loras'
    lora_dir.mkdir()
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path), LORA_DIR=str(lora_dir)))
    monkeypatch.setattr(cache, 'r', SimpleNamespace(hgetall=lambda key: {}))
    chapter = SimpleNamespace(bookdir='Writer/Book')
    record = {'name': 'Alice', 'krea2_lora': 'new.safetensors', 'minimax_reference_sheet_lora': 'old.safetensors'}
    updates = []
    monkeypatch.setattr(characters, 'get_book_character', lambda book, tag: record)
    monkeypatch.setattr(characters, 'update_book_character', lambda book, tag, changes: updates.append(changes))
    for index, name in enumerate(('old', 'new', 'other')):
        filename = name + '.safetensors'
        tag = 'Bob' if name == 'other' else 'Alice'
        (lora_dir / filename).write_bytes(b'x')
        (lora_dir / (filename + '.json')).write_text(json.dumps({
            'name': name, 'model': 'krea2', 'bookdir': 'Writer/Book', 'character_tag': tag}))
        run = tmp_path / 'Writer/Book/lora_training' / f'00000000-0000-0000-0000-00000000000{index}'
        (run / 'output').mkdir(parents=True)
        (run / 'draft.json').write_text(json.dumps({
            'id': run.name, 'character_tag': tag, 'filename': filename, 'status': 'complete',
            'completed_at': 1_700_000_000 + index}))
        sheet = adapters.sheet_folder(chapter, tag, filename)
        sheet.mkdir(parents=True)
        if name != 'new':
            (sheet / 'panel-01.png').write_bytes(b'png')
            (sheet / 'sheet.png').write_bytes(b'png')
    return SimpleNamespace(chapter=chapter, lora_dir=lora_dir, root=tmp_path / 'Writer/Book',
                           record=record, updates=updates, adapters=adapters)


def test_entries_list_only_this_characters_adapters_with_samples(book):
    entries = book.adapters.entries(book.chapter, 'Alice', book.record)
    assert [entry['filename'] for entry in entries] == ['new.safetensors', 'old.safetensors']
    assert entries[0]['active'] and entries[0]['sample_version'] is None
    assert entries[1]['sample_version'] and entries[1]['has_sheet'] and entries[1]['trained']
    assert book.adapters.sample_path(book.chapter, 'Alice', 'old.safetensors').name == 'panel-01.png'


def test_delete_removes_unused_adapter_run_and_sheet_only(book):
    book.adapters.delete(book.chapter, 'Alice', 'old.safetensors')
    assert not (book.lora_dir / 'old.safetensors').exists()
    assert not (book.lora_dir / 'old.safetensors.json').exists()
    assert not (book.root / 'lora_training/00000000-0000-0000-0000-000000000000').exists()
    assert not book.adapters.sheet_folder(book.chapter, 'Alice', 'old.safetensors').exists()
    assert (book.lora_dir / 'new.safetensors').exists() and (book.lora_dir / 'other.safetensors').exists()
    assert book.updates == [{'attributes': {'minimax_reference_sheet': '', 'minimax_reference_sheet_lora': '',
                                            'minimax_portrait_sheet': ''}}]


def test_delete_refuses_active_or_foreign_adapters(book):
    with pytest.raises(ValueError, match='in use'):
        book.adapters.delete(book.chapter, 'Alice', 'new.safetensors')
    with pytest.raises(ValueError):
        book.adapters.delete(book.chapter, 'Alice', 'other.safetensors')
    with pytest.raises(ValueError):
        book.adapters.delete(book.chapter, 'Alice', '../loras/new.safetensors')
    assert (book.lora_dir / 'new.safetensors').exists() and (book.lora_dir / 'other.safetensors').exists()
