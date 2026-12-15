"""Discard Director work tied to a retired phrase timeline without undoing edits."""
from contextlib import ExitStack
from datetime import datetime, timezone
import json
from pathlib import Path
import uuid

from filelock import FileLock, Timeout


def folder(chapter):
    import const
    return Path(const.LIBRARY_DIR) / chapter.get_chapterdir() / chapter.language


def generation(chapter):
    path = folder(chapter) / 'director-changes-generation.json'
    return json.loads(path.read_text())['id'] if path.exists() else None


def clear_changes(chapter, reason='Director changes cleared. Prepare and Review again.'):
    directory = folder(chapter)
    directory.mkdir(parents=True, exist_ok=True)
    def write(path, value):
        temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
        try:
            temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2))
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    try:
        with ExitStack() as stack:
            for name in ('director-changes.lock', 'director-progress.lock',
                         'director-media.lock', 'director-loop.lock'):
                stack.enter_context(FileLock(directory / name, timeout=0))
            now = datetime.now(timezone.utc).isoformat()
            write(directory / 'director-changes-generation.json', {'id': uuid.uuid4().hex})
            for path in (directory / 'director-changes').glob('*.json'):
                record = json.loads(path.read_text())
                record.update(status='cleared', message=reason, updated_at=now)
                for proposal in record.get('proposals', []):
                    if proposal.get('status') == 'pending':
                        proposal.update(status='cleared', note=reason)
                write(path, record)
            write(directory / 'director-media.json', {'pending': {}, 'scenes': {}})
            loop = directory / 'director-loop.json'
            if loop.exists():
                record = json.loads(loop.read_text())
                record.update(enabled=False, status='stopped', phase=None, message=reason, finished_at=now)
                write(loop, record)
            for name in ('director-changes-latest.json', 'director-review.json', 'director-progress.json'):
                (directory / name).unlink(missing_ok=True)
    except Timeout as error:
        raise ValueError('Director is updating this chapter. Try clearing changes after the current operation finishes.') from error
