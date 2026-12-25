"""Structured local command interface. Invoked by MCP inside artifactserver.

No network listener or arbitrary Python/Redis/shell execution is exposed.
"""
from contextlib import redirect_stdout
import inspect
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import uuid


def component(value):
    if not isinstance(value, str) or not value.strip() or value in {'.', '..'} or any(c in value for c in '/\\\0'):
        raise ValueError('Names must be nonempty single path components.')
    return value


def book(author, title):
    import const
    from artifact_editor.library.storage import guard_task
    author, title = component(author), component(title)
    path = Path(const.LIBRARY_DIR) / author / title
    if not path.is_dir():
        raise ValueError('Book is not in the active library.')
    guard_task({'author': author, 'title': title})
    return SimpleNamespace(author=SimpleNamespace(name=author), title=title, bookdir=str(path))


def chapter_identity(author, title, chapter, language='english'):
    b = book(author, title)
    if type(chapter) is not int or chapter < 1 or not (Path(b.bookdir) / 'chapter' / f'{chapter:04d}').is_dir():
        raise ValueError('Chapter does not exist.')
    component(language)
    import const
    return SimpleNamespace(author=b.author, title=title, number=chapter, language=language,
        bookdir=str(Path(b.bookdir).relative_to(const.LIBRARY_DIR)),
        chapterdir=str(Path(b.bookdir).relative_to(const.LIBRARY_DIR) / 'chapter' / f'{chapter:04d}'))


def load_chapter(author, title, chapter, language='english'):
    identity = chapter_identity(author, title, chapter, language)
    from artifact_editor.author.author import Author
    from artifact_editor.chapter.chapter import Chapter
    return Chapter(Author(author), title, identity.number, language=language)


def client():
    from cpu_queue import connection
    return connection()


def page(values, offset, limit):
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError('Use offset >= 0 and limit between 1 and 200.')
    return {'total': len(values), 'offset': offset, 'items': values[offset:offset + limit]}


def list_books():
    import const
    base = Path(const.LIBRARY_DIR)
    return {'books': [{'author': p.parent.name, 'title': p.name,
                      'chapters': sorted(int(c.name) for c in (p / 'chapter').iterdir()
                                         if c.is_dir() and c.name.isdigit())}
                     for p in sorted(base.glob('*/*')) if p.is_dir() and (p / 'chapter').is_dir()
                     and not p.name.startswith('.') and not p.parent.name.startswith('.')]}


def list_characters(author, title):
    from artifact_editor.characters.characters import get_book_catalog
    records = get_book_catalog(book(author, title))
    fields = ('name', 'tts_engine', 'aliases', 'audio_appearances')
    return {'characters': [dict({'tag': tag}, **{
        key: record.as_dict().get(key) for key in fields
        if key in record.as_dict()
    }) for tag, record in sorted(records.items())]}


def get_source_status(author, title):
    from artifact_editor.book.source import timing_status
    with client() as redis:
        entries = timing_status(redis, book(author, title))
    return {'sources': entries, 'needs_review': sum(len(ch.get('review', []))
            for entry in entries for ch in entry['chapters'])}


def alignment(author, title, voice, chapter):
    b = book(author, title)
    chapter_identity(author, title, chapter)
    path = Path(b.bookdir) / 'source/audio' / component(voice) / 'alignment' / f'{chapter:04d}.json'
    if not path.is_file():
        raise ValueError('Chapter has no saved source alignment.')
    return json.loads(path.read_text())


def get_alignment_review(author, title, voice, chapter, offset=0, limit=100):
    b = book(author, title)
    data = alignment(author, title, voice, chapter)
    return page([{'phrase_index': key, **record} for key, record in data['phrases'].items()
                 if record.get('tokens') and record.get('error')], offset, limit)


def inspect_source_passage(author, title, voice, chapter, phrase_index):
    data = alignment(author, title, voice, chapter)
    items = list(data['phrases'].items())
    position = next((i for i, (key, _) in enumerate(items) if key == str(phrase_index)), None)
    if position is None:
        raise ValueError('Phrase is absent from the saved alignment.')
    neighbors = items[max(0, position - 1):position + 2]
    # Donor timestamps belong to another recording and cannot bound this gap.
    times = [r[t] for _, r in neighbors if not r.get('reuse_from')
             for t in ('start', 'end') if t in r]
    window = [w for w in data['words'] if times and w['end'] >= min(times) and w['start'] <= max(times)]
    return {'audio': data['audio'], 'duration': data['duration'],
            'passages': [{'phrase_index': k, **r} for k, r in neighbors], 'nearby_words': window}


def get_chapter_phrases(author, title, chapter, language='english', speaker=None, offset=0, limit=100):
    ch = load_chapter(author, title, chapter, language)
    phrases = ch.get_xml().find_all('phrase')
    if speaker is not None:
        phrases = [p for p in phrases if p.get('speaker', 'Narrator') == speaker]
    return page([{'index': p.get('index'), 'speaker': p.get('speaker', 'Narrator'),
                  'text': p.get_text(' '), 'src': p.get('src'), 'duration': p.get('duration'),
                  'frames': p.get('frames'), 'type': p.get('type')} for p in phrases], offset, limit)


def get_source_clip(author, title, voice, chapter, phrase_index, language='english'):
    from artifact_editor.tts.source_audio import locate
    ch = load_chapter(author, title, chapter, language)
    phrase = ch.get_phrase(phrase_index)
    if phrase is None:
        raise ValueError('Phrase does not exist.')
    path, start, end = locate(ch, phrase, voice)
    return {'path_in_app_container': str(path), 'start': start, 'end': end, 'duration': end - start}


def get_job_status(job_id):
    job_id = uuid.UUID(job_id).hex
    with client() as redis:
        status = redis.hgetall(f'video_job:{job_id}')
        if status:
            return status
        for key in redis.scan_iter('source_audio:*', count=100):
            identity = key.removeprefix('source_audio:')
            if len(identity) != 64 or any(c not in '0123456789abcdef' for c in identity):
                continue
            value = json.loads(redis.get(key) or '{}')
            if isinstance(value, dict) and value.get('id') == job_id:
                return value
    return {'job_id': job_id, 'state': 'not_found'}


def get_queue_status():
    queues = ('chapter_render_jobs', 'video_render_jobs', 'cpu_jobs', 'source_audio_jobs')
    with client() as redis:
        return {'queues': {q: {'queued': redis.llen(q), 'processing': redis.llen(q + ':processing')}
                           for q in queues},
                'audio_coordinator_ready': redis.get('render_worker:character_audio_ready') == '1',
                'timing_worker_ready': bool(redis.exists('source_audio:worker'))}



def get_queue_jobs(queue, state='all', offset=0, limit=100):
    """Read public queue records without exposing task arguments or changing state."""
    from cpu_queue import CPU_QUEUE, PROCESSING, RUNNING, FAILURES, FAILED_TASKS, RECENT, RENDER_RUNNING
    from task_queue import RENDER_QUEUE, VIDEO_QUEUE, PRIORITY_QUEUE, TAG_QUEUE, IDLE_QUEUE
    from styler.queue_history import recent_failures, recent_completions
    if queue not in ('cpu', 'gpu') or state not in ('all', 'queued', 'running', 'failed', 'complete', 'cancelled'):
        raise ValueError('Use cpu or gpu and a supported task state.')
    # Validate pagination before reading Redis.
    page([], offset, limit)
    def decode(raw):
        try:
            value = json.loads(raw)
            return value if isinstance(value, dict) else {}
        except (TypeError, ValueError):
            return {}
    fields = ('job_id', 'parent_job_id', 'action', 'label', 'job_type', 'provider', 'state',
              'message', 'debug_details', 'error', 'percent', 'author', 'title', 'chapter',
              'chapter_number', 'language', 'image_index', 'started_at', 'queue_started_at',
              'completed_at', 'duration_seconds', 'worker_id', 'priority')
    records = {}
    def add(task, default_state, source):
        identity = task.get('job_id')
        if not isinstance(identity, str) or not identity:
            return
        item = {key: task[key] for key in fields if key in task}
        item.setdefault('state', default_state)
        item['queue'] = source
        records[identity] = item
    with client() as redis:
        if queue == 'cpu':
            for raw in redis.lrange(RECENT, 0, -1):
                add(decode(raw), 'complete', 'cpu')
            for raw in [*redis.lrange(FAILURES, 0, -1), *redis.hvals(FAILED_TASKS)]:
                task = decode(raw)
                if task.get('state') == 'failed' and (
                    task.get('batch_id') or task.get('worker_id')
                ):
                    add(task, 'failed', 'cpu')
            for raw in redis.lrange(CPU_QUEUE, 0, -1)[::-1]:
                add(decode(raw), 'queued', 'cpu')
            for raw in redis.lrange(PROCESSING, 0, -1):
                add(decode(raw), 'running', 'cpu')
            for raw in redis.hvals(RUNNING):
                add(decode(raw), 'running', 'cpu')
        else:
            for task in recent_completions(redis):
                add(task, 'complete', 'gpu')
            for task in recent_failures(redis):
                add(task, 'failed', 'gpu')
            # Coordinator failures are retained in the shared failure hash too.
            for raw in redis.hvals(FAILED_TASKS):
                task = decode(raw)
                if task.get('state') == 'failed' and not (task.get('batch_id') or task.get('worker_id')):
                    add(task, 'failed', 'render' if task.get('execution_queue') == 'render' else 'gpu')
            for key in (IDLE_QUEUE, TAG_QUEUE, VIDEO_QUEUE, PRIORITY_QUEUE, RENDER_QUEUE):
                for raw in redis.lrange(key, 0, -1)[::-1]:
                    add(decode(raw), 'queued', 'render' if key == RENDER_QUEUE else 'gpu')
            for key, source in (('styler:worker-running', 'gpu'), ('gpu:service-transition', 'gpu'),
                                (RENDER_RUNNING, 'render')):
                add(decode(redis.get(key)), 'running', source)
        # Resolve progress and failure messages written after the original submission.
        for identity, item in records.items():
            if item['queue'] in ('gpu', 'render'):
                status = redis.hgetall('video_job:' + identity)
                if status:
                    item.update({key: status[key] for key in fields if key in status})
    items = [item for item in records.values() if state == 'all' or item['state'] == state]
    return page(items, offset, limit)

def align_source_audio(author, title, voice, chapter=None, retry_only=False):
    from artifact_editor.book.source import enqueue
    b = book(author, title)
    if chapter is not None:
        chapter_identity(author, title, chapter)
    if type(retry_only) is not bool:
        raise ValueError('retry_only must be a boolean.')
    with client() as redis:
        return enqueue(redis, b, component(voice), chapter, retry_only=retry_only)


def regenerate_character_audio(author, title, chapter, character_tag, language='english', request_id=None):
    from artifact_editor.characters.characters import get_book_character
    from artifact_editor.characters.jobs import enqueue_audio_regeneration
    b = book(author, title)
    ch = chapter_identity(author, title, chapter, language)
    record = get_book_character(b, character_tag)
    if record is None:
        raise ValueError('Unknown book character tag. Use list_characters first.')
    with client() as redis:
        values = record.as_dict() if hasattr(record, 'as_dict') else dict(record)
        return enqueue_audio_regeneration(redis, ch, values, request_id or uuid.uuid4().hex)


def set_character_voice(author, title, chapter, character_tag, engine, language='english'):
    from artifact_editor.characters.jobs import set_voice
    ch = chapter_identity(author, title, chapter, language)
    record = set_voice(ch, character_tag, engine)
    return {'tag': record.tag, 'tts_engine': record.tts_engine,
            'audio_regenerated': False}


CHAPTER_ACTIONS = {
    'chapter_missing_audio': 'missing audio',
    'chapter_missing_images': 'missing images',
    'chapter_missing_metadata': 'missing metadata',
    'chapter_missing_characters': 'missing characters',
    'chapter_assign_characters': 'phrase speaker assignment',
    'chapter_missing_animations': 'missing animations',
    'textoviva_rerender': 'chapter video render',
}


def queue_chapter_job(author, title, chapter, action, language='english', request_id=None):
    if action not in CHAPTER_ACTIONS:
        raise ValueError('Unsupported chapter action.')
    ch = chapter_identity(author, title, chapter, language)
    from task_queue import VIDEO_EVENTS, VIDEO_QUEUE, enqueue_task
    from worker_startup import ensure_worker_services
    nonce = uuid.UUID(request_id).hex if request_id else uuid.uuid4().hex
    ensure_worker_services()
    task = {'action': action, 'job_id': nonce, 'author': author, 'title': title,
            'chapter_number': ch.number, 'language': language, 'job_type': CHAPTER_ACTIONS[action]}
    queued = dict(task, state='queued', percent=0, message=f"Queued for {task['job_type']}")
    with client() as redis:
        submitted = enqueue_task(redis, VIDEO_QUEUE, task, submission_nonce=nonce,
                                 event_channel=VIDEO_EVENTS, event=queued)
    return {'job_id': nonce, 'state': 'queued' if submitted else 'already_submitted'}


READ_OPERATIONS = {fn.__name__: fn for fn in (list_books, list_characters, get_source_status,
    get_alignment_review, inspect_source_passage, get_chapter_phrases, get_source_clip,
    get_job_status, get_queue_status, get_queue_jobs)}
WRITE_OPERATIONS = {fn.__name__: fn for fn in (align_source_audio, regenerate_character_audio,
                                              set_character_voice, queue_chapter_job)}


def dispatch(request):
    if not isinstance(request, dict) or set(request) - {'operation', 'arguments'}:
        raise ValueError('Expected operation and arguments.')
    operation = {**READ_OPERATIONS, **WRITE_OPERATIONS}.get(request.get('operation'))
    if operation is None:
        raise ValueError('Unknown control operation.')
    arguments = request.get('arguments', {})
    if not isinstance(arguments, dict):
        raise ValueError('arguments must be an object.')
    inspect.signature(operation).bind(**arguments)
    return operation(**arguments)


def main():
    try:
        raw = sys.stdin.read(1_000_001)
        if len(raw) > 1_000_000:
            raise ValueError('Request is too large.')
        # Application imports and legacy print statements must never corrupt
        # the JSON response. No stderr (which may contain config) is returned.
        with redirect_stdout(sys.stderr):
            result = dispatch(json.loads(raw))
        response = {'ok': True, 'result': result}
    except Exception as error:
        response = {'ok': False, 'error': str(error), 'error_type': type(error).__name__}
    print(json.dumps(response, default=str))


if __name__ == '__main__':
    main()
