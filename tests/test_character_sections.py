"""Character cards are a cheap shell whose sub-tabs load when first viewed."""
from types import SimpleNamespace

from bs4 import BeautifulSoup
from flask import Flask


def _render(monkeypatch, tmp_path, headers=None, **kwargs):
    import const
    import artifact_editor.characters.htmx as htmx
    monkeypatch.setattr(const, 'LIBRARY_DIR', str(tmp_path))
    monkeypatch.setattr(htmx, 'url_for', lambda endpoint, **kw: (
        f"/{endpoint}/{kw.get('section', '')}?whole_book={kw.get('whole_book', '')}"))
    monkeypatch.setattr(htmx, '_prepare_character', lambda chapter, character: character)
    chapter = SimpleNamespace(chapterdir='A/B/chapter/0001', author=SimpleNamespace(name='A'),
                              title='B', number=1, language='english', kwargs={})
    character = SimpleNamespace(tag='Hero', name='Hero')
    with Flask(__name__).test_request_context(headers=headers or {}):
        return BeautifulSoup(htmx.character_data(chapter, character, **kwargs), 'html.parser')


def test_card_renders_lazy_sub_tabs(monkeypatch, tmp_path):
    card = _render(monkeypatch, tmp_path, whole_book=True)
    group = card.select_one('[data-character-sections]')
    assert group['active'] == 'character-section-image'
    assert [tab.text for tab in group.select('wa-tab')] == ['Image', 'Reference Sheet', 'Design', 'Meta', 'Voice']
    loaders = group.select('wa-tab-panel > [hx-get]')
    assert [loader['hx-get'].split('/')[2].split('?')[0] for loader in loaders] == ['image', 'sheet', 'design', 'meta', 'voice']
    assert all(loader['hx-trigger'].startswith('intersect once, mouseenter once from:previous wa-tab[panel=character-section-') for loader in loaders)
    assert all(loader['hx-get'].endswith('whole_book=1') for loader in loaders)
    assert card.select_one('wa-textarea, wa-select, [data-character-image]') is None


def test_rerendered_card_keeps_viewed_sub_tab_and_scope(monkeypatch, tmp_path):
    card = _render(monkeypatch, tmp_path, headers={'X-Character-Section': 'voice', 'X-Character-Whole-Book': '1'})
    assert card.select_one('[data-character-sections]')['active'] == 'character-section-voice'
    assert card.select_one('[hx-get]')['hx-get'].endswith('whole_book=1')
    assert '"X-Character-Whole-Book": "1"' in card.select_one('[data-character-panel]')['hx-headers']
    # Full panel renders start on Image regardless of the requesting card.
    card = _render(monkeypatch, tmp_path, headers={'X-Character-Section': 'voice'}, active='image')
    assert card.select_one('[data-character-sections]')['active'] == 'character-section-image'


def test_sub_tab_panels_do_not_reuse_book_section_names(monkeypatch, tmp_path):
    card = _render(monkeypatch, tmp_path)
    names = [panel['name'] for panel in card.select('[data-character-sections] > wa-tab-panel')]
    assert names == [f'character-section-{key}' for key in ('image', 'sheet', 'design', 'meta', 'voice')]
