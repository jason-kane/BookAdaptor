"""Test launch concurrency, durable results, crash recovery and report boundaries."""
import json
import subprocess
from unittest.mock import patch
import uuid

import pytest

from home.app import create_app
from home import test_runs


@pytest.fixture
def app(tmp_path):
    return create_app({'TESTING': True, 'TEST_RUNS_DIR': str(tmp_path / 'runs'), 'TODO_DIR': str(tmp_path)})


def completed(args, **kwargs):
    return subprocess.CompletedProcess(args, 0, 'container-id\n', '')


def launch(app, kind='unit', profile='full'):
    with app.app_context(), patch('home.programs.compose_command', return_value=['docker', 'compose']), patch(
        'home.test_runs.subprocess.run', side_effect=completed
    ) as run:
        record, created = test_runs.start(kind, profile)
        assert created
        return record, run.call_args.args[0]


def test_start_is_fixed_detached_and_durable(app):
    record, command = launch(app)
    assert command[:2] == ['docker', 'compose']
    assert '--detach' in command and '--no-deps' in command and '--build' not in command
    assert command[command.index('--pull') + 1] == 'never'
    assert command[-3:] == ['test_unit', record['id'], 'full']
    with app.app_context():
        assert test_runs.run_record('unit', record['id'])['state'] == 'starting'
        assert test_runs.read(test_runs.suite_dir('unit') / 'latest.json') is None


def test_repeated_start_does_not_duplicate_active_run(app):
    record, _ = launch(app, 'ui', 'editing')
    with app.app_context(), patch('home.programs.compose_command') as compose, patch(
        'home.test_runs.subprocess.run', return_value=subprocess.CompletedProcess([], 0, '{"Running":true}', '')
    ):
        duplicate, created = test_runs.start('ui', 'full')
        assert not created and duplicate['id'] == record['id']
        compose.assert_not_called()


def test_new_run_keeps_last_completed_result(app):
    old, _ = launch(app)
    with app.app_context():
        path = test_runs.suite_dir('unit') / old['id'] / 'run.json'
        test_runs.write(path, {**old, 'state': 'passed', 'finished_at': test_runs.now()})
        test_runs.write(test_runs.suite_dir('unit') / 'latest.json', {'id': old['id']})
    new, _ = launch(app)
    with app.app_context(), patch('home.test_runs.subprocess.run', return_value=subprocess.CompletedProcess([], 0, '{"Running":true}', '')):
        data = test_runs.snapshot('unit')
        assert data['current']['id'] == new['id']
        assert data['latest']['id'] == old['id']


def test_crashed_runner_publishes_failure_with_logs(app):
    record, _ = launch(app)
    with app.app_context(), patch('home.test_runs.subprocess.run', side_effect=[
        subprocess.CompletedProcess([], 0, '{"Running":false,"ExitCode":137,"Status":"exited"}', ''),
        subprocess.CompletedProcess([], 0, 'runner stopped', ''),
    ]):
        data = test_runs.snapshot('unit')
        assert data['latest']['exit_code'] == 137
        assert data['current']['state'] == 'failed'
        assert 'runner stopped' in test_runs.log_tail('unit', record['id'])


def test_launch_errors_are_visible_results(app):
    with app.app_context(), patch('home.programs.compose_command', return_value=['docker', 'compose']), patch(
        'home.test_runs.subprocess.run', side_effect=[completed([]), subprocess.CompletedProcess([], 1, '', 'image missing')]
    ):
        record, created = test_runs.start('ui')
        assert created and record['state'] == 'failed'
        assert test_runs.snapshot('ui')['latest']['error'] == 'image missing'


def test_docker_status_outage_does_not_allow_a_duplicate_run(app):
    launch(app, 'ui')
    with app.app_context(), patch('home.programs.compose_command') as compose, patch(
        'home.test_runs.subprocess.run', return_value=subprocess.CompletedProcess([], 1, '', 'Cannot connect to Docker')
    ):
        with pytest.raises(RuntimeError, match='Cannot connect'):
            test_runs.start('ui')
        compose.assert_not_called()
        status = test_runs.snapshot('ui')
        assert status['current']['state'] == 'starting'
        assert 'Cannot connect' in status['current']['status_error']


def test_missing_image_is_a_result_without_attempting_compose_build(app):
    with app.app_context(), patch('home.programs.compose_command', return_value=['docker', 'compose']), patch(
        'home.test_runs.subprocess.run', return_value=subprocess.CompletedProcess([], 1, '', 'No such image')
    ) as run:
        record, created = test_runs.start('unit')
        assert created and record['state'] == 'failed'
        assert 'image is missing' in record['error']
        assert run.call_count == 1
        assert run.call_args.args[0][:3] == ['docker', 'image', 'inspect']


def test_removed_running_container_becomes_failed_instead_of_blocking_forever(app):
    record, _ = launch(app)
    with app.app_context():
        path = test_runs.suite_dir('unit') / record['id'] / 'run.json'
        test_runs.write(path, {**record, 'state': 'running'})
        with patch('home.test_runs.subprocess.run', return_value=subprocess.CompletedProcess([], 1, '', 'No such object')):
            assert test_runs.snapshot('unit')['latest']['state'] == 'failed'


def test_recovers_completed_record_if_latest_pointer_was_not_written(app):
    record, _ = launch(app)
    with app.app_context():
        path = test_runs.suite_dir('unit') / record['id'] / 'run.json'
        test_runs.write(path, {**record, 'state': 'passed', 'finished_at': test_runs.now()})
        assert test_runs.snapshot('unit')['latest']['id'] == record['id']


@pytest.mark.parametrize('kind,payload,status', [
    ('other', {}, 404), ('unit', {'profile': 'editing'}, 400),
    ('ui', {'profile': 'shell'}, 400), ('ui', {'command': 'touch /tmp/bad'}, 400),
    ('ui', ['full'], 400), ('ui', None, 400),
])
def test_launch_rejects_unrecognized_commands_and_profiles(app, kind, payload, status):
    with patch('home.test_runs.subprocess.run') as run:
        response = app.test_client().post(f'/tests/{kind}/run', json=payload)
    assert response.status_code == status
    run.assert_not_called()


def test_routes_expose_independent_results_and_confine_files(app, tmp_path):
    record, _ = launch(app)
    with app.app_context():
        directory = test_runs.suite_dir('unit') / record['id']
        (directory / 'console.log').write_text('<script>not markup</script>')
        (directory / 'coverage').mkdir()
        (directory / 'coverage/index.html').write_text('<h1>Coverage</h1>')
        secret = tmp_path / 'outside.txt'
        secret.write_text('outside')
        (directory / 'escape').symlink_to(secret)
        test_runs.write(directory / 'run.json', {**record, 'state': 'failed', 'finished_at': test_runs.now()})
        test_runs.write(test_runs.suite_dir('unit') / 'latest.json', {'id': record['id']})
    client = app.test_client()
    assert client.get('/tests/').status_code == 200
    assert b'No completed run yet' in client.get('/tests/ui/latest').data
    latest = client.get('/tests/unit/latest')
    assert latest.status_code == 302 and record['id'] in latest.location
    report = client.get(latest.location)
    assert b'Open unit coverage' in report.data
    assert b'&lt;script&gt;not markup&lt;/script&gt;' in report.data
    prefix = f'/tests/unit/runs/{record["id"]}/files/'
    assert client.get(prefix + 'console.log').mimetype == 'text/plain'
    assert client.get(prefix + 'coverage/index.html').status_code == 200
    assert client.get(prefix + 'escape').status_code == 404
    assert client.get(prefix + '../latest.json').status_code == 404
    assert client.get('/tests/unit/runs/not-a-uuid/').status_code == 404
    assert client.get('/tests/unit/status').headers['Cache-Control'] == 'no-store'


def test_dashboard_links_to_tests_and_both_latest_reports(app):
    page = app.test_client().get('/').get_data(as_text=True)
    assert 'Test Coverage' not in page
    for target in ['/tests/', '/tests/unit/latest', '/tests/ui/latest']:
        assert f'href="{target}"' in page


def test_run_api_acknowledges_without_waiting_for_tests(app):
    record = dict(id=uuid.uuid4().hex, state='starting')
    with patch('home.test_runs.start', return_value=(record, True)) as start:
        result = app.test_client().post('/tests/ui/run', json={'profile': 'editing'})
    assert result.status_code == 202
    assert result.json['run'] == record
    start.assert_called_once_with('ui', 'editing')
