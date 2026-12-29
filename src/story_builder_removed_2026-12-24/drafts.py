"""Drafting prose a passage at a time, keeping every version, and putting chapters in the book.

A run looks for the first passage that has no prose and carries on from there, so
stopping, failing, and trying again never lose a finished passage. It never
writes over prose that exists: only asking for one passage by name does that, and
only if the AI wrote what is there now.
"""
from dataclasses import dataclass
from uuid import uuid4

from . import books, intake, jobs, prose, store, structure
from .models import ACTIVE_JOB_STATES, Draft, DraftRun

MAX_SAVED = 100_000


class InBook(Exception):
    """The book already has text for this chapter, and the person has not agreed to replace it."""
    def __init__(self, current):
        super().__init__('This chapter already has text in the book.')
        self.current = current


# Reading drafts

def _beat(story, key):
    if key not in prose.PASSAGE:
        raise store.NotFound('No such passage')
    return store.find_item(story, f'beat:{key}')


def current(beat):
    """The newest version, or None if there isn't one or the person emptied it."""
    return beat.drafts[-1] if beat.drafts and beat.drafts[-1].text else None


def _version(beat):
    return beat.drafts[-1].number if beat.drafts else 0


def _texts(story):
    found = {beat.key: current(beat) for beat in story.beats}
    return {key: draft.text for key, draft in found.items() if draft}


def _invented(story):
    """What the AI made up in the prose as it stands, in story order and without repeats."""
    beats = {beat.key: current(beat) for beat in story.beats}
    return list(dict.fromkeys(item for passage in prose.PASSAGES if beats[passage.key]
                              for item in beats[passage.key].invented))


def active_run(story):
    return next((run for run in reversed(story.runs) if run.state in ACTIVE_JOB_STATES), None)


def last_run(story):
    """The run to show: one still going, or the newest if it failed."""
    newest = story.runs[-1] if story.runs else None
    return active_run(story) or (newest if newest and newest.state == 'failed' else None)


def in_scope(scope):
    kind, _, name = scope.partition(':')
    if scope == 'all':
        return prose.PASSAGES
    if kind == 'chapter' and name in map(str, structure.CHAPTERS):
        return prose.in_chapter(int(name))
    if kind == 'beat' and name in prose.PASSAGE:
        return (prose.PASSAGE[name],)
    raise store.NotFound('There is nothing to draft there.')


@dataclass(frozen=True)
class ChapterState:
    number: int
    passages: tuple  # (passage, beat, current draft or None)
    in_book: str  # no, same, or older

    @property
    def done(self):
        return sum(draft is not None for _, _, draft in self.passages)

    @property
    def words(self):
        return sum(prose.count_words(draft.text) for _, _, draft in self.passages if draft)


def chapter_state(story, number):
    beats = {beat.key: beat for beat in story.beats}
    passages = tuple((passage, beats[passage.key], current(beats[passage.key]))
                     for passage in prose.in_chapter(number))
    if story.chapters[number - 1].book_text_hash is None:
        where = 'no'
    else:
        where = 'same' if all(draft and books.text_hash(draft.text) == beat.book_text_hash
                              for _, beat, draft in passages) else 'older'
    return ChapterState(number, passages, where)


# The person's own changes

def _add(beat, text, origin, invented, plan_revision=None):
    beat.drafts.append(Draft(number=_version(beat) + 1, text=text, origin=origin, invented=invented,
                             plan_revision=beat.revision if plan_revision is None else plan_revision))


def save(story, key, text, version):
    beat = _beat(story, key)
    if version != _version(beat):
        raise store.Changed()
    text = store.clean(text, MAX_SAVED, 'This passage').replace('\r\n', '\n').strip()
    if text == (beat.drafts[-1].text if beat.drafts else ''):
        return
    _add(beat, text, 'person', beat.drafts[-1].invented if beat.drafts and text else [])


def bring_back(story, key, number, version):
    """Make an earlier version current again, as a new version, so nothing is lost either way."""
    beat = _beat(story, key)
    if version != _version(beat):
        raise store.Changed()
    found = next((draft for draft in beat.drafts if draft.number == number and draft.text), None)
    if found is None:
        raise store.NotFound('No such version')
    _add(beat, found.text, found.origin, found.invented, found.plan_revision)


# Asking for drafts

def submit(client, story_id, scope, expected=None):
    """Queue a run and return its id. A story has one run at a time."""
    passages = in_scope(scope)
    chosen = jobs.choose(client, expected)
    if chosen.draft_reason:
        raise jobs.NotReady(chosen.draft_reason)
    with store.changing(story_id) as story:
        running = active_run(story)
        if running:
            if running.scope == scope:
                return running.id
            raise store.Invalid('A draft is already being written. Wait for it or cancel it first.')
        if scope.startswith('beat:'):
            draft = current(_beat(story, passages[0].key))
            if draft and draft.origin == 'person':
                raise store.Invalid('You wrote or edited this passage, so the AI won’t change it. '
                                    'Empty it first if you want a new draft.')
        elif len(_texts(story).keys() & {passage.key for passage in passages}) == len(passages):
            raise store.Invalid('Every passage here is already drafted.')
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
        return story_id, run.scope


def _plan(story_id, run_id, ref, ask):
    """Suggest what happens in an empty beat. It stays a suggestion until the person keeps it."""
    with store.changing(story_id) as story:
        _going(story, run_id)
        item = store.find_item(story, ref)
        if store.asked_state(item) != 'missing':
            return
        prompt = intake.suggest_prompt(story, item, '')
    _, value = jobs.ask_twice(ask, intake.read_suggestion, intake.SUGGEST_SYSTEM, prompt, intake.SUGGEST_SCHEMA, 'suggest')
    with store.changing(story_id) as story:
        _going(story, run_id)
        if store.asked_state(store.find_item(story, ref)) == 'missing':
            store.apply_result(story, ref, value)


def _write(client, story_id, run_id, passage, again, ask):
    """Draft one passage unless it already has prose. ``again`` replaces what the AI wrote before."""
    with store.changing(story_id) as story:
        run = _going(story, run_id)
        if current(_beat(story, passage.key)) and not again:
            return
        run.current = passage.key
    jobs.announce(client, story_id)
    for beat in passage.beats:
        _plan(story_id, run_id, f'beat:{beat.key}', ask)
    with store.changing(story_id) as story:
        _going(story, run_id)
        beat = _beat(story, passage.key)
        version, revision, words = _version(beat), beat.revision, prose.target_words(story, passage)
        prompt = prose.request(story, passage, _texts(story), _invented(story))
    text, invented = jobs.ask_twice(ask, prose.read, prose.SYSTEM, prompt, prose.SCHEMA, 'draft', words)
    with store.changing(story_id) as story:
        _going(story, run_id)
        beat = _beat(story, passage.key)
        if _version(beat) == version:  # Otherwise the person wrote something first, and theirs stays.
            _add(beat, text, 'ai', invented, revision)


def perform(client, run_id, provider, worker, ask):
    """Work through a run's passages. Returns its story and how it ended."""
    try:
        claimed = _claim(client, run_id, provider, worker)
        if not claimed:
            return None, 'cancelled'
        story_id, scope = claimed
        for passage in in_scope(scope):
            _write(client, story_id, run_id, passage, scope.startswith('beat:'), ask)
        jobs._settle(run_id, 'complete')
        return story_id, 'complete'
    except Exception as error:
        state, message = jobs.explain(error)
        return jobs._settle(run_id, state, message), state
    finally:
        client.delete(jobs._cancel_key(run_id))


# The book

def put_in_book(story, number, agreed=''):
    """Write a finished chapter into the linked book.

    Raises InBook if the book already has text there, unless ``agreed`` is the
    hash of exactly that text. The text it replaces is kept beside it.
    """
    state = chapter_state(story, number)
    if state.done < len(state.passages):
        raise store.Invalid('Draft every passage in this chapter first.')
    link = books.find_book(story.id, story.book_author, story.book_title)
    if link.state != 'linked':
        raise books.BookError(link.message)
    text = '\n\n'.join(draft.text for _, _, draft in state.passages)
    with books.chapter_open(link, number) as chapter:
        existing = books.chapter_text(chapter)
        if existing and books.text_hash(existing) != agreed:
            raise InBook(existing)
        written = books.write_chapter(chapter, text)
    row = story.chapters[number - 1]
    row.book_text_hash, row.book_text_seen_at = books.text_hash(written), jobs._now()
    for _, beat, draft in state.passages:
        beat.book_text_hash = books.text_hash(draft.text)
        for inner in prose.PASSAGE[beat.key].inner:
            store.find_item(story, f'beat:{inner.key}').book_text_hash = None  # It has no text of its own.
