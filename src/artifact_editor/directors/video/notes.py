"""The short notes each picture has about its people, and the mistakes in them that code can see.

The notes came from the script's assistant. They may be put right here; what the script itself says happens may not.
"""
import hashlib
import re

from artifact_editor.images.script_shots import plain

from . import script

_HOLDING = r'(?:holding|carrying|gripping|clutching|wielding)'
_DROPPED = re.compile(rf'(?:^|[,;—–.]|\band\b)\s*{_HOLDING}\s+[^,;—–.()]+\(\s*(?:now |already |just )?(?:dropped|gone|put down|set down)\s*\)', re.I)
_EMPTY = re.compile(r'\b(?:holding nothing|empty[- ]handed|(?:both )?hands (?:are )?empty|nothing in (?:his|her|their) hands?)\b', re.I)
_HOLDS = re.compile(rf'\b{_HOLDING}\s+(?!nothing\b)(?:an?|the|his|her|their|one|two|both|some)\s+[^,;—–.()]+', re.I)
_CLAUSE = r'[^,;—–.]*'


def of(image):
    """Each person's note in a picture."""
    return {tag: image.get(f'{tag}_action', '') for tag in script.cast(image)}


def told(image):
    """The notes as a review reads them."""
    return [f"NOTE ON {script.person(image, tag)}: " + ', '.join(part for part in (image.get(f'{tag}_pose', ''), note) if part)
            for tag, note in of(image).items() if note or image.get(f'{tag}_pose')]


def tidy(text):
    text = re.sub(r'\s*[—–]\s*(?=[,;.]|$)|(?<=[,;.])\s*[—–]\s*', ' ', ' '.join(text.split()))
    text = re.sub(r'\s+([,;.])', r'\1', re.sub(r'([,;])(?:\s*[,;])+', r'\1', text))
    return ' '.join(text.split()).strip(' ,;—–')


def problems(image):
    """What code can see wrong in the notes: [(tag, words, what is wrong, their replacement or None if it takes a reader)]."""
    found = []
    for tag, note in of(image).items():
        dropped = _DROPPED.search(note)
        if dropped:
            found.append((tag, dropped[0].strip(' ,;—–.').removeprefix('and '), 'It says they hold something they have dropped.', ''))
        elif (empty := _EMPTY.search(note)) and (holds := _HOLDS.search(note)):
            found.append((tag, holds[0].strip(), f'It says both “{holds[0].strip()}” and “{empty[0]}”.', None))
        for name in script.absent(image, note):
            if not re.search(rf'\b{re.escape(name)}\b', script.action(script.shot_of(image) or image)):
                clause = re.search(rf'{_CLAUSE}\b{re.escape(name)}\b{_CLAUSE}', note)[0].strip()
                found.append((tag, clause, f'{name} isn’t in this picture.', None))
    return found


def strangers(image):
    """People of the scene the still prompt names although the picture, its action and its notes don't have them."""
    known = ' '.join([script.action(script.shot_of(image) or image), image.get('description', ''), *of(image).values()])
    return [name for name in script.absent(image, image.get('prompt', '')) if not re.search(rf'\b{re.escape(name)}\b', known)]


def find(image, wrong):
    """Whose note has these words."""
    return next((tag for tag, note in of(image).items() if wrong and wrong.casefold() in note.casefold()), None)


def change(image, wrong, words):
    """Replace words in a note, and have the still prompt written again from it."""
    tag = find(image, wrong)
    if tag is None:
        return False
    note = image[f'{tag}_action']
    start = note.casefold().index(wrong.casefold())
    after = tidy(note[:start] + plain(image, words) + note[start + len(wrong):])
    if after == note:
        return False
    image[f'{tag}_action'] = after
    image.attrs.pop('prompt', None)
    return True


def signature(image):
    """Changes when anything the first director looks at in a still changes."""
    parts = [script.passage(image), image.get('description', ''), image.get('prompt', ''), *told(image)]
    return hashlib.sha256('\n'.join(parts).encode()).hexdigest()[:16]
