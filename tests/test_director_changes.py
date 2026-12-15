"""Editorial comparisons are durable, explicit and isolated from media generation."""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, MagicMock
from copy import deepcopy
import sys

import pytest
from jinja2 import Environment, FileSystemLoader, select_autoescape

from test_chapter_director import director

ROOT = Path(__file__).parents[1] / 'src/artifact_editor/chapter'


def load(name):
    spec = importlib.util.spec_from_file_location('artifact_editor.chapter.' + name, ROOT / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def wizard(director, monkeypatch):
    core, chapter, root = director
    chapter.author = SimpleNamespace(name='Author')
    chapter.number = 29
    outline = load('plot_outline')
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director', core)
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.plot_outline', outline)
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director_reset', load('director_reset'))
    module = load('director_changes')
    path = module._folder(chapter)
    path.mkdir(parents=True)
    report = dict(review_id='prepared-review', status='approved', before=core.plan_snapshot(chapter, {}),
                  source_text='\n\n'.join(p.get_text(' ', strip=True) for p in chapter.soup.find_all('phrase')),
                  director_guidance='', genres=[])
    (path / 'director-review.json').write_text(json.dumps(report))
    rows = outline.narration(chapter)
    (path / 'plot-outline.json').write_text(json.dumps(dict(version=outline.OUTLINE_VERSION,
        source_sha256=outline._source_identity(chapter, rows), beats=[dict(
            id='e1', event='Fox returns her cub safely.', phrase='5', priority='critical', needs_motion=True,
            source_quote=rows[0]['text'], why='Resolution', visual_focus='The safe cub', causes=[], tension=20)],
        characters=[dict(name='Fox', arc='Returns the cub', inventory=[])])))
    issue = dict(target='image', index='31', title='Make the safe return clear',
                 problem='The feared fire overwhelms the actual safe return.',
                 expected_result='The audience sees Fox holding the safe cub.',
                 reason='The story ends with the cub safe and sound.', source_quote='safe and sound.',
                 confidence_percent=70, manual_change_required=False, motion_scope='single_action',
                 changes=dict(description='Fox cradles her cub safely.', prompt='Fox cradles her cub safely.',
                              animation_prompt='Fox gently nuzzles her safe cub.'))
    model = Mock(return_value=dict(summary='One useful improvement.', issues=[issue]))
    return module, core, chapter, model, path


def save_findings(wizard):
    module, _, chapter, model, folder = wizard
    path = folder / 'director-review.json'
    report = json.loads(path.read_text())
    report.update(passes=[deepcopy(model.return_value)], preparation_only=True)
    path.write_text(json.dumps(report))


def ready(wizard):
    module, _, chapter, _, _ = wizard
    save_findings(wizard)
    record, _ = module.start(chapter)
    return module.generate(chapter, record['id'], catalog={'Fox': {'name': 'Fox'}})


def test_gate_requires_finished_current_preparation(wizard):
    module, _, chapter, _, folder = wizard
    assert module.prepared_review(chapter)
    report = json.loads((folder / 'director-review.json').read_text())
    report['status'] = 'reviewing'
    (folder / 'director-review.json').write_text(json.dumps(report))
    assert module.prepared_review(chapter) is None
    with pytest.raises(ValueError, match='Prepare and Review'):
        module.start(chapter)


def test_missing_or_stale_analysis_cannot_start(wizard):
    module, _, chapter, _, _ = wizard
    chapter.soup.phrase.string = 'Changed source.'
    assert module.prepared_review(chapter) is None
    with pytest.raises(ValueError): module.start(chapter)


def test_replayed_start_reuses_durable_session(wizard):
    module, _, chapter, _, _ = wizard
    first, created = module.start(chapter)
    second, recreated = module.start(chapter)
    assert created and not recreated
    assert first['id'] == second['id']


def test_generation_previews_changes_without_applying_or_generating_media(wizard):
    module, _, chapter, model, _ = wizard
    original = str(chapter.soup)
    progress = []
    save_findings(wizard)
    record, _ = module.start(chapter)
    result = module.generate(chapter, record['id'],
                             catalog={'Fox': {'name': 'Fox'}}, progress=lambda p, m: progress.append((p, m)))
    assert result['status'] == 'ready' and len(result['proposals']) == 1
    assert result['progress'] == 100
    assert [p for p, _ in progress] == sorted(p for p, _ in progress)
    assert module.read(chapter, result['id'])['progress'] == 100
    assert str(chapter.soup) == original
    chapter.save_timeline.assert_not_called()
    proposal = result['proposals'][0]
    assert proposal['before']['metadata']['description'] == 'Burning forest'
    assert proposal['after']['metadata']['description'] == 'Fox cradles her cub safely.'
    assert proposal['issue']['problem'] and proposal['issue']['expected_result']


def test_unrevealed_quote_omits_only_that_proposal_and_finishes_generation(wizard):
    module, _, chapter, model, folder = wizard
    later_image = chapter.soup.new_tag('image', index='32')
    chapter.soup.image.insert_after(later_image)
    later = chapter.soup.new_tag('phrase', index='6')
    later.string = 'Later revelation.'
    later_image.insert_after(later)
    final_image = chapter.soup.new_tag('image', index='33')
    later.insert_after(final_image)
    review_path = folder / 'director-review.json'
    review = json.loads(review_path.read_text())
    review['source_text'] = '\n\n'.join(p.get_text(' ', strip=True) for p in chapter.soup.find_all('phrase'))
    review_path.write_text(json.dumps(review))
    outline = load('plot_outline')
    outline_path = folder / 'plot-outline.json'
    analysis = json.loads(outline_path.read_text())
    analysis['source_sha256'] = outline._source_identity(chapter, outline.narration(chapter))
    outline_path.write_text(json.dumps(analysis))
    proposal = deepcopy(model.return_value['issues'][0])
    proposal['source_quote'] = 'Later revelation.'
    valid = deepcopy(proposal)
    valid['index'] = '33'
    valid['source_quote'] = 'Later revelation.'
    model.return_value = dict(summary='Two possible changes.', issues=[proposal, valid])
    save_findings(wizard)
    record, _ = module.start(chapter)
    result = module.generate(chapter, record['id'],
                             catalog={'Fox': SimpleNamespace(name='Fox', description='', aliases=None)})
    assert result['status'] == 'ready'
    assert [item['issue']['index'] for item in result['proposals']] == ['33']
    assert result['rejected_proposals'][0]['index'] == '31'
    assert 'later narration' in result['rejected_proposals'][0]['reason']


def test_approve_applies_once_and_tracks_pending_media(wizard):
    module, _, chapter, _, _ = wizard
    record = ready(wizard)
    proposal = record['proposals'][0]
    updated = module.decide(chapter, record['id'], proposal['id'], 'approve', 0, note='Make the payoff clear.')
    assert updated['proposals'][0]['status'] == 'approved'
    assert chapter.soup.image['description'] == 'Fox cradles her cub safely.'
    assert chapter.soup.image['src'] == 'existing.png'
    chapter.save_timeline.assert_called_once()
    sync = sys.modules['artifact_editor.chapter.director_media'].sync_report
    sync.assert_called_once()
    assert sync.call_args.args[1]['before'] != sync.call_args.args[1]['after']
    module.decide(chapter, record['id'], proposal['id'], 'approve', 0)
    chapter.save_timeline.assert_called_once()


def test_modify_previews_then_approve_applies_the_modified_b(wizard):
    module, _, chapter, _, _ = wizard
    record = ready(wizard)
    proposal = record['proposals'][0]
    fields = dict(proposal['issue']['changes'], description='Fox holds the cub in a close view.')
    changed = module.decide(chapter, record['id'], proposal['id'], 'modify', 0,
                            changes=fields, expected_result='The cub is clearly safe.')
    chapter.save_timeline.assert_not_called()
    assert changed['proposals'][0]['status'] == 'pending'
    assert changed['proposals'][0]['revision'] == 1
    assert changed['proposals'][0]['after']['metadata']['description'] == fields['description']
    with pytest.raises(ValueError, match='another tab'):
        module.decide(chapter, record['id'], proposal['id'], 'approve', 0)
    approved = module.decide(chapter, record['id'], proposal['id'], 'approve', 1)
    assert approved['proposals'][0]['modified']
    assert chapter.soup.image['description'] == fields['description']


def test_deny_records_feedback_and_preserves_live_plan(wizard):
    module, _, chapter, _, _ = wizard
    record = ready(wizard)
    original = str(chapter.soup)
    proposal = record['proposals'][0]
    denied = module.decide(chapter, record['id'], proposal['id'], 'deny', 0, note='Prefer a quiet reaction.')
    assert denied['proposals'][0]['status'] == 'denied'
    assert str(chapter.soup) == original
    chapter.save_timeline.assert_not_called()
    assert module.previous_feedback(chapter)[0]['note'] == 'Prefer a quiet reaction.'


def test_stale_plan_cannot_be_overwritten_by_approval(wizard):
    module, _, chapter, _, _ = wizard
    record = ready(wizard)
    chapter.soup.image['description'] = 'A concurrent edit'
    with pytest.raises(ValueError, match='chapter plan changed'):
        module.decide(chapter, record['id'], record['proposals'][0]['id'], 'approve', 0)
    assert chapter.soup.image['description'] == 'A concurrent edit'
    chapter.save_timeline.assert_not_called()


def test_protected_fields_cannot_be_added_by_modify(wizard):
    module, _, chapter, _, _ = wizard
    record = ready(wizard)
    proposal = record['proposals'][0]
    with pytest.raises(ValueError, match='protected'):
        module.decide(chapter, record['id'], proposal['id'], 'modify', 0,
                      changes=dict(proposal['issue']['changes'], src='replace.png'))
    chapter.save_timeline.assert_not_called()


def test_interrupted_approval_recovers_without_applying_twice(wizard):
    module, _, chapter, _, _ = wizard
    record = ready(wizard)
    sync = sys.modules['artifact_editor.chapter.director_media'].sync_report
    sync.side_effect = [RuntimeError('Interrupted media tracking'), None]
    with pytest.raises(RuntimeError):
        module.decide(chapter, record['id'], record['proposals'][0]['id'], 'approve', 0)
    result = module.decide(chapter, record['id'], record['proposals'][0]['id'], 'approve', 0)
    assert result['proposals'][0]['status'] == 'approved'
    chapter.save_timeline.assert_called_once()


def test_submit_initializes_a_durable_coordinator_job(wizard, monkeypatch):
    module, _, chapter, _, _ = wizard
    connection = MagicMock()
    enqueue = Mock()
    startup = Mock()
    monkeypatch.setitem(sys.modules, 'cpu_queue', SimpleNamespace(connection=connection))
    monkeypatch.setitem(sys.modules, 'worker_startup', SimpleNamespace(ensure_worker_services=startup))
    monkeypatch.setitem(sys.modules, 'task_queue', SimpleNamespace(enqueue_task=enqueue, VIDEO_QUEUE='video', VIDEO_EVENTS='events'))
    result = module.submit(chapter)
    assert enqueue.call_args.args[2]['action'] == 'chapter_director_changes'
    assert enqueue.call_args.kwargs['submission_nonce'] == result['id']
    assert enqueue.call_args.kwargs['status']['state'] == 'queued'
    module.submit(chapter)
    assert enqueue.call_count == 2
    assert {call.kwargs['submission_nonce'] for call in enqueue.call_args_list} == {result['id']}


def test_wizard_renders_a_b_decisions_progress_and_escapes_proposals(wizard):
    _, _, chapter, _, _ = wizard
    record = ready(wizard)
    proposal = record['proposals'][0]
    module = wizard[0]
    prompt_changes = module.prompt_diffs(proposal)
    proposal['issue']['problem'] = '<script>untrusted()</script>'
    env = Environment(loader=FileSystemLoader(ROOT / 'templates'), autoescape=select_autoescape())
    fake_url = lambda endpoint, **kwargs: '/director/' + endpoint
    html = env.get_template('chapter_director_changes.html').render(
        chapter=chapter, record=record, proposal=proposal, prompt_changes=prompt_changes,
        step=0, edit=False, error='', url_for=fake_url)
    assert 'A · Current plan' in html and 'B · Proposed plan' in html
    assert 'Approve</wa-button>' in html and 'Modify</wa-button>' in html and 'Deny</wa-button>' in html
    assert 'Expected result' in html and 'The problem this solves' in html
    assert 'Latest prompt changes' in html and 'data-prompt-diff-focus' in html
    assert '<del' in html and '<ins' in html and 'centerPromptDiffs' in html
    assert '&lt;script&gt;untrusted()&lt;/script&gt;' in html
    assert '<script>untrusted()' not in html
    proposal.update(status='approved', merged=True)
    html = env.get_template('chapter_director_changes.html').render(
        chapter=chapter, record=record, proposal=proposal, prompt_changes=prompt_changes,
        step=0, edit=False, error='', url_for=fake_url)
    assert '1 · 60/100 importance · Merged</a>' in html
    assert 'hx-trigger="every 3s"' in html and 'hx-select="#director-change-links"' in html
    record.update(status='running', progress=65, message='Checking source evidence')
    html = env.get_template('chapter_director_changes.html').render(
        chapter=chapter, record=record, proposal=None, step=-1, edit=False, error='', url_for=fake_url)
    assert 'value="65"' in html and '65%' in html
    assert 'Preparing Director comparisons' in html and 'Checking source evidence' in html


def test_prompt_diff_aligns_and_focuses_only_changed_prompt_fields(wizard):
    module, _, _, _, _ = wizard
    proposal = dict(issue=dict(target='image', changes={
        'prompt': 'A fox waits beside a dark tree.',
        'animation_prompt': 'The fox waits, then leaves.',
        'description': 'A new visual description.',
    }), before=dict(metadata={
        'prompt': 'A fox waits beside a tree.',
        'animation_prompt': 'The fox waits, then stays.',
        'description': 'Old description.',
    }))
    diffs = module.prompt_diffs(proposal)
    assert [diff['field'] for diff in diffs] == ['prompt', 'animation_prompt']
    for diff in diffs:
        assert ''.join(part['text'] for part in diff['before']) == proposal['before']['metadata'][diff['field']]
        assert ''.join(part['text'] for part in diff['after']) == proposal['issue']['changes'][diff['field']]
        assert sum(part.get('focus', False) for part in diff['before']) == 1
        assert sum(part.get('focus', False) for part in diff['after']) == 1
        assert any(part['changed'] or part.get('anchor') for part in diff['before'])
        assert any(part['changed'] or part.get('anchor') for part in diff['after'])


def test_no_suggestions_is_a_completed_wizard_not_an_error(wizard):
    module, _, chapter, model, _ = wizard
    model.return_value = dict(summary='The current plan serves the story.', issues=[])
    record = ready(wizard)
    assert record['status'] == 'ready' and record['progress'] == 100
    assert record['proposals'] == []
    chapter.save_timeline.assert_not_called()


def test_complete_description_reaches_extension_renderer_before_preview(wizard):
    module, _, chapter, model, _ = wizard
    image = chapter.soup.image
    image['sequence_parent'] = '30'
    issue = model.return_value['issues'][0]
    issue['changes'].pop('prompt')
    record = ready(wizard)
    proposed = record['proposals'][0]['issue']['changes']
    assert proposed['prompt'] == proposed['description']
    assert proposed['description'] in proposed['extension_prompt']
    assert image.get('extension_prompt') is None
    chapter.save_timeline.assert_not_called()


def test_stale_prepared_shot_change_gets_extension_prompt_on_resume(wizard):
    module, _, chapter, _, _ = wizard
    issue = {'target': 'image', 'index': '31', 'changes': {'setting': 'A quiet orchard at dawn.'}}
    chapter.soup.image['sequence_parent'] = '30'

    module._complete_candidate(chapter, issue)

    assert issue['changes']['prompt'] == 'Burning forest'
    assert 'Recompose the inherited frame' in issue['changes']['extension_prompt']
    assert 'setting: A quiet orchard at dawn.' in issue['changes']['extension_prompt']


@pytest.mark.parametrize('confidence,status', [(49, None), (50, 'pending'), (80, 'pending'), (81, 'approved'), (100, 'approved')])
def test_confidence_routes_comparisons_and_tracks_automatic_application(wizard, confidence, status):
    module, _, chapter, model, _ = wizard
    model.return_value['issues'][0]['confidence_percent'] = confidence
    record = ready(wizard)
    if status is None:
        assert not record['proposals']
        assert record['rejected_proposals'][0]['reason'] == 'Confidence below 50%.'
    else:
        proposal = record['proposals'][0]
        assert proposal['status'] == status
        assert proposal.get('automatic', False) == (confidence > 80)
        if confidence > 80:
            assert chapter.soup.image['description'] == 'Fox cradles her cub safely.'
            assert chapter.soup.image['src'] == 'existing.png'
            chapter.save_timeline.assert_called_once()
            module.decide(chapter, record['id'], proposal['id'], 'approve', 0)
            chapter.save_timeline.assert_called_once()
            assert module.previous_feedback(chapter) == []
    if confidence <= 80:
        chapter.save_timeline.assert_not_called()


def test_processing_reads_saved_findings_without_model_calls(wizard):
    module, _, chapter, model, _ = wizard
    record = ready(wizard)
    assert len(record['proposals']) == 1
    model.assert_not_called()
    replay = module.generate(chapter, record['id'])
    assert replay == record


def test_duplicate_saved_findings_are_only_presented_once(wizard):
    _, _, _, model, _ = wizard
    model.return_value['issues'].append(deepcopy(model.return_value['issues'][0]))
    assert len(ready(wizard)['proposals']) == 1


def test_invalid_evidence_is_omitted_without_changing_the_live_plan(wizard):
    _, _, chapter, model, _ = wizard
    model.return_value['issues'][0]['source_quote'] = 'Not in the source.'
    record = ready(wizard)
    assert not record['proposals'] and record['rejected_proposals']
    chapter.save_timeline.assert_not_called()


def test_reopening_processed_findings_does_not_repeat_denied_proposals(wizard):
    module, _, chapter, _, _ = wizard
    record = ready(wizard)
    module.decide(chapter, record['id'], record['proposals'][0]['id'], 'deny', 0)
    reopened, created = module.start(chapter, fresh=True)
    assert not created and reopened['id'] == record['id']


def test_preparation_and_processing_share_saved_medium_confidence_finding(wizard):
    module, core, chapter, model, _ = wizard
    report = core.direct_chapter(chapter, reviewer=lambda _: deepcopy(model.return_value),
                                 max_passes=1, prepare_only=True)
    chapter.save_timeline.assert_not_called()
    record, _ = module.start(chapter)
    result = module.generate(chapter, record['id'], catalog={'Fox': {'name': 'Fox'}})
    assert len(result['proposals']) == 1
    assert result['proposals'][0]['status'] == 'pending'
    assert result['review_id'] == report['review_id']
    chapter.save_timeline.assert_not_called()
    module.decide(chapter, result['id'], result['proposals'][0]['id'], 'approve', 0)
    assert chapter.soup.image['description'] == 'Fox cradles her cub safely.'


def test_processing_rejects_edits_made_after_preparation(wizard):
    module, core, chapter, model, _ = wizard
    core.direct_chapter(chapter, reviewer=lambda _: deepcopy(model.return_value), max_passes=1, prepare_only=True)
    chapter.soup.image['description'] = 'A later user edit'
    record, _ = module.start(chapter)
    with pytest.raises(ValueError, match='plan changed after preparation'):
        module.generate(chapter, record['id'], catalog={'Fox': {'name': 'Fox'}})
    chapter.save_timeline.assert_not_called()


def test_scene_proposals_keep_their_identities_when_approved_out_of_order(wizard, monkeypatch):
    module, _, chapter, model, _ = wizard
    chapter.soup.paragraph.append(chapter.soup.new_tag('image', index='32', description='Another shot'))
    monkeypatch.setattr(module, 'load_plot_analysis', lambda _: {'beats': []})
    first = deepcopy(model.return_value['issues'][0])
    first.update(changes={}, confidence_percent=70,
                 structure=dict(operation='add_scene', description='First backdrop', tod='day'))
    second = deepcopy(first)
    second.update(index='32', confidence_percent=90,
                  structure=dict(operation='add_scene', description='Second backdrop', tod='night'))
    model.return_value['issues'] = [first, second]
    record = ready(wizard)
    assert [p['status'] for p in record['proposals']] == ['pending', 'approved']
    assert chapter.soup.find('scene', index='1')['description'] == 'Second backdrop'
    module.decide(chapter, record['id'], record['proposals'][0]['id'], 'approve', 0)
    assert chapter.soup.find('scene', index='0')['description'] == 'First backdrop'
    assert chapter.soup.find('scene', index='1')['description'] == 'Second backdrop'


def test_batch_importance_uses_pending_decisions_only(wizard):
    module, director, chapter, _, _ = wizard
    record = ready(wizard)
    issue = record['proposals'][0]['issue']
    issue.update(importance=73, importance_source='director_self_assessment')
    other = deepcopy(record['proposals'][0])
    other.update(id='decided', status='denied')
    other['issue']['importance'] = 1
    record['proposals'].append(other)
    module._save(chapter, record)
    report = {'review_id': record['review_id']}
    assert module.batch_importance(chapter, report) == dict(count=1, average=73.0,
                                                           estimated=0, confidence_count=1,
                                                           confidence_average=70.0)
    record['proposals'][0]['status'] = 'approved'
    module._save(chapter, record)
    assert module.batch_importance(chapter, report)['average'] is None


def test_batch_importance_slider_shows_average_and_empty_state():
    env = Environment(loader=FileSystemLoader(ROOT / 'templates'), autoescape=select_autoescape())
    template = env.get_template('chapter_director_importance.html')
    html = template.render(batch_importance=dict(count=2, average=62.5,
                                                  estimated=1, confidence_count=2, confidence_average=85.0))
    assert 'Importance' in html
    assert 'value="62.5" readonly' in html
    assert '--track-size:1.5em' in html
    assert '2 queued changes' in html and '1 labeled estimate' in html
    assert '0 · No perceptible benefit' in html
    assert '100 · Essential to the story' in html
    assert '100 minus' not in html
    assert 'Average confidence of queued changes' in html
    assert 'value="85.0" readonly' in html
    empty = template.render(batch_importance=dict(count=0, average=None,
                                                  estimated=0, confidence_count=0, confidence_average=None))
    assert 'No changes currently queued' in empty and '<wa-slider' not in empty


def test_clearing_changes_retires_wizard_and_media_even_when_timeline_is_identical(wizard):
    module, _, chapter, _, folder = wizard
    from artifact_editor.chapter.director_reset import clear_changes
    record = ready(wizard)
    before = str(chapter.get_xml())
    media = folder / 'director-media.json'
    media.write_text(json.dumps({'pending': {'31': {'image': True}}, 'scenes': {'1': 'revision'}}))
    (folder / 'director-loop.json').write_text(json.dumps({'id': 'loop', 'enabled': True, 'status': 'running'}))
    (folder / 'director-progress.json').write_text('{}')
    clear_changes(chapter)
    assert str(chapter.get_xml()) == before
    assert json.loads(media.read_text()) == {'pending': {}, 'scenes': {}}
    saved = module.read(chapter, record['id'])
    assert saved['status'] == 'cleared'
    assert all(p['status'] != 'pending' for p in saved['proposals'])
    assert not (folder / 'director-changes-latest.json').exists()
    assert not (folder / 'director-review.json').exists()
    assert not (folder / 'director-progress.json').exists()
    assert not json.loads((folder / 'director-loop.json').read_text())['enabled']
    with pytest.raises(ValueError, match='Prepare and Review'):
        module._current(chapter, record)
    with pytest.raises(ValueError, match='not ready'):
        module.decide(chapter, record['id'], record['proposals'][0]['id'], 'approve', 0)


def test_clear_does_not_mutate_state_while_preparation_is_running(wizard):
    _, _, chapter, _, folder = wizard
    from artifact_editor.chapter.director_reset import clear_changes, generation
    from filelock import FileLock
    with FileLock(folder / 'director-progress.lock'):
        with pytest.raises(ValueError, match='current operation'):
            clear_changes(chapter)
    assert generation(chapter) is None
    assert (folder / 'director-review.json').exists()


@pytest.mark.parametrize('stale', [False, True])
def test_clear_button_is_danger_styled_and_available_for_stale_media(wizard, monkeypatch, stale):
    import ast
    _, _, chapter, _, _ = wizard
    count = Mock(side_effect=ValueError('stale targets')) if stale else Mock(return_value=3)
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director_media',
                        SimpleNamespace(pending_object_count=count))
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.htmx',
                        SimpleNamespace(missing_asset_button=lambda *args: '<wa-button>Generate for 3 Changes</wa-button>'))
    node = next(n for n in ast.parse((ROOT / 'views.py').read_text()).body
                if isinstance(n, ast.FunctionDef) and n.name == '_director_rebuild_button')
    scope = dict(__package__='artifact_editor.chapter', _director_rebuild_job=lambda c: None,
                 url_for=lambda endpoint: '/' + endpoint.lstrip('.'))
    exec(compile(ast.Module(body=[node], type_ignores=[]), 'views.py', 'exec'), scope)
    html = scope['_director_rebuild_button'](chapter)
    assert 'variant="danger"' in html and 'Clear All Changes' in html
    assert 'hx-post="/director_clear_changes"' in html
    if not stale:
        assert html.index('Generate for 3 Changes') < html.index('Clear All Changes')
