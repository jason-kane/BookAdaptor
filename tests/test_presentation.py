"""Video mode: which chapters get it, and what it changes about their frames, text page and captions."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from PIL import Image
import pytest

import cpu_queue
from artifact_editor import presentation
from artifact_editor.frames import frame_cache


def chapter(**config):
    return SimpleNamespace(config=config)


@pytest.mark.parametrize('config,video,full,captions,style', [
    ({}, False, False, False, 'pages'),
    ({'action_captions': True}, False, True, True, 'captions'),
    ({'story_script': True}, True, True, False, 'full_frame'),
    # Captions meant for prose don't carry over: Video mode has its own choice.
    ({'story_script': True, 'action_captions': True}, True, True, False, 'full_frame'),
    ({'story_script': True, 'video_captions': True}, True, True, True, 'captions'),
    ({'story_script': True, 'video_mode': 'off'}, False, False, False, 'pages'),
    ({'story_script': True, 'video_mode': 'nonsense'}, True, True, False, 'full_frame'),
    ({'video_mode': 'on'}, True, True, False, 'full_frame'),
    ({'video_captions': True}, False, False, False, 'pages'),
])
def test_what_a_chapter_looks_like(config, video, full, captions, style):
    item = chapter(**config)
    assert (presentation.is_video(item), presentation.fills_frame(item), presentation.has_captions(item),
            presentation.style(item)) == (video, full, captions, style)


def test_a_stand_in_without_settings_has_pages():
    assert presentation.style(SimpleNamespace()) == 'pages'


@pytest.mark.parametrize('saved,style', [
    (None, 'pages'), ({'text_source': 'chapter-png'}, 'pages'),
    ({'text_source': 'action-captions-v1', 'caption': None}, 'captions'), ({'text_source': 'full-frame-v1'}, 'full_frame')])
def test_a_finished_render_says_what_it_looks_like(tmp_path, saved, style):
    if saved is not None:
        (tmp_path / 'frame_000000.json').write_text(json.dumps(saved))
    assert frame_cache.presentation(tmp_path) == style


@pytest.mark.parametrize('config', [{'story_script': True}, {'story_script': True, 'video_captions': True}])
def test_video_mode_renders_full_frames_without_a_text_page(tmp_path, monkeypatch, config):
    from artifact_editor.library import storage
    from artifact_editor.video import action_captions, video
    monkeypatch.setattr(storage, 'ensure_shelf_media_path', lambda *parts, **_: tmp_path / 'frames')
    monkeypatch.setattr(video, 'const', SimpleNamespace(
        LIBRARY_DIR=str(tmp_path), FPS=1, GEOMETRY={'widescreen': {'SIZE': (16, 9), 'TEXT_HEIGHT': 9}}))
    monkeypatch.setattr(video, 'phrases', SimpleNamespace(assemble=Mock(), get_wav_duration=lambda _: 3))
    monkeypatch.setattr(video, 'camera', SimpleNamespace(frame_to_camera=Mock(side_effect=AssertionError('no text page'))))
    timed = Mock(return_value={1: ('Hello', 0)})
    monkeypatch.setattr(action_captions, 'caption_frames', timed)
    submitted = []

    class LocalBatch:
        def __init__(self, **_):
            self.client, self.key = Mock(), 'batch'

        def submit(self, action, arguments, label):
            submitted.append((action, arguments))
            if action == 'draw_frame':
                Path(arguments['frame_fn']).touch()

        def wait(self, progress=None):
            pass
    monkeypatch.setattr(cpu_queue, 'Batch', LocalBatch)
    word = SimpleNamespace(id='p', index=0, paragraph_index=0, start_frame=0, end_frame=2, fullscreen=False, paragraph_tags={})
    item = SimpleNamespace(
        config=config, chapterdir='chapter', author=SimpleNamespace(name='A'), title='T', number=1, language='english',
        get_aspect=lambda: 'widescreen', get_masterplan=lambda **_: SimpleNamespace(words=[word], images=[]),
        get_all_audio_tracks=lambda **_: [], build_frame_to_camera=Mock(side_effect=AssertionError('no text page')),
        get_video_filename=lambda: str(tmp_path / 'video.mp4'), safe_title=lambda: 'video')
    video.book_to_video(item)
    frames = [arguments['image_dict'] for action, arguments in submitted if action == 'draw_frame']
    assert len(frames) == 3 and all(frame['fullscreen'] and frame['full_frame'] for frame in frames)
    assert 'prepare_text_segment' not in [action for action, _ in submitted]
    if config.get('video_captions'):
        assert [frame['action_caption'] for frame in frames] == [None, ['Hello', 0], ['Hello', 0]]
    else:
        timed.assert_not_called()
        assert not any('action_caption' in frame for frame in frames)


@pytest.mark.parametrize('extra,source', [({}, 'full-frame-v1'), ({'action_caption': ['Hello there', 0]}, 'action-captions-v1')])
def test_a_full_frame_is_filled_edge_to_edge(tmp_path, monkeypatch, extra, source):
    from artifact_editor.frames import frames
    monkeypatch.setattr(frames.const, 'LIBRARY_DIR', str(tmp_path))
    monkeypatch.setattr(frames, 'publish_frame_completion', Mock())
    monkeypatch.setattr(frames, 'Chapter', Mock(), raising=False)
    picture = tmp_path / 'picture.png'
    Image.new('RGB', (1080, 1080), 'red').save(picture)
    output = tmp_path / 'frame_000000.png'
    frames.draw_frame(
        chapter=None, chapterdir='chapter', aspect='widescreen', frame_fn=str(output), scroll_lock=None, animate_lock=None,
        first_frame_index=0, frame_index=0, max_frame_index=0,
        image_dict={'index': 0, 'image_pfn': str(picture), 'image': str(picture), 'paragraph_dir': 'chapter',
                    'fullscreen': True, 'full_frame': True, 'paragraph_tags': {}, **extra},
        previous_image_dict={}, paragraph_index=0, phrase_id='p', chapter_identity={})
    with Image.open(output) as frame:
        assert frame.size == (1920, 1080)
        assert {frame.convert('RGB').getpixel(at) for at in ((0, 0), (1919, 0), (0, 1079), (1919, 1079), (960, 300))} == {(255, 0, 0)}
        captioned = len(frame.convert('RGB').getcolors(1 << 20)) > 1
    assert captioned == bool(extra)
    assert json.loads(output.with_suffix('.json').read_text())['text_source'] == source


def test_a_book_is_not_assembled_from_the_other_layout(tmp_path):
    """The comparison book assembly makes for each chapter."""
    (tmp_path / 'frame_000000.json').write_text(json.dumps({'text_source': 'action-captions-v1', 'caption': None}))
    assert frame_cache.presentation(tmp_path) != presentation.style(chapter(story_script=True))
    assert frame_cache.presentation(tmp_path) == presentation.style(chapter(story_script=True, video_captions=True))


# Pictures and clips have the book's shape

@pytest.mark.parametrize('aspect,size,drawn', [('widescreen', (1920, 1080), (1360, 768)), ('portrait', (1080, 1920), (768, 1360))])
def test_pictures_have_the_books_shape_in_video_mode_only(aspect, size, drawn):
    item = SimpleNamespace(config={'story_script': True}, get_aspect=lambda: aspect)
    assert presentation.picture_size(item) == size
    assert presentation.drawing_size(size) == drawn
    item.config = {'action_captions': True}
    assert presentation.picture_size(item) == (1080, 1080)


def build(tmp_path, monkeypatch, kind, video_index, config):
    from bs4 import BeautifulSoup
    from artifact_editor.chapter import chapter as module
    template = tmp_path / f'ui.{kind}.json'
    template.write_text(json.dumps({'nodes': [
        {'id': 1, 'type': 'PrimitiveInt', 'title': 'WIDTH'}, {'id': 2, 'type': 'PrimitiveInt', 'title': 'HEIGHT'},
        {'id': 3, 'type': 'VAEDecode', 'outputs': [{'links': [1]}]},
        {'id': 4, 'type': 'SaveImage', 'inputs': [{'name': 'images', 'link': 1}]}],
        'links': [[1, 3, 0, 4, 0, 'IMAGE']]}))
    monkeypatch.setitem(module.const.COMFY_DIRS, 'artifactserver', {'WORKFLOWS_DIR': str(tmp_path), 'INPUT_DIR': str(tmp_path)})
    item = SimpleNamespace(config=config, get_aspect=lambda: 'widescreen', nice='fixture', get_image_frames=lambda _: 25,
                           get_image_filename=lambda _: None, get_image=lambda _: None,
                           get_last_frame=lambda *_, **__: None)
    image = BeautifulSoup('<image index="0"/>', 'xml').image
    name = module.Chapter.get_workflow_by_filename(item, image, str(template), video_index=video_index)
    nodes = json.loads((tmp_path / name).read_text())['nodes']
    scale = next((node['widgets_values'][1:3] for node in nodes if node['type'] == 'ImageScale'), None)
    return [node['widgets_values'][0] for node in nodes[:2]], scale


def test_stills_and_clips_are_asked_for_in_that_shape(tmp_path, monkeypatch):
    film, prose = {'story_script': True}, {}
    assert build(tmp_path, monkeypatch, 't2i.fixture', None, film) == ([1360, 768], [1920, 1080])
    assert build(tmp_path, monkeypatch, 't2i.fixture', None, prose) == ([1024, 1024], [1080, 1080])
    assert build(tmp_path, monkeypatch, 'i2v.h3turbo_fixture', 0, film)[0] == [640, 360]
    assert build(tmp_path, monkeypatch, 'i2v.minimax_h3-fixture', 0, film)[0] == [1360, 768]
    assert build(tmp_path, monkeypatch, 'i2v.minimax_h3-fixture', 0, prose)[0] == [1024, 1024]


def test_an_old_square_still_is_cropped_not_stretched_and_kept(tmp_path):
    from artifact_editor.images.animation_quality import prepare_animation_source
    still = tmp_path / 'still.png'
    picture = Image.new('RGB', (1080, 1080), 'red')
    picture.paste('blue', (0, 0, 1080, 200))  # Above what a wide frame keeps.
    picture.save(still)
    original = still.read_bytes()
    item = SimpleNamespace(config={'story_script': True}, get_aspect=lambda: 'widescreen', get_image_filename=lambda _: str(still))
    assert prepare_animation_source(item, {}) == (1920, 1080)
    with Image.open(still) as cropped:
        assert cropped.size == (1920, 1080) and cropped.getpixel((960, 0)) == (255, 0, 0)
    assert (tmp_path / 'still.png.uncropped').read_bytes() == original


def test_outside_video_mode_an_odd_shape_is_still_resized_whole(tmp_path):
    from artifact_editor.images.animation_quality import prepare_animation_source
    still = tmp_path / 'still.png'
    Image.new('RGB', (1080, 1080), 'red').save(still)
    item = SimpleNamespace(config={}, get_aspect=lambda: 'widescreen', get_image_filename=lambda _: str(still))
    assert prepare_animation_source(item, {'render_profile': 'theater'}) == (1920, 1080)
    assert not (tmp_path / 'still.png.uncropped').exists()


@pytest.mark.parametrize('crop', [True, False])
def test_an_old_square_clip_is_cropped_in_video_mode_only(tmp_path, crop):
    import subprocess
    from artifact_editor.images.animation_quality import upscale_animation
    clip = tmp_path / 'clip.mp4'
    subprocess.run(['ffmpeg', '-loglevel', 'error', '-f', 'lavfi', '-i', 'color=red:s=64x64:d=0.2:r=10', str(clip)], check=True)
    upscale_animation(clip, (160, 90), crop=crop)
    size = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'stream=width,height', '-of', 'csv=p=0', str(clip)],
                          check=True, capture_output=True, text=True).stdout.strip()
    assert size == '160,90'
    assert (tmp_path / 'clip.mp4.uncropped').exists() == crop


def test_the_books_shape_wins_over_a_chapters_old_copy(tmp_path, monkeypatch):
    from artifact_editor.chapter import chapter as module
    (tmp_path / 'book/one').mkdir(parents=True)
    (tmp_path / 'book/config.json').write_text(json.dumps({'aspect_ratio': 'widescreen'}))
    own = {'aspect_ratio': 'portrait', 'story_script': True, 'video_mode': 'off'}
    (tmp_path / 'book/one/config.json').write_text(json.dumps(own))
    monkeypatch.setattr(module.const, 'LIBRARY_DIR', str(tmp_path))
    item = SimpleNamespace(bookdir='book', chapterdir='book/one', author=SimpleNamespace(name='A'), title='T', number=1)
    config = module.Chapter.get_config(item)
    assert config['aspect_ratio'] == 'widescreen' and 'video_mode' not in config
    (tmp_path / 'book/config.json').write_text(json.dumps({'aspect_ratio': 'widescreen', 'video_mode': 'off'}))
    assert module.Chapter.get_config(item, force=True)['aspect_ratio'] == 'portrait'


def test_the_metadata_tab_offers_and_saves_the_layout(tmp_path, monkeypatch):
    from bs4 import BeautifulSoup
    from flask import Flask
    from artifact_editor.book import views
    config = {'aspect_ratio': 'landscape', 'video_captions': True}
    monkeypatch.setattr(views.styles_htmx, 'get_style_choices', lambda: [])
    monkeypatch.setattr(views, 'lora_field', lambda _: '')
    book = SimpleNamespace(
        config=config, title='T', subtitle='', bookdir=str(tmp_path), set_book_metadata_url='/m',
        author=SimpleNamespace(pretty_name='A', name='A'), save_config=Mock(), input_field=lambda *_: '')
    book.choice_field = lambda *a, **k: views.Book.choice_field(book, *a, **k)
    app = Flask(__name__)
    with app.test_request_context('/'):
        page = BeautifulSoup(views.get_book_metadata(book), 'html.parser')
    layout = page.find(attrs={'name': 'video_mode'})
    assert [option.get_text(strip=True) for option in layout.find_all('wa-option')] == list(presentation.MODES.values())
    assert page.find('wa-checkbox', attrs={'name': 'video_captions'}).has_attr('checked')
    assert not page.find('wa-checkbox', attrs={'name': 'action_captions'}).has_attr('checked')
    monkeypatch.setattr(views, 'Author', lambda _: book.author)
    monkeypatch.setattr(views, 'Book', lambda *_: book)
    monkeypatch.setattr(views, 'get_book_metadata', lambda _: 'saved')
    with app.test_request_context('/', method='PUT', data={'video_mode': 'sideways'}):
        assert views.set_book_metadata('A', 'T')[1] == 400
    with app.test_request_context('/', method='PUT', data={'video_mode': 'on', 'video_captions': 'false'}):
        views.set_book_metadata('A', 'T')
    assert config['video_mode'] == 'on' and config['video_captions'] is False
