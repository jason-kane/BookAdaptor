"""Completed animation refreshes use the editor's current video source."""
from pathlib import Path
from types import SimpleNamespace

from bs4 import BeautifulSoup
from flask import Flask, render_template
import pytest


@pytest.mark.parametrize('animation_url', [None, '/animation/shot.mp4?v=new-render'])
def test_animation_panel_refresh_target_and_new_source(animation_url):
    templates = Path(__file__).resolve().parents[1] / 'src/artifact_editor/chapter/templates'
    app = Flask(__name__, template_folder=str(templates))
    app.jinja_env.globals['url_for'] = lambda endpoint, **kwargs: (
        '/timeline/image/2' if endpoint.endswith('.timeline_image_editor') else '/asset'
    )
    app.jinja_env.globals['websocket_url'] = lambda: '/ws'
    with app.app_context():
        html = render_template('chapter_timeline_image_editor.html',
            chapter=SimpleNamespace(kwargs={}), image={'index': '2', 'src': 'still.png'},
            animation_url=animation_url, active_editor_tab='animation', timing=None,
            thumbnails=[], i2v_templates=[], animation_quality_options=[],
            selected_i2v_template='i2v.h3turbo', preview_version='new-render')
    soup = BeautifulSoup(html, 'html.parser')
    assert soup.select_one('.chapter-injection-comparison') is None
    status = soup.select_one('#timeline-animation-status-2')
    assert status['data-image-editor-url'] == '/timeline/image/2?tab=animation'
    assert status['data-image-editor-target'] == '#timeline-image-editor-2'
    assert soup.select_one('wa-tab-group')['active'] == 'animation'
    source = soup.select_one('#timeline-animation-player-2 source')
    if animation_url:
        assert source.find_parent(class_='chapter-timeline-image-preview') is not None
        assert source.find_parent('wa-tab-panel') is None
        assert source['src'] == animation_url
    else:
        assert source is None
        assert 'No animation generated yet.' in soup.text


@pytest.mark.parametrize('injection_src', ['', 'modified.png'])
def test_injection_comparison_slots_and_full_size_controls(injection_src):
    templates = Path(__file__).resolve().parents[1] / 'src/artifact_editor/chapter/templates'
    app = Flask(__name__, template_folder=str(templates))
    app.jinja_env.globals['url_for'] = lambda endpoint, **kwargs: (
        f'/images/{kwargs["image_index"]}.png' if endpoint.endswith('.show_image_by_index') else
        f'/source/{kwargs["image_index"]}.png?frame={kwargs.get("frame", "displayed_end")}'
        if endpoint.endswith('.timeline_injection_source') else '/asset'
    )
    app.jinja_env.globals['websocket_url'] = lambda: '/ws'
    tags = BeautifulSoup('<paragraph><image index="4" src="original.png"/>'
                         '<image index="9" sequence_parent="4" extension_seed="123"/></paragraph>', 'xml')
    image = tags.find('image', index='9')
    image['src'] = injection_src
    with app.app_context():
        markup = render_template('chapter_timeline_image_editor.html', chapter=SimpleNamespace(kwargs={}),
            image=image, injection_original=tags.image, timing=None, preview_version='new-render',
            injection_source_choices=[
                dict(index='4', mode='first', label='Base frame', available=True, selected=False),
                dict(index='4', mode='displayed_end', label='Final displayed frame', available=True, selected=True),
            ],
            thumbnails=[], i2v_templates=[], animation_quality_options=[],
            selected_i2v_template='i2v.h3turbo', animation_url=None)
    soup = BeautifulSoup(markup, 'html.parser')
    comparison = soup.select_one('wa-comparison.chapter-injection-comparison')
    assert comparison['position'] == '50'
    assert comparison.select_one('img[slot="before"]')['src'] == '/source/9.png?frame=displayed_end'
    assert comparison.select_one('img[slot="after"]')['src'] == ('/images/9.png' if injection_src else '/asset')
    assert soup.select_one('#injection-source-link-9')['href'] == '/source/9.png?frame=displayed_end'
    control = soup.select_one('.chapter-injection-labels button')
    assert control['data-view-image'] == '9'
    assert ('Not generated' in control.text) == (not injection_src)
    assert soup.select_one('input[name="extension_source_frame"]')['value'] == 'displayed_end'
    assert soup.select_one('input[name="extension_source_image"]')['value'] == '4'
    choices = soup.select('.chapter-injection-source-grid button')
    assert [choice['data-source-frame'] for choice in choices] == ['first', 'displayed_end']
    assert choices[1]['aria-pressed'] == 'true'
    assert comparison.find('button') is None
    assert len(comparison.select('.chapter-mini-image-preview')) == 1
    preview = soup.select_one('#timeline-image-preview-9')
    assert preview['hx-swap-oob'] == 'outerHTML'
    assert preview.img['src'] == comparison.select_one('img[slot=after]')['src']
