"""Character-owned Krea 2 adapters and reviewable training image candidates."""
import hashlib
import json
from pathlib import Path
import re
import shutil
from uuid import uuid4

from artifact_editor.reference_images import HEADROOM


def candidate_prefix(tag):
    return 'character_training/' + hashlib.sha256(tag.encode()).hexdigest()[:24] + '/'


def keep_candidate(chapter, tag, filename):
    from artifact_editor.images.source import source_directory
    directory = source_directory(chapter) / candidate_prefix(tag)
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / (uuid4().hex + '.png')
    shutil.copyfile(filename, destination)
    return destination.relative_to(source_directory(chapter)).as_posix()


def candidates(chapter, tag):
    from artifact_editor.images.source import source_images
    return [name for name in source_images(chapter) if name.startswith(candidate_prefix(tag))]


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



def training_view_prompt(description, index):
    """Balance framing first; decouple expression, light, setting and wardrobe."""
    views = (
        'a face close-up at eye level, looking directly toward the camera',
        'a waist-up view from the left three-quarter angle, with relaxed shoulders',
        'a full-body front view, standing naturally with the entire figure visible',
        'a face close-up in left profile, with the facial outline clearly visible',
        'a half-body front view, seated upright with hands resting naturally',
        'a full-body right three-quarter view, taking a natural walking step',
        'a face close-up from the right three-quarter angle, with both eyes visible',
        'a waist-up view in right profile, turning the head slightly toward the camera',
        'a full-body left profile, standing with weight on one leg',
        'a face close-up from the left three-quarter angle, camera slightly above eye level',
        'a half-body rear three-quarter view, looking back over one shoulder',
        'a full-body rear three-quarter view, with the entire silhouette visible',
        'a face close-up in right profile, keeping the eyes and jaw sharply defined',
        'a waist-up front three-quarter view, making a small open-handed gesture',
        'a full-body left three-quarter view, seated with the entire figure visible',
    )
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
    return (
        'Depict exactly one individual, appearing exactly once in one continuous scene. '
        'Keep the same target individual from Picture 1, using it only as an identity reference. '
        'The target is described as: ' + ' '.join(description.split()) + '. '
        'Any pose or framing mentioned in that description belongs to the reference; '
        'the single camera view specified next controls this image. '

        'Preserve facial structure, age, body proportions, hair, skin or fur color, markings, '
        'species and defining physical details. Use the reference for identity rather than copying its pose or scene. '
        'Use one camera and one uninterrupted frame showing ' + views[index % len(views)] + ', with '
        + expressions[index % len(expressions)] + '. ' + HEADROOM + 'Place the character against '
        + settings[(index * 3 + index // len(views)) % len(settings)] + '. Light the scene with '
        + lighting[(index // 3 + index % 3) % len(lighting)] + '. '
        + wardrobes[index % len(wardrobes)] + ' '
        'Wardrobe changes apply only to ordinary replaceable clothing; preserve any outfit or accessory '
        'explicitly described as permanent or essential to the character. Keep clothing consistent with '
        'the character, historical period and setting; do not add clothing to an unclothed animal or creature. '
        'Keep the identity clearly readable, with natural anatomy, crisp facial detail and an unobstructed silhouette. '
        'Keep the rendering medium of the reference. Show only this one depiction of the target. '
        'The background contains no people or character depictions. '
        'Do not reproduce the reference image inside the scene. '
        'Exclude character sheets, turnarounds, split screens, panels, collages, inset portraits, '
        'extra heads or bodies, alternate views, mirror or window reflections of the target, '
        'portraits or posters of the target, text and watermarks.'
    )


def generate_training_views(chapter, tag, description, count, progress, target_size=False):
    """Keep the approved reference fixed for the entire batch; never replace it."""
    import const
    import comfy
    from .characters import get_book_character
    from .references import reference_image_file
    from artifact_editor.reference_images import character_prompt, reference_workflow
    if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 50:
        raise ValueError('Generate between 1 and 50 training views.')
    if get_book_character(chapter, tag) is None:
        raise ValueError('Unknown character.')
    reference = reference_image_file(Path(const.LIBRARY_DIR) / chapter.chapterdir, tag)
    if reference is None:
        raise ValueError('Generate and choose an identity reference first.')
    input_directory = Path(const.COMFY_DIRS['artifactserver']['INPUT_DIR'])
    input_directory.mkdir(parents=True, exist_ok=True)
    reference_name = 'character-training-' + uuid4().hex + '.png'
    copied = input_directory / reference_name
    shutil.copyfile(reference, copied)
    try:
        index = 0
        while True:
            if target_size:
                from . import lora_dataset
                character = get_book_character(chapter, tag)
                target = lora_dataset.size(character)
                filled = len(candidates(chapter, tag))
                if filled >= target:
                    break
                progress(100 * filled / target, f'Filling LoRA image {filled + 1}/{target}')
            elif index >= count:
                break
            else:
                progress(100 * index / count, f'Generating training view {index + 1}/{count}')
            workflow, environment = reference_workflow('characters', description)
            prompt = training_view_prompt(description, (filled if target_size else 0) + index)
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
                keep_candidate(chapter, tag, max(images, key=lambda path: path.stat().st_mtime_ns))
            index += 1
    finally:
        copied.unlink(missing_ok=True)
    progress(100, f'Saved {index} training views. Review and select matching images before training.')
