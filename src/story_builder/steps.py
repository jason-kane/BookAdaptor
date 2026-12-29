"""Every kind of model request: what it is given, how its answer is checked, and what it changes.

``request`` returns an ``Ask`` for one job. Applying its answer keeps the rules
in ``store``: nothing the person wrote or kept is changed, and an answer about
text that has changed since is dropped.

For a long story the model is never sent all the prose. ``background`` picks the
season's plan, what came of earlier episodes, and the setups that matter now.
What a setup turns out to mean is left out until the episode that pays it off,
so prose written before then can't give it away.
"""
from dataclasses import dataclass
import json
import re

from . import books, catalog, comedy, fullness, intake, script, store, writing
from .models import JOKE_PARTS, PLOT_KINDS, PLOT_SIZES

COMPLETE, DROPPED = ('complete', ''), 'discarded'
MAX_LONG = 6_000
MAX_NEW_QUESTIONS = 10
MAX_SCENE_PLOT_BEATS = 10
MAX_PLOT_BEAT_TEXT = 300
KINDS = {'contradiction': 'Contradiction', 'early_reveal': 'Reveals too early', 'missing_setup': 'Setup missing',
         'missing_payoff': 'Payoff missing', 'open_question': 'Settles an open question'}
SCRIPT_KINDS = {'rule': 'Breaks a rule'}  # Also looked for in scripts.
PROBLEMS = {**KINDS, **SCRIPT_KINDS, **comedy.KINDS, **comedy.GAPS}  # Everything a check can report.


@dataclass(frozen=True)
class Ask:
    system: str
    prompt: str
    schema: dict
    read: object  # Turns the answer text into a result, or raises intake.BadResult.
    apply: object  # Takes the story, locked again, and the result. Returns the job's state and a message.


# What a long story is described with

def _role(shape, item):
    return shape.sections[item.section].role if item.section in shape.sections else ''


def _season(story, shape, keep=lambda item: True):
    return intake.known(story, keep=lambda item: intake.part_of(shape, item) is None and not _role(shape, item)
                        and keep(item))


def held_back(story, shape, entry, number, scene=''):
    """Whether what an entry gives away has to wait until after this part, or until later in it.

    It waits for its payoff's part, and within that part for the last scene that is linked to it, if any is.
    ``scene`` is the one being written; without it, the whole part counts.
    """
    if not entry.pays_off_in or entry.pays_off_in < number:
        return False
    if entry.pays_off_in > number:
        return True
    keys = [passage.key for passage in shape.in_part(number)]
    linked = [keys.index(beat.key) for beat in story.beats
              if beat.key in keys and any(link.entry_id == entry.id for link in beat.links)]
    return bool(scene and linked) and keys.index(scene) < max(linked)


def _slot(story, shape, number, role):
    return store.find_item(story, shape.part_ref(number, role))


def _planned(story, shape, number, roles=('title', 'purpose', 'outline')):
    found = {}
    for role in roles:
        item = _slot(story, shape, number, role)
        found[role] = {'text': item.value, 'decided': item.state == 'yours'}
    return found


def _earlier(story, shape, number):
    """Earlier episodes: what happened in those with prose, and what is planned for the rest."""
    found = []
    for before in range(1, number):
        summary, facts = (_slot(story, shape, before, role) for role in ('summary', 'facts'))
        record = {shape.word.lower(): before, 'title': _slot(story, shape, before, 'title').value}
        if summary.value:
            found.append({**record, 'happened': summary.value, 'facts': facts.value.splitlines()})
        else:
            plan = _planned(story, shape, before, ('purpose', 'outline'))
            found.append({**record, 'not_written_yet': True, **plan})
    return found


def setups(story, shape):
    return [entry for entry in story.entries
            if _role(shape, entry) == 'setup' and (entry.value or entry.name)]


_SENTENCE = re.compile(r'(?<=[.!?])(\s+)')


def _told_so_far(story, shape, number, scene=''):
    """The season's notes without what is held back, even where another note says the same thing in the same words."""
    held = [entry for entry in story.entries if held_back(story, shape, entry, number, scene)]
    secret = {store.plain(sentence) for entry in held
              for sentence in _SENTENCE.split(entry.payoff if _role(shape, entry) == 'setup' else entry.value)}
    secret = {sentence for sentence in secret if len(sentence.split()) > 3}  # Too short to be more than chance.
    rows = _season(story, shape, lambda item: item not in held)
    for row in rows:
        pieces = _SENTENCE.split(row['text'])  # Sentences, with the space after each in between.
        if any(store.plain(piece) in secret for piece in pieces[::2]):
            row['text'] = ''.join(piece + space for piece, space in zip(pieces[::2], [*pieces[1::2], ''])
                                  if store.plain(piece) not in secret).strip()
    return [row for row in rows if row['text'] or row['name']]


def _due(story, shape, number, meanings=False, scene=''):
    """What has to be planted and paid off in this episode, and what must stay a secret in it."""
    def describe(entry, meaning):
        return {'name': entry.name, 'plant': entry.value, 'decided': entry.state == 'yours',
                **({'payoff': entry.payoff} if meaning else {})}
    rows = setups(story, shape)

    def secret(row):
        if row.planted_in == number or not held_back(story, shape, row, number, scene) and row.pays_off_in:
            return False
        # The check has to recognise a secret given away before it is even planted.
        return bool(row.pays_off_in) if meanings else bool(row.planted_in) and row.planted_in < number
    return {'plant_here': [describe(row, meanings) for row in rows if row.planted_in == number],
            'pay_off_here': [describe(row, True) for row in rows
                             if row.pays_off_in == number and not held_back(story, shape, row, number, scene)],
            'not_yet': [describe(row, meanings) for row in rows if secret(row)]}


def _jokes_until(story, shape, number, meanings=False):
    return comedy.season(story, shape, comedy.LAST if meanings else (number + 1, 0))


def background(story, shape, number, meanings=False, scene=''):
    """What a request about one part is told. Only the check, with ``meanings``, hears what is still held back."""
    return {'title': '' if story.working_title else story.title,
            'season': _season(story, shape) if meanings else _told_so_far(story, shape, number, scene),
            'left_open': writing.left_open(story), 'earlier_episodes': _earlier(story, shape, number),
            **_due(story, shape, number, meanings, scene)}


def episode(story, shape, number):
    beats = {beat.key: beat for beat in story.beats}
    return {'number': number, 'minutes': shape.minutes, **_planned(story, shape, number),
            'scenes': [{'scene': position, 'plan': beats[passage.key].value,
                        'decided': beats[passage.key].state == 'yours', 'words': beats[passage.key].target_words,
                        **writing.told_from(shape, beats[passage.key]),
                        **comedy.in_scene(story, shape, beats[passage.key])}
                       for position, passage in enumerate(shape.in_part(number), 1)]}


# Reading answers

def _object(required, **properties):
    return {'type': 'object', 'additionalProperties': False, 'required': list(required), 'properties': properties}


def _text(limit=intake.MAX_VALUE):
    return {'type': 'string', 'maxLength': limit}


def _list(item, most):
    return {'type': 'array', 'maxItems': most, 'items': item}


def _strings(record, names, limit=MAX_LONG * 2):
    if not isinstance(record, dict) or not all(isinstance(record.get(name), str) and len(record[name]) <= limit
                                               for name in names):
        raise intake.BadResult('The answer was missing a field.')
    return [record[name].strip() for name in names]


def _rows(found, name, most=200):
    if not isinstance(found.get(name), list) or len(found[name]) > most:
        raise intake.BadResult(f'The answer did not have the list called {name}.')
    return found[name]


def _whole(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _numbered(rows, name, count, fields):
    """One row for each number from 1 to ``count``, or the answer is no use."""
    found = {}
    for row in rows:
        values = _strings(row, fields)
        number = _whole(row.get(name))
        if number in range(1, count + 1) and all(values):
            found.setdefault(number, (row, values))
    if len(found) != count:
        raise intake.BadResult(f'The answer left out a {name}.')
    return found


# What a planner may propose for a comedy: which part a scene has in a joke, and how.
_USE = {'part': {'type': 'string', 'enum': list(JOKE_PARTS)}, 'how': _text(store.MAX_NOTE)}


def _read_uses(record, name, /, **which):
    """The proposed uses that make sense, as (which…, part, how). ``which`` gives each other field's type."""
    found = []
    for row in _rows(record, name):
        part, how = _strings(row, ('part', 'how'))
        values = [row.get(field) for field in which]
        if part in JOKE_PARTS and all(type(value) is kind for value, kind in zip(values, which.values())):
            found.append((*values, part, how[:store.MAX_NOTE]))
    return found


# Applying a plan

def _propose(story, item, value, revisions):
    """Fill or replace a proposal. The person's own words, and anything changed meanwhile, stay as they are."""
    if value and item.state != 'yours' and revisions.get(item.ref) == item.revision:
        store.apply_result(story, item.ref, value, replace=True)
        return True
    return False


def _revisions(story):
    return {item.ref: item.revision for item in (*story.entries, *story.beats)}


# The requests

def _sort(story, shape, target, revisions):
    def apply(story, result):
        store.apply_sort(story, *result, revisions)
        return COMPLETE
    return (intake.sort_prompt(story.intake_text), intake.sort_schema(shape),
            lambda text: intake.read_sort(text, shape), apply)


def _suggest(story, shape, target, revisions):
    item = store.find_item(story, target)
    asked = next((row.prompt for row in reversed(story.questions)
                  if row.target == target and row.outcome == 'handed_over' and row.prompt), '')

    def apply(story, result):
        if is_stale(story, 'suggest', target, revisions):
            return DROPPED, 'You changed this part first, so the suggestion was dropped.'
        name, value = result
        named = getattr(shape.definition(target), 'named', False)
        store.apply_result(story, target, value, name if named else '', replace=True)
        return COMPLETE
    return intake.suggest_prompt(story, item, asked), intake.SUGGEST_SCHEMA, intake.read_suggestion, apply


def _plan_season(story, shape, target, _):
    revisions, count, funny = _revisions(story), len(shape.parts), comedy.on(story, shape)
    number = {'type': 'integer'}
    prompt = {
        'title': '' if story.working_title else story.title, 'notes': story.intake_text,
        'season': _season(story, shape), 'left_open': writing.left_open(story),
        'setups': [{'name': row.name, 'plant': row.value, 'payoff': row.payoff, 'planted_in': row.planted_in,
                    'pays_off_in': row.pays_off_in, 'decided': row.state == 'yours'} for row in setups(story, shape)],
        'episodes': [{'number': part, **_planned(story, shape, part),
                      **({'scenes': len(shape.in_part(part))} if funny else {})} for part in shape.parts],
        **comedy.season(story, shape)}
    more = {'jokes': _list(_object(
        ('name', 'setup', 'delivery', 'uses'), name=_text(200), setup=_text(), delivery=_text(),
        uses=_list(_object(('episode', 'scene', 'part', 'how'), episode=number, scene=number, **_USE), 40)), 30)}
    more = more if funny else {}
    schema = _object(
        ('episodes', 'setups', 'open_questions', *more), **more,
        episodes=_list(_object(('number', 'title', 'purpose', 'outline'), number=number, title=_text(200),
                               purpose=_text(), outline=_text()), count),
        setups=_list(_object(('name', 'plant', 'payoff', 'planted_in', 'pays_off_in'), name=_text(200), plant=_text(),
                             payoff=_text(), planted_in=number, pays_off_in=number), 30),
        open_questions=_list(_text(500), MAX_NEW_QUESTIONS))

    def read(text):
        found = intake.parse_object(text)
        episodes = _numbered(_rows(found, 'episodes'), 'number', count, ('title', 'purpose', 'outline'))
        planned = []
        for row in _rows(found, 'setups'):
            name, plant, payoff = _strings(row, ('name', 'plant', 'payoff'))
            planted, paid = _whole(row.get('planted_in')), _whole(row.get('pays_off_in'))
            if plant and payoff and planted in shape.parts and paid in shape.parts and planted < paid:
                planned.append((name[:200], plant, payoff, planted, paid))
        asked = _rows(found, 'open_questions')
        if not all(isinstance(row, str) for row in asked):
            raise intake.BadResult('The open questions were not text.')
        jokes = []
        for row in _rows(found, 'jokes') if funny else ():
            name, setup, delivery = _strings(row, ('name', 'setup', 'delivery'))
            if name and setup and delivery:
                jokes.append((name[:200], setup, delivery, _read_uses(row, 'uses', episode=int, scene=int)))
        return episodes, planned, [row.strip()[:500] for row in asked[:MAX_NEW_QUESTIONS] if row.strip()], jokes

    def apply(story, result):
        episodes, planned, asked, jokes = result
        for part, (_row, values) in episodes.items():
            for role, value in zip(('title', 'purpose', 'outline'), values):
                _propose(story, _slot(story, shape, part, role), value, revisions)
        by_role = {section.role: key for key, section in shape.sections.items() if section.role}
        if 'setup' in by_role:
            for name, plant, payoff, planted, paid in planned:
                store.add_suggested(story, by_role['setup'], name, plant, payoff=payoff, planted_in=planted,
                                    pays_off_in=paid)
        if 'open' in by_role:
            for row in asked:
                store.add_suggested(story, by_role['open'], '', row)
        keys = {place: key for key, place in comedy.places(shape).items()}
        for name, setup, delivery, uses in jokes:
            if store.add_suggested(story, by_role['joke'], name, setup, payoff=delivery):
                for episode_number, scene, part, how in uses:
                    if (episode_number, scene) in keys:
                        store.suggest_comedy(story, keys[episode_number, scene], uses=[(name, part, how)], replace=False)
        return COMPLETE
    return json.dumps(prompt, ensure_ascii=False), schema, read, apply


def _plan_part(story, shape, target, _):
    revisions, part = _revisions(story), int(target)
    passages = shape.in_part(part)
    count = len(passages)
    measure = fullness.settings(story)
    prompt = {'notes': story.intake_text, **background(story, shape, part), **_jokes_until(story, shape, part),
              'episode': episode(story, shape, part)}
    more = {'visual_gag': _text(store.MAX_NOTE),
            'jokes': _list(_object(('name', 'part', 'how'), name=_text(200), **_USE), 10)}
    more = more if comedy.on(story, shape) else {}
    if measure:
        prompt['plot_beat_minutes'] = measure['minutes']
        more['plot_beats'] = _list(_object(
            ('text', 'kind', 'size'), text=_text(MAX_PLOT_BEAT_TEXT),
            kind={'type': 'string', 'enum': list(PLOT_KINDS)}, size={'type': 'string', 'enum': list(PLOT_SIZES)}),
            MAX_SCENE_PLOT_BEATS)
    plot_before = {beat.key: _plot_snapshot(beat) for beat in story.beats if measure and beat.chapter == part}
    schema = _object(
        ('title', 'outline', 'scenes'), title=_text(200), outline=_text(),
        scenes=_list(_object(('scene', 'plan', 'minutes', *more), scene={'type': 'integer'}, plan=_text(),
                             minutes={'type': 'number'}, **more), count))

    def read(text):
        found = intake.parse_object(text)
        title, outline = _strings(found, ('title', 'outline'))
        scenes = _numbered(_rows(found, 'scenes'), 'scene', count, ('plan',))
        minutes, funny, plot = {}, {}, {}
        for number, (row, _values) in scenes.items():
            length = row.get('minutes')
            good = isinstance(length, (int, float)) and not isinstance(length, bool) and 0 < length <= 60
            minutes[number] = length if good else shape.minutes / count
            if 'visual_gag' in more:
                gag, = _strings(row, ('visual_gag',))
                funny[number] = gag[:store.MAX_NOTE], _read_uses(row, 'jokes', name=str)
            if measure:
                plot[number] = _read_plot(row)
        return title, outline, {number: values[0] for number, (_row, values) in scenes.items()}, minutes, funny, plot

    def apply(story, result):
        title, outline, plans, minutes, funny, plot = result
        if catalog.of(story).in_part(part) != passages:
            return DROPPED, 'You changed the scene list first, so the plan was dropped.'
        for role, value in (('title', title), ('outline', outline)):
            _propose(story, _slot(story, shape, part, role), value, revisions)
        beats = [store.find_item(story, f'beat:{passage.key}') for passage in shape.in_part(part)]
        same = [number for number, beat in enumerate(beats, 1) if revisions.get(beat.ref) == beat.revision]
        changed = [(number, beat) for number, beat in enumerate(beats, 1)
                   if _propose(story, beat, plans[number], revisions)]
        # Share out what the person's own scenes leave of the episode's length.
        words = shape.minutes * shape.words_per_minute - sum(
            beat.target_words for beat in beats if beat not in [row for _, row in changed])
        total = sum(minutes[number] for number, _ in changed)
        for number, beat in changed:
            beat.target_words = max(50, min(catalog.MAX_WORDS, round(words * minutes[number] / total)))
        for number in same:
            beat = beats[number - 1]
            if number in funny:
                store.suggest_comedy(story, beat.key, *funny[number])
            if (number in plot and beat.value.split() == plans[number].split()
                    and _plot_snapshot(beat) == plot_before[beat.key]):
                store.suggest_plot(story, beat.key, plot[number])
        return COMPLETE
    return json.dumps(prompt, ensure_ascii=False), schema, read, apply


def _plot_snapshot(beat):
    return tuple((row.id, row.revision, row.outline_hash) for row in beat.plot)


def _read_plot(scene):
    found, seen = [], set()
    for row in _rows(scene, 'plot_beats', MAX_SCENE_PLOT_BEATS):
        text, kind, size = _strings(row, ('text', 'kind', 'size'), MAX_PLOT_BEAT_TEXT)
        text = text.replace('\0', '').strip()
        if not text or kind not in PLOT_KINDS or size not in PLOT_SIZES:
            raise intake.BadResult('A plot beat needs an event, plot kind, and size.')
        key = store.plain(text)
        if key not in seen:
            seen.add(key)
            found.append((text, kind, size))
    return found


def part_hash(story, number):
    text = writing.part_text(story, number)
    return books.text_hash(text) if text else None


def _summary(story, shape, target, _):
    part, before = int(target), part_hash(story, int(target))
    found, texts = {beat.key: script.current(story, beat) for beat in story.beats}, writing.part_text(story, int(target))
    made_up = list(dict.fromkeys(item for passage in shape.in_part(part) if found[passage.key]
                                 for item in found[passage.key].invented))
    prompt = {'title': '' if story.working_title else story.title, 'season': _told_so_far(story, shape, part),
              'episode': {'number': part, **_planned(story, shape, part)}, 'made_up': made_up, 'prose': texts}
    if comedy.on(story, shape):
        prompt['jokes'] = [joke for scene in episode(story, shape, part)['scenes'] for joke in scene.get('jokes', ())]
    schema = _object(('summary', 'facts'), summary=_text(MAX_LONG),
                     facts=_list(_object(('fact', 'provisional'), fact=_text(400), provisional={'type': 'boolean'}), 60))

    def read(text):
        answer = intake.parse_object(text)
        summary, = _strings(answer, ('summary',))
        if not summary:
            raise intake.BadResult('The summary was empty.')
        facts = []
        for row in _rows(answer, 'facts'):
            fact, = _strings(row, ('fact',))
            if fact:  # Unless it is said to be settled, treat it as made up.
                facts.append(('' if row.get('provisional') is False else 'Provisional: ') + ' '.join(fact.split()))
        return summary, facts

    def apply(story, result):
        if part_hash(story, part) != before:
            return DROPPED, f'{shape.word} {part} changed while it was being summed up. Try again.'
        for role, value in (('summary', result[0]), ('facts', '\n'.join(result[1]))):
            item = _slot(story, shape, part, role)
            if item.state != 'yours' and value:
                store.apply_result(story, item.ref, value, replace=True)
        store.chapter(story, part).summary_text_hash = before
        return COMPLETE
    return json.dumps(prompt, ensure_ascii=False), schema, read, apply


def _check(story, shape, target, _):
    part, before, prose = int(target), part_hash(story, int(target)), writing.part_text(story, int(target))
    prompt = {**background(story, shape, part, meanings=True), **_jokes_until(story, shape, part, meanings=True),
              'episode': episode(story, shape, part), 'prose': prose}
    kinds = {**KINDS, **comedy.KINDS} if comedy.on(story, shape) else KINDS
    kinds = {**kinds, **SCRIPT_KINDS} if shape.script else kinds
    schema = _object(('problems',), problems=_list(_object(
        ('kind', 'quote', 'problem'), kind={'type': 'string', 'enum': list(kinds)}, quote=_text(600),
        problem=_text(1_000)), 30))

    def read(text):
        problems = []
        for row in _rows(intake.parse_object(text), 'problems'):
            kind, quote, problem = _strings(row, ('kind', 'quote', 'problem'))
            if kind not in kinds or not problem:
                raise intake.BadResult('A problem was not described.')
            problems.append({'kind': kind, 'quote': intake.find_quote(prose, quote) or '', 'problem': problem})
        return problems

    def apply(story, result):
        if part_hash(story, part) != before:
            return DROPPED, f'{shape.word} {part} changed while it was being checked. Try again.'
        chapter = store.chapter(story, part)
        chapter.checked_text_hash, chapter.checked_by, chapter.problems = before, 'ai', [
            *result, *({'kind': kind, 'quote': '', 'problem': text} for kind, number, text in comedy.gaps(story, shape)
                       if number == part)]
        return COMPLETE
    return json.dumps(prompt, ensure_ascii=False), schema, read, apply


_REQUESTS = {'sort_intake': _sort, 'suggest': _suggest, 'plan_season': _plan_season, 'plan_part': _plan_part,
             'summary': _summary, 'check': _check}
PROMPT = {'sort_intake': 'sort'}


def request(story, kind, target='', revisions=None):
    shape = catalog.of(story)
    prompt, schema, read, apply = _REQUESTS[kind](story, shape, target, revisions or {})
    return Ask(comedy.instructions(story, shape, PROMPT.get(kind, kind)), prompt, schema, read, apply)


def is_stale(story, kind, target, revisions):
    return kind == 'suggest' and store.find_item(story, target).revision != revisions.get(target)


def refuse(story, kind, target):
    """Say why this can't be asked for, or return an empty string."""
    shape = catalog.of(story)
    if kind == 'suggest':
        try:
            item = store.find_item(story, target)
        except store.NotFound:
            return 'There is nothing to suggest there.'
        if not shape.definition(target) or getattr(shape.definition(target), 'after_draft', False):
            return 'There is nothing to suggest there.'
        return 'You have already filled this in, so the AI won’t change it.' if item.state == 'yours' else ''
    if kind == 'sort_intake':
        return ''
    if not shape.has(kind):
        return 'This story’s template doesn’t have that step.'
    if kind == 'plan_season':
        return ''
    if target not in map(str, shape.parts):
        return f'There is no such {shape.word.lower()}.'
    if kind in ('summary', 'check') and not whole(story, int(target)):
        return f'Draft every scene in this {shape.word.lower()} first.'
    return ''


def whole(story, number):
    found = writing.texts(story)
    return all(passage.key in found for passage in catalog.of(story).in_part(number))


def name(shape, kind, target):
    """What to call a job on the page."""
    if kind == 'sort_intake':
        return 'Sort your notes'
    if kind == 'suggest':
        part = shape.definition(target)
        return f'Suggest: {part.label if part else target}'
    part = f'{shape.word.lower()} {target}'
    return {'plan_season': 'Plan the season', 'plan_part': f'Plan {part}', 'summary': f'Sum up {part}',
            'check': f'Check {part}'}[kind]
