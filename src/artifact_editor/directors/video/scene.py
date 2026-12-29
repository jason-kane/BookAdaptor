"""One look for each scene: what the room is, what everybody wears in it, and whether a still keeps to both.

The first director settles the look once, from the scene's picture and the script, and saves it on the scene. The script's
own changes of clothes stay, because an outfit is kept for each wording the script uses. The second director compares.
"""
import hashlib
import json
from pathlib import Path

from artifact_editor.images.script_shots import called

from . import script

KINDS = {'room': 'mismatch_room', 'clothes': 'mismatch_clothes', 'hair': 'mismatch_hair', 'age': 'mismatch_age'}
_TEXT = {'type': 'string', 'maxLength': 240}


def _object(**properties):
    return {'type': 'object', 'properties': properties, 'required': list(properties), 'additionalProperties': False}


LOOK_SCHEMA = _object(look={'type': 'string', 'minLength': 20, 'maxLength': 700})
FIRST_SCHEMA = _object(differences={'type': 'array', 'maxItems': 6, 'items': _object(
    about={'type': 'string', 'enum': list(KINDS)}, thing=_TEXT, in_the_still=_TEXT, should_be=_TEXT, clear={'type': 'boolean'})})
AGAIN_SCHEMA = _object(answers={'type': 'array', 'maxItems': 6, 'items': _object(
    number={'type': 'integer', 'minimum': 1, 'maximum': 6}, in_the_first_picture=_TEXT, in_the_other_pictures=_TEXT,
    judgement={'type': 'string', 'enum': ['same', 'different', 'cannot tell']})})


def _saved(scene, key):
    try:
        value = json.loads(scene.get(key) or '{}')
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _look_of(scene):
    return hashlib.sha256(f"{scene.get('src', '')} {scene.get('image_version', '')} {scene.get('description', '')}".encode()).hexdigest()[:16]


def look(scene):
    """The room in words, or '' if it isn't settled for the scene's picture as it is now."""
    saved = _saved(scene, 'set_look') if scene is not None else {}
    return saved.get('look', '') if saved.get('of') == _look_of(scene) else ''


def outfit(image, tag):
    """What somebody wears in this shot, with the colours of the scene. The script's own words if nothing is settled."""
    said, scene = image.get(f'{tag}_description', ''), image.find_previous('scene')
    return (_saved(scene, 'set_clothes').get(tag, {}).get(said) if scene is not None and said else None) or said


def known(scene):
    """Every word the settled look adds to a scene, so that it doesn't count as something the script lacks."""
    return ' '.join([look(scene), *(worn for lines in _saved(scene, 'set_clothes').values() for worn in lines.values())])


def told(image):
    """The settled look for the models that write a still's or a clip's prompt."""
    scene, parts = image.find_previous('scene'), []
    if scene is not None and (room := look(scene)):
        parts.append(f'THE ROOM is the same in every shot of this scene: {room} Show only the part of it this framing sees, '
                     'with these colours and materials, and no other cabinets, windows or appliances.')
    parts += wears(image)
    return ' '.join(parts)


def wears(image, seen=None):
    return [f"{called(image, tag.replace('_', ' '))} wears {worn.rstrip('.')}." for tag in script.cast(image)
            if tag != 'Narrator' and (worn := outfit(image, tag)) and (seen is None or tag in seen)]


# Before drawing

def settle(chapter, images, progress=None, *, ask=None, look_at=None):
    """Settle the look of every scene these pictures are in, once. A scene whose picture was replaced is looked at again."""
    scenes = {id(scene): scene for image in images if (scene := image.find_previous('scene')) is not None}
    for scene in scenes.values():
        changed = False
        if not look(scene) and (path := _picture(chapter, scene)):
            if progress:
                progress(1, f"First director · the room of Scene {scene['index']}")
            if words := (look_at or _look_at)(path, scene):
                scene['set_look'], changed = json.dumps({'of': _look_of(scene), 'look': words}, ensure_ascii=False), True
        clothes, missing = _saved(scene, 'set_clothes'), []
        for image in script.pictures_of(scene):
            for tag in script.cast(image):
                said = image.get(f'{tag}_description', '')
                if tag != 'Narrator' and said and said not in clothes.get(tag, {}) and (tag, said) not in missing:
                    missing.append((tag, said))
        if missing:
            if progress:
                progress(2, f"First director · the clothes of Scene {scene['index']}")
            for (tag, said), worn in zip(missing, _dress(missing, ask or _ask)):
                clothes.setdefault(tag, {})[said] = worn
            scene['set_clothes'], changed = json.dumps(clothes, ensure_ascii=False), True
        if changed:
            chapter.save_scene(scene)


def _picture(chapter, scene):
    import const
    from artifact_editor.chapter.scenes import ensure_scene_reference, scene_image_path

    path = scene_image_path(chapter, scene, const.LIBRARY_DIR)
    if not scene.get('src') or not path.is_file():
        image = scene.find_next('image')
        return ensure_scene_reference(chapter, image) if image is not None else None
    return path


def _look_at(path, scene):
    from artifact_editor.images.cast_quality import _json_response
    from llama_inference import chat_completion
    from .pictures import wording

    try:
        found = _json_response(chat_completion(
            None, wording('set_look') + f"\n\nPLACE: {scene.get('script_heading', '')} {scene.get('description', '')}", image_path=Path(path),
            system_prompt='Return only the requested JSON.', response_format={'type': 'json_object', 'schema': LOOK_SCHEMA},
            max_tokens=1000, thinking_budget_tokens=0, label=f"First director · the room of Scene {scene['index']}"))
    except ValueError:
        return ''
    return ' '.join(str(found.get('look', '')).split())


def _ask(prompt, schema):
    from artifact_editor import llm
    return llm.json_prompt(prompt, label='First director · clothes', max_output_tokens=1024, response_schema=schema)


def _dress(missing, ask):
    """Give every garment one colour. An answer that drops or changes a word of the script isn't used."""
    from .pictures import wording

    rows = '\n'.join(f"{number}. {tag.replace('_', ' ')}: {said}" for number, (tag, said) in enumerate(missing, 1))
    answer = ask(wording('set_clothes') + '\n\n' + rows, _object(outfits={'type': 'array', 'maxItems': len(missing), 'items': _object(
        number={'type': 'integer', 'minimum': 1, 'maximum': len(missing)}, wears={'type': 'string', 'maxLength': 400})}))
    given = {row.get('number'): row.get('wears', '') for row in (answer.get('outfits') or []) if isinstance(row, dict)} if isinstance(answer, dict) else {}
    result = []
    for number, (_, said) in enumerate(missing, 1):
        worn = ' '.join(str(given.get(number, '')).split())
        result.append(worn if script._words(said) <= script._words(worn) and len(worn) < 3 * len(said) + 40 else said)
    return result


# After drawing

def neighbours(chapter, image):
    """Up to two earlier shots of the scene that show the same people and have been looked at: the first, and the last before this."""
    scene, before = image.find_previous('scene'), []
    from artifact_editor.images.cast_quality import still_state
    for other in script.pictures_of(scene) if scene is not None else ():
        if other is image or other.get('index') == image.get('index'):
            break
        path = chapter.get_image_filename(other)
        if set(script.cast(image)) & set(script.cast(other)) and path and Path(path).is_file() and still_state(other) in ('pass', 'flag', 'kept'):
            if all(outfit(other, tag) == outfit(image, tag) for tag in set(script.cast(image)) & set(script.cast(other))):
                before.append((other, path))
    return [before[0], before[-1]] if len(before) > 1 else before


def compare(chapter, image, path):
    """Clear differences between a still and its scene that two separate looks agree on, as defects, with what was looked at."""
    import const
    from artifact_editor.chapter.scenes import scene_image_path
    from artifact_editor.images.cast_quality import _json_response
    from llama_inference import chat_completion
    from .pictures import wording

    scene = image.find_previous('scene')
    if scene is None or not look(scene) or image.get('source_image'):
        return {'defects': [], 'looks': []}
    room = scene_image_path(chapter, scene, const.LIBRARY_DIR)
    others = neighbours(chapter, image)
    references = [('the room without the people of the shot', room)] if room.is_file() else []
    references += [(f"Image {other['index']}, an earlier shot of this scene", other_path) for other, other_path in others]
    if not references:
        return {'defects': [], 'looks': []}
    data = json.dumps({'later_pictures': [name for name, _ in references], 'framing': image.get('camera', '').replace('_', ' '),
                       'shot': script.action(image), 'room': look(scene), 'clothes': wears(image)}, ensure_ascii=False)

    def ask(words, schema, label):
        return _json_response(chat_completion(
            None, words, image_path=Path(path), reference_image_paths=[reference for _, reference in references],
            system_prompt='Return only the requested JSON.', response_format={'type': 'json_object', 'schema': schema},
            max_tokens=2000, thinking_budget_tokens=0, label=f"Second director · {label} Image {image['index']}"))
    try:
        found = [row for row in ask(f"{wording('set_compare')}\n{data}", FIRST_SCHEMA, 'matching the scene of').get('differences') or []
                 if isinstance(row, dict) and row.get('about') in KINDS]
        clear = [row for row in found if row.get('clear') is True and (row['about'] == 'room' or script.cast(image))]
        if not clear:
            return {'defects': [], 'looks': [found]}
        asked = '\n'.join(f"{number}. {row['about']}: {row['thing']}" for number, row in enumerate(clear, 1))  # Not what was claimed.
        again = {row.get('number'): row for row in ask(f"{wording('set_again')}\n{data}\n\nTHINGS:\n{asked}", AGAIN_SCHEMA, 'looking again at the scene of'
                                                       ).get('answers') or [] if isinstance(row, dict)}
    except ValueError:  # No usable answer says nothing about the picture.
        return {'defects': [], 'looks': []}
    agreed = [row for number, row in enumerate(clear, 1) if again.get(number, {}).get('judgement') == 'different']
    return {'looks': [found, list(again.values())], 'references': [name for name, _ in references], 'defects': [
        {'kind': KINDS[row['about']], 'location': row['thing'], 'evidence': f"{row['thing']}: {row['in_the_still']}. In this scene: {row['should_be']}.",
         'fix': row['should_be']} for row in agreed]}


def older(contract, facts, portraits):
    """The image edit that gives people their age and face back, when an edit has lost them. A new drawing would lose the rest."""
    pictures, words = [], []
    for name, path in portraits:
        role = next((role for role in contract['characters'].values() if role['name'] == name), None)
        years = next((row['age'] for row in facts.values() if row['name'] == name and row.get('age')), '')
        if role:
            pictures.append(('characters', name, str(path)))
            words.append(f"{name}'s face, hair and age in <image1> become those of the person in <image{len(pictures) + 1}>"
                         + (f', who is {years}' if years else '') + ', with the same lines and folds in the skin. Take nothing else from that picture.')
    return {'also': pictures, 'instruction': ' '.join([*words, 'Keep everything else of <image1>: the pose, the direction of the head, the expression, the '
            'hands and what they hold, the clothes, the room, the framing, the light and the drawing style. Add nobody and nothing.'])} if words else None


def remedy(chapter, image, kinds):
    """The image edit that makes a still match its scene: what to say, and the pictures that go with it."""
    import const
    from artifact_editor.chapter.scenes import scene_image_path

    scene, words, pictures = image.find_previous('scene'), [], []
    if 'mismatch_room' in kinds and (room := scene_image_path(chapter, scene, const.LIBRARY_DIR)).is_file():
        pictures.append(('scene', 'The room of this scene', str(room)))
        words.append(f'Replace the room in <image1> with the room in <image{len(pictures) + 1}>, seen from the camera of <image1>: the same walls, cabinets, '
                     f'counters, window, sink, stove, refrigerator and floor, with their colours and materials. {look(scene)} Take only the room '
                     'from that picture, not its camera, its light or its drawing style.')
    if kinds & {'mismatch_clothes', 'mismatch_hair', 'mismatch_age'}:
        if others := neighbours(chapter, image):
            pictures.append(('scene', 'An earlier shot of this scene', str(others[0][1])))
            words.append(f'The people look exactly as in <image{len(pictures) + 1}>: the same face, age, hair and clothes.')
        words += wears(image)
    if not words:
        return None
    return {'also': pictures, 'instruction': ' '.join([
        *words, 'Keep everything else of <image1>: the same people in the same places, their poses, faces and hands, what they hold, the framing, '
        'the night or day light and the drawing style. Add nobody and nothing.'])}
