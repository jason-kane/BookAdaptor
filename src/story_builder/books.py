"""The Library book that belongs to a story.

The app names a book by author and folder, and either can change. So each book
made here also carries ``story_id`` in its config.json: that travels with the
folder through renames and moves between Active, Shelf, and Storage. StoryBuilder
remembers the last place it saw the book and looks for the marker when it isn't there.
"""
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
import unicodedata

import const
from artifact_editor.author.profile import read_json, safe_name, write_json
from artifact_editor.author.rename import RenameError, move_no_replace, resolve_name
from artifact_editor.genres import normalize
from artifact_editor.library import storage

log = logging.getLogger(__name__)
MARKER = 'story_id'
SHOWN = 'pretty_title'  # In the book's config.json: the title the book page, cover, and title page show.
TITLE_GIVEN = 'story_chapter_title'  # In a chapter's config.json: the title StoryBuilder last gave it.
UNTITLED = 'Untitled story'
MAX_TITLE = 120


class BookError(ValueError):
    """A problem with the linked book, worded for the person."""


@dataclass(frozen=True)
class BookLink:
    """Where the book is. ``state`` is linked, missing, or unavailable."""
    state: str
    author: str
    title: str
    message: str = ''


def default_author():
    return const.configuration.get('STORY_BUILDER_AUTHOR', 'Jason Kane')


def text_hash(text):
    """Fingerprint a chapter or beat passage, ignoring line-ending differences."""
    text = unicodedata.normalize('NFC', text.replace('\r\n', '\n').replace('\r', '\n')).strip()
    return hashlib.sha256(text.encode()).hexdigest()


def folder_name(title):
    from artifact_editor.author.views import title_to_directory
    try:
        name = safe_name(title_to_directory(title))
    except ValueError as error:
        raise BookError('That title can’t be used for a book folder. '
                        'Leave out slashes, and don’t start with a dot.') from error
    if len(name) > MAX_TITLE:
        raise BookError(f'Keep the title under {MAX_TITLE} characters.')
    return name


def taken_names(author):
    """Folder names this author already uses in any tier, compared without case."""
    names = set()
    for root in storage.location_roots().values():
        directory = root / storage.component(author)
        if directory.is_dir():
            names.update(path.name.casefold() for path in directory.iterdir())
    return names


def _untitled_name(author):
    taken, name, number = taken_names(author), UNTITLED, 2
    while name.casefold() in taken:
        name, number = f'{UNTITLED} {number}', number + 1
    return name


def _match_owner(path):
    """Give new files the author folder's owner; the web container runs as root."""
    owner = path.parent.stat()
    config = path / 'config.json'
    try:
        os.chown(path, owner.st_uid, owner.st_gid)
        os.chown(config, owner.st_uid, owner.st_gid)
        config.chmod(0o664)
    except PermissionError:
        log.warning('Could not match the owner of a new StoryBuilder book folder')


def _discard(path):
    """Remove a folder made moments ago, and only while it still holds nothing else."""
    try:
        if [item.name for item in path.iterdir()] == ['config.json']:
            (path / 'config.json').unlink()
        path.rmdir()
    except OSError:
        log.warning('Left a StoryBuilder book folder in place because it was not empty')


@contextmanager
def new_book(story_id, title='', author=None, *, genres=None):
    """Create the empty book, and take it away again if the enclosed work fails."""
    try:
        selected_genres = normalize([] if genres is None else genres)
    except ValueError as error:
        raise BookError('Choose genres from the list.') from error
    author = resolve_name(const.LIBRARY_DIR, author or default_author())
    working = not title.strip()
    name = _untitled_name(author) if working else folder_name(title)
    if not working and name.casefold() in taken_names(author):
        raise BookError(f'{author} already has a book called “{name}”. Choose another title.')
    try:
        with storage.book_lock(author, name, exclusive=True):
            path = storage.book_path(const.LIBRARY_DIR, author, name)
            path.parent.mkdir(exist_ok=True)
            try:
                path.mkdir()
            except FileExistsError as error:
                raise BookError(f'{author} already has a book called “{name}”. Choose another title.') from error
            try:
                config = {MARKER: str(story_id)}
                if selected_genres:
                    config['genres'] = selected_genres
                if not working and title != name:
                    config[SHOWN] = title  # The folder name can't hold every character.
                write_json(path / 'config.json', config)
                _match_owner(path)
                yield BookLink('linked', author, name), working
            except BaseException:
                _discard(path)
                raise
    except storage.StorageError as error:
        raise BookError(str(error)) from error


def marker(path):
    try:
        found = read_json(Path(path) / 'config.json')
    except (OSError, ValueError):
        return None
    return found.get(MARKER) if isinstance(found, dict) else None


def _search(story_id, author):
    """Look for the marker under the author first, then across the Library."""
    root = Path(const.LIBRARY_DIR)
    own = root / author
    directories = [own] if own.is_dir() else []
    directories += [path for path in root.iterdir()
                    if path != own and path.is_dir() and not path.name.startswith('.')]
    for directory in directories:
        try:
            books = sorted(directory.iterdir())
        except OSError:
            continue
        for path in books:
            if marker(path) == str(story_id):
                return directory.name, path.name
    return None


def find_book(story_id, author, title):
    """Return the book's present place, following renames and moves."""
    author = resolve_name(const.LIBRARY_DIR, author)
    path = Path(const.LIBRARY_DIR) / author / title
    if marker(path) == str(story_id):
        return BookLink('linked', author, title)
    found = _search(story_id, author)
    if found:
        return BookLink('linked', *found)
    if path.is_symlink() and not path.exists():
        return BookLink('unavailable', author, title,
                        'The book is on a drive that isn’t connected. The story is safe here.')
    if path.exists():
        return BookLink('missing', author, title,
                        'A different book now uses this name, so the two are no longer linked.')
    return BookLink('missing', author, title,
                    'The book folder is gone from the Library. The story is safe here.')


def _has_records(author, title):
    from sqlalchemy import select
    from artifact_editor.db import session_scope
    from artifact_editor.db.models import Author, Book
    with session_scope() as db:
        return db.scalar(select(Book.id).join(Author, Book.author_id == Author.id)
                         .where(Author.name == author, Book.title == title)) is not None


def rename_empty(story_id, link, title):
    """Rename the folder while it holds nothing but its config.

    Returns the folder name in use afterwards. The app has no way to rename a
    book that has chapters or media, so such a folder keeps its name.
    """
    name = folder_name(title)
    if name == link.title:
        return name
    path = storage.location_roots()['active'] / link.author / link.title
    try:
        # A book in use by a job can't be locked, but it isn't empty either.
        if path.is_symlink() or [item.name for item in path.iterdir()] != ['config.json']:
            return link.title
        with storage.book_lock(link.author, link.title, exclusive=True):
            if (path.is_symlink() or marker(path) != str(story_id)
                    or [item.name for item in path.iterdir()] != ['config.json']
                    or _has_records(link.author, link.title)):
                return link.title
            if name.casefold() != link.title.casefold() and name.casefold() in taken_names(link.author):
                raise BookError(f'{link.author} already has a book called “{name}”. Choose another title.')
            move_no_replace(path, path.with_name(name))
            return name
    except (storage.StorageError, RenameError) as error:
        raise BookError(str(error)) from error


def show_title(story_id, link, title, previous):
    """Have the book show the story's title, unless the person gave the book another one.

    ``previous`` is the story's title until now.
    """
    path = Path(const.LIBRARY_DIR) / link.author / link.title / 'config.json'
    try:
        with storage.book_lock(link.author, link.title):
            if marker(path.parent) != str(story_id):
                return
            config = read_json(path)
            shown = config.get(SHOWN)
            wanted = title if title != link.title else None
            if shown == wanted or shown not in (None, '', previous, link.title):
                return
            if wanted:
                config[SHOWN] = wanted
            else:
                config.pop(SHOWN)
            found = path.stat()
            write_json(path, config)
            path.chmod(found.st_mode & 0o777)
            os.chown(path, found.st_uid, found.st_gid)
    except (storage.StorageError, OSError, json.JSONDecodeError) as error:
        raise BookError('The book is busy, so its title could not be changed. Try again shortly.') from error


def unlink_book(story_id, link):
    """Remove only the marker, leaving the book itself alone."""
    path = Path(const.LIBRARY_DIR) / link.author / link.title
    if link.state != 'linked' or marker(path) != str(story_id):
        return
    try:
        with storage.book_lock(link.author, link.title, exclusive=True):
            config = read_json(path / 'config.json')
            config.pop(MARKER, None)
            mode, owner = (path / 'config.json').stat().st_mode & 0o777, (path / 'config.json').stat()
            write_json(path / 'config.json', config)
            (path / 'config.json').chmod(mode)
            os.chown(path / 'config.json', owner.st_uid, owner.st_gid)
    except (storage.StorageError, OSError, json.JSONDecodeError) as error:
        raise BookError('The book is busy, so it could not be unlinked. Try again shortly.') from error


# Chapter text, read and written the way the app's own text import does it

PREVIOUS = 'story-builder-previous'
_TEXT_FILES = ('chapter.txt', 'chapter.sections.json', 'chapter.delta.json')


def _chapter_path(link, number):
    return Path(const.LIBRARY_DIR) / link.author / link.title / 'chapter' / f'{number:04}'


@contextmanager
def chapter_open(link, number):
    """Hold the book and this chapter's text still, so nothing changes between looking and writing."""
    from filelock import FileLock
    from artifact_editor.author.author import Author
    from artifact_editor.book.pages import sections_path
    from artifact_editor.chapter.chapter import Chapter
    try:
        with storage.book_lock(link.author, link.title):
            chapter = Chapter(Author(link.author), link.title, number)
            path, new = sections_path(chapter), not _chapter_path(link, number).exists()
            path.parent.mkdir(parents=True, exist_ok=True)
            with FileLock(str(path) + '.lock', timeout=10):
                yield chapter
            if new:
                _match_tree(_chapter_path(link, number).parent)
    except storage.StorageError as error:
        raise BookError(str(error)) from error


def chapter_text(chapter):
    """The story text BookAdaptor has for this chapter now, without its title pages."""
    from artifact_editor.book.pages import load_sections
    return ''.join(op['insert'] for section in load_sections(chapter) for op in section['ops']
                   if section.get('section_type', 'chapter_text') == 'chapter_text').strip()


def sections_edited(chapter):
    """Identify prose formatting or section edits that leave plain text unchanged."""
    from artifact_editor.book.pages import load_sections, prepare_sections

    if not chapter.has_text():
        return False
    ops = [{'insert': chapter.load_txt()}]
    if chapter.config.get('story_script'):
        original = prepare_sections(chapter, sections=[
            {'section_type': 'chapter_text', 'typesetting_method': 'plain', 'ops': ops},
        ])
    else:
        original = prepare_sections(chapter, delta={'ops': ops})
    return _own_sections(load_sections(chapter)) != _own_sections(original)


def _own_sections(sections):
    """The sections that aren't made from a template, without what the text editor adds just by saving them."""
    own = [{key: value for key, value in section.items() if key != 'template'}
           for section in sections if not section.get('template')]
    for section in own:
        ops = section['ops'] = [dict(op) for op in section['ops']]
        while ops and not ops[-1].get('attributes'):  # Quill always ends its text with a line break.
            ops[-1]['insert'] = ops[-1]['insert'].rstrip('\n')
            if ops[-1]['insert']:
                break
            ops.pop()
    return own


@dataclass(frozen=True)
class ChapterTitle:
    current: str  # What the book calls the chapter.
    wanted: str  # What the story calls it.
    edited: bool  # Someone changed it in the book, so it stays.


def _chapter_title(own, number, title):
    default = f'Chapter {number}'
    current, wanted = own.get('chapter_title') or default, ' '.join(title.split()) or default
    return ChapterTitle(current, wanted, current not in (own.get(TITLE_GIVEN) or default, wanted))


def chapter_title(link, number, title):
    """Compare a chapter's title in the book with the story's. Creates nothing."""
    from artifact_editor import config
    try:
        return _chapter_title(config.get_config(f'{link.author}/{link.title}/chapter/{number:04}'), number, title)
    except (OSError, ValueError):
        log.warning('Could not read a chapter title from the linked book', exc_info=True)
        return None


def _give_title(chapter, title):
    """Name the chapter as the story does, unless it was renamed in the book.

    Only the chapter's own settings are saved. ``set_chapter_title`` would also
    copy the book's settings into the chapter, where later changes can't reach them.
    """
    from artifact_editor import config
    own = config.get_config(chapter.chapterdir)
    found = _chapter_title(own, chapter.number, title)
    if found.edited or (found.current == found.wanted and own.get(TITLE_GIVEN, found.wanted) == found.wanted
                        and (TITLE_GIVEN in own or not title.strip())):
        return
    own.update({'chapter_title': found.wanted, TITLE_GIVEN: found.wanted})
    config.save_config(chapter.chapterdir, own)
    _match_tree(Path(const.LIBRARY_DIR) / chapter.chapterdir.lstrip('/') / 'config.json')
    chapter.config.update(own)
    chapter.chapter_title = found.wanted


def write_chapter(chapter, text, title=None, *, script_passages=None):
    """Keep what is there, save ``text`` as the chapter, and return it as BookAdaptor reads it back.

    ``title`` is the chapter's own title, "" if it has none yet, or None to leave titles alone.
    """
    from artifact_editor.book.pages import save_raw_chapter, sections_path
    folder = sections_path(chapter).parent
    kept = [folder / name for name in _TEXT_FILES if (folder / name).is_file()]
    if kept:
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
        previous = folder / PREVIOUS / stamp
        previous.mkdir(parents=True)
        for path in kept:
            shutil.copy2(path, previous / path.name)
    if title is not None:
        _give_title(chapter, title)  # First, because the chapter's title page is made from it.
    if script_passages is None:
        save_raw_chapter(chapter, text, chapter.config)
    else:
        from artifact_editor import config
        from . import script_import
        own = config.get_config(chapter.chapterdir)
        own.update(story_script=True, story_script_layout=script_import.LAYOUT)
        config.save_config(chapter.chapterdir, own)
        chapter.config.update(story_script=True, story_script_layout=script_import.LAYOUT)
        script_import.write(chapter, script_passages, text)
    _match_tree(folder if script_passages is None else folder.parent)
    return chapter_text(chapter)


def script_layout(link, number):
    """Which version of the converter put this chapter's script in the book, or None if there is no script there."""
    if link.state != 'linked':
        return None
    try:
        own = json.loads((_chapter_path(link, number) / 'config.json').read_text())
    except (OSError, ValueError):
        return None
    return own.get('story_script_layout', 1) if own.get('story_script') else None


def book_text_hash(link, number):
    """Fingerprint the chapter's text in the book, or None if it has none. Creates nothing."""
    folder = _chapter_path(link, number) / 'english'
    if link.state != 'linked' or not any((folder / name).is_file() for name in _TEXT_FILES):
        return None
    try:
        with chapter_open(link, number) as chapter:
            text = chapter_text(chapter)
    except (BookError, OSError, ValueError):
        log.warning('Could not read a chapter from the linked book', exc_info=True)
        return None
    return text_hash(text) if text else None


def _match_tree(path):
    """Give files the web container made as root the book folder's owner."""
    owner = next(parent for parent in path.parents if (parent / 'config.json').is_file() and marker(parent)).stat()
    for item in (path, *path.rglob('*')):
        try:
            if item.stat().st_uid != owner.st_uid:
                os.chown(item, owner.st_uid, owner.st_gid)
        except OSError:
            log.warning('Could not match the owner of a file in a StoryBuilder chapter')
