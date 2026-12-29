"""What the text model is asked when it writes prose, and how its answer is cleaned.

The prose follows the plan in the story. It never fills in what the person has
left open, and the model lists what it made up so that nothing invented passes
for something the person decided.
"""
import json
import re

from . import catalog, comedy, intake, script

MAX_PROSE = 60_000
MAX_EARLIER = 40_000  # Characters of earlier prose sent along; the plan covers anything older.
MAX_FOLLOWING = 1_500
MAX_INVENTED = 40
MAX_PREVIOUS = 1_500  # Characters from the end of the episode before.

SCHEMA = {
    'type': 'object', 'additionalProperties': False, 'required': ['prose', 'invented'],
    'properties': {'prose': {'type': 'string', 'minLength': 1, 'maxLength': MAX_PROSE},
                   'invented': {'type': 'array', 'maxItems': MAX_INVENTED,
                                'items': {'type': 'string', 'maxLength': 300}}},
}


def count_words(text):
    return len(text.split())


def texts(story):
    """Each drafted passage's key and its prose, or its script as plain text."""
    return {beat.key: draft.text for beat in story.beats for draft in (script.current(story, beat),) if draft}


def part_text(story, number):
    """The prose of one part so far, as it would go into the book."""
    found = texts(story)
    return '\n\n'.join(found[passage.key] for passage in catalog.of(story).in_part(number) if passage.key in found)


def target_words(story, passage):
    chosen = {beat.key: beat.target_words for beat in story.beats}
    return sum(chosen[beat.key] for beat in passage.beats)


def left_open(story):
    """What nobody has decided: empty parts, unsettled contradictions, and the person's open questions."""
    from . import store
    shape = catalog.of(story)
    found = []
    for item in story.entries:
        fixed = shape.definition(item.ref)
        if fixed and fixed.asked and fixed.part is None and store.asked_state(item) == 'missing':
            found.append(f'{fixed.label}: {fixed.question}')
        elif not fixed and shape.sections[item.section].role == 'open':
            found.append(': '.join(filter(None, (item.name, item.value))))
    for question in store.open_questions(story):
        if question.proposal:
            label = getattr(shape.definition(question.target), 'label', 'One part')
            found.append(f'{label}: the notes disagree, and one version is “{question.proposal}”')
    return found


def told_from(shape, beat):
    """Whose perspective a scene is told from. Nothing is sent where the template has no such field or it is empty."""
    if not shape.told_from or not beat.told_from:
        return {}
    return {'told_from': beat.told_from, 'told_from_decided': beat.told_from_state == 'yours'}


def _is_in(entry, beat):
    """Whether a character tells a scene, is linked to it, or is named in its plan."""
    name, first = entry.name.strip(), entry.name.split()[0] if entry.name.split() else ''
    if any(link.entry_id == entry.id for link in beat.links):
        return True
    if not name:
        return False
    if beat.told_from and (_named(beat.told_from, name) or _named(name, beat.told_from)):
        return True
    # A first name right after another capital may be somebody else's: “Uncle Tom” isn't Tom.
    return _named(beat.value, name) or first != 'The' and any(
        not before[:1].isupper() for before in re.findall(rf'(\w*)[^\w.!?]*\b{re.escape(first)}\b', beat.value))


def _named(text, name):
    return bool(re.search(rf'(?<!\w){re.escape(name)}(?!\w)', text))


def sample_lines(story, shape, beat, texts):
    """How the characters in a scene might talk, in the person's words.

    A line is marked if the prose has used it already, or if the plan saves it for another scene by quoting it there.
    """
    if not shape.lines:
        return {}
    prose = '\n\n'.join(text for key, text in texts.items() if key != beat.key)
    plans = '\n\n'.join(link.note for other in story.beats if other.key != beat.key for link in other.links if link.note)

    def describe(line):
        return {'line': line, 'used': bool(intake.find_quote(prose, line)),
                **({'reserved': True} if intake.find_quote(plans, line) else {})}
    found = [{'character': entry.name, 'lines': [describe(line.strip()) for line in entry.lines.splitlines() if line.strip()]}
             for entry in story.entries if entry.section == shape.lines and entry.lines and _is_in(entry, beat)]
    return {'sample_lines': found} if found else {}


def _write_now(story, shape, passage):
    beats = {beat.key: beat for beat in story.beats}
    return {shape.word.lower(): passage.beat.chapter,
            'parts': [{'part': beat.label, 'plan': beats[beat.key].value, 'decided': beats[beat.key].state == 'yours',
                       'purpose': beat.hint} for beat in passage.beats],
            'words': target_words(story, passage), **told_from(shape, beats[passage.key]),
            **comedy.to_write(story, shape, beats[passage.key])}


def _following(shape, passage, texts, passages):
    position = passages.index(passage)
    return next((texts[other.key] for other in passages[position + 1:position + 2] if texts.get(other.key)), '')


def _earlier(passage, texts, passages):
    """The prose before this passage, dropping the oldest once there is too much of it."""
    earlier, size = [], 0
    for other in reversed(passages[:passages.index(passage)]):
        text = texts.get(other.key, '')
        size += len(text)
        if size > MAX_EARLIER:
            earlier.insert(0, text[size - MAX_EARLIER:])
            break
        earlier.insert(0, text)
    return '\n\n'.join(text for text in earlier if text)


def request(story, passage, texts, invented):
    """Describe what this passage needs. ``texts`` maps each drafted passage's key to its prose."""
    shape = catalog.of(story)
    if shape.memory == 'summaries':
        return _from_summaries(story, shape, passage, texts, invented)
    return json.dumps({
        'title': '' if story.working_title else story.title,
        'notes': story.intake_text,
        'plan': intake.known(story),
        'left_open': left_open(story),
        'made_up_earlier': invented,
        'story_so_far': _earlier(passage, texts, shape.passages),
        'what_follows': _following(shape, passage, texts, shape.passages)[:MAX_FOLLOWING],
        'write_now': _write_now(story, shape, passage),
    }, ensure_ascii=False)


def _from_summaries(story, shape, passage, texts, invented):
    """One scene of a long story: the season's plan, what came of earlier episodes, and this episode."""
    from . import steps, store
    number = passage.beat.chapter
    here, before = shape.in_part(number), shape.in_part(number - 1)
    previous = next((texts[other.key] for other in reversed(before) if texts.get(other.key)), '')
    so_far = _earlier(passage, texts, here)
    return json.dumps({
        **steps.background(story, shape, number, scene=passage.key),
        'episode': steps.episode(story, shape, number),
        'made_up_earlier': invented,
        'previous_ending': '' if so_far else previous[-MAX_PREVIOUS:],
        'episode_so_far': so_far,
        'what_follows': _following(shape, passage, texts, here)[:MAX_FOLLOWING],
        'write_now': {**_write_now(story, shape, passage),
                      **sample_lines(story, shape, store.find_item(story, f'beat:{passage.key}'), texts)},
    }, ensure_ascii=False)


_HEADING = re.compile(r'^\s*(?:#{1,6}\s.*|[*_]{0,3}(?:chapter|episode|part|scene)\s+(?:\d+|[ivxlc]+|one|two|three)\b[^.!?]{0,80}|[-*_#~\s]+)$',
                      re.IGNORECASE)
_EMPHASIS = re.compile(r'(?<!\w)(\*{1,3}|_{1,3})(?=\S)(.+?)(?<=\S)\1(?!\w)')


def clean(text):
    """Keep only plain paragraphs: a heading or a row of stars would be read aloud."""
    text = text.replace('\r\n', '\n').replace('\r', '\n').replace('\x00', '')
    lines = [line.rstrip() for line in text.split('\n') if not line.strip() or not _HEADING.match(line)]
    text = _EMPHASIS.sub(r'\2', '\n'.join(lines))
    return re.sub(r'\n{3,}', '\n\n', text).strip()


def read(text):
    found = intake.parse_object(text)
    prose, invented = found.get('prose'), found.get('invented')
    if not isinstance(prose, str) or len(prose) > MAX_PROSE:
        raise intake.BadResult('The draft was missing or far too long.')
    if not isinstance(invented, list) or not all(isinstance(item, str) for item in invented):
        raise intake.BadResult('The list of made-up details was missing.')
    prose = clean(prose)
    if not prose:
        raise intake.BadResult('The draft was empty.')
    return prose, list(dict.fromkeys(' '.join(item.split())[:300] for item in invented if item.strip()))[:MAX_INVENTED]
