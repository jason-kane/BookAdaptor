"""Chapter headings retain their original source artwork on fresh imports."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import json
import sys

from bs4 import BeautifulSoup
from PIL import Image
import pytest

from artifact_editor.images import chapter_title, source, source_layout, source_motion
from test_chapter_title_pan import opening_page


@pytest.fixture
def chapter(tmp_path, monkeypatch):
    root = tmp_path / 'Author/Book/source'
    (root / 'images').mkdir(parents=True)
    opening_page().save(root / 'images/title.jpg')
    Image.new('RGB', (20, 20), 'white').save(root / 'images/enlarge.jpg')
    xml = BeautifulSoup('''<chapter><paragraph index="0" section_type="book_page">
        <image index="7" src="generated-book.png"/><phrase index="0" section_type="book_page" frames="50">Book</phrase>
        </paragraph><paragraph index="1" section_type="chapter_page">
        <phrase index="1" section_type="chapter_page" frames="25">Chapter 2</phrase>
        <phrase index="2" section_type="chapter_page" frames="50">The Powder of Life</phrase>
        </paragraph><paragraph index="2"><image index="0" src="story.png"/>
        <phrase index="3" section_type="chapter_text" frames="100">The story begins.</phrase></paragraph></chapter>''', 'xml')
    ch = SimpleNamespace(bookdir='Author/Book', chapter_title='The Powder of Life',
                         get_xml=lambda: xml, get_paragraph_dir=lambda i: f'Author/Book/paragraphs/{i}',
                         save_timeline=Mock(), save_image=Mock())
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path)))
    monkeypatch.setattr(source_motion, 'output_size', lambda *_: (160, 160))
    monkeypatch.setattr(source, 'output_size', lambda *_: (160, 160))
    monkeypatch.setattr(source_layout, 'output_size', lambda *_: (160, 160))
    # Load the pure timeline helper without booting the application package.
    spec = importlib.util.spec_from_file_location('artifact_editor.chapter.timeline',
        Path('src/artifact_editor/chapter/timeline.py'))
    timeline = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(timeline)
    monkeypatch.setitem(sys.modules, spec.name, timeline)
    return ch, root, xml


@pytest.mark.parametrize('placement', ['before', 'after', 'inside'])
def test_resolves_scan_at_exact_heading_and_not_its_enlarge_button(chapter, placement):
    ch, root, _ = chapter
    figure = '<div><img src="images/title.jpg"/></div><h5><a href="images/title.jpg"><img src="images/enlarge.jpg"/></a></h5>'
    heading = '<h2><a name="chap02"></a>Chapter II. The Powder of Life</h2>'
    if placement == 'inside':
        html = '<h2>The Powder of Life<img src="images/title.jpg"/></h2>'
    else:
        html = figure + '<hr/>' + heading if placement == 'before' else heading + figure
    (root / 'book.htm').write_text('<p>Previous body.</p>' + html + '<p>The story begins.</p>')
    assert chapter_title.chapter_title_source(ch) == 'images/title.jpg'


@pytest.mark.parametrize('html', [
    '<img src="images/title.jpg"/><p>Previous body.</p><h2>The Powder of Life</h2><p>Story.</p>',
    '<h2>A different chapter</h2><img src="images/title.jpg"/><p>Story.</p>',
    '<h2>The Powder of Life</h2><img src="https://example.com/title.jpg"/><p>Story.</p>',
    '<h2>The Powder of Life</h2><img src="../outside.jpg"/><p>Story.</p>',
])
def test_does_not_guess_from_unrelated_or_nonlocal_images(chapter, html):
    ch, root, _ = chapter
    (root / 'book.htm').write_text(html)
    assert chapter_title.chapter_title_source(ch) is None


def test_ambiguous_heading_artwork_is_not_guessed(chapter):
    ch, root, _ = chapter
    opening_page().save(root / 'images/other.jpg')
    (root / 'book.htm').write_text('<img src="images/title.jpg"/><h2>The Powder of Life</h2><img src="images/other.jpg"/>')
    assert chapter_title.chapter_title_source(ch) is None


def test_default_chapter_number_cannot_match_a_different_number(chapter):
    ch, root, _ = chapter
    ch.chapter_title = 'Chapter 2'
    (root / 'book.htm').write_text('<img src="images/title.jpg"/><h2>Chapter I</h2><p>Story.</p>')
    assert chapter_title.chapter_title_source(ch) is None


def test_fresh_import_adds_title_source_slot_before_first_title_phrase(chapter):
    ch, root, xml = chapter
    (root / 'book.htm').write_text('<img src="images/title.jpg"/><h2>The Powder of Life</h2><p>Story.</p>')
    before = [str(p) for p in xml.find_all('phrase')]
    original = (root / 'images/title.jpg').read_bytes()
    assert chapter_title.prepare_chapter_title_source(ch)
    image = xml.find('image', index='8')
    assert image.find_next('phrase')['index'] == '1'
    assert image['source_image'] == 'images/title.jpg'
    assert image['workflow_image_template'] == 'source.chapter'
    assert image['frames'] == '75'
    assert image['do_not_animate'] == '1'
    assert source_motion.active_motion(image)
    assert json.loads(image['auto_chapter_title_pan'])['box'][3] < 270
    assert xml.find('image', index='7')['frames'] == '50'
    assert xml.find('image', index='0')['src'] == 'story.png'
    assert [str(p) for p in xml.find_all('phrase')] == before
    assert (root / 'images/title.jpg').read_bytes() == original
    assert ch.save_timeline.called  # A source selection can only update a persisted image.
    assert not chapter_title.prepare_chapter_title_source(ch)
    assert len(xml.find_all('image')) == 3


def test_existing_title_selection_is_preserved(chapter):
    ch, root, xml = chapter
    (root / 'book.htm').write_text('<img src="images/title.jpg"/><h2>The Powder of Life</h2>')
    title = xml.find('phrase', index='1')
    title.insert_before(xml.new_tag('image', index='8', src='manual.png'))
    assert not chapter_title.prepare_chapter_title_source(ch)
    assert xml.find('image', index='8')['src'] == 'manual.png'
    ch.save_timeline.assert_not_called()


def test_explicit_imported_title_marker_reuses_its_slot_and_gets_title_framing(chapter):
    ch, _, xml = chapter
    image = xml.new_tag('image', index='8', source_image='images/title.jpg',
                        auto_chapter_title_source='images/title.jpg',
                        workflow_image_template='source.chapter', src='unframed.png')
    xml.find('phrase', index='1').insert_before(image)
    assert chapter_title.prepare_chapter_title_source(ch)
    assert source_motion.active_motion(image)
    assert image['do_not_animate'] == '1'
    assert len(xml.find_all('image')) == 3


def test_source_preparation_restores_title_even_without_pan_opt_in(chapter, monkeypatch):
    from artifact_editor.book import pages
    ch, root, xml = chapter
    (root / 'book.htm').write_text('<img src="images/title.jpg"/><h2>The Powder of Life</h2><p>Story.</p>')
    monkeypatch.setattr(pages, 'book_for', lambda _: SimpleNamespace(config={}))
    source_layout.prepare_chapter_sources(ch)
    assert xml.find('image', index='8')['source_image'] == 'images/title.jpg'
    assert xml.find('image', index='8')['do_not_animate'] == '1'


def test_scan_without_body_separator_uses_source_layout_without_ai_animation(chapter):
    ch, root, xml = chapter
    Image.new('RGB', (600, 600), 'darkred').save(root / 'images/title.jpg')
    (root / 'book.htm').write_text('<h2>The Powder of Life</h2><img src="images/title.jpg"/><p>Story.</p>')
    assert chapter_title.prepare_chapter_title_source(ch)
    image = xml.find('image', index='8')
    assert image['workflow_image_template'] == 'source.chapter'
    assert image['do_not_animate'] == '1'
    assert not image.get('animated_src')


def test_title_pan_targets_chapter_title_even_when_book_cover_precedes_it(chapter, monkeypatch):
    from artifact_editor.book import pages
    ch, root, xml = chapter
    (root / 'book.htm').write_text('<img src="images/title.jpg"/><h2>The Powder of Life</h2><p>Story.</p>')
    assert chapter_title.prepare_chapter_title_source(ch)
    Image.new('RGB', (600, 600), 'blue').save(root / 'images/cover.jpg')
    cover = xml.find('image', index='7')
    cover['source_image'] = 'images/cover.jpg'
    cover['workflow_image_template'] = 'source.chapter'
    before = str(cover)
    monkeypatch.setattr(pages, 'book_for', lambda _: SimpleNamespace(config={chapter_title.SETTING: True}))
    assert not chapter_title.prepare_chapter_title(ch)
    assert str(cover) == before
