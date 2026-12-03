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
    module = load('director_changes')
    path = module._folder(chapter)
    path.mkdir(parents=True)
    report = dict(review_id='prepared-review', status='approved', before=core.plan_snapshot(chapter, {}),
                  source_text='\n\n'.join(p.get_text(' ', strip=True) for p in chapter.soup.find_all('phrase')),
                  director_guidance='')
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
                 confidence_percent=90, manual_change_required=False, motion_scope='single_action',
                 changes=dict(description='Fox cradles her cub safely.', prompt='Fox cradles her cub safely.',
                              animation_prompt='Fox gently nuzzles her safe cub.'))
    model = Mock(return_value=dict(summary='One useful improvement.', issues=[issue]))
    return module, core, chapter, model, path


def ready(wizard):
    module, _, chapter, model, _ = wizard
    record, _ = module.start(chapter)
    return module.generate(chapter, record['id'], reviewer=model, fits=lambda _: True,
                           catalog={'Fox': {'name': 'Fox'}})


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
    record, _ = module.start(chapter)
    result = module.generate(chapter, record['id'], reviewer=model, fits=lambda _: True,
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
    record, _ = module.start(chapter)
    result = module.generate(chapter, record['id'], reviewer=model, fits=lambda _: True,
                             catalog={'Fox': SimpleNamespace(name='Fox', description='', aliases=None)})
    assert result['status'] == 'ready'
    assert [item['issue']['index'] for item in result['proposals']] == ['33']
    assert result['rejected_proposals'] == [{
        'index': '31', 'title': proposal['title'],
        'reason': 'The quotation is from later narration. It cannot justify revealing that event in this earlier image.'}]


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


def test_bad_source_quote_fails_without_changes(wizard):
    module, _, chapter, model, _ = wizard
    model.return_value['issues'][0]['source_quote'] = 'Invented source quote'
    record, _ = module.start(chapter)
    with pytest.raises(ValueError, match='quotation'):
        module.generate(chapter, record['id'], reviewer=model, fits=lambda _: True, catalog={'Fox': {}})
    assert module.read(chapter, record['id'])['status'] == 'failed'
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
    proposal['issue']['problem'] = '<script>untrusted()</script>'
    env = Environment(loader=FileSystemLoader(ROOT / 'templates'), autoescape=select_autoescape())
    fake_url = lambda endpoint, **kwargs: '/director/' + endpoint
    html = env.get_template('chapter_director_changes.html').render(
        chapter=chapter, record=record, proposal=proposal, step=0, edit=False, error='', url_for=fake_url)
    assert 'A · Current plan' in html and 'B · Proposed plan' in html
    assert 'Approve</wa-button>' in html and 'Modify</wa-button>' in html and 'Deny</wa-button>' in html
    assert 'Expected result' in html and 'The problem this solves' in html
    assert '&lt;script&gt;untrusted()&lt;/script&gt;' in html
    assert '<script>untrusted()' not in html
    record.update(status='running', progress=65, message='Checking source evidence')
    html = env.get_template('chapter_director_changes.html').render(
        chapter=chapter, record=record, proposal=None, step=-1, edit=False, error='', url_for=fake_url)
    assert 'value="65"' in html and '65%' in html
    assert 'Preparing Director comparisons' in html and 'Checking source evidence' in html


def test_no_suggestions_is_a_completed_wizard_not_an_error(wizard):
    module, _, chapter, model, _ = wizard
    model.return_value = dict(summary='The current plan serves the story.', issues=[])
    record = ready(wizard)
    assert record['status'] == 'ready' and record['progress'] == 100
    assert record['proposals'] == []
    chapter.save_timeline.assert_not_called()


def test_explicit_new_round_uses_current_plan_and_retains_previous_feedback(wizard):
    module, _, chapter, _, _ = wizard
    record = ready(wizard)
    module.decide(chapter, record['id'], record['proposals'][0]['id'], 'deny', 0, note='Keep the current framing.')
    reopened, created = module.start(chapter)
    assert not created and reopened['id'] == record['id']
    new, created = module.start(chapter, fresh=True)
    assert created and new['id'] != record['id']
    assert module.previous_feedback(chapter)[0]['note'] == 'Keep the current framing.'


def test_proposal_generation_rejects_structure_or_duplicate_shots_atomically(wizard):
    module, _, chapter, model, _ = wizard
    issue = model.return_value['issues'][0]
    model.return_value['issues'].append(deepcopy(issue))
    record, _ = module.start(chapter)
    with pytest.raises(ValueError, match='more than one'):
        module.generate(chapter, record['id'], reviewer=model, fits=lambda _: True, catalog={'Fox': {}})
    chapter.save_timeline.assert_not_called()
    assert module.read(chapter, record['id'])['proposals'] == []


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


def test_failed_preparation_saves_and_renders_copyable_traceback(wizard):
    module, _, chapter, model, _ = wizard
    model.side_effect = ValueError('Provider returned <invalid> output')
    record, _ = module.start(chapter)
    with pytest.raises(ValueError):
        module.generate(chapter, record['id'], reviewer=model, fits=lambda _: True, catalog={'Fox': {}})
    record = module.read(chapter, record['id'])
    assert 'Traceback (most recent call last)' in record['traceback']
    assert 'ValueError: Provider returned <invalid> output' in record['traceback']
    env = Environment(loader=FileSystemLoader(ROOT / 'templates'), autoescape=select_autoescape())
    html = env.get_template('chapter_director_changes.html').render(
        chapter=chapter, record=record, proposal=None, step=-1, edit=False, error='',
        url_for=lambda *args, **kwargs: '/director')
    assert '<wa-copy-button from="comparison-error-traceback.textContent"' in html
    assert 'Copy error traceback' in html
    assert 'Traceback (most recent call last)' in html
    assert '&lt;invalid&gt;' in html


def test_large_comparisons_split_and_validate_every_group(wizard, monkeypatch):
    module, _, chapter, model, folder = wizard
    analysis = module.load_plot_analysis(chapter)
    original_issue = deepcopy(model.return_value['issues'][0])
    from bs4 import BeautifulSoup
    for index in range(32, 41):
        chapter.soup.chapter.append(BeautifulSoup(
            f'<paragraph><image index="{index}" description="Old direction"/>'
            f'<phrase index="{index}">The cub is safe and sound.</phrase></paragraph>', 'xml').paragraph)
        analysis['beats'].append(dict(analysis['beats'][0], id=f'e{index}', phrase=str(index)))
    monkeypatch.setattr(module, 'load_plot_analysis', lambda _: analysis)
    report_path = folder / 'director-review.json'
    report = json.loads(report_path.read_text())
    report['source_text'] = '\n\n'.join(p.get_text(' ', strip=True) for p in chapter.soup.find_all('phrase'))
    report_path.write_text(json.dumps(report))
    seen = []
    def review(prompt):
        data = json.loads(prompt.split('\n', 1)[1])
        shots = data['plan']['shots']
        assert len(shots) == 1
        index = shots[0]['index']
        seen.append(index)
        assert len(data['source']) == 1
        issue = deepcopy(original_issue)
        issue['index'] = index
        return dict(summary=f'Group {index}', issues=[issue])
    record, _ = module.start(chapter)
    result = module.generate(chapter, record['id'], reviewer=review,
        fits=lambda prompt: len(json.loads(prompt.split('\n', 1)[1])['plan']['shots']) <= 1,
        catalog={'Fox': {}})
    assert len(seen) == len(set(seen)) == 10
    assert len(result['proposals']) == 10  # Never discard later groups at eight proposals.
    assert result['status'] == 'ready'
    chapter.save_timeline.assert_not_called()
