"""What the text model is asked, and how its answers are checked.

The person's text is data: it travels as a JSON string and the instructions say
so. The model's word is never taken for whose idea something was. It must quote
the person, and only a quote found in the intake counts as theirs.
"""
import json
import re
import unicodedata

from . import catalog

MAX_VALUE = 2_000
MAX_QUOTE = 1_500
MAX_ITEMS = 60

_TEXT = {'type': 'string', 'maxLength': MAX_VALUE}
_QUOTE = {'type': 'string', 'maxLength': MAX_QUOTE}


def new_targets(shape):
    """Where the notes can add something that has no slot of its own."""
    return [f'new:{key}' for key in shape.free]


def sort_schema(shape):
    fixed = [*shape.sortable()]
    return {
        'type': 'object', 'additionalProperties': False, 'required': ['items', 'contradictions'],
        'properties': {
            'items': {'type': 'array', 'maxItems': MAX_ITEMS + 3 * len(shape.parts) * shape.repeats, 'items': {
                'type': 'object', 'additionalProperties': False, 'required': ['target', 'name', 'value', 'quote'],
                'properties': {'target': {'type': 'string', 'enum': [*fixed, *new_targets(shape)]},
                               'name': {'type': 'string', 'maxLength': 200}, 'value': _TEXT, 'quote': _QUOTE}}},
            'contradictions': {'type': 'array', 'maxItems': 10, 'items': {
                'type': 'object', 'additionalProperties': False,
                'required': ['target', 'first_quote', 'second_quote'],
                'properties': {'target': {'type': 'string', 'enum': fixed},
                               'first_quote': _QUOTE, 'second_quote': _QUOTE}}},
        },
    }


SUGGEST_SCHEMA = {
    'type': 'object', 'additionalProperties': False, 'required': ['name', 'value'],
    'properties': {'name': {'type': 'string', 'maxLength': 200}, 'value': {**_TEXT, 'minLength': 1}},
}


class BadResult(ValueError):
    pass


def sort_prompt(intake):
    return json.dumps({'notes': intake}, ensure_ascii=False)


def label(shape, item):
    fixed = shape.definition(item.ref)
    return fixed.label if fixed else shape.sections[item.section].label


def part_of(shape, item):
    """The number of the part an item belongs to, or None if it belongs to the whole story."""
    fixed = shape.definition(item.ref)
    return getattr(fixed, 'chapter', None) or getattr(fixed, 'part', None)


def known(story, but=None, keep=lambda item: True):
    """Everything filled in so far, saying which parts the person has decided."""
    shape = catalog.of(story)
    return [{'part': label(shape, item), 'name': getattr(item, 'name', ''), 'text': item.value,
             'decided': item.state == 'yours'}
            for item in (*story.entries, *story.beats)
            if item is not but and (item.value or getattr(item, 'name', '')) and keep(item)]


def suggest_prompt(story, item, question):
    """Describe the story so far, marking which parts are only suggestions."""
    shape = catalog.of(story)
    fixed, part = shape.definition(item.ref), part_of(shape, item)

    def keep(other):
        # A season has too many scenes to send them all. Another episode is described by its outline.
        return shape.memory == 'full' or not other.ref.startswith('beat:') or part_of(shape, other) == part
    return json.dumps({'title': '' if story.working_title else story.title, 'notes': story.intake_text,
                       'story_so_far': known(story, but=item, keep=keep),
                       'fill_in': {'part': fixed.label, 'question': question or fixed.question, 'hint': fixed.hint}},
                      ensure_ascii=False)


# Finding the person's words

_SAME = str.maketrans({'‘': "'", '’': "'", '“': '"', '”': '"', '–': '-', '—': '-', ' ': ' '})


def _pattern(quote):
    words = unicodedata.normalize('NFC', quote).translate(_SAME).split()
    pieces = []
    for word in words:
        piece = ''
        for character in word:
            piece += {"'": "['‘’]", '"': '["“”]', '-': '[-–—]'}.get(character, re.escape(character))
        pieces.append(piece)
    return r'\s+'.join(pieces)


def find_quote(intake, quote):
    """Return the passage exactly as the person wrote it, or None if they didn't.

    Case, spacing, and curly punctuation may differ. The match must begin and
    end on whole words, so "art" is not found in "heart".
    """
    quote = (quote or '').strip().strip('"“”').strip()
    if not re.search(r'\w', quote):
        return None
    found = re.search(rf'(?<!\w){_pattern(quote)}(?!\w)', intake, re.IGNORECASE)
    return found.group(0) if found else None


# Checking results

def parse_object(text):
    try:
        found = json.loads(text)
    except (TypeError, ValueError) as error:
        raise BadResult('The answer was not valid JSON.') from error
    if not isinstance(found, dict):
        raise BadResult('The answer was not a JSON object.')
    return found


def _strings(record, names):
    if not isinstance(record, dict) or not all(isinstance(record.get(name), str) for name in names):
        raise BadResult('The answer was missing a field.')
    return [record[name].strip() for name in names]


def read_sort(text, shape):
    """Validate a sorting result whether or not the server enforced the schema."""
    found = parse_object(text)
    items, conflicts = found.get('items'), found.get('contradictions')
    if not isinstance(items, list) or not isinstance(conflicts, list) or len(items) > 200 or len(conflicts) > 50:
        raise BadResult('The answer did not have the expected lists.')
    fixed = set(shape.sortable())
    targets = fixed | set(new_targets(shape))
    sorted_items = []
    for record in items:
        target, name, value, quote = _strings(record, ('target', 'name', 'value', 'quote'))
        if target not in targets or len(value) > MAX_VALUE * 2 or len(name) > 200:
            raise BadResult('The answer named an unknown part of the story.')
        sorted_items.append((target, name, value, quote))
    pairs = []
    for record in conflicts:
        target, first, second = _strings(record, ('target', 'first_quote', 'second_quote'))
        if target not in fixed:
            raise BadResult('The answer named an unknown part of the story.')
        pairs.append((target, first, second))
    return sorted_items, pairs


def read_suggestion(text):
    name, value = _strings(parse_object(text), ('name', 'value'))
    if not value or len(value) > MAX_VALUE * 2 or len(name) > 200:
        raise BadResult('The answer was empty or too long.')
    return name, value
