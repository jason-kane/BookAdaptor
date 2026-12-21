"""Dataset fills stay character-scoped, bounded and idempotent."""
import json
from pathlib import Path
from types import SimpleNamespace
import sys

import pytest
from PIL import Image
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


@pytest.mark.parametrize('new_size, delete_first, expected_renders', [(5, False, 1), (10, False, 6), (5, True, 2)])
def test_worker_rechecks_latest_size_between_images(tmp_path, monkeypatch, new_size, delete_first, expected_renders):
    from artifact_editor import reference_images
    reference = tmp_path / 'approved.png'
    Image.new('RGB', (16, 16), 'gray').save(reference)
    original = reference.read_bytes()
    input_dir, output_dir = tmp_path / 'input', tmp_path / 'output'
    output_dir.mkdir()
    character = {'krea2_lora_size': 10 if new_size == 5 else 5}
    saved, renders = ['existing'] * 4, []
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path),
        COMFY_DIRS={'artifactserver': {'INPUT_DIR': str(input_dir), 'OUTPUT_DIR': str(output_dir)}}))
    monkeypatch.setattr(characters, 'get_book_character', lambda *args: character)
    monkeypatch.setattr(references, 'reference_image_file', lambda *args: reference)
    monkeypatch.setattr(loras, 'candidates', lambda *args: list(saved))
    monkeypatch.setattr(loras, 'keep_candidate', lambda *args, **kwargs: saved.append('new'))
    monkeypatch.setattr(loras, 'apply_reference_lora', lambda *args: None)
    monkeypatch.setattr(reference_images, 'reference_workflow', lambda *args: (
        {'1': {'class_type': 'CLIPTextEncode', 'inputs': {'clip': ['2', 0]}}}, {'FILENAME_PREFIX': 'view'}))
    def render(*args, **kwargs):
        renders.append(kwargs['template_environment']['PROMPT'])
        if delete_first and len(renders) == 1:
            saved.pop()
        character['krea2_lora_size'] = new_size
        (output_dir / 'view.png').write_bytes(b'new image')
    monkeypatch.setitem(sys.modules, 'comfy', SimpleNamespace(run_workflow=render))
    loras.generate_training_views(SimpleNamespace(bookdir='Writer/Book', chapterdir='Writer/Book/chapter/1'),
        'Alice', 'A traveler', 1, lambda *args: None, target_size=True)
    assert len(saved) == new_size
    assert len(renders) == expected_renders
    poses = [prompt.split('uninterrupted frame showing ')[1].split(', with ')[0] for prompt in renders]
    assert len(set(poses)) == len(poses)
    if delete_first:
        assert 'vivid color' in renders[0]
        assert 'pure black and white' in renders[1]
    assert reference.read_bytes() == original
    assert not list(input_dir.glob('*.png'))


@pytest.mark.parametrize('mode, pixel, expected', [
    ('L', 115, True),
    ('RGB', (115, 115, 115), True),
    ('RGB', (115, 112, 114), True),
    ('RGB', (156, 150, 143), True),  # Warm paper in Herbert's ink drawing.
    ('RGB', (139, 120, 101), False),
    ('RGB', (110, 150, 210), False),
])
def test_detect_monochrome_reference(tmp_path, mode, pixel, expected):
    path = tmp_path / 'reference.png'
    Image.new(mode, (20, 20), pixel).save(path)
    assert loras._is_monochrome_reference(path) is expected


def test_reference_color_detection_ignores_hidden_rgb_but_keeps_visible_accents(tmp_path):
    path = tmp_path / 'reference.png'
    image = Image.new('RGBA', (100, 100), (255, 0, 0, 0))
    image.paste('gray', (25, 25, 75, 75))
    image.save(path)
    assert loras._is_monochrome_reference(path)
    image.paste('blue', (40, 40, 50, 50))
    image.save(path)
    assert not loras._is_monochrome_reference(path)


@pytest.mark.parametrize('monochrome', [True, False])
def test_training_palette_across_manual_and_resumed_views(tmp_path, monkeypatch, monochrome):
    from artifact_editor import reference_images
    chapter = SimpleNamespace(bookdir='Writer/Book', chapterdir='Writer/Book/chapter/1')
    reference = tmp_path / 'approved.png'
    Image.new('RGB', (16, 16), (156, 150, 143) if monochrome else 'orange').save(reference)
    original = reference.read_bytes()
    output = tmp_path / 'view.png'
    Image.new('RGB', (16, 16), (160, 120, 80)).save(output)
    rendered = output.read_bytes()
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path),
        COMFY_DIRS={'artifactserver': {'INPUT_DIR': str(tmp_path / 'input'), 'OUTPUT_DIR': str(tmp_path)}}))
    monkeypatch.setattr(characters, 'get_book_character', lambda *args: {'krea2_lora_size': 5})
    monkeypatch.setattr(references, 'reference_image_file', lambda *args: reference)
    monkeypatch.setattr(loras, 'apply_reference_lora', lambda *args: None)
    monkeypatch.setattr(reference_images, 'character_prompt', lambda chapter, prompt: prompt)
    monkeypatch.setattr(reference_images, 'reference_workflow', lambda *args: (
        {'1': {'class_type': 'CLIPTextEncode', 'inputs': {'clip': ['2', 0]}}}, {'FILENAME_PREFIX': 'view'}))
    prompts, copies = [], []
    def render(workflow, template_environment):
        prompts.append(template_environment['PROMPT'])
        assert (tmp_path / 'input' / workflow['2']['inputs']['image']).read_bytes() == original
    monkeypatch.setitem(sys.modules, 'comfy', SimpleNamespace(run_workflow=render))
    keep = loras.keep_candidate
    def record_candidate(*args, **kwargs):
        copies.append(tmp_path / chapter.bookdir / 'source' / keep(*args, **kwargs))
    monkeypatch.setattr(loras, 'keep_candidate', record_candidate)
    loras.generate_training_views(chapter, 'Alice', 'A traveler', 2, lambda *args: None)
    loras.generate_training_views(chapter, 'Alice', 'A traveler', 3, lambda *args: None, target_size=True)
    assert len(prompts) == len(copies) == 5
    assert reference.read_bytes() == original and output.read_bytes() == rendered
    if monochrome:
        levels = ['pure black and white', 'lightly tinted', 'muted color', 'full natural color', 'vivid color']
        for prompt, level in zip(prompts, levels):
            assert prompt.startswith(f'Render both the character and background in {level}')
            assert 'same target individual from Picture 1' in prompt
            assert 'hair, skin or fur color' not in prompt
        for prompt, hue in zip(prompts[1:], ('rust-red', 'burgundy', 'deep blue', 'scarlet')):
            assert f'{hue} clothing accents' in prompt
            assert 'lifelike colors' in prompt
        assert 'lifelike colors' not in prompts[0]
        chroma = []
        for path in copies:
            with Image.open(path) as image:
                pixel = image.getpixel((0, 0))
                chroma.append(max(pixel) - min(pixel))
        assert chroma[0] == 0 and chroma[3] == 80
        assert all(a < b for a, b in zip(chroma, chroma[1:]))
    else:
        assert all('A traveler.' in prompt and 'character and background in' not in prompt for prompt in prompts)
        assert all(path.read_bytes() == rendered for path in copies)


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
