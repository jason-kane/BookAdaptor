"""The card and image route agree about existing chapter and shared references."""
import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from bs4 import BeautifulSoup


def test_character_card_displays_resolved_files_without_an_asset_id(tmp_path, monkeypatch):
    import const
    import artifact_editor.characters.htmx as htmx
    from artifact_editor.characters.references import reference_image_file
    monkeypatch.setattr(const, 'LIBRARY_DIR', str(tmp_path))
    def url_for(endpoint, **kw):
        if endpoint.endswith('.reference_image'):
            return '/reference.png'
        return '/other'
    monkeypatch.setattr(htmx, 'url_for', url_for)
    monkeypatch.setattr(htmx, 'render_template', lambda *args, **kw: '')
    monkeypatch.setattr(htmx, 'websocket_url', lambda: '/ws')
    chapterdir = 'Author/Book/chapter/0002'
    chapter = SimpleNamespace(chapterdir=chapterdir, author=SimpleNamespace(name='Author'), title='Book',
                              number=2, language='english', kwargs={})
    character = SimpleNamespace(reference_asset_id=None, get=lambda key, default=None: default)
    def render():
        return BeautifulSoup(htmx.headshot(character, chapter, 'Hero'), 'html.parser')
    assert render().select_one('img') is None
    shared = tmp_path / 'Author/Book/characters/Hero.png'
    shared.parent.mkdir(parents=True)
    shared.write_bytes(b'image')
    assert reference_image_file(tmp_path / chapterdir, 'Hero') == shared
    card = render()
    assert card.select_one('img')['src'].startswith('/reference.png?')
    assert card.select_one('wa-button').text.strip() == 'Regenerate Image'
    shared.unlink()
    local = tmp_path / chapterdir / 'characters/Hero.png'
    local.parent.mkdir(parents=True)
    local.write_bytes(b'image')
    assert render().select_one('img') is not None


def test_timeline_headshot_uses_characters_tab_art_across_chapters(tmp_path, monkeypatch):
    import io
    import const
    from flask import Flask, g
    from PIL import Image
    from artifact_editor.characters import views

    monkeypatch.setattr(const, 'LIBRARY_DIR', str(tmp_path))
    book = tmp_path / 'Author/Book'
    for folder in ('characters', 'chapter/0001/characters', 'chapter/0002/characters'):
        (book / folder).mkdir(parents=True)
    Image.new('RGB', (80, 80), 'red').save(book / 'characters/Hero.png')
    reference = Image.new('RGB', (200, 300), 'white')
    reference.paste('blue', (80, 60, 120, 115))
    reference.paste('green', (50, 120, 150, 290))
    reference.save(book / 'chapter/0001/characters/Hero.png')
    app = Flask(__name__)
    with app.test_request_context():
        g.chapter = SimpleNamespace(bookdir='Author/Book', chapterdir='Author/Book/chapter/0002')
        response = views.headshot('Hero')
        response.direct_passthrough = False
        with Image.open(io.BytesIO(response.data)) as thumbnail:
            assert thumbnail.size == (160, 160)
            assert thumbnail.getpixel((80, 80)) == (0, 0, 255)
        # An editor can still show a chapter-specific costume.
        local = book / 'chapter/0002/characters/Hero.png'
        Image.new('RGB', (200, 300), 'yellow').save(local)
        with views.reference_image('Hero') as full:
            full.direct_passthrough = False
            assert full.data == local.read_bytes()
        again = views.headshot('Hero')
        again.direct_passthrough = False
        assert again.data == response.data


def test_generated_reference_is_registered_and_linked_without_overwriting_character(tmp_path, monkeypatch):
    import const
    from PIL import Image
    from artifact_editor.characters import characters
    from artifact_editor.db.models import Character, MediaAsset
    from uuid import uuid4
    from contextlib import contextmanager
    monkeypatch.setattr(const, 'LIBRARY_DIR', str(tmp_path))
    path = tmp_path / 'Author/Book/chapter/0001/characters/Hero.png'
    path.parent.mkdir(parents=True)
    Image.new('RGB', (24, 32), 'red').save(path)
    book_id = uuid4()
    character = Character(book_id=book_id, tag='Hero', name='Hero', description='Preserved', attributes={'note': 'keep'})
    assets = []
    class DB:
        def scalar(self, query):
            entity = query.column_descriptions[0]['entity']
            return character if entity is Character else (assets[-1] if assets else None)
        def add(self, asset):
            asset.id = uuid4()
            assets.append(asset)
        def flush(self): pass
        def commit(self): pass
    @contextmanager
    def fake_session(*args, **kwargs):
        yield DB()
    monkeypatch.setattr(characters, 'Session', fake_session)
    monkeypatch.setattr(characters.session, 'get_engine', lambda: None)
    monkeypatch.setattr(characters, '_book_id_for', lambda *_: book_id)
    first = characters.register_character_reference(object(), 'Hero', str(path))
    assert character.reference_asset_id == first == assets[0].id
    assert assets[0].path == path.relative_to(tmp_path).as_posix()
    assert (assets[0].width, assets[0].height, assets[0].revision) == (24, 32, 1)
    assert character.description == 'Preserved' and character.attributes['note'] == 'keep'
    assert characters.register_character_reference(object(), 'Hero', str(path)) == first
    Image.new('RGB', (24, 32), 'blue').save(path)
    second = characters.register_character_reference(object(), 'Hero', str(path))
    assert second != first and assets[-1].revision == 2
    assert character.reference_asset_id == second
