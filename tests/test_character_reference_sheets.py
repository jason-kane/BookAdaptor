"""MiniMax sheets are separate, fixed-layout assets made with the trained adapter."""
import json
from pathlib import Path
from types import SimpleNamespace
import sys

from PIL import Image
import pytest
from artifact_editor.characters import reference_sheets as sheets


def test_sheet_layout_preserves_distinct_panels_and_full_source_frames(tmp_path):
    colors = ['red', 'green', 'blue', 'yellow', 'cyan', 'magenta', 'orange', 'black']
    panels = []
    for index, color in enumerate(colors):
        path = tmp_path / f'{index}.png'
        Image.new('RGB', (512, 768), color).save(path)
        panels.append(path)
    destination = tmp_path / 'sheet.png'
    sheets.compose_sheet(panels, destination)
    with Image.open(destination) as sheet:
        assert sheet.size == (2108, 1572)
        for index, color in enumerate(colors):
            assert sheet.getpixel((12 + index % 4 * 524 + 256, 12 + index // 4 * 780 + 384)) == Image.new('RGB', (1, 1), color).getpixel((0, 0))
    sheets.compose_portrait_sheet(panels[4:7], tmp_path / 'portrait.png')
    with Image.open(tmp_path / 'portrait.png') as portrait:
        assert portrait.size == (1584, 792)
    with pytest.raises(ValueError):
        sheets.compose_sheet(panels[:3], destination)


def test_sheet_panels_are_separate_views_with_consistent_identity_and_outfit():
    assert len(sheets.VIEWS) == len(set(sheets.VIEWS)) == 8
    for view in sheets.VIEWS:
        prompt = sheets.panel_prompt('A traveler.\n\nA full-body reference.', view)
        assert '\n' not in prompt
        assert 'exactly once in one uninterrupted frame' in prompt
        assert 'exact same outfit in every view' in prompt
        assert 'entire head in frame' in prompt
        assert 'plain light neutral backdrop' in prompt
        assert 'soft even diffuse studio lighting' in prompt
    assert all('full-body' in view for view in sheets.VIEWS[:4])
    assert all('close-up' in view for view in sheets.VIEWS[4:])


def test_successful_training_sheet_queue_reuses_active_job(tmp_path, monkeypatch):
    import task_queue
    import worker_startup
    from artifact_editor import cache
    from artifact_editor.characters import reference_sheets
    (tmp_path / 'Writer/Book/chapter/0001').mkdir(parents=True)
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path)))
    class Redis:
        hashes = {}
        def hgetall(self, key): return self.hashes.get(key, {})
    redis, queued = Redis(), []
    monkeypatch.setattr(cache, 'r', redis)
    monkeypatch.setattr(worker_startup, 'ensure_worker_services', lambda: None)
    def enqueue(client, queue, task, **kwargs):
        queued.append(task)
        client.hashes[kwargs['status_key']] = kwargs['status']
    monkeypatch.setattr(task_queue, 'enqueue_task', enqueue)
    draft = {'id': 'draft', 'character_tag': 'Alice', 'model': 'krea2', 'filename': 'trained.safetensors',
             'trigger': 'identity_alice', 'concept': 'A traveler'}
    book = SimpleNamespace(bookdir='Writer/Book')
    identity = reference_sheets.queue_sheet(book, draft)
    assert reference_sheets.queue_sheet(book, draft) == identity
    assert len(queued) == 1
    assert queued[0]['sheet_adapter'] == 'trained.safetensors'
    assert queued[0]['reference_sheet'] is True
    assert queued[0]['action'] == 'character_image'
    assert queued[0]['chapter_number'] == 1


def test_training_success_survives_sheet_queue_failure(tmp_path, monkeypatch):
    from artifact_editor.book import lora_training, lora_wizard
    from artifact_editor import loras
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path), LORA_DIR=str(tmp_path / 'loras')))
    monkeypatch.setattr(loras, 'catalog', lambda *args: [])
    monkeypatch.setattr(lora_training, 'attach_character_lora', lambda *args: None)
    monkeypatch.setattr(sheets, 'queue_sheet', lambda *args: (_ for _ in ()).throw(RuntimeError('Queue unavailable')))
    book = SimpleNamespace(bookdir='Writer/Book')
    draft = {'id': '12345678-1234-1234-1234-123456789abc', 'character_tag': 'Alice', 'model': 'krea2',
             'images': [], 'trigger': 'identity_alice', 'concept': 'A traveler', 'name': 'Alice'}
    folder = lora_wizard.directory(book, draft['id'])
    name = lora_training.training_config(book, draft)['config']['name']
    output = folder / 'output' / name
    output.mkdir(parents=True)
    (output / (name + '.safetensors')).write_bytes(b'adapter')
    lora_training.register(book, draft)
    assert draft['status'] == 'complete'
    assert draft['minimax_sheet_state'] == 'failed'
    assert draft['minimax_sheet_error'] == 'Queue unavailable'


def test_sheet_worker_uses_exact_adapter_keeps_identity_and_resumes_panels(tmp_path, monkeypatch):
    from artifact_editor.characters import characters, references
    from artifact_editor import loras, reference_images
    from artifact_editor.book import lora_wizard
    from uuid import uuid4
    input_dir, output_dir = tmp_path / 'input', tmp_path / 'output'
    output_dir.mkdir()
    reference = tmp_path / 'approved.png'
    Image.new('RGB', (32, 48), 'red').save(reference)
    original = reference.read_bytes()
    character = {'name':'Alice', 'krea2_lora':'trained.safetensors'}
    chapter = SimpleNamespace(bookdir='Writer/Book', chapterdir='Writer/Book/chapter/0001')
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path),
        COMFY_DIRS={'artifactserver':{'INPUT_DIR':str(input_dir), 'OUTPUT_DIR':str(output_dir)}}))
    monkeypatch.setattr(characters, 'get_book_character', lambda *args: character)
    monkeypatch.setattr(characters, 'update_book_character', lambda chapter, tag, changes: character.update(changes['attributes']))
    monkeypatch.setattr(references, 'reference_image_file', lambda *args: reference)
    monkeypatch.setattr(loras, 'catalog', lambda *args: [{'filename':'trained.safetensors', 'bookdir':'Writer/Book', 'character_tag':'Alice'}])
    applied, rendered = [], []
    monkeypatch.setattr(loras, 'apply_to_workflow', lambda workflow, adapters, model: applied.append((adapters,model)))
    monkeypatch.setattr(reference_images, 'reference_workflow', lambda *args: (
        {'1':{'class_type':'CLIPTextEncode','inputs':{'clip':['2',0]}}}, {'FILENAME_PREFIX':'panel-'}))
    def render(workflow, template_environment):
        rendered.append(True)
        assert next(input_dir.glob('*.png')).read_bytes() == original
        Image.new('RGB',(64,96),(len(rendered)*25,50,75)).save(output_dir / f'panel-{len(rendered)}.png')
    monkeypatch.setitem(sys.modules,'comfy',SimpleNamespace(run_workflow=render))
    draft = {'id':uuid4().hex, 'status':'complete', 'filename':'trained.safetensors'}
    lora_wizard.save(chapter,draft)
    task = {'character_tag':'Alice','sheet_adapter':'trained.safetensors','sheet_draft':draft['id'],
            'sheet_trigger':'identity_alice','description':'A traveler'}
    sheets.generate(chapter,task,lambda *args:None)
    assert applied == [(['trained.safetensors'],'krea2')]*4
    assert reference.read_bytes() == original
    assert 'reference_asset_id' not in character
    assert (tmp_path / chapter.bookdir / character['minimax_reference_sheet']).is_file()
    assert (tmp_path / chapter.bookdir / character['minimax_portrait_sheet']).is_file()
    assert lora_wizard.load(chapter,draft['id'])['minimax_sheet_state'] == 'complete'
    assert not (tmp_path / chapter.bookdir / 'source/character_training').exists()
    sheets.generate(chapter,task,lambda *args:None)
    assert len(rendered) == 4  # Resume reuses the finished full-body views.


def test_detail_panels_enlarge_faces_and_outfits_without_cutting_full_views(tmp_path):
    views = []
    for index in range(4):
        path = tmp_path / f'full-{index}.png'
        Image.new('RGB', (768,1152), (index*60,20,40)).save(path)
        views.append(path)
    details = sheets.detail_panels(views,tmp_path)
    assert len(details) == 4
    for source in views:
        with Image.open(source) as image:
            assert image.size == (768,1152)
    with Image.open(details[0]) as image:
        assert image.width == 384
        assert image.height == 461
    with Image.open(details[1]) as image:
        assert image.getpixel((0,0)) == (120,20,40)
