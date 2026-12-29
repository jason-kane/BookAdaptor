"""Save one book as plain files that another install can load.

PostgreSQL supplies the structure, config.json supplies approved book details,
and only media that the book uses is copied. The folder is meant for a git
repository, so its JSON is stable: saving an unchanged book changes no file.

    book.json                       what Central lists: title, author, license, chapters
    data/book.json                  characters, voices and book settings
    data/chapters/0038.english.json one chapter's timeline
    data/files.json                 size and SHA-256 of every file below files/
    files/book/...                  files, laid out as in the book's own folder
    files/sounds/...                sounds from the shared library
"""
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import Enum
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
from uuid import UUID, uuid4, uuid5

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as postgres_insert

import const
from artifact_editor.db import models as m
from artifact_editor.db.session import session_scope
from artifact_editor.library.storage import book_lock, component

FORMAT = 1
MAX_FILE = 100 * 1000 * 1000  # GitHub refuses larger files.
MEDIA = {'.png', '.jpg', '.jpeg', '.webp', '.gif', '.wav', '.mp3', '.flac', '.ogg', '.m4a', '.mp4', '.webm'}
TEXT = {'.json', '.txt', '.prompt', '.pronunciation'}
# config.json also holds machine-specific values and, in old books, API keys.
CONFIG_FIELDS = frozenset('''
    title pretty_title subtitle author translator illustrator publisher original_publisher
    publication_date publication_year series series_source genre genres category language
    text_source_url source_url wikidata_id bibliography_source copyright_status copyright_source
    aspect aspect_ratio style default_style default_body_font default_body_font_size
    default_image_template default_loras title_page_delta chapter_page_delta vignette_chapters
    disable_chapter_page auto_chapter_title_pan narrator_is_character do_not_animate
    character_attributions_verified video_captions action_captions
    chapter_title mood theme hints dialog paragraph_technique transition cover_artwork
    TEXT_STRUCTURE BIBLE_BREAKDOWN SINGLE_CHAPTER BREAK_INTO_CHAPTERS CHAPTER_TITLE_ON_SAME_LINE
    HAS_CHAPTER_TITLE HAS_CHAPTER_TITLES HAS_NUMBERED_CHAPTERS HAS_ROMAN_NUMERAL_CHAPTERS
    HAS_ALLCAPS_BREAKS HAS_UNPUNCTUATED_SINGLE_LINE CALL_THEM_BOOKS CALL_THEM_CHAPTERS
    CALL_THEM_CHAPTERS_OR_LETTERS
'''.split())
AUTHOR_FIELDS = frozenset('''
    identity_type pen_name birth_name pen_name_pronunciation birth_name_pronunciation birth_country
    birth_date death_date biography portrait_url portrait_source portrait_credit research_sources
    wikidata_id
'''.split())
SECRET_NAME = re.compile(r'(api_?key|speech_?key|secret|password|passwd|credential|access_?token|auth_?token|github_?token)', re.I)
# Notes about one install's own history, and LoRA files, which are not included.
LOCAL_CHARACTER_KEYS = re.compile(r'character_import_|character_merge_|merged_characters$|krea2_lora')
ITEM_TABLES = {'phrase': m.Phrase, 'image': m.Image, 'scene': m.Scene, 'silence': m.Silence, 'sound': m.Sound}
SKIPPED_COLUMNS = {'created_at', 'updated_at', 'legacy_import'}
# Chapters saved without a mood or theme received these values, written for one book.
PLACEHOLDERS = {'mood': 'dark,occult,mombi the witch is scary',
                'theme': 'Secrets, Hidden Childhood, Supernatural Threat, Survival'}
ACTIVE_BOOK, BOOK, ACTIVE = '{{active-book}}/', '{{book}}/', '{{active}}/'


class ShareError(ValueError):
    """A problem to show without a traceback."""


@dataclass
class Report:
    chapters: int = 0
    files: int = 0
    bytes: int = 0
    missing: list = field(default_factory=list)
    notes: list = field(default_factory=list)


# --- values --------------------------------------------------------------

def encode(value):
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, (UUID, Decimal)):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def dump(row, table):
    """One database row without empty columns, so new columns do not break old readers."""
    return {column.name: encode(row[column.name]) for column in table.columns
            if column.name not in SKIPPED_COLUMNS and row[column.name] is not None}


def restore(record, table):
    """Check a record from an untrusted file against the table's columns."""
    if not isinstance(record, dict):
        raise ShareError(f'Invalid {table.name} record.')
    unknown = set(record) - {column.name for column in table.columns} | set(record) & SKIPPED_COLUMNS
    if unknown:
        raise ShareError(f'Unknown {table.name} fields: {", ".join(sorted(unknown))}. '
                         'This book may need a newer version of BookAdaptor.')
    result = {}
    for name, value in record.items():
        kind = table.c[name].type
        try:
            if isinstance(kind, sa.Uuid):
                value = UUID(value)
            elif isinstance(kind, sa.Enum):
                value = kind.enum_class(value)
            elif isinstance(kind, sa.Numeric):
                value = Decimal(value)
            elif isinstance(kind, sa.Text) and not isinstance(value, str):
                raise ValueError(value)
        except (ValueError, TypeError, ArithmeticError, AttributeError) as error:
            raise ShareError(f'Invalid {table.name}.{name}.') from error
        result[name] = value
    return result


def walk(value, change):
    """Apply a function to every string in a JSON value, but not to object keys."""
    if isinstance(value, str):
        return change(value)
    if isinstance(value, list):
        return [walk(item, change) for item in value]
    if isinstance(value, dict):
        return {key: walk(item, change) for key, item in value.items()}
    return value


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=1, sort_keys=True) + '\n', encoding='utf-8')


def read_json(path, default=None):
    if default is not None and not path.is_file():
        return default
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        raise ShareError(f'{path.name} is missing or damaged.') from error
    if not isinstance(value, dict):
        raise ShareError(f'{path.name} is damaged.')
    return value


def digest(path):
    with path.open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


# --- save ----------------------------------------------------------------

class Saver:
    def __init__(self, author, title, folder, chapters=None, license=None):
        component(author), component(title)
        self.author, self.title, self.folder = author, title, Path(folder)
        self.wanted, self.license = chapters, license
        self.library = Path(const.LIBRARY_DIR)
        self.home = self.library / author / title
        self.files, self.report = {}, Report()
        self.secrets, self.dropped = set(), set()

    def portable(self, value):
        """Replace this install's folder names in a path."""
        for root in (self.library, Path(const.SHELF_DIR)):
            value = value.replace(f'{root}/{self.author}/{self.title}/', ACTIVE_BOOK)
        value = value.replace(f'{self.library}/', ACTIVE)
        prefix = f'{self.author}/{self.title}/'
        return BOOK + value[len(prefix):] if value.startswith(prefix) else value

    def clean(self, attributes, drop=None):
        kept = {}
        for key, value in (attributes or {}).items():
            if SECRET_NAME.search(key):
                self.secrets.update([value] if isinstance(value, str) and len(value) > 5 else [])
                self.dropped.add(key)
            elif not (drop and drop.match(key)):
                kept[key] = walk(value, self.portable)
        return kept

    def config(self, path):
        config = read_json(path, {})
        for key, value in config.items():
            if SECRET_NAME.search(key) and isinstance(value, str) and len(value) > 5:
                self.secrets.add(value)
        self.dropped.update(key for key in config if key not in CONFIG_FIELDS)
        return {key: walk(value, self.portable) for key, value in config.items() if key in CONFIG_FIELDS}

    def add(self, source, target):
        """Include one file; the target is its path below files/."""
        source = Path(source)
        if not source.is_file():
            return False
        roots = [Path(root).resolve() for root in (const.LIBRARY_DIR, const.SHELF_DIR, const.STORAGE_DIR)]
        if not any(source.resolve().is_relative_to(root) for root in roots):
            raise ShareError(f'{source} is a link to a file outside the library.')
        if source.stat().st_size > MAX_FILE:
            raise ShareError(f'{source} is over 100 MB, which GitHub does not accept.')
        self.files[str(target)] = source
        return True

    def add_book_file(self, relative):
        relative = os.path.normpath(relative)
        return not relative.startswith(('..', '/')) and self.add(self.home / relative, f'files/book/{relative}')

    def add_named(self, value, folders):
        """Include a file that a record names by file name, relative path or full path."""
        value = self.portable(value)
        for token in (ACTIVE_BOOK, BOOK):
            if value.startswith(token) and self.add_book_file(value[len(token):]):
                return True
        if '{{' in value:
            value = PurePosixPath(value).name
        for name in dict.fromkeys((value, PurePosixPath(value).name)):
            for folder in folders:
                if self.add_book_file(f'{folder}/{name}'):
                    return True
        return False

    def add_item_files(self, kind, attributes, paragraph, directory):
        folder = f'{directory}/paragraphs/{int(paragraph):06}' if str(paragraph).isdigit() else directory
        where = f'chapter {directory[-4:]} {kind} {attributes.get("index", "?")}'
        source = attributes.get('src')
        if kind == 'scene':
            if not self.add_book_file(f'{directory}/scenes/scene_{attributes.get("index")}.png') and source:
                self.report.missing.append(where)
        elif kind == 'sound' and source:
            name = PurePosixPath(source).name
            if not self.add(Path(const.SOUND_DIR) / name, f'files/sounds/{name}'):
                self.report.missing.append(where)
        elif kind == 'phrase' and source:
            if self.add_named(source, [folder]):
                self.add_named(source + '.pronunciation', [folder])
            else:
                self.report.missing.append(where)
        elif kind == 'image':
            if source:
                if self.add_named(source, [folder]):
                    self.add_named(str(PurePosixPath(source).with_suffix('.prompt')), [folder])
                else:
                    self.report.missing.append(where)
            from artifact_editor.images.animation_source import animation_filename
            # The app also finds animations by name when no file is recorded.
            animation = animation_filename(attributes, self.home / folder) if 'index' in attributes else None
            if animation:
                self.add_book_file(f'{folder}/{animation}')
            elif attributes.get('animated_src'):
                self.report.missing.append(where + ' animation')
            for key in ('source_image', 'source_motion_src', 'extension_source_image'):
                if attributes.get(key):
                    self.add_named(attributes[key], [folder, directory, 'source', 'source/images'])

    def chapter(self, db, row):
        directory = f'chapter/{row.number:04}'
        table = m.Chapter.__table__
        record = dump(row._mapping, table)
        record.pop('book_id')
        record['attributes'] = self.clean(record.get('attributes'))
        for key, value in PLACEHOLDERS.items():
            if record.get(key) == value:
                record[key] = ''
        paragraphs = db.execute(sa.select(m.Paragraph.__table__).where(
            m.Paragraph.__table__.c.chapter_id == row.id).order_by(m.Paragraph.__table__.c.position)).all()
        parent = m.TimelineItem.__table__
        items = db.execute(sa.select(parent).where(parent.c.chapter_id == row.id)
                           .order_by(parent.c.paragraph_id, parent.c.position)).all()
        details = {}
        for kind, model in ITEM_TABLES.items():
            child = model.__table__
            for found in db.execute(sa.select(child).join(parent, parent.c.id == child.c.id)
                                    .where(parent.c.chapter_id == row.id)):
                # The app identifies media by attributes; these links are per install.
                details[found.id] = {key: value for key, value in dump(found._mapping, child).items()
                                     if key != 'id' and not key.endswith('_asset_id')}
        names = {paragraph.id: (paragraph.attributes or {}).get('index', paragraph.legacy_index)
                 for paragraph in paragraphs}
        result = {'chapter': record, 'config': self.config(self.home / directory / 'config.json'),
                  'paragraphs': [], 'items': []}
        for paragraph in paragraphs:
            saved = dump(paragraph._mapping, m.Paragraph.__table__)
            saved.pop('chapter_id'), saved.pop('section_id', None)
            saved['attributes'] = self.clean(saved.get('attributes'))
            result['paragraphs'].append(saved)
        for item in items:
            saved = dump(item._mapping, parent)
            saved.pop('chapter_id')
            self.add_item_files(saved['kind'], item.attributes or {}, names.get(item.paragraph_id), directory)
            saved['attributes'] = self.clean(saved.get('attributes'))
            result['items'].append({**saved, 'details': details.get(item.id, {})})
        language = self.home / directory / row.language
        for path in sorted(language.glob('chapter.*')) if language.is_dir() else []:
            if path.name == 'chapter.txt' or path.name.endswith(('.delta.json', '.sections.json')):
                self.add_book_file(path.relative_to(self.home))
        for name in ('cover.png', 'vignette.png'):
            self.add_book_file(f'{directory}/{name}')
        self.report.chapters += 1
        return result

    def characters(self, db, book_id):
        def rows(table, *where):
            return [dump(row._mapping, table) for row in db.execute(
                sa.select(table).where(*where).order_by(*table.primary_key.columns))]
        character, asset = m.Character.__table__, m.MediaAsset.__table__
        people = sorted(rows(character, character.c.book_id == book_id), key=lambda row: row['tag'])
        known = {UUID(row['id']) for row in people}
        for row in people:
            row.pop('book_id')
            row['attributes'] = self.clean(row.get('attributes'), LOCAL_CHARACTER_KEYS)
            for value in row['attributes'].values():
                if isinstance(value, str) and PurePosixPath(value).suffix.lower() in MEDIA:
                    self.add_named(value, ['.'])
            if (row.get('tts_engine') or '').startswith('source:'):
                self.report.notes.append(f'{row["name"]} uses the recording "{row["tts_engine"][7:]}", which is not included.')
        used = {UUID(row['reference_asset_id']) for row in people if 'reference_asset_id' in row}
        assets = []
        for row in rows(asset, asset.c.id.in_(used)):
            if row.pop('book_id') != str(book_id) or not self.add_named(row['path'], ['.']):
                continue
            row.pop('chapter_id', None), row.pop('source_asset_id', None)
            assets.append({**row, 'path': self.portable(row['path'])})
        included = {row['id'] for row in assets}
        for row in people:
            if row.get('reference_asset_id') not in included:
                row.pop('reference_asset_id', None)
        voices = {}
        for name, model in (('kokoro', m.CharacterKokoroConfig), ('kokoro_voices', m.CharacterKokoroVoice),
                            ('elevenlabs', m.CharacterElevenLabsConfig)):
            table = model.__table__
            voices[name] = rows(table, table.c.character_id.in_(known))
        catalog = m.ElevenLabsVoice.__table__
        voices['elevenlabs_voices'] = [{key: row[key] for key in ('voice_id', 'name')} for row in rows(
            catalog, catalog.c.voice_id.in_({row['voice_id'] for row in voices['elevenlabs'] if 'voice_id' in row}))]
        return {'characters': people, 'media_assets': assets, **voices}

    def run(self):
        previous = self.check_folder()
        with book_lock(self.author, self.title, wait=True), session_scope() as db:
            db.execute(sa.text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
            book = db.execute(sa.select(m.Book.__table__).join(m.Author.__table__).where(
                m.Author.name == self.author, m.Book.title == self.title)).first()
            if book is None or not self.home.is_dir():
                raise ShareError(f'"{self.title}" by {self.author} is not in this library. '
                                 'Use the folder names under active/, and open the book in the app once first.')
            table = m.Chapter.__table__
            stored = db.execute(sa.select(table).where(table.c.book_id == book.id, table.c.content_layout.is_not(None))
                                .order_by(table.c.number, table.c.language)).all()
            folders = {int(path.name) for path in (self.home / 'chapter').glob('[0-9]*') if path.name.isdigit()}
            unopened = sorted(folders - {row.number for row in stored})
            chosen = [row for row in stored if self.wanted is None or row.number in self.wanted]
            absent = set(self.wanted or ()) - {row.number for row in chosen}
            if absent or not chosen:
                raise ShareError(f'Chapters not in the database: {numbers(absent) or "all"}. Open them in the app once first.')
            if self.wanted is None and unopened:
                self.report.notes.append(f'Chapters {numbers(unopened)} have never been opened in this version, '
                                         'so they are not in the database and were not saved.')
            documents = {f'data/chapters/{row.number:04}.{component(row.language)}.json': self.chapter(db, row)
                         for row in chosen}
            settings = self.config(self.home / 'config.json')
            documents['data/book.json'] = {
                'config': settings, 'settings': self.clean(book.settings), **self.characters(db, book.id)}
        for name in ('cover.png', 'global_pronunciations.json'):
            self.add_book_file(name)
        if settings.get('cover_artwork'):
            self.add_book_file(f'source/images/{PurePosixPath(settings["cover_artwork"]).name}')
        profile = {key: value for key, value in read_json(self.library / self.author / 'author.json', {}).items()
                   if key in AUTHOR_FIELDS}
        documents['book.json'] = {
            'format': FORMAT, 'id': str(book.id), 'title': self.title,
            'display_title': settings.get('pretty_title') or settings.get('title') or self.title,
            'subtitle': settings.get('subtitle', ''), 'wikidata_id': settings.get('wikidata_id', ''),
            'author': {**profile, 'name': self.author},
            'license': self.license or previous.get('license'),
            'text_source': settings.get('text_source_url') or settings.get('source_url') or '',
            'genres': settings.get('genres', []),
            'chapters': [{'number': row.number, 'language': row.language,
                          'title': documents[f'data/chapters/{row.number:04}.{row.language}.json']['config'].get('chapter_title')
                          or (row.attributes or {}).get('chapter_title') or row.title} for row in chosen],
        }
        self.write(documents)
        if not documents['book.json']['license']:
            self.report.notes.append('No license is set. Add one with --license before you publish, for example CC-BY-4.0.')
        if self.dropped:
            self.report.notes.append('Settings left out: ' + ', '.join(sorted(self.dropped)))
        return self.report

    def check_folder(self):
        """Only an empty folder or an earlier save of this same book may be written."""
        if not self.folder.is_dir():
            raise ShareError('The destination folder does not exist.')
        entries = {path.name for path in self.folder.iterdir()} - {'.git', 'README.md', 'LICENSE', '.gitattributes', '.gitignore'}
        if not entries:
            return {}
        if 'book.json' not in entries:
            raise ShareError('The destination folder holds other files. Choose an empty folder.')
        previous = read_json(self.folder / 'book.json')
        with session_scope() as db:
            identity = db.scalar(sa.select(m.Book.id).join(m.Author).where(
                m.Author.name == self.author, m.Book.title == self.title))
        if previous.get('id') != str(identity):
            raise ShareError('The destination folder holds a different book.')
        saved = {chapter['number'] for chapter in previous.get('chapters', [])}
        if self.wanted is not None and saved - set(self.wanted):
            raise ShareError('That folder already holds more chapters than you chose, and they would be removed. '
                             'Choose another folder, or save the whole book.')
        return previous

    def write(self, documents):
        text = {name: json.dumps(value, ensure_ascii=False) for name, value in documents.items()}
        for name, source in self.files.items():
            if source.suffix.lower() in TEXT:
                text[name] = source.read_text(encoding='utf-8', errors='replace')
        leaked = [name for name, value in text.items() if any(secret in value for secret in self.secrets)]
        if leaked:
            raise ShareError('A private key from config.json also appears in ' + ', '.join(sorted(leaked)) + '. Nothing was saved.')
        old = read_json(self.folder / 'data/files.json', {})
        for name in set(old) - set(self.files):
            safe_path(self.folder, name).unlink(missing_ok=True)
        for path in (self.folder / 'data/chapters').glob('*.json'):
            if f'data/chapters/{path.name}' not in documents:
                path.unlink()
        index = {}
        for name, source in sorted(self.files.items()):
            target = safe_path(self.folder, name)
            index[name] = {'size': source.stat().st_size, 'sha256': digest(source)}
            self.report.files += 1
            self.report.bytes += index[name]['size']
            if not target.is_file() or target.is_symlink() or digest(target) != index[name]['sha256']:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.unlink(missing_ok=True)
                shutil.copyfile(source, target)
        documents['data/files.json'] = index
        for name, value in documents.items():
            write_json(self.folder / name, value)


def numbers(values):
    """Format chapter numbers compactly: 1-3, 7."""
    runs = []
    for value in sorted(values):
        if runs and value == runs[-1][1] + 1:
            runs[-1][1] = value
        else:
            runs.append([value, value])
    return ', '.join(str(low) if low == high else f'{low}-{high}' for low, high in runs)


def safe_path(folder, name):
    """Resolve a listed file, refusing names that leave the folder or pass through a link."""
    path = PurePosixPath(name)
    if (path.is_absolute() or '\\' in name or '\0' in name or str(path) != name
            or any(part.startswith('.') for part in path.parts)
            or path.parts[:2] not in (('files', 'book'), ('files', 'sounds'))
            or path.suffix.lower() not in MEDIA | TEXT):
        raise ShareError(f'Unsafe file name in this book: {name!r}')
    target = Path(folder) / path
    for parent in [target, *target.parents]:
        if parent == Path(folder):
            break
        if parent.is_symlink():
            raise ShareError(f'Unsafe link in this book: {name!r}')
    return target


# --- load ----------------------------------------------------------------

def load(folder, title=None):
    """Add a saved book to this library. Never changes a book that is already here."""
    folder = Path(folder)
    summary = read_json(folder / 'book.json')
    if summary.get('format') != FORMAT:
        raise ShareError('This book was saved in a format that this version of BookAdaptor does not read.')
    try:
        author, title = component(summary['author']['name']), component(title or summary['title'])
        languages = [(int(chapter['number']), component(chapter['language'])) for chapter in summary['chapters']]
    except (KeyError, TypeError, ValueError) as error:
        raise ShareError('book.json is damaged.') from error
    index = read_json(folder / 'data/files.json')
    for name, entry in index.items():
        path = safe_path(folder, name)
        if not path.is_file() or path.stat().st_size != entry.get('size') or digest(path) != entry.get('sha256'):
            raise ShareError(f'{name} is missing or damaged.')
    book = read_json(folder / 'data/book.json')
    chapters = [read_json(folder / f'data/chapters/{number:04}.{language}.json') for number, language in languages]

    library = Path(const.LIBRARY_DIR)
    active = {ACTIVE_BOOK: f'{library}/{author}/{title}/', BOOK: f'{author}/{title}/', ACTIVE: f'{library}/'}

    def local(value):
        for token, path in active.items():
            value = value.replace(token, path)
        return value

    report = Report(chapters=len(chapters), files=len(index), bytes=sum(entry['size'] for entry in index.values()))
    home, staged = library / author / title, library / author / f'.{uuid4().hex}.loading'
    with book_lock(author, title, exclusive=True):
        for root in (const.LIBRARY_DIR, const.SHELF_DIR, const.STORAGE_DIR):
            existing = Path(root) / author / title
            if existing.exists() or existing.is_symlink():
                raise ShareError(f'"{title}" by {author} is already in this library. Load it under another name with --as.')
        sounds, moved = check_sounds(folder, index), False
        try:
            staged.mkdir(parents=True)
            for name in index:
                if name.startswith('files/book/'):
                    target = staged / name.removeprefix('files/book/')
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(folder / name, target)
            write_json(staged / 'config.json', approved(book.get('config'), local))
            for (number, language), document in zip(languages, chapters):
                (staged / f'chapter/{number:04}/{language}').mkdir(parents=True, exist_ok=True)
                write_json(staged / f'chapter/{number:04}/config.json', approved(document.get('config'), local))
            with session_scope() as db:
                insert(db, author, title, languages, book, chapters, local)
                for name in sounds:
                    Path(const.SOUND_DIR).mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(folder / 'files/sounds' / name, Path(const.SOUND_DIR) / name)
                profile = library / author / 'author.json'
                if not profile.exists():
                    write_json(profile, {key: value for key, value in summary['author'].items() if key in AUTHOR_FIELDS})
                staged.rename(home)
                moved = True
        except BaseException:
            # The transaction has rolled back, so the folder must not stay behind.
            shutil.rmtree(staged, ignore_errors=True)
            if moved:
                shutil.rmtree(home, ignore_errors=True)
            raise
    return author, title, report


def approved(config, local):
    return {key: walk(value, local) for key, value in (config or {}).items() if key in CONFIG_FIELDS}


def check_sounds(folder, index):
    """Sounds are shared between books, so a different one with the same name must stay."""
    new = []
    for name, entry in index.items():
        if name.startswith('files/sounds/'):
            if name.count('/') != 2:
                raise ShareError(f'Unsafe file name in this book: {name!r}')
            existing = Path(const.SOUND_DIR) / PurePosixPath(name).name
            if not existing.exists():
                new.append(existing.name)
            elif digest(existing) != entry['sha256']:
                raise ShareError(f'Your library has a different sound named {existing.name}. Rename yours, then load again.')
    return new


def insert(db, author, title, languages, book, chapters, local):
    author_id = db.scalar(sa.select(m.Author.id).where(m.Author.name == author))
    if author_id is None:
        author_id = uuid4()
        db.execute(sa.insert(m.Author.__table__).values(id=author_id, name=author))
    if db.scalar(sa.select(m.Book.id).where(m.Book.author_id == author_id, m.Book.title == title)):
        raise ShareError(f'"{title}" by {author} is already in the database. Load it under another name with --as.')

    # Keep the saved IDs so that versions can be compared, unless this install
    # already uses one of them; then give this whole copy new IDs.
    given = {}
    groups = [(m.Character, book.get('characters', [])), (m.MediaAsset, book.get('media_assets', []))]
    for document in chapters:
        groups += [(m.Chapter, [document.get('chapter')]), (m.Paragraph, document.get('paragraphs', [])),
                   (m.TimelineItem, document.get('items', []))]
    for model, records in groups:
        for record in records:
            try:
                given.setdefault(model, []).append(UUID(record['id']))
            except (KeyError, TypeError, ValueError, AttributeError) as error:
                raise ShareError(f'Invalid {model.__tablename__} record.') from error
    clash = any(db.scalar(sa.select(sa.func.count()).select_from(model).where(model.id.in_(ids[start:start + 5000])))
                for model, ids in given.items() for start in range(0, len(ids), 5000))
    namespace = uuid4()
    replaced = {str(old): str(uuid5(namespace, str(old))) for ids in given.values() for old in ids} if clash else {}

    def adapt(value):
        return replaced.get(value) or local(value)

    def rows(records, table, **values):
        # content_layout holds text beside its record IDs, so only IDs change there.
        return [{**restore({key: walk(value, (lambda text: replaced.get(text, text)) if key == 'content_layout' else adapt)
                            if key in ('attributes', 'content_layout', 'path') else replaced.get(value, value)
                            if isinstance(value, str) else value
                            for key, value in record.items()}, table), **values} for record in records]

    def add(table, records):
        # A multi-row insert needs the same columns in every row.
        batches = {}
        for record in records:
            batches.setdefault(frozenset(record), []).append(record)
        for batch in batches.values():
            db.execute(sa.insert(table), batch)

    book_id = uuid4()
    db.execute(sa.insert(m.Book.__table__).values(id=book_id, author_id=author_id, title=title,
                                                  settings=walk(book.get('settings') or {}, local)))
    add(m.MediaAsset.__table__, rows(book.get('media_assets', []), m.MediaAsset.__table__, book_id=book_id))
    add(m.Character.__table__, rows(book.get('characters', []), m.Character.__table__, book_id=book_id))
    for voice in book.get('elevenlabs_voices', []):
        # Disabled: shown for this character, but not offered to others.
        statement = postgres_insert(m.ElevenLabsVoice.__table__)
        db.execute(statement.values(**restore({**voice, 'enabled': False}, m.ElevenLabsVoice.__table__)).on_conflict_do_nothing())
    for name, model in (('kokoro', m.CharacterKokoroConfig), ('kokoro_voices', m.CharacterKokoroVoice),
                        ('elevenlabs', m.CharacterElevenLabsConfig)):
        add(model.__table__, rows(book.get(name, []), model.__table__))
    for (number, language), document in zip(languages, chapters):
        chapter = rows([document['chapter']], m.Chapter.__table__, book_id=book_id, number=number, language=language)
        if not chapter[0].get('content_layout'):
            raise ShareError(f'Chapter {number} is damaged.')
        add(m.Chapter.__table__, chapter)
        chapter_id = chapter[0]['id']
        add(m.Paragraph.__table__, rows(document.get('paragraphs', []), m.Paragraph.__table__, chapter_id=chapter_id))
        add(m.TimelineItem.__table__, rows([{key: value for key, value in item.items() if key != 'details'}
                                            for item in document.get('items', [])], m.TimelineItem.__table__, chapter_id=chapter_id))
        for kind, model in ITEM_TABLES.items():
            add(model.__table__, rows([{'id': item['id'], **item.get('details', {})} for item in document.get('items', [])
                                       if item.get('kind') == kind], model.__table__))
    db.flush()
    db.execute(sa.text('SET CONSTRAINTS ALL IMMEDIATE'))
