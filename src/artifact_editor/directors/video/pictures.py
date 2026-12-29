"""What each picture shows: the script's shots, and the extra angles a shot longer than a clip needs."""
from decimal import Decimal
from pathlib import Path

from artifact_editor.images.script_shots import plain

from . import script

PROMPTS = Path(__file__).with_name('prompts')
SIZES = {'close_up': 'close', 'portrait': 'close', 'medium_shot': 'middle', 'low_angle': 'middle', 'full_body': 'wide',
         'wide_shot': 'wide', 'establishing_shot': 'wide', 'overhead': 'wide', 'high_angle': 'wide'}
ANGLES = ('medium_shot', 'wide_shot', 'low_angle', 'full_body', 'close_up', 'high_angle')
POSES = ('floating', 'flying', 'kneeling', 'leaning', 'lying_down', 'running', 'sitting', 'standing', 'swimming', 'walking')
SHORTEST = 2  # Seconds. Anything shorter reads as a flash.
STILL = '[DESCRIPTION] Framing: [CAMERA]. [CHARACTERS]'  # Never a focus on a narrator nobody sees.


def wording(name):
    return (PROMPTS / f'{name}.txt').read_text().strip()


# Placing

def _cuts(phrases, left, right, longest):
    """Cut a shot where phrases start, so that no picture outlasts a clip if the phrases allow it."""
    cuts = []
    while right - left > longest:
        later = [item for item in phrases if item[0] - left >= SHORTEST and right - item[0] >= SHORTEST]
        if not later:
            break
        fits = [item for item in later if item[0] - left <= longest]
        cuts.append(fits[-1] if fits else later[0])
        left = cuts[-1][0]
    return cuts


def _angle(before, after, turn):
    """Another way to frame the same moment, as unlike its neighbours as it can be."""
    order = [ANGLES[(turn + step) % len(ANGLES)] for step in range(len(ANGLES))]
    near = {SIZES.get(before), SIZES.get(after)}
    return (next((angle for angle in order if SIZES[angle] not in near), None)
            or next(angle for angle in order if SIZES[angle] != SIZES.get(before)))


def place(tree, *, first=0):
    """Cut the script's long shots to a second angle, and to a third if they need it. Returns the pictures added.

    New pictures are numbered from ``first`` if that is higher than the numbers in use, so that they can't pick up
    the files of pictures that were taken out.
    """
    from artifact_editor.chapter.timeline import MAX_ANIMATION_DURATION_SECONDS
    from bs4 import BeautifulSoup

    clock, pictures = Decimal(0), []  # Each picture with its start and the phrases during it.
    for tag in tree.find_all(['image', 'phrase', 'silence', 'sound']):
        if tag.name == 'image':
            pictures.append((clock, tag, []))
            continue
        if tag.name == 'phrase' and pictures:
            pictures[-1][2].append((clock, tag))
        clock += Decimal(str(tag.get('duration') or 0))
    document = BeautifulSoup('', 'xml')
    number = max([first, *(int(tag['index']) + 1 for _, tag, _ in pictures)])
    added = []
    ends = [start for start, _, _ in pictures[1:]] + [clock]
    for (start, picture, phrases), end in zip(pictures, ends):
        shot = script.shot_of(picture)
        if shot is None or not script.scripted(picture) or picture.get('source_image'):
            continue
        for _, phrase in _cuts(phrases, start, end, MAX_ANIMATION_DURATION_SECONDS):
            image = document.new_tag('image', attrs={'index': str(number), 'script_continues': shot['index']})
            phrase.insert_before(image)
            number += 1
            added.append(image)
    for turn, image in enumerate(added):
        _continue(image, turn)
    return added


def _continue(image, turn):
    """The people and clothes of the shot, and an angle of its own. What it shows is written once, by ``complete``."""
    shot, clothes = script.shot_of(image), script.wardrobe(image.find_previous('scene'))
    people = list(dict.fromkeys([*script.cast(shot), *script.speakers(image)]))
    before, after = image.find_previous('image'), image.find_next('image')
    image.attrs.update(camera=_angle(before.get('camera'), after.get('camera') if after is not None else None, turn),
                       scene_characters=','.join(people),
                       **{f'{tag}_description': clothes[tag] for tag in people if clothes.get(tag)})


# Describing

def complete(chapter, image, *, again=False, fix='', generate=None):
    """Finish what a picture shows, from the script. A shot of the script keeps the script's own words."""
    if image.get('source_image'):  # Somebody chose this picture. It shows what it shows.
        return
    if not script.scripted(image) and not image.get('description', '').strip() and (shot := script.shot_of(image)):
        image['script_continues'] = shot['index']  # Added by hand and left empty, so it is another angle on the shot.
        _continue(image, int(image['index']))
    from artifact_editor.images.images import generate_metadata_style
    if 'style' not in image.attrs:
        generate_metadata_style(image)
    people = script.cast(image)
    before = image.get('description', '')
    if script.is_shot(image):
        image['description'] = image.get('description') or image['script_see']
    elif script.continues(image) and (again or not before.strip()):
        _describe(image, people, fix, generate)
    if image.get('description') is None:
        return
    image['focus_character'] = next((tag for tag in script.speakers(image) if tag in people), people[0] if people else '')
    for tag in people:
        for detail in ('pose', 'action', 'location'):
            image.attrs.setdefault(f'{tag}_{detail}', '')
    if image.get('meta_prompt') != STILL or image['description'] != before:
        image['meta_prompt'] = STILL
        image.attrs.pop('prompt', None)  # Written again from what the picture shows now.


def _schema(names):
    person = {'type': 'object', 'additionalProperties': False, 'required': ['name', 'pose', 'doing'], 'properties': {
        'name': {'type': 'string', 'enum': names}, 'pose': {'type': 'string', 'enum': list(POSES)},
        'doing': {'type': 'string', 'maxLength': 200}}}
    return {'type': 'object', 'additionalProperties': False, 'required': ['description', 'people'], 'properties': {
        'description': {'type': 'string', 'minLength': 1, 'maxLength': 600},
        'people': {'type': 'array', 'maxItems': len(names), 'items': person if names else {'type': 'object'}}}}


def _ask(prompt, schema):
    from artifact_editor import llm
    return llm.json_prompt(prompt, label='Continuing the script’s shot', max_output_tokens=1024, response_schema=schema)


def _describe(image, people, fix, generate):
    shot, following = script.shot_of(image), image.find_next('image')
    names = {script.person(image, tag): tag for tag in people}
    framing = image.get('camera', 'medium_shot').replace('_', ' ')
    who = (f'The people in the picture are exactly: {", ".join(names)}. List each of them once.' if names else
           'Nobody is in the picture. Leave people empty.')
    asked = plain(image, '\n\n'.join(part for part in (
        wording('added_picture').replace('{framing}', framing).replace('{who}', who),
        f'THE SCENE:\n{script.scene_text(image)}',
        f'THE SHOT BEING CONTINUED:\n{script.passage(shot)}',
        'HEARD DURING THIS PART:\n' + '\n'.join(script.heard(image)),
        f'NEXT SHOT, not to be shown yet:\n{script.passage(following)}' if following is not None and script.is_shot(following) else '',
        f'A review found this wrong with the last description:\n{fix}' if fix else '') if part))
    request = asked
    for _ in range(2):
        found = (generate or _ask)(request, _schema(list(names)))
        seen = plain(image, ' '.join(str(found.get('description', '')).split()))
        doing = {row['name']: row for row in found.get('people', []) if isinstance(row, dict) and row.get('name') in names}
        odd = script.strays(image, ' '.join([seen, *(row.get('doing', '') for row in doing.values())])) + script.absent(image, seen)
        if seen and not odd:
            break
        request = f'{asked}\n\nYour last answer ' + (f'had {", ".join(odd)}, which this picture doesn’t have.' if odd else 'was empty.') + ' Answer again.'
    else:  # The script itself is always right.
        seen, doing = f'A {framing} of the same moment, from another side: {shot["script_see"]}', {}
    image['description'] = seen
    for name, tag in names.items():
        row = doing.get(name, {})
        image[f'{tag}_pose'] = row.get('pose') or shot.get(f'{tag}_pose', '')
        image[f'{tag}_action'] = plain(image, row.get('doing', ''))


# What the picture models are told

def notes(image):
    """The script's authority over a picture, in place of rules for illustrating a book."""
    shot = script.shot_of(image) if script.scripted(image) else None
    if shot is None:
        return {}
    before = []
    for tag in image.find_all_previous(['image', 'scene']):
        if tag.name == 'scene' or len(before) == 3:
            break
        before.append(script.passage(tag))
    return {
        'visual_constraints': plain(image, '\n'.join(part for part in (
            wording('still_shot' if script.is_shot(image) else 'still_added'),
            f'Action of the shot: {shot["script_see"]}',
            'Just before, for continuity only:\n' + '\n'.join(reversed(before)) if before else '') if part)),
        'interpretation_priority': wording('still_priority'),
    }
