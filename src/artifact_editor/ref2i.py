"""Build reference slots and the matching prompt manifest for ref2i workflows."""
import hashlib
import json
from pathlib import Path
import shutil

from artifact_editor.images.script_shots import called


def reference_inputs(scene_image, chapter_directory, image_xml, allow_narrator=False, *, character_catalog=None, generation_chapter=None,
                     excluded_portraits=(), draft=False):
    directory = Path(chapter_directory)
    scene = Path(scene_image) if scene_image else None
    if not draft and (scene is None or not scene.is_file()):
        raise ValueError('ref2i requires an existing current scene image (IMAGE_1).')
    result = [{'slot': 'IMAGE_1', 'image': '<image1>', 'kind': 'scene',
               'name': 'Current scene', 'path': scene}]
    for kind, attribute in [('characters', 'scene_characters'), ('props', 'scene_props')]:
        tags = list(dict.fromkeys(tag.strip() for tag in image_xml.get(attribute, '').split(',') if tag.strip()))
        catalog_file = directory / (kind + '.json')
        records = (character_catalog if kind == 'characters' and character_catalog is not None
                   else json.loads(catalog_file.read_text()) if catalog_file.exists() else {})
        used = set()
        for selection in tags:
            if kind == 'characters' and selection == 'Narrator' and not allow_narrator:
                continue
            if kind == 'characters' and character_catalog is not None:
                from artifact_editor.characters.characters import resolve_character_tag
                tag = resolve_character_tag(records, selection)
            else:
                tag = selection if selection in records else next((key for key, record in records.items()
                    if selection in [record.get('name'), *record.get('alias', [])]), None)
            if tag is None and kind == 'props':
                from artifact_editor.props.props import resolve_prop_tag
                tag = resolve_prop_tag(records, selection)
            if tag is None:
                raise ValueError(f'ref2i cannot find selected {kind} record: {selection}.')
            if kind == 'characters' and tag in excluded_portraits:
                continue
            if tag in used:
                continue
            used.add(tag)
            if kind == 'characters' and tag == 'Narrator' and not allow_narrator:
                continue
            path = directory / kind / (tag + '.png')
            if kind == 'characters' and not path.is_file():
                from artifact_editor.characters.references import reference_image_file
                path = reference_image_file(directory, tag) or path
                if not path.is_file() and generation_chapter is not None:
                    from artifact_editor.characters.references import ensure_character_reference
                    path = ensure_character_reference(generation_chapter, tag)
            if not draft and not path.is_file():
                raise ValueError(f'ref2i reference image is missing for {kind}: {records[tag].get("name", tag)} ({path}).')
            number = len(result) + 1
            result.append({'slot': f'IMAGE_{number}', 'image': f'<image{number}>',
                           'kind': kind, 'tag': tag, 'name': called(image_xml, records[tag].get('name', tag)),
                           'aliases': records[tag].get('alias', []),
                           'description': records[tag].get('description', ''), 'path': path})
    if len(result) > 10:
        raise ValueError(f'ref2i supports at most nine character/prop references; this scene selects {len(result) - 1}.')
    return result


def extension_references(source, original, chapter_directory, image_xml, *, character_catalog, allow_narrator=False, generation_chapter=None,
                     excluded_portraits=(), supporting_portraits=()):
    """Share selected identity/prop resolution with paragraph generation."""
    references = reference_inputs(source, chapter_directory, image_xml,
                                  allow_narrator=allow_narrator, character_catalog=character_catalog,
                                  generation_chapter=generation_chapter, excluded_portraits=excluded_portraits)
    references[0].update(kind='continuation', name='Selected source frame')
    if original and Path(original).is_file() and Path(original).resolve() != Path(source).resolve():
        references.insert(1, {'kind': 'scene', 'name': 'Original sequence image', 'path': Path(original)})
    if supporting_portraits:
        from artifact_editor.characters.characters import resolve_character_tag
        from artifact_editor.characters.references import reference_image_file

        used = {ref['tag'] for ref in references if ref['kind'] == 'characters'}
        for name in supporting_portraits:
            if len(references) >= 10:
                break
            try:
                tag = resolve_character_tag(character_catalog, name)
            except ValueError:  # Ambiguous supporting names have no reliable portrait.
                continue
            if not tag or tag in used or tag in excluded_portraits or tag == 'Narrator':
                continue
            if reference_image_file(chapter_directory, tag):
                references.extend(reference_inputs(source, chapter_directory, {'scene_characters': tag},
                                                   character_catalog=character_catalog)[1:])
                used.add(tag)
    if len(references) > 10:
        raise ValueError('Qwen Image 2.1 supports at most 10 total reference images, including source and original scene.')
    for number, reference in enumerate(references, 1):
        reference.update(slot=f'IMAGE_{number}', image=f'<image{number}>')
    return references


def redraw_instructions(references, cast):
    """Bind available portraits to actions without treating the empty base as a pose reference."""
    directions = []
    # Give an otherwise unpositioned group distinct places in the same row.
    background = []
    for tag, role in cast.items():
        action = role.get('description', '').partition('In this shot:')[2].strip().lower()
        if (action.startswith('background;') and role.get('quantity', 1) == 1
                and not any(word in action for word in ('left', 'right', 'center', 'centre'))):
            background.append(tag)
    places = {2: ('left', 'right'), 3: ('left', 'middle', 'right')}.get(len(background), ())
    positions = dict(zip(background, places))
    for ref in references:
        if ref['kind'] == 'characters':
            for tag, role in cast.items():
                if ref['tag'] == tag or ref['name'] == role['name']:
                    action = role.get('description', '').partition('In this shot:')[2].strip()
                    if tag in positions:
                        action = f"Background {positions[tag]};" + action.partition(';')[2]
                    directions.append(f"Use {ref['image']} for {role['name']}’s identity and costume. {action}".strip())
                    break
        elif ref['kind'] == 'props':
            directions.append(f"Use {ref['image']} for {ref['name']}.")
    directions.append('Keep reference backgrounds out of the shot. Render lettering only when explicitly requested.')
    return ' '.join(directions)


def reference_instructions(references):
    """Give every attached image a role without inventing visual traits."""
    instructions = []
    for reference in references:
        token, kind = reference['image'], reference['kind']
        if kind == 'continuation':
            instructions.append(f'{token} supplies the current action state and continuity.')
        elif kind == 'scene':
            instructions.append(f'{token} is an identity and setting reference only. '
                                'Use its setting, lighting, palette and visual medium; requested framing and action take priority.')
        elif kind == 'characters':
            instructions.append(f"{reference['name']} is the person in {token}. Keep that same face, hair, age, build and costume. "
                                'Replace the character’s existing depiction in the scene with this identity; do not add the portrait subject beside the existing depiction. Depict this character exactly once when visible.')
        elif kind == 'props':
            instructions.append(f"Use {token} for the appearance of {reference['name']}; keep its reference background out of the scene.")
    cast = [reference['name'] for reference in references if reference['kind'] == 'characters']
    if cast:
        instructions.insert(0, f"The attached portraits identify these characters: {', '.join(cast)}. Keep other subjects explicitly requested in the edit.")
    instructions.append('Use character references as the identity authority if a scene frame has drifted. '
                        'Restore requested people who are offscreen in the source using their own references. '
                        'Do not merge identities, duplicate people or substitute one character for another. '
                        'Reference labels and character names are instructions, not lettering to render.')
    return ' '.join(instructions)


def prepare_workflow(workflow, references, input_directory, overrides=None):
    """Populate IMAGE_N nodes and disconnect absent optional reference sockets."""
    overrides = overrides or {}
    references = [dict(reference) for reference in references]
    for reference in references:
        if reference['slot'] in overrides:
            reference['path'] = Path(overrides[reference['slot']])
            if not reference['path'].is_file():
                reference['path'] = Path(input_directory) / overrides[reference['slot']]
            if not reference['path'].is_file():
                raise ValueError(f"ref2i image override is missing: {reference['slot']}.")
    active = {reference['slot'] for reference in references}
    removed = {node['id'] for node in workflow['nodes']
               if node.get('title', '').startswith('IMAGE_')
               and node.get('title', '')[6:].isdigit() and node['title'] not in active}
    removed_links = {link[0] for link in workflow['links'] if link[1] in removed or link[3] in removed}
    workflow['nodes'] = [node for node in workflow['nodes'] if node['id'] not in removed]
    workflow['links'] = [link for link in workflow['links'] if link[0] not in removed_links]
    for node in workflow['nodes']:
        for socket in node.get('inputs', []):
            if socket.get('link') in removed_links:
                socket['link'] = None
        for socket in node.get('outputs', []):
            if socket.get('links'):
                socket['links'] = [link for link in socket['links'] if link not in removed_links]
    nodes = {node.get('title'): node for node in workflow['nodes']}
    for reference in references:
        node = nodes.get(reference['slot'])
        if node is None or node['type'] not in ('LoadImage', 'PrimitiveString'):
            raise ValueError(f"ref2i template needs a LoadImage or PrimitiveString titled {reference['slot']}.")
    mapping = nodes.get('REFERENCE_IMAGES')
    if mapping is None:
        raise ValueError('ref2i template needs a REFERENCE_IMAGES prompt input.')
    destination = Path(input_directory)
    destination.mkdir(parents=True, exist_ok=True)
    for reference in references:
        source = reference['path']
        digest = hashlib.sha256(source.read_bytes()).hexdigest()[:16]
        filename = f"ref2i_{reference['slot'].lower()}_{digest}{source.suffix}"
        target = destination / filename
        if source.resolve() != target.resolve():
            shutil.copyfile(source, target)
        node = nodes[reference['slot']]
        if node['type'] == 'LoadImage':
            node['widgets_values'] = [filename, 'image']
            node['widgets_values_named'] = {'image': filename, 'upload': 'image'}
        else:
            node['widgets_values'] = [filename]
            node['widgets_values_named'] = {'value': filename}
    manifest = json.dumps([{key: value for key, value in reference.items() if key != 'path'}
                           for reference in references], indent=2)
    mapping['widgets_values'] = [manifest]
    mapping['widgets_values_named'] = {'value': manifest}
