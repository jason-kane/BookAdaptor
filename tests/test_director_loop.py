"""Director loops repeat whole-chapter reviews and honor durable stop requests."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock, MagicMock
import sys

import pytest
from jinja2 import Environment, FileSystemLoader

from test_director_changes import wizard, load, ROOT
from test_chapter_director import director


@pytest.fixture
def loop(wizard, monkeypatch):
    changes, core, chapter, _, _ = wizard
    generation_seeds = []
    llm_client = sys.modules['artifact_editor'].llm
    monkeypatch.setattr(llm_client, 'set_generation_options',
                        lambda seed, temperature=0.7: generation_seeds.append(seed) or None, raising=False)
    monkeypatch.setattr(llm_client, 'reset_generation_options', lambda previous: None, raising=False)
    module = load('director_loop')
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director_balance',
                        SimpleNamespace(reconcile_timing=Mock(return_value={})))
    import cpu_queue
    client = MagicMock()
    monkeypatch.setattr(cpu_queue, 'connection', lambda: client)
    monkeypatch.setattr(cpu_queue, 'cancel_task', Mock(return_value={'state': 'cpu_cancelling'}))
    monkeypatch.setitem(sys.modules, 'bookadaptor_control', SimpleNamespace(
        get_job_status=Mock(return_value={'state': 'running'})))
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director_changes', changes)
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director', core)
    prepare = Mock(return_value={'review_id': 'review'})
    monkeypatch.setattr(core, 'direct_chapter', prepare)
    batch = Mock(side_effect=[dict(count=1, average=60, confidence_average=70),
                              dict(count=0, average=None, confidence_average=None)])
    monkeypatch.setattr(changes, 'batch_importance', batch)
    comparison = dict(id='comparison', proposals=[dict(id='proposal', revision=0, status='pending')])
    monkeypatch.setattr(changes, 'start', Mock(return_value=(comparison, True)))
    generate = Mock(return_value=comparison)
    monkeypatch.setattr(changes, 'generate', generate)
    def apply(*args, **kwargs):
        comparison['proposals'][0]['status'] = 'approved'
        return comparison
    decide = Mock(side_effect=apply)
    monkeypatch.setattr(changes, 'decide', decide)
    chapter._test_generation_seeds = generation_seeds
    return module, chapter, prepare, batch, generate, decide


def test_loop_repeats_preparation_processing_and_stops_when_empty(loop):
    module, chapter, prepare, _, generate, decide = loop
    record, created = module.start(chapter)
    assert created
    assert module.start(chapter)[1] is False
    result = module.run(chapter, record['id'])
    assert result['status'] == 'complete' and not result['enabled']
    assert result['round'] == 2 and len(result['history']) == 1
    assert prepare.call_count == 2
    assert all(c.kwargs['resume'] is False and c.kwargs['prepare_only'] for c in prepare.call_args_list)
    assert generate.call_count == 1 and decide.call_count == 1
    assert 'Loop it' in decide.call_args.kwargs['note']
    assert result['finished_at'] and result['started_at']
    assert not hasattr(chapter, '_director_fresh_review')
    assert len(chapter._test_generation_seeds) == 2
    assert len(set(chapter._test_generation_seeds)) == 2
    assert result['history'][0]['seed'] == chapter._test_generation_seeds[0]
    assert not hasattr(chapter, '_director_llm_seed')


def test_both_thresholds_stop_before_applying_changes(loop):
    module, chapter, prepare, batch, generate, _ = loop
    batch.side_effect = None
    batch.return_value = dict(count=2, average=25, confidence_average=50)
    record, _ = module.start(chapter)
    result = module.run(chapter, record['id'])
    assert result['message'] == 'Both batch thresholds reached.'
    generate.assert_not_called()
    prepare.assert_called_once()


@pytest.mark.parametrize('importance,confidence', [(26, 50), (25, 51)])
def test_one_threshold_is_insufficient(loop, importance, confidence):
    module, chapter, _, batch, generate, _ = loop
    batch.side_effect = [dict(count=1, average=importance, confidence_average=confidence),
                         dict(count=0, average=None, confidence_average=None)]
    record, _ = module.start(chapter)
    module.run(chapter, record['id'])
    generate.assert_called_once()


def test_stop_before_execution_does_no_inference(loop):
    module, chapter, prepare, _, generate, _ = loop
    record, _ = module.start(chapter)
    module.stop(chapter)
    result = module.run(chapter, record['id'])
    assert result['status'] == 'paused'
    prepare.assert_not_called()
    generate.assert_not_called()
    assert module.run(chapter, record['id']) == result


def test_stop_during_preparation_prevents_processing(loop):
    module, chapter, prepare, _, generate, _ = loop
    record, _ = module.start(chapter)
    prepare.side_effect = lambda *a, **k: module.stop(chapter)
    assert module.run(chapter, record['id'])['status'] == 'paused'
    generate.assert_not_called()


def test_failure_pauses_and_allows_a_new_loop(loop):
    module, chapter, prepare, _, _, _ = loop
    record, _ = module.start(chapter)
    prepare.side_effect = ValueError('Unsupported source citation')
    with pytest.raises(ValueError, match='citation'):
        module.run(chapter, record['id'])
    state = module.read(chapter)
    assert state['status'] == 'paused' and not state['enabled']
    assert 'ValueError' in state['traceback'] and state['paused_at'] and not state['finished_at']
    new, created = module.start(chapter)
    assert created and new['id'] != record['id']


def test_resume_reuses_loop_identity_and_retries_failed_preparation_checkpoint(loop):
    module, chapter, prepare, _, generate, _ = loop
    seen_resume = []
    def prepare_once(*args, **kwargs):
        seen_resume.append(kwargs['resume'])
        if len(seen_resume) == 1:
            raise ValueError('Transient review failure')
        return {'review_id': 'review'}
    prepare.side_effect = prepare_once
    record, _ = module.start(chapter)
    with pytest.raises(ValueError, match='Transient'):
        module.run(chapter, record['id'])
    paused = module.read(chapter)
    assert paused['status'] == 'paused' and paused['phase'] == 'prepare'
    resumed, created = module.start(chapter, resume=True)
    assert created and resumed['id'] == record['id']
    assert resumed['worker_job_id'] != record['worker_job_id']
    assert resumed['retry_count'] == 1 and resumed['enabled']
    result = module.run(chapter, record['id'])
    assert result['status'] == 'complete'
    assert result['round'] == 2
    assert seen_resume == [False, True, False]
    generate.assert_called_once()


@pytest.mark.parametrize('importance,confidence', [(-1, 50), (25, 101), (True, 50)])
def test_threshold_validation(loop, importance, confidence):
    module, chapter, *_ = loop
    with pytest.raises(ValueError, match='thresholds'):
        module.start(chapter, importance, confidence)


def test_loop_button_stop_and_timer_survive_page_reload():
    env = Environment(loader=FileSystemLoader(ROOT / 'templates'), autoescape=True)
    template = env.get_template('chapter_director_loop.html')
    render = lambda state: template.render(director_loop=state, can_process_changes=True,
                                           url_for=lambda name: '/' + name)
    initial = render({})
    assert 'Loop it</wa-button>' in initial and 'Loop Once</wa-button>' in initial
    assert 'name="importance_threshold"' in initial and 'value="25"' in initial
    assert 'data-director-loop-timer' in initial
    active = render(dict(status='running', started_at='2026-12-04T23:00:00+00:00', round=3))
    assert 'Stop Loop it' in active and 'every 3s' in active
    assert 'data-started-at="2026-12-04T23:00:00+00:00"' in active
    assert 'Round 3' not in active  # Round appears with the saved status message.
    paused = render(dict(status='paused', started_at='2026-12-04T23:00:00+00:00', round=3,
                         message='Paused after failure in prepare'))
    assert 'Resume Loop it' in paused and 'Paused after failure in prepare' in paused


def test_preparation_history_control_is_under_the_current_step_eta_bar():
    env = Environment(loader=FileSystemLoader(ROOT / 'templates'), autoescape=True)
    template = env.get_template('chapter_director_progress.html')
    html = template.render(saved_progress=None, step_eta=None, loop_times=None,
                           batch_importance={}, url_for=lambda name: '/' + name)
    assert html.index('id="director-preparation-progress"') < html.index('data-step-eta-bar')
    assert html.index('data-step-eta-bar') < html.index('data-director-message-history')
    assert html.index('data-director-message-history') < html.index('data-step-eta-text')


def test_loop_times_renders_dual_axis_round_chart():
    env = Environment(loader=FileSystemLoader(ROOT / 'templates'), autoescape=True)
    template = env.get_template('chapter_director_progress.html')
    timing = load('director_timing')
    rows = [dict(round=1, seconds=42, importance_average=70, confidence_average=55,
                 pending_rebuild=dict(images=18, animations=20)),
            dict(round=2, seconds=60, importance_average=80, confidence_average=65,
                 pending_rebuild=dict(images=25, animations=25), current=True)]
    chart = timing._loop_chart(rows)
    html = template.render(saved_progress=None, step_eta=None,
                           loop_times=dict(history=rows[:1], current=rows[1], current_round=2,
                                           started_at='2026-12-04T23:00:00+00:00', chart=chart),
                           batch_importance={}, url_for=lambda name: '/' + name)
    assert 'Line graph of time required per round' in html
    assert 'viewBox="0 0 1600 300"' in html and 'width:100%;height:auto' in html
    assert 'rotate(-90' not in html and 'Average score / 100</text>' not in html
    assert 'Importance · right scale' in html
    assert 'Confidence average · right scale' in html
    assert '25 images, 25 animations' in html
    assert '<th scope="col">Pending rebuild</th>' in html
    assert len(chart['points'][1]['image_squares']) == 25
    assert len(chart['points'][1]['animation_squares']) == 25
    assert all(square['size'] > 0 for square in chart['points'][1]['image_squares'])
    assert all(square['size'] <= 26 for square in chart['points'][1]['image_squares'])
    image_row = chart['points'][1]['image_squares']
    animation_row = chart['points'][1]['animation_squares']
    square_center = image_row[0]['x'] + (image_row[-1]['x'] - image_row[0]['x'] + image_row[0]['size']) / 2
    assert square_center == pytest.approx(chart['points'][1]['x'])
    loop_width = chart['right'] - chart['left']
    assert image_row[-1]['x'] + image_row[-1]['size'] - image_row[0]['x'] <= loop_width
    assert animation_row[0]['y'] == 271 and image_row[0]['y'] == 245
    assert '<path d="M ' in html and '>Round values</caption>' in html


def test_stop_signals_active_supervisor_and_preserves_preparation_checkpoint(loop):
    import cpu_queue
    module, chapter, prepare, *_ = loop
    record, _ = module.start(chapter)
    module._update(chapter, record['id'], status='running', phase='prepare', round=3,
                   round_seed=123, history=[{'round': 2}])
    stopped = module.stop(chapter)
    cpu_queue.cancel_task.assert_called_once()
    assert cpu_queue.cancel_task.call_args.args[1] == record['worker_job_id']
    assert cpu_queue.cancel_task.call_args.kwargs == {'allow_running': True}
    assert stopped['status'] == 'stopping' and not stopped['enabled']
    assert stopped['phase'] == 'prepare' and stopped['resume_preparation']
    assert stopped['round_seed'] == 123 and stopped['history'] == [{'round': 2}]
    prepare.assert_not_called()
    with pytest.raises(ValueError, match='paused'):
        module.start(chapter, resume=True)
    sys.modules['bookadaptor_control'].get_job_status.return_value = {'state': 'cancelled'}
    paused = module.status(chapter)
    assert paused['status'] == 'paused' and paused['finished_at']
    assert 'failure' not in paused['message']
    resumed, _ = module.start(chapter, resume=True)
    assert resumed['id'] == record['id'] and resumed['round_seed'] == 123
    assert resumed['resume_preparation'] and resumed['history'] == [{'round': 2}]
    assert resumed['worker_job_id'] != record['worker_job_id']


def test_stop_during_prepare_resumes_same_round_seed_and_completed_steps(loop):
    module, chapter, prepare, _, generate, _ = loop
    record, _ = module.start(chapter)
    prepare.side_effect = lambda *a, **k: module.stop(chapter)
    paused = module.run(chapter, record['id'])
    seed = paused['round_seed']
    assert paused['phase'] == 'prepare' and paused['resume_preparation']
    prepare.side_effect = None
    module.start(chapter, resume=True)
    module.run(chapter, record['id'])
    assert prepare.call_args_list[1].kwargs['resume'] is True
    assert chapter._test_generation_seeds[:2] == [seed, seed]
    generate.assert_called_once()


def test_stop_after_comparison_retains_comparison_and_unapplied_decisions(loop, monkeypatch):
    module, chapter, prepare, batch, generate, decide = loop
    changes = sys.modules['artifact_editor.chapter.director_changes']
    record, _ = module.start(chapter)
    comparison = changes.start.return_value[0]
    def interrupted(*args, **kwargs):
        module.stop(chapter)
        return comparison
    generate.side_effect = interrupted
    paused = module.run(chapter, record['id'])
    assert paused['status'] == 'paused' and paused['phase'] == 'process'
    assert paused['current_changes_id'] == comparison['id']
    assert paused['history'] == []
    decide.assert_not_called()
    monkeypatch.setattr(changes, 'read', Mock(return_value=comparison))
    module.start(chapter, resume=True)
    generate.side_effect = None
    module.run(chapter, record['id'])
    assert changes.start.call_count == 1
    assert prepare.call_count == 2  # interrupted round is reused; only the next round prepares anew
    decide.assert_called_once()


def test_resume_recovers_a_comparison_interrupted_while_generating(loop, monkeypatch):
    module, chapter, _, _, generate, _ = loop
    changes = sys.modules['artifact_editor.chapter.director_changes']
    record, _ = module.start(chapter)
    module._update(chapter, record['id'], status='paused', enabled=False, round=1,
                   phase='process', round_seed=42, current_changes_id='comparison',
                   batch=dict(count=1, average=60, confidence_average=70))
    comparison = changes.start.return_value[0]
    monkeypatch.setattr(changes, 'read', Mock(return_value={**comparison, 'status': 'running'}))
    retry = Mock(return_value=comparison)
    monkeypatch.setattr(changes, 'retry_failed', retry)
    # The next round immediately completes.
    sys.modules['artifact_editor.chapter.director_changes'].batch_importance.side_effect = [dict(count=0)]
    module.start(chapter, resume=True)
    module.run(chapter, record['id'])
    retry.assert_called_once_with(chapter, 'comparison')
    generate.assert_called_once_with(chapter, 'comparison', progress=generate.call_args.kwargs['progress'])


def test_fixed_six_rounds_do_not_stop_on_empty_review(loop):
    module, chapter, prepare, batch, generate, _ = loop
    batch.side_effect = None
    batch.return_value = dict(count=0, average=None, confidence_average=None)
    record, _ = module.start(chapter, rounds=6)
    result = module.run(chapter, record['id'])
    assert result['status'] == 'complete'
    assert result['round'] == prepare.call_count == 6
    assert len(result['history']) == 6
    assert len(set(chapter._test_generation_seeds)) == 6
    generate.assert_not_called()


def test_fixed_six_rounds_resume_failed_pass_without_repeating_completed_passes(loop):
    module, chapter, prepare, batch, _, _ = loop
    batch.side_effect = None
    batch.return_value = dict(count=0, average=None, confidence_average=None)
    calls = []
    def review(*args, **kwargs):
        calls.append(kwargs['resume'])
        if len(calls) == 3:
            raise ValueError('temporary failure in pass three')
        return {'review_id': 'review'}
    prepare.side_effect = review
    record, _ = module.start(chapter, rounds=6)
    with pytest.raises(ValueError, match='pass three'):
        module.run(chapter, record['id'])
    assert len(module.read(chapter)['history']) == 2
    module.start(chapter, resume=True)
    result = module.run(chapter, record['id'])
    assert result['status'] == 'complete' and len(result['history']) == 6
    assert calls == [False, False, False, True, False, False, False]
