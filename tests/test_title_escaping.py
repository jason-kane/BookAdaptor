"""Titles with colons, commas, periods, and apostrophes stay whole wherever they're used."""
import json
import re
import subprocess
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote

import pytest
from flask import Flask, render_template_string

TITLE = "Test A. B: One of Two, Three's Four"
SOURCE = Path(__file__).resolve().parents[1] / 'src/artifact_editor'
PDF = f"/library/Some Author/{TITLE}/1/english/typography/chapter.pdf"


def javascript_calls(template, name):
    """The template's own calls to a script function, with the tag around each one."""
    text = (SOURCE / template).read_text()
    return re.findall(r'<wa-button onclick=.*?>|^ *' + name + r'\(.*?\);$', text, re.M)


def test_the_pdf_links_hold_an_apostrophe():
    calls = [call for call in javascript_calls('chapter/templates/text.html', 'latex_rerender_url')
             if 'chapter_pdf_url' in call]
    assert len(calls) == 2
    app, handlers = Flask(__name__), []

    class Page(HTMLParser):
        def handle_starttag(self, tag, attrs):
            handlers.extend(value for key, value in attrs if key == 'onclick')

    with app.test_request_context():
        for call in calls:
            shown = render_template_string(call, chapter_pdf_url=PDF).strip()
            if shown.startswith('<'):
                Page().feed(shown)
                shown = handlers.pop()
            literal = re.match(r'latex_rerender_url\(("(?:[^"\\]|\\.)*")', shown)
            assert json.loads(literal[1]).removesuffix('?t=') == PDF


@pytest.mark.parametrize('template', sorted(SOURCE.glob('*/templates/*.html')), ids=lambda path: path.name)
def test_links_in_scripts_are_written_as_json(template):
    """Autoescaping is for HTML: in a script it turns an apostrophe into &#39; and breaks the link."""
    text = template.read_text()
    scripts = re.findall(r'<script\b[^>]*>(.*?)</script>', text, re.S)
    scripts += re.findall(r'\bon[a-z]+="([^"]*)"', text)
    for script in scripts:
        for quoted in re.findall(r"""["']\{\{(.*?)\}\}""", script):
            if 'url' in quoted and 'static' not in quoted:
                assert 'tojson' in quoted, quoted


def test_an_image_address_reads_back_to_the_same_title():
    from artifact_editor.images.completions import completed_image, image_url
    title = TITLE + ' #1? 50% "Off" & More'
    address = image_url('Some Author', title, 3, 'english', 512, 7)
    assert not set(address) & set('"\'<>#?& ')
    assert [unquote(part) for part in address.split('/')[2:]] == [
        'Some Author', title, '3', 'english', 'images', '512', '7.png']
    done = completed_image({'author': 'Some Author', 'title': TITLE, 'chapter_number': 3, 'language': 'english'}, 7, 'a b')
    assert done['url'] == image_url('Some Author', TITLE, 3, 'english', 640, 7) + '?v=a+b'


def test_a_video_is_assembled_in_a_folder_with_the_title(tmp_path):
    from artifact_editor.tools import assemble_mp4
    folder = tmp_path / TITLE
    folder.mkdir()
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=red:s=64x64:r=24', '-frames:v', '12',
                    str(folder / 'image_%06d.png')], check=True)
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'sine=d=0.5', str(folder / 'a.wav')], check=True)
    assemble_mp4(24, str(folder), str(folder / 'a.wav'), str(folder / f'{TITLE}.mp4'), start_number=1)
    assert (folder / f'{TITLE}.mp4').stat().st_size
