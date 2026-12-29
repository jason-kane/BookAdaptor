"""Replace a chapter's text in the linked book, along with everything the app made from the old text.

A chapter that has phrases can't simply be given other words: its recordings, pictures,
sounds, and saved runs all belong to the old ones, and a paused run carries on with the
old text it saved when it is resumed. So this first keeps a complete, checked copy of the chapter,
then removes that work with the app's own actions, and only then writes the draft.
``restore`` puts a kept copy back.
"""
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import glob
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import re
import shutil
import time

import const
from sqlalchemy import text as sql

from artifact_editor.library import storage

from . import books, catalog, drafting, jobs, phrase_sync, script_repair, store

log = logging.getLogger(__name__)
BACKUPS = 'chapter-backups'  # In the book's folder, so it goes where the book goes.
LANGUAGE = 'english'
KEPT = {'config.json', 'characters'}  # Settings, title page, and portraits aren't made from the text.
RUNS = {'one-shot.json': lambda state: 'One Shot',
        'six-shooter.json': lambda state: 'Score' if state.get('rounds') == 20 or state.get('director') == 'video' else 'Six Shooter'}
SPARE = 1_000_000_000  # Bytes to leave free on the drive after a copy.


class Refused(ValueError):
    """Nothing was changed, and why."""


class Changed(Refused):
    """The chapter isn't what the person was shown."""


class Stopped(Exception):
    """A step failed after the copy was made. ``backup`` puts everything back."""
    def __init__(self, step, backup, reason):
        super().__init__(reason)
        self.step, self.backup, self.reason = step, backup, reason


@dataclass(frozen=True)
class Contents:
    """What a chapter holds that was made from its text."""
    words: int
    phrases: int = 0
    recordings: int = 0
    pictures: int = 0
    planned: int = 0
    animations: int = 0
    scenes: int = 0
    sounds: int = 0
    pauses: int = 0
    props: int = 0
    pages: bool = False
    outline: bool = False
    director: bool = False
    video: bool = False
    paused: tuple = ()
    voices: int = 0  # Speakers chosen by hand.
    own_sounds: int = 0
    placed: int = 0  # Pictures placed by hand.
    size: int = 0
    seen: str = ''
    sections_edited: bool = False


@dataclass(frozen=True)
class Backup:
    name: str
    made_at: datetime
    reason: str
    state: str
    contents: dict
    size: int


# What is there

def _book(link):
    return Path(const.LIBRARY_DIR) / link.author / link.title


def has_work(link, number):
    """The app has made something from this chapter's text. Reads no database."""
    if link.state != 'linked':
        return False
    folder = books._chapter_path(link, number)
    return (any((folder / LANGUAGE / name).is_file() for name in (
        'chapter-phrases-split.json', 'chapter.pdf', 'plot-outline.json',
        'director-review.json', 'director-progress.json', *RUNS,
    )) or any((folder / 'paragraphs').glob('*/*')))


def rerender_time(link, number, contents, words):
    """Estimate the work the warning lists, using a comparable render when available."""
    from redis.exceptions import RedisError
    from task_timing import format_seconds, number as seconds_value

    scale = words / contents.words if words and contents.words else 1
    folder = books._chapter_path(link, number) / LANGUAGE
    previous = [state['job_id'] for name in RUNS if (state := _json(folder / name)).get('job_id')
                and state.get('status') == 'complete']
    if contents.video and previous:
        try:
            with jobs.redis_connection() as client:
                durations = [seconds_value(client.hget(f'video_job:{job_id}', 'duration_seconds'), 0)
                             for job_id in previous]
            if max(durations) > 0:
                elapsed = max(60, math.ceil(max(durations) * scale / 60) * 60)
                return f'About {format_seconds(elapsed)}, based on the previous render and the new draft length.'
        except RedisError:
            log.warning('Could not read prior render timings for StoryBuilder', exc_info=True)
    # Broad planning rates for chapters without retained timings. Counts come
    # from the work actually being replaced, including hand-edited timelines.
    seconds = (contents.phrases * 2 + contents.recordings * 4 + contents.pictures * 30
               + contents.animations * 120 + contents.scenes * 15 + contents.sounds * 10
               + 120 * bool(contents.outline or contents.director)
               + 15 * contents.pages + 60 * contents.video)
    if not seconds:
        return 'No generated media to rebuild.'
    low = max(1, math.floor(seconds * scale / 60))
    high = max(low + 1, math.ceil(seconds * scale * 3 / 60))
    return f'Roughly {format_seconds(low * 60)}–{format_seconds(high * 60)}, based on the work being replaced.'


def phrase_rerender_time(contents, patch):
    from task_timing import format_seconds

    if not patch.changes and not patch.shots:
        return 'No media to rebuild.'
    words = sum(len(text.split()) for _, _, text, _ in patch.changes)
    speech = len(patch.changes) * 4 + words / 3
    shots = len(patch.shots) * 30 + sum(bool(clip) for _, _, _, _, clip in patch.shots) * 120
    encode = 30 + contents.words / 10 if contents.video else 0
    seconds = speech + shots + encode
    short = max(15, math.ceil(seconds / 15) * 15)
    long = max(short + 15, math.ceil(seconds * 3 / 15) * 15)
    return f'Roughly {format_seconds(short)}–{format_seconds(long)} for the affected work.'


def _chapter(link, number):
    from artifact_editor.author.author import Author
    from artifact_editor.chapter.chapter import Chapter
    return Chapter(Author(link.author), link.title, number)


def _json(path):
    try:
        found = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _files(folder):
    """Every file under ``folder``, as relative names."""
    return sorted(path.relative_to(folder).as_posix() for path in folder.rglob('*')
                  if path.is_symlink() or path.is_file())


def _unfinished(folder):
    """Saved runs that a Resume button would carry on, with the old text they hold."""
    found = []
    for file, name in RUNS.items():
        state = _json(folder / LANGUAGE / file)
        if state and state.get('status') != 'complete':
            found.append((name(state), state.get('job_id')))
    return found


def look(link, number, chapter=None):
    """Count what replacing the text would remove, and fingerprint it."""
    from artifact_editor.book.pages import sections_revision

    chapter = chapter or _chapter(link, number)
    folder, tree, words = books._chapter_path(link, number), chapter.get_xml(), books.chapter_text(chapter)
    english = folder / LANGUAGE
    find = tree.find_all
    names = _files(folder)
    media = [(name, (folder / name).stat().st_size) for name in names
             if name.startswith('paragraphs/') and not name.endswith(('.lock', '.xml')) and (folder / name).exists()]
    paused = tuple(name for name, _ in _unfinished(folder))
    seen = hashlib.sha256(json.dumps([sections_revision(chapter), str(tree), media, paused]).encode()).hexdigest()
    # The first converter didn't mark its sounds. They are the ones with a wording to make them from.
    first_layout = chapter.config.get('story_script') and not chapter.config.get('story_script_layout')
    return Contents(
        words=len(words.split()), phrases=len(find('phrase')), recordings=len(find('phrase', src=True)),
        pictures=len(find('image', src=True)), planned=len(find('image')), animations=len(find('image', animated_src=True)),
        scenes=len(find('scene')), sounds=len(find('sound')), pauses=len(find('silence')),
        props=len(_json(folder / 'props.json')), pages=(english / 'chapter.pdf').is_file(),
        outline=(english / 'plot-outline.json').is_file(),
        director=any((english / name).is_file() for name in ('director-review.json', 'director-progress.json')),
        video=Path(chapter.get_video_filename()).is_file(), paused=paused,
        voices=sum(phrase.get('script_speaker', phrase['speaker'] if phrase.get('script_mode') else None) != phrase.get('speaker')
                   for phrase in find('phrase', speaker_source='manual')),  # A script's own speakers weren't chosen here.
        own_sounds=sum(not (sound.get('director_sound_key') or sound.get('script_sound')
                            or first_layout and sound.get('requested_description')) for sound in find('sound')),
        placed=sum('"origin": "manual"' in json.dumps(dict(image.attrs)).replace('\\', '') for image in find('image')),
        size=sum((folder / name).lstat().st_size for name in names), seen=seen,
        sections_edited=books.sections_edited(chapter))


# Holding it still

@contextmanager
def _held(link, number):
    """Keep every job and page away from the book, and refuse if any work on it is waiting or running."""
    from artifact_editor.chapter.persistence import uses_postgres
    if link.state != 'linked':
        raise Refused(link.message)
    if not uses_postgres():
        raise Refused('This needs BookAdaptor’s database, which isn’t in use here.')
    try:
        chapter = _chapter(link, number)  # Before the lock, because opening a chapter takes it too.
    except storage.StorageError as error:
        raise Refused('Something is using this book right now. Try again when it has finished.') from error
    lock = None
    for _ in range(20):  # Pages hold the book for a moment while they load.
        lock = storage.book_lock(link.author, link.title, exclusive=True)
        try:
            lock.__enter__()
            break
        except storage.StorageError:
            lock = None
            time.sleep(.25)
    if lock is None:
        raise Refused('Something is using this book right now. Try again when it has finished.')
    try:
        client = jobs.redis_connection()
        try:
            try:
                storage.assert_active(link.author, link.title)
            except storage.StorageError as error:
                raise Refused(str(error)) from error
            try:
                storage.check_jobs(client, link.author, link.title)
            except storage.StorageError as error:
                raise Refused('BookAdaptor has a job waiting or running for this book. '
                              'Let it finish, or cancel it, and then try again.') from error
            english = books._chapter_path(link, number) / LANGUAGE
            english.mkdir(parents=True, exist_ok=True)
            yield chapter, client
        finally:
            client.close()
    finally:
        lock.__exit__(None, None, None)


# Keeping a copy

# Each table's rows for one chapter, in the order they can be put back.
_ITEMS = 'IN (SELECT id FROM timeline_items WHERE chapter_id = :chapter)'
_ROWS = {
    'chapters': 'id = :chapter', 'media_assets': 'chapter_id = :chapter', 'sections': 'chapter_id = :chapter',
    'paragraphs': 'chapter_id = :chapter', 'props': 'chapter_id = :chapter', 'timeline_items': 'chapter_id = :chapter',
    'phrases': f'id {_ITEMS}', 'images': f'id {_ITEMS}', 'scenes': f'id {_ITEMS}', 'silences': f'id {_ITEMS}',
    'sounds': f'id {_ITEMS}', 'image_characters': f'image_id {_ITEMS}', 'image_loras': f'image_id {_ITEMS}',
    'image_props': f'image_id {_ITEMS}', 'tasks': 'chapter_id = :chapter',
    'task_dependencies': 'task_id IN (SELECT id FROM tasks WHERE chapter_id = :chapter)',
}
# Rows that point outside the chapter, at things that may be gone by the time a copy is put back.
_LOOSE = {'phrases': {'speaker_id': 'characters'}}
_NEEDS = {'image_characters': ('character_id', 'characters'), 'image_loras': ('lora_id', 'loras')}


def _chapter_id(db, link, number):
    return db.scalar(sql('SELECT c.id FROM chapters c JOIN books b ON b.id = c.book_id JOIN authors a ON a.id = b.author_id '
                         'WHERE a.name = :author AND b.title = :title AND c.number = :number AND c.language = :language'),
                     {'author': link.author, 'title': link.title, 'number': number, 'language': LANGUAGE})


def _database(link, number):
    """The chapter's rows as JSON. PostgreSQL writes it and reads it back, so no value changes on the way."""
    from artifact_editor.db import session_scope
    with session_scope() as db:
        chapter = _chapter_id(db, link, number)
        parts = [f'"{table}": ' + db.scalar(sql(
            f"SELECT coalesce(json_agg(row_to_json(t) ORDER BY row_to_json(t)::text), '[]')::text FROM {table} t WHERE {where}"),
            {'chapter': chapter}) for table, where in _ROWS.items()]
    return '{' + ',\n'.join(parts) + '}\n'


def _hash(path):
    with path.open('rb') as file:
        return hashlib.file_digest(file, 'sha256').hexdigest()


def _copy(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    if source.is_symlink():
        target.unlink(missing_ok=True)
        os.symlink(os.readlink(source), target)
        return 'link:' + os.readlink(source)
    shutil.copy2(source, target)
    return _hash(source)


def _same(path, expected):
    if path.is_symlink():
        return expected == 'link:' + os.readlink(path)
    return path.is_file() and _hash(path) == expected


def _output(chapter):
    """Pictures and clips for this chapter that ComfyUI still holds. The app would offer them for the new text."""
    folder = Path(const.COMFY_DIRS['artifactserver']['OUTPUT_DIR'])
    return sorted(Path(path) for path in glob.glob(glob.escape(str(folder / chapter.nice)) + '_*') if os.path.isfile(path))


def _write(path, value):
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2))
    temporary.replace(path)


README = """A complete copy of chapter {number} of this book, made by StoryBuilder on {when}
before {reason}.

To put it back, open the story in StoryBuilder, choose "Earlier copies" on the
episode, and press "Put this copy back". That checks this copy first.

  chapter/        the chapter's folder: text, recordings, pictures, animations, pages, saved runs
  output/         its pictures and clips from ComfyUI's output folder
  database.json   its rows in the app's database
  manifest.json   what is here, with a checksum for every file

Nothing here is used by the app. Delete the folder when you no longer want it.
"""


def _keep(link, number, chapter, story, contents, reason):
    """Copy the whole chapter and prove the copy is good. Returns its folder name."""
    source, home = books._chapter_path(link, number), _book(link) / BACKUPS
    home.mkdir(exist_ok=True)
    names, extra = _files(source), _output(chapter)
    size = sum((source / name).lstat().st_size for name in names) + sum(path.stat().st_size for path in extra)
    if shutil.disk_usage(home).free < size + SPARE:
        raise Refused(f'There isn’t room on the drive to keep a copy first ({size / 1e6:,.0f} MB), so nothing was changed.')
    now = datetime.now(timezone.utc)
    name = f'{number:04}-{now:%Y%m%dT%H%M%S%fZ}'
    making = home / f'.unfinished-{name}'
    try:
        rows = _database(link, number)
        files = {item: _copy(source / item, making / 'chapter' / item) for item in names}
        output = {path.name: _copy(path, making / 'output' / path.name) for path in extra}
        _write(making / 'database.json', rows)
        row = store.chapter(story, number)
        manifest = {
            'version': 1, 'story_id': str(story.id), 'number': number, 'made_at': now.isoformat(), 'reason': reason,
            'state': 'kept', 'size': size, 'contents': asdict(contents), 'chapter': files, 'output': output,
            'database_sha256': _hash(making / 'database.json'),
            'story': {'book_text_hash': row.book_text_hash,
                      'book_text_seen_at': row.book_text_seen_at and row.book_text_seen_at.isoformat(),
                      'beats': {beat.key: beat.book_text_hash for beat in story.beats if beat.chapter == number}}}
        _write(making / 'manifest.json', manifest)
        _write(making / 'READ ME.txt', README.format(number=number, when=f'{now:%Y-%m-%d %H:%M} UTC', reason=reason))
        _check(making, manifest)
        # What was copied is still what is there.
        if _files(source) != names or _database(link, number) != rows:
            raise OSError('The chapter changed while it was being copied.')
        making.rename(home / name)
    except Exception as error:
        shutil.rmtree(making, ignore_errors=True)
        log.exception('Could not keep a copy of a chapter')
        raise Refused(f'A complete copy couldn’t be made, so nothing was changed. {error}') from error
    books._match_tree(home)
    return name


def _check(folder, manifest):
    """Raise unless every file in a copy is there and unchanged."""
    for part in ('chapter', 'output'):
        bad = [name for name, expected in manifest[part].items() if not _same(folder / part / name, expected)]
        if bad:
            raise OSError(f'{len(bad)} file{"" if len(bad) == 1 else "s"} in the copy can’t be read back, starting with {bad[0]}.')
        if set(_files(folder / part)) != set(manifest[part]):
            raise OSError('The copy has files it shouldn’t have, or is missing some.')
    if _hash(folder / 'database.json') != manifest['database_sha256']:
        raise OSError('The copy’s database rows can’t be read back.')
    json.loads((folder / 'database.json').read_text())


def _mark(link, name, state):
    path = _book(link) / BACKUPS / name / 'manifest.json'
    manifest = json.loads(path.read_text())
    manifest['state'] = state
    _write(path, manifest)
    books._match_tree(path)


def backups(link, number):
    """The copies kept of one chapter, newest first."""
    found = []
    if link.state == 'linked':
        for path in (_book(link) / BACKUPS).glob(f'{number:04}-*/manifest.json'):
            manifest = _json(path)
            if manifest.get('version') == 1:
                found.append(Backup(path.parent.name, datetime.fromisoformat(manifest['made_at']), manifest['reason'],
                                    manifest['state'], manifest['contents'], manifest['size']))
    return sorted(found, key=lambda backup: backup.name, reverse=True)


# Taking the old work away

def _clear_work(chapter):
    """Remove what was made from the text, with the app's own actions."""
    from artifact_editor.chapter import timeline
    from artifact_editor.chapter.director_reset import clear_changes
    from artifact_editor.chapter.import_state import remove_all_phrases
    from artifact_editor.props.props import save_props
    clear_changes(chapter, 'The chapter’s text was replaced from StoryBuilder.')  # First: it refuses if Director is busy.
    timeline.remove_all_animations(chapter)
    timeline.detach_all_images(chapter)
    timeline.remove_all_audio(chapter)
    remove_all_phrases(chapter)
    save_props(chapter, {})
    tree = chapter.get_xml()
    tree.find('chapter').clear()  # Scenes, sounds, pauses, and the paragraphs that held them.
    chapter.save_timeline()


def _clear_files(link, number, *, all_of_it=False):
    """Remove the chapter's remaining files, such as saved runs, scene pictures, and Director's notes.

    Locks stay, because another process may be waiting on one. So do other languages.
    """
    folder = books._chapter_path(link, number)
    for path in folder.iterdir():
        if path.name == LANGUAGE:
            for inner in path.iterdir():
                if inner.name.endswith('.lock') or (inner.name == books.PREVIOUS and not all_of_it):
                    continue
                _remove(inner)
        elif path.name.endswith('.lock') or path.name in KEPT or (path / 'chapter.sections.json').exists():
            continue
        else:
            _remove(path)


def _remove(path):
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def _close_runs(client, link, number, runs):
    """Show the old text's paused runs as cancelled wherever the app still lists them as paused."""
    from cpu_queue import finish_cancelled_render
    actions = {'One Shot': 'textoviva_one_shot', 'Six Shooter': 'textoviva_six_shooter', 'Score': 'textoviva_score'}
    for name, job_id in runs:
        if job_id and client.exists(f'video_job:{job_id}'):
            finish_cancelled_render(client, {
                'job_id': job_id, 'action': actions[name], 'label': name, 'author': link.author, 'title': link.title,
                'chapter_number': number, 'language': LANGUAGE})


def ready(story, number, *, updating=False):
    """The draft can go in the book. Returns its state, or says what is missing."""
    try:
        if updating and not store.chapter(story, number).book_text_hash:
            raise Refused('Put this draft in the book once before syncing edits.')
        # A script that is already in the book is only converted again, so its words need no new check.
        converting = drafting.script.settings(story) and drafting.chapter_state(story, number).in_book == 'same'
        state = drafting.ready(story, number, require_check=not (updating or converting))
    except store.Invalid as error:
        raise Refused(str(error)) from error
    if drafting.active_run(story):
        raise Refused('This story is being drafted. Wait for it to finish, or stop it, and then try again.')
    return state


def draft_revision(story, state):
    """Bind the confirmation to the StoryBuilder text, script cues, and title shown."""
    return books.text_hash(json.dumps([
        drafting.part_title(story, state.number),
        [drafting.book_fingerprint(draft) if draft else None for _, _, draft in state.passages],
    ], ensure_ascii=False))


def sync(story, number):
    """Sync a published draft if the book still holds only our original text."""
    if not store.chapter(story, number).book_text_hash:
        return False
    state = ready(story, number, updating=True)
    if state.in_book == 'same':
        return False
    link = books.find_book(story.id, story.book_author, story.book_title)
    with _held(link, number) as (chapter, _):
        if (has_work(link, number) or Path(chapter.get_video_filename()).is_file()
                or chapter.get_xml().find(['phrase', 'image', 'scene', 'sound', 'silence'])):
            return True
        existing = books.chapter_text(chapter)
        if (books.text_hash(existing) != store.chapter(story, number).book_text_hash
                or books.sections_edited(chapter)):
            return True
        written = drafting.write_part(chapter, story, state)
        drafting.went_in(story, number, state, written)
    return False


def replace(story, number, seen, *, revision='', updating=False, phrases_only=False, repair=False):
    """Put the draft in the book in place of the chapter's text and everything made from it.

    ``seen`` is the fingerprint the person was shown. Returns the kept copy's name.
    """
    state = ready(story, number, updating=updating or phrases_only or repair)
    if (updating or phrases_only or repair) and draft_revision(story, state) != revision:
        raise Changed('The StoryBuilder draft changed after you opened this warning. Review it again before updating the book.')
    link = books.find_book(story.id, story.book_author, story.book_title)
    word = catalog.of(story).word.lower()
    with _held(link, number) as (chapter, client):
        contents = look(link, number, chapter)
        if contents.seen != seen:
            raise Changed(f'This {word} changed in the book since you opened this. Look again before replacing it.')
        patch, save = None, phrase_sync.apply
        if repair:
            patch, save = script_repair.plan(chapter, state, store.chapter(story, number).book_text_hash), script_repair.apply
            if patch is None:
                raise Changed('The script and the book no longer match, so this can’t be put right line by line.')
        elif phrases_only:
            patch = phrase_sync.plan(chapter, state, store.chapter(story, number).book_text_hash)
            if patch is None:
                raise Changed('The edit no longer fits the existing phrases. Review the updated warning.')
        runs = _unfinished(books._chapter_path(link, number))
        reason = 'putting the script’s timeline right' if repair else 'updating individual phrases' if patch is not None else 'replacing its text'
        name = _keep(link, number, chapter, story, contents, reason)
        step = 'putting the timeline right' if repair else 'updating the changed phrases' if patch is not None else 'removing the phrases, recordings, and pictures'
        try:
            if patch is not None:
                written = save(chapter, patch)
                folder = books._chapter_path(link, number) / LANGUAGE
                for filename in RUNS:
                    path = folder / filename
                    if (saved := _json(path)) and saved.get('status') != 'complete':
                        path.unlink()
            else:
                _clear_work(chapter)
                step = 'removing the rest of the old work'
                _clear_files(link, number)
                step = 'writing the new text'
                written = drafting.write_part(chapter, story, state)
            if books.text_hash(written) != books.text_hash(drafting.whole_text(state)):
                raise OSError('The book’s text didn’t read back as the draft.')
            step = 'closing the paused runs'
            _close_runs(client, link, number, runs)
            drafting.went_in(story, number, state, written)
            _mark(link, name, 'replaced')
        except Exception as error:
            log.exception('Replacing a chapter stopped while %s', step)
            try:
                _mark(link, name, 'stopped')
            except (OSError, ValueError):
                log.exception('Could not note on the copy that replacing it stopped')
            raise Stopped(step, name, str(error)) from error
    return name


# Putting a copy back

def _put_rows_back(db, link, number, document):
    old = json.loads(document)['chapters']
    current = _chapter_id(db, link, number)
    if not old:
        return
    if current is None or str(current) != old[0]['id']:
        raise Refused('The chapter with this number in the book isn’t the one this copy was made from.')
    given = {'chapter': current, 'document': document}
    kept = db.execute(sql('SELECT id, reference_asset_id FROM characters WHERE reference_asset_id IN '
                          '(SELECT id FROM media_assets WHERE chapter_id = :chapter)'), given).all()
    for table in ('tasks', 'timeline_items', 'paragraphs', 'sections', 'props', 'media_assets'):
        db.execute(sql(f'DELETE FROM {table} WHERE chapter_id = :chapter'), given)
    for table in _ROWS:
        columns = [name for name, in db.execute(sql(
            'SELECT attname FROM pg_attribute WHERE attrelid = CAST(:table AS regclass) AND attnum > 0 AND NOT attisdropped '
            'ORDER BY attnum'), {'table': table})]
        rows = f"jsonb_populate_recordset(NULL::{table}, CAST(:document AS jsonb) -> '{table}') r"
        if table == 'chapters':
            pairs = ', '.join(f'{name} = r.{name}' for name in columns if name not in ('id', 'book_id', 'number'))
            db.execute(sql(f'UPDATE chapters c SET {pairs} FROM {rows} WHERE c.id = r.id'), given)
            continue
        loose = _LOOSE.get(table, {})
        values = ', '.join(f'(SELECT x.id FROM {loose[name]} x WHERE x.id = r.{name})' if name in loose else f'r.{name}'
                           for name in columns)
        needed = 'WHERE EXISTS (SELECT 1 FROM {1} x WHERE x.id = r.{0})'.format(*_NEEDS[table]) if table in _NEEDS else ''
        db.execute(sql(f'INSERT INTO {table} ({", ".join(columns)}) SELECT {values} FROM {rows} {needed}'), given)
    for character, asset in kept:
        db.execute(sql('UPDATE characters SET reference_asset_id = :asset WHERE id = :character '
                       'AND EXISTS (SELECT 1 FROM media_assets WHERE id = :asset)'), {'asset': asset, 'character': character})


def restore(story, number, name):
    """Put a kept copy back as it was, after keeping what is there now. Returns the new copy's name."""
    from artifact_editor.db import session_scope
    if not re.fullmatch(rf'{number:04}-\d{{8}}T\d+Z', name or ''):
        raise Refused('No such copy.')
    link = books.find_book(story.id, story.book_author, story.book_title)
    home = _book(link) / BACKUPS / name
    manifest = _json(home / 'manifest.json')
    if link.state != 'linked' or manifest.get('version') != 1 or manifest.get('story_id') != str(story.id):
        raise Refused('That copy isn’t there any more, or it belongs to another story.')
    with _held(link, number) as (chapter, _):
        try:
            _check(home, manifest)
        except (OSError, ValueError) as error:
            raise Refused(f'That copy is damaged, so nothing was changed. {error}') from error
        now = _keep(link, number, chapter, story, look(link, number, chapter), 'putting an earlier copy back')
        folder, output = books._chapter_path(link, number), Path(const.COMFY_DIRS['artifactserver']['OUTPUT_DIR'])
        try:
            with session_scope() as db:  # The rows are only saved once every file is back.
                _put_rows_back(db, link, number, (home / 'database.json').read_text())
                _clear_files(link, number, all_of_it=True)
                for item, expected in manifest['chapter'].items():
                    if item.startswith('characters/') and (folder / item).exists():
                        continue  # Portraits belong to the book, and this one may be newer.
                    _copy(home / 'chapter' / item, folder / item)
                    if not _same(folder / item, expected):
                        raise OSError(f'{item} didn’t copy back correctly.')
                output.mkdir(parents=True, exist_ok=True)
                for item in manifest['output']:
                    _copy(home / 'output' / item, output / item)
            books._match_tree(folder)
            row, saved = store.chapter(story, number), manifest['story']
            row.book_text_hash = saved['book_text_hash']
            row.book_text_seen_at = saved['book_text_seen_at'] and datetime.fromisoformat(saved['book_text_seen_at'])
            for beat in story.beats:
                if beat.key in saved['beats']:
                    beat.book_text_hash = saved['beats'][beat.key]
        except Exception as error:
            log.exception('Putting a kept chapter back stopped')
            raise Stopped('putting the copy back', name, str(error)) from error
    return now
