"""Persistent character dataset size and idempotent requests to fill its slots."""
import hashlib
import json
import time
from pathlib import Path
from uuid import uuid4

SIZES = tuple(range(5, 51, 5))
ACTIVE = {'queued', 'running', 'preparing', 'clearing_vram', 'waiting_for_gpu'}
FAILED = {'failed', 'cancelled', 'canceled'}


def size(character):
    value = character.get('krea2_lora_size', 30)
    return value if type(value) is int and value in SIZES else 30


def configured(character):
    return character.get('krea2_lora_size') in SIZES


def key(chapter, tag):
    identity = f'{chapter.bookdir}/{tag}'
    return 'character-lora-fill:' + hashlib.sha256(identity.encode()).hexdigest()


def images(chapter, tag, character):
    from . import loras
    from artifact_editor.images.source import source_image_path
    available = loras.candidates(chapter, tag)
    if not configured(character):
        return available[:size(character)]
    # Oldest candidates keep their slots as new ones finish. Smaller sizes do
    # not delete extra saved candidates; increasing the size can reuse them.
    saved = []
    for filename in available:
        try:
            saved.append((source_image_path(chapter, filename).stat().st_mtime_ns, filename))
        except FileNotFoundError:
            continue  # A concurrent DELETE may remove a candidate during a poll.
    return [filename for _, filename in sorted(saved)[:size(character)]]


def job(chapter, tag):
    from artifact_editor.cache import r
    identity = r.get(key(chapter, tag))
    if not identity:
        return {'state': 'idle'}
    if isinstance(identity, bytes):
        identity = identity.decode()
    status = r.hgetall(f'video_job:{identity}')
    if status.get('state') in ACTIVE:
        from task_queue import VIDEO_QUEUE, PRIORITY_QUEUE
        started = float(status.get('queue_started_at') or status.get('queued_at') or 0)
        if status.get('state') == 'running' or (started and time.time() - started > 30):
            running = r.get('styler:worker-running')
            payloads = ([running] if running and running not in ('1', b'1') else [])
            payloads += r.lrange(PRIORITY_QUEUE, 0, -1) + r.lrange(VIDEO_QUEUE, 0, -1)
            owned = any(json.loads(payload).get('job_id') == identity for payload in payloads)
            if not owned:
                return {'job_id': identity, 'state': 'interrupted',
                        'message': 'Generation was interrupted; refilling the missing image slots.'}
    return {**status, 'job_id': identity} if status else {'state': 'idle'}


def ensure(chapter, tag, retry=False):
    """One shared fill job per book/character; failed jobs need an explicit retry."""
    import const
    from filelock import FileLock
    from artifact_editor.cache import r
    from task_queue import VIDEO_QUEUE, PRIORITY_QUEUE, enqueue_task
    from worker_startup import ensure_worker_services
    from .characters import get_book_character
    from .text_description import reference_description
    from .references import reference_image_file
    lock = Path(const.LIBRARY_DIR) / chapter.bookdir / ('.' + key(chapter, tag).replace(':', '-') + '.lock')
    with FileLock(str(lock)):
        character = get_book_character(chapter, tag)
        if character is None:
            raise ValueError('Unknown character.')
        if not configured(character):
            return {'state': 'idle'}
        current = job(chapter, tag)
        if current.get('state') in ACTIVE:
            return current
        # Adopt pre-existing manual batches rather than queue duplicate work.
        running = r.get('styler:worker-running')
        tasks = [running] if running and running not in ('1', b'1') else []
        tasks += r.lrange(PRIORITY_QUEUE, 0, -1) + r.lrange(VIDEO_QUEUE, 0, -1)
        for payload in tasks:
            task = json.loads(payload)
            if (task.get('action') == 'character_image' and task.get('training_views')
                    and task.get('author') == chapter.author.name and task.get('title') == chapter.title
                    and task.get('character_tag') == tag):
                task_status = r.hgetall(f"video_job:{task['job_id']}")
                if task_status.get('state') in {'complete', 'completed', *FAILED}:
                    continue
                r.set(key(chapter, tag), task['job_id'], ex=86400)
                return {**task_status, 'job_id': task['job_id'], 'state': 'running' if payload == running else 'queued'}
        missing = size(character) - len(images(chapter, tag, character))
        if missing <= 0:
            return {'state': 'complete', 'message': 'All LoRA image slots are filled.'}
        if current.get('state') in FAILED and not retry:
            return current
        description = reference_description(character)
        if not description:
            raise ValueError('Enter or enable a character description first.')
        if reference_image_file(Path(const.LIBRARY_DIR) / chapter.chapterdir, tag) is None:
            raise ValueError('Choose an identity reference first.')
        ensure_worker_services()
        identity = uuid4().hex
        status = {'job_id': identity, 'state': 'queued', 'percent': 0,
                  'message': f'Queued to fill {missing} missing LoRA image slots', 'queued_at': time.time(),
                  'job_type': 'Character training images · Krea 2', 'action': 'character_image',
                  'author': chapter.author.name, 'title': chapter.title,
                  'chapter_number': chapter.number, 'language': chapter.language, 'character_tag': tag}
        enqueue_task(r, VIDEO_QUEUE, {**{key: value for key, value in status.items() if key not in ('state', 'message', 'percent')}, 'description': description,
                     'training_views': missing, 'training_target': True},
                     submission_nonce=identity, status_key=f'video_job:{identity}', status=status)
        r.set(key(chapter, tag), identity, ex=86400)
        return status


def notify(chapter, tag):
    from artifact_editor.cache import r
    r.publish('character_lora_events', json.dumps({'author': chapter.author.name,
        'title': chapter.title, 'character_tag': tag}))


def captions(chapter, tag, character):
    """Captions per training image: saved on the character, else from earlier training drafts.

    Older datasets were captioned inside the training wizard; those captions keep
    applying to the same source images until a new caption is saved here.
    """
    import const
    found = {}
    drafts = []
    for path in (Path(const.LIBRARY_DIR) / chapter.bookdir / 'lora_training').glob('*/draft.json'):
        try:
            draft = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if draft.get('character_tag') == tag:
            drafts.append((path.stat().st_mtime_ns, draft))
    for _, draft in sorted(drafts, key=lambda pair: pair[0]):  # Newer drafts win.
        trigger = draft.get('trigger', '')
        for item in draft.get('images', []):
            source = item.get('source_path')
            if not source or not (item.get('caption_generated') or item.get('caption_edited')):
                continue
            text = str(item.get('caption') or '')
            for token in [trigger, *(f'[{name}]' for name in item.get('characters', []))]:
                if token:
                    text = text.replace(token, '')
            text = text.strip(' ,\n\t')
            if text:
                found[source] = text
    for filename, caption in (character.get('krea2_lora_captions') or {}).items():
        if str(caption or '').strip():
            found[filename] = str(caption).strip()
    return found
