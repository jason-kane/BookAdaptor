"""Character-owned Krea 2 adapters and reviewable training image candidates."""
import hashlib
from itertools import cycle
import json
from pathlib import Path
import random
from typing import NamedTuple
import re
import shutil
from uuid import uuid4

from artifact_editor.reference_images import HEADROOM


def candidate_prefix(tag):
    return 'character_training/' + hashlib.sha256(tag.encode()).hexdigest()[:24] + '/'


def keep_candidate(chapter, tag, filename, *, saturation=1.0):
    from artifact_editor.images.source import source_directory
    directory = source_directory(chapter) / candidate_prefix(tag)
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / (uuid4().hex + '.png')
    if saturation == 1.0:
        shutil.copyfile(filename, destination)
    else:
        from PIL import Image, ImageEnhance
        with Image.open(filename) as image:
            ImageEnhance.Color(image.convert('RGB')).enhance(saturation).save(destination)
    return destination.relative_to(source_directory(chapter)).as_posix()


def candidates(chapter, tag):
    from artifact_editor.images.source import source_images
    return [name for name in source_images(chapter) if name.startswith(candidate_prefix(tag))]



def reference_candidates(chapter, tag, filenames):
    """Find training images identical to the current character reference."""
    import const
    from .references import reference_image_file
    from artifact_editor.images.source import source_image_path

    reference = reference_image_file(Path(const.LIBRARY_DIR) / chapter.chapterdir, tag)
    if reference is None:
        return set()
    digest = hashlib.sha256(reference.read_bytes()).digest()
    matches = set()
    for filename in filenames:
        try:
            path = source_image_path(chapter, filename)
            if path.stat().st_size == reference.stat().st_size and hashlib.sha256(path.read_bytes()).digest() == digest:
                matches.add(filename)
        except FileNotFoundError:
            continue
    return matches

def selection(chapter, image):
    from .characters import get_book_catalog, resolve_character_tag
    from artifact_editor.loras import catalog
    names = [name.strip() for name in str(image.get('scene_characters', '')).split(',') if name.strip()]
    if 'scene_characters' not in image.attrs:
        for field in ('prompt', 'styled_prompt'):
            names += re.findall(r'\[([^\[\]\n]+)\]', image.get(field, ''))
    if not names:
        return []
    records = get_book_catalog(chapter)
    tags = list(dict.fromkeys(tag for name in names
                             if (tag := resolve_character_tag(records, name)) is not None))
    available = {item['filename']: item for item in catalog('krea2')}
    selected = []
    for tag in tags:
        filename = records[tag].get('krea2_lora')
        if not filename:
            continue
        info = available.get(filename)
        if (info is None or info.get('bookdir') != str(chapter.bookdir)
                or info.get('character_tag') != tag):
            raise ValueError(f'{tag}: selected Krea 2 LoRA is missing or belongs to another character.')
        if not any(item['filename'] == filename for item in selected):
            selected.append({**info, 'character_tag': tag, 'character_name': records[tag].get('name', tag)})
    return selected


def template_references(chapter, image, *, strength_scale=1.0):
    """Serializable identity data for the character-reference workflow input."""
    from .characters import get_book_catalog, resolve_character_tag
    from .text_description import reference_description
    records = get_book_catalog(chapter)
    selected = {item['character_tag']: item for item in selection(chapter, image)}
    names = [name.strip() for name in str(image.get('scene_characters', '')).split(',') if name.strip()]
    if 'scene_characters' not in image.attrs:
        for field in ('prompt', 'styled_prompt'):
            names += re.findall(r'\[([^\[\]\n]+)\]', image.get(field, ''))
    tags = dict.fromkeys(tag for name in names
                         if (tag := resolve_character_tag(records, name)) is not None)
    references = []
    for tag in tags:
        character = records[tag]
        adapter = selected.get(tag)
        references.append(dict(
            character_tag=tag, name=character.get('name', tag),
            description='' if adapter else reference_description(character),
            lora=adapter['filename'] if adapter else None,
            weight=adapter['weight'] * strength_scale if adapter else 0,
            trigger_words=adapter.get('trigger_words', []) if adapter else [],
        ))
    return references


def apply_character_loras(chapter, image, workflow):
    from artifact_editor.loras import apply_to_workflow
    selected = selection(chapter, image)
    filenames = [item['filename'] for item in selected]
    strength_scale = workflow.get('extra', {}).get('bookadaptor', {}).get('character_lora_strength_scale', 1.0)
    apply_to_workflow(workflow, filenames, model='krea2', strength_scale=strength_scale)
    # Trigger-to-name clauses prevent multi-character adapters from losing their binding.
    clauses = [f"{item['character_name']} is {trigger}." for item in selected
               for trigger in item.get('trigger_words', []) if trigger]
    prefix = ' '.join(clauses)
    if prefix:
        prefix_conditioning(workflow, prefix)
    image['character_loras'] = json.dumps([{'filename': item['filename'], 'weight': item['weight'] * strength_scale,
                                            'character_tag': item['character_tag'],
                                            'training_draft': item.get('training_draft')}
                                           for item in selected])


def prefix_conditioning(workflow, prefix):
    """Insert triggers after prompt rewriting/styling, immediately before encoding."""
    if 'nodes' not in workflow:
        for encoder in list(workflow.values()):
            kind = encoder.get('class_type')
            if kind not in ('CLIPTextEncode', 'TextEncodeQwenImageEditPlus'):
                continue
            field = 'text' if kind == 'CLIPTextEncode' else 'prompt'
            value = encoder['inputs'].get(field, '')
            if isinstance(value, str):
                encoder['inputs'][field] = prefix + ' ' + value
            else:
                identity = str(max([int(key) for key in workflow if str(key).isdigit()] + [0]) + 1)
                workflow[identity] = {'class_type': 'StringConcatenate', 'inputs': {
                    'string_a': prefix, 'string_b': value, 'delimiter': ' '}}
                encoder['inputs'][field] = [identity, 0]
        return
    for graph in [workflow, *workflow.get('definitions', {}).get('subgraphs', [])]:
        nodes, links = graph.get('nodes', []), graph.get('links', [])
        for encoder in list(nodes):
            if encoder.get('type') not in ('CLIPTextEncode', 'TextEncodeQwenImageEditPlus'):
                continue
            field = 'text' if encoder['type'] == 'CLIPTextEncode' else 'prompt'
            text_input = next((item for item in encoder.get('inputs', []) if item['name'] == field), None)
            if text_input is None:
                continue
            incoming = next((link for link in links
                             if (link['id'] if isinstance(link, dict) else link[0]) == text_input.get('link')), None)
            if incoming is None:
                values = encoder.get('widgets_values', [])
                if values:
                    values[0] = prefix + ' ' + values[0]
                    encoder.setdefault('widgets_values_named', {})[field] = values[0]
                continue
            node_id = max([int(node['id']) for node in nodes] + [0]) + 1
            link_id = max([int(link['id'] if isinstance(link, dict) else link[0]) for link in links] + [0]) + 1
            target_slot = incoming['target_slot'] if isinstance(incoming, dict) else incoming[4]
            if isinstance(incoming, dict):
                incoming.update(target_id=node_id, target_slot=1)
                links.append(dict(id=link_id, origin_id=node_id, origin_slot=0,
                                  target_id=encoder['id'], target_slot=target_slot, type='STRING'))
                incoming_id = incoming['id']
            else:
                incoming[3:5] = [node_id, 1]
                links.append([link_id, node_id, 0, encoder['id'], target_slot, 'STRING'])
                incoming_id = incoming[0]
            text_input['link'] = link_id
            nodes.append({'id': node_id, 'type': 'StringConcatenate', 'pos': [0, 0], 'size': [300, 150],
                          'flags': {}, 'mode': 0, 'order': encoder.get('order', 0),
                          'inputs': [{'name': 'string_a', 'type': 'STRING', 'link': None,
                                      'widget': {'name': 'string_a'}},
                                     {'name': 'string_b', 'type': 'STRING', 'link': incoming_id,
                                      'widget': {'name': 'string_b'}},
                                     {'name': 'delimiter', 'type': 'STRING', 'link': None,
                                      'widget': {'name': 'delimiter'}}],
                          'outputs': [{'name': 'STRING', 'type': 'STRING', 'links': [link_id]}],
                          'properties': {'Node name for S&R': 'StringConcatenate'},
                          'widgets_values': [prefix, '', ' '],
                          'widgets_values_named': {'string_a': prefix, 'string_b': '', 'delimiter': ' '}})
            graph.update(last_node_id=node_id, last_link_id=link_id)
            if 'state' in graph:
                graph['state'].update(lastNodeId=node_id, lastLinkId=link_id)


def apply_reference_lora(chapter, tag, workflow):
    from bs4 import BeautifulSoup
    image = BeautifulSoup('<image/>', 'xml').image
    image['scene_characters'] = tag
    apply_character_loras(chapter, image, workflow)


# One cycle per five slots, the smallest selectable dataset size. Ask the
# model for actual hues before adjusting saturation on the training copy.
_TRAINING_PALETTES = (
    (0.0, 'pure black and white with neutral gray shading'),
    (0.3, 'lightly tinted color with a blue background and rust-red clothing accents'),
    (0.65, 'muted color with a sage green background and burgundy clothing accents'),
    (1.0, 'full natural color with a golden background and deep blue clothing accents'),
    (1.2, 'vivid color with a bright turquoise background and scarlet clothing accents'),
)


def _is_monochrome_reference(path):
    """Allow slight channel noise in RGB scans and ignore transparent pixels."""
    from PIL import Image
    try:
        with Image.open(path) as image:
            sample = image.convert('RGBA')
            sample.thumbnail((160, 160))
    except OSError:
        # Leave validation of unreadable references to the existing loader.
        return False
    visible = colored = 0
    for count, (red, green, blue, alpha) in sample.getcolors(maxcolors=sample.width * sample.height):
        if alpha:
            visible += count
            # Near-neutral ink drawings can have a warm paper cast across
            # much of the image, even with a 10–15 level channel spread.
            if max(red, green, blue) - min(red, green, blue) > 16:
                colored += count
    return visible > 0 and colored <= visible * 0.01


def character_training_reference(chapter, tag):
    """Use the character's main reference for every training batch."""
    import const
    from .references import reference_image_file
    return reference_image_file(Path(const.LIBRARY_DIR) / chapter.chapterdir, tag)


def _prepare_training_reference(source, destination):
    """Keep the chosen file intact and leave its pose and props out of Picture 1."""
    from PIL import Image
    from .portraits import portrait_crop

    try:
        image = Image.open(source)
    except OSError:
        # Let the workflow loader report unsupported input as before.
        shutil.copyfile(source, destination)
        return
    with image:
        portrait = portrait_crop(image)
        if portrait.size != image.size:
            # Hands and held objects can still enter the bottom of a headshot.
            portrait.crop((0, 0, portrait.width, max(1, round(portrait.height * 0.88)))).save(
                destination, format='PNG')
        else:
            shutil.copyfile(source, destination)


class TrainingView(NamedTuple):
    pose: str
    scene: str = ''  # A coordinated outfit, setting and lighting for unusual shots.
    gaze: str = 'toward the camera'


def training_views(character, *, rng=random):
    """Shuffle each framing independently and deal one of each per three shots."""
    close = [
        TrainingView('a face close-up at eye level with chin level and face directly forward'),
        TrainingView('a face close-up in left three-quarter view, chin lifted toward the light'),
        TrainingView('a face close-up from the right three-quarter angle, head tilted to one side'),
        TrainingView('a face close-up from slightly above, leaning forward to listen with eyebrows raised'),
        TrainingView('a face close-up looking over one shoulder, lips parted as if speaking'),
    ]
    medium = [
        TrainingView('a waist-up view, standing tall and waving with one open hand beside the shoulder'),
        TrainingView('a half-body front view, standing with arms folded loosely across the chest'),
        TrainingView('a waist-up three-quarter view, pointing diagonally upward with the whole hand in frame'),
        TrainingView('a half-body view, leaning into a strong wind with one hand raised to shield the brow',
                     'A bright raincoat billows on a windswept pier in silvery daylight.'),
        TrainingView('a waist-up front view, taking a theatrical bow with arms spread wide',
                     'A sparkling stage costume catches a warm spotlight against velvet curtains.'),
    ]
    full = [
        TrainingView('a full-body front view, walking toward the camera mid-stride with arms swinging freely'),
        TrainingView('a full-body side view, striding to the left with the rear heel lifted and face turned toward the camera'),
        TrainingView('a full-body view, balancing on one foot with arms stretched sideways on a low stone step',
                     'A colorful tracksuit stands out against a sunlit park.'),
        TrainingView('a full-body three-quarter view, dancing through a sweeping turn with one arm overhead',
                     'Flowing formal clothes flare with the spin on a dance floor in amber light.'),
    ]
    if character.get('age') in {'young', 'middle_aged', 'old'} and character.get('gender') == 'female':
        full.append(TrainingView('a full-body view of the adult wading through the surf with a high step',
                                 'The adult wears a sporty high-waisted bikini on a sunny beach in soft coastal light.'))
    else:
        full.append(TrainingView('a full-body view, bounding forward over a puddle with knees bent and arms out',
                                 'A bright outdoor outfit catches the morning light on a rain-washed street.'))
    ages = []
    # Give each pass through the 15 poses a distinct eye line. Even a
    # 50-image set can reuse a pose and expression without an identical prompt.
    for gaze in cycle(('toward the camera', 'just left of the lens',
                       'slightly above the lens', 'just right of the lens')):
        for group in (close, medium, full):
            rng.shuffle(group)
        for index in range(len(close)):
            trio = [close[index], medium[index], full[index]]
            rng.shuffle(trio)
            for view in trio:
                if not ages:
                    ages = ['reference'] * 3 + ['younger', 'older']
                yield view._replace(gaze=gaze), ages.pop(rng.randrange(len(ages)))


def _training_appearance(description, *, change_outfit):
    """Omit standalone everyday wardrobe instructions when requesting another outfit."""
    text = ' '.join(description.split()).rstrip('.')
    if not change_outfit:
        return text
    clothing = re.compile(r'^(?:she|he|they|the character) (?:usually |normally |typically )?'
                          r'(?:wears?|is wearing|is dressed in|are wearing)\b.*'
                          r'\b(?:apron|dress|shirt|coat|jacket|suit|uniform|outfit|attire|clothes|trousers|skirt)\b', re.I)
    defining = re.compile(r'\b(?:permanent|essential|signature|always|hair|braids?|beard|eyes?|'
                          r'scars?|markings?|glasses)\b', re.I)
    return ' '.join(sentence for sentence in re.split(r'(?<=[.!?])\s+', text)
                    if not clothing.match(sentence) or defining.search(sentence)).rstrip('.')


def training_view_prompt(description, index, *, palette=None, view=None, age='reference', adult=False):
    """Lead with the action and eye direction, then describe the identity."""
    if view is None:
        view, _ = next(training_views({}))
    expressions = ('a relaxed neutral expression', 'a gentle natural smile',
                   'an attentive, curious expression', 'a thoughtful serious expression',
                   'a quietly amused expression', 'a mildly surprised expression',
                   'a determined expression')
    lighting = ('soft overcast daylight with neutral colors',
                'warm indoor window light arriving from the left',
                'clear morning sunlight arriving from the right with readable shadows',
                'diffuse indoor ceiling light with a neutral white balance',
                'late-afternoon directional light with gentle fill on the face')
    settings = ('a plain pale studio backdrop', 'a quiet garden with distant greenery',
                'a simple room with a muted plaster wall', 'an open courtyard with stone paving',
                'a quiet street with softly receding buildings', 'a spare interior near a window',
                'an open field with a distant horizon')
    wardrobes = (
        'Retain the reference outfit for this view.',
        'Use an alternate everyday outfit with a simple neckline and a different muted color.',
        'Use a different practical outer layer and understated clothing appropriate to the character.',
        'Use a different simple outfit with a contrasting fabric texture and silhouette.',
    )
    appearance = 'hair, skin or fur color' if palette is None else 'hair, skin or fur details'
    color_direction = ''
    if palette is not None:
        color_direction = f'Render both the character and background in {palette}. '
        if palette != _TRAINING_PALETTES[0][1]:
            color_direction += (
                'Use Picture 1 for identity and proportions only. Paint the face, hair and eyes '
                'in lifelike colors with warm highlights and cool shadows. '
            )
    identity = _training_appearance(description, change_outfit=bool(view.scene or index % len(wardrobes)))
    appearance_text = f'Identity details from Picture 1 include the following. {identity}. ' if identity else ''
    age_direction = 'Keep the reference age.'
    if age != 'reference':
        stage = 'clearly adult' if adult else 'within the same life stage'
        change = 'fuller cheeks and softer facial lines' if age == 'younger' else 'deeper smile lines and fine wrinkles around the eyes'
        age_direction = f'Show the same individual noticeably {age} than in Picture 1, {stage}, with {change}.'
    scene = f'Replace the everyday outfit for this scene. {view.scene}' if view.scene else (
        f'Place the character against {settings[(index * 3 + index // 15) % len(settings)]}. '
        f'Light the scene with {lighting[(index // 3 + index % 3) % len(lighting)]}. '
        + wardrobes[index % len(wardrobes)]
    )
    return (
        f'{color_direction}Depict exactly one individual, appearing exactly once in one continuous scene. '
        'Keep the same target individual from Picture 1. '
        f'Both eyes are naturally open and looking {view.gaze}, with distinct irises, pupils and small catchlights. '
        f'Use one camera and one uninterrupted frame showing {view.pose}, '
        f'with {expressions[index % len(expressions)]}. {age_direction} '
        f'{scene} Keep the hands empty wherever visible. {HEADROOM}'
        f'Preserve facial structure, body proportions, {appearance}, markings and species. '
        f'{appearance_text}'
        'Use the new pose, expression, age direction and clothing specified above. '
        'Preserve anything permanent or essential to the character. '
        'Adapt the movement to the natural anatomy of the subject and do not add clothing to an unclothed animal or creature. '
        'Keep the rendering medium of the reference. Show only this one depiction of the target. '
        'Do not reproduce the reference image inside the scene. '
        'Exclude character sheets, turnarounds, split screens, collages, mirror or window reflections of the target, '
        'lettering and watermarks.'
    )


def generate_training_views(chapter, tag, description, count, progress, target_size=False):
    """Keep the approved reference fixed for the entire batch; never replace it."""
    import const
    import comfy
    from .characters import get_book_character
    from artifact_editor.reference_images import character_prompt, reference_workflow
    if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 50:
        raise ValueError('Generate between 1 and 50 training views.')
    character = get_book_character(chapter, tag)
    if character is None:
        raise ValueError('Unknown character.')
    reference = character_training_reference(chapter, tag)
    if reference is None:
        raise ValueError('Generate and choose an identity reference first.')
    input_directory = Path(const.COMFY_DIRS['artifactserver']['INPUT_DIR'])
    input_directory.mkdir(parents=True, exist_ok=True)
    reference_name = 'character-training-' + uuid4().hex + '.png'
    copied = input_directory / reference_name
    try:
        _prepare_training_reference(reference, copied)
        monochrome = _is_monochrome_reference(copied)
        views = training_views(character)
        adult = character.get('age') in {'young', 'middle_aged', 'old'}
        index = 0
        first_slot = 0
        while True:
            if target_size:
                from . import lora_dataset
                character = get_book_character(chapter, tag)
                target = lora_dataset.size(character)
                filled = len(candidates(chapter, tag))
                if filled >= target:
                    break
                if index == 0:
                    first_slot = filled
                progress(100 * filled / target, f'[{filled + 1}/{target}] Filling LoRA image')
            elif index >= count:
                break
            else:
                progress(100 * index / count, f'[{index + 1}/{count}] Generating training view')
            workflow, environment = reference_workflow('characters', description)
            # Deletions change how many images we need, not which palette comes next.
            slot = first_slot + index
            view, age = next(views)
            saturation, palette = 1.0, None
            if monochrome:
                saturation, palette = _TRAINING_PALETTES[slot % len(_TRAINING_PALETTES)]
            prompt = training_view_prompt(description, slot, palette=palette, view=view, age=age, adult=adult)
            environment['PROMPT'] = character_prompt(chapter, prompt)
            identity = str(max(int(key) for key in workflow) + 1)
            workflow[identity] = {'class_type': 'LoadImage', 'inputs': {'image': reference_name}}
            encoder = next(node for node in workflow.values() if node.get('class_type') == 'CLIPTextEncode')
            clip = encoder['inputs']['clip']
            encoder.update(class_type='TextEncodeQwenImageEditPlus', inputs={
                'clip': clip, 'prompt': '{{PROMPT}}', 'image1': [identity, 0]})
            apply_reference_lora(chapter, tag, workflow)
            comfy.run_workflow(workflow, template_environment=environment)
            output = Path(const.COMFY_DIRS['artifactserver']['OUTPUT_DIR'])
            images = list(output.glob(environment['FILENAME_PREFIX'] + '*.png'))
            if not images:
                raise RuntimeError('Character training view produced no image. Completed views are saved.')
            if not target_size or len(candidates(chapter, tag)) < lora_dataset.size(get_book_character(chapter, tag)):
                latest = max(images, key=lambda path: path.stat().st_mtime_ns)
                keep_candidate(chapter, tag, latest, saturation=saturation)
            index += 1
    finally:
        copied.unlink(missing_ok=True)
    progress(100, f'Saved {index} training views. Review and select matching images before training.')
