"""Preparation estimates use comparable uncached timings and preserve round history."""
from datetime import datetime, timezone
import json
import sys
import uuid
from types import SimpleNamespace

import pytest

from test_director_changes import wizard, load
from test_chapter_director import director


def stamp(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat()


@pytest.fixture
def timing(wizard, monkeypatch):
    _, _, chapter, _, folder = wizard
    module = load('director_timing')
    loop = load('director_loop')
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director_loop', loop)
    return module, loop, chapter, folder


def query(folder, *, start, end=None, status='passed', cached=False, job='job', label='Director review · Image 3'):
    target = folder / 'query-sandbox' / (uuid.uuid4().hex + '.json')
    target.parent.mkdir(exist_ok=True)
    target.write_text(json.dumps(dict(label=label, job_id=job, created_at=stamp(start),
                                     updated_at=stamp(end) if end is not None else None,
                                     status=status, cached=cached, request=dict(model='model', max_tokens=2048))))


def test_step_eta_learns_comparable_successes_and_excludes_cache(timing):
    module, _, chapter, folder = timing
    query(folder, start=0, end=10)
    query(folder, start=20, end=40, label='Director review · Image 8')
    query(folder, start=40, end=41, cached=True)
    query(folder, start=50, end=100, label='Different task')
    query(folder, start=100, status='running')
    progress = dict(current=True, complete=False, steps=[dict(status='running')])
    result = module.step_eta(chapter, progress, now=105)
    assert result['samples'] == 2 and result['estimated_seconds'] == 15
    assert result['started_at'] == 100 and not result['overrun']
    late = module.step_eta(chapter, progress, now=125)
    assert late['overrun'] and late['estimated_seconds'] is None
    assert module.step_eta(chapter, dict(progress, complete=True), now=105) is None


def test_step_eta_without_history_is_learning(timing):
    module, _, chapter, folder = timing
    query(folder, start=100, status='running')
    result = module.step_eta(chapter, dict(current=True, steps=[dict(status='running')]), now=105)
    assert result['samples'] == 0 and result['estimated_seconds'] is None and not result['overrun']


def test_preparation_progress_keeps_running_estimate_fixed(timing):
    module, _, _, _ = timing
    progress = dict(current=True, complete=False, steps=[
        dict(key='outline', status='complete', duration_seconds=10),
        dict(key='metadata', status='complete', duration_seconds=30),
        dict(key='narrative:1', status='running', started_at=stamp(100), estimated_seconds=30),
    ])
    result = module.preparation_progress(progress, {'estimated_seconds': 20}, now=110)
    assert result['segments'] == module.preparation_progress(progress, {'estimated_seconds': 200}, now=1000)['segments']
    assert result['percent'] == pytest.approx(57.1428571429)
    assert result['completed_weight'] == 40.0
    assert result['total_weight'] == 70.0


def test_preparation_progress_stays_fixed_when_paused_and_stops_at_last_checkpoint(timing):
    module, _, _, _ = timing
    progress = dict(current=True, complete=False, steps=[
        dict(key='outline', status='complete', duration_seconds=20),
        dict(key='metadata', status='failed', duration_seconds=40, estimated_seconds=40),
    ])
    first = module.preparation_progress(progress, now=100)
    later = module.preparation_progress(progress, now=10000)
    assert first == later
    assert first['percent'] == pytest.approx(33.3333333333)
    assert module.preparation_progress(dict(progress, current=False), now=10000)['percent'] == 0


def test_round_times_are_saved_and_survive_refresh(timing, monkeypatch):
    module, loop, chapter, folder = timing
    monkeypatch.setattr(module.time, 'time', lambda: 180)
    record, _ = loop.start(chapter)
    record.update(started_at=stamp(100), status='running', round=3, phase='process',
                  batch=dict(average=10, confidence_average=95))
    for number, end in [(1, 130), (2, 170)]:
        identity = uuid.uuid4().hex
        target = folder / 'director-changes' / (identity + '.json')
        target.parent.mkdir(exist_ok=True)
        target.write_text(json.dumps(dict(updated_at=stamp(end + 1), proposals=[dict(decided_at=stamp(end))])))
        record['history'].append(dict(round=number, changes_id=identity,
                                      batch=dict(average=60 if number == 1 else 20,
                                                 confidence_average=70 if number == 1 else 80)))
    (folder / 'director-loop-times.json').write_text(json.dumps({record['id']: {
        '1': dict(round=1, started_at=100, finished_at=130, seconds=30, relevance_average=40)}}))
    loop._save(chapter, record)
    times = module.loop_times(chapter)
    assert [row['seconds'] for row in times['history']] == [30, 40]
    assert times['current_round'] == 3 and times['started_at'] == 170
    assert [row['importance_average'] for row in times['history']] == [60.0, 20.0]
    assert all('relevance_average' not in row for row in times['history'])
    assert [row['confidence_average'] for row in times['history']] == [70, 80]
    assert times['current']['importance_average'] == 10.0
    assert times['current']['confidence_average'] == 95
    assert [point['round'] for point in times['chart']['points']] == [1, 2, 3]
    assert 'M ' in times['chart']['time_path'] and 'L ' in times['chart']['time_path']
    assert [point['importance_value'] for point in times['chart']['points']] == [60.0, 20.0, 10.0]
    assert (folder / 'director-loop-times.json').is_file()
    assert module.loop_times(chapter) == times
    record.update(status='complete', finished_at=stamp(200))
    loop._save(chapter, record)
    finished = module.loop_times(chapter)
    assert [row['seconds'] for row in finished['history']] == [30, 40, 30]
    assert finished['history'][-1]['importance_average'] == 10.0
    assert finished['current_round'] is None


def test_round_rebuild_counts_are_per_round_not_cumulative(timing, monkeypatch):
    module, loop, chapter, folder = timing

    def changed_media(before, after):
        return {after['index']: {'image': after['image'], 'animation': after['animation']}}

    media = SimpleNamespace(changed_media=changed_media, expand_dependencies=lambda chapter, pending: pending)
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director_media', media)
    record, _ = loop.start(chapter)
    record.update(started_at=stamp(100), status='complete', round=2, finished_at=stamp(130))
    for number, after in [(1, dict(index='31', image=True, animation=False)),
                          (2, dict(index='32', image=False, animation=True))]:
        identity = uuid.uuid4().hex
        target = folder / 'director-changes' / (identity + '.json')
        target.parent.mkdir(exist_ok=True)
        target.write_text(json.dumps(dict(updated_at=stamp(110 + number), proposals=[dict(
            status='approved', decided_at=stamp(110 + number),
            apply_intent=dict(before={}, after=after))])))
        record['history'].append(dict(round=number, changes_id=identity,
                                      batch=dict(average=50, confidence_average=60)))
    loop._save(chapter, record)

    times = module.loop_times(chapter)

    assert [row['pending_rebuild'] for row in times['history']] == [
        dict(images=1, animations=0), dict(images=0, animations=1)]


def test_preparation_step_widths_match_duration_shares_even_when_complete(timing):
    module, _, _, _ = timing
    progress = dict(current=True, complete=True, steps=[
        dict(key='outline', label='Outline', status='complete', duration_seconds=10),
        dict(key='metadata', label='Metadata', status='complete', duration_seconds=80),
        dict(key='coverage', label='Coverage', status='complete', duration_seconds=10),
    ])
    result = module.preparation_progress(progress)
    assert [segment['percent'] for segment in result['segments']] == [10, 80, 10]
    assert result['percent'] == 100
    from jinja2 import Environment, FileSystemLoader
    from pathlib import Path
    from bs4 import BeautifulSoup
    env = Environment(loader=FileSystemLoader(Path(__file__).parents[1] / 'src/artifact_editor/chapter/templates'))
    html = env.get_template('chapter_director_progress.html').render(
        saved_progress=progress, preparation_progress=result, step_eta=None, loop_times=None,
        batch_importance={}, url_for=lambda name: '/' + name)
    segments = BeautifulSoup(html, 'html.parser').select('[data-preparation-step]')
    assert [float(segment['data-duration-share']) for segment in segments] == [10, 80, 10]
    assert 'flex:0 0 80.0%' in segments[1]['style']


def test_planned_boxes_exist_before_start_and_only_resize_on_completion(timing):
    module, _, _, _ = timing
    steps = [dict(key='first', label='First', estimated_seconds=20, status='pending'),
             dict(key='second', label='Second', estimated_seconds=80, status='pending')]
    progress = dict(current=False, query_slots=True, steps=steps)
    ready = module.preparation_progress(progress)
    assert [s['percent'] for s in ready['segments']] == [20, 80]
    steps[0]['status'] = 'running'
    assert module.preparation_progress(progress, {'estimated_seconds': 900}, now=1000) == ready
    steps[0].update(status='complete', duration_seconds=40)
    progress['current'] = True
    finished = module.preparation_progress(progress)
    assert [s['seconds'] for s in finished['segments']] == [40, 80]
    assert [s['status'] for s in finished['segments']] == ['complete', 'pending']
    assert finished['percent'] == pytest.approx(100 / 3)



def test_each_completed_eta_operation_fills_one_box_and_marks_phase(timing):
    module, _, chapter, folder = timing
    import sys
    plan = [dict(label='First', estimated_seconds=20), dict(label='Second', estimated_seconds=80)]
    record = dict(prepared_at=stamp(100), query_plan=plan, steps=[dict(
        key='outline', label='Plot analyzed', status='complete', finished_at=stamp(111))])
    (folder / 'director-progress.json').write_text(json.dumps(record))
    query(folder, start=100, end=110, label='First operation')
    query(folder, start=120, status='running', label='Second operation')
    progress = dict(current=True, complete=False)
    snapshot = module.preparation_query_snapshot(chapter, progress)
    result = module.preparation_progress(snapshot, {'estimated_seconds': 1000}, now=10000)
    assert [s['status'] for s in result['segments']] == ['complete', 'pending']
    assert [s['seconds'] for s in result['segments']] == [10, 80]
    assert result['segments'][0]['milestones'] == ['Plot analyzed']
    assert result['segments'][1]['milestones'] == []
    assert module.preparation_progress(snapshot, {'estimated_seconds': 1}, now=130)['segments'] == result['segments']
    saved_plan = json.loads((folder / 'director-preparation-plan.json').read_text())['plan']
    for path in (folder / 'query-sandbox').glob('*.json'):
        row = json.loads(path.read_text())
        if row['label'] == 'Second operation':
            row.update(status='passed', updated_at=stamp(150))
            path.write_text(json.dumps(row))
    next_snapshot = module.preparation_query_snapshot(chapter, progress)
    next_result = module.preparation_progress(next_snapshot, now=151)
    assert len(next_result['segments']) == 2
    assert [s['status'] for s in next_result['segments']] == ['complete', 'complete']
    assert [s['seconds'] for s in next_result['segments']] == [10, 30]
    assert json.loads((folder / 'director-preparation-plan.json').read_text())['plan'] == saved_plan


def test_preparation_eta_sums_remaining_estimates_without_changing_boxes(timing):
    module, _, _, _ = timing
    progress = dict(current=True, query_slots=True, steps=[
        dict(key='done', status='complete', estimated_seconds=30, duration_seconds=50),
        dict(key='running', status='pending', started_at=100, estimated_seconds=20),
        dict(key='waiting', status='pending', estimated_seconds=80),
    ])
    result = module.preparation_progress(progress, now=110)
    assert result['remaining_seconds'] == 90
    assert result['remaining_label'] == '00:01:30'
    later = module.preparation_progress(progress, now=125)
    assert later['remaining_seconds'] == 80
    assert later['segments'] == result['segments']
    assert module.preparation_progress(dict(progress, complete=True), now=125)['remaining_seconds'] == 0
