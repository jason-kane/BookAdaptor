"""Resolve renderer names without replacing identities, metadata, or voices."""
import ast
import inspect
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool
from sqlalchemy.schema import CreateSchema, DropSchema

from artifact_editor.db import Base
from artifact_editor.db.models import Author, Book, Chapter, Character


@pytest.fixture(scope='module')
def engine():
    url = os.environ.get('BOOKADAPTOR_TEST_DATABASE_URL')
    if not url:
        pytest.skip('Set BOOKADAPTOR_TEST_DATABASE_URL for PostgreSQL integration tests')
    schema = 'test_character_lookup_' + uuid4().hex
    admin = create_engine(url, isolation_level='AUTOCOMMIT', poolclass=NullPool)
    isolated = create_engine(url, poolclass=NullPool,
                             connect_args={'options': f'-csearch_path={schema}'})
    try:
        with admin.connect() as connection:
            connection.execute(CreateSchema(schema))
        # These tests exercise the current ORM, independently of historical
        # migration backfills that import newer versions of the Character model.
        Base.metadata.create_all(isolated)
        yield isolated
    finally:
        isolated.dispose()
        with admin.connect() as connection:
            connection.execute(DropSchema(schema, cascade=True, if_exists=True))
        admin.dispose()


@pytest.fixture
def lookup():
    # Keep generation imports out of these database/lookup tests.
    path = Path(__file__).parents[1] / 'src/artifact_editor/characters/characters.py'
    names = {'get_character', 'add_character', 'resolve_character_tag',
             'character_names', 'name_to_tag'}
    nodes = [node for node in ast.parse(path.read_text()).body
             if isinstance(node, ast.FunctionDef) and node.name in names]
    scope = dict(inspect=inspect, log=Mock(), Character=Character, Chapter=Chapter,
                 Session=Session, select=select, const=SimpleNamespace(NARRATOR={}),
                 get_all_characters=Mock(return_value={}))
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), 'exec'), scope)
    return scope


@pytest.mark.parametrize('name', [
    'The_Stranger', 'The Stranger', 'the stranger', ' The Stranger ',
    'The Stranger.', 'Hank Morgan', 'Hank_Morgan',
])
def test_renderer_resolves_existing_names_tags_and_aliases(lookup, name):
    record = {'tag': 'The_Stranger', 'name': 'The Stranger', 'aliases': ['Hank Morgan'],
              'description': 'Keep this appearance', 'tts_engine': 'source:reader'}
    lookup['get_all_characters'].return_value = {'The_Stranger': record}
    lookup['add_character'] = Mock(side_effect=AssertionError('must reuse existing identity'))
    assert lookup['get_character'](object(), name) is record


def test_global_names_are_resolved_before_creating(lookup):
    record = {'tag': 'The_Stranger', 'name': 'The Stranger'}
    lookup['get_all_characters'].side_effect = [{}, {'The_Stranger': record}]
    lookup['add_character'] = Mock()
    assert lookup['get_character'](object(), 'The Stranger') is record
    lookup['add_character'].assert_not_called()


def test_exact_tag_wins_and_ambiguous_display_name_does_not_create(lookup):
    records = {tag: {'tag': tag, 'name': 'The Stranger'} for tag in ['First', 'Second']}
    lookup['get_all_characters'].return_value = records
    lookup['add_character'] = Mock()
    assert lookup['get_character'](object(), 'Second') is records['Second']
    with pytest.raises(ValueError, match='Ambiguous character name'):
        lookup['get_character'](object(), 'The Stranger')
    lookup['add_character'].assert_not_called()


def test_unknown_name_creates_canonical_tag_and_empty_name_is_rejected(lookup):
    lookup['add_character'] = Mock(return_value=object())
    chapter = object()
    assert lookup['get_character'](chapter, 'The Stranger') is lookup['add_character'].return_value
    args = lookup['add_character'].call_args.args
    assert args[:2] == (chapter, 'The_Stranger')
    assert args[2]['name'] == 'The Stranger'
    assert args[2]['tag'] == 'The_Stranger'
    lookup['add_character'].reset_mock()
    assert lookup['get_character'](chapter, '') is None
    with pytest.raises(ValueError, match='Invalid character name'):
        lookup['get_character'](chapter, 'Bad(Name')
    lookup['add_character'].assert_not_called()


def test_add_reuses_known_identity_without_opening_write_session(lookup):
    record = {'tag': 'The_Stranger', 'name': 'The Stranger', 'aliases': ['Hank']}
    lookup['get_all_characters'].return_value = {'The_Stranger': record}
    lookup['Session'] = Mock(side_effect=AssertionError('existing record must not be saved'))
    assert lookup['add_character'](object(), 'Hank') is record


@pytest.fixture
def database_lookup(lookup, engine):
    with Session(engine, expire_on_commit=False) as db:
        author = Author(name='Character lookup ' + uuid4().hex)
        book = Book(author=author, title='Test book')
        chapter = Chapter(book=book, number=1)
        db.add(chapter)
        db.commit()
    lookup['session'] = SimpleNamespace(get_engine=lambda: engine)
    return lookup, SimpleNamespace(id=chapter.id, book_id=book.id), engine


def test_creation_returns_persisted_identity_and_voice(database_lookup):
    lookup, chapter, engine = database_lookup
    record = lookup['add_character'](chapter, 'The Stranger', {
        'tag': 'The_Stranger', 'name': 'The Stranger', 'description': 'A traveler',
        'tts_engine': 'source:reader', 'voices': [],
    })
    assert record.id is not None
    assert record.get('tts_engine') == 'source:reader'
    with Session(engine) as db:
        saved = db.get(Character, record.id)
        assert saved.chapter_id == chapter.id
        assert saved.tag == 'The_Stranger'
        assert saved.description == 'A traveler'
        assert saved.tts_engine == 'source:reader'


def test_stale_catalog_conflict_preserves_existing_metadata_and_voice(database_lookup):
    lookup, chapter, engine = database_lookup
    with Session(engine, expire_on_commit=False) as db:
        original = Character(book_id=chapter.book_id, chapter_id=chapter.id,
                             tag='The_Stranger', name='The Stranger', description='Keep me',
                             aliases=['Hank'], attributes={'headshot': 'existing.png'},
                             tts_engine='source:reader')
        db.add(original)
        db.commit()
    # Simulate another worker inserting after the caller read an empty catalog.
    record = lookup['add_character'](chapter, 'The Stranger')
    assert record.id == original.id
    assert record.description == 'Keep me'
    assert record.aliases == ['Hank']
    assert record.get('headshot') == 'existing.png'
    assert record.get('tts_engine') == 'source:reader'


def test_concurrent_creation_reuses_one_row(database_lookup):
    lookup, chapter, engine = database_lookup
    barrier = Barrier(2)
    lookup['get_all_characters'] = lambda *_: (barrier.wait(timeout=10), {})[1]
    with ThreadPoolExecutor(max_workers=2) as pool:
        records = list(pool.map(lambda _: lookup['add_character'](chapter, 'The Stranger'), range(2)))
    assert records[0].id == records[1].id
    with Session(engine) as db:
        saved = db.scalars(select(Character).where(Character.chapter_id == chapter.id)).all()
        assert len(saved) == 1
        assert saved[0].id == records[0].id
