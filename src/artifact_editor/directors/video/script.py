"""The film script, read back from the timeline StoryBuilder put it in.

A picture that is a shot of the script has its action in ``script_see``, word for word. One that was added because a
clip can't last as long as the shot has ``script_continues``: it is the same shot from another angle. Clothes, places,
lines and sounds are read from where the script put them, so there is one copy of each.
"""
import json
import re

from artifact_editor.images.script_shots import called, is_off_screen


def is_shot(image):
    return bool(image.get('script_see'))


def continues(image):
    return bool(image.get('script_continues'))


def scripted(image):
    return is_shot(image) or continues(image)


def is_script(tree):
    return tree.find('image', script_see=True) is not None


def shot_of(image):
    """The shot of the script a picture belongs to: itself, or the one it continues."""
    if is_shot(image):
        return image
    for tag in image.find_all_previous(['image', 'scene']):
        if tag.name == 'scene':
            return None
        if is_shot(tag):
            return tag
    return None


def lines_in(image):
    """The lines and sounds during a picture, in order."""
    for tag in image.find_all_next(['image', 'scene', 'phrase', 'sound']):
        if tag.name in ('image', 'scene'):
            return
        yield tag


def person(image, tag):
    return called(image, tag).replace('_', ' ')


def cast(image):
    return [name for name in (part.strip() for part in image.get('scene_characters', '').split(',')) if name]


def heard(image):
    """What is said and heard during a picture, as the script has it."""
    lines = []
    for tag in lines_in(image):
        if tag.name == 'sound':
            if tag.get('requested_description'):
                lines.append(f"SOUND: {tag['requested_description']}")
            continue
        how = ', '.join(part for part in (tag.get('script_mode', '').replace('_', ' '), tag.get('script_delivery', '')) if part)
        lines.append(f"{person(image, str(tag.get('speaker', 'Narrator')))}{f' ({how})' if how else ''}: {tag.get_text(' ', strip=True)}")
    return lines


def passage(image):
    """One picture's part of the script."""
    if not scripted(image):
        return ''
    opening = f"SHOT: {image['script_see']}" if is_shot(image) else 'THE SAME SHOT CONTINUES.'
    return '\n'.join([opening, *heard(image)])


def _pictures(scene):
    for tag in scene.find_all_next(['image', 'scene']):
        if tag.name == 'scene':
            return
        yield tag


def pictures_of(scene):
    """The pictures of a scene that come from the script."""
    return [image for image in _pictures(scene) if scripted(image)]


def wardrobe(scene):
    """Each person's clothes in a scene, from the script's own list."""
    clothes = {}
    for image in _pictures(scene):
        for key, value in image.attrs.items() if is_shot(image) else ():
            if key.endswith('_description') and value:
                clothes.setdefault(key.removesuffix('_description'), value)
    return clothes


def _opening(scene):
    image = scene.find_next('image')
    clothes = '; '.join(f'{person(image, tag)}: {worn}' for tag, worn in wardrobe(scene).items())
    return '\n'.join([f"SCENE: {scene.get('script_heading', '')}", f"PLACE: {scene.get('description', '')}",
                      *([f'CLOTHES: {clothes}'] if clothes else [])])


def script_text(tree, until=None):
    """The whole script from its timeline, or as far as the end of one picture. Empty for any other book."""
    if not is_script(tree):
        return ''
    parts = []
    for tag in tree.find_all(['scene', 'image']):
        parts.append(_opening(tag) if tag.name == 'scene' else passage(tag))
        if tag is until:
            break
    return '\n\n'.join(part for part in parts if part)


def scene_text(image):
    """The script of the scene a picture is in."""
    scene = image.find_previous('scene')
    if scene is None:
        return ''
    return '\n\n'.join([_opening(scene), *(text for tag in _pictures(scene) if (text := passage(tag)))])


def absent(image, text):
    """People of the scene a description names although the picture doesn't have them."""
    here = {person(image, tag) for tag in cast(image)}
    return [name for name in dict.fromkeys(json.loads(image.find_previous('scene').get('script_names') or '{}').values())
            if name not in here and re.search(rf'\b{re.escape(name)}\b', text)]


def earlier(shot, most=3):
    """What the shots just before this one in its scene did, oldest first."""
    before = []
    for tag in shot.find_all_previous(['image', 'scene']):
        if tag.name == 'scene' or len(before) == most:
            break
        if is_shot(tag):
            before.append(f"- {tag['script_see']}")
    return '\n'.join(reversed(before))


def speakers(image):
    """Who is seen saying a line during a picture."""
    return list(dict.fromkeys(tag['speaker'] for tag in lines_in(image) if tag.name == 'phrase' and tag.get('script_mode')
                              and not is_off_screen(tag) and tag.get('speaker')
                              and tag['speaker'].casefold() != 'narrator'))  # The narrator has no face, even in an aside.


def action(image):
    """What a picture has to show happening."""
    return image.get('script_see') or image.get('description', '')


# Whether the script survived

_COMMON = set("""a an and are as at be been being both but by down for from had has have he her hers him his i in into is it its itself
    just me more my no nor not of off on one onto or our out over own she so some than that the their them then there they this those
    through to too two under until up upon very was we were what when where which while who whose will with you your close seen shot
    frame screen camera himself herself themselves another after before again each every like toward towards around across behind
    beside beyond inside outside along still slowly""".split())
_STILLNESS = re.compile(r'\b(?:motionless|frozen|fr(?:ee|o)zes?|unmoving|nothing moves|stopped|waits?|waiting|(?:stands?|sits?|lies|stays?|holds?|keeps?|goes|is|'
                        r'are|hangs?|perfectly|completely|dead) (?:quite |very |perfectly |completely )?(?:still|steady))\b(?! \w+ing\b)', re.I)
_FROZEN = re.compile(r'\b(?:scene|room|composition|frame|shot|interior|environment|image|picture|view|arrangement|state|everything|kitchen|hallway|bedroom)\b'
                     r'[^.;]{0,60}\b(?:unchanged|motionless|undisturbed|entirely still|completely still|perfectly still|remains? still|is still)\b(?! \w+ing\b)'
                     r'|\bno (?:visible )?(?:change|movement|motion)\b(?! of the camera)|\bnothing (?:moves|changes)\b'
                     r'|\b(?:same state|single steady view)\b', re.I)
_THINGS = {
    'clothes': 'jacket coat shirt t-shirt tee trousers pants jeans sweatpants sweats shorts dress skirt suit tie hat cap boots shoes '
               'sneakers slippers sandals socks robe apron gloves scarf sweater hoodie uniform pyjamas pajamas vest',
    'places': 'bedroom kitchen bathroom hallway garage basement attic office yard garden street store shop station restaurant '
              'forest beach cave tunnel dungeon rooftop porch driveway classroom hospital church',
    'animals': 'dog cat bird horse rat mouse snake spider wolf bear rabbit puppy kitten',
    'people': 'woman girl boy child children crowd stranger couple audience nurse officer waiter',
}
_ALIKE = ({'pants', 'trousers', 'sweatpants', 'sweats'}, {'shirt', 't-shirt', 'tee'}, {'sneakers', 'shoes'}, {'pyjamas', 'pajamas'},
          {'yard', 'garden'}, {'store', 'shop'}, {'child', 'children', 'boy', 'girl'}, {'hall', 'hallway'})


def stillness(image):
    """Whether the script itself asks for a picture where nothing moves."""
    return bool(_STILLNESS.search(action(image)))


def freezes(text):
    """The words with which a direction stops a shot from moving, or nothing."""
    found = _FROZEN.search(text)
    return found[0] if found else ''


def _stem(word):
    return re.sub(r'(?:ing|ed|es|s|e)$', '', word.casefold())[:6]


def kept(wording, text):
    """How much of an action's own wording a direction still has, from 0 to 1, and the words it lacks."""
    wanted = [word for word in dict.fromkeys(re.findall(r'[A-Za-z]+', wording)) if len(word) > 2 and word.casefold() not in _COMMON]
    there = {stem for word in re.findall(r'[A-Za-z]+', text) if len(stem := _stem(word)) > 2}
    lacking = [word for word in wanted if not any(_stem(word).startswith(stem) or stem.startswith(_stem(word)) for stem in there)]
    return (1 - len(lacking) / len(wanted) if wanted else 1), lacking


def _words(text):
    return set(re.findall(r'[a-z]+(?:-[a-z]+)?', text.casefold()))


def strays(image, text):
    """Clothes, places, animals and people a text puts in a shot whose scene doesn't have them."""
    scene = image.find_previous('scene')
    if scene is None:
        return []
    from .scene import known as settled
    known = _words(' '.join([_opening(scene), settled(scene), scene.get('script_props', ''),
                             *(action(tag) for tag in _pictures(scene) if is_shot(tag))]))  # Not what is only talked about.
    found = _words(text)
    for alike in _ALIKE:
        if known & alike:
            known |= alike
    return [word for group in _THINGS.values() for word in group.split()
            if word in found and not {word, word + 's', word.removesuffix('s')} & known]


def staged(text):
    """The part of a finished direction that says what happens, without what is said during it."""
    found = re.search(r'detailed_description:(.*?)(?:\n\w+:|\Z)', text, re.S)
    return re.sub(r'<d>.*?</d>', ' ', found[1] if found else text, flags=re.S)


def lost(image, text, least=.6):
    """Say how a movement direction fails its shot, or return nothing if it doesn't."""
    if not scripted(image):
        return ''
    seen, problems = staged(text), []
    if is_shot(image):
        share, lacking = kept(action(image), seen)
        if share < least:
            problems.append(f"It leaves out part of the action: {', '.join(lacking)}.")
    if not stillness(image) and (frozen := freezes(seen)):
        problems.append(f'It freezes the shot: “{frozen}”.')
    if odd := strays(image, seen):
        problems.append(f"This scene of the script has no {', '.join(odd)}.")
    return ' '.join(problems)
