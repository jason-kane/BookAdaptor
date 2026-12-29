"""Pause supported chapter workflows at the render supervisor boundary."""
import json
import time

PAUSABLE = {'textoviva_one_shot', 'textoviva_six_shooter', 'textoviva_score'}
PREFIX = 'chapter_render:pause:'


def request_pause(client, job_id):
    from cpu_queue import RENDER_RUNNING, RENDER_PROCESSING

    if not isinstance(job_id, str) or not job_id or len(job_id) > 128:
        return dict(state='pause_rejected', message='Invalid job ID')
    raw = client.get(RENDER_RUNNING)
    candidates = ([raw] if raw else []) + client.lrange(RENDER_PROCESSING, 0, -1)
    task = next((json.loads(item) for item in candidates
                 if json.loads(item).get('job_id') == job_id), None)
    status = client.hgetall(f'video_job:{job_id}')
    if not task or task.get('action') not in PAUSABLE or status.get('state') != 'running':
        return dict(state='pause_rejected', job_id=job_id, message='This workflow is not running')
    client.set(PREFIX + job_id, '1')
    from websocket.server import publish_progress
    publish_progress(client, job_id, status.get('percent', 0), 'Pausing workflow…',
                     'pausing', task['action'])
    return dict(state='pause_requested', job_id=job_id)


def requested(client, task):
    return client.get(PREFIX + task['job_id']) == '1'


def finish_pause(client, task):
    """Record the pause after the coordinator and its local subprocesses have stopped."""
    from websocket.server import publish_progress
    from cpu_queue import cancel_dependents
    from artifact_editor.author.author import Author
    from artifact_editor.chapter.chapter import Chapter
    chapter = Chapter(Author(task['author']), task['title'], int(task['chapter_number']), task['language'])
    if task['action'] in {'textoviva_six_shooter', 'textoviva_score'}:
        from artifact_editor.chapter import six_shooter, director_loop
        state = six_shooter.read(chapter)
        if state.get('job_id') == task['job_id'] and state.get('status') != 'complete':
            loop = director_loop.read(chapter)
            if state.get('loop_id') == loop.get('id') and loop.get('status') in director_loop.ACTIVE:
                director_loop._update(chapter, loop['id'], status='paused', enabled=False,
                                      resume_preparation=loop.get('phase') == 'prepare',
                                      message='Paused by user. Resume from saved checkpoints.')
            state.update(status='paused', error=None)
            six_shooter.save(chapter, state)
    else:
        from artifact_editor.chapter import one_shot
        state = one_shot.read(chapter)
        if state.get('job_id') == task['job_id'] and state.get('status') != 'complete':
            state.update(status='paused')
            one_shot.save(chapter, state)
    cancel_dependents(client, task['job_id'])
    status = client.hgetall(f"video_job:{task['job_id']}")
    publish_progress(client, task['job_id'], status.get('percent', 0),
                     'Paused by user. Resume to continue saved work.', 'paused', task['action'])
    client.delete(PREFIX + task['job_id'])
