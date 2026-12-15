"""Dataset fills stay character-scoped, bounded and idempotent."""
import json
from pathlib import Path
from types import SimpleNamespace
import sys

import pytest
from artifact_editor.characters import lora_dataset as dataset, loras, characters, references, text_description


class Redis:
    def __init__(self):
        self.values, self.hashes, self.lists = {}, {}, {}
    def get(self, key): return self.values.get(key)
    def set(self, key, value, **kwargs): self.values[key] = value
    def hgetall(self, key): return dict(self.hashes.get(key, {}))
    def lrange(self, key, start, stop): return self.lists.get(key, [])


@pytest.fixture
def setup_dataset(tmp_path, monkeypatch):
    import task_queue
    import worker_startup
    from artifact_editor import cache
    chapter = SimpleNamespace(bookdir='Writer/Book', chapterdir='Writer/Book/chapter/0001',
        author=SimpleNamespace(name='Writer'), title='Book', number=1, language='english')
    (tmp_path / chapter.bookdir).mkdir(parents=True)
    redis, queued, files = Redis(), [], []
    character = {'name': 'Alice', 'krea2_lora_size': 5}
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path)))
    monkeypatch.setattr(cache, 'r', redis)
    monkeypatch.setattr(characters, 'get_book_character', lambda *args: character)
    monkeypatch.setattr(text_description, 'reference_description', lambda *args: 'A traveler')
    monkeypatch.setattr(references, 'reference_image_file', lambda *args: tmp_path / 'reference.png')
    monkeypatch.setattr(loras, 'candidates', lambda *args: list(files))
    monkeypatch.setattr(dataset, 'images', lambda *args: list(files)[:dataset.size(character)])
    monkeypatch.setattr(worker_startup, 'ensure_worker_services', lambda: None)
    def enqueue(client, queue, task, **kwargs):
        queued.append(task)
        client.hashes[kwargs['status_key']] = kwargs['status']
    monkeypatch.setattr(task_queue, 'enqueue_task', enqueue)
    return chapter, redis, character, queued, files


def test_fill_only_missing_and_reuses_active_job_across_chapters(setup_dataset):
    chapter, redis, character, queued, files = setup_dataset
    files.extend(['one.png', 'two.png'])
    first = dataset.ensure(chapter, 'Alice')
    assert queued[0]['training_views'] == 3
    assert queued[0]['training_target'] is True
    chapter.number = 2
    chapter.chapterdir = 'Writer/Book/chapter/0002'
    assert dataset.ensure(chapter, 'Alice')['job_id'] == first['job_id']
    assert len(queued) == 1
    assert dataset.key(chapter, 'Alice') != dataset.key(chapter, 'Bob')


def test_full_size_does_not_enqueue_and_size_change_reuses_job(setup_dataset):
    chapter, redis, character, queued, files = setup_dataset
    files.extend(['image'] * 5)
    assert dataset.ensure(chapter, 'Alice')['state'] == 'complete'
    assert queued == []
    character['krea2_lora_size'] = 10
    first = dataset.ensure(chapter, 'Alice')
    character['krea2_lora_size'] = 15
    assert dataset.ensure(chapter, 'Alice')['job_id'] == first['job_id']
    assert len(queued) == 1


def test_deletion_after_completion_fills_gap_and_failed_jobs_do_not_loop(setup_dataset):
    chapter, redis, character, queued, files = setup_dataset
    first = dataset.ensure(chapter, 'Alice')
    redis.hashes['video_job:' + first['job_id']]['state'] = 'failed'
    assert dataset.ensure(chapter, 'Alice')['state'] == 'failed'
    assert len(queued) == 1
    replacement = dataset.ensure(chapter, 'Alice', retry=True)
    assert replacement['job_id'] != first['job_id']
    assert len(queued) == 2
    redis.hashes['video_job:' + replacement['job_id']]['state'] = 'complete'
    files.extend(['image'] * 4)
    dataset.ensure(chapter, 'Alice')
    assert queued[-1]['training_views'] == 1


def test_adopts_existing_manual_batch_instead_of_duplicate_submission(setup_dataset):
    chapter, redis, character, queued, files = setup_dataset
    redis.set('styler:worker-running', json.dumps({'job_id': 'existing', 'author': 'Writer',
        'title': 'Book', 'character_tag': 'Alice', 'action': 'character_image', 'training_views': 5}))
    assert dataset.ensure(chapter, 'Alice')['job_id'] == 'existing'
    assert queued == []


def test_character_sizes_accept_only_supported_values():
    for size in range(5, 51, 5):
        assert dataset.size({'krea2_lora_size': size}) == size
    for size in [0, 1, 51, '10', None, True]:
        assert dataset.size({'krea2_lora_size': size}) == 30
        assert not dataset.configured({'krea2_lora_size': size})


@pytest.mark.parametrize('new_size, expected_renders', [(5, 1), (10, 6)])
def test_worker_rechecks_latest_size_between_images(tmp_path, monkeypatch, new_size, expected_renders):
    from artifact_editor import reference_images
    reference = tmp_path / 'approved.png'
    reference.write_bytes(b'identity')
    input_dir, output_dir = tmp_path / 'input', tmp_path / 'output'
    output_dir.mkdir()
    character = {'krea2_lora_size': 10 if new_size == 5 else 5}
    saved, renders = ['existing'] * 4, []
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path),
        COMFY_DIRS={'artifactserver': {'INPUT_DIR': str(input_dir), 'OUTPUT_DIR': str(output_dir)}}))
    monkeypatch.setattr(characters, 'get_book_character', lambda *args: character)
    monkeypatch.setattr(references, 'reference_image_file', lambda *args: reference)
    monkeypatch.setattr(loras, 'candidates', lambda *args: list(saved))
    monkeypatch.setattr(loras, 'keep_candidate', lambda *args: saved.append('new'))
    monkeypatch.setattr(loras, 'apply_reference_lora', lambda *args: None)
    monkeypatch.setattr(reference_images, 'reference_workflow', lambda *args: (
        {'1': {'class_type': 'CLIPTextEncode', 'inputs': {'clip': ['2', 0]}}}, {'FILENAME_PREFIX': 'view'}))
    def render(*args, **kwargs):
        renders.append(True)
        character['krea2_lora_size'] = new_size
        (output_dir / 'view.png').write_bytes(b'new image')
    monkeypatch.setitem(sys.modules, 'comfy', SimpleNamespace(run_workflow=render))
    loras.generate_training_views(SimpleNamespace(chapterdir='Writer/Book/chapter/1'),
        'Alice', 'A traveler', 1, lambda *args: None, target_size=True)
    assert len(saved) == new_size
    assert len(renders) == expected_renders
    assert reference.read_bytes() == b'identity'
    assert not list(input_dir.glob('*.png'))


def test_completion_recheck_does_not_adopt_its_own_finished_worker_marker(setup_dataset):
    chapter, redis, character, queued, files = setup_dataset
    first = dataset.ensure(chapter, 'Alice')
    redis.hashes['video_job:' + first['job_id']]['state'] = 'complete'
    redis.set('styler:worker-running', json.dumps(queued[0]))
    replacement = dataset.ensure(chapter, 'Alice')
    assert replacement['job_id'] != first['job_id']
    assert len(queued) == 2


def test_orphaned_running_job_requeues_missing_slots(setup_dataset):
    chapter, redis, character, queued, files = setup_dataset
    first = dataset.ensure(chapter, 'Alice')
    redis.hashes['video_job:' + first['job_id']].update(state='running', queue_started_at=1)
    assert dataset.job(chapter, 'Alice')['state'] == 'interrupted'
    replacement = dataset.ensure(chapter, 'Alice')
    assert replacement['job_id'] != first['job_id']
    assert len(queued) == 2
    # A real worker or queue entry must keep ownership, even for a long job.
    redis.hashes['video_job:' + replacement['job_id']].update(state='running', queue_started_at=1)
    redis.set('styler:worker-running', json.dumps(queued[-1]))
    assert dataset.job(chapter, 'Alice')['state'] == 'running'
