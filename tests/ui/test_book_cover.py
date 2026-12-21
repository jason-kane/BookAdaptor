"""Exercise the book editor and PNG publication with a disposable library."""
from io import BytesIO
import json
from pathlib import Path

from bs4 import BeautifulSoup
from PIL import Image
import pytest


def artwork():
    data = BytesIO()
    Image.new('RGB', (24, 32), 'red').save(data, format='JPEG')
    data.seek(0)
    return data


def test_cover_upload_preview_and_toggle(book_ui):
    ui = book_ui
    path = Path(ui.book.bookdir) / 'cover.png'
    page = BeautifulSoup(ui.client.get(ui.url + '/').data, 'html.parser')
    assert page.select_one('wa-tab[panel="cover"]').text == 'Cover'
    assert page.select_one('#cover-style').has_attr('disabled')
    assert ui.client.post(ui.url + '/cover', data={'enabled': 'true'}).status_code == 400
    result = ui.client.post(ui.url + '/cover', data={
        'image': (artwork(), '../bad.jpg'), 'enabled': 'true'})
    assert result.status_code == 200 and result.json['enabled']
    with Image.open(path) as image:
        assert image.format == 'PNG' and image.size == (24, 32)
    assert ui.book.config['krea2_cover_style'] is True
    page = BeautifulSoup(ui.client.get(ui.url + '/').data, 'html.parser')
    assert page.select_one('#cover-style').has_attr('checked')
    assert page.select_one('#book-cover')['data-version'] == result.json['version']
    assert page.select_one('#book-cover img')['src'] == '/library.book_cover'
    result2 = ui.client.post(ui.url + '/cover', data={'enabled': 'false'})
    assert result2.json == dict(enabled=False, version=result.json['version'])
    assert ui.book.config['krea2_cover_style'] is False


def test_source_cover_is_independent_copy(book_ui):
    ui = book_ui
    root = Path(ui.book.bookdir)
    image = root / 'source/images/cover.jpg'
    image.parent.mkdir(parents=True)
    image.write_bytes(artwork().read())
    assert ui.client.post(ui.url + '/cover', data={'source': 'images/cover.jpg'}).status_code == 200
    image.unlink()
    with Image.open(root / 'cover.png') as saved:
        assert saved.size == (24, 32)


@pytest.mark.parametrize('key', ['invalid', 'escape', 'oversize', 'both'])
def test_bad_cover_preserves_existing(book_ui, key):
    root = Path(book_ui.book.bookdir)
    cover = root / 'cover.png'
    cover.write_bytes(artwork().read())
    original = cover.read_bytes()
    data = {'enabled': 'true'}
    if key == 'invalid':
        data['image'] = (BytesIO(b'bad'), 'fake.png')
    elif key == 'escape':
        data['source'] = '../cover.png'
    elif key == 'oversize':
        data['image'] = (BytesIO(bytes(21 * 1024 * 1024)), 'big.png')
    else:
        data.update(image=(artwork(), 'image.jpg'), source='images/cover.jpg')
    assert book_ui.client.post(book_ui.url + '/cover', data=data).status_code in (400, 413)
    assert cover.read_bytes() == original
    book_ui.book.save_config.assert_not_called()


def test_cover_queue_returns_job_and_rejects_empty_render(book_ui, monkeypatch):
    from artifact_editor.book import cover_generation
    ui = book_ui
    url = ui.url + '/cover/generate'
    assert ui.client.post(url, data={'operation': 'render', 'description': ' '}).status_code == 400
    assert ui.client.post(url, data={'operation': 'describe'}).status_code == 400
    assert ui.client.post(url, data={'operation': 'letter', 'cover_title': ' '}).status_code == 400
    monkeypatch.setattr(cover_generation, 'enqueue',
                        lambda client, book, options, upload: {'job_id': 'job1', 'state': 'queued'})
    response = ui.client.post(url, data={'operation': 'describe'})
    assert response.status_code == 202 and response.json['job_id'] == 'job1'
    page = BeautifulSoup(ui.client.get(ui.url + '/').data, 'html.parser')
    assert '/book-cover-ws?' in page.select_one('#book-cover')['data-live']
    assert page.select_one('[data-description]') and page.select_one('[data-render]')
    assert page.select_one('[data-cover-title]') and page.select_one('[data-cover-author]')
    assert page.select_one('[data-letter]').has_attr('disabled')


def test_cover_comparison_matches_saved_plain_and_lettered_versions(book_ui):
    ui = book_ui
    root = Path(ui.book.bookdir)
    images = root / 'source/images'
    images.mkdir(parents=True, exist_ok=True)
    stem = 'cover-' + 'a' * 32
    plain = 'images/' + stem + '.png'
    lettered = 'images/' + stem + '-lettered-' + 'b' * 32 + '.png'
    Image.new('RGB', (32, 32), 'blue').save(root / 'source' / plain)
    Image.new('RGB', (32, 32), 'red').save(root / 'source' / lettered)

    def previews():
        page = BeautifulSoup(ui.client.get(ui.url + '/').data, 'html.parser')
        assert page.select_one('#book-cover wa-comparison img[slot="before"]')
        assert page.select_one('#book-cover wa-comparison img[slot="after"]')
        return json.loads(page.select_one('#book-cover')['data-previews'])

    assert ui.client.post(ui.url + '/cover', data={'source': plain}).status_code == 200
    assert previews() == dict(saved=dict(plain='', lettered=lettered),
                              originals={lettered: plain}, latest={plain: lettered})
    assert ui.client.post(ui.url + '/cover', data={'source': lettered}).status_code == 200
    assert previews()['saved'] == dict(plain=plain, lettered='')
    assert ui.client.post(ui.url + '/cover', data={'image': (artwork(), 'other.jpg')}).status_code == 200
    assert not previews()['saved']
