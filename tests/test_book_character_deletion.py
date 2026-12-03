"""Book deletion works for characters absent from chapter one and preserves other records."""
import ast
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).parents[1] / 'src/artifact_editor/characters'


@pytest.fixture
def catalog(tmp_path):
    chapter = SimpleNamespace(bookdir='Author/Book', chapterdir='Author/Book/chapter/0001')
    constants = SimpleNamespace(LIBRARY_DIR=str(tmp_path))
    scope = dict(os=os, json=json, tempfile=tempfile, const=constants, Path=Path, SimpleNamespace=SimpleNamespace)
    for filename, names in [('characters.py', {'_get_characters_fn', 'save_characters'}),
                            ('deletion.py', {'delete_book_character'})]:
        nodes = [n for n in ast.parse((ROOT / filename).read_text()).body if isinstance(n, ast.FunctionDef) and n.name in names]
        exec(compile(ast.Module(body=nodes, type_ignores=[]), filename, 'exec'), scope)
    root = tmp_path / chapter.bookdir
    root.mkdir(parents=True)
    book = {'CrookedWizard': {'name': 'CrookedWizard'}, 'Jack': {'name': 'Jack Pumpkinhead'}}
    (root / 'characters.json').write_text(json.dumps(book))
    for number, refs in [(1, {'Jack': {'is_global': True}}), (2, {'CrookedWizard': {'is_global': True}, 'Jack': {'is_global': True}})]:
        path = root / 'chapter' / f'{number:04}' / 'characters.json'
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(refs))
    scope['get_all_characters'] = lambda chapter, is_global=False: json.loads((root / 'characters.json').read_text())
    return scope['delete_book_character'], chapter, root, book


def test_deletes_book_only_character_and_removes_all_chapter_references(catalog):
    delete, chapter, root, book = catalog
    assert delete(chapter, 'CrookedWizard')
    assert json.loads((root / 'characters.json').read_text()) == {'Jack': book['Jack']}
    for path in (root / 'chapter').glob('*/characters.json'):
        assert json.loads(path.read_text()) == {'Jack': {'is_global': True}}


def test_unknown_character_changes_nothing(catalog):
    delete, chapter, root, book = catalog
    before = {p: p.read_bytes() for p in root.rglob('*.json')}
    assert not delete(chapter, 'Missing')
    assert {p: p.read_bytes() for p in root.rglob('*.json')} == before


def test_bad_reference_catalog_is_reported_before_any_writes(catalog):
    delete, chapter, root, book = catalog
    path = root / 'chapter/0003/characters.json'
    path.parent.mkdir()
    path.write_text('invalid json')
    before = {p: p.read_bytes() for p in root.rglob('*.json')}
    with pytest.raises(ValueError, match='0003'):
        delete(chapter, 'CrookedWizard')
    assert {p: p.read_bytes() for p in root.rglob('*.json')} == before


@pytest.mark.parametrize('found', [False, True])
def test_database_deletion_is_book_scoped_and_unknown_tags_do_not_commit(found):
    from uuid import uuid4
    from unittest.mock import MagicMock
    from sqlalchemy import select
    from artifact_editor.db.models import Character

    book_id = uuid4()
    records = [object(), object()] if found else []
    db = MagicMock()
    db.scalars.return_value.all.return_value = records
    factory = MagicMock()
    factory.return_value.__enter__.return_value = db
    scope = dict(Session=factory, session=SimpleNamespace(get_engine=lambda: object()),
                 select=select, Character=Character)
    node = next(n for n in ast.parse((ROOT / 'deletion.py').read_text()).body
                if isinstance(n, ast.FunctionDef) and n.name == 'delete_book_character')
    exec(compile(ast.Module(body=[node], type_ignores=[]), 'deletion.py', 'exec'), scope)
    result = scope['delete_book_character'](SimpleNamespace(book_id=book_id), 'Hero')
    assert result is found
    parameters = db.scalars.call_args.args[0].compile().params
    assert book_id in parameters.values() and 'Hero' in parameters.values()
    assert [call.args[0] for call in db.delete.call_args_list] == records
    assert db.commit.call_count == int(found)
