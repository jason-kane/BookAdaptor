"""Prop editing and image reference endpoints."""
import uuid

from flask import Blueprint, abort, g, render_template, request, send_from_directory

from artifact_editor.generation_feedback import generation_failure_message

from . import props

bp = Blueprint('props', __name__, template_folder='templates')


def panel(error='', active_tag=None, message=''):
    records = props.get_all_props(g.chapter)
    return render_template('props.html', chapter=g.chapter, props=records,
                           error=error, message=message, active_tag=active_tag, job_ids={tag: uuid.uuid4().hex for tag in records}, image_tags={tag for tag in records
                           if (props.directory(g.chapter) / f'{tag}.png').exists()})


@bp.route('/', methods=['GET', 'POST'])
def base():
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        if not name:
            return panel('Enter a prop name.'), 400
        records = props.get_all_props(g.chapter)
        tag = uuid.uuid4().hex
        records[tag] = {'name': name, 'description': request.form.get('description', '').strip(), 'alias': []}
        props.save_props(g.chapter, records)
        return panel(active_tag=tag)
    return panel()


@bp.route('/<tag>', methods=['POST'])
def update(tag):
    records = props.get_all_props(g.chapter)
    if tag not in records:
        abort(404)
    records[tag]['description'] = request.form.get('description', '').strip()
    name = request.form.get('name', '').strip()
    if not name:
        if request.args.get('autosave') == '1':
            return 'Enter a prop name.', 400
        return panel('Enter a prop name.'), 400
    records[tag]['name'] = name
    props.save_props(g.chapter, records)
    if request.args.get('autosave') == '1':
        return '', 200
    return panel(active_tag=tag)


@bp.route('/<tag>/aliases', methods=['POST'])
def aliases(tag):
    try:
        props.set_aliases(g.chapter, tag, request.form.get('aliases', '').splitlines())
        return 'Aliases saved.'
    except ValueError as exc:
        return str(exc), 400


@bp.route('/<tag>/merge', methods=['POST'])
def merge(tag):
    target_tag = request.form.get('target_tag', '')
    try:
        props.merge_props(g.chapter, tag, target_tag)
    except ValueError as exc:
        return panel(str(exc), active_tag=tag), 400
    return panel(active_tag=target_tag, message='Props merged. Names retained as aliases and scene references updated.')


@bp.route('/<tag>/image.png')
def image(tag):
    if tag not in props.get_all_props(g.chapter):
        abort(404)
    response = send_from_directory(props.directory(g.chapter), f'{tag}.png')
    response.headers['Cache-Control'] = 'no-cache'
    return response


@bp.route('/<tag>/generate_image', methods=['POST'])
def generate_image(tag):
    """Persist the request without depending on an available WebSocket slot."""
    from cpu_queue import connection
    from task_queue import enqueue_task, VIDEO_QUEUE, VIDEO_EVENTS
    from worker_startup import ensure_worker_services
    from artifact_editor.library.storage import guard_task
    from markupsafe import escape

    if tag not in props.get_all_props(g.chapter):
        abort(404)
    description = request.form.get('description', '').strip()
    try:
        job_id = uuid.UUID(request.form.get('job_id', '')).hex
    except ValueError:
        abort(400, 'A valid job ID is required.')
    if not description:
        abort(400, 'Enter a prop description before generating an image.')
    task = dict(action='prop_image', job_id=job_id, prop_tag=tag, description=description,
                author=g.chapter.author.name, title=g.chapter.title,
                chapter_number=int(g.chapter.number), language=g.chapter.language)
    guard_task(task)
    status = dict(task, state='queued', percent=0, message='Queued for prop image generation',
                  job_type='Prop image')
    status.pop('description')
    with connection() as client:
        enqueue_task(client, VIDEO_QUEUE, task, status_key=f'video_job:{job_id}',
                     status=status, event_channel=VIDEO_EVENTS, event=status,
                     submission_nonce=job_id)
    ensure_worker_services()
    with connection() as client:
        status = client.hgetall(f'video_job:{job_id}') or status
    return (f'<div id="video-progress-{job_id}" hx-swap-oob="outerHTML" role="status" '
            f'aria-live="polite" data-video-job="{job_id}" data-video-state="{escape(status["state"])}">'
            f'{escape(status["message"])}</div>')


@bp.route('/<tag>/generate_description', methods=['POST'])
def generate_description(tag):
    if tag not in props.get_all_props(g.chapter):
        abort(404)
    try:
        props.generate_description(g.chapter, tag, name=request.form.get('name'))
    except (RuntimeError, TimeoutError) as exc:
        return panel(generation_failure_message(exc), active_tag=tag)
    except ValueError as exc:
        return panel(str(exc), active_tag=tag)
    return panel(active_tag=tag)


@bp.route('/extract', methods=['POST'])
def extract():
    try:
        count = props.extract_props(g.chapter)
    except (RuntimeError, TimeoutError) as exc:
        return panel(generation_failure_message(exc))
    except ValueError as exc:
        return panel(str(exc))
    return panel(message=f'Added {count} new prop' + ('s.' if count != 1 else '.'))


@bp.route('/<tag>', methods=['DELETE'])
def delete(tag):
    try:
        props.delete_prop(g.chapter, tag)
    except KeyError:
        abort(404)
    return panel(message='Prop deleted.')


@bp.route('/<tag>/workflow')
def open_workflow(tag):
    from flask import redirect
    from artifact_editor.reference_images import open_reference_workflow
    prop = props.get_all_props(g.chapter).get(tag)
    if prop is None:
        abort(404)
    try:
        return redirect(open_reference_workflow('props', request.args.get('description', prop.get('description', ''))))
    except ValueError as exc:
        return str(exc), 400
