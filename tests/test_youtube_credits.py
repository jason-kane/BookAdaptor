"""Publishing credits stay complete without inventing missing metadata."""
import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace, ModuleType

spec = importlib.util.spec_from_file_location('youtube_credits',
    Path(__file__).resolve().parents[1] / 'src/artifact_editor/publish/youtube/credits.py')
credits = importlib.util.module_from_spec(spec)
spec.loader.exec_module(credits)


def test_metadata_uses_known_fields_and_never_bibliography_as_text_source():
    result = credits.book_credits({'translator': 'Jane', 'illustrator': 'John',
        'publication_year': '1890', 'publisher': 'Press', 'source_url': 'https://text.example',
        'bibliography_source': 'https://catalog.example'}, 'Author')
    for value in ('Author: Author', 'Translator: Jane', 'Original illustrator: John',
                  'Publication date: 1890', 'Original publisher: Press',
                  'Text source URL: https://text.example'):
        assert value in result
    assert 'catalog.example' not in result
    assert 'Translator:' not in credits.book_credits({}, 'Author')


def test_gutenberg_acknowledgment_follows_the_books_text_source():
    url = 'https://www.gutenberg.org/ebooks/1279'
    book = credits.book_credits({'text_source_url': url}, 'Robert Burns')
    cast = 'Cast:\nNarrator: Mariquita'
    old = f'My notes\n\nBook credits:\nAuthor: Robert Burns\nText source URL: {url}'
    saved = credits.append_credits(old, [book, cast], sounds='Flute')
    assert saved == ('My notes\n\nBook credits:\nAuthor: Robert Burns\n'
                     'With gratitude and appreciation to Project Gutenberg for providing the text. '
                     f'{url}\n\n{cast}\n\nSound effects:\nFlute')
    assert credits.append_credits(saved, [book, cast], sounds='Flute') == saved
    assert 'Project Gutenberg' in credits.book_credits({'source_url': 'https://gutenberg.org/ebooks/1'}, 'A')
    other = credits.book_credits({'text_source_url': 'https://gutenberg.org.example/ebooks/1279',
                                  'bibliography_source': url}, 'Robert Burns')
    replaced = credits.append_credits(saved, [other, cast], sounds='Flute')
    assert 'Project Gutenberg' not in replaced and url not in replaced


def test_append_preserves_edits_and_does_not_duplicate_sections():
    result = credits.append_credits('My notes', ['Cast:\nNarrator: Jane', ''])
    assert result.startswith('My notes\n\n')
    assert credits.append_credits(result, ['Cast:\nNarrator: Jane']) == result


def test_cast_only_includes_chapter_speakers_and_matches_recorded_roles(monkeypatch, tmp_path):
    catalog = {
        'hero': {'name': 'Hero', 'tts_engine': 'source:Drama'},
        'narrator': {'name': 'Narrator', 'tts_engine': 'source:Drama'},
        'silent': {'name': 'Silent', 'has_voice': False},
        'visual': {'name': 'Visual only', 'tts_engine': 'kokoro'},
        'elsewhere': {'name': 'Other chapter', 'has_voice': True},
        'ai': {'name': 'AI', 'tts_engine': 'kokoro', 'voices': [
            {'id': 'af_heart', 'strength': 100}, {'id': 'am_adam', 'strength': 0}]},
        'eleven': {'name': 'Eleven', 'tts_engine': 'elevenlabs', 'elevenlabs_voice_id': 'voice123'},
    }
    directory = tmp_path / 'Book/source/audio/Drama'
    directory.mkdir(parents=True)
    (directory / '001.mp3').touch()
    modules = {
        'const': SimpleNamespace(LIBRARY_DIR=str(tmp_path)),
        'artifact_editor.characters.characters': SimpleNamespace(get_book_catalog=lambda _: catalog),
        'artifact_editor.characters.appearance_counts': SimpleNamespace(appearance_counts=lambda _: {
            tag: {'audio': 1} for tag in ('hero', 'narrator', 'silent', 'ai', 'eleven')}),
        'artifact_editor.characters.voices': SimpleNamespace(KOKORO_VOICES={'af_heart': {'name': 'Heart'}}),
        'artifact_editor.book.source': SimpleNamespace(AUDIO_EXTENSIONS={'.mp3'},
            recording_chapter=lambda *_: 1, citation=lambda *_: {
            'artist': 'Ensemble', 'location': 'https://recording.example',
            'cast': [{'character': 'Hero', 'performer': 'Jane'},
                     {'character': 'Narrator', 'performer': 'John'}]}),
    }
    for key, value in modules.items():
        monkeypatch.setitem(sys.modules, key, value)
    monkeypatch.setattr(credits, 'elevenlabs_names', lambda: {'voice123': 'Jane AI'})
    result = credits.cast_credits(SimpleNamespace(bookdir='Book', number=1))
    assert 'Hero: Jane — https://recording.example' in result
    assert 'Narrator: John — https://recording.example' in result
    assert 'Silent:' not in result
    assert 'Visual only:' not in result
    assert 'Other chapter:' not in result
    assert 'AI: Kokoro: Heart — https://' in result
    assert 'am_adam' not in result
    assert 'Eleven: ElevenLabs: Jane AI — https://elevenlabs.io' in result
    assert 'Ensemble' not in result


def test_saved_cast_is_replaced_and_empty_cast_removes_previous_speakers():
    description = 'My notes\n\nCast:\nSilent: No spoken voice\nHero: Old voice\n\nSound effects:\nBirds'
    result = credits.append_credits(description, ['Cast:\nHero: Jane'])
    assert 'Silent:' not in result and 'Old voice' not in result
    assert 'Sound effects:\nBirds' in result
    assert result.count('Cast:') == 1
    assert 'Cast:' not in credits.append_credits(result, [''])


def test_friendly_names_resolve_legacy_ids_without_exposing_codes(monkeypatch):
    monkeypatch.setattr(credits, 'account_voice_names', lambda _: {'code123': 'Rachel'})
    assert credits.friendly_voice_names({'code123': 'code123', 'code456': 'George'}) == {
        'code123': 'Rachel', 'code456': 'George'}


def test_missing_friendly_names_never_fall_back_to_codes(monkeypatch):
    def unavailable(_):
        raise RuntimeError('Unavailable')
    monkeypatch.setattr(credits, 'account_voice_names', unavailable)
    assert credits.friendly_voice_names({'code123': 'code123', 'code456': 'George'}) == {'code456': 'George'}


def test_sound_credits_use_current_catalog_once_per_recording(tmp_path, monkeypatch):
    import const
    from bs4 import BeautifulSoup
    from artifact_editor.chapter.sound_effects import sound_credits
    monkeypatch.setattr(const, 'SOUND_DIR', str(tmp_path))
    (tmp_path / 'rain.wav').touch()
    (tmp_path / 'rain.wav.json').write_text(json.dumps(dict(
        title='Rain on glass', creator='Jamie', source_date='2018', source_url='https://example.org/rain',
        license='CC0', license_url='https://creativecommons.org/publicdomain/zero/1.0/')))
    soup = BeautifulSoup('''<chapter>
        <sound src="rain.wav" creator="Old" start="1" stop="3"/>
        <sound src="rain.wav" start="1" stop="3"/>
        <sound src="rain.wav" start="5" stop="9"/>
        <sound src="local.wav" title="Clock" creator="Pat" start="0" stop="2"/>
        <sound requested_description="An unassigned sound"/>
    </chapter>''', 'xml')
    result = sound_credits(SimpleNamespace(get_xml=lambda: soup))
    assert result.count('Rain on glass by Jamie (2018)') == 1
    assert 'https://example.org/rain' in result
    assert 'CC0 https://creativecommons.org/publicdomain/zero/1.0/' in result
    assert 'Excerpt' not in result and 'mixed with narration' not in result
    assert 'Clock by Pat' in result
    assert 'Old' not in result and 'unassigned' not in result


def test_publish_replaces_stale_sound_credits_without_changing_notes():
    old = 'Sound effects:\nRain by A: link — license. Excerpt 0–1 seconds; mixed with narration.'
    original = ('My notes\n\n' + old + '\n\n' + old + '\n\nMore notes').replace('\n', '\r\n')
    current = 'Wind by B\nClock'
    sections = ['Book credits:\nAuthor: Jane', 'Cast:\nNarrator: Pat']
    updated = credits.append_credits(original, sections, sounds=current)
    assert updated.startswith('My notes\n\nMore notes')
    assert updated.count('Sound effects:') == 1 and 'Rain' not in updated
    assert updated.endswith(current)
    assert credits.append_credits(updated, sections, sounds=current) == updated
    assert 'Sound effects:' not in credits.append_credits(updated, sections, sounds='')


def test_new_and_saved_descriptions_order_book_cast_then_sound_effects(monkeypatch, tmp_path):
    import const
    from bs4 import BeautifulSoup
    from artifact_editor.chapter.sound_effects import sound_credits
    monkeypatch.setattr(const, 'SOUND_DIR', str(tmp_path))
    soup = BeautifulSoup('''<chapter>
        <phrase duration="10"/>
        <sound src="wind.wav" title="Wind" creator="Lee" duration="3" start="4" stop="205"/>
        <phrase duration="9.5"/>
    </chapter>''', 'xml')
    sound = sound_credits(SimpleNamespace(get_xml=lambda: soup))
    assert sound == 'Wind by Lee'
    book = credits.book_credits({}, 'Jane')
    cast = 'Cast:\nNarrator: Pat'
    notes = 'The story\n\nMy notes'
    expected = '\n\n'.join((notes, book, cast, 'Sound effects:\n' + sound))
    saved = '\n\n'.join(('The story', 'Sound effects:\n' + sound, cast, 'My notes',
                          'Book credits:\nAuthor: Old name'))
    for description in (notes, saved, expected):
        assert credits.append_credits(description, (book, cast), sounds=sound) == expected


def test_librivox_cast_uses_aligned_track_and_credits_reader_and_edition(tmp_path):
    book = SimpleNamespace(bookdir=tmp_path)
    directory = tmp_path / 'source/audio/Poetry'
    (directory / 'alignment').mkdir(parents=True)
    (directory / 'chapter_0001.mp3').touch()
    track = directory / 'poem_15_64kb.mp3'
    track.touch()
    (directory / 'alignment/0001.json').write_text(json.dumps({'audio': str(track.relative_to(tmp_path))}))
    track.with_suffix('.librivox.json').write_text(json.dumps({
        'catalog_url': 'https://librivox.org/poetry/',
        'edition': {'title': 'Collected poetry'},
        'section': {'section_number': '15', 'title': 'Rose'},
        'readers': [{'reader_id': '4370', 'display_name': 'Mariquita'}],
    }))
    credit, receipt = credits._recording_credit(book, 'Poetry', 1)
    expected = ('Mariquita — LibriVox reader: https://librivox.org/reader/4370\n'
                'LibriVox recording: Collected poetry, track 15, Rose — https://librivox.org/poetry/')
    assert credits._recorded_cast('Poetry', {'narrator'}, credit, receipt) == expected
    credit.update(artist='Mariquita', location='https://librivox.org/poetry')
    assert credits._recorded_cast('Poetry', {'narrator'}, credit, receipt) == expected


def test_legacy_librivox_cast_links_only_the_credited_role(tmp_path):
    book = SimpleNamespace(bookdir=tmp_path)
    directory = tmp_path / 'source/audio/Drama'
    directory.mkdir(parents=True)
    (directory / 'chapter_0001.mp3').touch()
    (directory / 'chapter_0002.mp3').touch()
    (directory / 'provenance.json').write_text(json.dumps({
        'catalog_url': 'https://librivox.org/drama/',
        'chapters': [{'chapter': 2, 'cast': [
            {'character': 'Hero', 'performer': 'Jane', 'url': 'https://librivox.org/reader/11'},
            {'character': 'Guest', 'performer': 'Jack', 'url': 'https://librivox.org/reader/22'}]}]}))
    credit, receipt = credits._recording_credit(book, 'Drama', 2)
    result = credits._recorded_cast('Drama', {'hero'}, credit, receipt)
    assert 'Jane — LibriVox reader: https://librivox.org/reader/11' in result
    assert 'Jack' not in result and '/22' not in result
    assert 'performer not credited' in credits._recorded_cast('Drama', {'other'}, credit, receipt)
    assert credits._recording_credit(book, 'Drama', 1)[1] == {}


def test_reader_profiles_require_an_unambiguous_match():
    links = [{'text': 'JANE', 'url': 'https://librivox.org/reader/1/'}]
    assert credits._reader_link('Jane', [], [], links) == 'https://librivox.org/reader/1'
    assert credits._reader_link('Jo', [], [], links) == ''
    assert credits._reader_link('Jane', [{'display_name': 'Jane', 'reader_id': 2}], [], links) == ''
    assert credits._reader_link('Jane', [], [], [{'text': 'Jane', 'url': 'https://other.org/reader/2'}]) == ''
