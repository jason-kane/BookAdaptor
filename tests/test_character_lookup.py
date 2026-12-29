"""Resolve renderer names without replacing identities, metadata, or voices."""
import ast
import inspect
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, insert, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool
from sqlalchemy.schema import CreateSchema, DropSchema

from artifact_editor.db import Base
from artifact_editor.db.models import (
    Author, Book, Chapter, Character, ElevenLabsVoice, Paragraph, Phrase, TimelineKind,
)
from artifact_editor.characters.consolidation import (
    consolidate_book_characters, import_legacy_book_characters, merge_book_character_rows,
)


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
def legacy_migration_engine():
    url = os.environ.get('BOOKADAPTOR_TEST_DATABASE_URL')
    if not url:
        pytest.skip('Set BOOKADAPTOR_TEST_DATABASE_URL for PostgreSQL migration tests')
    schema = 'test_character_migration_' + uuid4().hex
    admin = create_engine(url, isolation_level='AUTOCOMMIT', poolclass=NullPool)
    isolated = create_engine(url, poolclass=NullPool,
                             connect_args={'options': f'-csearch_path={schema}'})
    try:
        with admin.connect() as connection:
            connection.execute(CreateSchema(schema))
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
             'character_names', 'name_to_tag', '_book_id_for',
             'get_book_catalog', 'create_book_character'}
    names.update({'update_book_character', '_merge_nested_dict'})
    names.add('extract_characters')
    nodes = [node for node in ast.parse(path.read_text()).body
             if isinstance(node, ast.FunctionDef) and node.name in names]
    scope = dict(inspect=inspect, log=Mock(), Author=Author, Book=Book,
                 Character=Character, Chapter=Chapter,
                 Session=Session, select=select, const=SimpleNamespace(NARRATOR={}),
                 insert=insert,
                 get_book_catalog=Mock(return_value={}),
                 get_book_character=Mock(return_value=None),
                 llm=SimpleNamespace(json_prompt=Mock()), json=json,
                 session=SimpleNamespace(get_engine=Mock()))
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), 'exec'), scope)
    return scope


@pytest.mark.parametrize('name', [
    'The_Stranger', 'The Stranger', 'the stranger', ' The Stranger ',
    'The Stranger.', 'Hank Morgan', 'Hank_Morgan',
])
def test_renderer_resolves_existing_names_tags_and_aliases(lookup, name):
    record = {'tag': 'The_Stranger', 'name': 'The Stranger', 'aliases': ['Hank Morgan'],
              'description': 'Keep this appearance', 'tts_engine': 'source:reader'}
    lookup['get_book_character'].return_value = record
    lookup['add_character'] = Mock(side_effect=AssertionError('must reuse existing identity'))
    assert lookup['get_character'](object(), name) is record


def test_book_lookup_does_not_fall_back_to_global_catalog(lookup):
    record = {'tag': 'The_Stranger', 'name': 'The Stranger'}
    lookup['get_book_character'].return_value = None
    lookup['add_character'] = Mock()
    assert lookup['get_character'](object(), 'The Stranger') is None
    lookup['add_character'].assert_not_called()


def test_exact_tag_wins_and_ambiguous_display_name_does_not_create(lookup):
    records = {tag: {'tag': tag, 'name': 'The Stranger'} for tag in ['First', 'Second']}
    lookup['get_book_character'].side_effect = lambda _chapter, name: records.get(name)
    lookup['add_character'] = Mock()
    assert lookup['get_character'](object(), 'Second') is records['Second']
    assert lookup['get_character'](object(), 'The Stranger') is None
    lookup['add_character'].assert_not_called()


def test_unknown_name_lookup_is_side_effect_free(lookup):
    lookup['add_character'] = Mock(side_effect=AssertionError('lookup must not create'))
    assert lookup['get_character'](object(), 'The Stranger') is None
    assert lookup['get_character'](object(), '') is None
    assert lookup['get_character'](object(), 'Bad(Name') is None
    lookup['add_character'].assert_not_called()


def test_add_reuses_known_identity_without_opening_write_session(lookup):
    record = {'tag': 'The_Stranger', 'name': 'The Stranger', 'aliases': ['Hank']}
    lookup['get_book_catalog'] = Mock(return_value={'The_Stranger': record})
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
        assert saved.book_id == chapter.book_id
        assert saved.tag == 'The_Stranger'
        assert saved.description == 'A traveler'
        assert saved.tts_engine == 'source:reader'


def test_stale_catalog_conflict_preserves_existing_metadata_and_voice(database_lookup):
    lookup, chapter, engine = database_lookup
    with Session(engine, expire_on_commit=False) as db:
        original = Character(book_id=chapter.book_id,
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
    lookup['get_book_catalog'] = lambda *_: (barrier.wait(timeout=10), {})[1]
    with ThreadPoolExecutor(max_workers=2) as pool:
        records = list(pool.map(lambda _: lookup['add_character'](chapter, 'The Stranger'), range(2)))
    assert records[0].id == records[1].id
    with Session(engine) as db:
        saved = db.scalars(select(Character).where(Character.book_id == chapter.book_id)).all()
        assert len(saved) == 1
        assert saved[0].id == records[0].id


def test_book_catalog_isolated_and_lookup_is_read_only(database_lookup):
    lookup, chapter, engine = database_lookup
    with Session(engine) as db:
        book_character = Character(book_id=chapter.book_id, tag='Ada', name='Ada',
                                   description='Book identity')
        db.add(book_character)
        db.commit()
        book_character_id = book_character.id

    lookup['session'].get_engine.return_value = engine
    lookup['get_book_character'] = lambda book, name: lookup['get_book_catalog'](book).get(name)
    catalog = lookup['get_book_catalog'](chapter)
    assert list(catalog) == ['Ada']
    assert lookup['get_book_character'](chapter, 'Ada').id == book_character_id
    assert lookup['get_book_character'](chapter, 'missing') is None
    assert lookup['get_book_catalog'](SimpleNamespace(author='missing', title='missing')) == {}
    with Session(engine) as db:
        assert db.get(Character, book_character_id) is not None
        assert len(db.scalars(select(Character).where(Character.book_id == chapter.book_id)).all()) == 1


def test_book_creation_round_trip_and_duplicate_race(database_lookup):
    lookup, chapter, engine = database_lookup
    lookup['session'].get_engine.return_value = engine
    barrier = Barrier(2)
    original_insert = insert

    def synchronized_insert(model):
        statement = original_insert(model)
        if model is Character:
            barrier.wait(timeout=10)
        return statement

    lookup['insert'] = synchronized_insert
    with ThreadPoolExecutor(max_workers=2) as pool:
        records = list(pool.map(
            lambda _: lookup['create_book_character'](chapter, 'Mombi', {
                'tag': 'Mombi', 'name': 'Mombi', 'description': 'A witch',
                'tts_engine': 'kokoro', 'voices': [],
            }), range(2)))
    assert records[0].id == records[1].id
    with Session(engine) as db:
        rows = db.scalars(select(Character).where(
            Character.book_id == chapter.book_id, Character.tag == 'Mombi')).all()
        assert len(rows) == 1
        assert rows[0].description == 'A witch'


def test_targeted_updates_preserve_other_fields_and_nested_attributes(database_lookup):
    lookup, chapter, engine = database_lookup
    lookup['session'].get_engine.return_value = engine
    lookup['get_book_character'] = lambda book, name: lookup['get_book_catalog'](book).get(name)
    record = lookup['create_book_character'](chapter, 'Ada', {
        'tag': 'Ada', 'name': 'Ada', 'description': 'Baseline',
        'attributes': {'profile': {'color': 'blue', 'role': 'queen'}}})
    lookup['update_book_character'](chapter, 'Ada', {
        'attributes': {'profile': {'color': 'green'}}, 'age': 'old'})
    lookup['update_book_character'](chapter, 'Ada', {'gender': 'female'})
    with Session(engine) as db:
        saved = db.get(Character, record.id)
        assert saved.description == 'Baseline'
        assert saved.age == 'old'
        assert saved.gender == 'female'
        assert saved.attributes['profile'] == {'color': 'green', 'role': 'queen'}


def test_voice_settings_survive_engine_switches(database_lookup):
    from artifact_editor.db.voices import read_voice

    lookup, chapter, engine = database_lookup
    lookup['session'].get_engine.return_value = engine
    lookup['get_book_character'] = lambda book, name: lookup['get_book_catalog'](book).get(name)
    with Session(engine) as db:
        db.add(ElevenLabsVoice(voice_id='test-voice', name='Test voice', enabled=True))
        db.commit()
    character = lookup['create_book_character'](chapter, 'Voice test', {
        'tag': 'Voice_test', 'name': 'Voice test', 'tts_engine': 'kokoro',
        'voice_gender': 'female', 'voice_language': 'en-us', 'voice_accent': 'american',
        'voices': [{'id': 'af_bella', 'strength': 0.65}, {'id': 'af_sarah', 'strength': 0.35}],
    })
    lookup['update_book_character'](chapter, 'Voice_test', {
        'tts_engine': 'elevenlabs', 'elevenlabs_voice_id': 'test-voice',
        'elevenlabs_model_id': 'eleven_v4', 'elevenlabs_stability': 0.4,
        'elevenlabs_similarity_boost': 0.8,
    })
    lookup['update_book_character'](chapter, 'Voice_test', {'tts_engine': 'source:Solo'})
    with Session(engine) as db:
        saved = db.get(Character, character.id)
        voice = read_voice(saved)
        assert voice['tts_engine'] == 'source:Solo'
        assert voice['voices'] == [{'id': 'af_bella', 'strength': 0.65},
                                   {'id': 'af_sarah', 'strength': 0.35}]
        assert voice['voice_gender'] == 'female'
        assert voice['elevenlabs_voice_id'] == 'test-voice'
        assert voice['elevenlabs_stability'] == 0.4
        assert voice['elevenlabs_similarity_boost'] == 0.8


def test_kokoro_filter_and_blend_updates_preserve_each_other(database_lookup):
    lookup, chapter, engine = database_lookup
    lookup['session'].get_engine.return_value = engine
    character = lookup['create_book_character'](chapter, 'Voice test')
    filtered = lookup['update_book_character'](chapter, character.tag, {
        'voice_gender': 'female', 'voice_language': 'english', 'voice_accent': 'american',
    })
    assert filtered['voices'] == []
    lookup['update_book_character'](chapter, character.tag, {
        'voices': [{'id': 'af_bella', 'strength': 25}],
    })
    filtered = lookup['update_book_character'](chapter, character.tag, {'voice_accent': 'british'})
    assert filtered['voices'] == [{'id': 'af_bella', 'strength': 25}]
    blended = lookup['update_book_character'](chapter, character.tag, {
        'voices': [*filtered['voices'], {'id': 'bf_alice', 'strength': 50}],
    })
    assert (blended['voice_gender'], blended['voice_language'], blended['voice_accent']) == (
        'female', 'english', 'british',
    )
    assert blended['voices'] == [
        {'id': 'af_bella', 'strength': 25}, {'id': 'bf_alice', 'strength': 50},
    ]


def test_final_schema_consolidation_is_repeatable(database_lookup):
    _, chapter, engine = database_lookup
    with Session(engine) as db:
        record = Character(book_id=chapter.book_id, tag='Dorothy', name='Dorothy')
        db.add(record)
        db.commit()
        report = consolidate_book_characters(db, chapter.book_id)
        db.commit()
        assert report == {'merged': [], 'conflicts': []}
        assert db.get(Character, record.id) is not None


def test_legacy_import_dry_run_real_import_and_repeat(tmp_path, database_lookup):
    _, chapter, engine = database_lookup
    root = tmp_path / 'book'
    (root / 'chapter' / '0001').mkdir(parents=True)
    (root / 'chapter' / '0001' / 'characters.json').write_text(
        '{"Ada": {"name": "Ada", "description": "", "alias": ["Countess"]}}')
    global_catalog = tmp_path / 'global.json'
    global_catalog.write_text(
        '{"Ada": {"name": "Ada", "description": "A clever girl"}, '
        '"Unreferenced": {"name": "Nobody"}}')
    with Session(engine) as db:
        preview = import_legacy_book_characters(db, chapter.book_id, root,
                                                global_catalog=global_catalog, dry_run=True)
        assert preview['created'] == ['Ada']
    with Session(engine) as db:
        assert db.scalars(select(Character).where(Character.book_id == chapter.book_id)).all() == []
        result = import_legacy_book_characters(db, chapter.book_id, root,
                                               global_catalog=global_catalog)
        db.commit()
        assert result['created'] == ['Ada']
        character = db.scalar(select(Character).where(Character.book_id == chapter.book_id,
                                                      Character.tag == 'Ada'))
        assert character.description == 'A clever girl'
        assert character.aliases == ['Countess']
        assert character.attributes['character_import_provenance']
        assert db.scalar(select(Character).where(Character.tag == 'Unreferenced')) is None
        repeated = import_legacy_book_characters(db, chapter.book_id, root,
                                                 global_catalog=global_catalog)
        db.commit()
        assert repeated['created'] == []
        assert repeated['conflicts'] == []


def test_persistent_merge_redirects_phrase_reference(database_lookup):
    _, chapter, engine = database_lookup
    with Session(engine) as db:
        target = Character(book_id=chapter.book_id, tag='Dorothy', name='Dorothy')
        source = Character(book_id=chapter.book_id, tag='Doro', name='Dorothy Gale',
                           description='A traveler')
        db.add_all([target, source])
        db.flush()
        paragraph = Paragraph(chapter_id=chapter.id, position=0)
        db.add(paragraph)
        db.flush()
        phrase = Phrase(chapter_id=chapter.id, paragraph_id=paragraph.id,
                        kind=TimelineKind.PHRASE, position=0, text='She went home.',
                        speaker_id=source.id, speaker_source='Doro')
        db.add(phrase)
        db.commit()
        target_id, source_id, phrase_id = target.id, source.id, phrase.id
        _, conflicts = merge_book_character_rows(db, chapter.book_id, 'Doro', 'Dorothy')
        db.commit()
        assert conflicts['name'] == ['Dorothy', 'Dorothy Gale']
        saved = db.get(Character, target_id)
        saved_phrase = db.get(Phrase, phrase_id)
        assert saved.name == 'Dorothy'
        assert saved.description == 'A traveler'
        assert 'Dorothy Gale' in saved.aliases
        assert db.get(Character, source_id) is None
        assert saved_phrase.speaker_id == target_id
        assert saved_phrase.speaker_source == 'Dorothy'


def test_persistent_delete_clears_fk_and_does_not_restore_record(database_lookup):
    lookup, chapter, engine = database_lookup
    deletion_path = Path(__file__).parents[1] / 'src/artifact_editor/characters/deletion.py'
    delete_node = next(node for node in ast.parse(deletion_path.read_text()).body
                       if isinstance(node, ast.FunctionDef) and node.name == 'delete_book_character')
    delete_scope = {
        '_book_id_for': lookup['_book_id_for'], 'Session': Session,
        'Book': Book, 'Character': Character, 'select': select,
        'session': SimpleNamespace(get_engine=lambda: engine),
    }
    exec(compile(ast.Module(body=[delete_node], type_ignores=[]), str(deletion_path), 'exec'), delete_scope)

    with Session(engine) as db:
        character = Character(book_id=chapter.book_id, tag='Gone', name='Gone')
        db.add(character)
        db.flush()
        paragraph = Paragraph(chapter_id=chapter.id, position=0)
        db.add(paragraph)
        db.flush()
        phrase = Phrase(chapter_id=chapter.id, paragraph_id=paragraph.id,
                        kind=TimelineKind.PHRASE, position=0, text='Gone spoke.',
                        speaker_id=character.id, speaker_source='Gone')
        db.add(phrase)
        db.commit()
        phrase_id = phrase.id
        character_id = character.id
    assert delete_scope['delete_book_character'](chapter, 'Gone') is True
    with Session(engine) as db:
        assert db.get(Character, character_id) is None
        assert db.get(Phrase, phrase_id).speaker_id is None
        assert 'Gone' in db.get(Book, chapter.book_id).settings['deleted_character_tags']
    lookup['session'].get_engine.return_value = engine
    lookup['create_book_character'](chapter, 'Gone', {'tag': 'Gone', 'name': 'Gone again'})
    with Session(engine) as db:
        assert 'Gone' not in db.get(Book, chapter.book_id).settings['deleted_character_tags']


def test_missing_character_extraction_creates_book_record_explicitly(database_lookup):
    lookup, chapter, engine = database_lookup
    lookup['session'].get_engine.return_value = engine
    lookup['get_book_character'] = lambda book, name: lookup['get_book_catalog'](book).get(name)
    lookup['llm'].json_prompt.side_effect = [
        [{'name': 'Mombi', 'description': 'A witch', 'evidence': 'Mombi entered the room.'}],
        [{'name': 'Mombi', 'description': 'A witch', 'evidence': 'Mombi entered the room.'}],
    ]
    xml = __import__('bs4').BeautifulSoup(
        '<chapter><paragraph><phrase>Mombi entered the room.</phrase></paragraph></chapter>', 'xml')
    chapter_content = SimpleNamespace(get_xml=lambda: xml, book_id=chapter.book_id)
    assert lookup['extract_characters'](chapter_content) == 1
    with Session(engine) as db:
        rows = db.scalars(select(Character).where(
            Character.book_id == chapter.book_id, Character.tag == 'Mombi')).all()
        assert len(rows) == 1
        assert rows[0].description == 'A witch'


def test_final_migration_consolidates_populated_legacy_schema(legacy_migration_engine):
    import importlib.util
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import text, inspect
    from sqlalchemy.exc import IntegrityError

    with legacy_migration_engine.begin() as connection:
        connection.execute(text('''CREATE TABLE chapters (id uuid PRIMARY KEY, number integer NOT NULL)'''))
        connection.execute(text('''CREATE TABLE characters (
            id uuid PRIMARY KEY, book_id uuid NOT NULL, chapter_id uuid,
            tag text NOT NULL, name text NOT NULL, description text NOT NULL DEFAULT '',
            aliases jsonb NOT NULL DEFAULT '[]', age text NOT NULL DEFAULT '',
            gender text NOT NULL DEFAULT '', reference_asset_id uuid,
            attributes jsonb NOT NULL DEFAULT '{}', pronunciation_filter integer,
            tts_engine text, created_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT fk_characters_chapter_id_chapters FOREIGN KEY (chapter_id) REFERENCES chapters(id) ON DELETE CASCADE)'''))
        connection.execute(text('CREATE INDEX ix_characters_chapter_id ON characters(chapter_id)'))
        connection.execute(text("CREATE UNIQUE INDEX uq_characters_book_tag ON characters(book_id,tag) WHERE chapter_id IS NULL"))
        connection.execute(text("CREATE UNIQUE INDEX uq_characters_chapter_tag ON characters(chapter_id,tag) WHERE chapter_id IS NOT NULL"))
        connection.execute(text('''CREATE TABLE chapter_characters (
            chapter_id uuid NOT NULL, character_id uuid NOT NULL, overrides jsonb NOT NULL DEFAULT '{}',
            CONSTRAINT pk_chapter_characters PRIMARY KEY(chapter_id, character_id))'''))
        connection.execute(text('CREATE TABLE phrases (id uuid PRIMARY KEY, speaker_id uuid)'))
        connection.execute(text('CREATE TABLE image_characters (image_id uuid NOT NULL, character_id uuid NOT NULL, PRIMARY KEY(image_id,character_id))'))
        connection.execute(text('CREATE TABLE character_kokoro_configs (character_id uuid PRIMARY KEY)'))
        connection.execute(text('CREATE TABLE character_elevenlabs_configs (character_id uuid PRIMARY KEY)'))
        book_id, chapter_id = uuid4(), uuid4()
        survivor_id, duplicate_id = uuid4(), uuid4()
        phrase_id, image_id = uuid4(), uuid4()
        connection.execute(text('INSERT INTO chapters VALUES (:id, 2)'), {'id': chapter_id})
        connection.execute(text('''INSERT INTO characters
            (id,book_id,chapter_id,tag,name,description,aliases,age,attributes,created_at)
            VALUES (:id,:book,NULL,'Ada','Ada','Book description','["A"]','', '{}','2026-01-01'),
                   (:duplicate,:book,:chapter,'Ada','Ada','Chapter description','["Countess"]','old','{"source":"chapter"}','2026-01-02')'''),
            {'id': survivor_id, 'duplicate': duplicate_id, 'book': book_id, 'chapter': chapter_id})
        connection.execute(text('INSERT INTO phrases VALUES (:id,:speaker)'), {'id': phrase_id, 'speaker': duplicate_id})
        connection.execute(text('INSERT INTO image_characters VALUES (:image,:character)'), {'image': image_id, 'character': duplicate_id})
        spec = importlib.util.spec_from_file_location('book_owned_migration',
            Path(__file__).parents[1] / 'src/migrations/versions/0008_book_owned_characters.py')
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        context = MigrationContext.configure(connection)
        with Operations.context(context):
            migration.upgrade()
        rows = connection.execute(text('SELECT id,description,aliases,age,attributes FROM characters')).mappings().all()
        assert len(rows) == 1
        assert rows[0]['id'] == survivor_id
        assert rows[0]['description'] == 'Book description'
        assert rows[0]['age'] == 'old'
        assert rows[0]['aliases'] == ['A', 'Countess']
        assert rows[0]['attributes']['character_merge_conflicts']['description'] == [
            'Book description', 'Chapter description']
        assert connection.execute(text('SELECT speaker_id FROM phrases WHERE id=:id'), {'id': phrase_id}).scalar_one() == survivor_id
        assert connection.execute(text('SELECT character_id FROM image_characters WHERE image_id=:id'), {'id': image_id}).scalar_one() == survivor_id
        assert 'chapter_id' not in {column['name'] for column in inspect(connection).get_columns('characters')}
        assert 'chapter_characters' not in inspect(connection).get_table_names()
        with pytest.raises(IntegrityError):
            with connection.begin_nested():
                connection.execute(text('''INSERT INTO characters(id,book_id,tag,name)
                    VALUES (:id,:book,'Ada','Duplicate')'''), {'id': uuid4(), 'book': book_id})
