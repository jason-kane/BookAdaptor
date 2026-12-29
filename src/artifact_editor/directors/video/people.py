"""How old each person in a picture is and what is in their hands, for the model that writes its prompt and for its check.

Ages come from the character, hands only from the shot. What is known about somebody's hands is asked once and saved.
"""
import hashlib
import json
import re

from artifact_editor.images.script_shots import called

from . import script

_UNITS = 'one two three four five six seven eight nine'.split()
_TEENS = 'ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen'.split()
_TENS = 'twenty thirty forty fifty sixty seventy eighty ninety'.split()
_DECADES = ['twenties', 'thirties', 'forties', 'fifties', 'sixties', 'seventies', 'eighties', 'nineties']
_NUMBER = rf"\d{{1,3}}|(?:{'|'.join(_TENS)})(?:[- ](?:{'|'.join(_UNITS)}))?|{'|'.join(_TEENS + _UNITS)}"
_YEARS = re.compile(rf"(?<!his )(?<!her )(?<!their )\b({_NUMBER})[- ]years?[- ]old\b", re.I)
_DECADE = re.compile(rf"\bin (?:his|her|their) (early |mid[- ]|late )?({'|'.join(_DECADES)}|[2-9]0s)\b", re.I)
_VAGUE = re.compile(r'\b(elderly|middle-aged|teenaged?)\b', re.I)
_DULL = set('a an and the of in on with his her their its one two left right hand hands long short small large thin thick nothing none empty '
            'held holding holds holder object item near side is are'.split())


def number(words):
    words = words.casefold().replace('-', ' ').split()
    if words[0].isdigit():
        return int(words[0])
    if words[0] in _TENS:
        return 20 + 10 * _TENS.index(words[0]) + (_UNITS.index(words[1]) + 1 if len(words) > 1 else 0)
    return 10 + _TEENS.index(words[0]) if words[0] in _TEENS else 1 + _UNITS.index(words[0])


def age(text):
    """(words, years) for the age a description gives somebody. Years is None if it is vague, and both are if it says nothing."""
    text = text or ''
    if found := _YEARS.search(text):
        return f'{found[1].casefold()} years old', number(found[1])
    if found := _DECADE.search(text):
        decade = found[2].casefold()
        start = int(decade[0]) * 10 if decade[0].isdigit() else 20 + 10 * _DECADES.index(decade)
        return found[0].casefold(), start + {'e': 2, 'l': 8}.get((found[1] or 'm')[0].casefold(), 5)
    found = _VAGUE.search(text)
    return (found[1].casefold(), None) if found else (None, None)


def _shot(image):
    return ' '.join([script.action(image), *(image.get(f'{tag}_action', '') for tag in script.cast(image))])


def _signature(image):
    return hashlib.sha256(json.dumps([_shot(image), script.cast(image)]).encode()).hexdigest()[:16]


def words(text):
    """The words that name a thing, without its size and the hand it is in."""
    return {word.removesuffix('s') for word in re.findall(r'[a-z]+', text.casefold()) if word not in _DULL}


def hands(image):
    """What each person holds in this shot, {tag: [things]}, or None if that hasn't been asked about the shot as it is now."""
    try:
        saved = json.loads(image.get('still_hands') or '{}')
    except ValueError:
        return None
    return saved.get('hands') if saved.get('shot') == _signature(image) else None


def _schema(batch):
    tags = sorted({tag for image in batch for tag in script.cast(image)})
    return {'type': 'object', 'additionalProperties': False, 'required': ['people'], 'properties': {'people': {
        'type': 'array', 'maxItems': 1 + sum(len(script.cast(image)) for image in batch), 'items': {
            'type': 'object', 'additionalProperties': False, 'required': ['picture', 'person', 'holds'], 'properties': {
                'picture': {'type': 'string', 'enum': [image['index'] for image in batch]}, 'person': {'type': 'string', 'enum': tags},
                'holds': {'type': 'array', 'maxItems': 4, 'items': {'type': 'string', 'minLength': 1, 'maxLength': 80}}}}}}}


def ask_hands(batch, ask):
    """Ask what is held in some pictures and note it on them. A thing the shot doesn't name is left out."""
    from . import pictures

    shots = [f"PICTURE {image['index']}\nSHOT: {script.action(image)}\n" + '\n'.join(
        f"PERSON {tag} ({called(image, tag.replace('_', ' '))}): {image.get(f'{tag}_action', '')}" for tag in script.cast(image))
        for image in batch]
    answer = ask(pictures.wording('hands') + '\n\n' + '\n\n'.join(shots), _schema(batch))
    rows = answer.get('people', []) if isinstance(answer, dict) else []
    for image in batch:
        named, held = words(_shot(image)), {}
        for row in rows:
            if isinstance(row, dict) and str(row.get('picture')) == image['index'] and row.get('person') in script.cast(image):
                held[row['person']] = [thing for thing in row.get('holds') or [] if isinstance(thing, str) and words(thing) & named]
        image['still_hands'] = json.dumps({'shot': _signature(image), 'hands': held}, ensure_ascii=False)


def facts(chapter, image):
    """What is known about everybody in a picture: {tag: {name, age, years, holds, named, seen}}. ``holds`` is None if unknown."""
    from artifact_editor.characters.characters import get_book_catalog, resolve_character_tag
    from artifact_editor.images.cast_quality import _must_be_seen

    catalog, held, known = get_book_catalog(chapter), hands(image) or {}, {}
    cast = [tag for tag in script.cast(image) if tag != 'Narrator']
    for selection in cast:
        tag = resolve_character_tag(catalog, selection) or selection
        record = catalog.get(tag, {})
        name = called(image, record.get('name', tag.replace('_', ' ')))
        # A shot may show somebody at another age. Otherwise only the first sentence is surely about the person.
        for text in (image.get(f'{selection}_description', ''), re.split(r'(?<=[.!?])\s', record.get('description', ''))[0]):
            said, years = age(text)
            if said:
                break
        known[tag] = {'name': name, 'age': said, 'years': years, 'holds': held.get(selection),
                      'named': sorted(words(_shot(image))), 'seen': _must_be_seen(image, name, len(cast) == 1)}
    return known


def ages(known):
    """The ages of the people in view, in a sentence each."""
    return ' '.join(f"{row['name']} is {row['age']}." for row in known.values() if row['age'] and row['seen'])


def hands_told(row):
    if row['holds'] is None:
        return ''
    return f"{row['name']} holds only: {', '.join(row['holds'])}." if row['holds'] else f"{row['name']} holds nothing. Both hands are empty."


def told(known):
    """Everything known, for the model that writes the prompt."""
    return ' '.join(part for row in known.values() for part in (f"{row['name']} is {row['age']}." if row['age'] else '', hands_told(row)) if part)
