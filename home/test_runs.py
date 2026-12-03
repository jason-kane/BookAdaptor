"""Fixed test suites in detached containers, with durable per-suite results."""
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
from pathlib import Path
import subprocess
import uuid

from flask import current_app

SUITES = {'unit': 'test_unit', 'ui': 'test_ui'}
IMAGES = {'unit': 'bookadaptor-test-unit:latest', 'ui': 'bookadaptor-test-ui:latest'}
ACTIVE = {'starting', 'running'}


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def root():
    configured = current_app.config.get('TEST_RUNS_DIR')
    workspace = current_app.config.get('POLISH_WORKSPACE') or Path(__file__).resolve().parents[1]
    return Path(configured) if configured else Path(workspace) / 'test-runs'


def suite_dir(kind):
    if kind not in SUITES:
        raise ValueError('Choose unit or UI tests.')
    path = root() / kind
    path.mkdir(parents=True, exist_ok=True)
    return path


def read(path):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return None


def write(path, data):
    temporary = path.with_name(f'.{path.name}.{uuid.uuid4().hex}.tmp')
    temporary.write_text(json.dumps(data, indent=2) + '\n')
    temporary.replace(path)


@contextmanager
def locked(kind):
    with (suite_dir(kind) / '.lock').open('a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def run_record(kind, run_id):
    try:
        if uuid.UUID(run_id).hex != run_id:
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise ValueError('Invalid test run.') from None
    record = read(suite_dir(kind) / run_id / 'run.json')
    if record is None:
        raise FileNotFoundError('Test run not found.')
    return record


def _reconcile(kind, record):
    """Recover completion even if Home or the test process was restarted."""
    if not record:
        return record
    if record['state'] not in ACTIVE:
        pointer = read(suite_dir(kind) / 'latest.json')
        if record.get('finished_at') and (not pointer or pointer['id'] != record['id']):
            write(suite_dir(kind) / 'latest.json', {'id': record['id']})
        return record
    result = subprocess.run(['docker', 'inspect', record['container'], '--format', '{{json .State}}'],
                            capture_output=True, text=True, timeout=10)
    if result.returncode:
        if 'No such' not in result.stderr:
            raise RuntimeError(result.stderr.strip() or 'Docker status is unavailable.')
        # A reserved start cannot survive indefinitely if Compose never launched it.
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(record['started_at'])).total_seconds()
        if record['state'] == 'starting' and age < 90:
            return {**record, 'status_error': 'Runner status unavailable; retry refresh.'}
        state = {'ExitCode': -1, 'Error': 'Runner container was not created.'}
    else:
        state = json.loads(result.stdout)
        if state.get('Running') or state.get('Status') in ('created', 'restarting'):
            return record
    # The runner may have published its final result while inspect was in flight.
    directory = suite_dir(kind) / record['id']
    latest = read(directory / 'run.json')
    if latest and latest['state'] not in ACTIVE:
        return latest
    record.update(state='failed', finished_at=now(), exit_code=state.get('ExitCode'),
                  error=state.get('Error') or 'Runner stopped before publishing a result.')
    logs = subprocess.run(['docker', 'logs', '--tail', '500', record['container']],
                          capture_output=True, text=True, timeout=10)
    with (directory / 'console.log').open('a') as output:
        output.write(logs.stdout + logs.stderr)
    write(directory / 'run.json', record)
    write(suite_dir(kind) / 'latest.json', {'id': record['id']})
    return record


def snapshot(kind):
    with locked(kind):
        current = read(suite_dir(kind) / 'current.json')
        record = run_record(kind, current['id']) if current else None
        try:
            record = _reconcile(kind, record)
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            if record is None:
                raise
            record = {**record, 'status_error': str(error)}
        latest = read(suite_dir(kind) / 'latest.json')
        finished = run_record(kind, latest['id']) if latest else None
        return {'current': record, 'latest': finished}


def start(kind, profile='full'):
    from .programs import compose_command
    if profile not in ('full', 'editing') or kind == 'unit' and profile != 'full':
        raise ValueError('Invalid test profile.')
    with locked(kind):
        pointer = read(suite_dir(kind) / 'current.json')
        existing = _reconcile(kind, run_record(kind, pointer['id'])) if pointer else None
        if existing and existing['state'] in ACTIVE:
            return existing, False
        identity = uuid.uuid4().hex
        directory = suite_dir(kind) / identity
        directory.mkdir()
        record = dict(id=identity, suite=kind, profile=profile, state='starting',
                      started_at=now(), finished_at=None,
                      container=f'bookadaptor-tests-{kind}-{identity}')
        write(directory / 'run.json', record)
        write(suite_dir(kind) / 'current.json', {'id': identity})
        command = compose_command() + ['--profile', 'test', 'run', '--detach', '--no-deps',
                  '--pull', 'never', '--name', record['container'], SUITES[kind], identity, profile]
        try:
            image = subprocess.run(['docker', 'image', 'inspect', IMAGES[kind]],
                                   capture_output=True, text=True, timeout=10)
            if image.returncode:
                raise RuntimeError('Test runner image is missing. Build the test runners before running this suite.')
            result = subprocess.run(command, capture_output=True, text=True, timeout=30)
            if result.returncode:
                raise RuntimeError(result.stderr.strip() or 'Runner could not start.')
        except subprocess.TimeoutExpired:
            # The detached container can still have started; inspect it on refresh.
            return record, True
        except (OSError, RuntimeError) as error:
            record.update(state='failed', finished_at=now(), error=str(error), exit_code=-1)
            (directory / 'console.log').write_text(str(error) + '\n')
            write(directory / 'run.json', record)
            write(suite_dir(kind) / 'latest.json', {'id': identity})
            return record, True
        return read(directory / 'run.json'), True


def log_tail(kind, run_id):
    run_record(kind, run_id)
    path = suite_dir(kind) / run_id / 'console.log'
    if not path.exists():
        return ''
    with path.open('rb') as handle:
        handle.seek(0, 2)
        handle.seek(max(0, handle.tell() - 24_000))
        return handle.read().decode(errors='replace')
