"""Recover exact legacy page copies without treating story titles as headers."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from copy import deepcopy

spec = importlib.util.spec_from_file_location('embedded_pages', Path(__file__).parents[1] / 'src/artifact_editor/book/pages.py')
pages = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pages)


def setup(monkeypatch):
    author = SimpleNamespace(name='Author', pretty_name='The Author')
    book = SimpleNamespace(author=author, title='A Book', config={
        'title_page_delta': {'ops': [{'insert': 'A Book\nby\nThe Author\n\n'}]},
        'chapter_page_delta': {'ops': [{'insert': 'Chapter <CHAPTER NUMBER>\n<CHAPTER TITLE>\n\n'}]}})
    chapter = SimpleNamespace(author=author, title=book.title, number=2, chapter_title='Beginning')
    monkeypatch.setattr(pages, 'book_for', lambda _: book)
    return book, chapter


def body(text):
    return dict(section_type='chapter_text', typesetting_method='plain', ops=[{'insert': text, 'attributes': {'italic': True}}])


def test_single_work_does_not_recreate_blank_chapter_page(monkeypatch):
    book, chapter = setup(monkeypatch)
    book.config.update(SINGLE_CHAPTER=True, chapter_page_delta={'ops': [{'insert': '\n'}]})
    sections = [pages.template_section('chapter_page', book, chapter),
                pages.template_section('book_page', book, chapter), body('Poem.\n')]
    result = pages.prepare_sections(chapter, sections=sections)
    assert [s['section_type'] for s in result] == ['book_page', 'chapter_text']
    assert pages.prepare_sections(chapter, sections=result) == result


def test_chapter_page_switch_defaults_off_and_disables_custom_pages(monkeypatch):
    book, chapter = setup(monkeypatch)
    book.config = {'SINGLE_CHAPTER': True}
    result = pages.prepare_sections(chapter, delta={'ops': [{'insert': 'Poem.\n'}]})
    assert [s['section_type'] for s in result] == ['book_page', 'chapter_page', 'chapter_text']
    book.config['chapter_page_delta'] = {'ops': [{'insert': 'Custom heading\n'}]}
    assert 'chapter_page' in pages.enabled_pages(book, chapter)
    book.config['disable_chapter_page'] = True
    assert 'chapter_page' not in pages.enabled_pages(book, chapter)
    result = pages.prepare_sections(chapter, sections=result)
    assert [s['section_type'] for s in result] == ['book_page', 'chapter_text']


def test_exact_legacy_page_pair_is_not_duplicated(monkeypatch):
    book, chapter = setup(monkeypatch)
    original = [body('A Book\nby\nThe Author\n\nChapter 2\nBeginning\n\nThe story begins.\n')]
    before = deepcopy(original)
    result = pages.prepare_sections(chapter, sections=original)
    assert [s['section_type'] for s in result] == ['book_page', 'chapter_page', 'chapter_text']
    assert ''.join(op['insert'] for op in result[-1]['ops']) == 'The story begins.\n'
    assert result[-1]['ops'][0]['attributes']['italic'] is True
    assert pages.prepare_sections(chapter, sections=result) == result
    assert original == before


def test_repairs_an_already_prepended_pair(monkeypatch):
    book, chapter = setup(monkeypatch)
    sections = [pages.template_section(k, book, chapter) for k in ('book_page', 'chapter_page')]
    sections.append(body('A Book\nby\nThe Author\n\nChapter 2\nBeginning\n\nBody.'))
    result = pages.prepare_sections(chapter, sections=sections)
    assert len(result) == 3
    assert ''.join(op['insert'] for op in result[-1]['ops']) == 'Body.'


def test_partial_or_custom_headings_remain_story_text(monkeypatch):
    book, chapter = setup(monkeypatch)
    for text in ('A Book\nThe story begins.', 'Chapter 2\nBeginning\nStory.',
                 'A Book\nby\nThe Author\nChapter 2\nA custom title\nStory.'):
        result = pages.prepare_sections(chapter, sections=[body(text)])
        assert ''.join(op['insert'] for op in result[-1]['ops']) == text


def test_custom_explicit_pages_are_not_replaced(monkeypatch):
    book, chapter = setup(monkeypatch)
    sections = [dict(section_type='book_page', typesetting_method='plain', ops=[{'insert':'My custom front matter\n'}]),
                body('A Book\nby\nThe Author\nChapter 2\nBeginning\nStory.')]
    result = pages.recover_embedded_pages(sections, book, chapter)
    assert result == sections


def test_body_indentation_after_the_heading_pair_is_preserved(monkeypatch):
    book, chapter = setup(monkeypatch)
    source = body('A Book\nby\nThe Author\nChapter 2\nBeginning\n\n    Indented verse.\n')
    source['typesetting_method'] = 'verse'
    result = pages.prepare_sections(chapter, sections=[source])
    assert result[-1]['ops'][0]['insert'] == '    Indented verse.\n'


def test_raw_page_heading_with_standalone_by_is_classified(monkeypatch):
    book, chapter = setup(monkeypatch)
    result = pages.classify([{'insert':'A Book\nby\nThe Author\n\nChapter 2\nBeginning\n\nStory.\n'}], chapter)
    assert [s['section_type'] for s in result] == ['book_page', 'chapter_page', 'chapter_text']
    assert result[-1]['ops'][0]['insert'] == 'Story.\n'


def test_translator_credit_does_not_turn_front_matter_into_story(monkeypatch):
    _, chapter = setup(monkeypatch)
    original = [{'insert': 'A Book\nby The Author\nTranslated by\nJ. H. Stickney\n\nChapter 2\nBeginning\n\nStory.\n'}]
    result = pages.classify(original, chapter, method='plain')
    assert [s['section_type'] for s in result] == ['book_page', 'chapter_page', 'chapter_text']
    assert 'Translated by\nJ. H. Stickney' in ''.join(op['insert'] for op in result[0]['ops'])
    assert ''.join(op['insert'] for op in result[-1]['ops']) == 'Story.\n'


def test_existing_separate_credit_section_is_repaired_without_changing_text(monkeypatch):
    book, chapter = setup(monkeypatch)
    book.config = {}  # A translator configuration is not needed for an explicit credit.
    sections = [dict(section_type='book_page', typesetting_method='plain', template='', ops=[{'insert': 'A Book\nby The Author\n'}]),
                dict(body('Translated by\nJ. H. Stickney\n'), template=''),
                dict(section_type='chapter_page', typesetting_method='plain', template='', ops=[{'insert': 'Chapter 2\nBeginning\n'}]),
                body('Story.\n')]
    before = deepcopy(sections)
    result = pages.prepare_sections(chapter, sections=sections)
    assert [s['section_type'] for s in result] == ['book_page', 'chapter_page', 'chapter_text']
    text = lambda rows: ''.join(op['insert'] for s in rows for op in s['ops'])
    assert text(result) == text(before)
    assert sections == before
    assert pages.prepare_sections(chapter, sections=result) == result


def test_translator_words_in_story_remain_story(monkeypatch):
    book, chapter = setup(monkeypatch)
    book.config = {}
    sections = [dict(section_type='chapter_page', typesetting_method='plain', ops=[{'insert': 'Chapter 2\nBeginning\n'}]),
                body('Translated by\nA character in the story\n')]
    assert pages.prepare_sections(chapter, sections=sections) == sections
