"""Book source inventory, uploads, and durable alignment job submission."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import uuid

IMAGE_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.webp', '.gif', '.tif', '.tiff', '.bmp'}
AUDIO_EXTENSIONS = {'.mp3', '.wav', '.flac', '.m4a', '.ogg'}
QUEUE = 'source_audio_jobs'
CITATION_FIELDS = (
    ('artist', 'Artist'), ('title', 'Title'), ('year', 'Year'),
    ('medium', 'Medium'), ('source_width', 'Width'),
    ('source_height', 'Height'), ('location', 'Location'),
)
AUDIO_CITATION_FIELDS = (
    ('artist', 'Artist'), ('title', 'Title'), ('year', 'Year'),
    ('medium', 'Medium'), ('duration', 'Duration'), ('location', 'Location'),
)


def citation_fields(name):
    return AUDIO_CITATION_FIELDS if Path(name).suffix.lower() in AUDIO_EXTENSIONS else CITATION_FIELDS


def timing_panel_id(voice):
    return 'book-source-timings-' + hashlib.sha256(voice.encode()).hexdigest()[:16]


def excluded_characters(audio_source):
    path = Path(audio_source) / 'excluded-characters.json'
    return json.loads(path.read_text()) if path.exists() else []


def save_excluded_characters(book, voice, characters):
    if voice not in inventory(book)[1]:
        raise ValueError('Choose an available audio source.')
    tags = sorted(set(line.strip() for line in characters.splitlines() if line.strip()))
    if len(tags) > 1000 or any(len(tag) > 200 for tag in tags):
        raise ValueError('Enter at most 1000 character tags, each at most 200 characters.')
    path = root(book) / 'audio' / voice / 'excluded-characters.json'
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        json.dump(tags, handle, ensure_ascii=False, indent=2)
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return tags


def parse_cast(text):
    """Keep separate credits when a role is performed by multiple people."""
    if len(text) > 20000:
        raise ValueError('Cast attributions must be at most 20000 characters.')
    result = []
    for line in text.splitlines():
        if not line.strip():
            continue
        character, separator, performer = line.partition(':')
        if not separator or not character.strip() or not performer.strip():
            raise ValueError('Enter each cast credit as Character: Performer.')
        if max(len(character.strip()), len(performer.strip())) > 200:
            raise ValueError('Character and performer names must be at most 200 characters.')
        result.append({'character': character.strip(), 'performer': performer.strip()})
    if len(result) > 100:
        raise ValueError('Enter at most 100 cast credits per recording.')
    return result


def cast_text(credits):
    return '\n'.join(f"{credit['character']}: {credit['performer']}" for credit in credits)


def citation_path(book, name):
    """One sidecar per source item; identical basenames stay independent."""
    path = media_path(book, name)
    if path.suffix.lower() not in IMAGE_EXTENSIONS | AUDIO_EXTENSIONS:
        raise ValueError('Citations require an image or audio file.')
    relative = str(path.relative_to(root(book).resolve()))
    digest = hashlib.sha256(relative.encode()).hexdigest()
    return root(book) / '.citations' / f'{digest}.json'


def citation(book, name):
    path = citation_path(book, name)
    data = json.loads(path.read_text()) if path.exists() else {}
    result = dict({key: data.get(key, '') for key, _ in citation_fields(name)},
                  show_citation=data.get('show_citation') is True)
    if Path(name).suffix.lower() in AUDIO_EXTENSIONS:
        result['cast'] = data.get('cast', [])
        result['cast_text'] = cast_text(result['cast'])
    return result


def save_citation(book, name, values):
    path = citation_path(book, name)
    data = {key: values.get(key, '').strip() for key, _ in citation_fields(name)}
    if any(len(value) > 2000 for value in data.values()):
        raise ValueError('Citation fields must be at most 2000 characters.')
    if Path(name).suffix.lower() in AUDIO_EXTENSIONS:
        existing = json.loads(path.read_text()) if path.exists() else {}
        data['cast'] = parse_cast(values['cast']) if 'cast' in values else existing.get('cast', [])
    data['show_citation'] = (media_path(book, name).suffix.lower() in IMAGE_EXTENSIONS
                             and values.get('show_citation') in {'true', 'on', True})
    path.parent.mkdir(exist_ok=True)
    owner = source_owner(book)
    if os.geteuid() == 0:
        os.chown(path.parent, owner.st_uid, owner.st_gid)
    # Publish a complete record atomically, without rewriting other items.
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(data, handle, ensure_ascii=False, indent=2)
            if os.geteuid() == 0:
                os.fchown(handle.fileno(), owner.st_uid, owner.st_gid)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    if 'cast' in data:
        data['cast_text'] = cast_text(data['cast'])
    return data


def root(book):
    return Path(book.bookdir) / 'source'


def source_owner(book):
    """Use the book owner, or its nearest non-root library ancestor for old books."""
    directory = Path(book.bookdir).resolve()
    owner = directory.stat()
    if owner.st_uid != 0:
        return owner
    for parent in directory.parents:
        candidate = parent.stat()
        if candidate.st_uid != 0:
            return candidate
    return owner


def prepare_source_directory(book, directory):
    """Keep source output writable even when older books were created by root."""
    base = root(book).resolve()
    directory = Path(directory).resolve()
    if not directory.is_relative_to(base):
        raise ValueError('Source directory is outside the book source directory.')
    directory.mkdir(parents=True, exist_ok=True)
    if os.geteuid() == 0:
        owner = source_owner(book)
        current = directory
        while True:
            # Preserve deliberate ownership on existing non-root directories.
            if current.stat().st_uid == 0:
                os.chown(current, owner.st_uid, owner.st_gid)
            if current == base:
                break
            current = current.parent


def voice_name(value):
    value = value.strip()
    if not value or value in {'.', '..'} or len(value) > 100 or any(c in value for c in '/\\\x00'):
        raise ValueError('Enter a narrator name without slashes, up to 100 characters.')
    return value


def chapter_number(filename):
    numbers = re.findall(r'\d+', Path(filename).stem)
    return int(numbers[-1]) if numbers else None


def recording_chapter(bookdir: Path, audio: Path) -> int | None:
    """Map a lone recording of an explicitly single-chapter work to chapter one.

    Source filenames can retain collection track numbers or bitrate suffixes;
    those numbers do not describe chapters in a standalone poem.
    """
    config_path = bookdir / 'config.json'
    config = json.loads(config_path.read_text()) if config_path.exists() else {}
    if config.get('SINGLE_CHAPTER') and (bookdir / 'chapter/0001').is_dir():
        recordings = [path for path in audio.parent.iterdir()
                      if path.is_file() and path.suffix.lower() in AUDIO_EXTENSIONS]
        if len(recordings) == 1:
            return 1
    return chapter_number(audio.name)


def inventory(book):
    base = root(book)
    images = sorted(str(p.relative_to(base)) for p in base.rglob('*')
                    if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS and 'audio' not in p.relative_to(base).parts) if base.exists() else []
    voices = {}
    audio = base / 'audio'
    if audio.exists():
        for directory in sorted(p for p in audio.iterdir() if p.is_dir()):
            files = sorted(p for p in directory.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS)
            if files:
                voices[directory.name] = [{'path': str(p.relative_to(base)), 'name': p.name,
                                          'chapter': recording_chapter(Path(book.bookdir), p)} for p in files]
    return images, voices


def media_path(book, name):
    base = root(book).resolve()
    path = (base / name).resolve()
    if not path.is_relative_to(base) or not path.is_file():
        raise ValueError('Source file not found.')
    if path.suffix.lower() not in IMAGE_EXTENSIONS | AUDIO_EXTENSIONS | {'.json', '.log'}:
        raise ValueError('Unsupported source file.')
    return path


def upload(book, files, kind, voice='', chapter=''):
    from werkzeug.utils import secure_filename
    if kind not in {'images', 'audio'} or not files or not any(f.filename for f in files):
        raise ValueError('Choose image or audio files to upload.')
    files = [f for f in files if f.filename]
    base = root(book)
    directory = base / ('images' if kind == 'images' else 'audio/' + voice_name(voice))
    if kind == 'audio' and chapter and (not chapter.isdigit() or int(chapter) < 1 or len(files) != 1):
        raise ValueError('A chapter number may be assigned when uploading one audio file.')
    allowed = IMAGE_EXTENSIONS if kind == 'images' else AUDIO_EXTENSIONS
    owner = source_owner(book)
    prepare_source_directory(book, directory)
    destinations = set()
    # Validate the complete batch before publishing any of its files.
    with tempfile.TemporaryDirectory(dir=directory) as scratch:
        staged = []
        for item in files:
            name = secure_filename(item.filename)
            extension = Path(name).suffix.lower()
            if extension not in allowed:
                raise ValueError(f'Unsupported {kind} file: {item.filename}')
            if kind == 'audio' and chapter:
                name = f'chapter_{int(chapter):04d}{extension}'
            destination = directory / name
            if destination.exists() or destination in destinations:
                raise ValueError(f'{name} already exists. Upload with a different name.')
            destinations.add(destination)
            path = Path(scratch) / name
            item.save(path)
            if os.geteuid() == 0:
                os.chown(path, owner.st_uid, owner.st_gid)
            if kind == 'images':
                from PIL import Image
                try:
                    with Image.open(path) as image:
                        image.verify()
                except Exception as error:
                    raise ValueError(f'{name} is not a readable image.') from error
            else:
                probe = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'a:0',
                    '-show_entries', 'stream=codec_type', '-of', 'json', str(path)], capture_output=True, text=True)
                if probe.returncode or not json.loads(probe.stdout).get('streams'):
                    raise ValueError(f'{name} is not a readable audio file.')
            staged.append((path, destination))
        for path, destination in staged:
            # Hard links fail atomically if another upload won the same filename.
            os.link(path, destination)
    return len(staged)


def job_key(author, title, voice):
    digest = hashlib.sha256(json.dumps([author, title, voice]).encode()).hexdigest()
    return f'source_audio:{digest}'


def events_channel(author, title, voice):
    return job_key(author, title, voice) + ':events'


def enqueue(client, book, voice, chapter=None, retry_only=False):
    _, voices = inventory(book)
    if voice not in voices:
        raise ValueError('Choose an available narrator recording.')
    if not client.exists('source_audio:worker'):
        raise ValueError('The timing worker is unavailable. Start the source_aligner service.')
    if any(item['chapter'] is None for item in voices[voice]):
        raise ValueError('Each recording filename must contain its chapter number.')
    numbers = [item['chapter'] for item in voices[voice]]
    if len(set(numbers)) != len(numbers):
        raise ValueError('There is more than one recording for a chapter. Give each chapter one audio file.')
    if chapter is not None and chapter not in numbers:
        raise ValueError('No recording exists for this chapter.')
    prepare_source_directory(book, root(book) / 'audio' / voice / 'alignment')
    # recording_chapter reads SINGLE_CHAPTER in the unprivileged worker too.
    # Old root-created configs can be mode 0600; retain that mode while giving
    # the library owner access. Subsequent config saves preserve this owner.
    config_path = Path(book.bookdir) / 'config.json'
    if os.geteuid() == 0 and config_path.exists() and config_path.stat().st_uid == 0:
        owner = source_owner(book)
        os.chown(config_path, owner.st_uid, owner.st_gid)
    author = book.author.name
    key = job_key(author, book.title, voice)
    job = {'id': uuid.uuid4().hex, 'author': author, 'title': book.title, 'voice': voice,
           'state': 'queued', 'message': 'Queued for word timing generation.'}
    if chapter is not None:
        job['chapters'] = [chapter]
    if retry_only:
        job['mode'] = 'retry_gaps'
    submitted = client.eval('''
        if redis.call('EXISTS', KEYS[1]) == 1 then return 0 end
        redis.call('SET', KEYS[1], ARGV[1], 'EX', 86400)
        redis.call('SET', KEYS[2], ARGV[2])
        redis.call('LPUSH', KEYS[3], ARGV[2])
        redis.call('PUBLISH', KEYS[4], ARGV[2])
        return 1
    ''', 4, key + ':pending', key, QUEUE,
         events_channel(author, book.title, voice), job['id'], json.dumps(job))
    if not submitted:
        raise ValueError('Word timing generation is already queued or running for this narrator.')
    return job


def timing_status(client, book, selected_voice=None):
    from artifact_editor.tts.source_audio import is_unspoken_book_heading
    _, voices = inventory(book)
    result = []
    for voice, files in voices.items():
        if selected_voice is not None and voice != selected_voice:
            continue
        key = job_key(book.author.name, book.title, voice)
        job = json.loads(client.get(key) or '{}')
        alignment = root(book) / 'audio' / voice / 'alignment'
        # CLI and web jobs share the same file lock, including across containers.
        lock = alignment / '.alignment.lock'
        if lock.exists():
            import fcntl
            # Readers such as the WebSocket service mount /active read-only.
            # The lock already exists when an aligner owns it, so inspection
            # must not try to create or append to that file.
            with lock.open('r') as handle:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    count = len(list(alignment.glob('[0-9][0-9][0-9][0-9]/transcript.json')))
                    if (job.get('state') not in {'running', 'queued'}
                            or job.get('message', '').startswith('Waiting for the current timing pass')):
                        job = {'state': 'running', 'message': f'Processing recordings · {count} / {len(files)} speech maps prepared.'}
        chapters = []
        for item in files:
            number = item['chapter']
            path = root(book) / 'audio' / voice / 'alignment' / f'{number:04d}.json' if number else None
            entry = dict(item, ready=False)
            targeted_chapter = number and (
                job.get('progress_chapter') == number
                or number in job.get('chapters', []))
            if targeted_chapter and job.get('state') in {'queued', 'running'}:
                entry['timing_progress'] = {
                    'percent': (job.get('progress_percent')
                                if job.get('progress_chapter') == number else None),
                    'message': job.get('message', 'Generating word timings…'),
                }
            if path and path.exists():
                data = json.loads(path.read_text())
                data['phrases'] = {key: p for key, p in data['phrases'].items() if p.get('tokens')}
                usable = sum('error' not in p for p in data['phrases'].values())
                entry.update(ready=True, words=len(data['words']), usable=usable,
                             estimated=sum(p.get('match_type') == 'estimated' and 'error' not in p
                                           for p in data['phrases'].values()),
                             focused=sum(p.get('match_type') == 'focused' and 'error' not in p
                                         for p in data['phrases'].values()),
                             assigned=sum(p.get('match_type') == 'gap_audio' and 'error' not in p
                                          for p in data['phrases'].values()),
                             reused=[{'text': ' '.join(p['tokens']), 'chapter': p['reuse_from']['chapter']}
                                     for p in data['phrases'].values() if 'reuse_from' in p],
                             total=len(data['phrases']), manifest=str(path.relative_to(root(book))),
                             review=[{'text': ' '.join(p['tokens']), 'error': p['error'],
                                      'coverage': p.get('sentence_anchor_coverage'),
                                      'required': p.get('minimum_sentence_anchor_coverage', .5)}
                                     for p in data['phrases'].values()
                                     if 'error' in p and not p.get('diagnostic')
                                     and not is_unspoken_book_heading(
                                         p, book.title, book.author.name)])
            chapters.append(entry)
        result.append({'voice': voice, 'job': job, 'chapters': chapters})
    return result
