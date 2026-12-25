"""Separate MiniMax identity sheets rendered with a completed character LoRA."""
import hashlib
import json
import os
from contextlib import contextmanager
from pathlib import Path
import shutil
from uuid import uuid4

from artifact_editor.reference_images import HEADROOM

VIEWS = (
    'a full-body front view in a relaxed neutral standing pose, head and feet entirely inside the frame',
    'a full-body back view in the same neutral standing pose and at the same camera distance',
    'a full-body strict left profile at exactly 90 degrees, with the far limbs behind the near limbs',
    'a full-body strict right profile at exactly 90 degrees, with the far limbs behind the near limbs',
    'a straight-on head-and-shoulders close-up with a neutral expression and crisp facial structure',
    'a head-and-shoulders three-quarter close-up with a small natural smile',
    'a close-up of the side of the head showing the hair shape or species-specific head markings',
    'a close-up of the upper torso showing the exact reference outfit construction or natural body markings',
)


def panel_prompt(description, view, *, guided=False):
    # The LoRA supplies identity. A color guide can inform the vision encoder
    # without adding reference latents that constrain the pose.
    color = ('Use Picture 1 as the color palette for the face, hair and clothing. '
             'Preserve its natural hues while drawing the requested new view. ' if guided else '')
    return (
        color +
        'A character design reference of one single person shown exactly once in one uninterrupted frame. '
        'The identity description is: ' + ' '.join(description.split()) + '. '
        'Ignore any framing, action or expression in that description; this panel shows ' + view + '. '
        + HEADROOM + 'Document the character design faithfully: the same face, age, proportions, hair, colors, '
        'markings, garment shapes and accessories. Keep the exact same outfit in every view. '
        'Render a full-color character illustration with natural skin hues, distinct hair color '
        'and visibly colored fabric and leather where appropriate. Use warm highlights and cool shadows. '
        'Use a plain light blue backdrop, soft even diffuse studio lighting and neutral white balance. '
        'Keep the subject centered, upright, fully readable and unobstructed, with generous clean margins. '
        'No props unless already part of the identity, no other figures, '
        'no repeated subjects, inset portraits, panels, reflections, lettering or watermarks.'
    )


# Bump when panel generation changes so sheets made the old way are redrawn
# rather than resumed.
SHEET_SOURCE = 'lora-color-guide-v3'


def has_subject_color(path):
    """Check the central figure area for meaningful color, ignoring the backdrop edges."""
    from PIL import Image
    with Image.open(path) as image:
        image = image.convert('RGB')
        resized = image.resize((96, 192))
        pixels = resized.load()
        colored = total = 0
        for y in range(20, 172):
            edges = (pixels[2, y], pixels[93, y])
            for x in range(24, 72):
                pixel = pixels[x, y]
                total += 1
                # A colored backdrop alone should not count as a colored figure.
                distance = min(max(abs(a - b) for a, b in zip(pixel, edge)) for edge in edges)
                if max(pixel) - min(pixel) >= 25 and distance >= 35:
                    colored += 1
    return colored >= total * .02


@contextmanager
def color_guide(chapter, draft):
    """Stage a colored training image for the vision encoder, without a latent pose constraint."""
    import const
    from artifact_editor.book import lora_wizard
    dataset = lora_wizard.directory(chapter, draft['id']) / 'dataset'
    choices = []
    for item in draft.get('images', []):
        filename = item.get('filename', '')
        if not filename or Path(filename).name != filename:
            continue
        path = dataset / filename
        if path.is_file() and has_subject_color(path):
            caption = item.get('caption', '').lower()
            # Prefer the usual clothing and a full view over unrelated scenery.
            score = sum(word in caption for word in ('full-body', 'coat', 'shirt', 'waistcoat', 'dress', 'apron'))
            choices.append((score, path))
    if not choices:
        yield None
        return
    source = max(choices, key=lambda item: (item[0], str(item[1])))[1]
    directory = Path(const.COMFY_DIRS['artifactserver']['INPUT_DIR'])
    directory.mkdir(parents=True, exist_ok=True)
    name = 'character-sheet-color-' + uuid4().hex + '.png'
    staged = directory / name
    try:
        # A head-and-shoulders crop supplies color without suggesting a
        # full-body pose or a multi-view composition to the vision encoder.
        from PIL import Image, ImageOps
        with Image.open(source) as image:
            image = ImageOps.exif_transpose(image).convert('RGB')
            w, h = image.size
            image.crop((w // 4, h // 20, 3 * w // 4, h // 2)).save(staged)
        yield name
    finally:
        staged.unlink(missing_ok=True)


def add_color_guide(workflow, filename):
    """Supply the palette to the vision encoder only, leaving the sampler pose free."""
    if not filename:
        return
    encoder = next((node for node in workflow.values() if node.get('class_type') == 'CLIPTextEncode'), None)
    if encoder is None:
        raise ValueError('The reference workflow has no text encoder for the color guide.')
    identity = str(max(int(key) for key in workflow if str(key).isdigit()) + 1)
    workflow[identity] = {'class_type': 'LoadImage', 'inputs': {'image': filename}}
    clip = encoder['inputs']['clip']
    prompt = encoder['inputs']['text']
    encoder.update(class_type='TextEncodeQwenImageEditPlus', inputs={
        'clip': clip, 'prompt': prompt, 'image1': [identity, 0]})


def prepare_sheet_adapter(workflow, adapter, lora_directory):
    """Require the converted adapter on the model path used by every sampler."""
    from .krea2_comfy_lora import comfy_adapter
    loaders = [(key, node) for key, node in workflow.items()
               if node.get('class_type') == 'LoraLoaderModelOnly'
               and node.get('inputs', {}).get('lora_name') == adapter]
    samplers = [node for node in workflow.values() if node.get('class_type') == 'KSampler']
    if len(loaders) != 1 or not samplers:
        raise ValueError('The reference workflow must load the selected character LoRA.')
    key, loader = loaders[0]
    if (not loader['inputs'].get('strength_model', 0) > 0
            or any(node['inputs'].get('model') != [key, 0] for node in samplers)):
        raise ValueError('The character LoRA must feed the reference sampler.')
    loader['inputs']['lora_name'] = comfy_adapter(lora_directory, adapter)


def queue_sheet(book, draft):
    """Queue after successful training; sheet failure never invalidates the adapter."""
    import const
    from artifact_editor.cache import r
    from task_queue import VIDEO_QUEUE, enqueue_task
    from worker_startup import ensure_worker_services
    if not draft.get('character_tag') or draft.get('model') != 'krea2' or not draft.get('filename'):
        raise ValueError('Complete a Krea 2 character LoRA before generating its reference sheet.')
    if (draft.get('minimax_sheet_state') == 'complete' and draft.get('minimax_sheet_path')
            and draft.get('minimax_sheet_source') == SHEET_SOURCE):
        if (Path(const.LIBRARY_DIR) / book.bookdir / draft['minimax_sheet_path']).is_file():
            return draft.get('minimax_sheet_job_id')
    previous = draft.get('minimax_sheet_job_id')
    if previous and r.hgetall(f'video_job:{previous}').get('state') in {'queued', 'running', 'preparing', 'clearing_vram'}:
        return previous
    root = Path(const.LIBRARY_DIR) / book.bookdir
    chapters = sorted(path for path in (root / 'chapter').glob('*') if path.is_dir() and path.name.isdigit())
    if not chapters:
        raise ValueError('A chapter is required to generate the character reference sheet.')
    parts = Path(book.bookdir).parts
    identity = uuid4().hex
    status = {'job_id': identity, 'state': 'queued', 'percent': 0,
              'message': 'Queued MiniMax character reference sheet',
              'job_type': 'MiniMax character reference sheet', 'action': 'character_image',
              'author': parts[0], 'title': '/'.join(parts[1:]),
              'chapter_number': int(chapters[0].name), 'language': draft.get('language', 'english'),
              'character_tag': draft['character_tag']}
    ensure_worker_services()
    enqueue_task(r, VIDEO_QUEUE, {**{key: value for key, value in status.items() if key not in ('state', 'message', 'percent')}, 'reference_sheet': True, 'sheet_adapter': draft['filename'],
                 'sheet_draft': draft['id'], 'sheet_trigger': draft['trigger'], 'description': draft['concept']},
                 submission_nonce=identity, status_key=f'video_job:{identity}', status=status)
    draft.update(minimax_sheet_job_id=identity, minimax_sheet_state='queued', minimax_sheet_error=None)
    return identity


def current_status(book, character):
    import const
    from artifact_editor.cache import r
    for path in (Path(const.LIBRARY_DIR) / book.bookdir / 'lora_training').glob('*/draft.json'):
        try:
            draft = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if draft.get('filename') != character.get('krea2_lora') or not draft.get('minimax_sheet_state'):
            continue
        state = r.hgetall(f"video_job:{draft.get('minimax_sheet_job_id', '')}")
        return state or {'state': draft['minimax_sheet_state'], 'message': draft.get('minimax_sheet_error') or ''}
    return {}


def compose_sheet(panels, destination):
    from PIL import Image, ImageOps
    if len(panels) != 8:
        raise ValueError('A MiniMax character sheet needs eight distinct panels.')
    # Fixed cells preserve the entire rendered frame rather than cropping feet,
    # hair or costume details. Gaps separate panels without text or drop shadows.
    width, height, gap = 512, 768, 12
    sheet = Image.new('RGB', (width * 4 + gap * 5, height * 2 + gap * 3), '#eeeeee')
    for index, filename in enumerate(panels):
        with Image.open(filename) as source:
            panel = ImageOps.contain(ImageOps.exif_transpose(source).convert('RGB'), (width, height))
            x = gap + (index % 4) * (width + gap) + (width - panel.width) // 2
            y = gap + (index // 4) * (height + gap) + (height - panel.height) // 2
            sheet.paste(panel, (x, y))
    destination = Path(destination)
    temporary = destination.with_suffix('.tmp.png')
    sheet.save(temporary)
    os.replace(temporary, destination)


def detail_panels(full_views, folder):
    """Enlarge known full-body views rather than trusting a model to reframe them."""
    from PIL import Image
    # Front face, left/right hair and face profiles, and front outfit details.
    # Generous head boxes include the hair and shoulders; full figures are
    # centered with margins by the four full-view prompts above.
    regions = ((0, (.25, 0, .75, .40)), (2, (.20, 0, .80, .45)),
               (3, (.20, 0, .80, .45)), (0, (.15, .20, .85, .65)))
    result = []
    for index, (source_index, bounds) in enumerate(regions, 5):
        destination = Path(folder) / f'panel-{index:02d}.png'
        with Image.open(full_views[source_index]) as source:
            box = tuple(round(value * (source.width if axis % 2 == 0 else source.height)) for axis, value in enumerate(bounds))
            source.crop(box).save(destination)
        result.append(destination)
    return result


def compose_portrait_sheet(panels, destination):
    from PIL import Image, ImageOps
    sheet = Image.new('RGB', (1584, 792), '#eeeeee')
    for index, filename in enumerate(panels):
        with Image.open(filename) as source:
            panel = ImageOps.contain(ImageOps.exif_transpose(source).convert('RGB'), (512, 768))
            sheet.paste(panel, (12 + index * 524 + (512 - panel.width) // 2, 12 + (768 - panel.height) // 2))
    temporary = Path(destination).with_suffix('.tmp.png')
    sheet.save(temporary)
    os.replace(temporary, destination)


def generate(chapter, task, progress):
    import const
    import comfy
    from .characters import get_book_character, update_book_character
    from .loras import prefix_conditioning
    from artifact_editor.loras import catalog, apply_to_workflow
    from artifact_editor.reference_images import reference_workflow
    from artifact_editor.book import lora_wizard, lora_training
    tag, adapter = task['character_tag'], task['sheet_adapter']
    character = get_book_character(chapter, tag)
    allowed = {item['filename'] for item in catalog('krea2')
               if item.get('bookdir') == str(chapter.bookdir) and item.get('character_tag') == tag}
    if character is None or adapter not in allowed:
        raise ValueError('The completed character LoRA is no longer available.')
    relative = Path('characters/minimax') / hashlib.sha256(tag.encode()).hexdigest()[:24] / hashlib.sha256(adapter.encode()).hexdigest()[:24]
    folder = Path(const.LIBRARY_DIR) / chapter.bookdir / relative
    folder.mkdir(parents=True, exist_ok=True)
    marker = folder / 'source.txt'
    if not marker.is_file() or marker.read_text().strip() != SHEET_SOURCE:
        # Panels from an older method (e.g. reference-image edits) must not be resumed.
        # The previous sheet stays visible until the new one replaces it.
        for stale in folder.glob('panel-*.png'):
            stale.unlink()
        marker.write_text(SHEET_SOURCE + '\n')
    draft = lora_wizard.load(chapter, task['sheet_draft'])
    # One seed for the views keeps the outfit consistent.
    seed = int.from_bytes(os.urandom(4), 'big')
    panels = []
    with color_guide(chapter, draft) as guide:
        for index, view in enumerate(VIEWS[:4]):
            panel = folder / f'panel-{index + 1:02d}.png'
            panels.append(panel)
            if panel.is_file():
                continue
            progress(index * 100 / 4, f'Generating MiniMax full-body view {index + 1}/4')
            workflow, environment = reference_workflow('characters', task['description'])
            environment['PROMPT'] = panel_prompt(task['description'], view, guided=bool(guide))
            for node in workflow.values():
                if node.get('class_type') == 'KSampler':
                    node['inputs']['seed'] = seed
            apply_to_workflow(workflow, [adapter], model='krea2')
            prepare_sheet_adapter(workflow, adapter, const.LORA_DIR)
            add_color_guide(workflow, guide)
            prefix_conditioning(workflow, task['sheet_trigger'] + '.')
            outputs = comfy.run_workflow(workflow, template_environment=environment)
            if not outputs:
                raise RuntimeError('No image was produced for a MiniMax reference panel. Completed panels are saved.')
            if not has_subject_color(outputs[0]):
                raise RuntimeError('MiniMax produced a grayscale panel. Completed color panels are saved; retry the sheet.')
            shutil.copyfile(outputs[0], panel)
    panels += detail_panels(panels, folder)
    destination = folder / 'sheet.png'
    compose_sheet(panels, destination)
    compose_portrait_sheet(panels[4:7], folder / 'portrait.png')
    with lora_training.locked(chapter, task['sheet_draft']):
        draft = lora_wizard.load(chapter, task['sheet_draft'])
        draft.update(minimax_sheet_state='complete', minimax_sheet_path=str(relative / 'sheet.png'),
                     minimax_sheet_source=SHEET_SOURCE)
        lora_wizard.save(chapter, draft)
    # A stale job must not replace a sheet belonging to a newer selected adapter.
    latest = get_book_character(chapter, tag)
    if latest and latest.get('krea2_lora') == adapter:
        update_book_character(chapter, tag, {'attributes': {
            'minimax_reference_sheet': str(relative / 'sheet.png'), 'minimax_reference_sheet_lora': adapter,
            'minimax_portrait_sheet': str(relative / 'portrait.png')}})
    progress(100, 'MiniMax character reference sheet saved')
