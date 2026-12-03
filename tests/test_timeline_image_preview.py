"""Image previews belong to the persistent summary, before editor controls."""
from pathlib import Path
from types import SimpleNamespace

import pytest
from bs4 import BeautifulSoup
from flask import Flask, render_template


@pytest.mark.parametrize('extension', [False, True])
@pytest.mark.parametrize('available', [False, True])
def test_preview_immediately_follows_timer_with_play_only_for_video(extension, available):
    templates = Path(__file__).resolve().parents[1] / 'src/artifact_editor/chapter/templates'
    app = Flask(__name__, template_folder=str(templates))
    app.jinja_env.globals['url_for'] = lambda endpoint, **kwargs: '/asset'
    image = {'index': '9', 'src': 'still.png'}
    if extension:
        image['sequence_parent'] = '4'
    entry = dict(timing=None, missing_image=False, animation_ready=False,
                 animation_available=available)
    with app.app_context():
        html = render_template('chapter_timeline_image.html', image=image, entry=entry,
                               chapter=SimpleNamespace(kwargs={}))
    summary = BeautifulSoup(html, 'html.parser').summary
    preview = summary.select_one('#timeline-image-preview-9')
    assert preview is not None, 'Collapsed panels must have a persistent thumbnail'
    heading = summary.select_one('.chapter-image-heading')
    assert heading.find_next_sibling() is preview
    handle = heading.select_one('.chapter-image-drag-handle')
    assert handle['draggable'] == 'true'
    assert handle.find_next_sibling()['id'] == 'chapter-image-timing-9'
    assert preview.img['src'] == '/asset'
    play = preview.select_one('[data-timeline-play]')
    assert (play is not None) == available
    if play:
        assert play['aria-label'] == 'Play animation for image 9'
    assert not preview.has_attr('hidden')
