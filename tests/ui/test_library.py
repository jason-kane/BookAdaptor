"""Library navigation and media use disposable files, never installed books."""
import pytest
from bs4 import BeautifulSoup


def test_library_inventory_excludes_internal_and_hidden_directories(library_ui):
    ui = library_ui
    for name in ('Z Author', 'A Author', '.hidden', 'home', 'active', 'lost+found', 'global_characters', 'Theater'):
        (ui.root / name).mkdir()
    (ui.root / 'notes.txt').touch()
    response = ui.client.get('/library/')
    assert response.status_code == 200
    assert [c.args[0] for c in ui.scope['Author'].call_args_list] == ['A Author', 'Z Author']
    assert [n.text.strip() for n in BeautifulSoup(response.data, 'html.parser').select('h2 a')] == ['A Author', 'Z Author']


def test_book_cards_navigate_to_book_and_request_cover(library_ui):
    from types import SimpleNamespace
    author = SimpleNamespace(name='Writer', pretty_name='Writer', books=[SimpleNamespace(title='A Book')], inventory_books=lambda: None)
    library_ui.scope['Author'].return_value = author
    library_ui.scope['Author'].side_effect = None
    (library_ui.root / 'Writer/A Book').mkdir(parents=True)
    response = library_ui.client.get('/library/')
    soup = BeautifulSoup(response.data, 'html.parser')
    assert soup.select_one('.library-book a')['href'] == '/library.book.table_of_contents?author=Writer&title=A Book'
    assert soup.select_one('img')['src'] == '/library.book_cover?author=Writer&title=A Book'


def test_add_author_persists_and_rejects_duplicate_or_missing_name(library_ui):
    client = library_ui.client
    assert client.post('/library/author/add').status_code == 400
    assert client.post('/library/author/add', data={'author_name': 'New Writer'}).status_code == 200
    assert (library_ui.root / 'New Writer').is_dir()
    assert client.post('/library/author/add', data={'author_name': 'New Writer'}).status_code == 400


def test_add_author_form_opens_new_or_existing_author(library_ui):
    client = library_ui.client
    client.application.add_url_rule(
        '/library/<author>/', endpoint='library.author.author_base',
        view_func=lambda author: author,
    )
    headers = {'HX-Request': 'true'}
    for message in ('created', 'already exists'):
        response = client.post('/library/author/add',
                               data={'author_name': ' New Writer '}, headers=headers)
        assert response.status_code == 200
        assert response.get_data(as_text=True) == f'Author New Writer {message}'
        assert response.headers['HX-Redirect'] == '/library/New%20Writer/'
    assert (library_ui.root / 'New Writer').is_dir()


@pytest.mark.parametrize('fallback', [False, True])
def test_book_cover_serves_existing_or_copies_first_chapter_cover(library_ui, fallback):
    folder = library_ui.root / 'Writer/Book'
    source = folder / ('chapter/0001/cover.png' if fallback else 'cover.png')
    source.parent.mkdir(parents=True)
    source.write_bytes(b'cover bytes')
    response = library_ui.client.get('/library/Writer/Book/cover.png')
    assert response.status_code == 200 and response.data == b'cover bytes'
    assert source.read_bytes() == b'cover bytes'
    assert (folder / 'cover.png').exists() is (not fallback)


@pytest.mark.parametrize('fallback', [False, True])
def test_chapter_cover_serves_existing_or_first_paragraph_image(library_ui, fallback):
    folder = library_ui.root / 'Writer/Book/chapter/0001'
    source = folder / ('paragraphs/000000/img-1.png' if fallback else 'cover.png')
    source.parent.mkdir(parents=True)
    source.write_bytes(b'chapter cover')
    response = library_ui.client.get('/library/Writer/Book/0001/cover.png')
    assert response.status_code == 200 and response.data == b'chapter cover'
    assert source.read_bytes() == b'chapter cover'
    assert (folder / 'cover.png').exists() is (not fallback)


def test_missing_chapter_cover_directory_returns_404(library_ui):
    library_ui.scope['tools'].get_chapterdir = lambda *args: None
    assert library_ui.client.get('/library/Writer/Book/1/cover.png').status_code == 404


def test_sound_preview_serves_audio_and_reports_missing_file(library_ui):
    sounds = library_ui.root / 'sounds'
    sounds.mkdir()
    (sounds / 'voice.wav').write_bytes(b'RIFF')
    assert library_ui.client.get('/library/sounds/voice.wav').data == b'RIFF'
    assert library_ui.client.get('/library/sounds/missing.wav').status_code == 404


def test_book_cover_uses_selected_first_frame_without_saving_cover(library_ui, monkeypatch):
    monkeypatch.setenv('CHAPTER_STORAGE', 'xml')
    chapter = library_ui.root / 'Writer/Book/chapter/0001'
    paragraph = chapter / 'paragraphs/000002'
    paragraph.mkdir(parents=True)
    (chapter / 'book.xml').write_text(
        '<chapter><paragraph index="2"><image index="9" src="selected.png"/></paragraph></chapter>')
    (paragraph / 'selected.png').write_bytes(b'selected first frame')
    (paragraph / 'img-1.png').write_bytes(b'older candidate')
    response = library_ui.client.get('/library/Writer/Book/cover.png')
    assert response.data == b'selected first frame'
    assert not (chapter / 'cover.png').exists()


def test_book_cover_finds_frame_in_later_chapter(library_ui, monkeypatch):
    monkeypatch.setenv('CHAPTER_STORAGE', 'xml')
    book = library_ui.root / 'Writer/Book'
    (book / 'chapter/0001').mkdir(parents=True)
    image = book / 'chapter/0002/paragraphs/000003/img-1.png'
    image.parent.mkdir(parents=True)
    image.write_bytes(b'available frame')
    assert library_ui.client.get('/library/Writer/Book/cover.png').data == b'available frame'


def test_book_cover_without_images_keeps_placeholder(library_ui, monkeypatch):
    monkeypatch.setenv('CHAPTER_STORAGE', 'xml')
    (library_ui.root / 'Writer/Book/chapter/0001').mkdir(parents=True)
    library_ui.scope['send_from_directory'] = lambda directory, filename: filename
    response = library_ui.client.get('/library/Writer/Book/cover.png')
    assert response.data == b'placeholder_cover.png'


def test_chapter_cover_tracks_book_number_title_and_manual_thumbnail(library_ui, monkeypatch):
    from artifact_editor import config
    from artifact_editor.book import chapter_covers
    from PIL import Image
    book = library_ui.root / 'Writer/Book'
    chapter = book / 'chapter/0012'
    frames = chapter / 'paragraphs/000000'
    frames.mkdir(parents=True)
    cover = book / 'cover.png'
    Image.new('RGB', (240, 240), 'green').save(cover)
    original = cover.read_bytes()
    frame = frames / 'img1.png'
    Image.new('RGB', (240, 240), 'red').save(frame)
    cached = chapter / 'cover.png'
    cached.write_bytes(frame.read_bytes())
    settings = {}
    monkeypatch.setattr(config, 'get_config', lambda name:
                        settings if name == 'Writer/Book' else {'chapter_title': 'Le château'})
    url = '/library/Writer/Book/0012/cover.png'
    response = library_ui.client.get(url)
    assert response.data == chapter_covers.labelled_png(cover, 'Chapter 12')
    assert response.data != chapter_covers.labelled_png(cover, 'Chapter 1')
    assert library_ui.client.get(url, headers={'If-None-Match': response.headers['ETag']}).status_code == 304
    settings['vignette_chapters'] = True
    art = chapter / 'vignette.png'
    Image.new('RGB', (240, 240), 'blue').save(art)
    assert library_ui.client.get(url).data == chapter_covers.labelled_png(art, 'Le château')
    settings['vignette_chapters'] = False
    assert library_ui.client.get(url).data == response.data
    assert cached.read_bytes() == frame.read_bytes() and cover.read_bytes() == original
    cached.write_bytes(b'manual thumbnail')
    assert library_ui.client.get(url).data == b'manual thumbnail'
