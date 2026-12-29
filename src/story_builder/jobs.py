"""Model work for StoryBuilder: one text request per job, done locally or by a hosted service.

A local job goes on the shared GPU queue. A hosted job goes on StoryBuilder's own
queue, so it never waits for the GPU or holds it. Each job keeps the provider it
was asked for; it never moves to the other one by itself.

PostgreSQL holds the job and its result; Redis only carries the work order. A
job is safe to deliver twice, can be cancelled while waiting or running, and is
thrown away if the person changed the item it was about in the meantime.
"""
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import json
import logging
from uuid import UUID, uuid4

from sqlalchemy import select

from artifact_editor.db import session_scope
from task_queue import (PRIORITY_QUEUE, STYLER_EVENTS, TAG_QUEUE, VIDEO_QUEUE, enqueue_task, remove_queued_job)

from . import catalog, intake, providers, steps, store, usage
from .models import ACTIVE_JOB_STATES, DraftRun, StoryJob

log = logging.getLogger(__name__)
ACTION = 'story_builder_llm'
EVENTS = 'story_builder_events'
READY_KEY = 'story_builder:worker-ready'
INSTANCE_KEY = 'gpu:worker-instance'
DRAFTS_KEY = 'story_builder:worker-drafts'  # Set like READY_KEY, by a GPU worker that can also draft.
VERSION = 4  # What this code can do for templates that name a ``worker`` version. 2: steps. 3: comedy. 4: scripts.
VERSION_KEY = 'story_builder:worker-version'  # "<instance>:<version>", set by a GPU worker from version 2 on.
HOSTED_KEY = 'story_builder:hosted-worker'  # What story_worker last said about itself. It expires if the worker dies.
HOSTED_QUEUE = 'story_builder_hosted_jobs'  # Job ids only.
# Training or a manual provider switch can hold the GPU for hours; the job simply waits.
WAIT = timedelta(hours=24)
LABELS = {'sort_intake': 'StoryBuilder: sort notes', 'suggest': 'StoryBuilder: suggest one part',
          'plan_season': 'StoryBuilder: plan a season', 'plan_part': 'StoryBuilder: plan an episode',
          'summary': 'StoryBuilder: sum up an episode', 'check': 'StoryBuilder: check continuity',
          'draft': 'StoryBuilder: draft', 'script': 'StoryBuilder: write a script'}
MAX_TOKENS = {'sort_intake': 8_000, 'suggest': 800, 'plan_season': 12_000, 'plan_part': 6_000, 'summary': 2_500,
              'check': 2_500, 'script': 12_000}
# Hosted models may think first, and that counts towards the same allowance.
HOSTED_MAX_TOKENS = {'sort_intake': 16_000, 'suggest': 4_000, 'plan_season': 24_000, 'plan_part': 12_000,
                     'summary': 7_000, 'check': 8_000, 'script': 22_000}
# Longer than every attempt of one hosted job together, so a job this old has lost its worker.
HOSTED_LONGEST = timedelta(minutes=30)
HOSTED_LOST = 'story_worker stopped before this finished. Try again.'
NOT_READY = 'Local AI is off until the GPU worker is restarted. You can fill in everything by hand.'


class NotReady(RuntimeError):
    pass


def redis_connection():
    import os
    import redis
    from redis.maint_notifications import MaintNotificationsConfig
    return redis.Redis(host=os.environ.get('REDIS_HOST', 'redis'), decode_responses=True, socket_timeout=10,
                       socket_connect_timeout=2,
                       maint_notifications_config=MaintNotificationsConfig(enabled=False))


def _now():
    return datetime.now(timezone.utc)


def _text(value):
    return value.decode() if isinstance(value, bytes) else value


def _cancel_key(job_id):
    return f'task_cancelled:{job_id}'


def announce(client, story_id):
    """Tell open pages to refresh, or every page if ``story_id`` is None. They read PostgreSQL."""
    try:
        client.publish(EVENTS, json.dumps({'story_id': story_id and str(story_id)}))
    except Exception:
        log.warning('Could not announce a StoryBuilder change', exc_info=True)


# Readiness

def ready(client):
    """True only if the GPU worker running now said it knows this action."""
    try:
        instance, announced = client.mget(INSTANCE_KEY, READY_KEY)
    except Exception:
        return False
    return bool(instance) and _text(instance) == _text(announced)


@dataclass(frozen=True)
class Help:
    """Which AI is chosen, and whether it can be used right now."""
    provider: str
    reason: str = ''  # Why it can't be used, in words for the page.
    host: str = ''
    model: str = ''
    spent: float = 0.0
    limit: float | None = None
    drafts: bool = False
    version: int = 1
    prices: tuple = ()  # The most to pay for a million tokens in and out, in US dollars.
    writes: str = ''  # Why it can't write this template's scripts, though it can do everything else.

    def within(self, shape):
        """The same help as it applies to one story's template."""
        if self.reason:
            return self
        if shape.worker <= self.version:
            if not shape.script or shape.script['worker'] <= self.version:
                return self
            return replace(self, writes=f'{self.provider.title()} AI can’t write scripts until {self.service} is restarted. '
                                        'Everything else works, and you can write a scene yourself.')
        return replace(self, reason=f'{self.provider.title()} AI can’t work on this template until '
                                    f'{self.service} is restarted. You can fill in everything by hand.')

    @property
    def service(self):
        return 'story_worker' if self.hosted else 'video_worker'

    @property
    def ready(self):
        return not self.reason

    @property
    def draft_reason(self):
        """A worker started before drafting existed can still sort and suggest."""
        if self.reason or self.drafts:
            return self.reason or self.writes
        return f'{self.provider.title()} AI can’t draft until {self.service} is restarted.'

    @property
    def hosted(self):
        return self.provider == 'hosted'


def ai_help(client):
    provider = store.provider()
    if provider == 'local':
        reason = '' if ready(client) else NOT_READY
        instance, version = _text(client.get(INSTANCE_KEY)), (_text(client.get(VERSION_KEY)) or '').rpartition(':')
        return Help(provider, reason, drafts=not reason and _text(client.get(DRAFTS_KEY)) == instance,
                    version=int(version[2]) if version[0] and version[0] == instance else 1)
    try:
        worker = json.loads(client.get(HOSTED_KEY) or '{}')
    except Exception:
        worker = {}
    spent, limit = float(usage.month_total()), worker.get('limit')
    if not worker:
        reason = f'Hosted AI isn’t running. {providers.SETUP} You can fill in everything by hand.'
    elif worker['problem']:
        reason = worker['problem']
    elif spent >= limit:
        reason = (f'Hosted AI has reached this month’s limit of ${limit:.2f}. '
                  'Raise STORY_HOSTED_MONTHLY_LIMIT_USD or switch to Local.')
    else:
        reason = ''
    return Help(provider, reason, worker.get('host', ''), worker.get('model', ''), spent, limit,
                worker.get('drafts', False), worker.get('version', 1), tuple(worker.get('prices', ())))


def announce_worker(client):
    """Called once by the GPU worker as it starts, after it has its instance id."""
    instance = _text(client.get(INSTANCE_KEY))
    if instance:
        client.set(READY_KEY, instance)
        client.set(DRAFTS_KEY, instance)
        client.set(VERSION_KEY, f'{instance}:{VERSION}')
        recover_interrupted(client)
        client.publish(EVENTS, json.dumps({'story_id': None}))  # Every open page shows its AI buttons again.


def recover_interrupted(client):
    """Fail jobs whose worker is gone, and queued jobs that waited past their deadline.

    Each provider has its own test, so a GPU worker restart never fails a hosted job.
    """
    instance, touched = _text(client.get(INSTANCE_KEY)), set()
    with session_scope() as db:
        for job in _active(db):
            if job.state == 'queued':
                lost = 'This waited a day without starting. Try again.' if job.deadline < _now() else ''
            elif job.provider == 'hosted':
                # A run reports after every passage, so a long one is not mistaken for a lost one.
                seen = job.updated_at if isinstance(job, DraftRun) else job.started_at
                lost = HOSTED_LOST if seen < _now() - HOSTED_LONGEST else ''
            else:
                lost = 'The GPU worker restarted before this finished. Try again.' if job.worker != instance else ''
            if lost:
                _finish(job, 'failed', lost)
                touched.add(job.story_id)
    for story_id in touched:
        announce(client, story_id)


def _active(db, *also):
    """Lock and return every unfinished job and draft run, oldest first."""
    found = [row for model in (StoryJob, DraftRun) for row in db.scalars(
        select(model).where(model.state.in_(ACTIVE_JOB_STATES), *(rule(model) for rule in also)).with_for_update())]
    return sorted(found, key=lambda row: row.created_at)


def _queue_name(job):
    """How a job is written in the hosted queue."""
    return f'draft:{job.id}' if isinstance(job, DraftRun) else str(job.id)


def recover_hosted(client, instance):
    """Called once by story_worker as it starts: settle what the last one left, and find waiting jobs."""
    touched = set()
    with session_scope() as db:
        listed, waiting = {_text(name) for name in client.lrange(HOSTED_QUEUE, 0, -1)}, []
        for job in _active(db, lambda model: model.provider == 'hosted'):
            if job.state == 'running' and job.worker != instance:
                _finish(job, 'failed', HOSTED_LOST)
                touched.add(job.story_id)
            elif job.state == 'queued' and _queue_name(job) not in listed:
                waiting.append(_queue_name(job))
    for name in waiting:
        client.lpush(HOSTED_QUEUE, name)
    for story_id in touched:
        announce(client, story_id)


def _finish(job, state, message=''):
    job.state, job.message, job.finished_at = state, message, _now()


# Asking for work

def choose(client, expected=None):
    """Return the AI to use now, or say why it can't be used.

    ``expected`` is the provider the page was showing. A page that is out of date
    must not send a story outside when its reader believed the work was local.
    """
    chosen = ai_help(client)
    if expected and expected != chosen.provider:
        raise store.Invalid(f'The AI was switched to {chosen.provider.title()} on another page. '
                            'Check that’s what you want, then try again.')
    if not chosen.ready:
        raise NotReady(chosen.reason)
    return chosen


def submit(client, story_id, kind, target='', expected=None):
    """Queue one job and return its id. Asking again while it waits returns the same job."""
    chosen = choose(client, expected)
    with store.changing(story_id) as story:
        allowed, items = chosen.within(catalog.of(story)), store.item_map(story)
        if not allowed.ready:
            raise NotReady(allowed.reason)
        refused = steps.refuse(story, kind, target)
        if refused:
            raise store.Invalid(refused)
        active = next((job for job in story.jobs if job.state in ACTIVE_JOB_STATES
                       and (job.kind, job.target) == (kind, target)), None)
        if active:
            return active.id
        revisions = {ref: item.revision for ref, item in items.items() if kind == 'sort_intake' or ref == target}
        job = StoryJob(id=uuid4(), kind=kind, target=target, state='queued', revisions=revisions,
                       deadline=_now() + WAIT, provider=chosen.provider)
        story.jobs.append(job)
        job_id = job.id
    enqueue(client, story_id, job_id, kind, chosen.hosted)
    return job_id


def enqueue(client, story_id, job_id, kind, hosted):
    """Hand committed work to its queue, so a worker never receives a job it cannot find."""
    task = {'action': ACTION, 'job_id': str(job_id), 'story_id': str(story_id), 'kind': kind,
            'operation': kind, 'provider': 'llama_context', 'priority': True, 'job_type': LABELS[kind]}
    try:
        if hosted:
            client.lpush(HOSTED_QUEUE, f'draft:{job_id}' if kind == 'draft' else str(job_id))
        else:
            enqueue_task(client, PRIORITY_QUEUE, task, event_channel=STYLER_EVENTS,
                         event={**task, 'state': 'job_queued'})
    except Exception as error:
        log.exception('Could not queue a StoryBuilder job')
        _settle(job_id, 'failed', 'The queue could not be reached. Try again.')
        raise store.Invalid('The queue could not be reached. Try again.') from error
    announce(client, story_id)


def _settle(job_id, state, message=''):
    """Finish a job that is still active; report the story it belongs to."""
    with session_scope() as db:
        job = next((row for model in (StoryJob, DraftRun) for row in db.scalars(
            select(model).where(model.id == UUID(str(job_id))).with_for_update())), None)
        if job is None:
            return None
        if job.state in ACTIVE_JOB_STATES:
            _finish(job, state, message)
        return job.story_id


def cancel(client, story_id, job_id):
    with store.changing(story_id) as story:
        job = next((job for job in story.jobs if str(job.id) == str(job_id)), None)
        if job is None:
            raise store.NotFound('No such job')
        if job.state in ('failed', 'discarded'):
            job.state = 'cancelled'  # The person dismissed the message.
        if job.state not in ACTIVE_JOB_STATES:
            return
        _finish(job, 'cancelled')
        hosted, name = job.provider == 'hosted', _queue_name(job)
    unqueue(client, job_id, name, hosted)
    announce(client, story_id)


def unqueue(client, job_id, name, hosted):
    try:
        # A running request watches this key; the committed row stops a queued one.
        client.set(_cancel_key(job_id), '1', ex=int(WAIT.total_seconds()))
        if hosted:
            client.lrem(HOSTED_QUEUE, 0, name)
        elif (remove_queued_job(client, str(job_id), PRIORITY_QUEUE, VIDEO_QUEUE, TAG_QUEUE) or {}).get(
                'state') == 'queue_removed':
            client.publish(STYLER_EVENTS, json.dumps({'state': 'queue_task_removed', 'job_id': str(job_id)}))
    except Exception:
        log.warning('A cancelled StoryBuilder job is still listed in the queue', exc_info=True)


def retry(client, story_id, job_id, expected=None):
    with store.reading(story_id) as story:
        job = next((job for job in story.jobs if str(job.id) == str(job_id)), None)
        if job is None:
            raise store.NotFound('No such job')
        kind, target = job.kind, job.target
    return submit(client, story_id, kind, target, expected)


def removed_from_queue(client, job_id):
    """The job was taken out through the shared queue panel."""
    story_id = _settle(job_id, 'cancelled')
    if story_id:
        announce(client, story_id)


# Doing the work

def _claim(job_id, provider, worker):
    """Take the job and return what to ask, or None if there is nothing to do."""
    with session_scope() as db:
        story_id = db.scalar(select(StoryJob.story_id).where(StoryJob.id == UUID(job_id)))
    if story_id is None:
        return None
    with store.changing(story_id) as story:
        job = next(job for job in story.jobs if str(job.id) == job_id)
        if job.provider != provider or job.state not in ACTIVE_JOB_STATES:
            return None
        if job.provider == 'hosted' and job.state != 'queued':
            return None  # Delivered twice. Running it again would pay twice.
        if steps.is_stale(story, job.kind, job.target, job.revisions):
            _finish(job, 'discarded', 'You changed this part first, so nothing was suggested.')
            return None
        refused = steps.refuse(story, job.kind, job.target)
        if refused:
            _finish(job, 'discarded', refused)
            return None
        job.state, job.worker, job.started_at = 'running', worker, _now()
        return story_id, job.kind, steps.request(story, job.kind, job.target, job.revisions)


def _apply(story_id, job_id, asked, result):
    with store.changing(story_id) as story:
        job = next((job for job in story.jobs if str(job.id) == job_id), None)
        if job is None or job.state != 'running':
            return 'cancelled'
        _finish(job, *asked.apply(story, result))
        return job.state


def ask_twice(ask, asked, kind, words=0):
    """Ask once more if the first answer can't be read."""
    for attempt in range(2):
        try:
            return asked.read(ask(asked.system, asked.prompt, asked.schema, kind, words))
        except intake.BadResult:
            if attempt:
                raise


def explain(error):
    """Return how a job ended and what to tell the person."""
    from cpu_queue import TaskCancelled
    if isinstance(error, TaskCancelled):
        return 'cancelled', ''
    if isinstance(error, intake.BadResult):
        log.warning('StoryBuilder could not read the model answer: %s', error)
        return 'failed', 'The AI’s answer couldn’t be read. Try again.'
    if isinstance(error, (providers.HostedError, catalog.TemplateError)):
        return 'failed', str(error)
    log.error('StoryBuilder job failed', exc_info=error)
    return 'failed', 'The AI couldn’t finish this. Try again.'


def _perform(client, job_id, provider, worker, ask):
    """Do one job and return its story and how it ended. Every failure is settled here."""
    try:
        claimed = _claim(job_id, provider, worker)
        if not claimed:
            return None, 'cancelled'
        story_id, kind, asked = claimed
        announce(client, story_id)
        return story_id, _apply(story_id, job_id, asked, ask_twice(ask, asked, kind))
    except Exception as error:
        state, message = explain(error)
        return _settle(job_id, state, message), state
    finally:
        client.delete(_cancel_key(job_id))


def _allowance(base, kind, words):
    """Tokens for an answer. English prose runs to about 1.4 tokens a word, and models overshoot."""
    return base[kind] if kind != 'draft' else base['suggest'] + 3 * words


def _worker_for(kind):
    from . import drafting
    return drafting.perform if kind == 'draft' else _perform


def run_job(client, task, complete=None):
    """GPU worker entry point. ``complete`` stands in for the model in tests."""
    from llama_inference import chat_completion, request_cancelled
    from styler.queue_history import publish_queue_event
    job_id, model = task['job_id'], complete or chat_completion
    event = {'job_id': job_id, 'action': ACTION, 'operation': task.get('operation'),
             'job_type': task.get('job_type') or LABELS.get(task.get('kind'), 'StoryBuilder')}

    def ask(system, prompt, schema, kind, words=0):
        return model(client, prompt, system_prompt=system, max_tokens=_allowance(MAX_TOKENS, kind, words),
                     response_format={'type': 'json_object', 'schema': schema},
                     thinking_budget_tokens=0, service='llama_context', label=LABELS[kind])
    token = request_cancelled.set(lambda: bool(client.exists(_cancel_key(job_id))))
    try:
        story_id, state = _worker_for(task.get('kind'))(
            client, job_id, 'local', _text(client.get(INSTANCE_KEY)), ask)
    finally:
        request_cancelled.reset(token)
    if state == 'cancelled':
        client.publish(STYLER_EVENTS, json.dumps({**event, 'state': 'queue_task_removed'}))
    else:
        # A discarded answer still used the GPU, so the queue records it as done.
        publish_queue_event(client, STYLER_EVENTS, {**event, 'state': 'failed' if state == 'failed' else 'complete'})
    announce(client, story_id or task.get('story_id'))


def run_hosted(client, name, settings, worker, **options):
    """story_worker entry point. ``options`` replace the HTTP client and the pause in tests."""
    from cpu_queue import TaskCancelled
    kind, _, job_id = _text(name).rpartition(':')

    def cancelled():
        if client.exists(_cancel_key(job_id)):
            raise TaskCancelled

    def ask(system, prompt, schema, kind, words=0):
        return providers.complete(settings, usage.Ledger(job_id), system, prompt, schema, kind,
                                  _allowance(HOSTED_MAX_TOKENS, kind, words), cancelled=cancelled, **options)
    story_id, state = _worker_for(kind)(client, job_id, 'hosted', worker, ask)
    log.info('Hosted job %s: %s', name, state)
    if story_id:
        announce(client, story_id)
