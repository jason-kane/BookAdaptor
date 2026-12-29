"""Run ./bookadaptor in throwaway clones, with a stand-in for Docker."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import time

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
FAKE_DOCKER = r'''#!/usr/bin/env python3
import os, sys
from pathlib import Path
state = Path(os.environ['FAKE_DOCKER'])
line = ' '.join(sys.argv[1:]).replace('compose --profile * ', '')
with (state / 'log').open('a') as log:
    log.write(line + '\n')
def read(name):
    path = state / name
    return path.read_text() if path.exists() else ''
if read('fail') and read('fail') in line:
    sys.exit(1)
if line.startswith('ps'):
    print(read('installed') if ' -a' in line else read('running'))
elif line == 'config --services':
    print('home artifactserver postgres redis comfyui')
elif 'redis-cli' in line:
    print(read('jobs') or '{"count": 0, "jobs": {}, "waiting": 0}')
elif 'pg_dump' in line:
    print('dump')
'''


RENDER = {'id': 'r1', 'action': 'textoviva_six_shooter', 'author': 'Ian', 'title': 'Elegy', 'chapter': 1,
          'percent': '88', 'message': 'Checking image\n12 of 44'}


def jobs(*running, waiting=1):
    return json.dumps({'count': len(running), 'waiting': waiting,
                       'jobs': [{'started': time.time() - 3930, **job} for job in running]})


def git(folder, *arguments):
    return subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', *arguments],
                          cwd=folder, check=True, capture_output=True, text=True).stdout.strip()


class Install:
    def __init__(self, tmp_path):
        self.origin, self.clone, self.docker = tmp_path / 'origin', tmp_path / 'clone', tmp_path / 'docker'
        for folder in (self.origin / 'src/postgres', self.origin / 'src/todo', self.docker, tmp_path / 'bin'):
            folder.mkdir(parents=True)
        for name in ('bookadaptor', '.env.example', '.gitignore'):
            shutil.copy(ROOT / name, self.origin / name)
        for name in ('src/app.py', 'src/requirements.txt', 'src/todo/home.json', 'src/postgres/servers.json', 'notes.md'):
            (self.origin / name).write_text('1\n')
        git(self.origin, 'init', '-q', '-b', 'main')
        self.commit()
        git(tmp_path, 'clone', '-q', str(self.origin), str(self.clone))
        fake = tmp_path / 'bin/docker'
        fake.write_text(FAKE_DOCKER)
        fake.chmod(0o755)
        self.environment = {**os.environ, 'FAKE_DOCKER': str(self.docker),
                            'PATH': f'{fake.parent}:{os.environ["PATH"]}'}

    def commit(self, **files):
        for name, text in files.items():
            (self.origin / name).write_text(text)
        git(self.origin, 'add', '-A')
        git(self.origin, 'commit', '-qm', 'change')

    def publish(self, name):
        self.commit(**{name: '2\n'})

    def fake(self, name, text):
        (self.docker / name).write_text(text)

    def run(self, *arguments):
        (self.docker / 'log').write_text('')
        result = subprocess.run(['./bookadaptor', *arguments], cwd=self.clone, env=self.environment,
                                capture_output=True, text=True)
        self.log = (self.docker / 'log').read_text().splitlines()
        return result

    def called(self, text):
        return [index for index, line in enumerate(self.log) if text in line]

    @property
    def current(self):
        return git(self.clone, 'rev-parse', 'HEAD') == git(self.origin, 'rev-parse', 'HEAD')

    @property
    def backups(self):
        return list((self.clone / '.bookadaptor/backups').glob('*.dump'))


@pytest.fixture
def install(tmp_path):
    return Install(tmp_path)


@pytest.fixture
def installed(install):
    assert install.run('setup').returncode == 0
    install.fake('installed', 'home postgres redis artifactserver')
    install.fake('running', 'home postgres redis artifactserver comfyui')
    return install


def test_setup_builds_then_migrates_then_starts_home(install):
    result = install.run('setup')
    assert result.returncode == 0, result.stderr
    build, migrate, start = (install.called(text)[0] for text in
                             ('build home artifactserver', 'artifact_editor.db upgrade', '--no-build home'))
    assert build < migrate < start
    assert (install.clone / '.env').stat().st_mode & 0o777 == 0o600
    assert (install.clone / 'src/postgres/pgpass').is_file()
    assert git(install.clone, 'status', '--porcelain') == ''


def test_setup_refuses_an_existing_install(installed):
    result = installed.run('setup')
    assert result.returncode == 1 and 'update' in result.stderr
    assert not installed.called('build')


def test_update_does_nothing_when_current(installed):
    assert 'Already up to date' in installed.run('update').stdout
    assert not installed.called('stop')


def test_update_backs_up_before_migrating_and_restarts_what_ran(installed):
    installed.publish('src/app.py')
    result = installed.run('update')
    assert result.returncode == 0, result.stderr
    stop, dump, migrate, start = (installed.called(text)[0] for text in
                                  ('stop artifactserver home', 'pg_dump', 'db upgrade', 'up -d --no-build'))
    assert stop < dump < migrate < start
    assert installed.log[start].endswith('artifactserver comfyui home postgres redis')
    assert not [line for line in installed.log if line.startswith('build')]
    assert installed.current and len(installed.backups) == 1
    assert installed.backups[0].stat().st_mode & 0o777 == 0o600
    assert 'Already up to date' in installed.run('update').stdout


def test_update_rebuilds_only_the_changed_image(installed):
    installed.publish('src/requirements.txt')
    assert installed.run('update').returncode == 0
    assert [line for line in installed.log if line.startswith('build')] == ['build artifactserver']


def test_documentation_changes_do_not_interrupt_the_app(installed):
    installed.fake('jobs', jobs(RENDER))
    installed.publish('notes.md')
    assert installed.run('update').returncode == 0
    assert installed.current and not installed.called('stop') and not installed.called('db upgrade')


def test_running_job_blocks_the_update_unless_forced(installed):
    installed.fake('jobs', jobs(RENDER))
    installed.publish('src/app.py')
    result = installed.run('update')
    assert result.returncode == 1
    for text in ('Six Shooter: Elegy by Ian, chapter 1', '88%, Checking image 12 of 44',
                 'Running for 1 h 5 min', '1 more job is waiting', '--force'):
        assert text in result.stderr
    assert not installed.current and not installed.called('stop')
    assert installed.run('update', '--force').returncode == 0
    assert installed.current


def test_steps_of_a_render_are_not_listed_as_separate_jobs(installed):
    installed.fake('jobs', jobs(RENDER, {'id': 'g1', 'parent': 'r1', 'label': 'Draw image'},
                                {'id': 'c1', 'label': 'Encode video'}, {'started': None}, waiting=0))
    installed.publish('src/app.py')
    message = installed.run('update').stderr
    assert 'these 3 jobs' in message and 'Encode video' in message and 'did not name' in message
    assert 'Draw image' not in message and 'waiting' not in message


def test_unreadable_job_list_blocks_the_update(installed):
    installed.fake('jobs', 'LOADING Redis is loading the dataset in memory')
    installed.publish('src/app.py')
    result = installed.run('update')
    assert result.returncode == 1 and 'LOADING Redis' in result.stderr
    assert not installed.called('stop')


@pytest.mark.skipif(not shutil.which('redis-server'), reason='needs redis-server')
def test_job_list_is_read_from_real_redis(tmp_path):
    script = {'__name__': 'script', '__file__': str(ROOT / 'bookadaptor')}
    exec((ROOT / 'bookadaptor').read_text(), script)
    socket = str(tmp_path / 'redis.sock')
    server = subprocess.Popen(['redis-server', '--port', '0', '--unixsocket', socket, '--save', ''],
                              cwd=tmp_path, stdout=subprocess.DEVNULL)
    def redis(*arguments):
        return subprocess.run(['redis-cli', '-s', socket, '--raw', *arguments], check=True,
                              capture_output=True, text=True).stdout
    def read():
        keys = script['RUNNING_JOBS'] + script['WAITING_JOBS']
        return json.loads(redis('eval', script['READ_JOBS'], str(len(keys)), *keys))
    try:
        for _ in range(100):
            if Path(socket).exists():
                break
            time.sleep(0.05)
        assert read()['count'] == 0
        redis('set', 'chapter_render:running', json.dumps({
            'job_id': 'r1', 'action': 'textoviva_score', 'title': 'Élégie', 'chapter_number': 1,
            'queue_started_at': 1767000000.5}))
        redis('hset', 'video_job:r1', 'percent', '88', 'message', 'Checking\nimages')
        redis('set', 'styler:worker-running', '1')
        redis('hset', 'cpu_jobs:running', 'w1', json.dumps({'job_id': 'c1', 'parent_job_id': 'r1', 'label': 'Frame'}))
        redis('lpush', 'cpu_jobs', '{}', '{}')
        redis('lpush', 'styler_idle_jobs', '{}')
        found = read()
    finally:
        server.terminate()
        server.wait()
    assert found['count'] == 3 and found['waiting'] == 3
    render, unnamed, step = found['jobs']
    assert (render['title'], render['percent'], render['message']) == ('Élégie', '88', 'Checking\nimages')
    assert int(render['started']) == 1767000000 and unnamed == {} and step['parent'] == 'r1'
    assert 'Score: Élégie, chapter 1' in script['describe_job'](render)


def test_uncommitted_code_blocks_the_update(installed):
    (installed.clone / 'src/app.py').write_text('mine\n')
    installed.publish('notes.md')
    result = installed.run('update')
    assert result.returncode == 1 and 'src/app.py' in result.stderr
    assert not installed.current and (installed.clone / 'src/app.py').read_text() == 'mine\n'


def test_todo_lists_saved_by_the_app_block_only_when_they_collide(installed):
    todo = installed.clone / 'src/todo/home.json'
    todo.write_text('mine\n')
    installed.publish('src/app.py')
    assert installed.run('update').returncode == 0
    assert todo.read_text() == 'mine\n'
    installed.publish('src/todo/home.json')
    assert installed.run('update').returncode == 1
    assert todo.read_text() == 'mine\n'


def test_failed_backup_keeps_the_old_version_running(installed):
    installed.fake('fail', 'pg_dump')
    installed.publish('src/app.py')
    assert installed.run('update').returncode == 1
    assert installed.called('start artifactserver home')
    assert not installed.current and not installed.backups


def test_failed_migration_can_be_finished_later(installed):
    installed.fake('fail', 'db upgrade')
    installed.publish('src/app.py')
    result = installed.run('update')
    assert result.returncode == 1 and 'not finished' in result.stderr
    assert not installed.called('up -d --no-build')
    installed.fake('fail', '')
    installed.fake('running', 'postgres redis')
    assert installed.run('update').returncode == 0
    start = installed.log[installed.called('up -d --no-build')[0]]
    assert start.endswith('artifactserver comfyui home postgres redis')


def test_diverged_branch_is_left_alone(installed):
    (installed.clone / 'src/app.py').write_text('mine\n')
    git(installed.clone, 'commit', '-qam', 'mine')
    installed.publish('notes.md')
    result = installed.run('update')
    assert result.returncode == 1 and 'both changed' in result.stderr


def test_every_service_running_checkout_code_is_stopped():
    source = (ROOT / 'bookadaptor').read_text()
    names = source.split('APP_SERVICES = (')[1].split(')')[0]
    services = yaml.safe_load((ROOT / 'docker-compose.yaml').read_text())['services']
    for name, service in services.items():
        mounts = [volume.split(':')[0].rstrip('/') for volume in service.get('volumes', []) if isinstance(volume, str)]
        if {'./src', './home'} & set(mounts) and 'test' not in service.get('profiles', []):
            assert f"'{name}'" in names, name


def test_save_and_load_pass_the_chosen_folder_to_the_app(installed, tmp_path):
    folder = tmp_path / 'my books/fables'
    result = installed.run('save-book', 'Aesop', 'Fables', str(folder), '--chapters', '1-3', '--license', 'CC0-1.0')
    assert result.returncode == 0, result.stderr
    line = installed.log[installed.called('artifact_editor.share')[0]]
    assert f'-v {folder}:/share ' in line and line.endswith('save --chapters=1-3 --license=CC0-1.0 -- Aesop Fables')
    assert installed.run('load-book', str(folder), '--as', 'Copy').returncode == 0
    line = installed.log[installed.called('artifact_editor.share')[0]]
    assert f'-v {folder}:/share:ro ' in line and line.endswith('load --as=Copy')


def test_load_needs_an_existing_folder(installed, tmp_path):
    result = installed.run('load-book', str(tmp_path / 'nowhere'))
    assert result.returncode == 1 and not installed.called('artifact_editor.share')
