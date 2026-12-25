"""Running jokes: where each one is set up, delivered, and brought back, and what a request is told about them.

A joke is an entry like any other, in the section whose role is "joke". Its link to a scene says which part of
the joke that scene has. All of this is off until the person says how the comedy works or lists a joke, so any
other story is asked for, checked, and shown exactly as it would be without it.
"""
from dataclasses import dataclass

from . import catalog

PARTS = {'setup': 'Set up', 'whole': 'Set up and delivered', 'delivery': 'Delivered', 'callback': 'Comes back'}
_SETS_UP, _DELIVERS = ('setup', 'whole'), ('delivery', 'whole')
KINDS = {'joke_missing': 'Joke or visual gag missing', 'joke_explained': 'Gives a joke away',
         'joke_repeated': 'Callback only repeats', 'joke_rule': 'Running rule not kept'}  # What the check looks for in the prose.
GAPS = {'no_joke': 'Scene without a joke', 'joke_unset': 'No setup before this', 'joke_unpaid': 'Setup never delivered',
        'joke_once': 'Never comes back'}  # What is worked out from the plan.


@dataclass(frozen=True)
class Use:
    joke: object
    key: str  # The scene.
    place: tuple  # (episode, scene)
    part: str
    how: str
    state: str


def listed(story, shape):
    return [entry for entry in story.entries if entry.section == shape.joke_section] if shape.comedy else []


def on(story, shape):
    return bool(shape.comedy) and (bool(listed(story, shape)) or any(
        entry.ref == shape.comedy and entry.value for entry in story.entries))


def places(shape):
    return {passage.key: (number, scene) for number in shape.parts
            for scene, passage in enumerate(shape.in_part(number), 1)}


def uses(story, shape):
    """Every scene of every joke, in story order."""
    jokes, where = {entry.id: entry for entry in listed(story, shape)}, places(shape)
    return sorted((Use(jokes[link.entry_id], beat.key, where[beat.key], link.part, link.note, link.state)
                   for beat in story.beats for link in beat.links if link.part and link.entry_id in jokes),
                  key=lambda use: (use.place, use.joke.position))


def instructions(story, shape, name):
    """The template's instructions for one request, with its extra ones for a comedy if this is one."""
    extra = f'{name}_comedy'
    text = catalog.prompt(story.template, name, shape)
    if shape.script and f'{name}_script' in catalog.load(story.template).prompts:
        text += '\n\n' + catalog.prompt(story.template, f'{name}_script', shape)
    if on(story, shape) and extra in catalog.load(story.template).prompts:
        text += '\n\n' + catalog.prompt(story.template, extra, shape)
    return text


# What a request is told

def _record(use):
    return {'episode': use.place[0], 'scene': use.place[1], 'part': use.part, 'how': use.how}


def _joke(joke, found, until, here=''):
    """One joke as far as ``until``. How it is delivered stays out of anything written before it is."""
    known = [use for use in found if use.joke is joke and use.place <= until]
    placed = any(use.joke is joke and use.part in _DELIVERS for use in found)
    told = any(use.part in _DELIVERS for use in known) or not placed and here != 'setup'
    return known, {'name': joke.name, 'rule' if joke.always else 'setup': joke.value, 'decided': joke.state == 'yours',
                   **({'delivery': joke.payoff} if told and joke.payoff else {})}


LAST = (float('inf'), 0)


def season(story, shape, until=LAST):
    """The running jokes for planning and checking, or nothing."""
    if not on(story, shape):
        return {}
    found, rows = uses(story, shape), []
    for joke in listed(story, shape):
        known, row = _joke(joke, found, until)
        rows.append({**row, 'uses': [_record(use) for use in known]})
    return {'jokes': rows}


def in_scene(story, shape, beat):
    """The part each joke has in a scene, and the scene's visual gag, for describing an episode."""
    if not on(story, shape):
        return {}
    jokes = [{'name': use.joke.name, 'part': use.part, 'how': use.how}
             for use in uses(story, shape) if use.key == beat.key]
    return {**({'jokes': jokes} if jokes else {}), **({'visual_gag': beat.gag} if beat.gag else {})}


def to_write(story, shape, beat):
    """What the writer of one scene is told: its jokes, what each has done already, and the visual gag."""
    if not on(story, shape):
        return {}
    found, rows = uses(story, shape), []
    for use in found:
        if use.key == beat.key:
            known, row = _joke(use.joke, found, use.place, use.part)
            rows.append({**row, 'part': use.part, 'how': use.how,
                         'used_before': [_record(other) for other in known if other.key != beat.key]})
    rules = [{'name': joke.name, 'rule': joke.value, 'decided': joke.state == 'yours'}
             for joke in listed(story, shape) if joke.always and joke.value]
    return {**({'every_time': rules} if rules else {}), **({'jokes': rows} if rows else {}),
            **({'visual_gag': beat.gag} if beat.gag else {})}


# What is missing from the plan

def gaps(story, shape):
    """What the plan still lacks, as (kind, episode, sentence)."""
    if not listed(story, shape):
        return []
    found, missing = uses(story, shape), []
    served = {use.key for use in found}
    for key, (number, scene) in places(shape).items():
        if key not in served:
            missing.append(('no_joke', number, f'{shape.word} {number}, scene {scene} has no part in any joke.'))
    for joke in listed(story, shape):
        ready = delivered = back = False
        rows = [use for use in found if use.joke is joke]
        name = f'“{joke.name or joke.value[:60]}”'
        for use in rows:
            where = f'{shape.word.lower()} {use.place[0]}, scene {use.place[1]}'
            if use.part in _SETS_UP:
                ready = True
            elif not ready:
                verb = 'comes back' if use.part == 'callback' else 'is delivered'
                missing.append(('joke_unset', use.place[0], f'{name} {verb} in {where} with no setup before it.'))
            delivered, back = delivered or use.part in _DELIVERS, back or use.part == 'callback'
        if not rows:
            missing.append(('joke_unpaid', None, f'{name} isn’t in any scene yet.'))
        elif not delivered:
            missing.append(('joke_unpaid', rows[0].place[0], f'{name} is never delivered.'))
        elif not back:
            missing.append(('joke_once', rows[-1].place[0], f'{name} never comes back.'))
    return missing


def summary(rows):
    """Where one joke comes up, such as “Set up 1.2 · Comes back 3.1, 5.4”."""
    parts = [(label, [f'{use.place[0]}.{use.place[1]}' for use in rows if use.part == part])
             for part, label in PARTS.items()]
    return ' · '.join(f'{label} {", ".join(where)}' for label, where in parts if where)
