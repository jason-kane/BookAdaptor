"""Fill missing book character references without replacing authored assets."""
import hashlib
from pathlib import Path
import shutil
import uuid


def reference_image_file(chapter_directory, tag):
    """Prefer chapter-specific artwork, falling back to a shared book reference."""
    directory = Path(chapter_directory)
    candidates = [directory / 'characters' / f'{tag}.png']
    if directory.parent.name == 'chapter':
        candidates += [directory.parent.parent / 'characters' / f'{tag}.png',
                       directory.parent / '0001' / 'characters' / f'{tag}.png']
        candidates += [folder / f'{tag}.png' for folder in sorted(directory.parent.glob('*/characters'))]
    return next((path for path in candidates if path.is_file()), None)


def pending_references(chapter):
    import const
    from .characters import get_all_characters, _appearance_description
    from .appearance_counts import character_is_visible, appearance_counts

    catalog = get_all_characters(chapter, is_global=True)
    counts = appearance_counts(chapter, book_scope=True)
    return [tag for tag, record in catalog.items()
            if character_is_visible(chapter, {**record, 'tag': tag}, book_scope=True, counts=counts)
            and (not _appearance_description(record.get('description'))
                 or reference_image_file(Path(const.LIBRARY_DIR) / chapter.chapterdir, tag) is None)]


def job_key(chapter):
    return 'character_references:' + hashlib.sha256(chapter.bookdir.encode()).hexdigest()


def enqueue_references(client, chapter):
    from task_queue import VIDEO_QUEUE, enqueue_task
    from worker_startup import ensure_worker_services

    ensure_worker_services()
    key = job_key(chapter)
    existing = client.get(key)
    if existing:
        status = client.hgetall(f'video_job:{existing}')
        if not status or status.get('state') in ('queued', 'running'):
            return existing
        client.delete(key)
    job_id = uuid.uuid4().hex
    if not client.set(key, job_id, nx=True, ex=86400):
        return client.get(key)
    try:
        enqueue_task(client, VIDEO_QUEUE, {
            'action': 'book_character_references', 'job_id': job_id,
            'author': chapter.author.name, 'title': chapter.title,
            'chapter_number': chapter.number, 'language': chapter.language,
            'job_type': 'Missing character references · Krea 2',
        }, submission_nonce=job_id)
    except Exception:
        client.delete(key)
        raise
    return job_id


def generate_missing_references(chapter, progress):
    import const
    from filelock import FileLock
    from cpu_queue import TaskCancelled
    from . import characters
    from .narrator import narrator_is_character

    failures = []
    completed = 0
    root = Path(const.LIBRARY_DIR)
    with FileLock(str(root / chapter.bookdir / '.character-references.lock')):
        pending = pending_references(chapter)
        for position, tag in enumerate(pending):
            if tag == 'Narrator' and not narrator_is_character(chapter):
                continue
            record = characters.get_all_characters(chapter, is_global=True).get(tag)
            if record is None or record.get('is_visible') is False:
                continue
            name = record.get('name', tag)
            progress(100 * position / max(1, len(pending)), f'{name} · Preparing H3 reference')
            try:
                if not characters._appearance_description(record.get('description')):
                    characters.generate_description(chapter, tag, only_missing=True)
                record = characters.get_all_characters(chapter, is_global=True).get(tag)
                if record is None:
                    continue
                if tag == 'Narrator' and not narrator_is_character(chapter):
                    continue
                if record.get('is_visible') is False:
                    continue
                description = characters._appearance_description(record.get('description'))
                if not description:
                    failures.append(f'{name}: no physical description found in the book')
                    continue
                existing = reference_image_file(root / chapter.chapterdir, tag)
                if existing is None:
                    progress(100 * position / max(1, len(pending)), f'{name} · Drawing Krea 2 reference')
                    existing = Path(characters.draw_headshot(chapter, tag, force=False, description=description))
                elif not record.get('headshot'):
                    current = characters.get_all_characters(chapter, is_global=True).get(tag)
                    if current is not None:
                        characters.save_character(chapter, tag, {
                            **current, 'tag': tag, 'is_global': True,
                            'headshot': str(existing.relative_to(root)),
                        })
                shared = root / chapter.bookdir / 'characters' / f'{tag}.png'
                shared.parent.mkdir(parents=True, exist_ok=True)
                if not shared.exists():
                    shutil.copyfile(existing, shared)
                completed += 1
            except Exception as exc:
                if isinstance(exc, TaskCancelled):
                    raise
                failures.append(f'{name}: {exc}')
    message = f'Prepared {completed} character reference' + ('s.' if completed != 1 else '.')
    if failures:
        message += ' Needs attention: ' + '; '.join(failures)
    progress(100, message)
    return {'completed': completed, 'failures': failures, 'message': message}
