"""A styles update must not touch tags, ratings, queues or job records in Redis."""
import ast
import json
from pathlib import Path

import fakeredis
import pytest

from styler import style_duplicates, styles

SAVED = {
    'styler:manual-tags:oil': {'mine'}, 'styler:tag-suppressed:oil': {'paint'},
    'styler:auto-tags:oil': {'warm'}, 'styler:topic-members:art': {'oil'},
}


@pytest.fixture
def catalog(tmp_path, monkeypatch):
    client = fakeredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr(styles, 'r', client)
    monkeypatch.setattr(styles.const, 'STYLES_DIR', str(tmp_path))
    monkeypatch.setattr(style_duplicates, 'MERGES_FILE', tmp_path / 'merges.json')

    def write(folder, names, prompt='{prompt}, new'):
        (tmp_path / folder).mkdir(exist_ok=True)
        (tmp_path / folder / 'Basic.json').write_text(json.dumps(
            [dict(name=name, prompt=prompt, negative_prompt='blur') for name in names]))
    write('Paint', ['Oil', 'Ink'])
    return client, write


def curate(client):
    """Redis after an earlier import, edited by hand. Ink was deleted."""
    client.hset('oil', mapping=dict(name='My oil', prompt='{prompt}, old', negative_prompt='', tier_krea2='6'))
    client.sadd('oil/tags', 'basic', 'mine')
    client.sadd('basic/tags', 'oil')
    client.sadd('mine/tags', 'oil')
    client.sadd('tags', 'basic', 'mine')
    for key, values in SAVED.items():
        client.sadd(key, *values)
    client.lpush('video_render_jobs', 'job')
    client.set('task-timing:v1:render', '12')
    client.set('styler:metadata:v1:oil', 'old')


@pytest.mark.parametrize('version, category', [(None, None), ('1.0', None), (styles.VERSION, 'Paint')])
def test_update_keeps_everything_but_the_prompts(catalog, version, category):
    client, _ = catalog
    curate(client)
    if version is not None:
        client.set('styles_version', version)
    styles.check_upgrade(category)
    assert client.hgetall('oil') == dict(name='My oil', prompt='{prompt}, new', negative_prompt='blur', tier_krea2='6')
    assert client.smembers('oil/tags') == {'basic', 'mine'}
    assert client.smembers('tags') == {'basic', 'mine'}
    assert {key: client.smembers(key) for key in SAVED} == SAVED
    assert client.lrange('video_render_jobs', 0, -1) == ['job']
    assert client.get('task-timing:v1:render') == '12'
    assert not client.exists('styler:metadata:v1:oil', 'ink', 'upgrading')
    assert client.get('styles_version') == str(styles.VERSION)


def test_empty_redis_gets_the_whole_catalog(catalog):
    client, write = catalog
    write('Words', ['Upgrading', 'Tags', 'Oil'], '{prompt}, words')
    styles.check_upgrade()
    assert client.hgetall('ink') == dict(name='Ink', prompt='{prompt}, new', negative_prompt='blur')
    assert client.smembers('oil/tags') == {'paint', 'words', 'basic'}
    assert client.smembers('paint/tags') == {'oil', 'ink'}
    assert client.smembers('tags') == {'paint', 'words', 'basic'}
    assert not client.exists('upgrading')


def test_later_update_adds_new_styles_but_not_deleted_ones(catalog):
    client, write = catalog
    curate(client)
    client.lpush('categories', 'basic')
    styles.check_upgrade()
    write('Paint', ['Oil', 'Ink', 'Chalk'])
    client.set('styles_version', '1.0')
    styles.check_upgrade()
    assert client.hget('chalk', 'name') == 'Chalk'
    assert client.smembers('chalk/tags') == {'paint', 'basic'}
    assert not client.exists('ink') and not client.exists('categories')


def test_merged_styles_stay_merged(catalog):
    client, _ = catalog
    curate(client)
    client.hset('ink', 'merged_into', 'oil')
    styles.check_upgrade()
    assert client.hgetall('ink') == {'merged_into': 'oil'}


def test_broken_file_changes_nothing_and_an_interrupted_import_resumes(catalog, monkeypatch):
    client, write = catalog
    broken = Path(styles.const.STYLES_DIR) / 'Paint' / 'Broken.json'
    broken.write_text('[')
    with pytest.raises(json.JSONDecodeError):
        styles.check_upgrade()
    assert set(client.keys()) == {'upgrading'}
    broken.unlink()
    client.delete('upgrading')

    write('Paint', [f'Style {number}' for number in range(900)])
    execute, writes = fakeredis.FakeRedis.pipeline, []

    def failing_pipeline(self, transaction=True, **options):
        if transaction:
            writes.append(1)
            if len(writes) == 2:
                raise ConnectionError('Redis stopped')
        return execute(self, transaction=transaction, **options)
    monkeypatch.setattr(fakeredis.FakeRedis, 'pipeline', failing_pipeline)
    with pytest.raises(ConnectionError):
        styles.check_upgrade()
    assert not client.exists('styles_version') and client.exists('style_0') and not client.exists('style_899')
    client.delete('upgrading')  # Expires by itself after five minutes.
    styles.check_upgrade()
    assert client.exists('style_899') and client.exists('styles_version')


def test_textoviva_uses_the_same_importer_and_nothing_flushes_redis():
    source = Path(styles.__file__).resolve().parents[1]
    tree = ast.parse((source / 'artifact_editor/textoviva/textoviva.py').read_text())
    function = next(node for node in tree.body if getattr(node, 'name', '') == 'check_upgrade')
    assert 'from styler.styles import check_upgrade as upgrade' in ast.unparse(function)
    for path in source.rglob('*.py'):
        if 'tests' not in path.parts and path.is_file():
            text = path.read_text(errors='replace').lower()
            assert '.flushdb(' not in text and '.flushall(' not in text, path
