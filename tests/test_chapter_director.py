"""Director corrections are source-backed, bounded, and isolated from media generation."""
import importlib.util
from pathlib import Path
from types import ModuleType
from types import SimpleNamespace
import sys
from unittest.mock import Mock

from bs4 import BeautifulSoup
import pytest


@pytest.fixture
def director(monkeypatch, tmp_path):
    # Load queue dependencies before replacing artifact_editor with the isolated fixture.
    import gpu_tasks
    path = Path(__file__).parents[1] / 'src/artifact_editor/chapter/director.py'
    spec = importlib.util.spec_from_file_location('artifact_editor.chapter.isolated_director', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    progress_spec = importlib.util.spec_from_file_location(
        'artifact_editor.chapter.director_progress', path.with_name('director_progress.py'))
    progress_module = importlib.util.module_from_spec(progress_spec)
    progress_spec.loader.exec_module(progress_module)
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director_progress', progress_module)
    timing_spec = importlib.util.spec_from_file_location(
        'artifact_editor.chapter.director_timing', path.with_name('director_timing.py'))
    timing_module = importlib.util.module_from_spec(timing_spec)
    timing_spec.loader.exec_module(timing_module)
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director_timing', timing_module)
    description_spec = importlib.util.spec_from_file_location(
        'artifact_editor.chapter.director_character_descriptions', path.with_name('director_character_descriptions.py'))
    descriptions = importlib.util.module_from_spec(description_spec)
    description_spec.loader.exec_module(descriptions)
    # Reference-description synthesis is a separate service boundary from plan review.
    descriptions.character_inputs = Mock(return_value=[])
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director_character_descriptions', descriptions)
    modules = {
        'artifact_editor.chapter.director_loras': SimpleNamespace(image_context=lambda chapter, image: {'available': []}),
        'artifact_editor.chapter.workflow': SimpleNamespace(complete_step=Mock()),
        'artifact_editor.chapter.director_media': SimpleNamespace(sync_saved_report=Mock(), sync_report=Mock()),
        'const': SimpleNamespace(LIBRARY_DIR=str(tmp_path)),
        'artifact_editor': SimpleNamespace(llm=SimpleNamespace()),
        'artifact_editor.characters.narrator': SimpleNamespace(narrator_is_character=lambda chapter: False),
        'artifact_editor.characters.characters': SimpleNamespace(get_book_catalog=lambda *a, **kw: {'Fox': {'name': 'Fox'}}),
        'artifact_editor.images.images': SimpleNamespace(generate_missing_metadata=Mock(), generate_animation_prompt=Mock(), build_replacement_prompt=Mock()),
        'artifact_editor.images.source': SimpleNamespace(SOURCE_WORKFLOW='source.chapter'),
        'artifact_editor.props.props': SimpleNamespace(get_all_props=lambda _: {}),
        'artifact_editor.chapter.scenes': SimpleNamespace(active_scene=lambda image: None),
        'artifact_editor.tools': SimpleNamespace(get_text_to_next=lambda image, next_image: image.find_next('phrase').get_text()),
    }
    for name, value in modules.items():
        monkeypatch.setitem(sys.modules, name, value)
    class Chapter:
        chapterdir = 'chapter/0029'
        language = 'english'
        bookdir = 'book'
        title = 'Casey at the Bat'
        def __init__(self):
            self.soup = BeautifulSoup('<chapter><paragraph><image index="31" prompt="A burning forest" animation_prompt="Burn everything" description="Burning forest" src="existing.png"/>'
                                      '<phrase index="5" duration="2">She brought her back her little one, safe and sound.</phrase></paragraph></chapter>', 'xml')
            self.save_timeline = Mock()
        def get_xml(self): return self.soup
        def get_image(self, index): return self.soup.find('image', index=str(index))
        def get_chapterdir(self): return self.chapterdir
        def images(self): return self.soup.find_all('image')
        def get_scene(self, image): return {'description': image.get('description')}
        def load_xml(self, force=False): pass
    return module, Chapter(), tmp_path


def correction(**changes):
    return {'summary': 'The feared fire must not become the actual outcome.', 'issues': [{
        'target': 'image', 'index': '31', 'reason': 'The cub is returned safely.',
        'confidence_percent': 90,
        'source_quote': 'safe and sound.', 'changes': changes}]}


def test_retry_resumes_after_successful_narrative_pass(director):
    module, chapter, _ = director
    calls = []
    def first(prompt):
        calls.append(prompt)
        if len(calls) == 1:
            return correction(description='Fox reunited with her cub.')
        raise RuntimeError('Model temporarily unavailable')
    with pytest.raises(RuntimeError, match='temporarily unavailable'):
        module.direct_chapter(chapter, reviewer=first, resume=True)
    assert chapter.soup.image['description'] == 'Fox reunited with her cub.'
    metadata = sys.modules['artifact_editor.images.images'].generate_missing_metadata
    metadata.assert_called_once()
    second = Mock(return_value=dict(summary='Now verified.', issues=[]))
    report = module.direct_chapter(chapter, reviewer=second, resume=True)
    second.assert_called_once()
    metadata.assert_called_once()
    assert report['status'] == 'approved'
    assert chapter.save_timeline.call_count == 1
    assert len(report['passes']) == 2
    # Repeating a complete run reuses its completed report without inference.
    module.direct_chapter(chapter, reviewer=second, resume=True)
    second.assert_called_once()


def test_retry_reuses_validated_groups_without_partial_application(director, monkeypatch):
    module, chapter, _ = director
    monkeypatch.setattr(module, 'review_batches', lambda *a, **kw: [
        dict(prompt='group one', targets={'image': {'31'}}),
        dict(prompt='group two', targets={'image': {'31'}})])
    def first(prompt):
        if prompt == 'group one':
            return correction(description='The cub is safe.')
        raise RuntimeError('Second group interrupted')
    with pytest.raises(RuntimeError, match='interrupted'):
        module.direct_chapter(chapter, reviewer=first, max_passes=1, resume=True)
    assert chapter.soup.image['description'] == 'Burning forest'
    second = Mock(return_value=dict(summary='Group two passed.', issues=[]))
    report = module.direct_chapter(chapter, reviewer=second, max_passes=1, resume=True)
    second.assert_called_once_with('group two')
    assert chapter.soup.image['description'] == 'The cub is safe.'
    assert report['status'] == 'reviewed'


def test_changed_batch_prompt_is_not_reused_by_group_number(director, monkeypatch):
    module, chapter, _ = director
    prompts = ['old first group', 'second group']
    monkeypatch.setattr(module, 'review_batches', lambda *a, **kw: [
        dict(prompt=prompt, targets={'image': {'31'}}) for prompt in prompts])
    def interrupted(prompt):
        if prompt == 'second group':
            raise RuntimeError('Interrupted group')
        return dict(summary='Old grouping passed.', issues=[])
    with pytest.raises(RuntimeError, match='Interrupted group'):
        module.direct_chapter(chapter, reviewer=interrupted, resume=True)
    prompts[0] = 'new first group with different boundaries'
    reviewer = Mock(return_value=dict(summary='New grouping passed.', issues=[]))
    module.direct_chapter(chapter, reviewer=reviewer, resume=True)
    assert [call.args[0] for call in reviewer.call_args_list] == prompts


@pytest.fixture
def resumable_production(director, monkeypatch):
    module, chapter, _ = director
    package = ModuleType('artifact_editor.chapter')
    package.__path__ = []
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter', package)
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director', module)
    beats = [dict(id='e1', phrase='5', event='Fox returns the cub.', source_quote='safe and sound.',
                  priority='important', needs_motion=False)]
    outline = SimpleNamespace(ensure_plot_outline=Mock(return_value=beats),
                              _catalog_beats=lambda chapter, beats: beats,
                              load_director_guidance=Mock(return_value=''),
                              load_plot_analysis=lambda _: {},
                              shot_phrase_ids=lambda image: [image.find_next('phrase')['index']])
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.plot_outline', outline)
    continuity = Mock(return_value=dict(summary='Structure is sound.', issues=[], review_kind='continuity'))
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director_continuity',
                        SimpleNamespace(review_continuity=continuity,
                                        filter_applicable_structure=lambda chapter, result, patches: patches))
    narrative = Mock(return_value=dict(summary='Narrative is sound.', issues=[]))
    monkeypatch.setattr(sys.modules['artifact_editor'].llm, 'json_prompt', narrative, raising=False)
    monkeypatch.setattr(module, 'context_fitter', lambda: lambda _: True)
    return module, chapter, outline, continuity, narrative


def coverage_result(index='31', *, changes=None, manual=False):
    return dict(summary='Check the source beat.', review_kind='decisive_action', issues=[dict(
        target='image', index=index, reason='The beat is visible.' if not manual else 'Missing state.',
        confidence_percent=100, source_quote='safe and sound.', manual_change_required=manual,
        changes=changes or {})])


@pytest.mark.parametrize('legacy', [False, True])
def test_retry_skips_successful_coverage_images_and_retains_their_fixes(resumable_production, monkeypatch, legacy):
    module, chapter, outline, continuity, narrative = resumable_production
    extra = BeautifulSoup('<extra><image index="32" prompt="A quiet tree" animation_prompt="Hold"/>'
                          '<phrase index="6">The family is safe and sound.</phrase></extra>', 'xml')
    chapter.soup.paragraph.extend(list(extra.extra.contents))
    outline.ensure_plot_outline.return_value = outline.ensure_plot_outline.return_value + [
        dict(id='e2', phrase='6', event='The family rests.', source_quote='safe and sound.',
             priority='important', needs_motion=False)]
    verified = coverage_result()
    verified['beats'] = outline.ensure_plot_outline.return_value[:1]
    verified['issues'][0]['existing_motion_quote'] = 'Fox and the cub reunited.'
    review = Mock(side_effect=[coverage_result(changes=dict(description='Fox and the cub reunited.')),
                               verified, *[coverage_result('32', manual=True) for _ in range(4)]])
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director_action', SimpleNamespace(review_action=review))
    with pytest.raises(ValueError, match='Image 32'):
        module.direct_chapter(chapter)
    assert chapter.soup.find('image', index='31')['description'] == 'Fox and the cub reunited.'
    if legacy:
        progress = sys.modules['artifact_editor.chapter.director_progress']
        progress.path(chapter).unlink()
        outline.load_plot_analysis = lambda _: {'beats': outline.ensure_plot_outline.return_value}
        spec = importlib.util.spec_from_file_location('isolated_legacy_evidence',
            Path(module.__file__).with_name('director_action.py'))
        action = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(action)
        sys.modules['artifact_editor.chapter.director_action'].visual_supports_quote = action.visual_supports_quote
        saved = progress.summary(chapter)
        assert saved['current']
        assert any(step['key'] == 'coverage:31'
                   and step['label'] == '[1/2] Plot coverage · Image ID 31'
                   for step in saved['steps'])
        import json
        report_path = progress.path(chapter).with_name('director-review.json')
        saved_report = report_path.read_text()
        uncommitted = json.loads(saved_report)
        for passed in uncommitted['passes']:
            if passed.get('review_kind') == 'decisive_action':
                for finding in passed['issues']:
                    if finding.get('application_status') == 'applied':
                        finding['application_status'] = 'selected'
        report_path.write_text(json.dumps(uncommitted))
        preview = progress.legacy_checkpoint(chapter, dict(max_passes=3, production=True, continuity=True))
        assert not preview['done'].get('coverage:31')
        report_path.write_text(saved_report)
        selected = chapter.soup.find('image', index='31')['description']
        chapter.soup.find('image', index='31')['description'] = 'A revised shot composition.'
        assert progress.summary(chapter) is None
        chapter.soup.find('image', index='31')['description'] = selected
    review.reset_mock(side_effect=True)
    review.return_value = coverage_result('32')
    report = module.direct_chapter(chapter)
    review.assert_called_once()
    assert review.call_args.args[2]['index'] == '32'
    outline.ensure_plot_outline.assert_called_once()
    continuity.assert_called_once()
    narrative.assert_called_once()
    sys.modules['artifact_editor.images.images'].generate_missing_metadata.assert_called_once()
    assert report['existing_media_retained']
    assert chapter.save_timeline.call_count == 1
    assert chapter.soup.find('image', index='31')['src'] == 'existing.png'


def test_completed_legacy_report_can_be_adopted_without_inference(resumable_production, monkeypatch):
    module, chapter, outline, continuity, narrative = resumable_production
    action = SimpleNamespace(review_action=Mock(return_value=coverage_result()),
                             visual_supports_quote=lambda *args: False)
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director_action', action)
    first = module.direct_chapter(chapter)
    progress = sys.modules['artifact_editor.chapter.director_progress']
    progress.path(chapter).unlink()
    outline.load_plot_analysis = lambda _: {'beats': outline.ensure_plot_outline.return_value}
    assert progress.summary(chapter)['complete']
    second = module.direct_chapter(chapter)
    assert first['review_id'] == second['review_id']
    assert progress.read(chapter)['done']['complete']
    outline.ensure_plot_outline.assert_called_once()
    continuity.assert_called_once()
    narrative.assert_called_once()
    action.review_action.assert_called_once()


def test_continuity_groups_resume_independently(director, monkeypatch):
    module, chapter, _ = director
    continuity_module(module, monkeypatch)
    continuity = sys.modules['artifact_editor.chapter.director_continuity']
    group = dict(targets={'image': {'31'}, 'scene': set()}, evidence={'31': 'safe and sound.'})
    monkeypatch.setattr(continuity, 'continuity_batches', lambda *a, **kw: [
        dict(group, prompt='continuity one'), dict(group, prompt='continuity two')])
    def first(prompt):
        if prompt == 'continuity one':
            return dict(summary='First continuity group.', issues=[])
        raise RuntimeError('Continuity interrupted')
    with pytest.raises(RuntimeError, match='Continuity interrupted'):
        module.direct_chapter(chapter, reviewer=lambda _: dict(summary='Narrative', issues=[]),
                              continuity_reviewer=first, resume=True)
    second = Mock(return_value=dict(summary='Second continuity group.', issues=[]))
    module.direct_chapter(chapter, reviewer=lambda _: dict(summary='Narrative', issues=[]),
                          continuity_reviewer=second, resume=True)
    second.assert_called_once_with('continuity two')


def test_report_shows_saved_steps_and_invalidated_progress():
    from jinja2 import Environment, FileSystemLoader, select_autoescape
    root = Path(__file__).parents[1] / 'src/artifact_editor/chapter/templates'
    env = Environment(loader=FileSystemLoader(root), autoescape=select_autoescape())
    template = env.get_template('chapter_director_review.html')
    progress = dict(current=True, complete=False, steps=[
        dict(label='Plot coverage · Image 31', status='complete'),
        dict(label='<script>bad</script>', status='failed')])
    html = template.render(report=dict(status='blocked', passes=[]), saved_progress=progress)
    assert 'Completed steps will be skipped' in html
    assert 'data-preparation-eta' in html
    assert 'saved steps complete' not in html
    assert 'aria-valuenow="50.0" aria-valuemin="0" aria-valuemax="100"' in html
    assert '<ol>' not in html
    assert html.index('<h2>Process Changes</h2>') < html.index('id="preparation-steps"')
    assert 'Retry needed' in html
    assert '&lt;script&gt;bad&lt;/script&gt;' in html
    assert '<script>bad</script>' not in html
    progress['current'] = False
    assert 'next run will prepare a fresh review' in template.render(
        report=dict(status='blocked', passes=[]), saved_progress=progress)


@pytest.mark.parametrize('checkpoint_exists', [False, True])
def test_progress_poll_returns_current_step_without_reloading_page(director, monkeypatch, checkpoint_exists):
    import ast
    from flask import Flask, Blueprint, render_template
    _, chapter, _ = director
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director_changes',
                        SimpleNamespace(batch_importance=lambda *args: {}))
    timing = sys.modules['artifact_editor.chapter.director_timing']
    monkeypatch.setattr(timing, 'step_eta', lambda *args: None)
    monkeypatch.setattr(timing, 'loop_times', lambda *args: None)
    monkeypatch.setattr(timing, 'preparation_query_snapshot', lambda chapter, progress: progress)
    progress = sys.modules['artifact_editor.chapter.director_progress']
    monkeypatch.setattr(progress, 'read', Mock(return_value={'steps': []} if checkpoint_exists else {}))
    snapshot = Mock(return_value=dict(current=True, complete=False, steps=[
        dict(key='coverage:5', label='Plot coverage · Image 5', status='complete'),
        dict(key='coverage:8', label='Plot coverage · Image 8', status='running')]))
    monkeypatch.setattr(progress, 'summary', snapshot)
    root = Path(__file__).parents[1] / 'src/artifact_editor/chapter'
    tree = ast.parse((root / 'views.py').read_text())
    function = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                    and node.name == 'director_progress')
    function.decorator_list = []
    namespace = dict(__package__='artifact_editor.chapter', g=SimpleNamespace(chapter=chapter),
                     render_template=render_template)
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(root / 'views.py'), 'exec'), namespace)
    app = Flask(__name__, template_folder=str(root / 'templates'))
    bp = Blueprint('chapter', __name__)
    bp.add_url_rule('/director/progress', 'director_progress', namespace['director_progress'])
    bp.add_url_rule('/director', 'director_review', lambda: '')
    app.register_blueprint(bp)
    response = app.test_client().get('/director/progress')
    assert response.headers['Cache-Control'] == 'no-store'
    if checkpoint_exists:
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        assert 'Estimated remaining: 00:00:01' in html
        assert 'duration-weighted' not in html
        assert 'aria-valuenow="50.0" aria-valuemin="0" aria-valuemax="100"' in html
        assert 'Plot coverage · Image 8 — In progress' in html
        assert 'hx-get="/director/progress"' in html
        assert 'hx-trigger="every 3s"' in html
        assert 'hx-swap="outerHTML"' in html
        assert '<meta http-equiv="refresh"' not in html
        assert 'guidance-text' not in html
    else:
        assert response.status_code == 204
        snapshot.assert_not_called()


def test_interrupted_coverage_restores_uncommitted_draft(resumable_production, monkeypatch):
    module, chapter, outline, continuity, narrative = resumable_production
    review = Mock(side_effect=[coverage_result(changes=dict(description='Fox safely holds her cub.')),
                               RuntimeError('Verification interrupted')])
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director_action', SimpleNamespace(review_action=review))
    with pytest.raises(RuntimeError, match='interrupted'):
        module.direct_chapter(chapter)
    assert chapter.soup.image['description'] == 'Burning forest'
    review.reset_mock(side_effect=True)
    review.return_value = coverage_result()
    report = module.direct_chapter(chapter)
    assert review.call_args.args[2]['metadata']['description'] == 'Fox safely holds her cub.'
    review.assert_called_once()
    assert chapter.soup.image['description'] == 'Fox safely holds her cub.'
    assert report['status'] == 'reviewed'
    assert any(i.get('application_status') == 'applied' for r in report['passes'] for i in r['issues'])
    outline.ensure_plot_outline.assert_called_once()
    continuity.assert_called_once()
    narrative.assert_called_once()


def test_retry_refreshes_only_failed_model_assessment(resumable_production, monkeypatch):
    module, chapter, _, _, _ = resumable_production
    coverage_calls = []
    def model(prompt, *, label, **kwargs):
        if label == 'coverage check':
            force = kwargs.get('force', False)
            coverage_calls.append(force)
            return coverage_result(manual=not force)
        return dict(summary='Narrative passed.', issues=[])
    sys.modules['artifact_editor'].llm.json_prompt = model
    def action(llm, *args, **kwargs):
        return llm.json_prompt('coverage prompt', label='coverage check')
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director_action', SimpleNamespace(review_action=action))
    with pytest.raises(ValueError, match='Image 31'):
        module.direct_chapter(chapter)
    module.direct_chapter(chapter)
    assert coverage_calls == [False, False, False, False, True]


@pytest.mark.parametrize('usable_repair', [False, True])
def test_coverage_correction_repairs_identified_fields_instead_of_repeating_hold(
        director, monkeypatch, usable_repair):
    module, chapter, _ = director
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director', module)
    spec = importlib.util.spec_from_file_location('artifact_editor.chapter.isolated_field_repair',
        Path(module.__file__).with_name('director_action.py'))
    action = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(action)
    chapter.soup.image['index'] = '87'
    source = 'The stranger says, "I walk beside the knight on his horse." We saw a town and a fortress.'
    still = 'A town in a valley with a gray fortress beyond it.'
    shot = dict(index='87', do_not_animate=False, source_image=False, sequence_parent=None,
                metadata=dict(description=still, prompt='The Stranger is walking and riding a horse.',
                              Stranger_pose='walking', Stranger_action='Riding a horse.',
                              animation_prompt=module.AMBIENT_HOLD_PROMPT))
    beats = [dict(phrase='5', event='The stranger and knight see a town and fortress.',
                  source_quote='We saw a town and a fortress.', priority='supporting', needs_motion=False)]
    calls = []
    def model(prompt, *, response_schema, **kwargs):
        label = kwargs.get('label', '')
        if label.startswith('Director writing recommended image prompt'):
            assert all(field in prompt for field in ('prompt', 'Stranger_action'))
            return {'description': 'The stranger walks beside the mounted knight, viewing the fortress.',
                    'image_prompt': 'The stranger walks beside the mounted knight, viewing the fortress.',
                    'Stranger_action': 'Walking beside the mounted knight.'}
        if label.startswith('Director sanity-checking recommended prompt'):
            return {'valid': True, 'reason': 'The travel roles match the source.'}
        calls.append(prompt)
        issue_schema = response_schema['properties']['issues']['items']
        changes_schema = issue_schema['properties']['changes']['anyOf'][0]
        assert 'problem_fields' in issue_schema['required']
        assert 'animation_prompt' not in changes_schema.get('required', [])
        retry = len(calls) == 2
        if retry:
            assert set(changes_schema['required']) == {'prompt', 'Stranger_action'}
            assert 'first-person pronouns within the current story speaker' in prompt
        changes = (dict(description=still, prompt='The stranger walks beside the mounted knight, viewing the fortress.',
                        Stranger_action='Walking beside the mounted knight.') if retry and usable_repair else
                   dict(animation_prompt=module.AMBIENT_HOLD_PROMPT))
        return dict(summary='Fix the conflicting travel roles.', issues=[dict(
            target='image', index='87', reason='The prompt and action wrongly put the walking stranger on horseback.',
            confidence_percent=100, source_quote=source, manual_change_required=False,
            motion_scope='ambient_only', changes=changes, existing_motion_quote='',
            problem_fields=['prompt', 'Stranger_action'])])
    result = action.review_action(SimpleNamespace(json_prompt=model), chapter, shot, beats,
                                  source, {'Stranger': {}}, lambda _: True)
    finding = result['issues'][0]
    assert len(calls) == 2
    assert finding['manual_change_required'] is False
    if usable_repair:
        assert finding['changes']['Stranger_action'] == 'Walking beside the mounted knight.'
        assert 'animation_prompt' not in finding['changes']
    else:
        assert finding['changes']['prompt'] == 'The stranger walks beside the mounted knight, viewing the fortress.'
        assert finding['changes']['Stranger_action'] == 'Walking beside the mounted knight.'
        assert finding['recommended_new_image_prompt'] == finding['changes']['prompt']
    assert not chapter.save_timeline.called


def test_coverage_repeated_hold_without_problem_fields_is_not_counted_as_a_new_fix(director, monkeypatch):
    module, chapter, _ = director
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director', module)
    spec = importlib.util.spec_from_file_location('artifact_editor.chapter.isolated_noop_repair',
        Path(module.__file__).with_name('director_action.py'))
    action = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(action)
    shot = dict(index='31', do_not_animate=False, source_image=False, sequence_parent=None,
                metadata=dict(description='A quiet valley.', prompt='A quiet valley.',
                              animation_prompt=module.AMBIENT_HOLD_PROMPT))
    result = coverage_result(changes=dict(animation_prompt=module.AMBIENT_HOLD_PROMPT))
    result['issues'][0].update(problem_fields=[], motion_scope='ambient_only', existing_motion_quote='')
    labels = []
    def model(prompt, **kwargs):
        label = kwargs.get('label', '')
        labels.append(label)
        if label.startswith('Director writing recommended image prompt'):
            return {'description': 'A quiet valley with distant trees.',
                    'image_prompt': 'A quiet valley with distant trees.'}
        if label.startswith('Director sanity-checking recommended prompt'):
            return {'valid': True, 'reason': 'The prompt retains the narrated setting.'}
        return result
    action_result = action.review_action(SimpleNamespace(json_prompt=model), chapter, shot,
        [dict(phrase='5', event='A valley is seen.', source_quote='safe and sound.',
              priority='supporting', needs_motion=False)], 'safe and sound.', {}, lambda _: True)
    assert len(labels) == 4
    assert not action_result['issues'][0]['manual_change_required']
    assert action_result['issues'][0]['recommended_new_image_prompt'] == 'A quiet valley with distant trees.'


@pytest.mark.parametrize('substantive_edit', [False, True])
def test_coverage_cast_can_remain_unchanged_when_flagged_depiction_is_repaired(
        director, monkeypatch, substantive_edit):
    module, chapter, _ = director
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director', module)
    spec = importlib.util.spec_from_file_location('artifact_editor.chapter.isolated_same_cast_repair',
        Path(module.__file__).with_name('director_action.py'))
    action = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(action)
    shot = dict(index='31', do_not_animate=False, source_image=False, sequence_parent=None,
                metadata=dict(scene_characters='Fox', description='Fox alone.', prompt='Fox alone.',
                              animation_prompt=module.AMBIENT_HOLD_PROMPT))
    still = 'Fox holds her returned cub safely.' if substantive_edit else 'Fox alone.'
    finding = dict(target='image', index='31', reason='Fix the depiction while retaining the same cast.',
                   confidence_percent=100, source_quote='safe and sound.', manual_change_required=False,
                   motion_scope='ambient_only', problem_fields=['description', 'prompt', 'scene_characters'],
                   changes=dict(description=still, prompt=still, scene_characters='Fox'), existing_motion_quote='')
    from copy import deepcopy
    labels = []
    def model(prompt, **kwargs):
        label = kwargs.get('label', '')
        labels.append(label)
        if label.startswith('Director writing recommended image prompt'):
            return {'description': still, 'image_prompt': still, 'scene_characters': 'Fox'}
        if label.startswith('Director sanity-checking recommended prompt'):
            return {'valid': True, 'reason': 'The depicted state matches the source.'}
        return dict(summary='Correct the depiction.', issues=[deepcopy(finding)])
    result = action.review_action(SimpleNamespace(json_prompt=model), chapter, shot,
        [dict(phrase='5', event='Fox returns her cub safely.', source_quote='safe and sound.',
              priority='supporting', needs_motion=False)], 'safe and sound.', {'Fox': {}}, lambda _: True)
    assert result['issues'][0]['manual_change_required'] is False
    assert result['issues'][0]['changes']['scene_characters'] == 'Fox'
    assert len(labels) == (1 if substantive_edit else 4)
    assert not chapter.save_timeline.called


@pytest.mark.parametrize('changes_effective_profile', [False, True])
@pytest.mark.parametrize('empty_override', [False, True])
def test_coverage_can_repair_rendered_character_profile_through_its_actual_override(
        director, monkeypatch, changes_effective_profile, empty_override):
    import json
    from copy import deepcopy
    module, chapter, _ = director
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director', module)
    spec = importlib.util.spec_from_file_location('artifact_editor.chapter.isolated_profile_provenance',
        Path(module.__file__).with_name('director_action.py'))
    action = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(action)
    shot = dict(index='31', do_not_animate=False, source_image=False, sequence_parent=None,
                metadata=dict(scene_characters='Fox', description='Fox holds her cub.', prompt='Fox holds her cub.',
                              animation_prompt=module.AMBIENT_HOLD_PROMPT),
                image_generation_scene=dict(characters={'Fox': {'description': 'A bear in armor.'}}))
    if empty_override:
        shot['metadata']['Fox_description'] = ''
    context = [dict(event='Fox returns her cub.', characters=['Fox'], source_quote='safe and sound.')]
    profile = 'A red fox.' if changes_effective_profile else 'A bear in armor.'
    result = dict(summary='Fix the character profile.', issues=[dict(
        target='image', index='31', reason='The cast is right but its rendered description is wrong.',
        confidence_percent=100, source_quote='safe and sound.', manual_change_required=False,
        motion_scope='ambient_only', problem_fields=['description', 'prompt', 'scene_characters'],
        changes=dict(description='Fox holds her cub.', prompt='Fox holds her cub.', scene_characters='Fox',
                     Fox_description=profile), existing_motion_quote='')])
    prompts = []
    def model(prompt, **kwargs):
        label = kwargs.get('label', '')
        if label.startswith('Director writing recommended image prompt'):
            return {'description': 'Fox and her cub remain together.',
                    'image_prompt': 'Fox and her cub remain together.',
                    'scene_characters': 'Fox'}
        if label.startswith('Director sanity-checking recommended prompt'):
            return {'valid': True, 'reason': 'The cast remains source-consistent.'}
        prompts.append(prompt)
        data = json.loads(prompt.split('\n')[1])
        assert data['source_actor_context'] == context
        assert data['character_description_fields'] == [dict(character='Fox', editable_field='Fox_description',
            rendered_path='image_generation_scene.characters.Fox.description')]
        return deepcopy(result)
    review = action.review_action(SimpleNamespace(json_prompt=model), chapter, shot,
        [dict(phrase='5', event='Fox returns her cub.', source_quote='safe and sound.',
              priority='supporting', needs_motion=False)], 'safe and sound.', {'Fox': {'name': 'Fox'}},
        lambda _: True, source_actor_context=context)
    assert review['issues'][0]['manual_change_required'] is False
    assert len(prompts) == (1 if changes_effective_profile else 2)
    if not changes_effective_profile:
        assert review['issues'][0]['recommended_new_image_prompt'] == 'Fox and her cub remain together.'
    assert not chapter.save_timeline.called


def test_coverage_grounds_actor_roles_in_prior_anchored_events_without_future_facts(director, monkeypatch):
    module, chapter, _ = director
    chapter.soup = BeautifulSoup('<chapter><paragraph><image index="86" prompt="Travel"/>'
        '<phrase index="1">I am an American.</phrase><phrase index="2">A fellow was on a horse.</phrase>'
        '<image index="87" prompt="Valley" animation_prompt="Hold"/>'
        '<phrase index="3">We saw a town and a fortress.</phrase><image index="88" prompt="Later"/>'
        '<phrase index="4">He handed me his manuscript.</phrase></paragraph></chapter>', 'xml')
    def phrase_ids(image):
        phrases = []
        for tag in image.find_all_next(['image', 'phrase']):
            if tag.name == 'image': break
            phrases.append(tag['index'])
        return phrases
    package = ModuleType('artifact_editor.chapter'); package.__path__ = []
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter', package)
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.plot_outline', SimpleNamespace(shot_phrase_ids=phrase_ids))
    monkeypatch.setattr(module, 'context_fitter', lambda: lambda _: True)
    outline = [dict(phrase='1', event='The stranger states he is an American.', characters=['Stranger'], source_quote='I am an American.'),
               dict(phrase='2', event='The knight sits on a horse.', characters=['Knight'], source_quote='A fellow was on a horse.'),
               dict(phrase='3', event='The stranger and knight see a town and fortress.', characters=['Stranger','Knight'], source_quote='We saw a town and a fortress.'),
               dict(phrase='4', event='The stranger hands over the manuscript.', characters=['Stranger'], source_quote='He handed me his manuscript.')]
    review = coverage_result('87'); review['issues'][0]['source_quote'] = outline[2]['source_quote']
    action = Mock(return_value=review)
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director_action', SimpleNamespace(review_action=action))
    checkpoint = SimpleNamespace(record={'done': {}}, done=lambda key: key in {'coverage:86','coverage:88'},
        start=Mock(), finish=Mock(), llm_for=lambda llm, key: llm)
    source = '\n\n'.join(p.get_text() for p in chapter.soup.find_all('phrase'))
    module._check_plot_coverage(SimpleNamespace(), chapter, chapter, str(chapter.soup), source,
        {}, {}, {}, dict(plot_outline=outline, passes=[]), lambda *args: None, checkpoint=checkpoint)
    action.assert_called_once()
    context = action.call_args.kwargs['source_actor_context']
    assert [item['event'] for item in context] == [beat['event'] for beat in outline[:3]]


def test_plot_analysis_resumes_after_successful_outline_substeps(resumable_production, monkeypatch):
    module, chapter, _, _, _ = resumable_production
    spec = importlib.util.spec_from_file_location('artifact_editor.chapter.plot_outline',
        Path(module.__file__).with_name('plot_outline.py'))
    plot = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plot)
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.plot_outline', plot)
    beat = dict(id='e1', phrase='5', event='Fox returns her cub safely.', depiction='state',
                priority='important', visual_focus='Fox and the cub.')
    analyze = Mock(side_effect=[RuntimeError('Causal analysis interrupted'),
                                dict(beats=[beat], characters=[])])
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.plot_guardian',
        SimpleNamespace(analyze=analyze, audit_depictions=lambda llm, rows, beats, fits, **kwargs: beats))
    labels = []
    def model(prompt, *, label, **kwargs):
        labels.append(label)
        if label in {'Director outlining the plot', 'Director verifying plot outline'}:
            return dict(beats=[dict(phrase='5', event=beat['event'], depiction='state')])
        return dict(summary='No narrative errors.', issues=[])
    sys.modules['artifact_editor'].llm.json_prompt = model
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director_action',
                        SimpleNamespace(review_action=Mock(return_value=coverage_result())))
    with pytest.raises(RuntimeError, match='Causal analysis interrupted'):
        module.direct_chapter(chapter)
    module.direct_chapter(chapter)
    assert labels.count('Director outlining the plot') == 1
    assert labels.count('Director verifying plot outline') == 1
    assert analyze.call_count == 2
    assert plot.load_plot_analysis(chapter)['beats'][0]['needs_motion'] is False


@pytest.mark.parametrize('change', ['source', 'plan', 'guidance', 'characters', 'props', 'media'])
def test_changed_inputs_invalidate_saved_director_progress(resumable_production, monkeypatch, change):
    module, chapter, outline, continuity, narrative = resumable_production
    review = Mock(return_value=coverage_result())
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director_action', SimpleNamespace(review_action=review))
    module.direct_chapter(chapter)
    if change == 'source':
        chapter.soup.phrase.string = 'At last they were safe and sound.'
    elif change == 'plan':
        chapter.soup.image['description'] = 'A revised composition'
    elif change == 'guidance':
        outline.load_director_guidance.return_value = 'Keep the cub visible.'
    elif change == 'characters':
        sys.modules['artifact_editor.characters.characters'].get_book_catalog = lambda *a, **kw: {
            'Fox': {'name': 'Fox', 'description': 'A red fox'}}
    elif change == 'props':
        sys.modules['artifact_editor.props.props'].get_all_props = lambda _: {'basket': {'description': 'A basket'}}
    else:
        chapter.soup.image['src'] = 'new-selection.png'
    module.direct_chapter(chapter)
    assert outline.ensure_plot_outline.call_count == 2
    assert continuity.call_count == 2
    assert narrative.call_count == 2
    assert review.call_count == 2


def test_mid_review_character_edit_cannot_be_saved_as_a_successful_checkpoint(resumable_production, monkeypatch):
    module, chapter, outline, _, narrative = resumable_production
    characters = sys.modules['artifact_editor.characters.characters']
    def edit_during_review(*args, **kwargs):
        characters.get_book_catalog = lambda *a, **kw: {'Fox': {'name': 'Fox', 'description': 'Changed externally'}}
        return dict(summary='Reviewed the previous character data.', issues=[])
    narrative.side_effect = edit_during_review
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director_action',
                        SimpleNamespace(review_action=Mock(return_value=coverage_result())))
    with pytest.raises(ValueError, match='character/prop data changed'):
        module.direct_chapter(chapter)
    saved = sys.modules['artifact_editor.chapter.director_progress'].read(chapter)
    assert not saved['done'].get('narrative:1:group:1')
    narrative.side_effect = None
    module.direct_chapter(chapter)
    assert outline.ensure_plot_outline.call_count == 2


def test_loop_preparation_retries_changed_inputs_with_a_bound(director, monkeypatch):
    module, chapter, _ = director
    progress = sys.modules['artifact_editor.chapter.director_progress']
    prepare = Mock(side_effect=[progress.DirectorInputsChanged('changed'), {'status': 'reviewed'}])
    monkeypatch.setattr(module, '_direct_chapter', prepare)
    messages = []
    assert module.direct_chapter(chapter, prepare_only=True, retry_input_changes=True,
                                 progress=lambda p, m: messages.append(m)) == {'status': 'reviewed'}
    assert prepare.call_count == 2
    assert prepare.call_args.kwargs['resume'] is True
    assert messages and 'updated plan' in messages[0]
    prepare.side_effect = progress.DirectorInputsChanged('changed again')
    with pytest.raises(progress.DirectorInputsChanged):
        module.direct_chapter(chapter, prepare_only=True, retry_input_changes=True)
    assert prepare.call_count == 5


def test_mid_review_media_edit_is_preserved_and_invalidates_the_checkpoint(resumable_production, monkeypatch):
    module, chapter, outline, _, narrative = resumable_production
    def select_another_image(*args, **kwargs):
        chapter.soup.image['src'] = 'user-selected.png'
        return dict(summary='The old plan passed.', issues=[])
    narrative.side_effect = select_another_image
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director_action',
                        SimpleNamespace(review_action=Mock(return_value=coverage_result())))
    with pytest.raises(ValueError, match='plan changed during director review'):
        module.direct_chapter(chapter)
    assert chapter.soup.image['src'] == 'user-selected.png'
    assert not chapter.save_timeline.called
    saved = sys.modules['artifact_editor.chapter.director_progress'].read(chapter)
    assert not saved['done'].get('narrative:1:group:1')
    narrative.side_effect = None
    module.direct_chapter(chapter)
    assert outline.ensure_plot_outline.call_count == 2
    assert chapter.soup.image['src'] == 'user-selected.png'


def test_progress_reset_preserves_plan_and_cannot_race_active_review(director):
    module, chapter, _ = director
    progress = sys.modules['artifact_editor.chapter.director_progress']
    module.direct_chapter(chapter, reviewer=lambda _: correction(description='Safe reunion.'), max_passes=1, resume=True)
    before = str(chapter.soup)
    from filelock import Timeout
    with progress.lock(chapter):
        with pytest.raises(Timeout):
            progress.reset(chapter)
    assert progress.path(chapter).is_file()
    progress.reset(chapter)
    assert progress.read(chapter)['reset'] is True
    assert progress.summary(chapter) is None
    assert str(chapter.soup) == before


@pytest.mark.parametrize('result_kind', ['repair', 'bad_start_frame', 'false_approval', 'wrong_shot'])
def test_decisive_action_check_catches_casey_swing_omitted_by_general_review(
        director, monkeypatch, result_kind):
    module, chapter, _ = director
    import json
    path = Path(sys.modules['const'].LIBRARY_DIR) / chapter.bookdir / 'config.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'genres': ['baseball', 'poetry']}))
    quote = "And now the air is shattered by the force of Casey's blow."
    chapter.soup = BeautifulSoup(
        '<chapter><paragraph><image index="61"/><phrase index="0">The pitcher holds the ball,</phrase>'
        '<image index="63" sequence_parent="61" src="selected.png" animated_src="selected.mp4" '
        'extension_prompt="Use the previous shot." '
        'animation_prompt="The pitcher releases the ball and follows through."/>'
        f'<phrase index="1">and now he lets it go, {quote}</phrase>'
        '<image index="67"/><phrase index="2">Mighty Casey has struck out.</phrase></paragraph></chapter>', 'xml')
    before = [str(tag) for tag in chapter.soup.find_all('phrase')]
    motion = 'Casey swings the bat through the strike zone once. It misses the ball, then Casey holds the follow-through.'
    changes = {'description': 'Side view of Casey at home plate, bat raised before the swing.',
               'extension_prompt': 'Recompose the inherited image into a pre-action starting frame showing Casey and the full bat at home plate, before his swing.',
               'animation_prompt': motion}
    monkeypatch.setattr(module, 'context_fitter', lambda: lambda _: True)

    def model(prompt, *, label, response_schema, **kwargs):
        assert kwargs.get('force') is not True
        if 'Director reviewing' in label:
            return {'summary': 'No further narrative findings.', 'issues': []}
        if label in {'Director outlining the plot', 'Director verifying plot outline'}:
            assert 'The pitcher releases the ball and follows through.' not in prompt
            assert 'never to a later phrase that only reports its result or aftermath' in prompt
            assert 'make that a separate state beat anchored to the outcome phrase' in prompt
            return {'beats': [{'phrase': '999' if result_kind == 'wrong_shot' else '1',
                               'event': 'Casey swings and misses',
                               'depiction': 'physical_action'}]}
        if label in {'Plot guardian checking the complete script', 'Plot guardian repairing the complete script analysis'}:
            return {'beats': [{'id': 'e1', 'phrase': '999' if result_kind == 'wrong_shot' else '1',
                               'event': 'Casey swings and misses', 'depiction': 'physical_action',
                               'priority': 'critical', 'why': 'Resolves the game',
                               'visual_focus': 'The swing misses the ball', 'tension': 100,
                               'causes': [], 'characters': []}], 'characters': []}
        if label == 'Plot guardian verifying narrated movement':
            return {'corrections': []}
        if label == 'Director correcting coverage citation · Image 63':
            return {'existing_motion_quote': ''}
        if label == 'Director checking plot coverage only · Image 63':
            return {'covered': False, 'confidence_percent': 95,
                    'reason': 'Needs the full correction review.', 'existing_motion_quote': ''}
        assert label in {'Director checking decisive action · Image 63',
                         'Director correcting decisive action · Image 63'}
        assert 'When a swing explicitly misses, the bat does not contact the ball' in prompt
        proposes_repair = result_kind in {'repair', 'bad_start_frame'}
        repaired = proposes_repair and motion in prompt
        canonical_staged = 'misses the incoming baseball' in prompt
        return {'summary': 'Check the swing.', 'issues': [{
            'target': 'image', 'index': '63', 'source_quote': quote, 'confidence_percent': 95,
            'reason': 'The pitch alone omits Casey’s swing.',
            'manual_change_required': repaired and result_kind == 'bad_start_frame',
            'motion_scope': 'single_action', 'changes': dict(changes) if proposes_repair and not repaired else {},
            'existing_motion_quote': (motion if repaired else
                                      'Casey swings the bat once through the strike zone and misses the incoming baseball.'
                                      if canonical_staged else '' if proposes_repair else motion),
        }]}

    monkeypatch.setattr(sys.modules['artifact_editor'].llm, 'json_prompt', model, raising=False)
    continuity_module(module, monkeypatch)
    for stem in ('director_action', 'plot_guardian', 'plot_outline'):
        name = 'artifact_editor.chapter.' + stem
        spec = importlib.util.spec_from_file_location(name, Path(module.__file__).with_name(stem + '.py'))
        imported = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(imported)
        monkeypatch.setitem(sys.modules, name, imported)
    continuity = lambda _: {'summary': 'Keep sequence.', 'issues': []}
    if result_kind == 'repair':
        report = module.direct_chapter(chapter, continuity_reviewer=continuity)
        assert report['passes'][-2]['issues'][0]['application_status'] == 'applied'
        assert report['passes'][-1]['issues'][0]['application_status'] == 'coverage_verified'
        assert 'misses the' in chapter.soup.find('image', index='63')['animation_prompt']
        assert 'ball' in chapter.soup.find('image', index='63')['animation_prompt']
        assert 'connects with the ball' not in chapter.soup.find('image', index='63')['animation_prompt']
        assert 'pre-action starting frame' in chapter.soup.find('image', index='63')['extension_prompt']
        outline = sys.modules['artifact_editor.chapter.plot_outline']
        assert outline.ensure_plot_outline(chapter, llm=Mock(), fits=lambda _: False) == report['plot_outline']
        assert not outline.shot_plot_context(chapter, chapter.soup.find('image', index='61'))
        assert 'Casey swings and misses' in outline.shot_plot_context(chapter, chapter.soup.find('image', index='63'))
    else:
        with pytest.raises(ValueError, match='plot outline|plot beats|plot events|does not yet cover'):
            module.direct_chapter(chapter, continuity_reviewer=continuity)
        assert chapter.soup.find('image', index='63')['animation_prompt'].startswith('The pitcher')
    image = chapter.soup.find('image', index='63')
    assert (image['src'], image['animated_src']) == ('selected.png', 'selected.mp4')
    assert [str(tag) for tag in chapter.soup.find_all('phrase')] == before
    if result_kind == 'repair':
        chapter.soup.find('phrase', index='1').string = 'Casey watches the pitch.'
        assert outline.load_plot_outline(chapter) == []


@pytest.mark.parametrize('actor,event,still', [
    ('Rosa', 'Rosa swings and misses the ball.', 'Rosa waits with a bat.'),
    ('Jun', 'Jun swings and misses the ball.', 'Jun waits with a bat.'),
    ('Casey', 'Casey swings and misses the ball.', 'Casey waits with a bat.'),
    ('Ada', 'Ada misses the departing train.', 'Ada stands on the platform.'),
])
def test_action_review_preserves_source_actors_without_canned_repairs(director, monkeypatch, actor, event, still):
    module, chapter, _ = director
    chapter.soup.phrase.string = event
    chapter.soup.image.attrs.update(description=still, prompt=still, animation_prompt=event)
    shot = module.plan_snapshot(chapter, {actor})['shots'][0]
    beat = dict(event=event, needs_motion=True, source_quote=event)
    finding = dict(target='image', index='31', reason='The movement and result are visible.',
                   confidence_percent=100, source_quote=event, manual_change_required=False,
                   motion_scope='single_action', changes={}, existing_motion_quote=event)
    model = Mock(return_value=dict(summary='Covered.', issues=[finding]))
    action = load_action(module, monkeypatch)
    result = action.review_action(SimpleNamespace(json_prompt=model), chapter, shot, [beat],
                                  event, {actor}, lambda _: True)
    assert result['issues'][0]['changes'] == {}
    assert not result['issues'][0]['manual_change_required']
    model.assert_called_once()
    prompt = model.call_args.args[0]
    assert 'Mudville' not in prompt
    assert 'baseball' not in prompt
    assert 'Casey' not in prompt or actor == 'Casey'


def test_action_review_reuses_saved_result_only_when_prompt_hash_matches(director, monkeypatch):
    module, chapter, _ = director
    event = 'Ada opens the door.'
    chapter.soup.phrase.string = event
    chapter.soup.image.attrs.update(description='Ada opens the door.', prompt='Ada opening a door.',
                                    animation_prompt='Ada opens the door and holds it open.')
    shot = module.plan_snapshot(chapter, {'Ada'})['shots'][0]
    beat = dict(event=event, needs_motion=True, source_quote=event)
    finding = dict(target='image', index='31', reason='The action is visible.',
                   confidence_percent=100, source_quote=event, manual_change_required=False,
                   motion_scope='single_action', changes={}, existing_motion_quote=event)
    model = Mock(return_value=dict(summary='Covered.', issues=[finding]))
    action = load_action(module, monkeypatch)
    llm = SimpleNamespace(json_prompt=model)

    first = action.review_action(llm, chapter, shot, [beat], event, {'Ada'}, lambda _: True)
    cached = dict(prompt_hash=first['_director_prompt_hash'], review=first)
    reused = action.review_action(llm, chapter, shot, [beat], event, {'Ada'}, lambda _: True,
                                  _cached_review=cached)
    assert reused['issues'] == first['issues']
    model.assert_called_once()

    shot['metadata']['description'] = 'Ada waits beside the open door.'
    action.review_action(llm, chapter, shot, [beat], event, {'Ada'}, lambda _: True,
                          _cached_review=cached)
    assert model.call_count == 2


def test_coverage_only_accepts_evidence_without_requesting_corrections(director, monkeypatch):
    module, chapter, _ = director
    event = 'Ada opens the door and holds it open.'
    chapter.soup.phrase.string = event
    chapter.soup.image.attrs.update(description='Ada stands before a closed door.',
                                    animation_prompt=event)
    shot = module.plan_snapshot(chapter, {'Ada'})['shots'][0]
    beat = dict(event=event, needs_motion=True, source_quote=event)
    model = Mock(return_value=dict(covered=True, confidence_percent=95,
                                  reason='Ada opens the door through its outcome.',
                                  existing_motion_quote=event))
    action = load_action(module, monkeypatch)
    llm = SimpleNamespace(json_prompt=model)
    first = action.review_action(llm, chapter, shot, [beat], event, {'Ada'}, lambda _: True,
                                 _coverage_only=True)
    module.validate_review(first, chapter, event, {'Ada'})
    assert first['issues'][0]['changes'] == {}
    assert first['issues'][0]['validation_status'] == 'source_verified'
    assert model.call_args.kwargs['max_output_tokens'] == 512
    assert 'changes' not in model.call_args.kwargs['response_schema']['properties']
    cached = dict(prompt_hash=first['_director_prompt_hash'], review=first)
    reused = action.review_action(llm, chapter, shot, [beat], event, {'Ada'}, lambda _: True,
                                  _coverage_only=True, _cached_review=cached)
    module.validate_review(reused, chapter, event, {'Ada'})
    assert reused['issues'] == first['issues']
    model.assert_called_once()
    shot['metadata']['description'] = 'Ada waits near a closed door.'
    action.review_action(llm, chapter, shot, [beat], event, {'Ada'}, lambda _: True,
                          _coverage_only=True, _cached_review=cached)
    assert model.call_count == 2


@pytest.mark.parametrize('overrides', [
    {'covered': False}, {'confidence_percent': 89}, {'confidence_percent': True},
    {'existing_motion_quote': 'Invented movement.'}, {'reason': ''},
])
def test_coverage_only_falls_back_to_full_review(director, monkeypatch, overrides):
    module, chapter, _ = director
    event = 'Ada opens the door.'
    chapter.soup.phrase.string = event
    chapter.soup.image['animation_prompt'] = event
    shot = module.plan_snapshot(chapter, {'Ada'})['shots'][0]
    beat = dict(event=event, needs_motion=True, source_quote=event)
    compact = dict(covered=True, confidence_percent=95, reason='Covered.', existing_motion_quote=event)
    compact.update(overrides)
    full = dict(summary='Full review.', issues=[dict(
        target='image', index='31', reason='The opening is visible.', confidence_percent=95,
        source_quote=event, changes={}, problem_fields=[], manual_change_required=False,
        motion_scope='single_action', existing_motion_quote=event)])
    model = Mock(side_effect=[compact, full])
    action = load_action(module, monkeypatch)
    result = action.review_action(SimpleNamespace(json_prompt=model), chapter, shot, [beat],
                                  event, {'Ada'}, lambda _: True, _coverage_only=True)
    assert result['summary'] == 'Full review.'
    assert model.call_count == 2
    assert model.call_args.kwargs['max_output_tokens'] == 2048


@pytest.mark.parametrize('confidence,accepted', [(79, False), (85, True)])
def test_coverage_only_accepts_evidenced_motion_free_sound(director, monkeypatch, confidence, accepted):
    module, chapter, _ = director
    event = 'A third knock sounded through the house.'
    chapter.soup.phrase.string = event
    chapter.soup.image['description'] = 'Mr. White stands rigid beside the closed door.'
    shot = module.plan_snapshot(chapter, {'Mr. White'})['shots'][0]
    beat = dict(event=event, needs_motion=False, priority='critical', source_quote=event)
    model = Mock(return_value=dict(covered=True, confidence_percent=confidence,
                                   reason='The narration supplies the knock; the still shows his reaction.',
                                   existing_motion_quote=chapter.soup.image['description']))
    action = load_action(module, monkeypatch)
    result = action.check_coverage_only(SimpleNamespace(json_prompt=model), chapter, shot, [beat],
                                        event, lambda _: True)
    assert (result is not None) == accepted


@pytest.mark.parametrize('supporting,expected', [(False, False), (True, True)])
def test_coverage_only_state_evidence_respects_motion_rules(director, monkeypatch, supporting, expected):
    module, chapter, _ = director
    event = 'Ada holds the door open.'
    chapter.soup.phrase.string = event
    chapter.soup.image.attrs.update(description='A closed door.', prompt='A closed door.',
                                    animation_prompt=event)
    shot = module.plan_snapshot(chapter, {'Ada'})['shots'][0]
    beat = dict(event=event, needs_motion=False, source_quote=event,
                priority='supporting' if supporting else 'important')
    model = Mock(return_value=dict(covered=True, confidence_percent=95, reason='A held door.',
                                  existing_motion_quote=event))
    action = load_action(module, monkeypatch)
    result = action.check_coverage_only(SimpleNamespace(json_prompt=model), chapter, shot,
                                        [beat], event, lambda _: True)
    assert (result is not None) is expected


def test_coverage_only_does_not_accept_disabled_required_motion(director, monkeypatch):
    module, chapter, _ = director
    event = 'Ada opens the door.'
    chapter.soup.image['do_not_animate'] = '1'
    chapter.soup.image['animation_prompt'] = event
    shot = module.plan_snapshot(chapter, {'Ada'})['shots'][0]
    action = load_action(module, monkeypatch)
    model = Mock()
    assert action.check_coverage_only(SimpleNamespace(json_prompt=model), chapter, shot,
        [dict(event=event, needs_motion=True, source_quote=event)], event, lambda _: True) is None
    model.assert_not_called()


def load_action(module, monkeypatch):
    """Load the real action boundary against the isolated Director fixture."""
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director', module)
    name = 'artifact_editor.chapter.director_action'
    spec = importlib.util.spec_from_file_location(name, Path(module.__file__).with_name('director_action.py'))
    action = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(action)
    return action


@pytest.mark.parametrize('sequence_parent,transformation,source_image,expected_manual', [
    (None, None, False, False),
    ('68', 'Recompose the inherited frame to show Fox safely reunited with her cub.', False, False),
    ('68', None, False, False),
    (None, None, True, True),
])
def test_state_plot_beat_updates_still_instead_of_failing_on_static_animation(
        director, monkeypatch, sequence_parent, transformation, source_image, expected_manual):
    module, chapter, _ = director
    quote = 'safe and sound.'
    beat = {'phrase': '5', 'event': 'The cub is returned safely.', 'needs_motion': False,
            'source_quote': quote}
    shot = module.plan_snapshot(chapter, {'Fox'})['shots'][0]
    if sequence_parent is not None:
        chapter.soup.image['sequence_parent'] = sequence_parent
        chapter.soup.image['extension_prompt'] = 'complete edit'
    if source_image:
        chapter.soup.image['source_image'] = '1'
    shot = module.plan_snapshot(chapter, {'Fox'})['shots'][0]
    still = 'Fox returns her cub safely beside the unburned tree.'
    observed_prompts = []

    def model(prompt, **kwargs):
        assert kwargs.get('force') is not True
        observed_prompts.append(prompt)
        correcting = kwargs.get('label', '').startswith('Director correcting')
        if correcting and sequence_parent is not None and transformation is None:
            changes = {'prompt': still}
        elif correcting:
            changes = {'description': still, 'prompt': still}
            if transformation:
                changes['extension_prompt'] = transformation
        else:
            changes = {'prompt': still}
        return {'summary': 'Add the missing story state to the still.', 'issues': [{
            'target': 'image', 'index': '31', 'reason': 'The existing still omits the safe return.',
            'source_quote': 'the cub is returned unharmed', 'confidence_percent': 95, 'manual_change_required': True,
            'motion_scope': 'ambient_only', 'changes': changes,
            'existing_motion_quote': ''}]}

    monkeypatch.setattr(sys.modules['artifact_editor'], 'llm', SimpleNamespace(json_prompt=model), raising=False)
    package = ModuleType('artifact_editor.chapter')
    package.__path__ = []
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter', package)
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director', module)
    action_name = 'artifact_editor.chapter.director_action'
    spec = importlib.util.spec_from_file_location(action_name, Path(module.__file__).with_name('director_action.py'))
    action = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(action)
    result = action.review_action(sys.modules['artifact_editor'].llm, chapter, shot, [beat],
                                  chapter.soup.get_text(' ', strip=True), {'Fox'}, lambda _: True)

    finding = result['issues'][0]
    assert finding['source_quote'] == quote
    assert finding['manual_change_required'] is expected_manual
    if expected_manual:
        assert finding['changes'] == {'description': still, 'prompt': still}
    else:
        expected = {'description': still, 'prompt': still}
        if sequence_parent is not None:
            if transformation:
                assert finding['changes']['extension_prompt'] == transformation
            else:
                assert finding['changes']['extension_prompt'].startswith('Recompose the inherited image')
            expected['extension_prompt'] = finding['changes']['extension_prompt']
        assert finding['changes'] == expected
    assert 'correct both the starting still description and image prompt' in observed_prompts[0]
    assert len(observed_prompts) == 2
    assert 'A static hold is valid' in observed_prompts[1]


def test_incomplete_extension_action_repair_gets_one_corrective_review(director, monkeypatch):
    module, chapter, _ = director
    chapter.soup.image['sequence_parent'] = '30'
    chapter.soup.image['extension_prompt'] = 'complete edit'
    shot = module.plan_snapshot(chapter, {'Fox'})['shots'][0]
    quote = 'safe and sound.'
    beat = {'phrase': '5', 'event': 'Fox brings her cub back safely.', 'needs_motion': True,
            'source_quote': quote}
    calls = []
    start = 'Fox carries her cub toward the unburned tree before setting it down.'
    animation = 'Fox gently sets the cub down beside the tree; they remain together.'

    def model(prompt, *, label, **kwargs):
        calls.append((prompt, label))
        corrected = label.startswith('Director correcting decisive action')
        changes = ({'animation_prompt': animation, 'description': start,
                    'extension_prompt': 'Reframe the inherited image to show Fox carrying her cub before the return.'}
                   if corrected else {
                    'animation_prompt': 'Hold the aftermath with Fox and her cub together.',
                    'extension_prompt': 'Extend the aftermath with the happy family.'})
        return {'summary': 'Review the safe return.', 'issues': [{
            'target': 'image', 'index': '31', 'reason': 'The inherited image starts after the action.',
            'source_quote': quote, 'confidence_percent': 95, 'manual_change_required': True,
            'motion_scope': 'single_action', 'changes': changes, 'existing_motion_quote': ''}]}

    monkeypatch.setattr(sys.modules['artifact_editor'], 'llm', SimpleNamespace(json_prompt=model), raising=False)
    package = ModuleType('artifact_editor.chapter')
    package.__path__ = []
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter', package)
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director', module)
    action_name = 'artifact_editor.chapter.director_action'
    spec = importlib.util.spec_from_file_location(action_name, Path(module.__file__).with_name('director_action.py'))
    action = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(action)

    result = action.review_action(sys.modules['artifact_editor'].llm, chapter, shot, [beat],
                                  chapter.soup.get_text(' ', strip=True), {'Fox'}, lambda _: True)

    assert len(calls) == 2
    assert calls[1][1] == 'Director correcting decisive action · Image 31'
    finding = result['issues'][0]
    assert finding['manual_change_required'] is False
    assert finding['changes']['description'] == start
    assert finding['changes']['extension_prompt'].startswith('Reframe the inherited image')


@pytest.mark.parametrize('sanity_passes', [1, 2, 3])
def test_manual_flag_recovers_with_recommended_prompt_and_bounded_sanity_retries(
        director, monkeypatch, sanity_passes):
    module, chapter, _ = director
    action = load_action(module, monkeypatch)
    source = 'Ada opens the door.'
    shot = dict(index='31', sequence_parent=None, do_not_animate=False, source_image=False,
                metadata=dict(description='Ada stands by a closed door.', prompt='Ada by a closed door.',
                              animation_prompt='Hold still.'))
    beat = dict(phrase='5', event=source, needs_motion=True, priority='critical', source_quote=source)
    calls = []

    def model(prompt, *, label, **kwargs):
        calls.append(label)
        if label.startswith(('Director checking decisive action', 'Director correcting decisive action')):
            return {'summary': 'The door opening is not animated.', 'issues': [dict(
                target='image', index='31', reason='Show Ada opening the door.', confidence_percent=95,
                source_quote=source, manual_change_required=True, motion_scope='ambient_only',
                changes={}, existing_motion_quote='', problem_fields=[])]}
        if label.startswith('Director writing recommended image prompt'):
            assert 'Produce the recommended new image prompt' in prompt
            assert all(field in prompt for field in ('description', 'prompt', 'animation_prompt'))
            return {'description': 'Ada reaches for the handle before opening the door.',
                    'image_prompt': 'Ada reaches for the handle before opening the door.',
                    'animation_prompt': 'Ada turns the handle and opens the door, then holds the open doorway.'}
        checks = len([item for item in calls if item.startswith('Director sanity-checking')])
        return {'valid': checks >= sanity_passes,
                'reason': 'The visual action matches the narration.' if checks >= sanity_passes else 'Still revise it.'}

    result = action.review_action(SimpleNamespace(json_prompt=model), chapter, shot, [beat], source,
                                  {}, lambda _: True)
    finding = result['issues'][0]
    assert finding['manual_change_required'] is False
    assert finding['recommended_new_image_prompt'] == finding['changes']['prompt']
    assert finding['recommended_prompt_attempts'] == sanity_passes
    assert len([label for label in calls if label.startswith('Director writing recommended')]) == sanity_passes


def test_recommended_prompt_recovery_ends_with_specific_error_after_three_failures(director, monkeypatch):
    module, chapter, _ = director
    action = load_action(module, monkeypatch)
    source = 'Ada opens the door.'
    shot = dict(index='31', sequence_parent=None, do_not_animate=False, source_image=False,
                metadata=dict(description='Ada stands by a closed door.', prompt='Ada by a closed door.',
                              animation_prompt='Hold still.'))
    beat = dict(phrase='5', event=source, needs_motion=True, priority='critical', source_quote=source)
    calls = []

    def model(prompt, *, label, **kwargs):
        calls.append(label)
        if label.startswith(('Director checking decisive action', 'Director correcting decisive action')):
            return {'summary': 'The door opening is not animated.', 'issues': [dict(
                target='image', index='31', reason='Show Ada opening the door.', confidence_percent=95,
                source_quote=source, manual_change_required=True, motion_scope='ambient_only',
                changes={}, existing_motion_quote='', problem_fields=[])]}
        if label.startswith('Director writing recommended image prompt'):
            return {'description': 'Ada opens the door.', 'image_prompt': 'Ada opens the door.',
                    'animation_prompt': 'Ada turns the handle, opens the door, and holds.'}
        return {'valid': False, 'reason': 'The action endpoint is not sufficiently specified.'}

    result = action.review_action(SimpleNamespace(json_prompt=model), chapter, shot, [beat], source,
                                  {}, lambda _: True)
    finding = result['issues'][0]
    assert finding['manual_change_required'] is False
    assert finding['recommended_prompt_failed'] is True
    assert finding['changes'] == {}
    assert finding['recommended_prompt_attempts'] == 3
    assert finding['coverage_validation_error'].startswith('Recommended prompt recovery exhausted after 3 attempts:')
    assert len([label for label in calls if label.startswith('Director writing recommended')]) == 3


def test_recommended_repair_reviews_projected_cast_without_mutating_chapter(director, monkeypatch):
    module, chapter, _ = director
    action = load_action(module, monkeypatch)
    chapter.get_scene = lambda image: {'characters': {
        tag: {'description': tag} for tag in image.get('scene_characters', '').split(',') if tag}}
    shot = dict(index='31', metadata={'scene_characters': 'Fox', 'focus_character': 'Fox'},
                image_generation_scene={'characters': {'Fox': {'description': 'Fox'}}})
    catalog = {'Fox': {'name': 'Fox'}, 'Visitor': {'name': 'Visitor', 'aliases': ['Guest']}}
    candidate = dict(scene_characters='Fox, Guest', focus_character='Guest', description='A guest speaks.')
    projected = action.project_recommended_shot(chapter, shot, candidate, catalog)
    assert projected['metadata']['scene_characters'] == 'Fox,Visitor'
    assert projected['metadata']['focus_character'] == 'Visitor'
    assert 'Visitor' in projected['image_generation_scene']['characters']
    assert chapter.get_xml().find('image', index='31').get('scene_characters') is None
    assert shot['metadata']['scene_characters'] == 'Fox'
    with pytest.raises(ValueError, match='absent from the scene cast'):
        action.project_recommended_shot(chapter, shot,
            dict(scene_characters='Fox', focus_character='Visitor'), catalog)


def test_recommended_recovery_can_change_cast_and_review_the_result(director, monkeypatch):
    module, chapter, _ = director
    action = load_action(module, monkeypatch)
    chapter.get_scene = lambda image: {'characters': {
        tag: {'description': tag} for tag in image.get('scene_characters', '').split(',') if tag}}
    source = 'The visitor opens the door.'
    shot = dict(index='31', sequence_parent='12', do_not_animate=False, source_image=False,
                metadata=dict(description='Fox waits.', prompt='Fox waits.', scene_characters='Fox'))
    beat = dict(phrase='5', event=source, needs_motion=True, priority='critical', source_quote=source)
    catalog = {'Fox': {'name': 'Fox'}, 'Visitor': {'name': 'Visitor'}}

    def model(prompt, *, label, **kwargs):
        if label.startswith(('Director checking decisive action', 'Director correcting decisive action')):
            return {'summary': 'Missing action.', 'issues': [dict(
                target='image', index='31', reason='The visitor opens the door.', confidence_percent=95,
                source_quote=source, manual_change_required=True, motion_scope='ambient_only',
                changes={}, existing_motion_quote='', problem_fields=[])]}
        if label.startswith('Director writing recommended image prompt'):
            assert 'scene_characters' in kwargs['response_schema']['required']
            return dict(description='Visitor at the closed door.', image_prompt='Visitor at the closed door.',
                        scene_characters='Visitor', focus_character='Visitor',
                        animation_prompt='Visitor opens the door.', extension_prompt='Reframe to Visitor at the door.')
        assert label.startswith('Director sanity-checking')
        assert '"characters": {"Visitor":' in prompt
        return dict(valid=True, reason='The visitor opens the door.')

    result = action.review_action(SimpleNamespace(json_prompt=model), chapter, shot, [beat], source,
                                  catalog, lambda _: True)
    assert result['issues'][0]['changes']['scene_characters'] == 'Visitor'
    assert chapter.get_xml().find('image', index='31').get('scene_characters') is None


@pytest.mark.parametrize('actor,event,still', [
    ('Rosa', 'Rosa has struck out.', 'Rosa rests her bat after the strikeout.'),
    ('Jun', 'Jun won the match.', 'Jun holds the trophy after the match.'),
    ('Ada', 'Ada is safe.', 'Ada rests safely beside the unburned tree.'),
])
def test_state_repair_uses_model_composition_without_inventing_an_outcome(
        director, monkeypatch, actor, event, still):
    module, chapter, _ = director
    chapter.soup.phrase.string = event
    chapter.soup.image.attrs.update(sequence_parent='30', extension_prompt='complete edit')
    shot = module.plan_snapshot(chapter, {actor})['shots'][0]
    beat = dict(event=event, needs_motion=False, source_quote=event)
    def model(prompt, **kwargs):
        return dict(summary='Restore the missing state.', issues=[dict(
            target='image', index='31', reason='The starting image must establish the result.',
            source_quote=event, confidence_percent=95, manual_change_required=True,
            motion_scope='ambient_only', changes={'prompt': still}, existing_motion_quote='')])
    action = load_action(module, monkeypatch)
    result = action.review_action(SimpleNamespace(json_prompt=model), chapter, shot, [beat],
                                  event, {actor}, lambda _: True)
    finding = result['issues'][0]
    assert not finding['manual_change_required']
    assert finding['changes']['description'] == still
    assert finding['changes']['prompt'] == still
    assert still in finding['changes']['extension_prompt']
    assert 'Mudville' not in str(finding)
    assert 'scoreboard' not in str(finding)
    assert 'Casey' not in str(finding)


@pytest.mark.parametrize('actor', ['Rosa', 'Jun', 'Casey'])
def test_approach_requires_model_review_even_with_matching_staging_words(director, monkeypatch, actor):
    module, chapter, _ = director
    event = f"{actor} advances to the batter's box."
    chapter.soup.phrase.string = event
    chapter.soup.image.attrs.update(
        description=f"{actor} stands outside the batter's box, not yet in the batter's box.",
        prompt=f"{actor} stands outside the batter's box.",
        animation_prompt=f"{actor} walks to home plate and steps into the batter's box.")
    shot = module.plan_snapshot(chapter, {actor})['shots'][0]
    beat = dict(event=event, needs_motion=True, source_quote=event)
    model = Mock(side_effect=RuntimeError('Review boundary reached'))
    action = load_action(module, monkeypatch)
    with pytest.raises(RuntimeError, match='Review boundary reached'):
        action.review_action(SimpleNamespace(json_prompt=model), chapter, shot, [beat],
                             event, {actor}, lambda _: True)
    model.assert_called_once()


@pytest.mark.parametrize('optional_speech,mixed', [(False, False), (True, False), (True, True)])
def test_state_review_preserves_proposed_framing_and_optional_speech(director, monkeypatch, optional_speech, mixed):
    module, chapter, _ = director
    event = 'The official announces the decision.'
    chapter.soup.phrase.string = event
    chapter.soup.image.attrs.update(sequence_parent='30', extension_prompt='complete edit')
    shot = module.plan_snapshot(chapter, {'The official'})['shots'][0]
    beat = dict(event=event, needs_motion=optional_speech, priority='supporting', source_quote=event)
    still = 'A close view of the official at the desk.'
    speech = 'The official announces the decision, then falls silent.'
    beats = [beat, dict(beat, event='A participant gestures.')] if mixed else [beat]
    def model(prompt, **kwargs):
        return dict(summary='Show the announcement.', issues=[dict(
            target='image', index='31', reason='Repair the framing.', source_quote=event,
            confidence_percent=95, manual_change_required=False,
            motion_scope='single_action' if optional_speech else 'ambient_only',
            changes={'description': still, 'prompt': still,
                     'animation_prompt': speech if optional_speech else module.AMBIENT_HOLD_PROMPT,
                     'extension_prompt': 'Reframe around the official at the desk.'}, existing_motion_quote='')])
    action = load_action(module, monkeypatch)
    result = action.review_action(SimpleNamespace(json_prompt=model), chapter, shot, beats,
                                  event, {'The official'}, lambda _: True)
    finding = result['issues'][0]
    assert not finding['manual_change_required']
    assert finding['changes']['description'] == finding['changes']['prompt'] == still
    assert finding['changes']['animation_prompt'] == (speech if optional_speech else module.AMBIENT_HOLD_PROMPT)
    assert 'umpire' not in str(finding)


@pytest.mark.parametrize('corrections', [2, 4, 6, 7])
def test_plot_coverage_applies_follow_up_repair_before_blocking(director, monkeypatch, corrections):
    module, chapter, _ = director
    beat = {'phrase': '5', 'event': 'The cub is returned safely.', 'needs_motion': False,
            'source_quote': 'safe and sound.'}
    checks = [
        {'summary': 'Add the missing state.', 'issues': [{
            'target': 'image', 'index': '31', 'reason': 'The still omits the safe return.',
            'source_quote': beat['source_quote'], 'confidence_percent': 95,
            'changes': {'description': 'Fox returns her cub safely and sound.' ,
                        'prompt': 'Fox returns her cub safely and sound.'},
            'existing_motion_quote': ''}]},
        {'summary': 'Make the follow-up concrete.', 'issues': [{
            'target': 'image', 'index': '31', 'reason': 'Clarify the extension.',
            'source_quote': beat['source_quote'], 'confidence_percent': 95,
            'changes': {'extension_prompt': 'Recompose the inherited image around Fox and her cub.'},
            'existing_motion_quote': ''}]},
        {'summary': 'The plot beat is now visible.', 'issues': [{
            'target': 'image', 'index': '31', 'reason': 'The starting still shows the safe return.',
            'source_quote': beat['source_quote'], 'confidence_percent': 95,
            'changes': {}, 'existing_motion_quote': 'safely and sound'}]},
    ]
    package = ModuleType('artifact_editor.chapter')
    package.__path__ = []
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter', package)
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director', module)
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.plot_outline',
                        SimpleNamespace(shot_phrase_ids=lambda image: ['5']))
    from copy import deepcopy
    for number in range(corrections - 2):
        extra = deepcopy(checks[1])
        extra['issues'][0]['changes'] = {'prompt': f'Fox holds her safe cub beside tree {number}.'}
        checks.insert(-1, extra)
    action_review = Mock(side_effect=checks)
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director_action',
                        SimpleNamespace(review_action=action_review))
    report = {'plot_outline': [beat], 'passes': []}
    source = ' '.join(p.get_text(' ', strip=True) for p in chapter.soup.find_all('phrase'))

    if corrections > 6:
        with pytest.raises(ValueError, match='after 6 corrections'):
            module._check_plot_coverage(
                SimpleNamespace(), chapter, chapter, str(chapter.soup), source,
                {'Fox': {'name': 'Fox'}}, {'Fox': {'name': 'Fox'}}, {}, report, lambda *_: None)
        assert action_review.call_count == 7
        return

    patches = module._check_plot_coverage(
        SimpleNamespace(), chapter, chapter, str(chapter.soup), source,
        {'Fox': {'name': 'Fox'}}, {'Fox': {'name': 'Fox'}}, {}, report, lambda *_: None)

    assert action_review.call_count == corrections + 1
    assert len(patches) == corrections
    assert chapter.soup.image['description'] == 'Fox returns her cub safely and sound.'
    assert chapter.soup.image['extension_prompt'] == 'Recompose the inherited image around Fox and her cub.'
    assert report['passes'][-1]['issues'][0]['application_status'] == 'coverage_verified'


def test_plot_coverage_repairs_invalid_review_before_failing(director, monkeypatch):
    module, chapter, _ = director
    beat = {'phrase': '5', 'event': 'The cub is returned safely.', 'needs_motion': False,
            'source_quote': 'safe and sound.'}
    package = ModuleType('artifact_editor.chapter')
    package.__path__ = []
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter', package)
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director', module)
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.plot_outline',
                        SimpleNamespace(shot_phrase_ids=lambda image: ['5']))
    recovered = coverage_result(changes={'description': 'Fox returns her cub safely and sound.',
                                         'prompt': 'Fox returns her cub safely and sound.'})
    verified = coverage_result(changes={})
    verified['issues'][0]['existing_motion_quote'] = 'Fox returns her cub safely and sound.'
    action_review = Mock(side_effect=[ValueError('Director returned invalid problem fields'),
                                      recovered, verified])
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director_action',
                        SimpleNamespace(review_action=action_review))
    report = {'plot_outline': [beat], 'passes': []}
    source = ' '.join(p.get_text(' ', strip=True) for p in chapter.soup.find_all('phrase'))

    patches = module._check_plot_coverage(
        SimpleNamespace(), chapter, chapter, str(chapter.soup), source,
        {'Fox': {'name': 'Fox'}}, {'Fox': {'name': 'Fox'}}, {}, report, lambda *_: None)

    assert action_review.call_count == 3
    feedback = action_review.call_args_list[1].kwargs['_coverage_feedback']
    assert feedback['require_plan_correction'] is True
    assert feedback['correction_error'] == 'Director returned invalid problem fields'
    assert len(patches) == 1
    assert report['passes'][-1]['issues'][0]['application_status'] == 'coverage_verified'


def test_review_rechecks_corrected_sequence_and_preserves_media_and_text(director):
    module, chapter, _ = director
    source = str(chapter.soup.phrase)
    prompts = []
    def review(prompt):
        prompts.append(prompt)
        if len(prompts) == 1:
            assert chapter.soup.image['description'] == 'Burning forest'
            return correction(description='Fox reunited with her cub.', prompt='Fox with her cub at the unburned tree.', animation_prompt='Fox holds her cub close and remains there.')
        assert 'Fox reunited with her cub.' in prompt
        assert chapter.soup.image['description'] == 'Fox reunited with her cub.'
        return {'summary': 'Faithful resolution.', 'issues': []}
    result = module.direct_chapter(chapter, reviewer=review)
    assert result['status'] == 'approved'
    assert len(result['passes']) == 2
    assert chapter.soup.image['src'] == 'existing.png'
    assert str(chapter.soup.phrase) == source
    assert chapter.soup.image['description'] == 'Fox reunited with her cub.'
    chapter.save_timeline.assert_called_once()


@pytest.mark.parametrize('changes', [{'src': 'replacement.png'}, {'frames': '100'}, {'sequence_parent': '0'}, {'Unknown_action': 'walks'}])
def test_model_cannot_edit_media_timing_topology_or_unknown_characters(director, changes):
    module, chapter, _ = director
    with pytest.raises(ValueError, match='may not change'):
        module.direct_chapter(chapter, reviewer=lambda _: correction(**changes))
    chapter.save_timeline.assert_not_called()
    assert chapter.soup.image['description'] == 'Burning forest'


def test_review_limit_retains_qualifying_changes(director):
    module, chapter, tmp = director
    result = module.direct_chapter(chapter, reviewer=lambda _: correction(description='Proposed fix'), max_passes=2)
    assert result['status'] == 'reviewed'
    assert chapter.soup.image['description'] == 'Proposed fix'
    assert '"status": "reviewed"' in next(tmp.rglob('director-review.json')).read_text()


@pytest.mark.parametrize('confidence,applied', [(49, False), (50, False), (79, False), (80, False), (81, True), (100, True)])
def test_confidence_routes_automatic_approval_and_low_findings(director, confidence, applied):
    module, chapter, _ = director
    result = correction(description='Corrected scene')
    result['issues'][0]['confidence_percent'] = confidence
    report = module.direct_chapter(chapter, reviewer=lambda _: result, max_passes=1)
    assert (chapter.soup.image['description'] == 'Corrected scene') is applied
    assert report['passes'][0]['issues'][0]['application_status'] == ('applied' if applied else 'pending_approval' if confidence >= 50 else 'skipped_low_confidence')


def test_saved_report_applies_only_qualifying_items_in_pass_order(director):
    module, chapter, _ = director
    first = correction(description='First correction')
    low = correction(description='Low confidence must not overwrite')
    low['issues'][0]['confidence_percent'] = 79
    last = correction(animation_prompt='Hold the reunited cub close.')
    last['issues'][0]['confidence_percent'] = 81
    report = dict(before=module.plan_snapshot(chapter, {'Fox'}), source_text=chapter.soup.phrase.get_text(),
                  passes=[first, low, last], status='blocked', error='Old review limit')
    module.apply_report_changes(chapter, report)
    assert chapter.soup.image['description'] == 'First correction'
    assert chapter.soup.image['animation_prompt'] == 'Hold the reunited cub close.'
    assert report['status'] == 'applied'
    assert report['passes'][1]['issues'][0]['application_status'] == 'pending_approval'
    assert chapter.soup.image['src'] == 'existing.png'


def test_saved_report_does_not_overwrite_subsequent_plan_edits(director):
    module, chapter, _ = director
    report = dict(before=module.plan_snapshot(chapter, {'Fox'}), source_text=chapter.soup.phrase.get_text(),
                  passes=[correction(description='Correction')])
    chapter.soup.image['description'] = 'New user edit'
    with pytest.raises(ValueError, match='plan changed'):
        module.apply_report_changes(chapter, report)
    assert chapter.soup.image['description'] == 'New user edit'


def test_invented_source_quote_is_rejected(director):
    module, chapter, _ = director
    result = correction(description='Proposed fix')
    result['issues'][0]['source_quote'] = 'The whole forest burned.'
    report = module.direct_chapter(chapter, reviewer=lambda _: result)
    assert report['status'] == 'reviewed'
    assert report['passes'][0]['issues'][0]['application_status'] == 'skipped_unsupported_source_quote'
    assert chapter.soup.image['description'] == 'Burning forest'
    chapter.save_timeline.assert_not_called()


def test_invented_citation_does_not_abort_independent_valid_finding(director):
    module, chapter, _ = director
    invalid = correction(description='Remove the mouse based on invented metadata')['issues'][0]
    invalid.update(source_quote='The Mouse is not present in the current scene.', confidence_percent=100)
    valid = correction(animation_prompt='Hold the reunited cub close.')['issues'][0]
    report = module.direct_chapter(chapter, reviewer=lambda _: dict(summary='Mixed evidence', issues=[invalid, valid]), max_passes=1)
    assert report['status'] == 'reviewed'
    assert invalid['application_status'] == 'skipped_unsupported_source_quote'
    assert valid['application_status'] == 'applied'
    assert chapter.soup.image['description'] == 'Burning forest'
    assert chapter.soup.image['animation_prompt'] == 'Hold the reunited cub close.'


def test_later_rescue_citation_cannot_authorize_rescue_during_anticipation(director):
    module, chapter, _ = director
    chapter.soup = BeautifulSoup('''<chapter><paragraph>
        <image index="13"/><phrase>The Lion fell into trouble.</phrase>
        <image index="16" description="Hold the lion's unease." animation_prompt="A quiet hold."/>
        <phrase>His life was to be saved by the keeping of the promise he had ridiculed.</phrase>
        <image index="17"/><phrase>Hunters caught the Lion and bound him with rope.</phrase>
        <image index="20"/><phrase>The Mouse gnawed the rope and set the Lion free.</phrase>
        </paragraph></chapter>''', 'xml')
    quote = 'The Mouse gnawed the rope and set the Lion free.'
    result = {'summary': 'Move rescue into the anticipation shot', 'issues': [{
        'target': 'image', 'index': '16', 'confidence_percent': 100,
        'reason': 'The full story contains a rescue.', 'source_quote': quote,
        'changes': {'description': 'The Mouse gnaws the rope and frees the Lion.'}}]}
    source = ' '.join(p.get_text() for p in chapter.soup.find_all('phrase'))
    assert module.source_supports_quote(source, quote)
    assert not module.source_supports_quote(module.narrated_prefix(chapter, chapter.soup.find('image', index='16')), quote)
    patches = module.validate_review(result, chapter, source, {'Lion', 'Mouse'})
    assert module._select_patches(result, patches) == []
    assert result['issues'][0]['application_status'] == 'skipped_unrevealed_source_quote'
    assert chapter.soup.find('image', index='16')['description'] == "Hold the lion's unease."


def test_repeated_rescue_is_flagged_across_intervening_capture_shot(director):
    module, _, _ = director
    rescue = 'The Mouse arrives beside the bound Lion and gnaws through the rope until the Lion can stand up freely and holds that position.'
    plan = {'shots': [
        {'index': '13', 'metadata': {'animation_prompt': 'The lion looks uneasy.'}},
        {'index': '16', 'metadata': {'animation_prompt': rescue}},
        {'index': '17', 'metadata': {'animation_prompt': 'Hunters capture the lion.'}},
        {'index': '20', 'metadata': {'animation_prompt': rescue.replace('arrives beside', 'stands beside')}},
    ]}
    candidates = module.animation_repetition_candidates(plan)
    assert any(c['earlier_image'] == '16' and c['later_image'] == '20' for c in candidates)
    prompt = module.review_prompt('Story text', {}, plan)
    assert 'FIRST CHECK REVEAL TIMING AND REPLAYED EVENTS' in prompt
    assert '"earlier_image": "16", "later_image": "20"' in prompt


def test_ambient_scope_cannot_keep_a_rescuer_arrival_or_replay_in_freeform_direction(director):
    module, chapter, _ = director
    result = correction(animation_prompt='The Mouse arrives, gnaws the rope, then stops chewing.')
    result['issues'][0]['motion_scope'] = 'ambient_only'
    module.direct_chapter(chapter, reviewer=lambda _: result, max_passes=1)
    assert chapter.soup.image['animation_prompt'] == module.AMBIENT_HOLD_PROMPT
    assert 'The Mouse arrives' not in chapter.soup.image['animation_prompt']
    assert result['issues'][0]['proposed_animation_prompt'].startswith('The Mouse arrives')


def test_resume_validates_pending_pass_without_reapplying_completed_passes(director):
    module, chapter, _ = director
    old = correction(description='Earlier correction')['issues'][0]
    old['application_status'] = 'applied'
    invalid = correction(description='Unsupported correction')['issues'][0]
    invalid['source_quote'] = 'The Mouse is not present in the current scene.'
    valid = correction(animation_prompt='Hold the final state.')['issues'][0]
    report = dict(after=module.plan_snapshot(chapter, {'Fox'}), source_text=chapter.soup.phrase.get_text(),
                  passes=[dict(summary='Completed', issues=[old]), dict(summary='Interrupted', issues=[invalid, valid])])
    module.apply_report_changes(chapter, report, resume=True)
    assert chapter.soup.image['description'] == 'Burning forest'
    assert chapter.soup.image['animation_prompt'] == 'Hold the final state.'
    assert old['application_status'] == 'applied'
    assert invalid['application_status'] == 'skipped_unsupported_source_quote'
    assert valid['application_status'] == 'applied'


@pytest.mark.parametrize('confidence', [None, -1, 101, True, '90%', 0.9])
def test_invalid_confidence_cannot_be_persisted_as_a_valid_review(director, confidence):
    module, chapter, _ = director
    result = correction(description='Proposed fix')
    result['issues'][0]['confidence_percent'] = confidence
    with pytest.raises(ValueError, match='confidence_percent'):
        module.validate_review(result, chapter, chapter.soup.phrase.get_text(), {'Fox'})


@pytest.mark.parametrize('confidence', [0, 65, 100])
def test_confidence_is_retained_with_each_finding(director, confidence):
    module, chapter, _ = director
    result = correction(description='Proposed fix')
    result['issues'][0]['confidence_percent'] = confidence
    module.validate_review(result, chapter, chapter.soup.phrase.get_text(), {'Fox'})
    assert result['issues'][0]['confidence_percent'] == confidence
    assert result['issues'][0]['confidence_source'] == 'director_self_assessment'


@pytest.mark.parametrize('prefix', ['metadata.', 'metadata_'])
def test_snapshot_paths_and_shot_labels_normalize_without_bypassing_validation(director, prefix):
    module, chapter, _ = director
    result = correction(**{prefix + 'Fox_action': 'holds her cub'})
    result['issues'][0]['target'] = 'shot 31'
    patches = module.validate_review(result, chapter, chapter.soup.phrase.get_text(), {'Fox'})
    assert patches[0][1] == {'Fox_action': 'holds her cub'}
    invalid = correction(**{prefix + 'src': 'overwrite.png'})
    with pytest.raises(ValueError, match='may not change src'):
        module.validate_review(invalid, chapter, chapter.soup.phrase.get_text(), {'Fox'})


def test_conflicting_aliases_cannot_overwrite_each_other(director):
    module, chapter, _ = director
    result = correction(**{'Fox_action': 'holds her cub', 'metadata_Fox_action': 'drops her cub'})
    with pytest.raises(ValueError, match='conflicting field paths'):
        module.validate_review(result, chapter, chapter.soup.phrase.get_text(), {'Fox'})


def test_real_character_tag_with_metadata_prefix_is_preserved(director):
    module, chapter, _ = director
    result = correction(**{'metadata_Fox_action': 'holds her cub'})
    patches = module.validate_review(result, chapter, chapter.soup.phrase.get_text(), {'metadata_Fox'})
    assert patches[0][1] == {'metadata_Fox_action': 'holds her cub'}


def test_director_schema_allows_only_real_targets_and_metadata(director):
    module, chapter, _ = director
    issue = module.review_schema(chapter, {'Fox'})['properties']['issues']['items']
    assert issue['properties']['index']['enum'] == ['31']
    fields = issue['properties']['changes']['anyOf'][0]
    assert fields['additionalProperties'] is False
    assert 'Fox_action' not in fields['properties']
    edits = fields['properties']['character_changes']['items']
    assert edits['properties']['tag']['enum'] == ['Fox']
    assert 'action' in edits['properties']
    assert not {'src', 'frames', 'metadata_Fox_action'} & fields['properties'].keys()
    assert fields['required'] == ['animation_prompt']


def test_shortened_quotes_require_real_fragments_in_order(director):
    module, _, _ = director
    text = 'The Eagle saw her coming, and returned the cub safe and sound.'
    assert module.source_supports_quote(text, 'The Eagle…returned the cub safe and sound.')
    assert module.source_supports_quote(text, '...returned the cub safe and sound.')
    assert not module.source_supports_quote(text, 'The Eagle...set the forest on fire.')
    assert not module.source_supports_quote(text, 'safe and sound...The Eagle')
    assert module.source_supports_quote('“O Eagle!” she cried, “leave me my one little baby.',
                                       'O Eagle! she cried, leave me my one little baby.')


def test_concurrent_edit_is_not_overwritten(director):
    module, chapter, _ = director
    def review(_):
        chapter.soup.phrase.string = 'A user edit.'
        return {'summary': 'Approved', 'issues': []}
    with pytest.raises(ValueError, match='changed during director review'):
        module.direct_chapter(chapter, reviewer=review)
    chapter.save_timeline.assert_not_called()


def test_unrepairable_issue_blocks_generation(director):
    import json
    module, chapter, root = director
    result = correction()
    result['issues'][0]['manual_change_required'] = True
    with pytest.raises(ValueError, match='manual timeline changes'):
        module.direct_chapter(chapter, reviewer=lambda _: result)
    chapter.save_timeline.assert_not_called()
    report = json.loads((root / chapter.chapterdir / chapter.language / 'director-review.json').read_text())
    assert 'Traceback (most recent call last):' in report['traceback']
    assert 'ValueError: Director found narrative errors requiring manual timeline changes' in report['traceback']


def test_metadata_corrections_rebuild_and_recheck_the_actual_image_prompt(director):
    module, chapter, _ = director
    chapter.soup.image['prompt'] = 'Stale cached prompt'
    builder = sys.modules['artifact_editor.images.images'].build_replacement_prompt
    builder.side_effect = lambda catalog, image, **kwargs: image.attrs.update(prompt=image['description'])
    reviews = iter([correction(description='Fox reunited with her cub.'), {'summary': 'Accurate', 'issues': []}])
    def review(prompt):
        result = next(reviews)
        if not result['issues']:
            assert 'Stale cached prompt' not in prompt
            assert '"prompt": "Fox reunited with her cub."' in prompt
        return result
    module.direct_chapter(chapter, reviewer=review)
    assert chapter.soup.image['prompt'] == 'Fox reunited with her cub.'


def test_long_plan_batches_keep_full_source_and_cover_every_editable_item_once(director):
    module, _, _ = director
    source = 'Beginning of story. ' * 30 + 'The cub is returned safely at the end.'
    animation = 'The fox walks to the tree, stops beside it, and holds her position with the cub.'
    shots = [dict(index=str(index), scene_index='0' if index < 6 else '1',
                  source_passage=f'Passage {index}',
                  metadata={'description': f'Unique shot {index} ' + 'visual detail ' * 100,
                            'animation_prompt': animation},
                  image_generation_scene={'payload': f'Complete workflow payload {index}'})
             for index in range(12)]
    plan = dict(shots=shots, scenes=[{'index':'0','description':'Forest'},
                                   {'index':'1','description':'Home'},
                                   {'index':'2','description':'Unused shared scene'}])
    budget = len(module.review_prompt(source, {}, dict(shots=[], scenes=[])).encode()) + 8000
    batches = module.review_batches(source, {}, plan, max_bytes=budget)
    assert len(batches) > 1
    assert all(len(batch['prompt'].encode()) <= budget for batch in batches)
    images = [index for batch in batches for index in batch['targets']['image']]
    scenes = [index for batch in batches for index in batch['targets']['scene']]
    assert sorted(images, key=int) == [str(index) for index in range(12)]
    assert sorted(scenes) == ['0', '1', '2']
    for batch in batches:
        assert source in batch['prompt']
        assert 'READ ONLY continuity references' in batch['prompt']
        assert 'context_shots' in batch['prompt']
        for index in batch['targets']['image']:
            assert f'Complete workflow payload {index}' in batch['prompt']
    assert 'Passage 0' in batches[-1]['prompt'], 'Nonadjacent repetition context must survive batching'


def test_small_review_keeps_whole_sequence_in_one_request(director):
    module, chapter, _ = director
    plan = module.plan_snapshot(chapter, {'Fox'})
    batches = module.review_batches('Short story', {}, plan)
    assert len(batches) == 1
    assert batches[0]['prompt'] == module.review_prompt('Short story', {}, plan)


def test_single_oversized_shot_fails_before_model_submission_without_truncation(director):
    module, chapter, _ = director
    plan = module.plan_snapshot(chapter, {'Fox'})
    plan['shots'][0]['metadata']['prompt'] = 'x' * module.REVIEW_PROMPT_BYTES
    with pytest.raises(ValueError, match='exceed the safe review context budget'):
        module.review_batches('Full source', {}, plan)


def test_batch_schema_excludes_read_only_targets(director):
    module, chapter, _ = director
    chapter.soup.paragraph.append(BeautifulSoup('<image index="32"/><scene index="4"/>', 'xml').image)
    schema = module.review_schema(chapter, {'Fox'}, {'image':{'31'}, 'scene':set()})
    assert schema['properties']['issues']['items']['properties']['index']['enum'] == ['31']


def test_all_groups_validate_before_any_correction_is_committed(director, monkeypatch):
    module, chapter, _ = director
    monkeypatch.setattr(module, 'review_batches', lambda *args: [
        dict(prompt='First group', targets={'image':{'31'},'scene':set()}),
        dict(prompt='Second group', targets={'image':{'32'},'scene':set()}),
    ])
    # The second group incorrectly tries to change a read-only target. Even the
    # first group's otherwise valid correction must remain unapplied.
    with pytest.raises(ValueError, match='outside its review group'):
        module.direct_chapter(chapter, reviewer=lambda _: correction(description='Fox with cub'))
    assert chapter.soup.image['description'] == 'Burning forest'
    chapter.save_timeline.assert_not_called()


def test_batched_findings_retain_confidence_threshold_and_merge_into_one_pass(director, monkeypatch):
    module, chapter, _ = director
    extra = BeautifulSoup('<root><image index="32" prompt="Another view" animation_prompt="Hold"/>'
                          '<phrase index="6">She brought her back her little one, safe and sound.</phrase></root>', 'xml')
    for tag in list(extra.root.contents):
        chapter.soup.paragraph.append(tag)
    monkeypatch.setattr(module, 'review_batches', lambda *args: [
        dict(prompt='First group', targets={'image':{'31'},'scene':set()}),
        dict(prompt='Second group', targets={'image':{'32'},'scene':set()}),
    ])
    first = correction(description='Fox with cub', animation_prompt='Hold the reunion')
    second = correction(description='Uncertain composition')
    second['issues'][0].update(index='32', confidence_percent=79)
    responses = iter([first, second])
    report = module.direct_chapter(chapter, reviewer=lambda _: next(responses), max_passes=1)
    assert len(report['passes']) == 1
    assert report['passes'][0]['review_group_count'] == 2
    assert [issue['application_status'] for issue in report['passes'][0]['issues']] == ['applied','pending_approval']
    assert chapter.soup.image['description'] == 'Fox with cub'


def conversation(chapter):
    chapter.soup = BeautifulSoup('''<chapter><paragraph index="0">
        <image index="1" prompt="Two foxes" animation_prompt="Hold" src="one.png"/>
        <phrase index="1" speaker="Fox" duration="2" frames="48" wav="one.wav">They sat together.</phrase>
        <image index="2" prompt="Two foxes talking" animation_prompt="Hold" src="two.png"/>
        <phrase index="2" speaker="Fox" duration="2" frames="48" wav="two.wav">They talked together.</phrase>
        <image index="3" prompt="Two foxes listening" animation_prompt="Hold" src="three.png"/>
        <phrase index="3" duration="2" frames="48">They listened together.</phrase>
        </paragraph></chapter>''', 'xml')


def structural_issue(index, operation, quote='They talked together.', confidence=90):
    return dict(target='image', index=str(index), reason='Preserve the shared setting and cast.',
                confidence_percent=confidence, manual_change_required=False,
                source_quote=quote, changes={}, structure=operation)


def injection(source, transformation='', frame='displayed_end'):
    return dict(operation='inject_image_change', source_image_index=str(source),
                source_frame=frame, transformation=transformation)


def test_director_adopts_conversation_in_source_order_and_rechecks(director):
    module, chapter, _ = director
    conversation(chapter)
    phrases = [str(p) for p in chapter.soup.find_all('phrase')]
    # Response order must not determine whether the joined sequence is valid.
    result = dict(summary='Use one continuous conversation.', issues=[
        structural_issue(3, injection(1, 'Frame the listener.', 'first'), 'They listened together.'),
        structural_issue(2, injection(1)),
    ])
    def review(prompt):
        if chapter.soup.find('image', index='2').get('sequence_parent'):
            assert '"extension_source_image": "1"' in prompt
            return dict(summary='Continuous conversation.', issues=[])
        return result
    report = module.direct_chapter(chapter, reviewer=review)
    assert report['status'] == 'approved'
    assert len(report['passes']) == 2
    images = chapter.soup.find_all('image')
    assert [i.get('sequence_parent') for i in images] == [None, '1', '1']
    assert images[1]['extension_prompt'] == ''
    assert images[2]['extension_source_frame'] == 'first'
    assert all(i['workflow_image_template'] == 'extend' for i in images[1:])
    assert [i['src'] for i in images] == ['one.png', 'two.png', 'three.png']
    assert [str(p) for p in chapter.soup.find_all('phrase')] == phrases
    chapter.save_timeline.assert_called_once()
    assert all(i['application_status'] == 'applied' for i in result['issues'])


def test_director_adds_scene_before_target_and_rechecks(director):
    module, chapter, _ = director
    conversation(chapter)
    issue = structural_issue(2, dict(operation='add_scene', description='A quiet woodland.', tod='day'))
    responses = iter([dict(summary='New setting.', issues=[issue]), dict(summary='Ready.', issues=[])])
    module.direct_chapter(chapter, reviewer=lambda _: next(responses))
    scene = chapter.soup.scene
    assert scene['description'] == 'A quiet woodland.'
    assert scene.find_next('image')['index'] == '2'
    assert chapter.soup.find('image', index='2').find_previous('scene') is scene
    assert [p['index'] for p in chapter.soup.find_all('phrase')] == ['1', '2', '3']


@pytest.mark.parametrize('confidence,quote,status', [
    (79, 'They talked together.', 'pending_approval'),
    (100, 'They were never here.', 'skipped_unsupported_source_quote'),
    (100, 'They listened together.', 'skipped_unrevealed_source_quote'),
])
def test_structural_findings_obey_confidence_and_reveal_gates(director, confidence, quote, status):
    module, chapter, _ = director
    conversation(chapter)
    original = str(chapter.soup)
    issue = structural_issue(2, injection(1), quote, confidence)
    module.direct_chapter(chapter, reviewer=lambda _: dict(summary='Suggestion', issues=[issue]), max_passes=1)
    assert str(chapter.soup) == original
    assert issue['application_status'] == status
    chapter.save_timeline.assert_not_called()


@pytest.mark.parametrize('source,frame', [('2', 'first'), ('3', 'first'), ('404', 'first'), ('1', 'last')])
def test_invalid_injection_sources_are_rejected_without_partial_metadata(director, source, frame):
    module, chapter, _ = director
    conversation(chapter)
    result = dict(summary='Invalid source', issues=[structural_issue(2, injection(source, frame=frame))])
    result['issues'][0]['changes'] = {'description': 'Must not persist'}
    with pytest.raises(ValueError):
        module.direct_chapter(chapter, reviewer=lambda _: result)
    assert 'description' not in chapter.soup.find('image', index='2').attrs
    chapter.save_timeline.assert_not_called()


@pytest.mark.parametrize('boundary', ['scene', 'source', 'unrelated'])
def test_conversations_cannot_cross_hard_boundaries(director, boundary):
    module, chapter, _ = director
    conversation(chapter)
    target = chapter.soup.find('image', index='2')
    if boundary == 'scene':
        target.insert_before(chapter.soup.new_tag('scene', index='0'))
    elif boundary == 'source':
        target['workflow_image_template'] = 'source.chapter'
    else:
        target = chapter.soup.find('image', index='3')
    result = dict(summary='Invalid boundary', issues=[structural_issue(target['index'], injection(1))])
    with pytest.raises(ValueError):
        module.direct_chapter(chapter, reviewer=lambda _: result)
    chapter.save_timeline.assert_not_called()


def test_scene_and_injection_conflict_is_atomic(director):
    module, chapter, _ = director
    conversation(chapter)
    result = dict(summary='Conflicting structures', issues=[
        structural_issue(2, dict(operation='add_scene', description='A clearing.', tod='day')),
        structural_issue(3, injection(2), 'They listened together.'),
        structural_issue(2, injection(1)),
    ])
    with pytest.raises(ValueError, match='conflicting structural operations'):
        module.direct_chapter(chapter, reviewer=lambda _: result)
    assert chapter.soup.scene is None
    chapter.save_timeline.assert_not_called()


def test_adopting_base_reparents_its_children_and_preserves_source_choice(director):
    module, chapter, _ = director
    conversation(chapter)
    child = chapter.soup.find('image', index='3')
    child.attrs.update(sequence_parent='2', extension_source_image='2', extension_source_frame='first')
    module.direct_chapter(chapter, reviewer=lambda _: dict(summary='Join sequence', issues=[
        structural_issue(2, injection(1))]), max_passes=1)
    child = chapter.soup.find('image', index='3')
    assert child['sequence_parent'] == '1'
    assert child['extension_source_image'] == '2'
    assert child['extension_source_frame'] == 'first'


def test_structural_commit_rejects_concurrent_media_edit(director):
    module, chapter, _ = director
    conversation(chapter)
    def review(_):
        chapter.soup.image['src'] = 'user-selection.png'
        return dict(summary='Join sequence', issues=[structural_issue(2, injection(1))])
    with pytest.raises(ValueError, match='changed during director review'):
        module.direct_chapter(chapter, reviewer=review)
    assert chapter.soup.image['src'] == 'user-selection.png'
    assert not chapter.soup.find('image', index='2').has_attr('sequence_parent')
    chapter.save_timeline.assert_not_called()


def test_saved_structural_report_applies_and_resume_is_idempotent(director):
    module, chapter, _ = director
    conversation(chapter)
    report = dict(before=module.plan_snapshot(chapter, {'Fox'}),
                  source_text='\n\n'.join(p.get_text() for p in chapter.soup.find_all('phrase')),
                  passes=[dict(summary='Conversation', issues=[structural_issue(2, injection(1))])])
    module.apply_report_changes(chapter, report)
    original = str(chapter.soup)
    module.apply_report_changes(chapter, report, resume=True)
    assert str(chapter.soup) == original
    chapter.save_timeline.assert_called_once()


def test_schema_and_prompt_expose_bounded_structural_operations(director):
    module, chapter, _ = director
    issue = module.review_schema(chapter, {'Fox'})['properties']['issues']['items']
    variants = issue['properties']['structure']['anyOf']
    assert variants[1]['properties']['source_image_index']['enum'] == ['31']
    assert all(v['additionalProperties'] is False for v in variants)
    prompt = module.review_prompt('Story', {}, module.plan_snapshot(chapter, {'Fox'}))
    assert 'Inject Image Change' in prompt
    assert '"operation":"add_scene"' in prompt


def test_new_scene_cannot_split_existing_conversation(director):
    module, chapter, _ = director
    conversation(chapter)
    chapter.soup.find('image', index='2')['sequence_parent'] = '1'
    result = dict(summary='Invalid split', issues=[structural_issue(2,
        dict(operation='add_scene', description='A clearing.', tod='day'))])
    with pytest.raises(ValueError, match='cannot split'):
        module.direct_chapter(chapter, reviewer=lambda _: result)
    chapter.save_timeline.assert_not_called()


def test_scene_insertion_and_crossing_injection_are_checked_together(director):
    module, chapter, _ = director
    conversation(chapter)
    result = dict(summary='Invalid crossing', issues=[
        structural_issue(2, dict(operation='add_scene', description='A clearing.', tod='day')),
        structural_issue(3, injection(1), 'They listened together.'),
    ])
    with pytest.raises(ValueError, match='scene boundary'):
        module.direct_chapter(chapter, reviewer=lambda _: result)
    assert chapter.soup.scene is None
    chapter.save_timeline.assert_not_called()


def test_conflicting_transformation_does_not_override_exact_hold(director):
    module, chapter, _ = director
    conversation(chapter)
    issue = structural_issue(2, injection(1))
    issue['changes']['extension_prompt'] = 'Invent a different action'
    with pytest.raises(ValueError, match='conflicting injection'):
        module.direct_chapter(chapter, reviewer=lambda _: dict(summary='Conflict', issues=[issue]))
    chapter.save_timeline.assert_not_called()


def test_report_displays_structural_actions_and_escapes_model_text():
    from jinja2 import Environment, FileSystemLoader, select_autoescape
    root = Path(__file__).parents[1] / 'src/artifact_editor/chapter/templates'
    env = Environment(loader=FileSystemLoader(root), autoescape=select_autoescape())
    scene = structural_issue(2, dict(operation='add_scene', description='<script>bad</script>', tod='day'))
    hold = structural_issue(3, injection(1))
    for issue in (scene, hold):
        issue['application_status'] = 'applied'
    html = env.get_template('chapter_director_review.html').render(report=dict(
        status='reviewed', passes=[dict(summary='Continuity', issues=[scene, hold])]))
    assert 'Add scene panel before image 2' in html
    assert 'Inject Image Change at image 3' in html
    assert 'Exact hold: reuse the selected frame.' in html
    assert '<dd><script>' not in html
    assert '&lt;script&gt;bad&lt;/script&gt;' in html


@pytest.mark.parametrize('operation', [
    injection(1),
    dict(operation='add_scene', description='A quiet woodland.', tod='day'),
])
def test_identical_structural_findings_apply_once_and_resume_skips_duplicates(director, operation):
    from copy import deepcopy
    module, chapter, _ = director
    conversation(chapter)
    issue = structural_issue(2, operation)
    result = dict(summary='Repeated proposal', issues=[deepcopy(issue) for _ in range(4)])
    report = module.direct_chapter(chapter, reviewer=lambda _: result, max_passes=1)
    assert [i['application_status'] for i in result['issues']] == [
        'applied', 'skipped_duplicate', 'skipped_duplicate', 'skipped_duplicate']
    chapter.save_timeline.assert_called_once()
    if operation['operation'] == 'add_scene':
        assert len(chapter.soup.find_all('scene')) == 1
    else:
        assert chapter.soup.find('image', index='2')['sequence_parent'] == '1'
    saved = str(chapter.soup)
    module.apply_report_changes(chapter, report, resume=True)
    assert str(chapter.soup) == saved
    chapter.save_timeline.assert_called_once()


def test_same_structure_with_distinct_metadata_applies_structure_once(director):
    module, chapter, _ = director
    conversation(chapter)
    operation = dict(operation='add_scene', description='A quiet woodland.', tod='day')
    first = structural_issue(2, operation)
    second = structural_issue(2, operation)
    first['changes'] = {'animation_prompt': 'Hold the shared view.'}
    second['changes'] = {'extension_prompt': 'A shared setting.'}
    result = dict(summary='Two compatible corrections', issues=[first, second])
    module.direct_chapter(chapter, reviewer=lambda _: result, max_passes=1)
    assert len(chapter.soup.find_all('scene')) == 1
    image = chapter.soup.find('image', index='2')
    assert image['animation_prompt'] == 'Hold the shared view.'
    assert image['extension_prompt'] == 'A shared setting.'
    assert all(i['application_status'] == 'applied' for i in result['issues'])


def test_conflicting_injections_remain_atomic(director):
    module, chapter, _ = director
    conversation(chapter)
    result = dict(summary='Different sources', issues=[
        structural_issue(2, injection(1, frame='first')),
        structural_issue(2, injection(1, frame='displayed_end')),
    ])
    with pytest.raises(ValueError, match='conflicting structural operations for image 2'):
        module.direct_chapter(chapter, reviewer=lambda _: result)
    assert not chapter.soup.find('image', index='2').has_attr('sequence_parent')
    chapter.save_timeline.assert_not_called()


def test_duplicate_filter_does_not_bypass_confidence_or_evidence(director):
    module, chapter, _ = director
    conversation(chapter)
    issues = [structural_issue(2, injection(1), confidence=79),
              structural_issue(2, injection(1), quote='Invented quote.'),
              structural_issue(2, injection(1))]
    module.direct_chapter(chapter, reviewer=lambda _: dict(summary='Repeated findings', issues=issues), max_passes=1)
    assert [i['application_status'] for i in issues] == [
        'pending_approval', 'skipped_unsupported_source_quote', 'applied']


def continuity_module(module, monkeypatch):
    path = Path(__file__).parents[1] / 'src/artifact_editor/chapter/director_continuity.py'
    spec = importlib.util.spec_from_file_location('isolated_continuity', path)
    continuity = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(continuity)
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director', module)
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director_continuity', continuity)
    return continuity


def test_dedicated_continuity_pass_adds_scenes_and_sequences_before_narrative_review(director, monkeypatch):
    module, chapter, _ = director
    conversation(chapter)
    continuity_module(module, monkeypatch)
    def plan(_):
        return dict(summary='Establish the woodland and continue the conversation.', issues=[
            structural_issue(1, dict(operation='add_scene', description='A woodland.', tod='day'), 'They sat together.'),
            structural_issue(2, injection(1)),
            structural_issue(3, injection(2), 'They listened together.'),
        ])
    def review(prompt):
        assert chapter.soup.scene is not None
        assert chapter.soup.find('image', index='3')['sequence_parent'] == '1'
        return dict(summary='Narrative remains accurate.', issues=[])
    report = module.direct_chapter(chapter, reviewer=review, continuity_reviewer=plan)
    assert report['passes'][0]['review_kind'] == 'continuity'
    assert all(i['application_status'] == 'applied' for i in report['passes'][0]['issues'])
    assert report['status'] == 'approved'


def test_continuity_rejects_noncontiguous_injection_but_keeps_valid_scene(director, monkeypatch):
    module, chapter, _ = director
    conversation(chapter)
    continuity_module(module, monkeypatch)
    phrases = [str(p) for p in chapter.soup.find_all('phrase')]
    invalid = structural_issue(3, injection(1), 'They listened together.')
    scene = structural_issue(1, dict(operation='add_scene', description='Woodland.', tod='day'),
                             'They sat together.')
    report = module.direct_chapter(chapter, reviewer=lambda _: dict(summary='Narrative is accurate.', issues=[]),
        continuity_reviewer=lambda _: dict(summary='Continuity suggestions.', issues=[invalid, scene]))
    assert report['status'] == 'reviewed'
    assert scene['application_status'] == 'applied'
    assert invalid['application_status'] == 'skipped_invalid_structure'
    assert 'contiguous conversation sequence' in invalid['validation_error']
    assert chapter.soup.scene['description'] == 'Woodland.'
    assert not chapter.soup.find('image', index='3').has_attr('sequence_parent')
    assert [i['src'] for i in chapter.soup.find_all('image')] == ['one.png', 'two.png', 'three.png']
    assert [str(p) for p in chapter.soup.find_all('phrase')] == phrases
    chapter.save_timeline.assert_called_once()


def test_continuity_checks_dependencies_after_confidence_filtering(director, monkeypatch):
    module, chapter, _ = director
    conversation(chapter)
    continuity_module(module, monkeypatch)
    middle = structural_issue(2, injection(1), confidence=79)
    dependent = structural_issue(3, injection(1), 'They listened together.')
    report = module.direct_chapter(chapter, reviewer=lambda _: dict(summary='No narrative changes.', issues=[]),
        continuity_reviewer=lambda _: dict(summary='Conversation.', issues=[dependent, middle]))
    assert middle['application_status'] == 'pending_approval'
    assert dependent['application_status'] == 'skipped_invalid_structure'
    assert report['status'] == 'reviewed'
    assert all(not i.has_attr('sequence_parent') for i in chapter.soup.find_all('image'))
    chapter.save_timeline.assert_not_called()


def test_continuity_batches_cover_all_shots_and_schema_requires_exact_target_evidence(director, monkeypatch):
    module, chapter, _ = director
    conversation(chapter)
    continuity = continuity_module(module, monkeypatch)
    plan = module.plan_snapshot(chapter, {'Fox'})
    # Long descriptions in the detailed review must not crowd out structure.
    for shot in plan['shots']:
        shot['metadata']['description'] = 'detail ' * 2000
    batches = continuity.continuity_batches(plan)
    assert {i for b in batches for i in b['targets']['image']} == {'1', '2', '3'}
    assert all(len(b['prompt'].encode()) <= module.REVIEW_PROMPT_BYTES for b in batches)
    schema = continuity.continuity_schema(chapter, batches[0])
    variants = schema['properties']['issues']['items']['anyOf']
    for variant in variants:
        fields = variant['properties']
        index = fields['index']['enum'][0]
        quote = fields['source_quote']['enum'][0]
        assert quote == batches[0]['evidence'][index]
        assert module.source_supports_quote('\n\n'.join(p.get_text() for p in chapter.soup.find_all('phrase')), quote)
        assert fields['changes']['properties'] == {}
        assert fields['manual_change_required']['enum'] == [False]


def test_continuity_schema_excludes_protected_illustrations_and_scene_crossings(director, monkeypatch):
    module, chapter, _ = director
    conversation(chapter)
    continuity = continuity_module(module, monkeypatch)
    chapter.soup.find('image', index='2')['source_image'] = 'scan.png'
    protected = continuity.eligible_structure_schema(chapter, '2')
    assert all(v['properties']['operation']['enum'] == ['add_scene'] for v in protected['anyOf'])
    following = continuity.eligible_structure_schema(chapter, '3')
    assert all(v['properties']['operation']['enum'] == ['add_scene'] for v in following['anyOf'])
    assert module.plan_snapshot(chapter, {'Fox'})['shots'][1]['source_image'] is True
    chapter.soup.find('image', index='2').attrs.pop('source_image')
    before = continuity.eligible_structure_schema(chapter, '3')
    injection_schema = next(v for v in before['anyOf'] if v['properties']['operation']['enum'] == ['inject_image_change'])
    assert set(injection_schema['properties']['source_image_index']['enum']) == {'1', '2'}
    chapter.soup.find('image', index='3').insert_before(chapter.soup.new_tag('scene', index='1'))
    assert continuity.eligible_structure_schema(chapter, '3') is None


def test_actual_context_budget_fits_a_large_plan_without_byte_chunking(director):
    module, chapter, _ = director
    plan = module.plan_snapshot(chapter, {'Fox'})
    plan['shots'][0]['metadata']['description'] = 'Details ' * 5000
    assert len(module.review_prompt('Source', {}, plan).encode()) > module.REVIEW_PROMPT_BYTES
    calls = []
    def fits(prompt):
        calls.append(prompt)
        return True
    assert len(module.review_batches('Source', {}, plan, fits_prompt=fits)) == 1
    assert len(calls) == 1


def test_token_fitter_reserves_retry_output_and_template_overhead(director, monkeypatch):
    module, _, _ = director
    info = Mock(return_value={'context_size': 196608, 'prompt_tokens': 196608 - module.REVIEW_RETRY_TOKENS - 256})
    monkeypatch.setitem(sys.modules, 'llama_inference', SimpleNamespace(prompt_token_info=info))
    fits = module.context_fitter()
    assert fits('at the limit')
    assert fits('at the limit')
    info.assert_called_once_with('at the limit', service='llama_context')
    info.return_value['prompt_tokens'] += 1
    assert not fits('one more token')


def test_structural_commit_accepts_postgres_attribute_types_and_paragraph_breaks(director):
    module, chapter, _ = director
    conversation(chapter)
    chapter.soup.image['frames'] = 48
    chapter.soup.image['description'] = 'Woodland.\n\nMorning light.'
    chapter.soup.phrase['frames'] = 48
    chapter.soup.phrase['speaker_evidence'] = '\n   he replied,\n  '
    phrases = [p.get_text() for p in chapter.soup.find_all('phrase')]
    result = dict(summary='Continue the conversation.', issues=[structural_issue(2, injection(1))])
    report = module.direct_chapter(chapter, reviewer=lambda _: result, max_passes=1)
    assert report['status'] == 'reviewed'
    assert chapter.soup.find('image', index='2')['sequence_parent'] == '1'
    assert int(chapter.soup.image['frames']) == 48
    assert [p.get_text() for p in chapter.soup.find_all('phrase')] == phrases
    chapter.save_timeline.assert_called_once()


def test_metadata_review_accepts_multiline_speaker_evidence(director):
    module, chapter, _ = director
    chapter.soup.phrase['speaker_evidence'] = 'She brought her back\nher little one,\n\nsafe and sound.'
    evidence = chapter.soup.phrase['speaker_evidence']
    report = module.direct_chapter(chapter, reviewer=lambda _: correction(description='Fox reunited with her cub.'),
                                   max_passes=1)
    assert report['status'] == 'reviewed'
    assert chapter.soup.image['description'] == 'Fox reunited with her cub.'
    assert chapter.soup.phrase['speaker_evidence'] == evidence
    chapter.save_timeline.assert_called_once()


@pytest.mark.parametrize('whitespace', ['\t', '\n', '\r', '\r\n'])
def test_metadata_review_accepts_xml_normalized_latex_whitespace(director, whitespace):
    module, chapter, _ = director
    latex = f'Lite beer,{whitespace}hand calculators,{whitespace}{whitespace}and software'
    chapter.soup.phrase['latex'] = latex
    module.direct_chapter(chapter, reviewer=lambda _: correction(description='Fox reunited with her cub.'),
                          max_passes=1)
    assert chapter.soup.image['description'] == 'Fox reunited with her cub.'
    assert chapter.soup.phrase['latex'] == latex
    chapter.save_timeline.assert_called_once()


def test_real_latex_edit_still_blocks_commit(director):
    module, chapter, _ = director
    chapter.soup.phrase['latex'] = 'Original\twording'
    def review(_):
        chapter.soup.phrase['latex'] = 'Changed\twording'
        return correction(description='Fox reunited with her cub.')
    with pytest.raises(ValueError, match='changed during director review'):
        module.direct_chapter(chapter, reviewer=review, max_passes=1)
    chapter.save_timeline.assert_not_called()


def test_changed_speaker_evidence_still_blocks_director_commit(director):
    module, chapter, _ = director
    chapter.soup.phrase['speaker_evidence'] = '\nThe original evidence.\n'
    def review(_):
        chapter.soup.phrase['speaker_evidence'] = 'Different evidence.'
        return correction(description='Fox reunited with her cub.')
    with pytest.raises(ValueError, match='changed during director review'):
        module.direct_chapter(chapter, reviewer=review, max_passes=1)
    chapter.save_timeline.assert_not_called()


def test_structural_comparison_preserves_whitespace_in_media_filenames(director):
    module, chapter, _ = director
    conversation(chapter)
    chapter.soup.image['src'] = 'one  version.png'
    def review(_):
        chapter.soup.image['src'] = 'one version.png'
        return dict(summary='Join the conversation', issues=[structural_issue(2, injection(1))])
    with pytest.raises(ValueError, match='changed during director review'):
        module.direct_chapter(chapter, reviewer=review)
    assert chapter.soup.image['src'] == 'one version.png'
    chapter.save_timeline.assert_not_called()


def test_director_cannot_write_catalog_style_references(director):
    module, chapter, _ = director
    with pytest.raises(ValueError, match='may not change style'):
        module.direct_chapter(chapter, reviewer=lambda _: correction(style='realistic, storybook'))
    chapter.save_timeline.assert_not_called()
    fields = module.review_schema(chapter, {'Fox'})['properties']['issues']['items']['properties']['changes']['anyOf'][0]['properties']
    assert 'style' not in fields
    chapter.soup.image['style'] = 'selected-catalog-id'
    assert module.plan_snapshot(chapter, {'Fox'})['shots'][0]['metadata']['style'] == 'selected-catalog-id'


def test_guidance_changed_during_review_blocks_commit(director, monkeypatch):
    from copy import copy
    module, chapter, _ = director
    draft = copy(chapter)
    draft._director_guidance_snapshot = 'Original rule'
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.plot_outline',
                        SimpleNamespace(load_director_guidance=lambda _: 'Revised rule'))
    with pytest.raises(ValueError, match='guidance changed'):
        module._commit_draft(chapter, draft, str(chapter.soup), {})
    chapter.save_timeline.assert_not_called()


@pytest.mark.parametrize('optional_motion', [False, True])
def test_ordering_fact_accepts_hold_or_useful_optional_motion(director, monkeypatch, optional_motion):
    module, chapter, _ = director
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director', module)
    spec = importlib.util.spec_from_file_location('artifact_editor.chapter.isolated_action_order', Path(module.__file__).with_name('director_action.py'))
    action = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(action)
    source = 'But Flynn preceded Casey, and so likewise did Blake.'
    chapter.soup.phrase.string = source
    still = 'Flynn and Blake wait for their turns before Casey.'
    motion = 'Flynn walks toward the plate while Casey waits.' if optional_motion else module.AMBIENT_HOLD_PROMPT
    shot = dict(index='31', metadata=dict(description=still, prompt=still, animation_prompt=motion),
                do_not_animate=False, sequence_parent=None, source_image=None)
    beats = [dict(event='Flynn and Blake bat before Casey.', phrase='5', needs_motion=False,
                  source_quote=source, priority='supporting')]
    def review(prompt, **kwargs):
        assert 'OPTIONAL staging' in prompt
        assert 'no more important plot event' in prompt
        return dict(summary='Batting order is established.', issues=[dict(
            target='image', index='31', reason='The state and narration establish the batting order.',
            source_quote=source, confidence_percent=100, manual_change_required=False,
            changes={}, motion_scope='single_action' if optional_motion else 'ambient_only',
            existing_motion_quote=still)])
    result = action.review_action(SimpleNamespace(json_prompt=review), chapter, shot, beats,
                                  source, {}, lambda _: True)
    assert not result['issues'][0]['manual_change_required']
    assert result['issues'][0]['changes'] == {}
    assert shot['metadata']['animation_prompt'] == motion


@pytest.mark.parametrize('evidence,quote,accepted', [
    ('the fire flickers with dancing orange flames.', 'The fire flickers with dancing orange flames.', True),
    ('The knight’s shield—raised high—deflects the club.', "the knight's shield, raised high, deflects the club", True),
    ('He raises the shield, then deflects the club.', 'raises the shield ... deflects the club', True),
    ('He does not strike the giant.', 'He strikes the giant.', False),
    ('He deflects the club.', 'He deflects the sword.', False),
    ('He raises the shield, then deflects the club.', 'deflects the club ... raises the shield', False),
    ('The knight misses.', 'night', False),
    ('The fire flickers.', '... !!!', False),
    ('The fire flickers.', '', False),
])
def test_visual_citations_normalize_typography_without_changing_words(evidence, quote, accepted):
    path = Path(__file__).parents[1] / 'src/artifact_editor/chapter/director_action.py'
    spec = importlib.util.spec_from_file_location('isolated_visual_citation', path)
    action = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(action)
    assert action.visual_supports_quote(evidence, quote) is accepted


@pytest.mark.parametrize('evidence', [
    'A resolute expression. ' * 30 + 'conveying devotion.',
    'rose ' * 99 + 'conveying devotion.',
    'rose ' * 100 + 'waves.',
    'A rose beside the sea.',
])
def test_bounded_visual_citation_preserves_whole_words(director, evidence):
    module, _, _ = director
    spec = importlib.util.spec_from_file_location('isolated_action_excerpt',
        Path(module.__file__).with_name('director_action.py'))
    action = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(action)
    quote = action.visual_evidence_excerpt(evidence)
    assert len(quote) <= 500
    assert evidence.startswith(quote)
    assert action.visual_supports_quote(evidence, quote)


def test_supporting_fireplace_state_accepts_capitalized_visual_citation(director, monkeypatch):
    module, chapter, _ = director
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director', module)
    spec = importlib.util.spec_from_file_location(
        'artifact_editor.chapter.isolated_fireplace', Path(module.__file__).with_name('director_action.py'))
    action = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(action)
    source = 'All that evening I sat by my fire at the Warwick Arms,'
    shot = dict(index='31', metadata=dict(description='The narrator sits beside a roaring fireplace.',
                prompt='Warwick Arms interior',
                animation_prompt='The narrator sits by the fireplace; the fire flickers with dancing orange flames.'),
                do_not_animate=False, sequence_parent=None, source_image=False)
    beats = [dict(phrase='5', event='The narrator sits by a fire at the Warwick Arms.',
                  needs_motion=True, priority='supporting', source_quote=source)]
    model = Mock(return_value=dict(summary='The still establishes the state.', issues=[dict(
        target='image', index='31', reason='The narrator is seated beside the fireplace.',
        confidence_percent=100, source_quote=source, manual_change_required=False,
        motion_scope='ambient_only', changes={},
        existing_motion_quote='The fire flickers with dancing orange flames.')]))
    result = action.review_action(SimpleNamespace(json_prompt=model), chapter, shot, beats,
                                  source, {}, lambda _: True)
    model.assert_called_once()
    assert not result['issues'][0]['manual_change_required']
    assert result['issues'][0]['changes'] == {}
    # This tolerance belongs to visual evidence, not narration anchoring.
    assert not module.source_supports_quote(source, source.upper())


@pytest.mark.parametrize('priority', ['supporting', 'important', 'critical'])
@pytest.mark.parametrize('outline_motion', [False, True])
@pytest.mark.parametrize('animate', [False, True])
@pytest.mark.parametrize('source_image', [False, True])
def test_supporting_action_can_cite_enabled_optional_animation(
        director, monkeypatch, priority, outline_motion, animate, source_image):
    module, chapter, _ = director
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director', module)
    spec = importlib.util.spec_from_file_location(
        'artifact_editor.chapter.isolated_optional_evidence', Path(module.__file__).with_name('director_action.py'))
    action = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(action)
    source = 'Sir Launcelot put his shield afore him, and put the stroke away of the one giant.'
    motion = 'Launcelot raises his shield and parries the giant\'s club, deflecting it away.'
    shot = dict(index='31', metadata=dict(description='A knight faces two giants.',
                prompt='A knight faces two giants.', animation_prompt=motion, extension_prompt='complete edit'),
                do_not_animate=not animate, sequence_parent='30', source_image=source_image)
    beats = [dict(phrase='5', event='Launcelot raises his shield and parries the giant.',
                  needs_motion=outline_motion, priority=priority, source_quote=source)]
    calls = []
    def model(prompt, *, label, **kwargs):
        calls.append(label)
        if 'correcting coverage citation' in label:
            return {'existing_motion_quote': motion}
        return dict(summary='The defense is staged.', issues=[dict(
            target='image', index='31', reason='The animation shows the parry and deflection.',
            confidence_percent=100, source_quote=source, manual_change_required=False,
            motion_scope='single_action', changes={}, existing_motion_quote=motion)])
    result = action.review_action(SimpleNamespace(json_prompt=model), chapter, shot, beats,
                                  source, {}, lambda _: True)
    # Required-action evidence retains its existing animation contract. Only
    # the optional supporting path excludes source illustrations here.
    accepted = animate and (not source_image if priority == 'supporting' else outline_motion)
    assert result['issues'][0]['manual_change_required'] is (not accepted)
    if accepted:
        assert len(calls) == 1
        assert result['issues'][0]['changes'] == {}
    assert not chapter.save_timeline.called


@pytest.mark.parametrize('needs_motion', [False, True])
@pytest.mark.parametrize('valid_citation', [False, True])
def test_coverage_repairs_narration_citation_only_with_matching_visual_evidence(
        director, monkeypatch, needs_motion, valid_citation):
    import json
    module, chapter, _ = director
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director', module)
    spec = importlib.util.spec_from_file_location(
        'artifact_editor.chapter.isolated_citation_action', Path(module.__file__).with_name('director_action.py'))
    action = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(action)
    source = 'There was Blaikie safe on second and Flynn a-hugging third!'
    chapter.soup.image['index'] = '21'
    still = 'The dust reveals Blaikie safe on second base and Flynn hugging third base.'
    motion = 'Blaikie runs to second base and stops safely while Flynn reaches third base and stops.'
    shot = dict(index='21', metadata=dict(description=still, prompt=still,
                animation_prompt=motion if needs_motion else module.AMBIENT_HOLD_PROMPT),
                do_not_animate=False, sequence_parent=None, source_image=False)
    beats = [dict(phrase='5', event='Blaikie is safe on second and Flynn is on third.',
                  needs_motion=needs_motion, priority='critical', source_quote=source)]
    calls = []
    def model(prompt, *, label, **kwargs):
        calls.append(label)
        if 'correcting coverage citation' in label:
            data = json.loads(prompt.rsplit('\n', 1)[-1])
            assert data['visual_evidence'] == (motion if needs_motion else f'{still} {still} ')
            return {'existing_motion_quote': (motion if needs_motion else still) if valid_citation else source}
        return dict(summary='The shot covers the runners.', issues=[dict(
            target='image', index='21', reason='The runners and their base positions are covered.',
            confidence_percent=100, manual_change_required=False, source_quote=source,
            motion_scope='single_action' if needs_motion else 'ambient_only', changes={},
            existing_motion_quote=source)])
    result = action.review_action(SimpleNamespace(json_prompt=model), chapter, shot, beats,
                                  source, {}, lambda _: True)
    finding = result['issues'][0]
    assert len(calls) == (2 if valid_citation else 3)
    assert finding['manual_change_required'] is (not valid_citation)
    assert bool(finding.get('coverage_evidence_repaired')) is valid_citation
    assert finding['changes'] == {}
    assert finding['source_quote'] == source
    assert shot['metadata']['animation_prompt'] == (motion if needs_motion else module.AMBIENT_HOLD_PROMPT)


@pytest.mark.parametrize('repair_still', [False, True])
def test_state_coverage_reassesses_animation_citation_before_manual_failure(
        director, monkeypatch, repair_still):
    module, chapter, _ = director
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director', module)
    spec = importlib.util.spec_from_file_location(
        'artifact_editor.chapter.isolated_state_citation', Path(module.__file__).with_name('director_action.py'))
    action = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(action)
    source = 'It was in Warwick Castle that I came across the curious stranger.'
    still = 'The narrator faces a mysterious figure at Warwick Castle.'
    motion = 'The narrator tilts his head while the stranger remains still.'
    shot = dict(index='31', metadata=dict(description=still, prompt=still, animation_prompt=motion),
                do_not_animate=False, sequence_parent=None, source_image=False)
    beats = [dict(phrase='5', event='The narrator encounters a stranger at Warwick Castle.',
                  needs_motion=False, priority='important', source_quote=source)]
    calls = []
    def model(prompt, *, label, **kwargs):
        calls.append(label)
        if 'correcting coverage citation' in label:
            return {'existing_motion_quote': motion}
        retry = len(calls) == 3
        if retry:
            assert 'Reassess this same shot and beats' in prompt
        return dict(summary='The encounter is established.', issues=[dict(
            target='image', index='31', reason='The narrator and stranger meet at the castle.',
            confidence_percent=100, manual_change_required=False, source_quote=source,
            motion_scope='ambient_only',
            changes={'description': 'The narrator meets the stranger in a stone corridor of Warwick Castle.',
                     'prompt': 'The narrator meets the stranger in a stone corridor of Warwick Castle.'}
                    if retry and repair_still else {},
            existing_motion_quote=still if retry else motion)])
    result = action.review_action(SimpleNamespace(json_prompt=model), chapter, shot, beats,
                                  source, {}, lambda _: True)
    assert len(calls) == 3
    finding = result['issues'][0]
    assert not finding['manual_change_required']
    assert bool(finding['changes']) is repair_still
    assert chapter.save_timeline.call_count == 0
    assert shot['metadata']['animation_prompt'] == motion


@pytest.mark.parametrize('complete_repair', [False, True])
def test_state_cast_repair_requires_consistent_still_and_extension(director, monkeypatch, complete_repair):
    module, chapter, _ = director
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director', module)
    spec = importlib.util.spec_from_file_location(
        'artifact_editor.chapter.isolated_cast_repair', Path(module.__file__).with_name('director_action.py'))
    action = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(action)
    source = "I dipped into Sir Thomas Malory's book."
    bad_prompt = 'Sir Thomas Malory sits in the room.'
    still = 'The narrator sits alone by the fire reading a leather-bound book.'
    shot = dict(index='31', metadata=dict(description=still, prompt=bad_prompt,
                scene_characters='Sir Thomas Malory', extension_prompt='complete edit',
                animation_prompt='The narrator turns a page.'),
                do_not_animate=False, sequence_parent='30', source_image=False)
    beats = [dict(phrase='5', event="The narrator reads Malory's book.",
                  needs_motion=True, priority='supporting', source_quote=source)]
    calls = []
    def model(prompt, *, label, **kwargs):
        calls.append(label)
        retry = 'Reassess this same shot and beats' in prompt
        changes = {'scene_characters': 'Narrator'}
        if retry and complete_repair:
            changes.update(description=still, prompt=still,
                           extension_prompt='Reframe the inherited image: ' + still)
        return dict(summary='Remove the author from the room.', issues=[dict(
            target='image', index='31', reason='Malory is the author, not a person present.',
            confidence_percent=100, manual_change_required=True, source_quote=source,
            changes=changes, motion_scope='ambient_only', existing_motion_quote='')])
    result = action.review_action(SimpleNamespace(json_prompt=model), chapter, shot, beats,
                                  source, {}, lambda _: True)
    finding = result['issues'][0]
    assert len(calls) == 2  # Initial review and one complete state correction.
    assert finding['manual_change_required'] is False
    if complete_repair:
        assert finding['changes']['scene_characters'] == 'Narrator'
        assert 'Remove Sir Thomas Malory from the frame entirely.' in finding['changes']['extension_prompt']
    else:
        assert 'Remove Sir Thomas Malory from the frame entirely.' in finding['changes']['extension_prompt']
    assert shot['metadata']['prompt'] == bad_prompt
    assert not chapter.save_timeline.called


def test_extension_still_correction_synthesizes_missing_transformation(director, monkeypatch):
    module, chapter, _ = director
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director', module)
    spec = importlib.util.spec_from_file_location(
        'artifact_editor.chapter.isolated_extension_still', Path(module.__file__).with_name('director_action.py'))
    action = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(action)
    still = 'The stranger walks away down the castle corridor.'
    chapter.soup.image.attrs.update(sequence_parent='30', extension_prompt='A view of the narrator.')
    shot = dict(index='31', sequence_parent='30', do_not_animate=False, source_image=False,
                metadata=dict(description='The narrator speaks to a stranger.',
                              prompt='The narrator speaks to a stranger.',
                              extension_prompt='A view of the narrator.', animation_prompt='A static hold.'))
    beat = dict(phrase='5', event='The stranger disappears.', needs_motion=False,
                priority='important', source_quote='safe and sound.')
    calls = []

    def model(prompt, *, label, **kwargs):
        calls.append(label)
        if 'correcting coverage citation' in label:
            return {'existing_motion_quote': ''}
        if 'correcting decisive action' in label:
            return {'summary': 'Show the stranger leaving.', 'issues': [dict(
                target='image', index='31', reason='The stranger should be absent.',
                confidence_percent=100, manual_change_required=True, source_quote='safe and sound.',
                problem_fields=['description', 'prompt'], changes={'description': still, 'prompt': still},
                motion_scope='ambient_only', existing_motion_quote='')]}
        return {'summary': 'The scene is corrected.', 'issues': [dict(
            target='image', index='31', reason='The stranger is gone from the frame.',
            confidence_percent=100, manual_change_required=False, source_quote='safe and sound.',
            changes={'description': still, 'prompt': still}, motion_scope='ambient_only',
            existing_motion_quote='')]}

    result = action.review_action(SimpleNamespace(json_prompt=model), chapter, shot, [beat],
                                  'It was safe and sound.', {}, lambda _: True)
    finding = result['issues'][0]
    assert finding['changes'].get('extension_prompt')
    assert 'coverage_validation_error' not in finding
    assert finding['manual_change_required'] is False
    assert finding['changes']['extension_prompt'].startswith('Recompose the inherited image')


def test_extension_cast_correction_synthesizes_transformation_that_removes_absent_character(
        director, monkeypatch):
    module, chapter, _ = director
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director', module)
    spec = importlib.util.spec_from_file_location(
        'artifact_editor.chapter.isolated_extension_cast', Path(module.__file__).with_name('director_action.py'))
    action = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(action)
    shot = dict(index='31', sequence_parent='30', do_not_animate=False, source_image=False,
                metadata=dict(description='The narrator looks at the Stranger in a castle corridor.',
                              prompt='The narrator looks at the Stranger in a castle corridor.',
                              scene_characters='The_Narrator,Stranger', extension_prompt='complete edit',
                              animation_prompt='Hold a static frame.'))
    beat = dict(phrase='5', event='The stranger disappears.', needs_motion=False,
                priority='important', source_quote='safe and sound.')

    def model(prompt, *, label, **kwargs):
        if 'correcting coverage citation' in label:
            return {'existing_motion_quote': ''}
        return {'summary': 'Remove the departed stranger.', 'issues': [dict(
            target='image', index='31', reason='The stranger has disappeared.',
            confidence_percent=100, manual_change_required=False, source_quote='safe and sound.',
            problem_fields=['scene_characters'], changes={'scene_characters': 'The_Narrator'},
            motion_scope='ambient_only', existing_motion_quote='')]}

    result = action.review_action(SimpleNamespace(json_prompt=model), chapter, shot, [beat],
                                  'It was safe and sound.', {'The_Narrator': {'name': 'The Narrator'},
                                                           'Stranger': {'name': 'Stranger'}}, lambda _: True)
    finding = result['issues'][0]
    assert finding['manual_change_required'] is False
    assert 'Show only these scene characters: The Narrator.' in finding['changes']['extension_prompt']
    assert 'Remove Stranger from the frame entirely.' in finding['changes']['extension_prompt']


def test_character_profile_issue_requires_and_accepts_profile_field_repair(director, monkeypatch):
    module, chapter, _ = director
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director', module)
    spec = importlib.util.spec_from_file_location(
        'artifact_editor.chapter.isolated_profile_repair', Path(module.__file__).with_name('director_action.py'))
    action = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(action)
    current = 'A former blacksmith who knows the craft.'
    repaired = 'A capable factory superintendent overseeing the arms works.'
    shot = dict(index='31', sequence_parent=None, do_not_animate=False, source_image=False,
                image_generation_scene={'characters': {'The Stranger': {'description': current}}},
                metadata=dict(description='The Stranger oversees the factory.',
                              prompt='The Stranger oversees the factory.',
                              scene_characters='The_Stranger', setting='Arms factory', tod='unknown',
                              The_Stranger_description=current,
                              animation_prompt='Hold a static frame.'))
    beat = dict(phrase='5', event='The stranger becomes head superintendent.', needs_motion=False,
                priority='important', source_quote='I became head superintendent;')
    fields = {'description': shot['metadata']['description'], 'prompt': shot['metadata']['prompt'],
              'scene_characters': 'The_Stranger', 'setting': 'Arms factory', 'tod': 'unknown'}
    calls = []

    def model(prompt, *, label, **kwargs):
        calls.append(label)
        if len(calls) == 2:
            assert 'The_Stranger_description' in prompt
            changes = {**fields, 'The_Stranger_description': repaired}
        else:
            changes = dict(fields)
        return {'summary': 'Correct the superintendent depiction.', 'issues': [dict(
            target='image', index='31', reason=(
                'The character description for The_Stranger in image_generation_scene is inaccurate.'),
            confidence_percent=100, manual_change_required=False, source_quote='I became head superintendent;',
            problem_fields=list(fields), changes=changes, motion_scope='ambient_only',
            existing_motion_quote='')]}

    result = action.review_action(SimpleNamespace(json_prompt=model), chapter, shot, [beat],
                                  'I became head superintendent;', {'The_Stranger': {'name': 'The Stranger'}},
                                  lambda _: True)
    finding = result['issues'][0]
    assert len(calls) == 2
    assert finding['manual_change_required'] is False
    assert finding['changes']['The_Stranger_description'] == repaired


@pytest.mark.parametrize('priority,required', [('supporting', False), ('important', True), ('critical', True), (None, True)])
def test_motion_requirement_respects_plot_priority(director, priority, required):
    module, _, _ = director
    beat = {'needs_motion': True}
    if priority is not None:
        beat['priority'] = priority
    assert module.plot_beat_requires_motion(beat) is required
    assert not module.plot_beat_requires_motion(dict(beat, needs_motion=False))


@pytest.mark.parametrize('priority,blocked', [('supporting', False), ('critical', True)])
def test_supporting_outcry_can_remain_offscreen_but_critical_action_is_still_gated(director, monkeypatch, priority, blocked):
    module, chapter, _ = director
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director', module)
    spec = importlib.util.spec_from_file_location('artifact_editor.chapter.isolated_outcry', Path(module.__file__).with_name('director_action.py'))
    action = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(action)
    source = 'The thousands cry, "Fraud!"'
    chapter.soup.phrase.string = source
    still = 'A close-up of the umpire reacting to the offscreen protest.'
    shot = dict(index='31', metadata=dict(description=still, prompt=still, animation_prompt=module.AMBIENT_HOLD_PROMPT),
                do_not_animate=True, sequence_parent=None, source_image=True)
    beats = [dict(event=source, phrase='5', needs_motion=True, source_quote=source,
                  priority=priority, visual_focus='The crowd shouting.')]
    def review(prompt, **kwargs):
        import json
        payload = json.loads(prompt.rsplit('\n', 1)[-1])
        assert payload['beats'][0]['required_motion'] is blocked
        assert 'may remain offscreen' in prompt
        assert 'coverage prerequisites' in prompt
        return dict(summary='The audible outcry accompanies the umpire reaction.', issues=[dict(
            target='image', index='31', reason='Narration carries the protest while the umpire reacts.',
            source_quote=source, confidence_percent=100, manual_change_required=False, changes={},
            motion_scope='single_action' if blocked else 'ambient_only', existing_motion_quote=still)])
    result = action.review_action(SimpleNamespace(json_prompt=review), chapter, shot, beats, source, {}, lambda _: True)
    assert result['issues'][0]['manual_change_required'] is blocked
    assert result['issues'][0]['changes'] == {}


@pytest.mark.parametrize('extension', [False, True])
def test_empty_state_citation_requires_visual_plan_repair(director, monkeypatch, extension):
    import json
    module, chapter, _ = director
    chapter.soup.image['index'] = '87'
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director', module)
    spec = importlib.util.spec_from_file_location(
        'artifact_editor.chapter.isolated_missing_state', Path(module.__file__).with_name('director_action.py'))
    action = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(action)
    source = 'We saw a town in a valley and beyond it a fortress on a hill.'
    shot = dict(index='87', metadata=dict(description='Two travelers on a path.',
                prompt='Two travelers on a path.', animation_prompt=module.AMBIENT_HOLD_PROMPT),
                do_not_animate=False, sequence_parent='86' if extension else None, source_image=False)
    beats = [dict(phrase='5', event='The travelers see a town and a fortress.',
                  needs_motion=False, priority='supporting', source_quote=source)]
    calls = []
    still = 'Two travelers overlook a town in a valley and a fortress on a hill.'
    def model(prompt, *, label, response_schema, **kwargs):
        calls.append(label)
        if 'correcting coverage citation' in label:
            return {'existing_motion_quote': ''}
        changes = {}
        if len(calls) == 3:
            feedback = json.loads(prompt.rsplit('\n', 1)[-1])
            assert feedback['require_plan_correction']
            assert 'no visual evidence' in feedback['correction_error']
            schema = response_schema['properties']['issues']['items']['properties']['changes']
            assert 'anyOf' not in schema  # Empty affirmative changes are no longer permitted.
            assert set(schema['required']) == ({'description', 'prompt', 'extension_prompt'}
                                               if extension else {'description', 'prompt'})
            changes = dict(description=still, prompt=still)
            if extension:
                changes['extension_prompt'] = 'Recompose the inherited image: ' + still
        return dict(summary='Review the setting.', issues=[dict(
            target='image', index='87', reason='The travelers overlook the town and fortress.',
            confidence_percent=100, manual_change_required=False, source_quote=source,
            motion_scope='ambient_only', changes=changes, problem_fields=[], existing_motion_quote=source)])
    result = action.review_action(SimpleNamespace(json_prompt=model), chapter, shot, beats,
                                  source, {}, lambda _: True)
    finding = result['issues'][0]
    assert len(calls) == 3
    assert not finding['manual_change_required']
    assert finding['changes']['description'] == still
    assert finding['changes']['prompt'] == still
    assert not chapter.save_timeline.called



def test_prepare_and_review_saves_proposals_without_applying_them(director):
    import json
    module, chapter, folder = director
    original = str(chapter.soup)
    result = correction(description='A prepared direction')
    result['issues'][0]['confidence_percent'] = 70
    report = module.direct_chapter(chapter, reviewer=lambda _: result, max_passes=1, prepare_only=True)
    assert str(chapter.soup) == original
    chapter.save_timeline.assert_not_called()
    assert report['preparation_only'] is True
    assert report['passes'][0]['issues'][0]['application_status'] == 'prepared'
    assert report['after']['shots'][0]['metadata']['description'] == 'A prepared direction'
    saved = json.loads(next(folder.rglob('director-review.json')).read_text())
    assert saved['preparation_only'] is True
    sys.modules['artifact_editor.chapter.director_media'].sync_report.assert_not_called()


@pytest.mark.parametrize('selected', [[], ['poetry'], ['baseball', 'poetry']])
def test_action_context_uses_explicit_book_genres_not_story_title(director, monkeypatch, selected):
    import json
    module, chapter, root = director
    path = root / chapter.bookdir / 'config.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'genres': selected}))
    chapter.title = 'Casey at the Bat'
    event = 'Rosa waits for the next pitch.'
    chapter.soup.phrase.string = event
    chapter.soup.image.attrs.update(description=event, prompt=event, animation_prompt=module.AMBIENT_HOLD_PROMPT)
    shot = module.plan_snapshot(chapter, {'Rosa'})['shots'][0]
    beat = dict(event=event, needs_motion=False, source_quote=event)
    finding = dict(target='image', index='31', reason='The starting state is present.',
                   confidence_percent=100, source_quote=event, manual_change_required=False,
                   motion_scope='ambient_only', changes={}, existing_motion_quote=event)
    model = Mock(return_value=dict(summary='Covered.', issues=[finding]))
    action = load_action(module, monkeypatch)
    result = action.review_action(SimpleNamespace(json_prompt=model), chapter, shot, [beat],
                                  event, {'Rosa'}, lambda _: True)
    prompt = model.call_args.args[0]
    assert ('Baseball context' in prompt) == ('baseball' in selected)
    assert 'Casey' not in prompt
    assert not result['issues'][0]['changes']


def test_book_genre_changes_invalidate_completed_director_progress(director):
    import json
    module, chapter, root = director
    reviewer = Mock(return_value=dict(summary='Covered.', issues=[]))
    module.direct_chapter(chapter, reviewer=reviewer, resume=True)
    module.direct_chapter(chapter, reviewer=reviewer, resume=True)
    reviewer.assert_called_once()
    path = root / chapter.bookdir / 'config.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'genres': ['fantasy', 'fable']}))
    module.direct_chapter(chapter, reviewer=reviewer, resume=True)
    assert reviewer.call_count == 2
    assert 'BOOK GENRES: Fable, Fantasy' in reviewer.call_args.args[0]


def test_genre_changed_during_review_blocks_commit(director):
    import json
    module, chapter, root = director
    before = str(chapter.soup)
    def edit_during_review(prompt):
        path = root / chapter.bookdir / 'config.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'genres': ['baseball']}))
        return correction(description='Fox safely cradles her cub.')
    with pytest.raises(ValueError, match='genres.*changed'):
        module.direct_chapter(chapter, reviewer=edit_during_review, max_passes=1)
    assert str(chapter.soup) == before
    chapter.save_timeline.assert_not_called()


@pytest.mark.parametrize('failure', ['initial_budget', 'repair_budget', 'wrong_image', 'many_issues',
                                   'repair_wrong_image', 'source_anchor', 'invalid_problem_fields'])
def test_action_boundary_rejects_unverifiable_responses(director, monkeypatch, failure):
    from copy import deepcopy
    module, chapter, _ = director
    event = 'Ada opens the door.'
    chapter.soup.phrase.string = event
    chapter.soup.image.attrs.update(description='Ada stands at a closed door.', prompt='Ada stands at a closed door.',
                                    animation_prompt=event)
    shot = module.plan_snapshot(chapter, {'Ada'})['shots'][0]
    beat = dict(event=event, needs_motion=True, source_quote='Invented anchor.' if failure == 'source_anchor' else event)
    finding = dict(target='image', index='31', reason='The action is visible.', confidence_percent=100,
                   source_quote=event, changes={}, motion_scope='single_action',
                   manual_change_required=False, existing_motion_quote=event, problem_fields=[])
    response = dict(summary='Review.', issues=[finding])
    fits = Mock(return_value=True)
    if failure == 'initial_budget': fits.return_value = False
    if failure == 'repair_budget':
        finding['manual_change_required'] = True
        fits.side_effect = [True, False]
    if failure == 'wrong_image': finding['index'] = '999'
    if failure == 'many_issues': response['issues'].append(deepcopy(finding))
    if failure == 'invalid_problem_fields': finding['problem_fields'] = ['not_editable']
    model = Mock(return_value=response)
    if failure == 'repair_wrong_image':
        finding['manual_change_required'] = True
        bad = deepcopy(response)
        bad['issues'][0]['index'] = '999'
        model.side_effect = [response, bad]
    action = load_action(module, monkeypatch)
    with pytest.raises(ValueError, match='budget|verify|corrected issue|narration anchor|problem fields'):
        action.review_action(SimpleNamespace(json_prompt=model), chapter, shot, [beat], event, {'Ada'}, fits)
    assert model.call_count == (0 if failure == 'initial_budget' else 2 if failure == 'repair_wrong_image' else 1)


@pytest.mark.parametrize('score', [0, 37, 100])
def test_importance_preserves_director_rating_independent_of_confidence(director, score):
    module, chapter, _ = director
    result = correction(animation_prompt='The cub is returned safely.')
    issue = result['issues'][0]
    issue.update(importance=score, importance_reason='The audience must see the safe return.')
    module.validate_review(result, chapter, 'She brought her back her little one, safe and sound.', {})
    assert issue['importance'] == score
    assert issue['confidence_percent'] == 90
    assert issue['importance_source'] == 'director_self_assessment'


@pytest.mark.parametrize('score', [-1, 101, True, 30.5, '90'])
def test_importance_rejects_invalid_scores(director, score):
    module, _, _ = director
    with pytest.raises(ValueError, match='importance'):
        module.ensure_importance({'importance': score})


def test_legacy_importance_is_explicit_estimate_and_survives_reuse(director):
    module, _, _ = director
    issue = correction(animation_prompt='Hold on the safe return.')['issues'][0]
    module.ensure_importance(issue)
    assert issue['importance_source'] == 'estimated'
    assert 0 <= issue['importance'] <= 100
    first = dict(issue)
    module.ensure_importance(issue)
    assert issue == first


def test_review_schema_requires_importance_and_explanation(director):
    module, chapter, _ = director
    schema = module.review_schema(chapter, {})
    issue = schema['properties']['issues']['items']
    assert {'importance', 'importance_reason'} <= set(issue['required'])


def test_batch_importance_average_includes_zero_and_distinguishes_empty(director):
    module, _, _ = director
    batch = module.importance_summary([{'importance': 0, 'confidence_percent': 100},
                                       {'importance': 95, 'confidence_percent': 50},
                                       {'importance': 40, 'confidence_percent': 75}])
    assert batch == dict(count=3, average=45.0, estimated=0,
                         confidence_count=3, confidence_average=75.0)
    assert module.importance_summary([]) == dict(count=0, average=None,
                                                estimated=0, confidence_count=0, confidence_average=None)
    assert module.importance_summary([{'changes': {'animation_prompt': 'Hold'}}])['estimated'] == 1


@pytest.mark.parametrize('apply_setting', ['scene', 'none', 'image_only'])
def test_monkeys_paw_prepare_routes_setting_to_scene_before_retry(director, monkeypatch, apply_setting):
    """Image 47's fallback must not hide Scene 0's bedroom from generation."""
    module, chapter, _ = director
    from copy import copy
    path = Path(__file__).parents[1] / 'src/artifact_editor/chapter/scenes.py'
    spec = importlib.util.spec_from_file_location('director_test_real_scenes', path)
    scenes = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(scenes)
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.scenes', scenes)
    chapter.soup = BeautifulSoup(
        '<chapter><paragraph><scene index="0" description="a dark bedroom"/>'
        '<image index="46"/><image index="47" setting="a dimly lit parlour with a dying fire"/>'
        '<phrase index="5">Herbert wipes his hand on his coat and goes up to bed.</phrase>'
        '<scene index="1" description="the upstairs bedroom"/><image index="48"/>'
        '</paragraph></chapter>', 'xml')
    chapter.get_scene = lambda image: {'setting': scenes.setting_description(image)}
    chapter._director_prepare_only = True
    draft = copy(chapter)
    draft.soup = BeautifulSoup(str(chapter.soup), 'xml')
    source = chapter.soup.phrase.get_text()
    beat = dict(phrase='5', event=source, source_quote=source, needs_motion=False)
    report = {'plot_outline': [beat], 'passes': []}
    package = ModuleType('artifact_editor.chapter')
    package.__path__ = []
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter', package)
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director', module)
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.plot_outline',
                        SimpleNamespace(shot_phrase_ids=lambda image: ['5'] if image['index'] == '47' else []))
    calls = []
    def review(llm, reviewed_chapter, shot, *args, **kwargs):
        calls.append(shot)
        if len(calls) == 1:
            assert shot['image_generation_scene']['setting'] == 'a dark bedroom'
            changes = {'setting': 'a dimly lit parlour with a dying fire'}
        elif apply_setting == 'scene':
            assert shot['image_generation_scene']['setting'] == 'a dimly lit parlour with a dying fire'
            assert reviewed_chapter.soup.scene['description'] == changes_setting
            changes = {}
        else:
            assert shot['image_generation_scene']['setting'] == 'a dark bedroom'
            feedback = kwargs['_coverage_feedback']
            assert feedback['require_plan_correction'] is True
            assert 'setting' in feedback['required_correction_fields']
            assert 'renderer still consumes' in feedback['correction_error']
            changes = {'setting': changes_setting}
        return {'summary': 'Correct the inherited environment.', 'issues': [dict(
            target='image', index='47', reason='Herbert is still in the parlour before going to bed.',
            confidence_percent=95, source_quote=source, changes=changes)]}
    changes_setting = 'a dimly lit parlour with a dying fire'
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director_action', SimpleNamespace(review_action=review))
    if apply_setting != 'scene':
        # A broken application gets bounded repair requests, never an
        # affirmative re-review of the unchanged renderer setting.
        def broken_apply(draft, patches, *args):
            if apply_setting == 'image_only':
                for target, changes in patches:
                    target.attrs.update(changes)
        monkeypatch.setattr(module, '_apply_patches', broken_apply)
        with pytest.raises(ValueError, match='effective generation setting'):
            module._check_plot_coverage(SimpleNamespace(), chapter, draft, str(chapter.soup), source,
                                        {}, {}, {}, report, lambda *_: None)
        assert len(calls) == 4
        assert all(review['issues'][0]['application_status'] == 'ineffective_correction'
                   for review in report['passes'])
    else:
        module._check_plot_coverage(SimpleNamespace(), chapter, draft, str(chapter.soup), source,
                                    {}, {}, {}, report, lambda *_: None)
        assert len(calls) == 2
        assert scenes.setting_description(draft.soup.find('image', index='46')) == changes_setting
        assert scenes.setting_description(draft.soup.find('image', index='48')) == 'the upstairs bedroom'
        assert report['passes'][-1]['issues'][0]['application_status'] == 'coverage_verified'
    assert chapter.soup.scene['description'] == 'a dark bedroom'
    chapter.save_timeline.assert_not_called()


def test_director_splits_conflicting_inherited_setting_edits(director, monkeypatch):
    module, chapter, _ = director
    chapter.soup = BeautifulSoup('<chapter><paragraph><scene index="0" description="bedroom"/>'
                                 '<image index="47"/><image index="48"/></paragraph></chapter>', 'xml')
    from artifact_editor.images import images
    monkeypatch.setattr(images, 'build_replacement_prompt', lambda *a, **kw: None)
    module._apply_patches(chapter, [(chapter.soup.image, {'setting': 'parlour'}),
                                   (chapter.soup.find('image', index='48'), {'setting': 'garden'})], {}, {})
    assert chapter.soup.image.find_previous('scene')['description'] == 'parlour'
    assert chapter.soup.find('image', index='48').find_previous('scene')['description'] == 'garden'
    assert len(chapter.soup.find_all('scene')) == 2


@pytest.mark.parametrize('repair_succeeds', [True, False])
def test_prepare_repairs_ineffective_image_43_proposal_before_pausing(director, monkeypatch, repair_succeeds):
    module, chapter, _ = director
    from copy import copy
    chapter.soup.image['index'] = '43'
    chapter._director_prepare_only = True
    draft = copy(chapter)
    draft.soup = BeautifulSoup(str(chapter.soup), 'xml')
    source = chapter.soup.phrase.get_text()
    beat = dict(phrase='5', event='The cub is returned safely.', source_quote='safe and sound.', needs_motion=False)
    report = {'plot_outline': [beat], 'passes': []}
    package = ModuleType('artifact_editor.chapter')
    package.__path__ = []
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter', package)
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director', module)
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.plot_outline',
                        SimpleNamespace(shot_phrase_ids=lambda image: ['5']))
    calls = []
    def review(llm, reviewed_chapter, shot, *args, **kwargs):
        calls.append(shot)
        changes = {field: shot['metadata'][field] for field in ('description', 'prompt')}
        if len(calls) > 1:
            if len(calls) == 3 and repair_succeeds:
                assert shot['metadata']['description'] == 'Fox reunited with her cub safely.'
                assert '_coverage_feedback' not in kwargs
                changes = {}
            else:
                feedback = kwargs['_coverage_feedback']
                assert feedback['require_plan_correction'] is True
                assert set(feedback['required_correction_fields']) == {'description', 'prompt'}
                assert 'no effective generation plan change' in feedback['correction_error']
                assert feedback['previous_review']['application_status'] == 'ineffective_correction'
                if repair_succeeds:
                    changes = dict(description='Fox reunited with her cub safely.',
                                   prompt='Fox reunited with her cub safely.')
        return dict(summary='Repair the missing safe return.', issues=[dict(
            target='image', index='43', confidence_percent=95, source_quote='safe and sound.',
            reason='The cub is returned safely.', changes=changes)])
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director_action', SimpleNamespace(review_action=review))
    if repair_succeeds:
        module._check_plot_coverage(SimpleNamespace(), chapter, draft, str(chapter.soup), source,
                                    {}, {}, {}, report, lambda *_: None)
        assert len(calls) == 3
        assert [review['issues'][0]['application_status'] for review in report['passes']] == [
            'ineffective_correction', 'prepared', 'coverage_verified']
    else:
        with pytest.raises(ValueError, match='after 3 repair attempts.*no effective generation plan change'):
            module._check_plot_coverage(SimpleNamespace(), chapter, draft, str(chapter.soup), source,
                                        {}, {}, {}, report, lambda *_: None)
        assert len(calls) == 4
        assert all(review['issues'][0]['application_status'] == 'ineffective_correction'
                   for review in report['passes'])
    assert chapter.soup.image['description'] == 'Burning forest'
    chapter.save_timeline.assert_not_called()


def test_plan_passes_per_image_lora_context_to_reviewers(director, monkeypatch):
    module, chapter, _ = director
    context = sys.modules['artifact_editor.chapter.director_loras']
    context.image_context = lambda chapter, image: {'available': [{'character_tag': 'Fox',
        'trigger_words': ['fox_identity'], 'prompt_reference': '[Fox]'}]}
    shot = module.plan_snapshot(chapter, {'Fox'})['shots'][0]
    assert shot['lora_context']['available'][0]['trigger_words'] == ['fox_identity']
    prompt = module.review_prompt('Story', {}, {'shots': [shot], 'scenes': []})
    assert 'fox_identity' in prompt
    assert '[Fox]' in prompt


def test_shot_reviews_receive_full_prop_names_aliases_and_descriptions(director, monkeypatch):
    module, chapter, _ = director
    records = {'board-id': {'name': 'chess board', 'alias': ['chessboard'],
                           'description': 'A wooden board with alternating dark and pale squares.'}}
    monkeypatch.setattr(sys.modules['artifact_editor.props.props'], 'get_all_props', lambda _: records)
    chapter.get_scene = lambda image: {'description': 'A game', 'prop_catalog': records}
    plan = module.plan_snapshot(chapter, {'Fox'})
    assert plan['prop_catalog'] == records
    assert 'prop_catalog' not in plan['shots'][0]['image_generation_scene']
    # Force the scoped/batched path, which must retain the full catalog.
    prompts = module.review_batches('Story', {}, plan,
        fits_prompt=lambda prompt: '"narration_position"' in prompt)
    assert len(prompts) == 1
    prompt = prompts[0]['prompt']
    assert all(value in prompt for value in ('board-id', 'chess board', 'chessboard', records['board-id']['description']))
    assert 'comma-separated canonical prop tags' in prompt


def test_action_repair_receives_prop_catalog_without_changing_saved_shot_shape(resumable_production, monkeypatch):
    module, chapter, _, _, _ = resumable_production
    records = {'prop-id': {'name': 'board', 'description': 'A wooden game board', 'alias': ['chess board']}}
    monkeypatch.setattr(sys.modules['artifact_editor.props.props'], 'get_all_props', lambda _: records)
    review = Mock(side_effect=RuntimeError('Captured action prompt input'))
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director_action', SimpleNamespace(review_action=review))
    with pytest.raises(RuntimeError, match='Captured action'):
        module.direct_chapter(chapter)
    assert review.call_args.args[2]['prop_catalog'] == records
    assert 'prop_catalog' not in module.plan_snapshot(chapter, {'Fox'})['shots'][0]


@pytest.mark.parametrize('field', ['scene_characters', 'setting', 'description', 'animation_prompt'])
@pytest.mark.parametrize('marker', ['changes={}', ' changes = { } '])
def test_no_change_marker_is_not_valid_metadata(director, field, marker):
    module, chapter, _ = director
    before = str(chapter.soup)
    with pytest.raises(ValueError, match='no-change marker'):
        module.validate_review(correction(**{field: marker}), chapter, chapter.soup.phrase.get_text(), {'Fox'})
    assert str(chapter.soup) == before


def test_scene_cast_validation_accepts_catalog_names_aliases_and_empty_cast(director):
    module, chapter, _ = director
    catalog = {'Fox': {'name': 'Mother Fox', 'aliases': ['Vixen']}}
    for cast in ('Fox', 'Mother Fox', 'Vixen', 'mother fox,Fox', ''):
        patches = module.validate_review(correction(scene_characters=cast), chapter,
                                         chapter.soup.phrase.get_text(), catalog)
        assert patches[0][1]['scene_characters'] == cast
    review = correction(scene_characters='Fox,Wolf')
    patches = module.validate_review(review, chapter, chapter.soup.phrase.get_text(), catalog)
    assert patches[0][1]['scene_characters'] == 'Fox'
    assert 'Wolf' in review['issues'][0]['validation_warning']


def test_empty_changes_object_remains_a_valid_no_change_review(director):
    module, chapter, _ = director
    result = correction()
    assert module.validate_review(result, chapter, chapter.soup.phrase.get_text(), {'Fox'})[0][1] == {}


def test_vignette_director_uses_chapter_evidence_only(director):
    module, chapter, _ = director
    catalog = {tag: {} for tag in ('Fox', 'Ox', 'Kit', 'Crow', 'Stag', 'Owl', 'Wolf', 'Mouse')}
    catalog['Kit']['aliases'] = ['the cub']
    catalog['Owl']['name'] = 'Old Owl'
    chapter.soup.phrase.string = 'Fox called to the cub.'
    chapter.soup.phrase['speaker'] = 'Crow'
    chapter.soup.image['scene_characters'] = 'old owl'
    chapter.soup.image['focus_character'] = 'Stag'
    chapter.soup.image['Wolf_pose'] = 'standing'
    chapter.config = {'vignette_chapters': True}
    selected = module.review_characters(chapter, catalog, [{'characters': ['Mouse']}])
    assert set(selected) == set(catalog) - {'Ox'}
    catalog['CROW'] = {'name': 'Crow'}
    assert 'CROW' not in module.review_characters(chapter, catalog)
    chapter.config['vignette_chapters'] = False
    assert module.review_characters(chapter, catalog) == catalog


def test_director_large_cast_keeps_fixed_properties_and_validates_edits(director):
    module, chapter, _ = director
    tags = {f'Animal_{i}' for i in range(300)}
    issue = module.review_schema(chapter, tags)['properties']['issues']['items']
    fields = issue['properties']['changes']['anyOf'][0]['properties']
    assert set(fields) == module.IMAGE_FIELDS | {'character_changes'}
    assert set(fields['character_changes']['items']['properties']['tag']['enum']) == tags
    result = correction(character_changes=[dict(tag='Animal_1', action='turns', pose='upright')])
    module.validate_review(result, chapter, 'safe and sound.', tags)
    assert result['issues'][0]['changes'] == {'Animal_1_action': 'turns', 'Animal_1_pose': 'upright'}
    assert module.expand_character_changes({'character_changes': [
        dict(tag='Animal_1', action='turns'), dict(tag='Animal_1', motivation='curious'),
    ]}, tags) == {'Animal_1_action': 'turns', 'Animal_1_motivation': 'curious'}
    for edits in [[dict(tag='Fox', pose='standing')], [dict(tag='Animal_1', src='bad')],
                  [dict(tag='Animal_1', pose='a'), dict(tag='Animal_1', pose='b')]]:
        with pytest.raises(ValueError):
            module.expand_character_changes({'character_changes': edits}, tags)


def test_vignette_review_prompt_and_validation_share_the_same_cast(director, monkeypatch):
    module, chapter, _ = director
    chapter.config = {'vignette_chapters': True}
    chapter.soup.phrase['speaker'] = 'Fox'
    characters = sys.modules['artifact_editor.characters.characters']
    monkeypatch.setattr(characters, 'get_book_catalog', lambda _: {'Fox': {}, 'Badger': {}})

    def review(prompt):
        assert 'Badger' not in prompt
        return correction(character_changes=[dict(tag='Badger', action='runs')])

    with pytest.raises(ValueError, match='character edit'):
        module.direct_chapter(chapter, reviewer=review)
    chapter.save_timeline.assert_not_called()


def test_focused_character_edit_array_is_limited_to_visible_cast(director, monkeypatch):
    module, chapter, _ = director
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director', module)
    spec = importlib.util.spec_from_file_location('artifact_editor.chapter.director_correction',
        Path(module.__file__).with_name('director_correction.py'))
    focused = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(focused)
    chapter.get_image = lambda _: chapter.soup.image
    chapter.soup.image['scene_characters'] = 'Vixen'
    catalog = {'Fox': {'aliases': ['Vixen']}, 'Wolf': {}}
    for enabled in (False, True):
        schema = focused.correction_schema(chapter, catalog, '31', dict(image=enabled, animation=True))
        issue = schema['properties']['issues']['items']
        fields = issue['properties']['changes']['properties']
        if enabled:
            assert fields['character_changes']['items']['properties']['tag']['enum'] == ['Fox']
        else:
            assert set(fields) == {'animation_prompt'}


def test_director_counts_extensions_outside_review_batch(director, monkeypatch):
    module, chapter, _ = director
    continuity = continuity_module(module, monkeypatch)
    chapter.soup = BeautifulSoup('<chapter><paragraph>' + ''.join(
        f'<image index="{i}"/><phrase>They talked together.</phrase>' for i in range(7)
    ) + '</paragraph></chapter>', 'xml')
    for i in range(1, 7):
        module.apply_structure(chapter.soup, chapter.soup.find('image', index=str(i)), injection(i - 1))
    plan = module.plan_snapshot(chapter, {})
    batches = continuity.continuity_batches(plan)
    assert len(batches) == 2
    for prompt in (module.review_batches('They talked together.', {}, plan)[0]['prompt'],
                   batches[0]['prompt'], batches[1]['prompt']):
        assert 'Keep continuous action in the same sequence' in prompt
        assert '"sequence_extension_count": 6' in prompt
    assert all('sequence_extension_count' not in shot for shot in plan['shots'])


def test_director_limits_combined_joins_and_keeps_independent_shots(director):
    module, chapter, _ = director
    chapter.soup = BeautifulSoup('<chapter><paragraph>' + ''.join(
        f'<image index="{i}"/><phrase>They talked together.</phrase>' for i in range(14)
    ) + '</paragraph></chapter>', 'xml')
    images = chapter.soup.find_all('image')
    module.apply_structure(chapter.soup, images[12], injection(11))
    issues = [structural_issue(i, injection(i - 1)) for i in range(11, 0, -1)]
    patches = [(images[int(i['index'])], {module.STRUCTURE_KEY: i['structure']}) for i in issues]
    selected = module._select_patches(dict(issues=issues), patches, chapter=chapter, approved=True)
    assert len(selected) == 10
    assert issues[0]['application_status'] == 'skipped_sequence_limit'
    assert '12 extensions' in issues[0]['validation_error']
    assert not images[1].has_attr('sequence_parent')
    for i in range(1, 11):
        module.apply_structure(chapter.soup, images[i], injection(i-1))
    with pytest.raises(module.SequenceLimitError):
        module.apply_structure(chapter.soup, images[11], injection(10))
    assert images[12]['sequence_parent'] == '11'
    module.apply_structure(chapter.soup, images[13], injection(12))
    assert images[13]['sequence_parent'] == '11'


def test_automated_review_skips_invalid_injection_and_keeps_valid_edits(director):
    module, chapter, _ = director
    conversation(chapter)
    images = chapter.soup.find_all('image')
    issues = [structural_issue(2, injection(3)), structural_issue(3, injection(2))]
    patches = [(images[1], {module.STRUCTURE_KEY: issues[0]['structure']}),
               (images[2], {module.STRUCTURE_KEY: issues[1]['structure']})]
    selected = module._select_patches(dict(issues=issues), patches, chapter=chapter, approved=True)
    assert selected == [patches[1]]
    assert issues[0]['application_status'] == 'skipped_invalid_structure'
    assert 'earlier image' in issues[0]['validation_error']
    assert issues[1]['application_status'] == 'selected'
    assert not images[1].has_attr('sequence_parent')


def test_automated_review_skips_conflicting_injection_text(director):
    module, chapter, _ = director
    conversation(chapter)
    chapter._director_prepare_only = True
    issue = structural_issue(2, injection(1))
    issue['changes']['extension_prompt'] = 'A different action'
    result = dict(summary='Conflicting instructions', issues=[issue])
    patches = module.validate_review(result, chapter, 'They sat together. They listened together.', {})
    assert module._select_patches(result, patches, chapter=chapter, approved=True) == []
    assert issue['application_status'] == 'skipped_invalid_structure'
    assert not chapter.soup.find('image', index='2').has_attr('sequence_parent')


def test_inferred_scene_makes_extension_independent(director, monkeypatch):
    module, chapter, _ = director
    chapter.soup = BeautifulSoup(
        '<chapter><paragraph><scene index="0" description="Study" tod="day"/>'
        '<image index="0"/><phrase>They talk.</phrase>'
        '<image index="1" sequence_parent="0" workflow_image_template="extend" extension_source_image="0"/><phrase>He replies.</phrase>'
        '<image index="2" sequence_parent="0" extension_source_image="1"/><phrase>She listens.</phrase>'
        '</paragraph></chapter>', 'xml')
    images = chapter.soup.find_all('image')
    path = Path(__file__).parents[1] / 'src/artifact_editor/images/extensions.py'
    spec = importlib.util.spec_from_file_location('test_extensions', path)
    extensions = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(extensions)
    monkeypatch.setitem(sys.modules, 'artifact_editor.images.extensions', extensions)
    monkeypatch.setattr(sys.modules['const'], 'DEFAULT_IMAGE_TEMPLATE', 'default', raising=False)
    monkeypatch.setitem(sys.modules, 'artifact_editor.textoviva.workflow',
                        SimpleNamespace(default_image_workflow=lambda chapter, default: default))
    module._apply_patches(chapter, [
        (images[0], {'setting': 'Study'}),
        (images[1], {'setting': 'Hall', 'animation_prompt': 'He replies'}),
    ], {}, {})
    assert len(chapter.soup.find_all('scene')) == 2
    assert chapter.soup.scene['description'] == 'Study'
    assert not images[1].has_attr('sequence_parent')
    assert images[1]['workflow_image_template'] == 'default'
    assert images[2]['sequence_parent'] == '1'
    assert images[1]['animation_prompt'] == 'He replies'


def test_prompt_progress_counts_document_order_and_preserves_stage(director):
    from gpu_tasks import gpu_label, task_label
    module, chapter, _ = director
    chapter.soup.paragraph.append(BeautifulSoup(
        '<image index="0" prompt="Forest"/>', 'xml').image)
    chapter.soup.paragraph.append(BeautifulSoup(
        '<phrase index="6" duration="2">They left.</phrase>', 'xml').phrase)
    labels, updates = [], []
    def generate(chapter_copy, image, **kwargs):
        labels.append(gpu_label.get())
        image['animation_prompt'] = 'They walk.'
    images = sys.modules['artifact_editor.images.images']
    images.generate_animation_prompt.side_effect = generate
    images.generate_missing_metadata.side_effect = lambda c, progress: progress(100, 'Missing metadata complete')
    stage = '[9/13] Director reviewing visual plan'
    with task_label(stage):
        module.direct_chapter(chapter, reviewer=lambda _: dict(summary='Ready', issues=[]),
                              progress=lambda p, m: updates.append((p, m)))
        assert gpu_label.get() == stage
    detail = 'Image 2/2 · ID 0 · Writing animation prompt'
    assert labels == [f'{stage} · {detail}']
    assert updates[0] == (5, 'Missing metadata complete')
    assert updates[1][1] == detail and 5 < updates[1][0] < 20
