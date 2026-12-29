"""Drafting prose a passage at a time, keeping every version, and putting chapters in the book.

A run looks for the first passage that has no prose and carries on from there, so
stopping, failing, and trying again never lose a finished passage. It never
writes over prose that exists, unless it was asked to: one passage by name, or a
whole part again. Even then it leaves what the person wrote or edited, and the
version it replaces is kept.

In a template with steps, a run also does what the prose depends on: it sums up
earlier episodes that changed, plans an episode whose scenes are empty, and
sums up and checks an episode once every scene in it is drafted.
"""
from dataclasses import dataclass
from datetime import timedelta
import json
from uuid import uuid4

from . import books, catalog, comedy, intake, jobs, providers, script, steps, store, writing
from .models import ACTIVE_JOB_STATES, Draft, DraftRun

MAX_SAVED = 100_000
ONE_SITTING = timedelta(hours=1)  # Edits to a script's lines share one version for this long.


class InBook(Exception):
    """The book already has text for this chapter, and the person has not agreed to replace it."""
    def __init__(self, current):
        super().__init__('This chapter already has text in the book.')
        self.current = current


# Reading drafts

def _beat(story, key):
    if key not in catalog.of(story).passage:
        raise store.NotFound('No such passage')
    return store.find_item(story, f'beat:{key}')


def _version(beat):
    return beat.drafts[-1].number if beat.drafts else 0


def _invented(story, passages):
    """What the AI made up in these passages as they stand, in story order and without repeats."""
    beats = {beat.key: script.current(story, beat) for beat in story.beats}
    return list(dict.fromkeys(item for passage in passages if beats[passage.key]
                              for item in beats[passage.key].invented))


def active_run(story):
    return next((run for run in reversed(story.runs) if run.state in ACTIVE_JOB_STATES), None)


def last_run(story):
    """The run to show: one still going, or the newest if it failed."""
    newest = story.runs[-1] if story.runs else None
    return active_run(story) or (newest if newest and newest.state == 'failed' else None)


def parts_in(shape, scope):
    """The numbers of the parts a scope covers, or none if it is one passage."""
    kind, _, name = scope.partition(':')
    first, _, last = name.partition('-')
    if scope == 'all':
        return tuple(shape.parts)
    if (kind == 'chapter' or kind == 'again' and shape.repeats) and name in map(str, shape.parts):
        return (int(name),)
    if kind == 'parts' and {first, last} <= set(map(str, shape.parts)) and int(first) <= int(last):
        return tuple(range(int(first), int(last) + 1))
    if kind == 'beat' and name in shape.passage:
        return ()
    raise store.NotFound('There is nothing to draft there.')


def in_scope(shape, scope):
    numbers = parts_in(shape, scope)
    if not numbers:
        return (shape.passage[scope.partition(':')[2]],)
    return tuple(passage for number in numbers for passage in shape.in_part(number))


def _since(story, scope):
    """When the redraft in hand began, counting runs of it that failed and were carried on, or None if none is."""
    began = None
    for run in reversed(story.runs):
        if run.scope != scope or run.state not in (*ACTIVE_JOB_STATES, 'failed'):
            break
        began = run.created_at
    return began


def replaceable(story, scope):
    """The passages a redraft still has to write, in order. The person's own are never among them."""
    began, found = _since(story, scope), []
    for passage in in_scope(catalog.of(story), scope):
        draft = script.current(story, _beat(story, passage.key))
        if not draft or draft.origin == 'ai' and (began is None or draft.created_at < began):
            found.append(passage.key)
    return found


def kept(story, scope):
    """How many passages a redraft leaves alone because the person wrote or edited them."""
    current = [script.current(story, _beat(story, passage.key)) for passage in in_scope(catalog.of(story), scope)]
    return sum(bool(draft) and draft.origin == 'person' for draft in current)


def is_again(scope):
    return scope.startswith('again:')


def without(texts, waiting):
    """Prose as a redraft sees it: a scene that is about to be replaced must not shape the new ones."""
    return {key: text for key, text in texts.items() if key not in waiting}


# The other steps of a longer template

def needs_summary(story, number):
    """There is prose, and nothing up to date says what happened in it."""
    shape = catalog.of(story)
    if not shape.has('summary') or not steps.whole(story, number):
        return False
    done = store.find_item(story, shape.part_ref(number, 'summary'))
    return done.state != 'yours' and (
        not done.value or store.chapter(story, number).summary_text_hash != steps.part_hash(story, number))


def needs_check(story, number):
    return (catalog.of(story).has('check') and steps.whole(story, number)
            and store.chapter(story, number).checked_text_hash != steps.part_hash(story, number))


def needs_plan(story, number):
    shape = catalog.of(story)
    return shape.has('plan_part') and any(
        store.find_item(story, f'beat:{passage.key}').state == 'missing' and not script.current(story, _beat(story, passage.key))
        for passage in shape.in_part(number))


NEEDS = {'summary': needs_summary, 'check': needs_check, 'plan_part': needs_plan}


def work(story, scope):
    """What a run has to do, in order: ('draft', passage key) or (step, part number).

    A step is looked at again when its turn comes, so listing one that turns out
    not to be needed is harmless.
    """
    shape, found = catalog.of(story), []
    drafted, numbers = writing.texts(story), parts_in(shape, scope)
    passages = in_scope(shape, scope)
    if is_again(scope):
        waiting = replaceable(story, scope)
        if not waiting and _since(story, scope) is None:
            return []
        drafted = without(drafted, waiting)
    if numbers and all(passage.key in drafted for passage in passages) and not any(
            needs(story, number) for number in numbers for needs in (needs_summary, needs_check)):
        return []
    first = passages[0].beat.chapter
    if shape.memory == 'summaries':
        found += [('summary', number) for number in range(1, first) if needs_summary(story, number)]
    for number in numbers or (first,):
        todo = [passage for passage in passages if passage.beat.chapter == number
                and (not numbers or passage.key not in drafted)]
        if todo and needs_plan(story, number):
            found.append(('plan_part', number))
        found += [('draft', passage.key) for passage in todo]
        if numbers:
            found += [(step, number) for step in ('summary', 'check')
                      if shape.has(step) and (todo or NEEDS[step](story, number))]
    return found


@dataclass(frozen=True)
class ChapterState:
    number: int
    passages: tuple  # (passage, beat, current draft or None)
    in_book: str  # no, same, or older
    check: str = ''  # Empty if this template has no check, otherwise waiting, needed, or done.
    problems: tuple = ()
    checked_by: str = ''
    summary_old: bool = False  # The person's own summary, of prose that has changed since.

    @property
    def done(self):
        return sum(draft is not None for _, _, draft in self.passages)

    @property
    def words(self):
        """Words that will be read aloud. A script's actions and headings aren't."""
        return sum(writing.count_words(draft.text if draft.script is None else script.spoken(draft.script))
                   for _, _, draft in self.passages if draft)


def chapter_state(story, number):
    beats = {beat.key: beat for beat in story.beats}
    shape, chapter = catalog.of(story), store.chapter(story, number)
    passages = tuple((passage, beats[passage.key], script.current(story, beats[passage.key]))
                     for passage in shape.in_part(number))
    if chapter.book_text_hash is None:
        where = 'no'
    else:
        where = 'same' if all(draft and book_fingerprint(draft) == beat.book_text_hash
                              for _, beat, draft in passages) else 'older'
    if not shape.has('check'):
        return ChapterState(number, passages, where)
    check = 'waiting' if not steps.whole(story, number) else 'needed' if needs_check(story, number) else 'done'
    old = bool(chapter.summary_text_hash) and chapter.summary_text_hash != steps.part_hash(story, number)
    return ChapterState(number, passages, where, check, tuple(chapter.problems) if check == 'done' else (),
                        chapter.checked_by or '', old)


# The person's own changes

def _add(beat, text, origin, invented, plan_revision=None, **written):
    beat.drafts.append(Draft(number=_version(beat) + 1, text=text, origin=origin, invented=invented,
                             plan_revision=beat.revision if plan_revision is None else plan_revision, **written))


def save(story, key, text, version):
    beat = _beat(story, key)
    if version != _version(beat):
        raise store.Changed()
    if script.settings(story):
        raise store.Invalid('This scene is a script. Change it on the script page.')
    text = store.clean(text, MAX_SAVED, 'This passage').replace('\r\n', '\n').strip()
    if text == (beat.drafts[-1].text if beat.drafts else ''):
        return False
    _add(beat, text, 'person', beat.drafts[-1].invented if beat.drafts and text else [])
    return True


def script_of(story, key, seen):
    """A scene's version and script to change, or Changed if ``seen`` isn't how it stands now."""
    if not script.settings(story):
        raise store.NotFound('This story isn’t written as scripts')
    beat = _beat(story, key)
    draft = script.current(story, beat)
    if seen != script.token(draft):
        raise store.Changed()
    return beat, draft


def save_script(story, key, seen, action, at=None, **values):
    """Make one change to a scene's script. The scene is the person's from then on."""
    beat, draft = script_of(story, key, seen)
    try:
        written = script.changed(draft.script if draft else script.blank(), action, at, **values)
    except LookupError as error:
        raise store.Changed() from error
    except intake.BadResult as error:
        raise store.Invalid('This can’t be empty.') from error
    if draft and written == draft.script:
        return False
    if len(written['elements']) > script.MAX_ELEMENTS:
        raise store.Invalid(f'A scene can have {script.MAX_ELEMENTS} parts at most.')
    text = script.readable(written)
    if draft and draft.origin == 'person' and draft.created_at > jobs._now() - ONE_SITTING and not _in_book(beat, draft):
        draft.script, draft.text = written, text
    else:
        _add(beat, text, 'person', draft.invented if draft else [], draft.plan_revision if draft else None, script=written)
    return True


def _in_book(beat, draft):
    return beat.book_text_hash == book_fingerprint(draft)


def start_over(story, key, seen):
    """Set a scene's script aside, so that the AI may write it. The version stays in the list."""
    beat, draft = script_of(story, key, seen)
    if draft:
        _add(beat, '', 'person', [])
    return draft is not None


def bring_back(story, key, number, version):
    """Make an earlier version current again, as a new version, so nothing is lost either way."""
    beat = _beat(story, key)
    if version != _version(beat):
        raise store.Changed()
    found = next((draft for draft in beat.drafts if draft.number == number and draft.text), None)
    if found is None:
        raise store.NotFound('No such version')
    if script.settings(story) and found.script is None:
        raise store.Invalid('That version is prose, and this scene is written as a script now.')
    _add(beat, found.text, found.origin, found.invented, found.plan_revision,
         **({} if found.script is None else {'script': found.script}))
    return True


def mark_checked(story, number):
    """The person has read this part for continuity and is content with it."""
    if not needs_check(story, number):
        raise store.Invalid('Draft every scene first.' if not steps.whole(story, number) else 'This is already checked.')
    chapter = store.chapter(story, number)
    chapter.checked_text_hash, chapter.checked_by, chapter.problems = steps.part_hash(story, number), 'person', []


# Asking for drafts

def submit(client, story_id, scope, expected=None, agreed=False):
    """Queue a run and return its id. A story has one run at a time.

    ``agreed`` says the person has seen what a whole part or a range will take.
    """
    chosen = jobs.choose(client, expected)
    with store.changing(story_id) as story:
        shape = catalog.of(story)
        passages, numbers = in_scope(shape, scope), parts_in(shape, scope)
        if scope == 'all' and 'all' not in shape.draft:
            raise store.Invalid(f'Choose one {shape.word.lower()} or a range.')
        reason = chosen.within(shape).draft_reason
        if reason:
            raise jobs.NotReady(reason)
        running = active_run(story)
        if running:
            if running.scope == scope:
                return running.id
            raise store.Invalid('A draft is already being written. Wait for it or cancel it first.')
        if not numbers:
            draft = script.current(story, _beat(story, passages[0].key))
            if draft and draft.origin == 'person':
                raise store.Invalid('You wrote or edited this passage, so the AI won’t change it. '
                                    'Empty it first if you want a new draft.')
        elif not work(story, scope):
            raise store.Invalid('You wrote or edited every scene here, so there is nothing to draft again.'
                                if is_again(scope) else 'Every passage here is already drafted.')
        elif shape.draft['cost_first'] and not agreed:
            raise store.Invalid('Look at what this will take first.')
        run = DraftRun(id=uuid4(), scope=scope, provider=chosen.provider, state='queued',
                       deadline=jobs._now() + jobs.WAIT)
        story.runs.append(run)
        run_id = run.id
    jobs.enqueue(client, story_id, run_id, 'draft', chosen.hosted)
    return run_id


def _find_run(story, run_id):
    run = next((run for run in story.runs if str(run.id) == str(run_id)), None)
    if run is None:
        raise store.NotFound('No such draft run')
    return run


def cancel(client, story_id, run_id):
    """Stop a run, or put away the message of one that failed. Finished passages stay."""
    with store.changing(story_id) as story:
        run = _find_run(story, run_id)
        if run.state == 'failed':
            run.state = 'cancelled'
        if run.state not in ACTIVE_JOB_STATES:
            return
        jobs._finish(run, 'cancelled')
        name, hosted = jobs._queue_name(run), run.provider == 'hosted'
    jobs.unqueue(client, run_id, name, hosted)
    jobs.announce(client, story_id)


# Doing the work

def _going(story, run_id):
    from cpu_queue import TaskCancelled
    run = _find_run(story, run_id)
    if run.state != 'running':
        raise TaskCancelled
    return run


def _claim(client, run_id, provider, worker):
    from artifact_editor.db import session_scope
    with session_scope() as db:
        run = db.get(DraftRun, run_id)
        story_id = run and run.story_id
    if story_id is None:
        return None
    with store.changing(story_id) as story:
        run = _find_run(story, run_id)
        if run.provider != provider or run.state not in ACTIVE_JOB_STATES or (
                provider == 'hosted' and run.state != 'queued'):
            return None
        run.state, run.worker, run.started_at = 'running', worker, jobs._now()
        return story_id, work(story, run.scope), run.scope


def _step(client, story_id, run_id, kind, number, ask):
    """Do one of the template's other steps, if it is still needed."""
    with store.changing(story_id) as story:
        run = _going(story, run_id)
        if not NEEDS[kind](story, number):
            return
        run.current = f'{kind}:{number}'
        asked = steps.request(story, kind, str(number))
    jobs.announce(client, story_id)
    result = jobs.ask_twice(ask, asked, kind)
    with store.changing(story_id) as story:
        _going(story, run_id)
        asked.apply(story, result)


def _plan(story_id, run_id, ref, ask):
    """Suggest what happens in an empty beat. It stays a suggestion until the person keeps it."""
    with store.changing(story_id) as story:
        _going(story, run_id)
        item = store.find_item(story, ref)
        if store.asked_state(item) != 'missing':
            return
        asked = steps.Ask(comedy.instructions(story, catalog.of(story), 'suggest'),
                          intake.suggest_prompt(story, item, ''), intake.SUGGEST_SCHEMA, intake.read_suggestion, None)
    _, value = jobs.ask_twice(ask, asked, 'suggest')
    with store.changing(story_id) as story:
        _going(story, run_id)
        if store.asked_state(store.find_item(story, ref)) == 'missing':
            store.apply_result(story, ref, value)


def _write(client, story_id, run_id, key, scope, waiting, ask):
    """Draft one passage unless it already has prose. A redraft replaces what the AI wrote before.

    ``waiting`` holds the passages that are still to be replaced, this one included.
    """
    with store.changing(story_id) as story:
        run, shape = _going(story, run_id), catalog.of(story)
        passage = shape.passage[key]
        draft = script.current(story, _beat(story, passage.key))
        if draft and (draft.origin == 'person' or not (scope.startswith('beat:') or key in waiting)):
            return  # Written since this was asked for.
        run.current = passage.key
    jobs.announce(client, story_id)
    for beat in passage.beats:
        _plan(story_id, run_id, f'beat:{beat.key}', ask)
    with store.changing(story_id) as story:
        _going(story, run_id)
        beat = _beat(story, passage.key)
        version, revision, words = _version(beat), beat.revision, writing.target_words(story, passage)
        near = shape.passages if shape.memory == 'full' else shape.in_part(passage.beat.chapter)
        near = [other for other in near if other.key not in waiting]
        kind, form = ('script', script) if script.settings(story) else ('draft', writing)
        prompt = form.request(story, passage, without(writing.texts(story), waiting), _invented(story, near))
        asked = steps.Ask(comedy.instructions(story, shape, kind), prompt, form.SCHEMA, form.read, None)
    text, invented = jobs.ask_twice(ask, asked, kind, words)
    written = {}
    if kind == 'script':
        found, invented = _corrected(story_id, run_id, key, ask, asked, (text, invented))
        text, written = script.readable(found), {'script': found}
    with store.changing(story_id) as story:
        _going(story, run_id)
        beat = _beat(story, passage.key)
        if _version(beat) == version:  # Otherwise the person wrote something first, and theirs stays.
            _add(beat, text, 'ai', invented, revision, **written)


def _corrected(story_id, run_id, key, ask, asked, first):
    """Check a new script, and have it put right once if something is wrong. Whichever has less wrong with it is kept."""
    def wrong(found):
        with store.changing(story_id) as story:
            _going(story, run_id)
            return script.problems(story, catalog.of(story).passage[key], found[0])
    before = wrong(first)
    if not before:
        return first
    try:
        second = asked.read(ask(asked.system, script.again(asked.prompt, first[0], before), asked.schema, 'script', 0))
    except (intake.BadResult, providers.HostedError):
        return first  # It is paid for and usable, and the page says what is wrong with it.
    second = second[0], list(dict.fromkeys([*second[1], *first[1]]))[:writing.MAX_INVENTED]
    return second if script.weight(wrong(second)) <= script.weight(before) else first


def perform(client, run_id, provider, worker, ask):
    """Work through a run. Returns its story and how it ended."""
    try:
        claimed = _claim(client, run_id, provider, worker)
        if not claimed:
            return None, 'cancelled'
        story_id, todo, scope = claimed
        waiting = {target for kind, target in todo if kind == 'draft'} if is_again(scope) else set()
        for kind, target in todo:
            if kind == 'draft':
                _write(client, story_id, run_id, target, scope, waiting, ask)
                waiting.discard(target)
            else:
                _step(client, story_id, run_id, kind, target, ask)
        jobs._settle(run_id, 'complete')
        return story_id, 'complete'
    except Exception as error:
        state, message = jobs.explain(error)
        return jobs._settle(run_id, state, message), state
    finally:
        client.delete(jobs._cancel_key(run_id))


# The book

def part_title(story, number):
    """An episode's own title, "" if it has none yet, or None where parts are only named by the template."""
    shape = catalog.of(story)
    return store.find_item(story, shape.part_ref(number, 'title')).value if shape.repeats else None


def ready(story, number, *, require_check=True):
    """The state of a chapter that can go in the book. Raises Invalid with what is missing."""
    state = chapter_state(story, number)
    if state.done < len(state.passages):
        raise store.Invalid('Draft every passage in this chapter first.')
    if require_check and state.check == 'needed':
        raise store.Invalid('Check the continuity first, or say you’ve checked it yourself.')
    if script.settings(story) and active_run(story):
        raise store.Invalid('Wait for the current script run to finish before putting this episode in the book.')
    return state


def for_book(draft):
    """The words of a version that are read aloud, which is what the book's chapter holds."""
    return draft.text if draft.script is None else script.spoken(draft.script)


def whole_text(state):
    return '\n\n'.join(filter(None, (for_book(draft) for _, _, draft in state.passages)))


def book_fingerprint(draft):
    if draft.script is None:
        return books.text_hash(draft.text)
    return books.text_hash(json.dumps(draft.script, ensure_ascii=False, sort_keys=True))


def write_part(chapter, story, state):
    passages = state.passages if script.settings(story) else None
    return books.write_chapter(chapter, whole_text(state), part_title(story, state.number), script_passages=passages)


def went_in(story, number, state, written):
    """Remember which text the book was given."""
    row = store.chapter(story, number)
    row.book_text_hash, row.book_text_seen_at = books.text_hash(written), jobs._now()
    for _, beat, draft in state.passages:
        beat.book_text_hash = book_fingerprint(draft)
        for inner in catalog.of(story).passage[beat.key].inner:
            store.find_item(story, f'beat:{inner.key}').book_text_hash = None  # It has no text of its own.


def put_in_book(story, number, agreed=''):
    """Write a finished chapter into the linked book.

    Raises InBook if the book already has text there, unless ``agreed`` is the
    hash of exactly that text. The text it replaces is kept beside it.
    """
    state = ready(story, number)
    link = books.find_book(story.id, story.book_author, story.book_title)
    if link.state != 'linked':
        raise books.BookError(link.message)
    with books.chapter_open(link, number) as chapter:
        existing = books.chapter_text(chapter)
        if existing and books.text_hash(existing) != agreed:
            raise InBook(existing)
        written = write_part(chapter, story, state)
    went_in(story, number, state, written)
