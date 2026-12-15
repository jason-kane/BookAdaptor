"""Director rebuilds cover actual dependency changes and survive partial failures."""
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import sys

from bs4 import BeautifulSoup
import pytest
import importlib.util

def load_module(name, filename):
    path = Path(__file__).parents[1] / "src/artifact_editor/chapter" / filename
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

media = load_module("isolated_director_media", "director_media.py")
director = load_module("isolated_media_director", "director.py")
from artifact_editor.images import extensions


def snapshot(chapter):
    shots = []
    for image in chapter.images():
        scene = image.find_previous('scene')
        shots.append(dict(index=str(image['index']),
            metadata={key: image[key] for key in ('description', 'prompt', 'animation_prompt') if image.has_attr(key)},
            scene_index=scene['index'] if scene is not None else None,
            source_image=image.get('workflow_image_template') == 'source.chapter',
            do_not_animate=image.get('do_not_animate') == '1',
            **{key: image.get(key) for key in ('sequence_parent', 'extension_source_image',
                                              'extension_source_frame', 'workflow_image_template')}))
    return dict(shots=shots, scenes=[dict(s.attrs) for s in chapter.soup.find_all('scene')])


@pytest.fixture
def setup_media(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director', director)
    monkeypatch.setitem(sys.modules, 'artifact_editor.images.source', SimpleNamespace(SOURCE_WORKFLOW='source.chapter'))
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path), FPS=24))
    soup = BeautifulSoup('''<chapter><paragraph index="0">
        <image index="1" description="Two people" animation_prompt="Talk" src="1.png"/>
        <phrase index="1" duration="2" frames="48">Hello.</phrase>
        <image index="2" description="A reply" animation_prompt="Reply" src="2.png" sequence_parent="1"
         extension_source_image="1" extension_source_frame="displayed_end" extension_prompt="Closer view"/>
        <phrase index="2" duration="2" frames="48">Good morning.</phrase>
        <image index="3" description="Same still" animation_prompt="Listen" src="3.png" sequence_parent="1"
         extension_source_image="1" extension_source_frame="first" extension_prompt=""/>
        <phrase index="3" duration="2" frames="48">A pause.</phrase>
        <image index="4" description="A reaction" animation_prompt="React" src="4.png" sequence_parent="1"
         extension_source_image="2" extension_source_frame="displayed_end" extension_prompt="A reaction"/>
        <phrase index="4" duration="2" frames="48">A reply.</phrase>
        <image index="5" description="Elsewhere" animation_prompt="Walk" src="5.png"/>
        <phrase index="5" duration="2" frames="48">Elsewhere.</phrase>
        </paragraph></chapter>''', 'xml')
    class Chapter:
        chapterdir = 'chapter/1'
        language = 'english'
        def __init__(self):
            self.soup = soup
            self.events = []
            self.textoviva = SimpleNamespace(generate_missing_animations=self.animate)
        def get_xml(self): return self.soup
        def images(self): return self.soup.find_all('image')
        def get_image(self, index): return self.soup.find('image', index=str(index))
        def load_xml(self, force=False): pass
        def get_image_filename(self, image): return str(tmp_path / image['src'])
        def get_image_style(self, image): return 'none'
        def get_paragraph_dir(self, index): return 'paragraphs/' + str(index)
        def animate(self, regenerate_image_index, **kwargs):
            self.events.append(('animation', str(regenerate_image_index)))
            self.get_image(regenerate_image_index)['animated_src'] = f'{regenerate_image_index}-new.mp4'
    chapter = Chapter()
    for image in chapter.images():
        (tmp_path / image['src']).touch()
    def generate(chapter, index, force=True):
        chapter.events.append(('image', str(index)))
        image = chapter.get_image(index)
        image['src'] = f'{index}-new.png'
        (tmp_path / image['src']).touch()
    monkeypatch.setitem(sys.modules, 'artifact_editor.images.jobs', SimpleNamespace(generate_timeline_image=generate))
    monkeypatch.setattr(extensions, 'is_stale', lambda *args: False)
    monkeypatch.setattr(extensions, 'displayed_frames', lambda *args: 48)
    import artifact_editor.images.animation_source as animation
    monkeypatch.setattr(animation, 'animation_filename', lambda *args: 'existing.mp4')
    monkeypatch.setattr(animation, 'animation_frame_count', lambda *args: 48)
    return chapter


def commit_change(chapter, index, field, value):
    before = snapshot(chapter)
    chapter.get_image(index)[field] = value
    after = snapshot(chapter)
    report = dict(before=before, after=after, review_id='test-review', status='reviewed')
    path = media._path(chapter, 'director-review.json')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report))
    return report


def test_proposal_links_merge_individually_only_after_required_media_is_acknowledged(setup_media):
    chapter = setup_media
    first = commit_change(chapter, 1, 'description', 'A corrected composition')
    media.sync_report(chapter, first)
    second = commit_change(chapter, 5, 'animation_prompt', 'A corrected walk')
    media.sync_report(chapter, second)
    record = {'proposals': [dict(status='approved', apply_intent=intent)
                            for intent in (first, second)] + [dict(status='denied')]}
    media.annotate_merged_proposals(chapter, record)
    assert [p['merged'] for p in record['proposals']] == [False, False, False]
    state = media._read(media._path(chapter))
    state['pending']['1']['image'] = False
    media._write(media._path(chapter), state)
    media.annotate_merged_proposals(chapter, record)
    assert not record['proposals'][0]['merged']  # Its animation is still pending.
    del state['pending']['1']
    media._write(media._path(chapter), state)
    media.annotate_merged_proposals(chapter, record)
    assert [p['merged'] for p in record['proposals']] == [True, False, False]


def test_animation_change_rebuilds_endpoint_consumers_but_preserves_still_branch(setup_media):
    chapter = setup_media
    commit_change(chapter, 2, 'animation_prompt', 'A corrected reply')
    assert media.pending_summary(chapter) == {'images': 1, 'animations': 2}
    # The same object can require both an image and animation redraw, but the
    # Generate button counts that object only once.
    assert media.pending_object_count(chapter) == 2
    phrases = [str(p) for p in chapter.soup.find_all('phrase')]
    result = media.rebuild_director_media(chapter)
    assert chapter.events == [('animation', '2'), ('image', '4'), ('animation', '4')]
    assert result == {'images': ['4'], 'animations': ['2', '4']}
    assert [str(p) for p in chapter.soup.find_all('phrase')] == phrases
    assert media.pending_summary(chapter) == {'images': 0, 'animations': 0}
    media.rebuild_director_media(chapter)
    assert len(chapter.events) == 3


def test_base_still_change_rebuilds_all_consumers_and_leaves_unrelated_images(setup_media):
    chapter = setup_media
    commit_change(chapter, 1, 'description', 'Corrected shared composition')
    media.rebuild_director_media(chapter)
    assert [index for kind, index in chapter.events if kind == 'image'] == ['1', '2', '3', '4']
    assert [index for kind, index in chapter.events if kind == 'animation'] == ['1', '2', '3', '4']
    assert chapter.get_image(5)['src'] == '5.png'


def test_partial_failure_retries_animation_without_repeating_completed_still(setup_media):
    chapter = setup_media
    commit_change(chapter, 5, 'description', 'Corrected independent shot')
    animate = chapter.textoviva.generate_missing_animations
    chapter.textoviva.generate_missing_animations = Mock(side_effect=RuntimeError('GPU unavailable'))
    with pytest.raises(RuntimeError, match='GPU unavailable'):
        media.rebuild_director_media(chapter)
    assert media.pending_summary(chapter) == {'images': 0, 'animations': 1}
    chapter.textoviva.generate_missing_animations = animate
    media.rebuild_director_media(chapter)
    assert chapter.events == [('image', '5'), ('animation', '5')]
    assert media.pending_summary(chapter) == {'images': 0, 'animations': 0}


def test_new_review_accumulates_outstanding_changes(setup_media):
    chapter = setup_media
    first = commit_change(chapter, 2, 'animation_prompt', 'Corrected reply')
    media.sync_report(chapter, first)
    second = commit_change(chapter, 5, 'description', 'Corrected elsewhere')
    media.sync_report(chapter, second)
    assert media.pending_summary(chapter) == {'images': 2, 'animations': 3}


def test_scene_change_marks_only_its_images_and_source_illustrations_stay_selected(setup_media):
    chapter = setup_media
    scene = chapter.soup.new_tag('scene', index='0', description='Old setting')
    chapter.get_image(5).insert_before(scene)
    chapter.get_image(5)['workflow_image_template'] = 'source.chapter'
    before = snapshot(chapter)
    scene['description'] = 'Corrected setting'
    after = snapshot(chapter)
    assert media.changed_media(before, after) == {}
    chapter.get_image(5).attrs.pop('workflow_image_template')
    before = snapshot(chapter)
    scene['description'] = 'Another correction'
    flags = media.changed_media(before, snapshot(chapter))
    assert flags == {'5': {'image': True, 'animation': True}}


def test_opted_out_animation_is_preserved(setup_media):
    chapter = setup_media
    chapter.get_image(5)['do_not_animate'] = '1'
    commit_change(chapter, 5, 'description', 'Still-only correction')
    media.rebuild_director_media(chapter)
    assert chapter.events == [('image', '5')]
    assert media.pending_summary(chapter) == {'images': 0, 'animations': 0}


def test_concurrent_edit_stops_rebuild_without_clearing_pending_work(setup_media):
    chapter = setup_media
    commit_change(chapter, 2, 'animation_prompt', 'Corrected reply')
    animate = chapter.textoviva.generate_missing_animations
    def concurrent_edit(**kwargs):
        animate(**kwargs)
        chapter.get_image(4)['description'] = 'New user edit'
    chapter.textoviva.generate_missing_animations = concurrent_edit
    with pytest.raises(ValueError, match='changed during rebuild'):
        media.rebuild_director_media(chapter)
    assert chapter.get_image(4)['description'] == 'New user edit'
    assert media.pending_summary(chapter)['images'] == 1


def test_rebuild_job_dispatches_shared_command_and_reports_completion(monkeypatch):
    import ast
    path = Path(__file__).parents[1] / 'src/websocket/server.py'
    tree = ast.parse(path.read_text())
    branch = next(node for node in ast.walk(tree) if isinstance(node, ast.If)
                  and ast.unparse(node.test) == "task.get('action') == 'chapter_director_rebuild'")
    function = ast.parse('def dispatch():\n    pass').body[0]
    function.body = [branch]
    operation = Mock(return_value={'images': ['2'], 'animations': ['2', '4']})
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director_media',
                        SimpleNamespace(rebuild_director_media=operation))
    progress = Mock()
    chapter = object()
    scope = dict(chapter=chapter, task={'action': 'chapter_director_rebuild'},
                 client=object(), job_id='test', report_progress=progress)
    exec(compile(ast.fix_missing_locations(ast.Module(body=[function], type_ignores=[])), str(path), 'exec'), scope)
    scope['dispatch']()
    assert operation.call_args.args == (chapter,)
    assert progress.call_args.args[2] == 100
    assert progress.call_args.args[-1] == 'complete'
    assert '1 images and 2 animations' in progress.call_args.args[-2]


def test_changed_shared_backdrop_is_rebuilt_before_its_consumers(setup_media, monkeypatch):
    chapter = setup_media
    scene = chapter.soup.new_tag('scene', index='0', description='Old setting', src='scene.png')
    chapter.get_image(5).insert_before(scene)
    before = snapshot(chapter)
    scene['description'] = 'Corrected setting'
    media.sync_report(chapter, dict(before=before, after=snapshot(chapter)))
    def generate(chapter, scene, description):
        chapter.events.append(('scene', scene['index']))
        scene['image_version'] = 'updated'
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.scenes', SimpleNamespace(generate_image=generate, ensure_scene_reference=lambda *args: None))
    media.rebuild_director_media(chapter)
    assert chapter.events == [('scene', '0'), ('image', '5'), ('animation', '5')]


def test_deleted_targets_are_reported_instead_of_silently_skipped(setup_media):
    chapter = setup_media
    commit_change(chapter, 5, 'description', 'Corrected shot')
    media.sync_saved_report(chapter)
    chapter.get_image(5).decompose()
    with pytest.raises(ValueError, match='no longer exist'):
        media.rebuild_director_media(chapter)
    assert chapter.events == []


def test_legacy_report_cannot_regenerate_a_protected_original_illustration(setup_media):
    chapter = setup_media
    chapter.get_image(5)['source_image'] = 'original-scan.png'
    commit_change(chapter, 5, 'description', 'Changed illustration metadata')
    media.rebuild_director_media(chapter)
    assert chapter.get_image(5)['src'] == '5.png'
    assert chapter.events == [('animation', '5')]
    assert media.pending_summary(chapter) == {'images': 0, 'animations': 0}


def test_style_preflight_checks_later_targets_before_any_generation(setup_media):
    chapter = setup_media
    commit_change(chapter, 2, 'animation_prompt', 'Corrected reply')
    media.sync_saved_report(chapter)
    commit_change(chapter, 5, 'description', 'Corrected independent shot')
    def style(image):
        if image['index'] == '5':
            raise ValueError('No registered style is available')
        return 'none'
    chapter.get_image_style = style
    with pytest.raises(ValueError, match='No registered style'):
        media.rebuild_director_media(chapter)
    assert chapter.events == []
    assert media.pending_summary(chapter)['images'] == 2


def test_untimed_endpoint_source_fails_before_spending_on_any_images(setup_media, monkeypatch):
    chapter = setup_media
    commit_change(chapter, 2, 'description', 'Corrected reply')
    monkeypatch.setattr(extensions, 'displayed_frames', lambda c, image: 0 if image['index'] == '1' else 48)
    with pytest.raises(ValueError, match='Image 1 has no timed frames.*Add Missing Audio'):
        media.rebuild_director_media(chapter)
    assert chapter.events == []
    assert media.pending_summary(chapter)['images'] > 0


def test_untimed_first_frame_source_does_not_require_animation(setup_media, monkeypatch):
    chapter = setup_media
    chapter.get_image(2)['extension_source_frame'] = 'first'
    commit_change(chapter, 2, 'description', 'Corrected reply')
    monkeypatch.setattr(extensions, 'displayed_frames', lambda c, image: 0 if image['index'] == '1' else 48)
    media.rebuild_director_media(chapter)
    assert ('image', '2') in chapter.events
    assert ('animation', '1') not in chapter.events


def test_missing_animation_output_stops_before_dependent_stills_and_keeps_checkpoint(setup_media, monkeypatch):
    chapter = setup_media
    commit_change(chapter, 2, 'animation_prompt', 'Corrected reply')
    import artifact_editor.images.animation_source as animation
    monkeypatch.setattr(animation, 'animation_filename', lambda image, directory: None if image['index'] == '2' else 'existing.mp4')
    with pytest.raises(ValueError, match='Animation for image 2 is not ready'):
        media.rebuild_director_media(chapter)
    assert chapter.events == [('animation', '2')]
    assert media.pending_summary(chapter)['animations'] > 0


def test_endpoint_animation_is_built_even_when_its_source_is_not_pending(setup_media, monkeypatch):
    chapter = setup_media
    commit_change(chapter, 2, 'description', 'Corrected reply')
    import artifact_editor.images.animation_source as animation
    monkeypatch.setattr(animation, 'animation_filename',
                        lambda image, directory: image.get('animated_src'))
    media.rebuild_director_media(chapter)
    assert chapter.events[:2] == [('animation', '1'), ('image', '2')]
    assert ('image', '1') not in chapter.events
    assert media.pending_summary(chapter) == {'images': 0, 'animations': 0}


def test_style_change_during_generation_does_not_clear_checkpoint(setup_media, monkeypatch):
    chapter = setup_media
    commit_change(chapter, 5, 'description', 'Corrected independent shot')
    selected = {'style': 'none'}
    chapter.get_image_style = lambda image: selected['style']
    jobs = sys.modules['artifact_editor.images.jobs']
    generate = jobs.generate_timeline_image
    def concurrent_style_change(*args, **kwargs):
        generate(*args, **kwargs)
        selected['style'] = 'ink'
    monkeypatch.setattr(jobs, 'generate_timeline_image', concurrent_style_change)
    with pytest.raises(ValueError, match='style changed during rebuild'):
        media.rebuild_director_media(chapter)
    assert media.pending_summary(chapter) == {'images': 1, 'animations': 1}
    monkeypatch.setattr(jobs, 'generate_timeline_image', generate)
    media.rebuild_director_media(chapter)
    assert media.pending_summary(chapter) == {'images': 0, 'animations': 0}


def test_wizard_approval_does_not_requeue_a_previously_rebuilt_review(setup_media):
    chapter = setup_media
    first = commit_change(chapter, 5, 'description', 'The prepared review direction')
    media.rebuild_director_media(chapter)
    assert media.pending_summary(chapter) == {'images': 0, 'animations': 0}
    before = snapshot(chapter)
    chapter.get_image(2)['animation_prompt'] = 'An approved wizard change'
    wizard = dict(review_id='wizard-proposal', before=before, after=snapshot(chapter))
    media.sync_report(chapter, wizard)
    # pending_summary also synchronizes the original review still on disk.
    # It must not resurrect its completed image 5 rebuild.
    assert media.pending_summary(chapter) == {'images': 1, 'animations': 2}
    state = media._read(media._path(chapter))
    assert '5' not in {key for key, flags in state['pending'].items() if flags.get('image') or flags.get('animation')}


def test_missing_media_targets_name_the_stale_ids_without_discarding_work(setup_media):
    chapter = setup_media
    pending = {'3': {'image': True, 'animation': True, 'revision': 'valid'},
               '17': {'image': True, 'animation': True, 'revision': 'old-17'},
               '8': {'image': True, 'animation': True, 'revision': 'old-8'}}
    media._write(media._path(chapter), {'pending': pending})
    with pytest.raises(ValueError, match=r'images 8, 17 are absent.*saved rebuild list'):
        media.rebuild_director_media(chapter)
    assert media._read(media._path(chapter))['pending'] == pending
    assert chapter.events == []


@pytest.mark.parametrize('action,label', [
    ('chapter_director_rebuild', 'Copy media rebuild traceback'),
    ('chapter_director', 'Copy Director review traceback'),
])
def test_director_media_failure_progress_has_copyable_escaped_traceback(monkeypatch, action, label):
    import ast
    from bs4 import BeautifulSoup
    path = Path(__file__).parents[1] / 'src/websocket/server.py'
    function = next(node for node in ast.parse(path.read_text()).body
                    if isinstance(node, ast.FunctionDef) and node.name == 'progress_html')
    monkeypatch.setitem(sys.modules, 'task_timing', SimpleNamespace(eta_label=lambda _: ''))
    scope = {'json': json, 're': __import__('re')}
    exec(compile(ast.fix_missing_locations(ast.Module(body=[function], type_ignores=[])), str(path), 'exec'), scope)
    trace = 'Traceback (most recent call last):\n  rebuild_director_media()\nValueError: Missing <image 17>'
    event = dict(job_id='rebuild-test', action=action, state='failed',
                 percent=100, message='Director media rebuild failed: targets no longer exist', debug_details=trace)
    html = scope['progress_html'](event)
    document = BeautifulSoup(html, 'html.parser')
    button = document.find('wa-copy-button')
    assert button['from'] == 'video-traceback-rebuild-test.textContent'
    assert button['copy-label'] == label
    assert document.find('pre', id='video-traceback-rebuild-test').get_text() == trace
    assert '<image 17>' not in html
    event['state'] = 'running'
    assert 'wa-copy-button' not in scope['progress_html'](event)


def test_director_page_media_error_has_copyable_escaped_traceback():
    from jinja2 import Environment, FileSystemLoader, select_autoescape
    from bs4 import BeautifulSoup
    templates = Path(__file__).parents[1] / 'src/artifact_editor/chapter/templates'
    env = Environment(loader=FileSystemLoader(templates), autoescape=select_autoescape())
    trace = 'Traceback:\nValueError: missing <image 17>'
    html = env.get_template('chapter_director_review.html').render(
        report=dict(status='blocked', passes=[], media_error='Stale image IDs', media_traceback=trace))
    document = BeautifulSoup(html, 'html.parser')
    assert document.find('wa-copy-button')['from'] == 'director-media-traceback.textContent'
    assert document.find('pre', id='director-media-traceback').get_text() == trace
    assert '<image 17>' not in html


@pytest.mark.parametrize('trace', ['Traceback:\nValueError: missing <beat>', None])
def test_director_review_error_copies_traceback_or_legacy_message(trace):
    from jinja2 import Environment, FileSystemLoader, select_autoescape
    templates = Path(__file__).parents[1] / 'src/artifact_editor/chapter/templates'
    env = Environment(loader=FileSystemLoader(templates), autoescape=select_autoescape())
    error = 'Image 41 does not cover <beat>'
    html = env.get_template('chapter_director_review.html').render(
        report=dict(status='blocked', passes=[], error=error, traceback=trace))
    document = BeautifulSoup(html, 'html.parser')
    assert document.find('wa-copy-button')['from'] == 'director-review-traceback.textContent'
    assert document.find('pre', id='director-review-traceback').get_text() == (trace or error)
    assert '<beat>' not in html


def test_rebuild_archives_removed_slots_only_after_current_timeline_review(setup_media):
    chapter = setup_media
    review = dict(review_id='current-review', before=snapshot(chapter), after=snapshot(chapter))
    media._write(media._path(chapter, 'director-review.json'), review)
    media._write(media._path(chapter), {'pending': {
        '999': {'image': True, 'animation': True, 'revision': 'obsolete'},
        '5': {'image': True, 'animation': True, 'revision': 'approved-current'},
    }})
    media.rebuild_director_media(chapter)
    assert chapter.events == [('image', '5'), ('animation', '5')]
    state = media._read(media._path(chapter))
    assert state['pending'] == {}
    assert state['retired_targets'][0]['image_index'] == '999'
    assert state['retired_targets'][0]['pending']['revision'] == 'obsolete'
    assert state['retired_targets'][0]['review_id'] == 'current-review'


def test_obsolete_target_referenced_by_live_shot_is_not_archived(setup_media):
    chapter = setup_media
    chapter.get_image(2)['extension_source_image'] = '999'
    review = dict(review_id='current-review', before=snapshot(chapter), after=snapshot(chapter))
    media._write(media._path(chapter, 'director-review.json'), review)
    state = {'pending': {'999': {'image': True, 'revision': 'needed'}}}
    assert media.reconcile_obsolete_targets(chapter, state) == []
    assert '999' in state['pending']


def test_preparation_preview_never_marks_media_for_rebuild(setup_media):
    chapter = setup_media
    before = snapshot(chapter)
    after = deepcopy(before)
    after['shots'][0]['metadata']['description'] = 'Unapproved direction'
    media.sync_report(chapter, dict(preparation_only=True, before=before, after=after))
    assert not media._path(chapter).exists()


def test_missing_images_rebuilds_changed_stills_and_retains_pending_animations(setup_media):
    chapter = setup_media
    commit_change(chapter, 5, 'prompt', 'Corrected still')
    chapter.textoviva.generate_missing_images = Mock()
    media.generate_missing_media(chapter, 'image')
    assert chapter.events == [('image', '5')]
    assert media.pending_summary(chapter) == {'images': 0, 'animations': 1}
    chapter.textoviva.generate_missing_images.assert_called_once()


def test_missing_animations_rebuilds_changed_still_prerequisites_and_clears_changes(setup_media):
    chapter = setup_media
    commit_change(chapter, 5, 'prompt', 'Corrected still')
    animate = chapter.textoviva.generate_missing_animations
    def missing_or_selected(**kwargs):
        if 'regenerate_image_index' in kwargs:
            return animate(**kwargs)
        assert kwargs['regenerate_insufficient'] is True
    chapter.textoviva.generate_missing_animations = Mock(side_effect=missing_or_selected)
    media.generate_missing_media(chapter, 'animation')
    assert chapter.events == [('image', '5'), ('animation', '5')]
    assert media.pending_summary(chapter) == {'images': 0, 'animations': 0}


def test_missing_images_does_not_consume_animation_only_changes(setup_media):
    chapter = setup_media
    commit_change(chapter, 5, 'animation_prompt', 'Corrected motion')
    chapter.textoviva.generate_missing_images = Mock()
    media.generate_missing_media(chapter, 'image')
    assert chapter.events == []
    assert media.pending_summary(chapter) == {'images': 0, 'animations': 1}


def test_lazy_shared_backdrop_is_prepared_before_extension_fingerprints(setup_media, monkeypatch):
    chapter = setup_media
    scene = chapter.soup.new_tag('scene', index='0', description='Shared room')
    chapter.get_image(1).insert_before(scene)
    commit_change(chapter, 1, 'description', 'Corrected shared composition')
    calls = []
    def ensure_scene(chapter, image):
        calls.append(str(image['index']))
        scene['src'] = 'scene_0.png'
        scene['image_version'] = 'generated-backdrop'
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.scenes',
                        SimpleNamespace(ensure_scene_reference=ensure_scene))
    from artifact_editor.images import jobs
    generate = jobs.generate_timeline_image
    def draw(chapter, index, force=True):
        # Match the real still job's lazy scene preparation. With preflight,
        # the backdrop already exists and no dependent fingerprint changes.
        if not scene.get('src'):
            ensure_scene(chapter, chapter.get_image(index))
        generate(chapter, index, force=force)
    monkeypatch.setattr(jobs, 'generate_timeline_image', draw)
    result = media.rebuild_director_media(chapter, media_kind='image')
    assert calls == ['1']
    assert result['images'] == ['1', '2', '3', '4']
    assert scene['image_version'] == 'generated-backdrop'
    assert media.pending_summary(chapter)['images'] == 0


def test_backdrop_preflight_does_not_generate_for_animation_only_work(setup_media, monkeypatch):
    chapter = setup_media
    scene = chapter.soup.new_tag('scene', index='0', description='Shared room')
    chapter.get_image(5).insert_before(scene)
    commit_change(chapter, 5, 'animation_prompt', 'Corrected motion only')
    prepare = Mock(side_effect=AssertionError('Animation-only work must not create new backdrops'))
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.scenes',
                        SimpleNamespace(ensure_scene_reference=prepare))
    media.rebuild_director_media(chapter, media_kind='animation')
    prepare.assert_not_called()
