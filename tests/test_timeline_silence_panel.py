"""Silence panels show a compact duration before their editing controls."""
from pathlib import Path
from types import SimpleNamespace

from bs4 import BeautifulSoup
from flask import Flask, render_template


def test_silence_grip_precedes_timer_and_summary_precedes_duration_controls():
    templates = Path(__file__).resolve().parents[1] / 'src/artifact_editor/chapter/templates'
    app = Flask(__name__, template_folder=str(templates))
    app.jinja_env.globals['url_for'] = lambda *args, **kwargs: '/silence'
    with app.app_context():
        html = render_template('chapter_timeline_silence.html',
            chapter=SimpleNamespace(kwargs={}), timing=None,
            silence={'index': '7', 'duration': '0.5'})
        editor = render_template('chapter_timeline_silence_controls.html',
            chapter=SimpleNamespace(kwargs={}), silence={'index': '7', 'duration': '0.5'})
    panel = BeautifulSoup(html, 'html.parser').select_one('#timeline-silence-7')
    heading = panel.select_one('.chapter-silence-heading')
    assert heading is not None
    assert [child.get('class', [None])[0] for child in heading.find_all(recursive=False)] == [
        'chapter-silence-drag-handle', 'chapter-timeline-timing']
    assert heading.select_one('[draggable=true]') is not None
    summary = panel.select_one('button.chapter-silence-summary')
    assert summary.text.strip() == '0.500 Seconds of Silence'
    controls = panel.select_one('.chapter-silence-control')
    assert summary.find_next_sibling() is controls
    assert summary['aria-controls'] == controls['id']
    assert controls['data-silence-editor-url'] == '/silence'
    assert controls.select_one('wa-slider') is None
    assert BeautifulSoup(editor, 'html.parser').select_one('wa-slider')['value'] == '0.5'
