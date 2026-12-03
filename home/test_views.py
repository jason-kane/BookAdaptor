"""Home test controls and immutable report URLs; no arbitrary commands or paths."""
import subprocess
from flask import Blueprint, abort, jsonify, redirect, render_template, request, send_file, url_for

from . import test_runs

bp = Blueprint('tests', __name__, url_prefix='/tests')


@bp.after_request
def no_stale_status(response):
    response.headers['Cache-Control'] = 'no-store'
    return response


@bp.get('/')
def index():
    return render_template('tests.html')


@bp.get('/<kind>/status')
def status(kind):
    try:
        data = test_runs.snapshot(kind)
        for key in ('current', 'latest'):
            if data[key]:
                data[key]['result_url'] = url_for('.result', kind=kind, run_id=data[key]['id'])
        if data['current']:
            data['log'] = test_runs.log_tail(kind, data['current']['id'])
        return jsonify(data)
    except ValueError:
        abort(404)
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        return jsonify(error=str(error)), 503


@bp.post('/<kind>/run')
def run(kind):
    if kind not in test_runs.SUITES:
        abort(404)
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or set(payload) - {'profile'}:
        return jsonify(error='Choose a supported suite and profile.'), 400
    try:
        record, created = test_runs.start(kind, payload.get('profile', 'full'))
        return jsonify(run=record, created=created), 202 if created else 200
    except ValueError as error:
        return jsonify(error=str(error)), 400
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        return jsonify(error=str(error)), 503


@bp.get('/<kind>/latest')
def latest(kind):
    try:
        data = test_runs.snapshot(kind)['latest']
    except ValueError:
        abort(404)
    if not data:
        return render_template('test_result.html', kind=kind, record=None, cases=[], log=''), 200
    return redirect(url_for('.result', kind=kind, run_id=data['id']))


@bp.get('/<kind>/runs/<run_id>/')
def result(kind, run_id):
    try:
        record = test_runs.run_record(kind, run_id)
        directory = test_runs.suite_dir(kind) / run_id
        summary = test_runs.read(directory / 'summary.json') or {}
        return render_template('test_result.html', kind=kind, record=record,
                               cases=summary.get('cases', []), log=test_runs.log_tail(kind, run_id),
                               report=(directory / 'report/index.html').is_file(),
                               coverage=(directory / 'coverage/index.html').is_file())
    except (ValueError, FileNotFoundError):
        abort(404)


@bp.get('/<kind>/runs/<run_id>/files/<path:filename>')
def files(kind, run_id, filename):
    try:
        test_runs.run_record(kind, run_id)
        directory = (test_runs.suite_dir(kind) / run_id).resolve()
        target = (directory / filename).resolve()
        if not target.is_relative_to(directory) or not target.is_file():
            abort(404)
        return send_file(target, conditional=True,
                         mimetype='text/plain' if target.suffix == '.log' else None)
    except (ValueError, FileNotFoundError):
        abort(404)
