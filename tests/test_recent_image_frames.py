"""Previous-image frames follow native candidates and select independent stills."""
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

from artifact_editor.images import recent_frames


@pytest.fixture
def chapter(tmp_path, monkeypatch):
    soup = BeautifulSoup('<chapter><paragraph index="0">' + ''.join(
        f'<image index="{index}" src="img_{index}.png" frames="4"/>' for index in (9, 2, 7, 1, 3, 4))
        + '</paragraph></chapter>', 'xml')
    for image in soup.find_all('image'):
        Image.new('RGB', (16, 16), (100, 10, 20)).save(tmp_path / image['src'])
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path), FPS=5))
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.timeline',
                        SimpleNamespace(image_timings=lambda _: {str(i): {'frames': 4} for i in (9, 2, 7, 1, 3, 4)}))
    return SimpleNamespace(get_xml=lambda: soup, get_image=lambda i: soup.find('image', index=str(i)),
                           get_paragraph_dir=lambda _: '', get_image_filename=lambda i: str(tmp_path / i['src']),
                           save_image=Mock(), directory=tmp_path)


def test_choices_use_four_prior_timeline_images_and_omit_missing_assets(chapter):
    image = chapter.get_image(4)
    choices = recent_frames.recent_frame_choices(chapter, image)
    assert [c['index'] for c in choices] == ['3', '1', '7', '2']
    assert all(c['mode'] == 'first' for c in choices)
    Path(chapter.get_image_filename(chapter.get_image(1))).unlink()
    assert [c['index'] for c in recent_frames.recent_frame_choices(chapter, image)] == ['3', '7', '2']
    for source, mode in [('9', 'first'), ('4', 'first'), ('3', 'bad'), ('3', 'last')]:
        with pytest.raises(ValueError):
            recent_frames.recent_frame(chapter, image, source, mode)


@pytest.mark.skipif(shutil.which('ffmpeg') is None, reason='ffmpeg required')
def test_extracts_real_first_and_last_displayed_frames_and_caches(chapter, monkeypatch):
    colors = ['red', 'green', 'blue', 'yellow', 'cyan', 'white']
    for index, color in enumerate(colors):
        Image.new('RGB', (16, 16), color).save(chapter.directory / f'frame-{index}.png')
    video = chapter.directory / 'clip.mkv'
    subprocess.run(['ffmpeg', '-v', 'error', '-framerate', '5', '-i', str(chapter.directory / 'frame-%d.png'),
                    '-c:v', 'ffv1', '-y', str(video)], check=True, capture_output=True)
    source, image = chapter.get_image(3), chapter.get_image(4)
    source['animated_src'] = video.name
    choices = recent_frames.recent_frame_choices(chapter, image)
    assert [(c['index'], c['mode']) for c in choices[:2]] == [('3', 'first'), ('3', 'last')]
    first = recent_frames.recent_frame(chapter, image, '3', 'first')
    last = recent_frames.recent_frame(chapter, image, '3', 'last')
    with Image.open(first) as frame:
        assert frame.getpixel((0, 0)) == (255, 0, 0)
    with Image.open(last) as frame:
        assert frame.getpixel((0, 0)) == (255, 255, 0)  # frame 3 at the cut, before padding
    modified = last.stat().st_mtime_ns
    assert recent_frames.recent_frame(chapter, image, '3', 'last').stat().st_mtime_ns == modified
    image['animated_src'] = 'old.mp4'
    snapshot = recent_frames.select_recent_frame(chapter, image, '3', 'last')
    assert snapshot != last and snapshot.name.startswith('img_4_frame_')
    assert snapshot.read_bytes() == last.read_bytes()
    assert image['src'] == snapshot.name and image.get('image_generation_id')
    assert image.get('animation_invalidated_ns') and not image.has_attr('animated_src')
    chapter.save_image.assert_called_once_with(image)
    last.unlink()
    assert snapshot.is_file()


def test_gallery_puts_all_native_choices_before_previous_frames():
    templates = Path(__file__).parents[1] / 'src/artifact_editor/chapter/templates'
    app = Flask(__name__, template_folder=str(templates))
    app.jinja_env.globals['url_for'] = lambda *args, **kwargs: '/asset'
    with app.app_context():
        markup = render_template('chapter_timeline_image_gallery.html', chapter=SimpleNamespace(kwargs={}),
            image={'index': '4'}, thumbnails=[dict(filename=f'native-{i}.png', selected=i == 0) for i in range(23)],
            recent_frame_choices=[dict(index='3', mode=mode, label=label, version='1')
                                  for mode, label in [('first', 'First frame'), ('last', 'Last frame')]])
    soup = BeautifulSoup(markup, 'html.parser')
    buttons = soup.select('button')
    assert len(buttons) == 25
    assert all('"select"' in button['hx-vals'] for button in buttons[:23])
    assert all('"select_frame"' in button['hx-vals'] for button in buttons[23:])
    assert buttons[-1]['aria-label'] == 'Use image 3 last frame'
