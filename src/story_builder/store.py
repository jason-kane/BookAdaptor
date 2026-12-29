"""Change a story. Every change locks the story row first, so two never interleave.

Rules kept here, whoever is asking:

* text the person wrote or kept is ``yours``, and only the person can change it;
* ``origin`` records who wrote the words and survives keeping a suggestion;
* a model result that disagrees with something ``yours`` becomes a contradiction
  for the person to settle, never an edit.
"""
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from artifact_editor.db import session_scope

from . import books, catalog, fullness, intake, questions
from .models import (ACTIVE_JOB_STATES, JOKE_PARTS, PLOT_KINDS, PLOT_SIZES, PROVIDERS, PlotBeat, Story, StoryBeat, StoryBeatEntry, StoryChapter, StoryEntry, StoryQuestion,
                     StorySetting)

MAX_INTAKE = 200_000
MAX_TEXT = 20_000
MAX_NAME = 200
MAX_NOTE = 1_000  # A visual gag, or how a scene uses a joke.
MAX_TARGET_WORDS = catalog.MAX_WORDS


class NotFound(LookupError):
    pass


class Invalid(ValueError):
    """Something the person can fix, worded for them."""


class Changed(Exception):
    """The item changed after the person's copy was loaded."""


def clean(text, limit=MAX_TEXT, label='That'):
    """Normalise browser line endings; keep everything else exactly as written."""
    text = (text or '').replace('\r\n', '\n').replace('\r', '\n').replace('\0', '')
    if len(text) > limit:
        raise Invalid(f'{label} is too long. The limit is {limit:,} characters.')
    return text


def create(notes, title='', template=catalog.DEFAULT, sizes=None, *, genres=None):
    """Create the story, its empty structure, and its book. Returns the story id."""
    try:
        chosen = catalog.load(template)
        definition = catalog.sized(chosen, sizes)
    except catalog.TemplateError as error:
        raise Invalid(str(error)) from error
    shape = catalog.Shape(definition)
    notes = clean(notes, MAX_INTAKE, 'Your idea')
    if not notes.strip():
        raise Invalid('Write something first. One sentence is enough.')
    title = ' '.join(clean(title, 300, 'The title').split())
    story_id = uuid4()
    with books.new_book(story_id, title, genres=genres) as (link, working):
        with session_scope() as db:
            db.add(Story(
                id=story_id, title=title or link.title, working_title=working, intake_text=notes,
                book_author=link.author, book_title=link.title,
                template=chosen.key, template_version=chosen.version, structure=definition,
                entries=[StoryEntry(section=slot.section, slot=slot.key, position=position)
                         for position, slot in enumerate(shape.slots)],
                beats=[StoryBeat(key=beat.key, chapter=beat.chapter, position=position, target_words=beat.words)
                       for position, beat in enumerate(shape.beats)],
                chapters=[StoryChapter(number=number) for number in shape.parts]))
    return story_id


def _find(db, story_id, *, lock=False):
    try:
        key = story_id if isinstance(story_id, UUID) else UUID(str(story_id))
    except ValueError as error:
        raise NotFound('No such story') from error
    query = select(Story).where(Story.id == key)
    story = db.scalar(query.with_for_update() if lock else query)
    if story is None:
        raise NotFound('No such story')
    if lock and story.structure is None:
        # Started before templates existed. Keep the structure it has, whatever its template becomes later.
        story.structure = catalog.sized(catalog.load(story.template))
        flag_modified(story, 'updated_at')  # Nothing the person made has changed.
    return story


@contextmanager
def reading(story_id):
    with session_scope() as db:
        yield _find(db, story_id)


@contextmanager
def changing(story_id):
    """Lock the story, then commit whatever the block changed."""
    with session_scope() as db:
        yield _find(db, story_id, lock=True)


def recent_stories():
    with session_scope() as db:
        return list(db.scalars(select(Story).order_by(Story.updated_at.desc(), Story.id)))


# Which AI to use

def provider():
    """``hosted`` or ``local``, for every story."""
    with session_scope() as db:
        found = db.get(StorySetting, 'ai_provider')
        return found.value if found else 'hosted'


def set_provider(value):
    if value not in PROVIDERS:
        raise Invalid('Choose Hosted or Local.')
    with session_scope() as db:
        db.merge(StorySetting(key='ai_provider', value=value))


# Looking things up

def find_item(story, ref):
    for item in (*story.entries, *story.beats):
        if item.ref == ref:
            return item
    raise NotFound(f'No {ref} in this story')


def chapter(story, number):
    """The record of one part and its chapter in the book."""
    return next(row for row in story.chapters if row.number == number)


def asked_state(item):
    """A named entry counts as filled once it has either a name or a description."""
    if item.state == 'missing' and getattr(item, 'name_state', 'missing') != 'missing':
        return item.name_state
    return item.state


def item_map(story):
    return {item.ref: questions.Item(item.ref, asked_state(item), item.value or getattr(item, 'name', ''), item.revision)
            for item in (*story.entries, *story.beats)}


def open_questions(story):
    outcomes = [questions.Outcome(row.key, row.outcome, row.position)
                for row in story.questions if row.kind != 'contradiction' and row.outcome]
    conflicts = [questions.Contradiction(f'contradiction:{row.id}', row.target, row.proposal or '', row.evidence,
                                         row.position, row.outcome == 'skipped')
                 for row in story.questions
                 if row.kind == 'contradiction' and row.outcome in (None, 'skipped')]
    return questions.open_questions(catalog.of(story), item_map(story), outcomes, conflicts)


def handed_over(story):
    """Refs left to the AI that still have nothing in them."""
    outcomes = [questions.Outcome(row.key, row.outcome, row.position)
                for row in story.questions if row.kind != 'contradiction' and row.outcome]
    items = item_map(story)
    return {target for _, target in questions.handed_over(catalog.of(story), items, outcomes) if items[target].state == 'missing'}


# Changing one item

def _touch(story, item):
    item.revision += 1
    story.updated_at = datetime.now(timezone.utc)


def _write(item, field, text):
    """Apply the person's text to ``value``, ``name``, ``told_from``, or ``gag``; report whether anything changed."""
    prefix = '' if field == 'value' else f'{field}_'
    before = (getattr(item, field), getattr(item, prefix + 'state'), getattr(item, prefix + 'origin'))
    if not text.strip():
        after = ('', 'missing', None)
    elif text == before[0]:
        after = (text, 'yours', before[2])
    else:
        after = (text, 'yours', 'person')
    if after == before:
        return False
    setattr(item, field, after[0])
    setattr(item, prefix + 'state', after[1])
    setattr(item, prefix + 'origin', after[2])
    if field == 'value' and after[0] != before[0]:
        item.evidence = None
    return True


def _set_details(story, entry, details):
    """Set what a setup pays off as and the parts it is planted in and paid off in, or whether a joke is a rule."""
    parts, before = catalog.of(story).parts, (entry.payoff, entry.planted_in, entry.pays_off_in, entry.always)
    planted, paid = details.get('planted_in'), details.get('pays_off_in')
    word = catalog.of(story).word.lower()
    if any(number is not None and number not in parts for number in (planted, paid)):
        raise Invalid(f'Choose an {word} from 1 to {len(parts)}, or leave it empty.')
    if planted and paid and paid < planted:
        raise Invalid('A setup can’t pay off before it’s planted.')
    entry.payoff = clean(details.get('payoff')).strip()
    entry.planted_in, entry.pays_off_in = planted, paid
    if details.get('always') is not None:
        entry.always = bool(details['always']) and entry.section == catalog.of(story).joke_section
    return before != (entry.payoff, planted, paid, entry.always)


def save_item(story, ref, value, name=None, revision=None, details=None, told_from=None, gag=None, lines=None):
    """Save the person's words. Emptying a field makes it missing again."""
    item = find_item(story, ref)
    value = clean(value)
    if revision is not None and revision != item.revision:
        raise Changed(ref)
    changed = _write(item, 'value', value.strip())
    if name is not None and isinstance(item, StoryEntry):
        changed = _write(item, 'name', ' '.join(clean(name, MAX_NAME, 'The name').split())) or changed
    if details is not None and isinstance(item, StoryEntry):
        changed = _set_details(story, item, details) or changed
    if lines is not None and isinstance(item, StoryEntry) and item.section == catalog.of(story).lines:
        lines = clean(lines, label='The list of lines').strip()
        item.lines, changed = lines, changed or lines != item.lines
    if told_from is not None and isinstance(item, StoryBeat) and catalog.of(story).told_from:
        changed = _write(item, 'told_from', _teller(told_from)) or changed
    if gag is not None and isinstance(item, StoryBeat) and catalog.of(story).comedy:
        changed = _write(item, 'gag', clean(gag, MAX_NOTE, 'The visual gag').strip()) or changed
    if changed:
        _touch(story, item)
    return item


def _teller(text):
    return ' '.join(clean(text, MAX_NAME, '“Told from”').split())


def suggest_told_from(story, key, text):
    """Propose whose perspective a scene is told from. The person's own choice stays."""
    beat, text = find_item(story, f'beat:{key}'), _teller(text)
    if not catalog.of(story).told_from:
        raise Invalid('Scenes in this story have no “Told from”.')
    if beat.told_from_state == 'yours' or not text or text == beat.told_from:
        return False
    beat.told_from, beat.told_from_state, beat.told_from_origin = text, 'suggested', 'ai'
    _touch(story, beat)
    return True


# The part a scene has in running jokes

def _jokes(story):
    section = catalog.of(story).joke_section
    if section is None:
        raise Invalid('This story’s template has no running jokes.')
    return {str(entry.id): entry for entry in story.entries if entry.section == section}


def _how(text):
    return ' '.join(clean(text, MAX_NOTE, 'How the joke is used').split())


def set_jokes(story, key, chosen):
    """Choose a scene's jokes. ``chosen`` maps a joke's id to its part here and how; no part takes the joke out."""
    beat, known = find_item(story, f'beat:{key}'), _jokes(story)
    if any(part and part not in JOKE_PARTS for part, _ in chosen.values()):
        raise Invalid('Choose what the scene does for the joke.')
    links, changed = {str(link.entry_id): link for link in beat.links}, False
    for name, (part, how) in chosen.items():
        link, how = links.get(name), _how(how)
        if name not in known:
            continue
        if not part and link:
            beat.links.remove(link)
        elif part and not link:
            beat.links.append(StoryBeatEntry(entry_id=known[name].id, part=part, note=how, state='yours'))
        elif part and (link.part, link.note, link.state) != (part, how, 'yours'):
            link.part, link.note, link.state = part, how, 'yours'
        else:
            continue
        changed = True
    if changed:
        _touch(story, beat)
    return changed


def suggest_comedy(story, key, gag='', uses=(), replace=True):
    """Propose a scene's visual gag and its part in jokes, given as (joke's name, part, how).

    The person's own choices stay. With ``replace``, new suggestions take the place of earlier ones.
    """
    beat, known = find_item(story, f'beat:{key}'), {plain(entry.name): entry for entry in _jokes(story).values()}
    gag, changed = clean(gag, MAX_NOTE, 'The visual gag').strip(), False
    if gag and beat.gag != gag and (beat.gag_state == 'missing' or replace and beat.gag_state == 'suggested'):
        beat.gag, beat.gag_state, beat.gag_origin = gag, 'suggested', 'ai'
        changed = True
    wanted = {}
    for name, part, how in uses:
        entry = known.get(plain(name))
        if entry and part in JOKE_PARTS:
            wanted.setdefault(entry.id, (part, _how(how)))
    held = {link.entry_id: link for link in beat.links}
    if wanted and replace:
        for link in [link for link in beat.links if link.part and link.state == 'suggested' and link.entry_id not in wanted]:
            beat.links.remove(link)
            changed = True
    for identity, (part, how) in wanted.items():
        link = held.get(identity)
        if link is None:
            beat.links.append(StoryBeatEntry(entry_id=identity, part=part, note=how, state='suggested'))
        elif replace and link.state == 'suggested' and (link.part, link.note) != (part, how):
            link.part, link.note = part, how
        else:
            continue
        changed = True
    if changed:
        _touch(story, beat)
    return changed


# Plot beats. They only measure how full an episode is, so changing them leaves the scene's own revision alone.

def _plot_scene(story, key):
    if fullness.settings(story) is None:
        raise NotFound('This story’s template doesn’t measure plot')
    return find_item(story, f'beat:{key}')


def find_plot(story, key, identity):
    found = next((row for row in _plot_scene(story, key).plot if row.id == identity), None)
    if found is None:
        raise NotFound('No such plot beat')
    return found


def _plot_values(text, kind, size):
    text = ' '.join(clean(text, MAX_NOTE, 'The beat').split())
    if not text:
        raise Invalid('Say what happens.')
    if kind not in PLOT_KINDS or size not in PLOT_SIZES:
        raise Invalid('Choose which plot it moves, and how big it is.')
    return text, kind, size


def _plot_add(story, scene, values, state, origin):
    text, kind, size = values
    row = PlotBeat(id=uuid4(), value=text, kind=kind, size=size, state=state, origin=origin, revision=0,
                   position=max((row.position for row in scene.plot), default=-1) + 1,
                   outline_hash=fullness.outline_hash(scene))
    scene.plot.append(row)
    story.updated_at = datetime.now(timezone.utc)
    return row


def add_plot(story, key, text, kind, size):
    return _plot_add(story, _plot_scene(story, key), _plot_values(text, kind, size), 'yours', 'person')


def save_plot(story, key, identity, text, kind, size, revision=None):
    """Save the person's version of a plot beat. It is theirs from then on, and fits the outline as it is now."""
    row, scene = find_plot(story, key, identity), _plot_scene(story, key)
    if revision is not None and revision != row.revision:
        raise Changed(key)
    text, kind, size = _plot_values(text, kind, size)
    if text != row.value:
        row.origin = 'person'
    row.value, row.kind, row.size, row.state = text, kind, size, 'yours'
    row.outline_hash = fullness.outline_hash(scene)
    _touch(story, row)
    return row


def delete_plot(story, key, identity):
    _plot_scene(story, key).plot.remove(find_plot(story, key, identity))
    story.updated_at = datetime.now(timezone.utc)


def plot_still_fits(story, key):
    """The person has checked a scene's plot beats against its changed outline."""
    scene = _plot_scene(story, key)
    for row in scene.plot:
        row.outline_hash = fullness.outline_hash(scene)


def suggest_plot(story, key, rows):
    """Propose a scene's plot beats, given as (text, kind, size). Earlier proposals go; the person's own stay."""
    scene, rows = _plot_scene(story, key), [_plot_values(*row) for row in rows]
    for row in [row for row in scene.plot if row.state == 'suggested']:
        scene.plot.remove(row)
    mine = {plain(row.value) for row in scene.plot}
    return [_plot_add(story, scene, values, 'suggested', 'ai') for values in rows if plain(values[0]) not in mine]


def keep(story, ref, revision=None):
    """Make a suggestion the person's own without changing who wrote it."""
    item = find_item(story, ref)
    if revision is not None and revision != item.revision:
        raise Changed(ref)
    kept = [(owner, field) for owner, field in (
        *((item, field) for field in ('state', 'name_state', 'told_from_state', 'gag_state')),
        *((link, 'state') for link in getattr(item, 'links', ()))) if getattr(owner, field, None) == 'suggested']
    for owner, field in kept:
        setattr(owner, field, 'yours')
    if kept:
        _touch(story, item)
    return item


def set_target(story, key, words):
    beat = find_item(story, f'beat:{key}')
    if not isinstance(words, int) or not 1 <= words <= MAX_TARGET_WORDS:
        raise Invalid(f'Choose a target between 1 and {MAX_TARGET_WORDS:,} words.')
    beat.target_words = words
    return beat


def set_links(story, key, entry_ids):
    """Choose which characters, world notes, and threads a beat uses."""
    beat = find_item(story, f'beat:{key}')
    known = {str(entry.id): entry.id for entry in story.entries
             if entry.section not in ('story', catalog.of(story).joke_section)}
    chosen = {known[value] for value in entry_ids if value in known}
    beat.links = ([link for link in beat.links if link.part or link.entry_id in chosen]
                  + [StoryBeatEntry(entry_id=value) for value in chosen - {link.entry_id for link in beat.links}])
    return beat


def _new_entry(story, section):
    entry = StoryEntry(id=uuid4(), section=section, value='', name='', revision=0, state='missing',
                       name_state='missing', payoff='',
                       position=max((item.position for item in story.entries), default=-1) + 1)
    story.entries.append(entry)
    return entry


def add_entry(story, section, name, value, details=None):
    if section not in catalog.of(story).free:
        raise Invalid('Nothing can be added there.')
    value, name = clean(value).strip(), ' '.join(clean(name, MAX_NAME, 'The name').split())
    if not value and not name:
        raise Invalid('Give it a name or a description.')
    entry = _new_entry(story, section)
    _write(entry, 'value', value)
    _write(entry, 'name', name)
    if details is not None:
        _set_details(story, entry, details)
    _touch(story, entry)
    return entry


def delete_entry(story, ref):
    entry = find_item(story, ref)
    if not isinstance(entry, StoryEntry) or entry.slot:
        raise Invalid('This part of the story can be emptied but not deleted.')
    for beat in story.beats:
        beat.links = [link for link in beat.links if link.entry_id != entry.id]
    story.questions = [row for row in story.questions if row.target != ref]
    story.entries.remove(entry)


def change_scenes(story, number, more):
    """Add a scene to the end of a part, or take the last one away if nothing is in it."""
    shape = catalog.of(story)
    if not shape.repeats or number not in shape.parts:
        raise NotFound('No such part')
    if any(run.state in ACTIVE_JOB_STATES for run in story.runs):
        raise Invalid('A draft is being written. Wait for it or stop it first.')
    definition = deepcopy(story.structure)
    last = shape.in_part(number)[-1].key
    beat = find_item(story, f'beat:{last}')
    if not more:
        if definition['part']['scenes'][number - 1] == 1:
            raise Invalid('One scene has to stay.')
        if beat.state != 'missing' or beat.told_from or beat.gag or beat.drafts or beat.plot or any(
                link.part for link in beat.links):
            raise Invalid('The last scene isn’t empty. Empty it first.')
        story.beats.remove(beat)
        story.questions = [row for row in story.questions if row.target != beat.ref]
    definition['part']['scenes'][number - 1] += 1 if more else -1
    story.structure = definition
    shape = catalog.of(story)
    if more:
        added = shape.in_part(number)[-1].beat
        story.beats.append(StoryBeat(id=uuid4(), key=added.key, chapter=number, position=0, target_words=added.words,
                                     value='', state='missing', revision=0))
    order = {beat.key: position for position, beat in enumerate(shape.beats)}
    for beat in story.beats:
        beat.position = order[beat.key]
    story.updated_at = datetime.now(timezone.utc)


def rename(story, title, link):
    """Change the title here and in the book, and the folder's name while the book is still empty."""
    title = ' '.join(clean(title, 300, 'The title').split())
    if not title:
        raise Invalid('Give the story a title.')
    if link.state == 'linked':
        story.book_title = books.rename_empty(story.id, link, title)
        story.book_author = link.author
        books.show_title(story.id, books.BookLink('linked', link.author, story.book_title), title, story.title)
    story.title, story.working_title = title, False


# Questions

def _record(story, key, kind, target, prompt, outcome, answer=None):
    row = StoryQuestion(id=uuid4(), position=_next_position(story), key=key, kind=kind, target=target,
                        prompt=prompt, outcome=outcome, answer=answer)
    story.questions.append(row)
    return row


def _next_position(story):
    return max((row.position for row in story.questions), default=0) + 1


def _open(story, key):
    for question in open_questions(story):
        if question.key == key:
            return question
    raise Changed(key)


def _contradiction(story, key):
    return next(row for row in story.questions if f'contradiction:{row.id}' == key)


def answer(story, key, text, name=None, revision=None):
    """Save an answer to the item the question is about, and close the question."""
    question = _open(story, key)
    text = clean(text)
    if not text.strip() and not (name or '').strip():
        raise Invalid('Write an answer, or choose Skip or You decide.')
    if question.group == questions.CONTRADICTION:
        save_item(story, question.target, text, None, revision)
        row = _contradiction(story, key)
        row.outcome, row.answer = 'answered', text
    else:
        save_item(story, question.target, text, name, revision)
        _record(story, key, key.partition(':')[0], question.target, question.text, 'answered', text)


def settle(story, key, choice):
    """Close a contradiction by keeping the present version or taking the other one."""
    question = _open(story, key)
    if question.group != questions.CONTRADICTION or choice not in ('mine', 'proposal'):
        raise Invalid('Choose one of the two versions.')
    row = _contradiction(story, key)
    if choice == 'proposal':
        item = find_item(story, question.target)
        item.value, item.state, item.evidence = row.proposal, 'yours', row.evidence
        # The other version is the person's own words when it was found in their notes.
        item.origin = 'person' if row.evidence else 'ai'
        _touch(story, item)
    row.outcome, row.answer = 'answered', find_item(story, question.target).value


def skip(story, key):
    question = _open(story, key)
    if question.group == questions.CONTRADICTION:
        row = _contradiction(story, key)
        row.outcome, row.position = 'skipped', _next_position(story)
    else:
        _record(story, key, key.partition(':')[0], question.target, question.text, 'skipped')


def hand_over(story, key):
    """Leave a question to the AI. Returns the target if it now needs a suggestion.

    For a contradiction this keeps what the story says now: the AI may not
    overrule the person's own words.
    """
    question = _open(story, key)
    if question.group == questions.CONTRADICTION:
        _contradiction(story, key).outcome = 'handed_over'
        return None
    _record(story, key, key.partition(':')[0], question.target, question.text, 'handed_over')
    return question.target if asked_state(find_item(story, question.target)) == 'missing' else None


def take_back(story, ref):
    """Ask the person after all."""
    story.questions = [row for row in story.questions
                       if not (row.target == ref and row.outcome == 'handed_over' and row.kind != 'contradiction')]


# Model results

def _contradict(story, ref, proposal, evidence):
    """Store a disagreement once; one the person already settled is not raised again."""
    if any(row.kind == 'contradiction' and row.target == ref and same_text(row.proposal, proposal)
           for row in story.questions):
        return False
    identity = uuid4()
    story.questions.append(StoryQuestion(id=identity, position=_next_position(story), kind='contradiction',
                                         key=f'contradiction:{identity}', target=ref, prompt='',
                                         proposal=proposal, evidence=evidence))
    return True


def plain(text):
    return ' '.join((text or '').split()).casefold()


def same_text(first, second):
    return plain(first) == plain(second)


def apply_result(story, ref, value='', name='', evidence=None, name_evidence=None, replace=False):
    """Apply one model result without ever changing something ``yours``.

    ``evidence`` is the person's own text, already checked against the intake.
    With it the words are theirs; without it they are only a suggestion.
    ``replace`` lets a new suggestion take the place of an earlier one.
    Returns applied, contradiction, or unchanged.
    """
    item, result, changed = find_item(story, ref), 'unchanged', False
    value, name = clean(value).strip(), ' '.join(clean(name, MAX_NAME, 'The name').split())
    if value and item.state == 'yours':
        # Saying the same thing at more or less length is not a disagreement.
        if (plain(value) not in plain(item.value) and plain(item.value) not in plain(value)
                and _contradict(story, ref, value, evidence)):
            result = 'contradiction'
    elif value and (item.state == 'missing' or evidence or replace):
        item.value, item.evidence = value, evidence
        item.state, item.origin = ('yours', 'person') if evidence else ('suggested', 'ai')
        changed = True
    if name and isinstance(item, StoryEntry) and item.name_state != 'yours' and (
            item.name_state == 'missing' or name_evidence or replace):
        item.name = name
        item.name_state, item.name_origin = ('yours', 'person') if name_evidence else ('suggested', 'ai')
        changed = True
    if changed:
        _touch(story, item)
        result = 'applied' if result == 'unchanged' else result
    return result


def apply_sort(story, items, conflicts, revisions):
    """Apply a sorted intake. Items changed since ``revisions`` was taken are left alone."""
    notes, grouped = story.intake_text, {}
    fresh = {ref for ref, item in item_map(story).items() if revisions.get(ref) == item.revision}
    pairs = []
    for ref, first, second in conflicts:
        first, second = intake.find_quote(notes, first), intake.find_quote(notes, second)
        if first and second and not same_text(first, second) and ref in fresh:
            pairs.append((ref, first, second))
    rejected = {(ref, plain(second)) for ref, _, second in pairs}

    for target, name, value, quote in items:
        found = intake.find_quote(notes, quote) or intake.find_quote(notes, value)
        if found and (target, plain(found)) in rejected:
            continue
        if target.startswith('new:'):
            _add_sorted(story, target.partition(':')[2], name, value, found)
            continue
        if target not in fresh:
            continue
        entry = grouped.setdefault(target, {'found': [], 'value': '', 'name': ''})
        if found and all(plain(found) not in plain(other) for other in entry['found']):
            entry['found'].append(found)
        entry['value'] = entry['value'] or value
        entry['name'] = entry['name'] or name
    for ref, first, _ in pairs:
        entry = grouped.setdefault(ref, {'found': [], 'value': '', 'name': ''})
        if not entry['found']:
            entry['found'].append(first)

    for ref, entry in grouped.items():
        evidence = '\n'.join(entry['found']) or None
        name = entry['name'] if getattr(catalog.of(story).definition(ref), 'named', False) else ''
        apply_result(story, ref, evidence or entry['value'], name, evidence, intake.find_quote(notes, name))
    for ref, _, second in pairs:
        _contradict(story, ref, second, second)


def _add_sorted(story, section, name, value, found):
    value, name = clean(found or value).strip(), ' '.join(name.split())
    if not value and not name:
        return
    for entry in story.entries:
        if entry.section == section and (
                (name and same_text(entry.name, name)) or (value and same_text(entry.value, value))):
            return
    named = intake.find_quote(story.intake_text, name)
    apply_result(story, _new_entry(story, section).ref, value, name, found, named)


def add_suggested(story, section, name, value, **details):
    """Add something the model proposed, unless the story already has it."""
    value, name = clean(value).strip(), ' '.join(clean(name, MAX_NAME, 'The name').split())
    if any(entry.section == section and (name and same_text(entry.name, name) or same_text(entry.value, value))
           for entry in story.entries):
        return
    entry = _new_entry(story, section)
    for field, given in details.items():
        setattr(entry, field, given)
    apply_result(story, entry.ref, value, name)
    return entry


def delete(story_id):
    """Delete the story record and leave its book, without the link, in the Library."""
    with session_scope() as db:
        story = _find(db, story_id, lock=True)
        link = books.find_book(story.id, story.book_author, story.book_title)
        db.delete(story)
        db.flush()
        books.unlink_book(story.id, link)
