"""Save a book, load it elsewhere, and compare what the app reads back."""
import json
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from bs4 import BeautifulSoup
import pytest
import sqlalchemy as sa
from sqlalchemy.pool import NullPool

import const
from artifact_editor.db import models as m
from artifact_editor.db import session as database
from artifact_editor.db.chapter_content import read_content, replace_content
from artifact_editor.share import package
from artifact_editor.share.__main__ import main

AUTHOR, TITLE = 'Aesop', 'Fables'
KEY = 'not-a-real-key-123'


class Library:
    """One install: its own database schema and library folder."""

    def __init__(self, url, root, monkeypatch):
        self.root, self.monkeypatch = root, monkeypatch
        self.schema = 'test_share_' + uuid4().hex
        self.admin = sa.create_engine(url, isolation_level='AUTOCOMMIT', poolclass=NullPool)
        with self.admin.connect() as connection:
            connection.execute(sa.schema.CreateSchema(self.schema))
        self.engine = sa.create_engine(url, poolclass=NullPool,
                                       connect_args={'options': f'-csearch_path={self.schema}'})
        m.Base.metadata.create_all(self.engine)
        self.active = root / 'active'
        self.active.mkdir(parents=True)

    def use(self):
        for name, path in (('LIBRARY_DIR', self.active), ('SHELF_DIR', self.root / 'shelf'),
                           ('STORAGE_DIR', self.root / 'storage'), ('SOUND_DIR', self.active / 'sounds')):
            self.monkeypatch.setattr(const, name, str(path))
        self.monkeypatch.setenv('LIBRARY_LOCK_DIR', str(self.root / 'locks'))
        self.monkeypatch.setattr(database, 'get_engine', lambda url=None: self.engine)
        return self

    def write(self, name, content='x'):
        path = self.active / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content if isinstance(content, str) else json.dumps(content))

    def content(self, number, title=TITLE):
        return read_content(author=AUTHOR, title=title, number=number, language='english', engine=self.engine)

    def count(self, model):
        with self.engine.connect() as connection:
            return connection.scalar(sa.select(sa.func.count()).select_from(model))

    def close(self):
        self.engine.dispose()
        with self.admin.connect() as connection:
            connection.execute(sa.schema.DropSchema(self.schema, cascade=True))
        self.admin.dispose()


@pytest.fixture
def libraries(tmp_path, monkeypatch):
    url = os.environ.get('BOOKADAPTOR_TEST_DATABASE_URL')
    if not url:
        pytest.skip('Set BOOKADAPTOR_TEST_DATABASE_URL for PostgreSQL integration tests')
    url = url.replace('postgresql://', 'postgresql+psycopg://', 1)
    both = [Library(url, tmp_path / name, monkeypatch) for name in ('mine', 'theirs')]
    yield both
    for library in both:
        library.close()


@pytest.fixture
def mine(libraries):
    library = libraries[0].use()
    for number in (1, 2):
        folder = f'{AUTHOR}/{TITLE}/chapter/{number:04}'
        xml = f'''<chapter version="3"><paragraph index="0" dir="{folder}/paragraphs/000000">
            <image index="0" src="img_0.png" animated_src="{library.active}/{folder}/paragraphs/000000/img_0.mp4"
                   prompt="a fox" seed="7" Fox_pose="sitting"/>
            <phrase index="0" src="ph_0.wav" speaker="Fox" duration="1.25" latex="\\textbf{{Fox}}">Said <i>the</i> fox</phrase>
            <silence index="1" duration="0.5"/><scene index="0" description="A wood"/>
            <sound index="0" src="rain.wav" name="Rain"/><phrase index="2" src="gone.wav">Lost</phrase>
            </paragraph></chapter>'''
        chapter = SimpleNamespace(author=SimpleNamespace(name=AUTHOR), title=TITLE, number=number,
                                  language='english', mood=package.PLACEHOLDERS['mood'])
        replace_content(chapter, BeautifulSoup(xml, 'xml'), engine=library.engine)
        for name in ('img_0.png', 'img_0.mp4', 'ph_0.wav', 'ph_0.wav.pronunciation', 'rejected.png'):
            library.write(f'{folder}/paragraphs/000000/{name}', f'{name} {number}')
        library.write(f'{folder}/scenes/scene_0.png')
        library.write(f'{folder}/english/chapter.txt', 'Said the fox')
        library.write(f'{folder}/config.json', {'chapter_title': f'Fox {number}', 'SPEECH_KEY': KEY})
    library.write('sounds/rain.wav')
    library.write(f'{AUTHOR}/author.json', {'pen_name': 'Aesop', 'private': 'no'})
    library.write(f'{AUTHOR}/{TITLE}/cover.png')
    library.write(f'{AUTHOR}/{TITLE}/characters/fox.png')
    library.write(f'{AUTHOR}/{TITLE}/config.json', {
        'pretty_title': 'Æsop’s Fables', 'text_source_url': 'https://example.org/1', 'EMILYD_API_KEY': KEY})
    with sa.orm.Session(library.engine) as db, db.begin():
        book = db.scalar(sa.select(m.Book))
        asset = m.MediaAsset(book_id=book.id, kind=m.MediaKind.IMAGE, path=f'{AUTHOR}/{TITLE}/characters/fox.png')
        fox = m.Character(book_id=book.id, tag='Fox', name='Fox', tts_engine='kokoro', attributes={
            'headshot': f'{AUTHOR}/{TITLE}/characters/fox.png', 'krea2_lora': 'fox.safetensors', 'accent': 'british'})
        db.add_all([asset, fox])
        db.flush()
        fox.reference_asset_id = asset.id
        db.add(m.CharacterKokoroConfig(character_id=fox.id, accent='british'))
        db.flush()
        db.add(m.CharacterKokoroVoice(character_id=fox.id, position=0, voice_id='bm_daniel', weight=79))
    return library


@pytest.fixture
def folder(tmp_path):
    path = tmp_path / 'repo/anything/fables'
    path.mkdir(parents=True)
    return path


def save(folder, **options):
    return package.Saver(AUTHOR, TITLE, folder, **options).run()


def snapshot(folder):
    return {str(path.relative_to(folder)): path.read_bytes() for path in folder.rglob('*') if path.is_file()}


def test_round_trip_reads_back_the_same_book(libraries, mine, folder):
    report = save(folder, license='CC-BY-4.0')
    theirs = libraries[1].use()
    assert main(['load'], folder) == 0
    for number in (1, 2):
        expected = str(mine.content(number)).replace(str(mine.active), str(theirs.active))
        assert str(theirs.content(number)) == expected
        home = theirs.active / f'{AUTHOR}/{TITLE}/chapter/{number:04}'
        assert (home / 'paragraphs/000000/img_0.mp4').read_text() == f'img_0.mp4 {number}'
        assert (home / 'english/chapter.txt').is_file() and (home / 'scenes/scene_0.png').is_file()
        assert not (home / 'paragraphs/000000/rejected.png').exists()
    assert (theirs.active / 'sounds/rain.wav').is_file()
    assert report.missing == ['chapter 0001 phrase 2', 'chapter 0002 phrase 2']
    with sa.orm.Session(theirs.engine) as db:
        fox = db.scalar(sa.select(m.Character))
        assert fox.attributes == {'headshot': f'{AUTHOR}/{TITLE}/characters/fox.png', 'accent': 'british'}
        assert fox.kokoro_config.accent == 'british' and fox.reference_asset_id is not None
        assert db.scalar(sa.select(m.CharacterKokoroVoice.weight)) == 79
        assert {row.mood for row in db.scalars(sa.select(m.Chapter))} == {''}


def test_central_metadata(mine, folder):
    save(folder, license='CC-BY-4.0')
    summary = json.loads((folder / 'book.json').read_text())
    assert summary['author'] == {'name': AUTHOR, 'pen_name': 'Aesop'}
    assert summary['display_title'] == 'Æsop’s Fables' and summary['license'] == 'CC-BY-4.0'
    assert [chapter['title'] for chapter in summary['chapters']] == ['Fox 1', 'Fox 2']


def test_keys_and_local_paths_never_leave(mine, folder):
    save(folder)
    everything = b''.join(snapshot(folder).values()).decode()
    assert KEY not in everything and str(mine.active) not in everything and 'SPEECH_KEY' not in everything


def test_a_key_that_leaked_into_text_stops_the_save(mine, folder):
    mine.write(f'{AUTHOR}/{TITLE}/chapter/0001/english/chapter.txt', f'oops {KEY}')
    with pytest.raises(package.ShareError, match='private key'):
        save(folder)
    assert not list(folder.iterdir())


def test_saving_again_changes_nothing_and_removes_unused_files(mine, folder):
    save(folder, license='CC-BY-4.0')
    first = snapshot(folder)
    save(folder)
    assert snapshot(folder) == first
    (mine.active / f'{AUTHOR}/{TITLE}/cover.png').unlink()
    save(folder)
    assert set(first) - set(snapshot(folder)) == {'files/book/cover.png'}


def test_saving_some_chapters_never_drops_others(mine, folder):
    save(folder)
    with pytest.raises(package.ShareError, match='more chapters'):
        save(folder, chapters={1})
    (folder.parent / 'one').mkdir()
    assert save(folder.parent / 'one', chapters={1}).chapters == 1


def test_save_refuses_a_folder_with_other_files(mine, folder):
    (folder / 'taxes.txt').write_text('mine')
    with pytest.raises(package.ShareError, match='other files'):
        save(folder)


def test_load_never_replaces_a_book_but_can_add_a_copy(mine, folder):
    save(folder)
    before = str(mine.content(1))
    with pytest.raises(package.ShareError, match='already in this library'):
        package.load(folder)
    package.load(folder, 'Fables copy')
    assert str(mine.content(1)) == before
    assert mine.count(m.Book) == 2 and mine.count(m.Chapter) == 4
    copied = str(mine.content(1, 'Fables copy'))
    assert copied == before.replace(f'{AUTHOR}/{TITLE}/', f'{AUTHOR}/Fables copy/')


def test_failed_load_leaves_nothing_behind(libraries, mine, folder):
    save(folder)
    path = next((folder / 'data/chapters').glob('0002*'))
    document = json.loads(path.read_text())
    document['items'][0]['paragraph_id'] = str(uuid4())
    path.write_text(json.dumps(document))
    theirs = libraries[1].use()
    assert main(['load'], folder) == 1
    assert theirs.count(m.Book) == 0 and theirs.count(m.Author) == 0
    assert not list((theirs.active / AUTHOR).iterdir()) or not (theirs.active / AUTHOR / TITLE).exists()


@pytest.mark.parametrize('name', ['files/book/../../../evil.png', '/etc/evil.png', 'files/book/run.py',
                                  'files/book/.hidden/x.png', 'data/evil.json', 'files/sounds/../book/x.png'])
def test_unsafe_file_names_are_refused(libraries, mine, folder, name):
    save(folder)
    index = json.loads((folder / 'data/files.json').read_text())
    index[name] = {'size': 1, 'sha256': ''}
    (folder / 'data/files.json').write_text(json.dumps(index))
    libraries[1].use()
    with pytest.raises(package.ShareError, match='Unsafe'):
        package.load(folder)


def test_changed_files_links_and_unapproved_settings_are_refused(libraries, mine, folder):
    save(folder)
    book = json.loads((folder / 'data/book.json').read_text())
    book['config']['redirect_uri'] = 'https://example.org'
    (folder / 'data/book.json').write_text(json.dumps(book))
    theirs = libraries[1].use()
    package.load(folder)
    assert 'redirect_uri' not in json.loads((theirs.active / f'{AUTHOR}/{TITLE}/config.json').read_text())
    cover = folder / 'files/book/cover.png'
    cover.write_text('y')
    with pytest.raises(package.ShareError, match='damaged'):
        package.load(folder, 'Other')
    cover.unlink()
    cover.symlink_to('/etc/hostname')
    with pytest.raises(package.ShareError, match='Unsafe link'):
        package.load(folder, 'Other')


def test_a_different_sound_with_the_same_name_is_kept(libraries, mine, folder):
    save(folder)
    theirs = libraries[1].use()
    theirs.write('sounds/rain.wav', 'my own rain')
    with pytest.raises(package.ShareError, match='different sound'):
        package.load(folder)
    assert theirs.count(m.Book) == 0
