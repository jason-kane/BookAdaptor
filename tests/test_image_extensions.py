"""Image continuations retain audio timing and transform the displayed endpoint."""
import ast
import json
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

from bs4 import BeautifulSoup
from flask import Flask, render_template
from PIL import Image
import pytest

@pytest.fixture(autouse=True)
def independent_of_plot_outline(monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "artifact_editor.chapter.plot_outline",
                        SimpleNamespace(ensure_plot_outline=lambda *args: [], shot_plot_context=lambda *args, **kwargs: ""))


from artifact_editor.images import extensions

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('extension_timeline', ROOT / 'src/artifact_editor/chapter/timeline.py')
timeline = importlib.util.module_from_spec(spec)
spec.loader.exec_module(timeline)
image_timings, delete_timeline_item, move_image = timeline.image_timings, timeline.delete_timeline_item, timeline.move_image


@pytest.fixture(autouse=True)
def timeline_module(monkeypatch):
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.timeline', timeline)


@pytest.fixture
def chapter():
    soup = BeautifulSoup('''<chapter><paragraph index="0"><image index="4" src="group.png"/>
        <phrase index="0" speaker="Alice" frames="10" duration="1" src="a.wav">Hello.</phrase>
        <phrase index="1" speaker="Bob" frames="20" duration="2" src="b.wav">Good morning.</phrase>
        </paragraph><paragraph index="1">
        <phrase index="2" speaker="Narrator" frames="30" duration="3" src="n.wav">They smile.</phrase>
        <image index="8"/><phrase index="3" frames="10" duration="1">The end.</phrase>
        </paragraph></chapter>''', 'xml')
    return SimpleNamespace(get_xml=lambda: soup, save_timeline=Mock(), get_image=lambda index: soup.find('image', index=str(index)))


@pytest.mark.parametrize('legacy', [False, True])
def test_long_endpoint_chain_validates_ancestors_once_and_observes_edits(tmp_path, monkeypatch, legacy):
    from artifact_editor.images import animation_source

    soup = BeautifulSoup('<chapter><paragraph index="0"/></chapter>', 'xml')
    chain = []
    for index in range(12):
        image = soup.new_tag('image', index=str(index), src=f'{index}.png',
                             image_generation_id=f'original-{index}')
        if index:
            image['sequence_parent'] = '0'
            image['extension_source_image'] = str(index - 1)
            image['extension_source_frame'] = 'displayed_end'
        soup.paragraph.append(image)
        chain.append(image)
    video = tmp_path / 'clip.mp4'
    video.write_bytes(b'animation')
    chapter = SimpleNamespace(get_xml=lambda: soup, get_paragraph_dir=lambda _: '',
                              get_image=lambda index: chain[int(index)])
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path)))
    monkeypatch.setattr(animation_source, 'animation_filename', lambda *_: video.name)
    monkeypatch.setattr(extensions, 'displayed_frames', lambda *_: 10)
    # Construct valid saved signatures without exercising validation during setup.
    with monkeypatch.context() as setup:
        setup.setattr(extensions, 'is_stale', lambda *_: False)
        signature = extensions.legacy_source_signature if legacy else extensions.source_signature
        for image in chain[1:]:
            image['extension_source_signature'] = signature(chapter, image)
    selected = Mock(wraps=extensions.selected_segment)
    monkeypatch.setattr(extensions, 'selected_segment', selected)
    assert not extensions.is_stale(chapter, chain[-1])
    assert selected.call_count < 6 * len(chain), 'Ancestor validation grows exponentially'
    chain[0]['image_generation_id'] = 'changed'
    assert extensions.is_stale(chapter, chain[-1])
    chain[0]['image_generation_id'] = 'original-0'
    assert not extensions.is_stale(chapter, chain[-1])


def test_extensions_chain_under_one_parent_without_changing_audio(chapter):
    original_phrases = [str(tag) for tag in chapter.get_xml().find_all('phrase')]
    first = extensions.add_extension(chapter, 0, 'Show Bob listening.')
    second = extensions.add_extension(chapter, 1, 'Widen to show both characters.')
    assert first['sequence_parent'] == second['sequence_parent'] == '4'
    assert extensions.previous_segment(second) is first
    assert extensions.previous_segment(first) is chapter.get_image(4)
    assert 'src' not in first.attrs and 'animated_src' not in first.attrs
    assert first['extension_seed'] != second['extension_seed']
    assert chapter.get_image(4).get('sequence_seed')
    assert [str(tag) for tag in chapter.get_xml().find_all('phrase')] == original_phrases
    times = image_timings(chapter.get_xml())
    assert [times[index]['frames'] for index in ('4', first['index'], second['index'])] == [10, 20, 30]
    assert times['8']['frame_start'] == 60
    outline = extensions.sequence_outline(chapter, second)
    assert [part['phrases'] for part in outline] == [['0'], ['1'], ['2']]
    assert chapter.save_timeline.call_count == 2


@pytest.mark.parametrize('phrase_index, prompt', [(3, 'Cut'), (99, 'Cut')])
def test_invalid_extension_does_not_save(chapter, phrase_index, prompt):
    before = str(chapter.get_xml())
    with pytest.raises(ValueError):
        extensions.add_extension(chapter, phrase_index, prompt)
    assert str(chapter.get_xml()) == before
    chapter.save_timeline.assert_not_called()


def test_extend_at_existing_image_boundary_adopts_slot_and_preserves_assets(chapter):
    soup = chapter.get_xml()
    following = chapter.get_image(8)
    following['src'] = 'old-base.png'
    following['animated_src'] = 'old-animation.mp4'
    following['scene_characters'] = 'Mombi'
    phrases = [str(tag) for tag in soup.find_all('phrase')]
    image_count = len(soup.find_all('image'))
    image = extensions.add_extension(chapter, 2, 'the focus moves to face of the old woman as she begins speaking')
    assert image is following
    assert image['index'] == '8' and image['sequence_parent'] == '4'
    assert image['src'] == 'old-base.png' and image['animated_src'] == 'old-animation.mp4'
    assert image['scene_characters'] == 'Mombi'
    assert image['workflow_image_template'] == 'extend'
    assert len(soup.find_all('image')) == image_count
    assert [str(tag) for tag in soup.find_all('phrase')] == phrases
    assert extensions.previous_segment(image) is chapter.get_image(4)
    seed = image['extension_seed']
    assert extensions.add_extension(chapter, 2, 'A closer view.') is image
    assert image['extension_seed'] == seed
    assert image['extension_prompt'] == 'A closer view.'
    assert len(soup.find_all('image')) == image_count


def test_adopting_an_existing_sequence_reparents_its_extensions(chapter):
    soup = chapter.get_xml()
    last_phrase = soup.find('phrase', index='3')
    new_phrase = soup.new_tag('phrase', index='4', frames='10', duration='1')
    new_phrase.string = 'More dialogue.'
    last_phrase.insert_after(new_phrase)
    child = extensions.add_extension(chapter, 3, 'Show a reaction.')
    assert child['sequence_parent'] == '8'
    adopted = extensions.add_extension(chapter, 2, 'Focus on Mombi.')
    assert adopted['index'] == '8' and child['sequence_parent'] == '4'
    assert extensions.previous_segment(child) is adopted


def test_existing_empty_image_slot_cannot_be_adopted(chapter):
    chapter.get_xml().find('phrase', index='3').decompose()
    before = str(chapter.get_xml())
    with pytest.raises(ValueError, match='following image needs a phrase'):
        extensions.add_extension(chapter, 2, 'A closer view.')
    assert str(chapter.get_xml()) == before


def test_extension_does_not_cross_a_scene_boundary(chapter):
    soup = chapter.get_xml()
    soup.find('phrase', index='0').insert_before(soup.new_tag('scene', index='0'))
    with pytest.raises(ValueError, match='in this scene'):
        extensions.add_extension(chapter, 0, 'Cut to Bob.')


def test_sequence_dependencies_cannot_be_deleted_or_moved(chapter):
    extension = extensions.add_extension(chapter, 0, 'Cut to Bob.')
    soup = chapter.get_xml()
    chapter.get_image(4).insert_before(soup.new_tag('image', index='99'))
    with pytest.raises(ValueError, match='following extensions'):
        delete_timeline_item(chapter, 'image', 4)
    with pytest.raises(ValueError, match='Moving'):
        move_image(chapter, 4, 'phrase', 2, 'after')
    delete_timeline_item(chapter, 'image', extension['index'])
    assert chapter.get_image(4)['frames'] == '60'


def test_animation_prompt_uses_only_dialogue_in_its_segment(chapter):
    extension = extensions.add_extension(chapter, 0, 'Show the listener.')
    first = extensions.segment_animation_prompt(chapter.get_image(4), 'Alice speaks.')
    later = extensions.segment_animation_prompt(extension, 'Bob responds.')
    assert 'Hello.' in first and 'Good morning.' not in first
    assert 'Good morning.' in later and 'Hello.' not in later
    assert 'They smile.' not in later
    assert 'Keep listeners silent' in later
    assert extensions.segment_animation_prompt(chapter.get_image(8), 'Unchanged') == 'Unchanged'


def test_injection_edit_takes_priority_over_reference_pose(chapter, monkeypatch):
    prompt = 'the witch has her head turned and is looking at the feet of the pumpkinhead man'
    image = extensions.add_extension(chapter, 0, prompt)
    monkeypatch.setattr(extensions, 'final_frame', lambda *_: Path('/tmp/source.png'))
    inputs = extensions.workflow_inputs(chapter, image)
    assert 'Requested change: ' + prompt in inputs['PROMPT']
    assert 'takes priority over the existing poses, gaze directions' in inputs['PROMPT']
    assert inputs['IMAGE_1'] == '/tmp/source.png'
    assert inputs['SEED'] == int(image['extension_seed'])


def test_endpoint_frame_comes_from_the_cut_not_the_padded_video_end(tmp_path, chapter, monkeypatch):
    if not shutil.which('ffmpeg'):
        pytest.skip('ffmpeg is required for video endpoint verification')
    video = tmp_path / 'padded.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=red:s=32x32:r=10:d=1',
                    '-f', 'lavfi', '-i', 'color=blue:s=32x32:r=10:d=1',
                    '-filter_complex', '[0:v][1:v]concat=n=2:v=1:a=0[v]', '-map', '[v]',
                    '-c:v', 'libx264', '-threads', '1', '-y', str(video)], check=True, capture_output=True)
    extension = extensions.add_extension(chapter, 0, 'Show Bob.')
    previous = chapter.get_image(4)
    previous['frames'] = '999'  # The current phrase range wins over stale image metadata.
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(FPS=10))
    monkeypatch.setattr(extensions, 'source_video', lambda *_: (previous, video))
    result = extensions.final_frame(chapter, extension)
    with Image.open(result) as still:
        red, green, blue = still.convert('RGB').getpixel((16, 16))
    assert red > 200 and blue < 30
    assert extensions.final_frame(chapter, extension) == result
    previous['frames'] = '50'
    chapter.get_xml().find('phrase', index='0')['frames'] = '50'
    with pytest.raises(ValueError, match='too short'):
        extensions.final_frame(chapter, extension)


def test_first_frame_uses_previous_base_image_without_requiring_animation(chapter, tmp_path, monkeypatch):
    image = extensions.add_extension(chapter, 0, 'Look down.')
    base = tmp_path / 'base.png'
    base.write_bytes(b'base image')
    chapter.get_image_filename = lambda previous: str(base)
    monkeypatch.setattr(extensions, 'source_video', Mock(side_effect=AssertionError('First mode needs no animation')))
    image['extension_source_frame'] = 'first'
    assert extensions.source_frame(chapter, image) == base
    inputs = extensions.workflow_inputs(chapter, image)
    assert inputs['IMAGE_1'] == str(base)
    assert 'first frame (base image)' in inputs['PROMPT']
    image['src'] = 'output.png'
    image['extension_source_signature'] = extensions.source_signature(chapter, image)
    assert not extensions.is_stale(chapter, image)
    base.write_bytes(b'changed base image')
    assert extensions.is_stale(chapter, image)


def test_selected_frame_mode_is_validated_and_preview_override_is_not_saved(chapter, tmp_path):
    image = extensions.add_extension(chapter, 0, 'Look down.')
    base = tmp_path / 'base.png'
    base.touch()
    chapter.get_image_filename = lambda _: str(base)
    assert extensions.source_mode(image) == 'displayed_end'
    assert extensions.source_frame(chapter, image, 'first') == base
    assert 'extension_source_frame' not in image.attrs
    with pytest.raises(ValueError, match='first frame or final displayed'):
        extensions.source_mode(image, 'last_encoded_frame')


def test_any_earlier_base_frame_in_sequence_can_be_used(chapter, tmp_path):
    first = extensions.add_extension(chapter, 0, 'First edit')
    second = extensions.add_extension(chapter, 1, 'Second edit')
    chapter.get_paragraph_dir = lambda index: str(tmp_path)
    root_base, first_base = tmp_path / 'root.png', tmp_path / 'first.png'
    root_base.touch()
    first_base.touch()
    chapter.get_image_filename = lambda image: str(root_base if image['index'] == '4' else first_base)
    second['extension_source_image'] = '4'
    second['extension_source_frame'] = 'first'
    # The immediately preceding extension has no output or animation. An older
    # selected source must still work without depending on that unfinished edit.
    assert not first.get('src')
    assert extensions.source_frame(chapter, second) == root_base
    assert extensions.selected_segment(chapter, second) is chapter.get_image(4)
    assert extensions.source_frame(chapter, second, 'first', first['index']) == first_base
    assert second['extension_source_image'] == '4'
    first['src'] = 'first.png'
    assert extensions.is_stale(chapter, first)
    assert extensions.source_frame(chapter, second, 'first', first['index']) == first_base


def test_source_grid_lists_both_frame_types_for_each_prior_segment(chapter, monkeypatch):
    first = extensions.add_extension(chapter, 0, 'First edit')
    second = extensions.add_extension(chapter, 1, 'Second edit')
    second['extension_source_image'], second['extension_source_frame'] = '4', 'first'
    def asset(chapter, image, mode, index):
        if index == first['index'] and mode == 'displayed_end':
            raise ValueError('Animate the segment first.')
        return chapter.get_image(index), Path('/available.png')
    monkeypatch.setattr(extensions, 'source_asset', asset)
    choices = extensions.source_choices(chapter, second)
    assert [(choice['index'], choice['mode']) for choice in choices] == [
        ('4', 'first'), ('4', 'displayed_end'), (first['index'], 'first'), (first['index'], 'displayed_end')]
    assert choices[0]['selected'] and not any(choice['selected'] for choice in choices[1:])
    assert not choices[-1]['available'] and choices[-1]['error']


def test_current_future_and_unrelated_sources_are_rejected(chapter):
    first = extensions.add_extension(chapter, 0, 'First edit')
    second = extensions.add_extension(chapter, 1, 'Second edit')
    for invalid in (second['index'], '8', '999'):
        with pytest.raises(ValueError, match='earlier image in this same sequence'):
            extensions.selected_segment(chapter, second, invalid)
    # Index 8 is numerically lower than the injections, but later in the text.
    chapter.get_image(8)['sequence_parent'] = '4'
    with pytest.raises(ValueError, match='earlier image in this same sequence'):
        extensions.selected_segment(chapter, first, '8')


def test_extension_template_uses_reference_frame_and_transform_without_prompt_rewriting():
    template = json.loads((ROOT / 'templates/ui.ref2i.extend_Extend Image.json').read_text())
    nodes = {node['id']: node for node in template['nodes']}
    links = {link[0]: link for link in template['links']}
    encoder = next(node for node in nodes.values() if node['type'] == 'TextEncodeQwenImage21')
    for name, expected in [('prompt', 'PROMPT'), ('images.image_1', 'IMAGE_1'), ('images.image_2', 'IMAGE_2')]:
        port = next(port for port in encoder['inputs'] if port['name'] == name)
        assert nodes[links[port['link']][1]]['title'] == expected
    assert not any(node['type'] == 'TextGenerate' for node in nodes.values())
    sampler = next(node for node in nodes.values() if node['type'] == 'KSampler')
    latent_port = next(port for port in sampler['inputs'] if port['name'] == 'latent_image')
    latent_link = links[latent_port['link']]
    assert latent_link[1:3] == [encoder['id'], 2]
    for identity, origin, slot, target, socket, _ in template['links']:
        assert identity in nodes[origin]['outputs'][slot]['links']
        assert nodes[target]['inputs'][socket]['link'] == identity


@pytest.mark.parametrize('count', [1, 4, 5, 6])
def test_extension_controls_render_with_phrase_ownership(chapter, count):
    extension = extensions.add_extension(chapter, 0, 'Cut to Bob.')
    soup = chapter.get_xml()
    for i in range(1, count):
        soup.find('image', index='8').insert_before(soup.new_tag('image', index=str(10 + i), sequence_parent='4'))
    app = Flask(__name__, template_folder=str(ROOT / 'src/artifact_editor/chapter/templates'))
    app.jinja_env.globals.update(url_for=lambda *args, **kwargs: '/action', websocket_url=lambda: '/ws')
    chapter.kwargs = {}
    with app.app_context():
        rendered = render_template('chapter_timeline_image_editor.html', chapter=chapter,
            image=extension, sequence_segments=extensions.sequence_outline(chapter, extension),
            preferred_extensions=5, thumbnails=[], preview_version='1', timing=None)
    soup = BeautifulSoup(rendered, 'html.parser')
    assert ('Consider a new base' in soup.text) == (count >= 5)
    assert soup.find('wa-textarea', attrs={'name': 'extension_prompt'})['value'] == 'Cut to Bob.'
    assert 'Phrases 0–0' in soup.text and 'Phrases 1–2' in soup.text
    assert 'Generate extension image' in soup.text
    assert 'Choose Workflow' not in soup.text


def load_function(relative, name, namespace):
    path = ROOT / relative
    function = next(node for node in ast.walk(ast.parse(path.read_text()))
                    if isinstance(node, ast.FunctionDef) and node.name == name)
    function.decorator_list = []
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(path), 'exec'), namespace)
    return namespace[name]


@pytest.mark.parametrize('frame', ['first', 'displayed_end'])
def test_submission_routes_to_existing_worker_action_without_generating(chapter, monkeypatch, tmp_path, frame):
    import flask

    extensions.add_extension(chapter, 0, 'First edit')
    image = extensions.add_extension(chapter, 1, 'Cut to Bob.')
    chapter.save_image = Mock()
    chapter.author = SimpleNamespace(name='Author')
    chapter.title, chapter.number, chapter.language = 'Book', 1, 'english'
    base = tmp_path / 'base.png'
    base.touch()
    chapter.get_image_filename = lambda _: str(base)
    ensure = Mock()
    client = object()
    monkeypatch.setattr(extensions, 'source_video', Mock(return_value=(chapter.get_image(4), Path('video.mp4'))))
    monkeypatch.setitem(sys.modules, 'worker_startup', SimpleNamespace(ensure_worker_services=ensure))
    monkeypatch.setitem(sys.modules, 'redis', SimpleNamespace(Redis=lambda **kwargs: client))
    enqueue = Mock()
    route = load_function('src/artifact_editor/chapter/views.py', 'update_timeline_extension', dict(
        g=SimpleNamespace(chapter=chapter), request=flask.request, os=os,
        enqueue_task=enqueue, PRIORITY_QUEUE='priority'))
    app = Flask(__name__)
    with app.test_request_context(method='POST', data={
        'action': 'generate', 'extension_prompt': 'Cut to Bob.', 'extension_seed': '1234',
        'extension_source_frame': frame,
        'extension_source_image': '4',
    }):
        response = route(int(image['index']))
    task = enqueue.call_args.args[2]
    assert task['action'] == 'timeline_image' and task['provider'] == 'comfyui'
    assert task['image_index'] == int(image['index'])
    assert task['job_id'] in response and 'Extension image queued' in response
    assert image['extension_seed'] == '1234'
    assert image['extension_source_frame'] == frame
    assert image['extension_source_image'] == '4'
    ensure.assert_called_once()
    generate = Mock()
    monkeypatch.setitem(sys.modules, 'artifact_editor.images.jobs', SimpleNamespace(generate_timeline_image=generate))
    path = ROOT / 'src/websocket/server.py'
    branch = next(node for node in ast.walk(ast.parse(path.read_text()))
                  if isinstance(node, ast.If) and ast.unparse(node.test) == "task.get('action') == 'timeline_image'")
    function = ast.FunctionDef(name='dispatch', args=ast.arguments(posonlyargs=[], args=[], kwonlyargs=[],
        kw_defaults=[], defaults=[]), body=[branch], decorator_list=[])
    module = ast.fix_missing_locations(ast.Module(body=[function], type_ignores=[]))
    progress = Mock()
    scope = dict(task=task, chapter=chapter, client=client, job_id=task['job_id'], report_progress=progress)
    exec(compile(module, str(path), 'exec'), scope)
    scope['dispatch']()
    generate.assert_called_once_with(chapter, int(image['index']), force=True)
    progress.assert_called_once_with(client, task['job_id'], 100, 'Image generation complete', 'complete')


def test_changed_predecessor_marks_extension_stale(chapter, tmp_path, monkeypatch):
    image = extensions.add_extension(chapter, 0, 'Cut to Bob.')
    previous = chapter.get_image(4)
    video = tmp_path / 'animation.mp4'
    video.write_bytes(b'original animation')
    monkeypatch.setattr(extensions, 'source_video', lambda *_: (previous, video))
    image['src'] = 'extension.png'
    image['extension_source_signature'] = extensions.source_signature(chapter, image)
    assert not extensions.is_stale(chapter, image)
    previous['frames'] = '11'
    chapter.get_xml().find('phrase', index='0')['frames'] = '11'
    assert extensions.is_stale(chapter, image)
    image['extension_source_signature'] = extensions.source_signature(chapter, image)
    video.write_bytes(b'new rendered animation')
    assert extensions.is_stale(chapter, image)


@pytest.mark.parametrize('prompt_override', [None, 'Exactly two physical characters.', 'repair'])
def test_application_builds_extension_workflow_with_frame_and_group_references(chapter, tmp_path, monkeypatch, prompt_override):
    image = extensions.add_extension(chapter, 0, 'Cut to Bob.')
    frame, group = tmp_path / 'last.png', tmp_path / 'group.png'
    frame.write_bytes(b'final frame')
    group.write_bytes(b'group reference')
    monkeypatch.setattr(extensions, 'workflow_inputs', lambda *_: {'IMAGE_1': str(frame), 'PROMPT': 'Cut to Bob.', 'SEED': 456})
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.scenes', SimpleNamespace(active_scene=lambda _: None))
    # The scene helper import is needed even though extensions supply their own references.
    sys.modules['artifact_editor.chapter.scenes'].scene_image_path = Mock()
    monkeypatch.setitem(sys.modules, 'artifact_editor.loras', SimpleNamespace(image_selection=Mock(), apply_to_workflow=Mock()))
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters.characters', SimpleNamespace(get_book_catalog=lambda _: {}))
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters.narrator', SimpleNamespace(narrator_is_character=lambda _: False))
    chapter.nice, chapter.chapterdir = 'test', 'chapter'
    chapter.get_image_frames = lambda image: int(image.get('frames', 0))
    chapter.get_image_filename = lambda image: str(group) if image.get('index') == '4' else None
    dirs = dict(INPUT_DIR=str(tmp_path), WORKFLOWS_DIR=str(tmp_path), OUTPUT_DIR=str(tmp_path))
    build = load_function('src/artifact_editor/chapter/chapter.py', 'get_workflow_by_filename', dict(
        json=json, os=os, shutil=shutil, Path=Path, Tag=object, as_int=int, log=Mock(),
        const=SimpleNamespace(FPS=10, IMG_TARGET_WIDTH=1280, IMG_TARGET_HEIGHT=720,
            LIBRARY_DIR=str(tmp_path), COMFY_DIRS={'artifactserver': dirs, 'comfyui': dirs})))
    environment = {'PROMPT': prompt_override} if prompt_override else None
    if prompt_override == 'repair':
        environment['CAST_REPAIR_IMAGE'] = str(frame)
    result = build(chapter, image, str(ROOT / 'templates/ui.ref2i.extend_Extend Image.json'), force_name='result.json',
                   template_environment=environment)
    workflow = json.loads((tmp_path / result).read_text())
    nodes = {node.get('title'): node for node in workflow['nodes']}
    assert nodes['PROMPT']['widgets_values'][0].startswith(prompt_override or 'Cut to Bob.')
    if prompt_override == 'repair':
        assert 'IMAGE_2' not in nodes
        assert len(json.loads(nodes['REFERENCE_IMAGES']['widgets_values'][0])) == 1
    else:
        assert '<image2> is an identity and setting reference only.' in nodes['PROMPT']['widgets_values'][0]
    for slot in (('IMAGE_1',) if prompt_override == 'repair' else ('IMAGE_1', 'IMAGE_2')):
        assert (tmp_path / nodes[slot]['widgets_values'][0]).is_file()
    sampler = next(node for node in workflow['nodes'] if node['type'] == 'KSampler')
    assert sampler['widgets_values_named']['seed'] == 456


def test_add_validation_error_is_visible_without_replacing_the_timeline(chapter):
    import flask
    import html

    route = load_function('src/artifact_editor/chapter/views.py', 'extend_timeline_image', dict(
        g=SimpleNamespace(chapter=chapter), request=flask.request, flask=flask, html=html))
    with Flask(__name__).test_request_context(method='POST', data={'extension_prompt': 'Cut'}):
        response = route(999)
    assert response.status_code == 200
    assert response.headers['HX-Retarget'] == '#extend-status-999'
    assert response.headers['HX-Reswap'] == 'innerHTML'
    assert 'role="alert"' in response.get_data(as_text=True)
    chapter.save_timeline.assert_not_called()


@pytest.mark.parametrize('mode', ['first', 'displayed_end'])
def test_empty_transformation_selects_an_exact_copy_of_chosen_frame(chapter, tmp_path, monkeypatch, mode):
    image = extensions.add_extension(chapter, 0, '   ')
    assert image['extension_prompt'] == ''
    image['extension_source_frame'] = mode
    first, end = tmp_path / 'first.png', tmp_path / 'end.png'
    Image.new('RGB', (8, 8), 'red').save(first)
    Image.new('RGB', (8, 8), 'blue').save(end)
    video = tmp_path / 'video.mp4'
    video.touch()
    previous = chapter.get_image(4)
    chapter.get_image_filename = lambda _: str(first)
    chapter.get_paragraph_dir = lambda _: 'output'
    chapter.save_image = Mock()
    image['animated_src'] = 'old.mp4'
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path), FPS=10))
    monkeypatch.setattr(extensions, 'source_video', lambda *_: (previous, video))
    monkeypatch.setattr(extensions, 'final_frame', lambda *_: end)
    notify = Mock()
    monkeypatch.setitem(sys.modules, 'artifact_editor.images.completions', SimpleNamespace(publish_image_completion=notify))
    result = extensions.use_source_frame(chapter, image)
    assert result.read_bytes() == (first if mode == 'first' else end).read_bytes()
    assert result != first and result != end
    assert image['src'] == result.name
    assert image.get('image_generation_id')
    assert not image.get('animated_src')
    assert not extensions.is_stale(chapter, image)
    chapter.save_image.assert_called_once_with(image)
    notify.assert_called_once_with(chapter, image)


def test_empty_transformation_worker_never_builds_or_runs_a_workflow(chapter, monkeypatch):
    image = extensions.add_extension(chapter, 0, '')
    copy = Mock()
    monkeypatch.setattr(extensions, 'use_source_frame', copy)
    monkeypatch.setitem(sys.modules, 'artifact_editor.images.selector.htmx', SimpleNamespace(gather_candidate_images=Mock()))
    inference = Mock(side_effect=AssertionError('No model inference for an empty transformation'))
    generate = load_function('src/artifact_editor/images/jobs.py', 'generate_timeline_image', dict(
        os=os, comfy=SimpleNamespace(run_workflow_fn=inference)))
    generate(chapter, int(image['index']))
    copy.assert_called_once_with(chapter, image)
    inference.assert_not_called()


def test_empty_transformation_route_skips_service_startup_and_gpu_queue(chapter, monkeypatch):
    import flask

    image = extensions.add_extension(chapter, 0, 'Old prompt')
    chapter.save_image = Mock()
    monkeypatch.setattr(extensions, 'source_asset', Mock())
    copy = Mock()
    monkeypatch.setattr(extensions, 'use_source_frame', copy)
    startup = Mock(side_effect=AssertionError('No GPU service startup'))
    monkeypatch.setitem(sys.modules, 'worker_startup', SimpleNamespace(ensure_worker_services=startup))
    render = Mock(return_value='<div>Refreshed image editor</div>')
    enqueue = Mock(side_effect=AssertionError('No generation queue'))
    route = load_function('src/artifact_editor/chapter/views.py', 'update_timeline_extension', dict(
        g=SimpleNamespace(chapter=chapter), request=flask.request, flask=flask,
        timeline_image_editor=render, enqueue_task=enqueue))
    with Flask(__name__).test_request_context(method='POST', data={
        'action': 'generate', 'extension_prompt': '   ', 'extension_source_frame': 'first',
    }):
        response = route(int(image['index']))
    assert response.status_code == 200
    assert response.headers['HX-Retarget'] == f'#timeline-image-editor-{image["index"]}'
    assert image['extension_prompt'] == ''
    assert image['extension_source_frame'] == 'first'
    copy.assert_called_once_with(chapter, image)
    startup.assert_not_called()
    enqueue.assert_not_called()


@pytest.fixture
def replay_sequence(chapter, tmp_path, monkeypatch):
    """Use real dependency signatures, with small deterministic media producers."""
    from artifact_editor.images import animation_source
    first = extensions.add_extension(chapter, 0, 'Focus on Bob.')
    second = extensions.add_extension(chapter, 1, 'Show both listeners.')
    root = chapter.get_image(4)
    root['image_generation_id'] = 'new-base'
    chapter.load_xml = Mock()
    chapter.get_paragraph_dir = lambda _: 'media'
    chapter.get_image_filename = lambda image: str(tmp_path / 'media' / image['src']) if image.get('src') else None
    directory = tmp_path / 'media'
    directory.mkdir()
    Image.new('RGB', (8, 8), (40, 0, 0)).save(directory / root['src'])
    for image in (first, second):
        image['src'] = f'old-{image["index"]}.png'
        Image.new('RGB', (8, 8), (0, 0, 0)).save(directory / image['src'])
        image['extension_source_signature'] = 'previous-base'
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path), FPS=10))
    ready, events = set(), []
    def video_name(image, _):
        return f'{image["index"]}.mp4' if image['index'] in ready else None
    monkeypatch.setattr(animation_source, 'animation_filename', video_name)
    monkeypatch.setattr(animation_source, 'animation_frame_count', lambda image, *_:
                        extensions.displayed_frames(chapter, image) if image['index'] in ready else 0)
    def endpoint(chapter, image, source_index=None):
        source = extensions.selected_segment(chapter, image, source_index)
        assert source['index'] in ready, 'The new animation must exist before the next transformation'
        return directory / f'final-{source["index"]}.png'
    monkeypatch.setattr(extensions, 'final_frame', endpoint)
    def animate(**kwargs):
        index = str(kwargs['regenerate_image_index'])
        events.append(('animate', index))
        image = chapter.get_image(int(index))
        with Image.open(chapter.get_image_filename(image)) as source:
            value = source.getpixel((0, 0))[0]
        Image.new('RGB', (8, 8), (value + 1, 0, 0)).save(directory / f'final-{index}.png')
        (directory / f'{index}.mp4').write_bytes(str(len(events)).encode())
        ready.add(index)
        kwargs['progress'](100, 'Animation complete')
    chapter.textoviva = SimpleNamespace(generate_missing_animations=Mock(side_effect=animate))
    def generate(chapter, index, force=True):
        image = chapter.get_image(index)
        inputs = extensions.workflow_inputs(chapter, image)
        with Image.open(inputs['IMAGE_1']) as source:
            value = source.getpixel((0, 0))[0]
        events.append(('image', str(index), value, image['extension_prompt'], inputs['SEED']))
        image['extension_source_signature'] = extensions.source_signature(chapter, image)
        image['src'] = f'new-{index}.png'
        image['image_generation_id'] = f'new-{len(events)}'
        Image.new('RGB', (8, 8), (value + 10, 0, 0)).save(directory / image['src'])
        ready.discard(str(index))
    monkeypatch.setitem(sys.modules, 'artifact_editor.images.jobs', SimpleNamespace(generate_timeline_image=generate))
    return SimpleNamespace(chapter=chapter, root=root, first=first, second=second,
                           events=events, ready=ready, animate=animate)


def test_redraw_rebuilds_each_animation_before_transforming_the_next_extension(replay_sequence):
    case = replay_sequence
    saved = [(image['extension_prompt'], image['extension_seed']) for image in (case.first, case.second)]
    phrases = [str(p) for p in case.chapter.get_xml().find_all('phrase')]
    assert extensions.sequence_needs_redraw(case.chapter, case.root)
    progress = Mock()
    result = extensions.redraw_extensions(case.chapter, 4, progress)
    assert [(event[0], event[1]) for event in case.events] == [
        ('animate', '4'), ('image', case.first['index']), ('animate', case.first['index']),
        ('image', case.second['index']), ('animate', case.second['index'])]
    generated = [event for event in case.events if event[0] == 'image']
    assert [event[2] for event in generated] == [41, 52]  # New animation endpoints, not old stills.
    assert [(event[3], str(event[4])) for event in generated] == saved
    assert len(result['images']) == 2 and len(result['animations']) == 3
    assert progress.call_args.args[0] == 100
    assert not extensions.sequence_needs_redraw(case.chapter, case.root)
    assert [str(p) for p in case.chapter.get_xml().find_all('phrase')] == phrases
    case.events.clear()
    assert extensions.redraw_extensions(case.chapter, 4) == {'images': [], 'animations': []}
    assert not case.events


@pytest.mark.parametrize('external_edit', [False, True])
def test_redraw_accepts_only_the_generated_retry_seed(replay_sequence, monkeypatch, external_edit):
    case = replay_sequence
    jobs = sys.modules['artifact_editor.images.jobs']
    generate = jobs.generate_timeline_image

    def retry(chapter, index, force):
        image = chapter.get_image(index)
        seed = str(int(image['extension_seed']) + 1)
        image['extension_seed'] = seed
        generate(chapter, index, force)
        if external_edit:
            image['extension_seed'] = str(int(seed) + 1)
        return seed

    monkeypatch.setattr(jobs, 'generate_timeline_image', retry)
    if external_edit:
        with pytest.raises(ValueError, match='branch changed'):
            extensions.redraw_extensions(case.chapter, 4)
    else:
        result = extensions.redraw_extensions(case.chapter, 4)
        assert result['images'] == [case.first['index'], case.second['index']]
        assert not extensions.sequence_needs_redraw(case.chapter, case.root)


def test_redraw_honors_selected_older_base_frame(replay_sequence):
    case = replay_sequence
    case.second['extension_source_image'] = '4'
    case.second['extension_source_frame'] = 'first'
    extensions.redraw_extensions(case.chapter, 4)
    generated = [event for event in case.events if event[0] == 'image']
    assert [event[2] for event in generated] == [41, 40]
    assert case.second['extension_source_image'] == '4'
    assert case.second['extension_source_frame'] == 'first'


def test_redraw_keeps_static_segments_static(replay_sequence):
    case = replay_sequence
    for image in (case.root, case.first, case.second):
        image['do_not_animate'] = '1'
    for image in (case.first, case.second):
        image['extension_source_frame'] = 'first'
    result = extensions.redraw_extensions(case.chapter, 4)
    assert result['animations'] == []
    assert len(result['images']) == 2
    assert not extensions.sequence_needs_redraw(case.chapter, case.root)


def test_redraw_empty_transformation_copies_the_new_animation_endpoint(replay_sequence, monkeypatch):
    case = replay_sequence
    case.first['extension_prompt'] = ''
    case.chapter.save_image = Mock()
    monkeypatch.setitem(sys.modules, 'artifact_editor.images.completions',
                        SimpleNamespace(publish_image_completion=Mock()))
    original = sys.modules['artifact_editor.images.jobs'].generate_timeline_image
    def generate(chapter, index, force=True):
        image = chapter.get_image(index)
        if not image.get('extension_prompt'):
            extensions.use_source_frame(chapter, image)
        else:
            original(chapter, index, force)
    monkeypatch.setitem(sys.modules, 'artifact_editor.images.jobs',
                        SimpleNamespace(generate_timeline_image=generate))
    extensions.redraw_extensions(case.chapter, 4)
    with Image.open(case.chapter.get_image_filename(case.first)) as image:
        assert image.getpixel((0, 0))[0] == 41
    assert case.first['extension_prompt'] == ''
    assert case.first['index'] in case.ready


def test_redraw_retry_resumes_after_failed_animation_without_repeating_finished_images(replay_sequence):
    case = replay_sequence
    def fail_first(**kwargs):
        if str(kwargs['regenerate_image_index']) == case.first['index']:
            raise RuntimeError('Animation interrupted')
        case.animate(**kwargs)
    case.chapter.textoviva.generate_missing_animations.side_effect = fail_first
    with pytest.raises(RuntimeError, match='Animation interrupted'):
        extensions.redraw_extensions(case.chapter, 4)
    assert not any(event[0] == 'image' and event[1] == case.second['index'] for event in case.events)
    assert extensions.sequence_needs_redraw(case.chapter, case.root)
    case.events.clear()
    case.chapter.textoviva.generate_missing_animations.side_effect = case.animate
    extensions.redraw_extensions(case.chapter, 4)
    assert [(event[0], event[1]) for event in case.events] == [
        ('animate', case.first['index']), ('image', case.second['index']), ('animate', case.second['index'])]


def test_static_source_final_frame_is_the_base_image(chapter, tmp_path, monkeypatch):
    child = extensions.add_extension(chapter, 0, 'Look closer.')
    base = tmp_path / 'base.png'
    base.touch()
    chapter.get_image(4)['do_not_animate'] = '1'
    chapter.get_image_filename = lambda _: str(base)
    monkeypatch.setattr(extensions, 'source_video', Mock(side_effect=AssertionError('Static source needs no animation')))
    assert extensions.source_asset(chapter, child) == (chapter.get_image(4), base)
    assert extensions.final_frame(chapter, child) == base


def test_redraw_button_appears_on_any_segment_with_later_extensions(chapter):
    child = extensions.add_extension(chapter, 0, 'Look closer.')
    chapter.kwargs = {}
    app = Flask(__name__, template_folder=str(ROOT / 'src/artifact_editor/chapter/templates'))
    app.jinja_env.globals['url_for'] = lambda *args, **kwargs: '/redraw'
    with app.app_context():
        for image, needed, visible in ((chapter.get_image(4), True, True),
                                       (chapter.get_image(4), False, False), (child, True, True)):
            rendered = render_template('chapter_timeline_extension_redraw.html', chapter=chapter,
                                       image=image, redraw_extensions_required=needed)
            assert ('Redraw Extensions' in rendered) is visible


def test_redraw_from_extension_replays_that_extension_and_its_descendants(replay_sequence):
    case = replay_sequence
    extensions.redraw_extensions(case.chapter, 4)
    case.events.clear()
    result = extensions.redraw_extensions(case.chapter, int(case.first['index']), regenerate_start=True)
    assert [(event[0], event[1]) for event in case.events] == [
        ('image', case.first['index']), ('animate', case.first['index']),
        ('image', case.second['index']), ('animate', case.second['index'])]
    assert result['images'] == [case.first['index'], case.second['index']]
    assert result['animations'] == [case.first['index'], case.second['index']]


def test_redraw_follows_source_branches_without_touching_interleaved_siblings(replay_sequence):
    case = replay_sequence
    soup = case.chapter.get_xml()
    sibling = soup.new_tag('image', attrs={
        'index': '11', 'sequence_parent': '4', 'extension_source_image': '4',
        'extension_source_frame': 'first', 'extension_prompt': 'A wide reverse shot.',
        'extension_seed': '123',
    })
    sibling_child = soup.new_tag('image', attrs={
        'index': '12', 'sequence_parent': '4', 'extension_source_image': '11',
        'extension_source_frame': 'displayed_end', 'extension_prompt': 'The listener answers.',
        'extension_seed': '124',
    })
    # Timeline order: root, A, B, B-child, A-child. The two source
    # branches are interleaved and must not become a single replay suffix.
    case.second['extension_source_image'] = case.first['index']
    for image in (sibling, sibling_child):
        case.second.insert_before(image)
        phrase = soup.new_tag('phrase', attrs={
            'index': str(900 + int(image['index'])), 'frames': '10', 'duration': '1'})
        phrase.string = 'A listening reaction.'
        image.insert_after(phrase)
    extensions.redraw_extensions(case.chapter, 4)
    before = {i['index']: str(i) for i in (case.root, sibling, sibling_child)}
    media = Path(case.chapter.get_image_filename(case.root)).parent
    before_files = {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for i in (case.root, sibling, sibling_child)
                    for p in (Path(case.chapter.get_image_filename(i)), media / f'{i["index"]}.mp4')}
    assert [i['index'] for i in extensions.branch_segments(case.chapter, case.first)] == [
        case.first['index'], case.second['index']]
    case.events.clear()
    extensions.redraw_extensions(case.chapter, int(case.first['index']), regenerate_start=True)
    assert [(event[0], event[1]) for event in case.events] == [
        ('image', case.first['index']), ('animate', case.first['index']),
        ('image', case.second['index']), ('animate', case.second['index'])]
    assert {i['index']: str(i) for i in (case.root, sibling, sibling_child)} == before
    assert {name: ((media / name).stat().st_mtime_ns, (media / name).read_bytes())
            for name in before_files} == before_files
    assert not extensions.is_stale(case.chapter, sibling)
    assert not extensions.is_stale(case.chapter, sibling_child)
    case.events.clear()
    assert extensions.redraw_extensions(case.chapter, int(case.first['index'])) == {
        'images': [], 'animations': []}
    assert case.events == []


def test_first_frame_branch_does_not_require_its_sources_animation(replay_sequence):
    case = replay_sequence
    case.first['extension_source_frame'] = 'first'
    extensions.redraw_extensions(case.chapter, int(case.first['index']))
    assert ('animate', '4') not in [(event[0], event[1]) for event in case.events]
    assert len([event for event in case.events if event[0] == 'animate']) == 2


def test_automatic_slot_rejoins_its_saved_source_when_source_has_a_new_base():
    soup = BeautifulSoup('''<chapter><paragraph><image index="13" src="old-base.png"/>
        <image index="17" src="new-base.png"/>
        <image index="20" sequence_parent="17" extension_source_image="17"/>
        <image index="23" sequence_parent="13" extension_source_image="20" auto_visual_plan="1"
        extension_prompt="Preserve my edited direction" extension_seed="123" extension_source_frame="displayed_end"/>
        <phrase index="5" src="speech.wav">Unchanged words.</phrase></paragraph></chapter>''', 'xml')
    image = soup.find('image', index='23')
    original = dict(image.attrs)
    phrase = str(soup.phrase)
    chapter = SimpleNamespace(images=lambda: soup.find_all('image'), get_xml=lambda: soup, save_image=Mock())
    assert extensions.repair_automatic_sequence_roots(chapter) == ['23']
    assert dict(image.attrs) == {**original, 'sequence_parent': '17'}
    assert extensions.selected_segment(chapter, image)['index'] == '20'
    assert [i['index'] for i in extensions.branch_segments(chapter, soup.find('image', index='17'))] == ['17', '20', '23']
    assert str(soup.phrase) == phrase
    chapter.save_image.assert_called_once_with(image)


def test_automatic_root_repair_does_not_rewrite_manual_slots():
    soup = BeautifulSoup('''<chapter><image index="13"/><image index="17"/>
        <image index="23" sequence_parent="13" extension_source_image="17"/></chapter>''', 'xml')
    before = str(soup)
    chapter = SimpleNamespace(images=lambda: soup.find_all('image'), save_image=Mock())
    assert extensions.repair_automatic_sequence_roots(chapter) == []
    assert str(soup) == before
    chapter.save_image.assert_not_called()


def test_repair_single_leaf_builds_missing_source_animation_once(replay_sequence):
    case = replay_sequence
    extensions.redraw_extensions(case.chapter, 4)
    case.ready.discard(case.first['index'])
    case.events.clear()
    result = extensions.redraw_extensions(case.chapter, int(case.second['index']))
    assert [(event[0], event[1]) for event in case.events] == [
        ('animate', case.first['index']), ('image', case.second['index']),
        ('animate', case.second['index'])]
    assert result['images'] == [case.second['index']]


def test_unchanged_legacy_signature_is_reused_without_new_media(replay_sequence):
    case = replay_sequence
    extensions.redraw_extensions(case.chapter, 4)
    for image in (case.first, case.second):
        image['extension_source_signature'] = extensions.legacy_source_signature(case.chapter, image)
    case.events.clear()
    assert extensions.redraw_extensions(case.chapter, 4) == {'images': [], 'animations': []}
    assert case.events == []


def test_first_frame_dependency_ignores_source_animation_and_duration_changes(replay_sequence):
    case = replay_sequence
    case.second['extension_source_frame'] = 'first'
    extensions.redraw_extensions(case.chapter, 4)
    media = Path(case.chapter.get_image_filename(case.first)).parent
    (media / f'{case.first["index"]}.mp4').write_bytes(b'a new source animation')
    case.chapter.get_xml().find('phrase', index='1')['frames'] = '21'
    assert not extensions.is_stale(case.chapter, case.second)
    case.first['image_generation_id'] = 'a new still'
    assert extensions.is_stale(case.chapter, case.second)


def test_redraw_submission_and_worker_use_coordinator_and_report_completion(chapter, tmp_path, monkeypatch):
    import flask
    from task_queue import RENDER_ACTIONS, task_provider
    extensions.add_extension(chapter, 0, 'Saved transformation')
    chapter.load_xml = Mock()
    chapter.author = SimpleNamespace(name='Author')
    chapter.title, chapter.number, chapter.language = 'Book', 1, 'english'
    base = tmp_path / 'base.png'
    base.touch()
    chapter.get_image_filename = lambda _: str(base)
    startup, enqueue = Mock(), Mock()
    monkeypatch.setitem(sys.modules, 'worker_startup', SimpleNamespace(ensure_worker_services=startup))
    monkeypatch.setitem(sys.modules, 'redis', SimpleNamespace(Redis=lambda **kwargs: object()))
    route = load_function('src/artifact_editor/chapter/views.py', 'redraw_timeline_extensions', dict(
        g=SimpleNamespace(chapter=chapter), os=os, enqueue_task=enqueue, VIDEO_QUEUE='video'))
    with Flask(__name__).test_request_context(method='POST'):
        response = route(4)
    task = enqueue.call_args.args[2]
    assert task['action'] in RENDER_ACTIONS and task_provider(task) == 'none'
    assert task['image_index'] == 4 and task['job_id'] in response
    assert enqueue.call_args.kwargs['status_key'] == f'video_job:{task["job_id"]}'
    assert enqueue.call_args.args[1] == 'video'
    startup.assert_called_once()
    redraw = Mock()
    monkeypatch.setattr(extensions, 'redraw_extensions', redraw)
    path = ROOT / 'src/websocket/server.py'
    branch = next(node for node in ast.walk(ast.parse(path.read_text()))
                  if isinstance(node, ast.If) and ast.unparse(node.test) == "task.get('action') == 'timeline_redraw_extensions'")
    function = ast.FunctionDef(name='dispatch', args=ast.arguments(posonlyargs=[], args=[], kwonlyargs=[],
        kw_defaults=[], defaults=[]), body=[branch], decorator_list=[])
    progress = Mock()
    scope = dict(task=task, chapter=chapter, client='client', job_id=task['job_id'], report_progress=progress)
    exec(compile(ast.fix_missing_locations(ast.Module(body=[function], type_ignores=[])), str(path), 'exec'), scope)
    scope['dispatch']()
    redraw.assert_called_once()
    assert redraw.call_args.args == (chapter, 4)
    progress.assert_called_once_with('client', task['job_id'], 100, 'Extensions and animations redrawn', 'complete')


def test_sequence_boundaries_can_move_repeatedly_without_reordering_images(chapter):
    soup = chapter.get_xml()
    extension = extensions.add_extension(chapter, 0, 'Cut to Bob.')
    before = soup.new_tag('phrase', index='9', frames='5', duration='0.5')
    chapter.get_image(4).insert_before(before)
    before.insert_before(soup.new_tag('image', index='99'))
    original_order = [i['index'] for i in soup.find_all('image')]
    original_phrases = [str(p) for p in soup.find_all('phrase')]
    chapter.get_paragraphdir = lambda index: f'paragraphs/{index}'
    move_image(chapter, 4, 'phrase', 9, 'before')
    move_image(chapter, int(extension['index']), 'phrase', 1, 'after')
    move_image(chapter, 4, 'phrase', 9, 'after')
    assert [i['index'] for i in soup.find_all('image')] == original_order
    assert [str(p) for p in soup.find_all('phrase')] == original_phrases
    assert extension['sequence_parent'] == '4'
    assert image_timings(soup)[extension['index']]['frames'] == 30


@pytest.mark.parametrize('selected', ['4', '8'])
def test_extension_save_validates_selected_source_not_adjacent_image(chapter, selected):
    import flask

    image = extensions.add_extension(chapter, 0, 'Old prompt')
    image['extension_source_image'] = '4'
    unrelated = chapter.get_xml().new_tag('image', index='99')
    image.insert_before(unrelated)
    chapter.save_image = Mock()
    route = load_function('src/artifact_editor/chapter/views.py', 'update_timeline_extension', dict(
        g=SimpleNamespace(chapter=chapter), request=flask.request, flask=flask))
    with Flask(__name__).test_request_context(method='POST', data={
        'action': 'save', 'extension_prompt': 'Corrected shot.', 'extension_source_image': selected,
    }):
        result = route(int(image['index']))
    if selected == '4':
        assert 'Extension saved.' in result
        assert image['extension_source_image'] == '4'
        chapter.save_image.assert_called_once_with(image)
    else:
        assert 'Choose a source from an earlier image in this same sequence.' in result
        chapter.save_image.assert_not_called()


@pytest.mark.parametrize('action', ['generate', 'regenerate_description'])
def test_extension_generate_queues_selected_branch_despite_unrelated_neighbor(chapter, monkeypatch, action):
    import flask

    image = extensions.add_extension(chapter, 0, 'Old prompt')
    image['extension_source_image'] = '4'
    image.insert_before(chapter.get_xml().new_tag('image', index='99'))
    chapter.save_image = Mock()
    chapter.author, chapter.title, chapter.number, chapter.language = SimpleNamespace(name='Author'), 'Book', 1, 'english'
    asset = Mock()
    monkeypatch.setattr(extensions, 'source_asset', asset)
    monkeypatch.setitem(sys.modules, 'worker_startup', SimpleNamespace(ensure_worker_services=Mock()))
    client, enqueue = Mock(), Mock()
    monkeypatch.setitem(sys.modules, 'redis', SimpleNamespace(Redis=Mock(return_value=client)))
    route = load_function('src/artifact_editor/chapter/views.py', 'update_timeline_extension', dict(
        g=SimpleNamespace(chapter=chapter), request=flask.request, flask=flask,
        os=os, enqueue_task=enqueue, PRIORITY_QUEUE='priority'))
    with Flask(__name__).test_request_context(method='POST', data={
        'action': action, 'extension_prompt': 'Corrected shot.', 'extension_source_image': '4',
    }):
        result = route(int(image['index']))
    task = enqueue.call_args.args[2]
    assert task['image_index'] == int(image['index'])
    if action == 'generate':
        assert 'Extension image queued.' in result
        asset.assert_called_once_with(chapter, image, 'displayed_end', '4')
        assert task['action'] == 'timeline_image' and task['provider'] == 'comfyui'
    else:
        assert 'Transformation description queued.' in result
        asset.assert_not_called()
        assert task['action'] == 'timeline_extension_description' and task['provider'] == 'llama'
        assert task['expected_settings']['extension_prompt'] == 'Corrected shot.'
