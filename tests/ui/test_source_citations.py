from bs4 import BeautifulSoup
from artifact_editor.book import source


def test_source_citation_forms_save_and_reload_images_and_audio(book_ui, tmp_path):
    ui = book_ui
    ui.scope['__package__'] = 'artifact_editor.book'
    ui.book.author = ui.scope['Author'].return_value
    for name in ('images/art.png', 'audio/Reader/chapter_1.wav'):
        path = tmp_path / 'source' / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    soup = BeautifulSoup(ui.client.get(ui.url + '/source').text, 'html.parser')
    forms = soup.select('details.source-citation form')
    assert len(forms) == 2
    for form in forms:
        name = form.select_one('input[name=file]')['value']
        assert {field['name'] for field in form.select('wa-input')} == {key for key, _ in source.citation_fields(name)}
        assert form['hx-target'] == 'closest .source-citation'
    assert len(soup.select('wa-checkbox[name=show_citation]')) == 1
    audio_form = forms[0]
    assert audio_form.select_one('wa-input[name=duration]')
    assert audio_form.select_one('wa-textarea[name=cast]')
    assert not audio_form.select('wa-input[name=source_width], wa-input[name=source_height]')
    response = ui.client.post(ui.url + '/source/citation', data={
        'file': 'audio/Reader/chapter_1.wav', 'duration': '12:34', 'source_width': 'ignored',
        'cast': 'Narrator: <Reader & Co.>\nTip: Another Reader'})
    assert 'Citation saved.' in response.text
    assert source.citation(ui.book, 'audio/Reader/chapter_1.wav')['duration'] == '12:34'
    assert 'source_width' not in source.citation(ui.book, 'audio/Reader/chapter_1.wav')
    soup = BeautifulSoup(ui.client.get(ui.url + '/source').text, 'html.parser')
    assert soup.select_one('wa-input[name=duration]')['value'] == '12:34'
    assert soup.select_one('wa-textarea[name=cast]')['value'] == 'Narrator: <Reader & Co.>\nTip: Another Reader'
    assert len(source.citation(ui.book, 'audio/Reader/chapter_1.wav')['cast']) == 2
    values = {'file': 'images/art.png', 'artist': '<Artist & Co.>', 'show_citation': 'true'}
    response = ui.client.post(ui.url + '/source/citation', data=values)
    assert 'Citation saved.' in response.text
    assert '<Artist & Co.>' not in response.text
    soup = BeautifulSoup(ui.client.get(ui.url + '/source').text, 'html.parser')
    assert soup.select_one('wa-input[name=artist][value]')['value'] == ''  # audio remains independent
    image_form = soup.select('details.source-citation form')[1]
    assert image_form.select_one('wa-input[name=artist]')['value'] == '<Artist & Co.>'
    assert image_form.select_one('wa-checkbox').has_attr('checked')
    ui.client.post(ui.url + '/source/citation', data={'file': 'images/art.png', 'artist': 'Changed'})
    assert source.citation(ui.book, 'images/art.png')['show_citation'] is False
    response = ui.client.post(ui.url + '/source/citation', data={'file': '../outside.png'})
    assert 'role="alert"' in response.text


def test_source_audio_url_submission_uses_background_import(book_ui, monkeypatch):
    from unittest.mock import Mock
    from artifact_editor.book import librivox
    ui = book_ui
    ui.scope['__package__'] = 'artifact_editor.book'
    ui.book.author = ui.scope['Author'].return_value
    enqueue = Mock(return_value='test-job')
    monkeypatch.setattr(librivox, 'enqueue_import', enqueue)
    url = 'https://librivox.org/story/'
    response = ui.client.post(ui.url + '/source', data={'kind': 'audio', 'librivox_url': url})
    assert 'LibriVox import queued' in response.text
    enqueue.assert_called_once_with(ui.book, url, '')
    soup = BeautifulSoup(response.text, 'html.parser')
    field = soup.select_one('wa-input[name=librivox_url]')
    assert field['value'] == url and not field.has_attr('disabled')
    assert soup.select_one('wa-select[name=kind]')['value'] == 'audio'
    enqueue.reset_mock()
    response = ui.client.post(ui.url + '/source', data={'kind': 'audio', 'librivox_url': url, 'chapter': '1'})
    assert 'Leave Chapter number empty' in response.text
    enqueue.assert_not_called()


def test_source_import_status_polls_only_while_active(book_ui, monkeypatch):
    from artifact_editor.book import librivox
    ui = book_ui
    ui.scope['__package__'] = 'artifact_editor.book'
    ui.book.author = ui.scope['Author'].return_value
    for state in ('queued', 'running', 'complete', 'failed'):
        monkeypatch.setattr(librivox, 'import_status', lambda *args: {'state': state})
        soup = BeautifulSoup(ui.client.get(ui.url + '/source').text, 'html.parser')
        assert soup.select_one('#book-source-loader').has_attr('hx-trigger') == (state in ('queued', 'running'))
