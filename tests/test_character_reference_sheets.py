"""MiniMax sheets are separate, fixed-layout assets made with the trained adapter."""
import json
from pathlib import Path
from types import SimpleNamespace
import sys

from PIL import Image
import pytest
from artifact_editor.characters import reference_sheets as sheets


def test_sheet_layout_preserves_distinct_panels_and_full_source_frames(tmp_path):
    colors = ['red', 'green', 'blue', 'yellow', 'cyan', 'magenta']
    panels = []
    for index, color in enumerate(colors):
        path = tmp_path / f'{index}.png'
        Image.new('RGB', (512, 768), color).save(path)
        panels.append(path)
    destination = tmp_path / 'sheet.png'
    sheets.compose_sheet(panels, destination)
    with Image.open(destination) as sheet:
        assert sheet.size == (1584, 1572)
        for index, color in enumerate(colors):
            x, y = 12 + index % 3 * 524, 12 + index // 3 * 780
            expected = Image.new('RGB', (1, 1), color).getpixel((0, 0))
            assert sheet.getpixel((x, y)) == expected
            assert sheet.getpixel((x + 511, y + 767)) == expected
    sheets.compose_portrait_sheet(panels[3:], tmp_path / 'portrait.png')
    with Image.open(tmp_path / 'portrait.png') as portrait:
        assert portrait.size == (1584, 792)
    with pytest.raises(ValueError):
        sheets.compose_sheet(panels[:3], destination)


def test_sheet_panels_are_separate_views_with_consistent_identity_and_outfit():
    views = sheets.FULL_BODY_VIEWS + sheets.PORTRAIT_VIEWS
    assert len(views) == len(set(views)) == 6
    for index, view in enumerate(views):
        portrait = index >= len(sheets.FULL_BODY_VIEWS)
        prompt = sheets.panel_prompt('A traveler.\n\nA red coat. Holds a lantern.', view, portrait=portrait)
        assert '\n' not in prompt
        assert 'one character centered in a single uninterrupted frame' in prompt
        assert view in prompt
        assert 'A traveler. A red coat. Holds a lantern.' in prompt
        assert prompt.index('entire head in frame') < prompt.index('A traveler.')
        assert prompt.index('hands are empty and relaxed') < prompt.index('Holds a lantern.')
        assert 'Leave out any handheld objects' in prompt
        assert 'worn accessories only' in prompt
        assert 'hair, ears and any headwear' in prompt
        assert '10% of the image height' in prompt
        assert ('to the upper chest' in prompt) == portrait
        assert ('to below the soles' in prompt) != portrait
        assert 'plain light blue studio backdrop' in prompt
        assert 'soft even diffuse lighting' in prompt
    assert 'nose clearly points left' in sheets.PORTRAIT_VIEWS[1]
    assert 'nose clearly points right' in sheets.PORTRAIT_VIEWS[2]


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


def test_sheet_worker_renders_from_the_adapter_alone_and_resumes_panels(tmp_path, monkeypatch):
    from artifact_editor.characters import characters
    from artifact_editor import loras, reference_images
    from artifact_editor.book import lora_wizard
    from uuid import uuid4
    output_dir = tmp_path / 'output'
    output_dir.mkdir()
    character = {'name':'Alice', 'krea2_lora':'trained.safetensors'}
    chapter = SimpleNamespace(bookdir='Writer/Book', chapterdir='Writer/Book/chapter/0001')
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path), LORA_DIR=str(tmp_path / 'loras'),
        COMFY_DIRS={'artifactserver':{'INPUT_DIR':str(tmp_path / 'input'), 'OUTPUT_DIR':str(output_dir)}}))
    monkeypatch.setattr(characters, 'get_book_character', lambda *args: character)
    monkeypatch.setattr(characters, 'update_book_character', lambda chapter, tag, changes: character.update(changes['attributes']))
    monkeypatch.setattr(loras, 'catalog', lambda *args: [{'filename':'trained.safetensors', 'bookdir':'Writer/Book', 'character_tag':'Alice'}])
    applied, rendered, prompts = [], [], []
    from artifact_editor.characters import krea2_comfy_lora
    monkeypatch.setattr(krea2_comfy_lora, 'comfy_adapter', lambda directory, name: 'converted/' + name)
    def apply(workflow, adapters, model):
        applied.append((adapters, model))
        workflow['3'] = {'class_type': 'LoraLoaderModelOnly', 'inputs': {'lora_name': adapters[0], 'strength_model': 1}}
        workflow['2']['inputs']['model'] = ['3', 0]
    monkeypatch.setattr(loras, 'apply_to_workflow', apply)
    monkeypatch.setattr(reference_images, 'reference_workflow', lambda *args: (
        {'1':{'class_type':'CLIPTextEncode','inputs':{'clip':['2',0], 'text':'{{PROMPT}}'}},
         '2':{'class_type':'KSampler','inputs':{'seed':1}}}, {'FILENAME_PREFIX':'panel-'}))
    def render(workflow, template_environment):
        rendered.append(workflow)
        prompts.append(template_environment['PROMPT'])
        # Identity comes only from the LoRA: no reference image is loaded or encoded.
        assert workflow['3']['inputs']['lora_name'] == 'converted/trained.safetensors'
        assert workflow['2']['inputs']['model'] == ['3', 0]
        assert workflow['1']['inputs']['text'].startswith('identity_alice. ')
        assert 'Picture' not in template_environment['PROMPT']
        assert 'full-color character illustration' in template_environment['PROMPT']
        output = output_dir / f'panel-{len(rendered)}.png'
        from PIL import ImageDraw
        image = Image.new('RGB', (64, 96), 'white')
        ImageDraw.Draw(image).rectangle((20, 10, 44, 85), fill=(len(rendered)*25,50,75))
        image.save(output)
        return [str(output)]
    monkeypatch.setitem(sys.modules,'comfy',SimpleNamespace(run_workflow=render))
    draft = {'id':uuid4().hex, 'status':'complete', 'filename':'trained.safetensors'}
    lora_wizard.save(chapter,draft)
    task = {'character_tag':'Alice','sheet_adapter':'trained.safetensors','sheet_draft':draft['id'],
            'sheet_trigger':'identity_alice','description':'A traveler'}
    folder = tmp_path / chapter.bookdir / 'characters/minimax'
    sheets.generate(chapter,task,lambda *args:None)
    assert applied == [(['trained.safetensors'],'krea2')]*6
    assert len(set(prompts)) == 6
    assert all('to below the soles' in prompt for prompt in prompts[:3])
    assert all('to the upper chest' in prompt for prompt in prompts[3:])
    assert len({workflow['2']['inputs']['seed'] for workflow in rendered}) == 1
    assert (tmp_path / chapter.bookdir / character['minimax_reference_sheet']).is_file()
    assert (tmp_path / chapter.bookdir / character['minimax_portrait_sheet']).is_file()
    saved = lora_wizard.load(chapter,draft['id'])
    assert saved['minimax_sheet_state'] == 'complete' and saved['minimax_sheet_source'] == sheets.SHEET_SOURCE
    sheets.generate(chapter,task,lambda *args:None)
    assert len(rendered) == 6  # Resume reuses all finished renders.
    # Panels left by the older reference-image method are redrawn, not resumed.
    next(folder.rglob('source.txt')).unlink()
    sheets.generate(chapter,task,lambda *args:None)
    assert len(rendered) == 12


def test_krea2_adapter_keys_are_translated_without_changing_tensor_bytes(tmp_path):
    import struct
    from artifact_editor.characters.krea2_comfy_lora import comfy_adapter, comfy_key
    source_key = 'diffusion_model.blocks.0.attn.wq.lora_A.weight'
    assert comfy_key(source_key) == 'diffusion_model.transformer_blocks.0.attn.to_q.lora_A.weight'
    assert comfy_key('diffusion_model.txtfusion.refiner_blocks.1.mlp.down.lora_B.weight') == (
        'diffusion_model.text_fusion.refiner_blocks.1.ff.down.lora_B.weight')
    with pytest.raises(ValueError, match='Unsupported'):
        comfy_key('diffusion_model.unknown.lora_A.weight')
    header = json.dumps({source_key: {'dtype': 'U8', 'shape': [2], 'data_offsets': [0, 2]},
                         '__metadata__': {'test': 'value'}}).encode()
    (tmp_path / 'test.safetensors').write_bytes(struct.pack('<Q', len(header)) + header + b'AB')
    converted = tmp_path / comfy_adapter(tmp_path, 'test.safetensors')
    with converted.open('rb') as f:
        size = struct.unpack('<Q', f.read(8))[0]
        translated = json.loads(f.read(size))
        assert f.read() == b'AB'
    assert translated[comfy_key(source_key)]['data_offsets'] == [0, 2]
    assert translated['__metadata__'] == {'test': 'value'}
    assert tmp_path / comfy_adapter(tmp_path, 'test.safetensors') == converted


def test_sheet_requires_a_connected_nonzero_adapter():
    workflow = {'1': {'class_type': 'LoraLoaderModelOnly', 'inputs': {'lora_name': 'test', 'strength_model': 1}},
                '2': {'class_type': 'KSampler', 'inputs': {'model': ['0', 0]}}}
    with pytest.raises(ValueError, match='feed'):
        sheets.prepare_sheet_adapter(workflow, 'test', '/unused')
    workflow['1']['inputs']['strength_model'] = 0
    workflow['2']['inputs']['model'] = ['1', 0]
    with pytest.raises(ValueError, match='feed'):
        sheets.prepare_sheet_adapter(workflow, 'test', '/unused')


def test_color_check_rejects_gray_figure_on_blue_background(tmp_path):
    from PIL import ImageDraw
    image = Image.new('RGB', (100, 200), '#99bbdd')
    draw = ImageDraw.Draw(image)
    draw.rectangle((30, 15, 70, 185), fill='#777777')
    path = tmp_path / 'panel.png'
    image.save(path)
    assert not sheets.has_subject_color(path)
    draw.rectangle((35, 30, 65, 100), fill='#b77958')
    image.save(path)
    assert sheets.has_subject_color(path)


def test_color_guide_uses_vision_encoder_without_reference_latents(tmp_path, monkeypatch):
    from PIL import ImageDraw
    from artifact_editor.book import lora_wizard
    dataset = tmp_path / 'dataset'
    dataset.mkdir()
    image = Image.new('RGB', (100, 200), 'white')
    ImageDraw.Draw(image).rectangle((25, 15, 75, 185), fill='#a76544')
    image.save(dataset / 'color.png')
    monkeypatch.setattr(lora_wizard, 'directory', lambda *args: tmp_path)
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(
        COMFY_DIRS={'artifactserver': {'INPUT_DIR': str(tmp_path / 'input')}}))
    with sheets.color_guide(None, {'id': 'draft', 'images': [{'filename': 'color.png'}]}) as guide:
        assert (tmp_path / 'input' / guide).is_file()
        workflow = {'1': {'class_type': 'CLIPTextEncode', 'inputs': {'clip': ['2', 0], 'text': '{{PROMPT}}'}}}
        sheets.add_color_guide(workflow, guide)
        assert workflow['1']['class_type'] == 'TextEncodeQwenImageEditPlus'
        assert 'vae' not in workflow['1']['inputs']
        assert workflow[workflow['1']['inputs']['image1'][0]]['inputs']['image'] == guide
    assert not (tmp_path / 'input' / guide).exists()


def test_sheet_from_an_older_method_is_queued_again(tmp_path, monkeypatch):
    import task_queue
    import worker_startup
    from artifact_editor import cache
    (tmp_path / 'Writer/Book/chapter/0001').mkdir(parents=True)
    (tmp_path / 'Writer/Book/characters/minimax').mkdir(parents=True)
    (tmp_path / 'Writer/Book/characters/minimax/sheet.png').write_bytes(b'png')
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path)))
    monkeypatch.setattr(cache, 'r', SimpleNamespace(hgetall=lambda key: {}))
    monkeypatch.setattr(worker_startup, 'ensure_worker_services', lambda: None)
    queued = []
    monkeypatch.setattr(task_queue, 'enqueue_task', lambda client, queue, task, **kwargs: queued.append(task))
    draft = {'id': 'draft', 'character_tag': 'Alice', 'model': 'krea2', 'filename': 'trained.safetensors',
             'trigger': 'identity_alice', 'concept': 'A traveler', 'minimax_sheet_job_id': 'old',
             'minimax_sheet_state': 'complete', 'minimax_sheet_path': 'characters/minimax/sheet.png'}
    book = SimpleNamespace(bookdir='Writer/Book')
    sheets.queue_sheet(book, dict(draft, minimax_sheet_source=sheets.SHEET_SOURCE))
    assert queued == []
    sheets.queue_sheet(book, draft)
    assert len(queued) == 1
