"""Daily removal of old test runs, always keeping the most recent results.

Each suite is measured back from its own newest finished run, not from today.
A suite that has not been run lately therefore keeps its last days of results
until a newer run replaces them.
"""
from datetime import datetime, timedelta, timezone
import fcntl
import logging
import shutil
import threading

from . import test_runs

log = logging.getLogger(__name__)
INTERVAL = timedelta(days=1)
CHECK_SECONDS = 3600
TRASH = '.trash-'


def _finished(kind):
    """Finished runs by ID. Unreadable or unfinished directories are left out."""
    runs = {}
    for path in test_runs.suite_dir(kind).iterdir():
        if path.is_symlink() or not path.is_dir():
            continue
        try:
            record = test_runs.run_record(kind, path.name)
            if record['state'] not in test_runs.ACTIVE:
                runs[path.name] = datetime.fromisoformat(record['finished_at'])
        except (ValueError, KeyError, TypeError, OSError):
            continue
    return runs


def expired(kind, keep_days):
    """IDs of runs that finished over keep_days before the suite's newest one."""
    runs = _finished(kind)
    if not runs:
        return []
    cutoff = max(runs.values()) - timedelta(days=keep_days)
    pointers = (test_runs.read(test_runs.suite_dir(kind) / name) for name in ('current.json', 'latest.json'))
    protected = {pointer['id'] for pointer in pointers if pointer}
    return sorted((run_id for run_id, finished in runs.items()
                   if finished < cutoff and run_id not in protected), key=runs.get)


def rotate(kind, keep_days):
    """Remove a suite's expired runs and return their IDs."""
    if keep_days <= 0:
        raise ValueError('Keep at least one day of test runs.')
    directory = test_runs.suite_dir(kind)
    with test_runs.locked(kind):
        removed = expired(kind, keep_days)
        # Renaming is instant, so slow deletion never holds up the Tests page.
        for run_id in removed:
            (directory / run_id).rename(directory / f'{TRASH}{run_id}')
    # This also finishes any deletion that a Home restart interrupted.
    for path in directory.glob(f'{TRASH}*'):
        shutil.rmtree(path)
    return removed


def rotate_if_due(keep_days):
    """Rotate every suite at most once a day, across Home's worker processes."""
    root = test_runs.root()
    root.mkdir(parents=True, exist_ok=True)
    with (root / '.rotation.lock').open('a') as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return None
        marker = root / 'rotation.json'
        last = test_runs.read(marker)
        now = datetime.now(timezone.utc)
        if last and now - datetime.fromisoformat(last['rotated_at']) < INTERVAL:
            return None
        removed = {kind: rotate(kind, keep_days) for kind in test_runs.SUITES}
        test_runs.write(marker, {'rotated_at': now.isoformat(timespec='seconds'), 'removed': removed})
        return removed


def start(app, keep_days):
    """Check hourly in the background, so a day missed while Home was off is caught up."""
    stop = threading.Event()

    def loop():
        while True:
            try:
                with app.app_context():
                    removed = rotate_if_due(keep_days)
                if removed is not None:
                    log.warning('Test run rotation removed %s',
                                ', '.join(f'{len(ids)} {kind}' for kind, ids in removed.items()))
            except Exception:
                log.exception('Test run rotation failed; retrying in an hour')
            if stop.wait(CHECK_SECONDS):
                return

    threading.Thread(target=loop, name='test-run-rotation', daemon=True).start()
    return stop
