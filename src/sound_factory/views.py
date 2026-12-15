"""Top-level catalog editor and JSON API, hosted alongside Styler."""
import subprocess
import requests
from flask import Blueprint, request, render_template, jsonify, redirect, url_for, send_from_directory
import const
from .catalog import inventory, update, FIELDS
from artifact_editor.chapter.sound_effects import import_freesound, sound_path

bp = Blueprint('sound_factory', __name__, template_folder='templates')


def _error(error, status=400):
    if request.is_json:
        return jsonify(error=str(error)), status
    return render_template('sound_factory.html', sounds=inventory(const.SOUND_DIR),
                           fields=FIELDS, error=str(error),
                           source_url=request.form.get('source_url', '')), status


@bp.get('/')
def index():
    return render_template('sound_factory.html', sounds=inventory(const.SOUND_DIR), fields=FIELDS)


@bp.get('/api/sounds')
def sounds():
    return jsonify(sounds=inventory(const.SOUND_DIR))


@bp.get('/audio/<filename>')
def audio(filename):
    try:
        path = sound_path(const.SOUND_DIR, filename)
    except ValueError as error:
        return str(error), 404
    return send_from_directory(str(path.parent), path.name)


@bp.post('/api/sounds/import')
@bp.post('/import')
def import_sound():
    try:
        values = request.get_json() if request.is_json else request.form
        if values is None or not hasattr(values, 'get'):
            raise ValueError('Provide a metadata object')
        filename = import_freesound(const.SOUND_DIR, values.get('source_url', ''))
    except (ValueError, OSError, subprocess.SubprocessError, requests.RequestException) as error:
        return _error(error)
    if request.is_json:
        return jsonify(filename=filename), 201
    return redirect(url_for('.index', _anchor=filename))


@bp.patch('/api/sounds/<filename>')
@bp.post('/sounds/<filename>')
def edit(filename):
    try:
        values = request.get_json() if request.is_json else request.form
        if values is None or not hasattr(values, 'get'):
            raise ValueError('Provide a metadata object')
        # PATCH preserves fields omitted by the caller.
        if request.is_json:
            from artifact_editor.chapter.sound_effects import metadata
            values = dict(metadata(const.SOUND_DIR, filename), **values)
        sound = update(const.SOUND_DIR, filename, values)
    except (ValueError, OSError) as error:
        return _error(error)
    return jsonify(sound) if request.is_json else redirect(url_for('.index', _anchor=filename))


@bp.post('/api/sounds/generate')
@bp.post('/generate')
def generate_sound():
    from worker_client import call_worker
    from .stable_audio import parameters
    values = request.get_json() if request.is_json else request.form
    if not isinstance(values, dict):
        return _error('Provide a sound description and duration.')
    try:
        args = parameters(values.get('prompt'), values.get('duration', 5))
    except ValueError as error:
        return _error(error)
    try:
        filename = call_worker('stable_audio_3', **args)
    except (RuntimeError, OSError, TimeoutError) as error:
        return _error(error, 503)
    if request.is_json:
        return jsonify(filename=filename), 201
    return redirect(url_for('.index', _anchor=filename))
