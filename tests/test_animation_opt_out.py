"""Per-image opt-outs persist and exclude bulk animation work."""
import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import sys

from bs4 import BeautifulSoup
import pytest

@pytest.fixture(autouse=True)
def independent_of_plot_outline(monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "artifact_editor.chapter.plot_outline",
                        SimpleNamespace(ensure_plot_outline=lambda *args: [], shot_plot_context=lambda *args, **kwargs: ""))


ROOT = Path(__file__).resolve().parents[1]


def load(relative, name, **scope):
    path = ROOT / relative
    node = next(n for n in ast.walk(ast.parse(path.read_text()))
                if isinstance(n, ast.FunctionDef) and n.name == name)
    node.decorator_list = []
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), 'exec'), scope)
    return scope[name]


@pytest.mark.parametrize('selection', [{'regenerate_image_index': 4}, {'regenerate_image_indices': [4]}, {}])
def test_explicit_animation_uses_selected_still_while_bulk_requires_fresh_extension(tmp_path, monkeypatch, selection):
    import os
    image = BeautifulSoup('<paragraph index="0"><image index="4" src="chosen.png" '
                          'sequence_parent="1" frames="25" animation_prompt="Wave."/></paragraph>', 'xml').image
    still = tmp_path / 'chosen.png'
    still.touch()
    before = dict(image.attrs)
    stale = Mock(return_value=True)
    redraw = Mock()
    monkeypatch.setitem(sys.modules, 'artifact_editor.images.extensions',
                        SimpleNamespace(is_stale=stale, redraw_extensions=redraw))
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.timeline',
                        SimpleNamespace(image_timings=lambda _: {'4': {'frames': 25}}))
    monkeypatch.setitem(sys.modules, 'artifact_editor.images.animation_source',
                        SimpleNamespace(animation_frame_count=Mock(), animation_filename=Mock()))
    chapter = SimpleNamespace(images=lambda: [image], get_image_filename=lambda _: str(still),
                              load_xml=Mock(), get_image=lambda _: image, get_xml=lambda: image.parent,
                              get_paragraph_dir=lambda _: '', save_image=Mock())

    class ReadyToAnimate(Exception):
        pass

    def progress(percent, message):
        if message.startswith('Animating Image 4'):
            raise ReadyToAnimate()

    generate = load('src/artifact_editor/textoviva/textoviva.py', 'generate_missing_animations',
                    os=os, const=SimpleNamespace(LIBRARY_DIR=str(tmp_path)))
    if selection:
        with pytest.raises(ReadyToAnimate):
            generate(SimpleNamespace(chapter=chapter), force=True, progress=progress, **selection)
        stale.assert_not_called()
        redraw.assert_not_called()
    else:
        with pytest.raises(ValueError, match='stale after sequence repair'):
            generate(SimpleNamespace(chapter=chapter), force=True, progress=progress)
        redraw.assert_called_once()
    assert image.attrs == before
    chapter.save_image.assert_not_called()


@pytest.mark.parametrize('insufficient', [False, True])
def test_bulk_skips_opted_out_images_before_asset_checks(monkeypatch, insufficient):
    image = BeautifulSoup('<image index="0" do_not_animate="1"/>', 'xml').image
    chapter = SimpleNamespace(images=lambda: [image], get_image_filename=Mock(), save_images=Mock(), get_xml=Mock())
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.timeline', SimpleNamespace(image_timings=lambda _: {}))
    method = load('src/artifact_editor/textoviva/textoviva.py', 'generate_missing_animations')
    method(SimpleNamespace(chapter=chapter), regenerate_insufficient=insufficient)
    chapter.get_image_filename.assert_not_called()


def test_unchecked_default_still_requires_still_image():
    image = BeautifulSoup('<image index="0"/>', 'xml').image
    chapter = SimpleNamespace(images=lambda: [image], get_image_filename=Mock(return_value=None))
    method = load('src/artifact_editor/textoviva/textoviva.py', 'generate_missing_animations')
    with pytest.raises(ValueError, match='Generate missing images'):
        method(SimpleNamespace(chapter=chapter))


@pytest.mark.parametrize('value', ['1', '0'])
def test_preference_endpoint_saves_checked_and_unchecked_states(value):
    image = BeautifulSoup('<image index="0" do_not_animate="1"/>', 'xml').image
    chapter = SimpleNamespace(load_xml=Mock(), get_image=Mock(return_value=image), save_image=Mock(),
                              timeline=lambda: [dict(type='image', image=image, missing_image=False, timing={'animation_shortfall': True})])
    render = Mock(return_value='badge update')
    save = load('src/artifact_editor/textoviva/views.py', 'save_animation_preference',
                g=SimpleNamespace(chapter=chapter), request=SimpleNamespace(form={'do_not_animate': value}), render_template=render)
    assert save(0) == 'badge update'
    assert render.call_args.kwargs['animation_disabled'] == (value == '1')
    assert render.call_args.kwargs['timing_oob'] is True
    assert (image.get('do_not_animate') == '1') == (value == '1')
    chapter.save_image.assert_called_once_with(image)


@pytest.mark.parametrize('value', ['1', 'true', 'yes', 'on', True])
def test_opt_out_ignores_existing_mp4_and_extracted_pngs(tmp_path, value):
    from artifact_editor.images.animation_source import animation_filename, animation_frame_count
    image = {'index': '39', 'src': 'still.png', 'animated_src': 'old.mp4', 'do_not_animate': value}
    (tmp_path / 'old.mp4').touch()
    (tmp_path / 'still.mp4').touch()
    (tmp_path / 'img_39_generated.mp4').touch()
    frames = tmp_path / 'animation/image_000039_00'
    frames.mkdir(parents=True)
    (frames / 'frame_000001.png').touch()
    assert animation_filename(image, tmp_path) is None
    assert animation_frame_count(image, tmp_path) == 0
    # Old media stays available if the user enables animation again.
    image['do_not_animate'] = '0'
    assert animation_filename(image, tmp_path) == 'old.mp4'


@pytest.mark.parametrize('with_pan', [False, True])
def test_frame_worker_does_not_reuse_old_pngs_or_extract_mp4(tmp_path, with_pan):
    import os
    from glob import glob
    tree = ast.parse((ROOT / 'src/artifact_editor/frames/frames.py').read_text())
    function = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'draw_frame')
    body = next(n for n in ast.walk(function) if isinstance(n, ast.Try)).body
    start = next(i for i, n in enumerate(body) if isinstance(n, ast.Assign)
                 and any(isinstance(t, ast.Name) and t.id == 'animation_frames' for t in n.targets))
    end = next(i for i, n in enumerate(body[start:], start) if isinstance(n, ast.If)
               and 'base_video_fn' in ast.unparse(n.test))
    still = tmp_path / 'still.png'
    still.touch()
    still.with_suffix('.mp4').touch()
    frames = tmp_path / 'animation/image_000039_00'
    frames.mkdir(parents=True)
    (frames / 'frame_000001.png').touch()
    tools = SimpleNamespace(expand_dir=Mock(return_value=['stale.png']), extract_frames=Mock())
    image = {'index': 39, 'do_not_animate': '1'}
    if with_pan:
        image['source_motion'] = {'first': {}, 'last': {}}
    scope = dict(os=os, glob=glob, const=SimpleNamespace(LIBRARY_DIR=str(tmp_path)),
                 paragraphdir='', image_dict=image, ii_pfn=str(still), tools=tools, log=Mock())
    exec(compile(ast.Module(body=body[start:end + 1], type_ignores=[]), '<animation-reuse>', 'exec'), scope)
    assert scope['animation_frames'] == []
    tools.expand_dir.assert_not_called()
    tools.extract_frames.assert_not_called()


def test_render_plan_passes_opt_out_and_source_pan_despite_existing_animation(tmp_path, monkeypatch):
    import json
    import os
    image = BeautifulSoup('<paragraph index="19"><image index="39" src="still.png" '
        'source_image="images/original.jpg" animated_src="old.mp4" do_not_animate="1"/></paragraph>', 'xml').image
    image['source_motion_src'] = 'still.png'
    image['source_motion'] = json.dumps({'first': {'x': .3, 'y': .5, 'zoom': 1},
                                        'last': {'x': .6, 'y': .5, 'zoom': 3}})
    (tmp_path / 'old.mp4').touch()
    monkeypatch.setitem(sys.modules, 'artifact_editor.images.source', SimpleNamespace(
        source_image_path=lambda *args: tmp_path / 'original.jpg'))
    tree = ast.parse((ROOT / 'src/artifact_editor/masterplan/masterplan.py').read_text())
    function = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'generate_masterplan')
    block = next(n.body for n in ast.walk(function) if isinstance(n, ast.If)
                 and any(isinstance(s, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'image_config'
                         for t in s.targets) for s in n.body))
    start = next(i for i, n in enumerate(block) if isinstance(n, ast.Assign) and
                 any(isinstance(t, ast.Name) and t.id == 'image_config' for t in n.targets))
    end = next(i for i, n in enumerate(block) if isinstance(n, ast.If) and "'recenter_x1'" in ast.unparse(n.test))
    chapter = SimpleNamespace(get_paragraph_dir=lambda _: '')
    scope = dict(os=os, const=SimpleNamespace(LIBRARY_DIR=str(tmp_path)), chapter=chapter,
        fragment=image, paragraph=image.parent, tags={}, image_index=39, image_frame_index=100,
        frame_duration=199, src='still.png', as_int=int, as_str=str)
    exec(compile(ast.Module(body=block[start:end], type_ignores=[]), '<render-plan>', 'exec'), scope)
    config = scope['image_config']
    assert config['do_not_animate'] == '1'
    assert config['source_motion']['last']['zoom'] == 3
    assert config['source_motion_image'] == str(tmp_path / 'original.jpg')
