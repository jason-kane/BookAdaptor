"""Durable, user-controlled chapter Director preparation and processing loop."""
from datetime import datetime, timezone
import json
from pathlib import Path
import uuid

from filelock import FileLock

ACTIVE = {'queued', 'running', 'stopping'}


def _path(chapter):
    import const
    return Path(const.LIBRARY_DIR) / chapter.get_chapterdir() / chapter.language / 'director-loop.json'


def _lock(chapter):
    path = _path(chapter)
    path.parent.mkdir(parents=True, exist_ok=True)
    return FileLock(str(path.with_suffix('.lock')))


def read(chapter):
    try:
        return json.loads(_path(chapter).read_text())
    except FileNotFoundError:
        return {}


def _save(chapter, record):
    path = _path(chapter)
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        temporary.write_text(json.dumps(record, ensure_ascii=False, indent=2))
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return record


def _update(chapter, identity, **values):
    with _lock(chapter):
        record = read(chapter)
        if record.get('id') != identity:
            raise ValueError('This Director loop has been replaced.')
        record.update(values)
        return _save(chapter, record)


def start(chapter, importance=25, confidence=50, *, resume=False, rounds=None):
    if rounds is not None and (type(rounds) is not int or not 1 <= rounds <= 100):
        raise ValueError("Director rounds must be between 1 and 100.")
    for value in (importance, confidence):
        if type(value) is not int or not 0 <= value <= 100:
            raise ValueError('Loop thresholds must be integers from 0 to 100.')
    with _lock(chapter):
        current = read(chapter)
        if resume:
            if current.get('status') != 'paused':
                raise ValueError('Only a paused Director loop can be resumed.')
            current.update(status='queued', enabled=True, worker_job_id=uuid.uuid4().hex,
                           retry_count=current.get('retry_count', 0) + 1,
                           resumed_at=datetime.now(timezone.utc).isoformat(),
                           message=f"Resuming round {current.get('round', 1)} from its saved checkpoint",
                           finished_at=None, traceback=None, stopped_by_user=False)
            return _save(chapter, current), True
        if current.get('status') in ACTIVE:
            return current, False
        record = dict(id=uuid.uuid4().hex, status='queued', enabled=True, round=0,
                      importance_threshold=importance, confidence_threshold=confidence,
                      started_at=datetime.now(timezone.utc).isoformat(), finished_at=None,
                      worker_job_id=None, retry_count=0, phase=None, rounds=rounds,
                      message='Queued for Director loop', history=[])
        record['worker_job_id'] = record['id']
        return _save(chapter, record), True


def stop(chapter):
    from cpu_queue import connection, cancel_task

    with _lock(chapter):
        record = read(chapter)
        if record.get('status') not in ACTIVE:
            return record
        record.update(enabled=False, status='stopping',
                      resume_preparation=record.get('phase') == 'prepare',
                      stopped_by_user=True,
                      message='Stopping Director now; saved checkpoints are retained')
        _save(chapter, record)
        worker_job_id = record.get('worker_job_id') or record['id']
    # Do not hold the file lock while signalling the owning supervisor. It kills
    # only this coordinator's process group, retaining atomic on-disk checkpoints.
    with connection() as client:
        cancel_task(client, worker_job_id, allow_running=True)
    return status(chapter)


def submit(chapter, importance=25, confidence=50, *, resume=False):
    from cpu_queue import connection
    from task_queue import enqueue_task, VIDEO_QUEUE
    from worker_startup import ensure_worker_services
    from artifact_editor import directors
    directors.of(chapter).check_loop()
    record, created = start(chapter, importance, confidence, resume=resume)
    if record['status'] != 'queued':
        return record
    task = dict(action='chapter_director_loop', job_id=record['worker_job_id'], loop_id=record['id'],
                author=chapter.author.name, title=chapter.title, chapter_number=chapter.number,
                language=chapter.language, job_type='Director loop')
    try:
        with connection() as client:
            enqueue_task(client, VIDEO_QUEUE, task, status_key=f"video_job:{record['worker_job_id']}",
                         status=dict(task, state='queued', percent=0, message=record['message']),
                         submission_nonce=record['worker_job_id'])
        ensure_worker_services()
    except Exception as error:
        _update(chapter, record['id'], status='paused', enabled=False, message=f'Paused after failure: {error}',
                failed_task=record.get('phase') or 'queue submission',
                paused_at=datetime.now(timezone.utc).isoformat(), finished_at=None)
        raise
    return record


def status(chapter):
    record = read(chapter)
    if record.get('status') in ACTIVE:
        from bookadaptor_control import get_job_status
        job = get_job_status(record.get('worker_job_id') or record['id'])
        stopped = bool(record.get('stopped_by_user'))
        if job.get('state') in {'failed', 'cancelled', 'complete'} and (stopped or job.get('state') != 'complete'):
            return _update(chapter, record['id'], status='paused', enabled=False,
                           message=('Director stopped. Resume from the last saved checkpoint.' if stopped else
                                    f"Paused after failure: {job.get('message') or 'Director loop worker stopped.'}"),
                           failed_task=record.get('phase') or 'worker task',
                           resume_preparation=record.get('phase') == 'prepare',
                           paused_at=datetime.now(timezone.utc).isoformat(),
                           finished_at=datetime.now(timezone.utc).isoformat() if stopped else None)
    return record


def extend_completed(chapter, identity, rounds):
    """Append a single review without discarding completed rounds or their seeds."""
    with _lock(chapter):
        record = read(chapter)
        if (record.get('id') != identity or record.get('status') != 'complete'
                or record['round'] != rounds - 1 or len(record['history']) != rounds - 1):
            raise ValueError('The completed Director loop changed before the extra review.')
        record.update(status='queued', enabled=True, rounds=rounds, phase=None,
                      finished_at=None, worker_job_id=uuid.uuid4().hex)
        return _save(chapter, record)


def run(chapter, identity, progress=None):
    with FileLock(str(_path(chapter)) + '.run.lock', timeout=0):
        return _run(chapter, identity, progress)


def _run(chapter, identity, progress=None):
    from artifact_editor import llm as llm_client
    from .director import direct_chapter
    from .director_changes import start as start_changes, generate, decide, batch_importance, retry_failed
    advance = progress or (lambda percent, message: None)

    def active():
        state = read(chapter)
        return state.get('id') == identity and state.get('enabled', False)

    def pause_stopped():
        state = read(chapter)
        return _update(chapter, identity, status='paused', enabled=False,
                       resume_preparation=state.get('phase') == 'prepare',
                       stopped_by_user=True,
                       message='Director stopped. Resume from the last saved checkpoint.',
                       paused_at=datetime.now(timezone.utc).isoformat(),
                       finished_at=datetime.now(timezone.utc).isoformat())

    def finish(status, message):
        if not active():
            return pause_stopped()
        return _update(chapter, identity, status=status, enabled=False, phase=None, message=message,
                       finished_at=datetime.now(timezone.utc).isoformat())

    record = read(chapter)
    if record.get('id') != identity:
        raise ValueError('Unknown Director loop.')
    if record.get('status') not in ACTIVE:
        return record
    previous_generation_options = None
    generation_options_set = False
    try:
        while active():
            state = read(chapter)
            if not state.get('phase'):
                from .director_balance import reconcile_timing
                clock = reconcile_timing(chapter, state.get('audio_clock'), advance, active)
                if not active():
                    break
                _update(chapter, identity, audio_clock=clock)
            if record.get('rounds') and len(state.get('history', [])) >= record['rounds']:
                return finish('complete', f"Completed {record['rounds']} Director passes.")
            number = state['round'] if state.get('phase') else state['round'] + 1
            phase = state.get('phase') or 'prepare'
            seed = state.get('round_seed') if state.get('phase') else None
            if seed is None:
                used_seeds = {item.get('seed') for item in state.get('history', [])}
                seed = uuid.uuid4().int % (2**32)
                while seed in used_seeds:
                    seed = uuid.uuid4().int % (2**32)
            previous = llm_client.set_generation_options(seed, temperature=0.7)
            if not generation_options_set:
                previous_generation_options = previous
                generation_options_set = True
            chapter._director_llm_seed = seed
            _update(chapter, identity, status='running', round=number, phase=phase,
                    round_seed=seed,
                    message=f'Round {number}: ' + ('resuming the failed task' if state.get('retry_count') else 'preparing and reviewing the whole chapter'))
            if phase == 'prepare':
                advance(0, f'Director loop · Round {number} · Prepare and Review')
                # A new cycle bypasses cached review answers; a resume reuses
                # completed checkpoints and reruns the failed preparation step.
                chapter._director_fresh_review = True
                report = direct_chapter(
                    chapter, prepare_only=True, resume=bool(state.get('resume_preparation')),
                    retry_input_changes=True,
                    progress=lambda p, m: advance(p * .5, f'Round {number}: {m}'))
                if not active():
                    break
                chapter.load_xml(force=True)
                batch = batch_importance(chapter, report)
                _update(chapter, identity, phase='process', batch=batch,
                        resume_preparation=False, current_report_id=report.get('review_id'))
            else:
                batch = state.get('batch', {})
            if not batch['count']:
                if not record.get('rounds'):
                    return finish('complete', 'No eligible visual changes remain.')
                state = read(chapter)
                _update(chapter, identity, history=state['history'] + [dict(round=number, seed=seed, batch=batch)],
                        phase=None, current_changes_id=None, round_seed=None, resume_preparation=False)
                continue
            if (not record.get('rounds') and batch['average'] <= record['importance_threshold']
                    and batch['confidence_average'] is not None
                    and batch['confidence_average'] <= record['confidence_threshold']):
                return finish('complete', 'Both batch thresholds reached.')
            _update(chapter, identity, phase='process', message=f'Round {number}: processing and applying eligible changes')
            comparison_id = read(chapter).get('current_changes_id')
            comparison = None
            if comparison_id:
                from .director_changes import read as read_changes
                comparison = read_changes(chapter, comparison_id)
            if comparison and comparison.get('status') in {'failed', 'running'}:
                comparison = retry_failed(chapter, comparison_id)
            elif not comparison:
                comparison, _ = start_changes(chapter, fresh=True)
                _update(chapter, identity, current_changes_id=comparison['id'])
            comparison = generate(chapter, comparison['id'],
                                  progress=lambda p, m: advance(50 + p * .5, f'Round {number}: {m}'))
            if not active():
                return pause_stopped()
            for proposal in comparison['proposals']:
                if not active():
                    break
                if proposal['status'] == 'pending':
                    comparison = decide(chapter, comparison['id'], proposal['id'], 'approve', proposal['revision'],
                                        note=f'Automatically approved by Loop it · Round {number}.')
            if not active():
                return pause_stopped()
            try:
                from .director_media import changed_media, expand_dependencies
                round_media = {}
                for proposal in comparison.get('proposals', []):
                    intent = proposal.get('apply_intent')
                    if proposal.get('status') != 'approved' or not intent:
                        continue
                    for index, flags in changed_media(intent['before'], intent['after']).items():
                        prior = round_media.setdefault(index, {})
                        prior['image'] = prior.get('image', False) or flags.get('image', False)
                        prior['animation'] = prior.get('animation', False) or flags.get('animation', False)
                round_media = expand_dependencies(chapter, round_media)
                pending_rebuild = dict(images=sum(bool(flags.get('image')) for flags in round_media.values()),
                                       animations=sum(bool(flags.get('animation')) for flags in round_media.values()))
            except (ImportError, OSError, ValueError):
                pending_rebuild = None
            state = read(chapter)
            history = state['history'] + [dict(round=number, seed=seed, batch=batch, changes_id=comparison['id'],
                                                pending_rebuild=pending_rebuild)]
            _update(chapter, identity, history=history, phase=None, current_changes_id=None,
                    round_seed=None, resume_preparation=False, retry_count=0)
            if not active():
                break
            if not record.get('rounds') and not any(p['status'] == 'approved' for p in comparison['proposals']):
                return finish('complete', 'No eligible visual changes remain.')
        return pause_stopped()
    except Exception as error:
        import traceback
        state = read(chapter)
        if not state.get('enabled'):
            return pause_stopped()
        _update(chapter, identity, status='paused', enabled=False,
                message=f'Paused after failure in {state.get("phase") or "the current task"}: {error}. Resume to retry it.',
                failed_task=state.get('phase') or 'the current task',
                resume_preparation=state.get('phase') == 'prepare',
                traceback=traceback.format_exc(), paused_at=datetime.now(timezone.utc).isoformat(),
                finished_at=None)
        raise
    finally:
        chapter.__dict__.pop('_director_fresh_review', None)
        chapter.__dict__.pop('_director_llm_seed', None)
        if generation_options_set:
            llm_client.reset_generation_options(previous_generation_options)
