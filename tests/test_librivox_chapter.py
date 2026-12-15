from types import SimpleNamespace

from artifact_editor.book.librivox import _matching_sections, _recording, _title


def test_poetry_readings_are_alternatives_for_the_single_chapter():
    chapter = SimpleNamespace(number=1, title='Casey at the Bat', chapter_title='Chapter 1')
    sections = [{'section_number': str(number), 'title': f'Casey at the Bat - Read by {number}'}
                for number in range(1, 4)]
    edition = {'title': 'Casey at the Bat', 'sections': sections}
    assert _matching_sections(edition, chapter, single_chapter=True) == sections
    assert not _matching_sections(edition, chapter, single_chapter=False)


def test_multichapter_mapping_matches_number_and_title_even_with_preface():
    chapter = SimpleNamespace(number=1, title='Story', chapter_title='Chapter 1: The Arrival')
    preface = {'section_number': '0', 'title': 'Preface'}
    section = {'section_number': '1', 'title': 'The Arrival'}
    edition = {'title': 'Story', 'sections': [preface, section]}
    assert _matching_sections(edition, chapter, single_chapter=False) == [section]
    chapter.chapter_title = 'A Different Story'
    assert not _matching_sections(edition, chapter, single_chapter=False)


def test_edition_qualifiers_and_mp3_variants_are_recognized():
    assert _title('Marvelous Land of Oz (version 2) (Dramatic Reading)') == _title('The Marvelous Land of Oz')
    section = {'listen_url': 'https://archive.org/download/edition/chapter_64kb.mp3'}
    original = {'name': 'chapter.mp3', 'sha1': 'a' * 40}
    derivative = {'name': 'chapter_64kb.mp3', 'sha1': 'b' * 40}
    assert _recording(section, 'edition', {'files': [original, derivative]}) == original


def test_anthology_matches_the_poem_title_without_using_collection_section_number():
    chapter = SimpleNamespace(number=1, title='Casey at the Bat', chapter_title='Chapter 1')
    section = {'section_number': '5', 'title': 'Casey At The Bat, by Earnest Lawrence Thayer'}
    edition = {'title': 'Coffee Break Collection', 'sections': [
        {'section_number': '1', 'title': 'Another poem'}, section,
    ]}
    assert _matching_sections(edition, chapter, single_chapter=True) == [section]
    assert not _matching_sections(edition, chapter, single_chapter=False)


def test_catalog_urls_reject_external_hosts_and_non_catalog_paths():
    import pytest
    from artifact_editor.book.librivox import catalog_url
    assert catalog_url(' https://www.librivox.org/story ') == 'https://librivox.org/story/'
    for url in ('https://example.com/story/', 'https://librivox.org.evil.test/story/',
                'https://user@librivox.org/story/', 'http://librivox.org/story/',
                'https://librivox.org/api/feed/', 'https://librivox.org/story/?url=other'):
        with pytest.raises(ValueError, match='catalog URL'):
            catalog_url(url)


def test_url_import_maps_a_local_preface_without_shifting_story_audio():
    from artifact_editor.book.librivox import _edition_plan
    title = 'A Connecticut Yankee in King Arthurs Court'
    chapters = [SimpleNamespace(number=n, title=title, chapter_title=name)
                for n, name in enumerate(['Preface', 'CAMELOT', 'Chapter 3'], 1)]
    edition = {'title': "Connecticut Yankee in King Arthur's Court", 'sections': [
        {'id': str(n), 'section_number': str(n), 'title': name}
        for n, name in enumerate(['Preface', 'Chapter 01', 'Chapter 02'])]}
    assert [(c.number, s['section_number']) for c, s in _edition_plan(edition, chapters)] == [(1, '0'), (2, '1'), (3, '2')]


def test_url_import_requires_a_unique_complete_chapter_mapping():
    import pytest
    from artifact_editor.book.librivox import _edition_plan
    chapter = SimpleNamespace(number=1, title='Story', chapter_title='The Arrival')
    section = {'id': 'a', 'section_number': '1', 'title': 'The Arrival'}
    assert _edition_plan({'title': 'Story', 'sections': [section]}, [chapter]) == [(chapter, section)]
    for sections in ([], [section, dict(section, id='b')], [dict(section, title='Another chapter')]):
        with pytest.raises(ValueError, match='Cannot uniquely match'):
            _edition_plan({'title': 'Story', 'sections': sections}, [chapter])


def test_combined_preface_and_first_chapter_share_audio_and_keep_later_numbers():
    from artifact_editor.book.librivox import _edition_plan
    title = 'A Connecticut Yankee in King Arthurs Court'
    chapters = [SimpleNamespace(number=n, title=title, chapter_title=name)
                for n, name in enumerate(['Preface', 'CAMELOT', 'Chapter 3', 'Knights of the Table Round'], 1)]
    sections = [{'id': str(n), 'section_number': str(n), 'title': name}
                for n, name in enumerate(['Preface and Chapter 1 Camelot.',
                                         "Chapter 2 King Arthur's Court.",
                                         'Chapter 3 Knights of the Table Round.'], 1)]
    edition = {'title': "Connecticut Yankee in King Arthur's Court (version 2)", 'sections': sections}
    plan = _edition_plan(edition, chapters)
    assert [(c.number, s['section_number']) for c, s in plan] == [(1, '1'), (2, '1'), (3, '2'), (4, '3')]
    assert plan[0][1] is plan[1][1]
    # A combined heading is not permission to match a different story chapter.
    import pytest
    chapters[1].chapter_title = 'Different chapter'
    with pytest.raises(ValueError, match='chapter 2'):
        _edition_plan(edition, chapters)


def test_a_missing_preface_is_not_assumed_to_share_the_first_track():
    from artifact_editor.book.librivox import _edition_plan
    import pytest
    chapters = [SimpleNamespace(number=1, title='Story', chapter_title='Preface'),
                SimpleNamespace(number=2, title='Story', chapter_title='Arrival')]
    edition = {'title': 'Story', 'sections': [{'id': '1', 'section_number': '1', 'title': 'Chapter 1 Arrival'}]}
    with pytest.raises(ValueError, match='chapter 1'):
        _edition_plan(edition, chapters)


def test_shared_recording_reuses_verified_audio_without_another_download(tmp_path, monkeypatch):
    from artifact_editor.book import librivox, source
    from hashlib import sha1
    from unittest.mock import Mock
    import pytest
    voice = 'Reader'
    first = tmp_path / f'source/audio/{voice}/chapter_0001.mp3'
    first.parent.mkdir(parents=True)
    first.write_bytes(b'verified test recording')
    section = {'id': 'shared', 'title': 'Preface and Chapter 1',
               'listen_url': 'https://archive.org/download/edition/combined.mp3'}
    edition = {'url_librivox': 'https://librivox.org/story/'}
    metadata = {'files': [{'name': 'combined.mp3', 'sha1': sha1(first.read_bytes()).hexdigest()}],
                'metadata': {'date': '2008-05-04'}}
    def publish(book, files, kind, voice, chapter):
        # Keep this test focused on mapping/cache integrity; upload validation
        # itself is covered by real WAV upload tests.
        item = files[0]
        (first.parent / item.filename).write_bytes(item.stream.read())
    monkeypatch.setattr(source, 'upload', publish)
    monkeypatch.setattr(librivox.subprocess, 'check_output', lambda *a, **k: '1307')
    book = SimpleNamespace(bookdir=str(tmp_path))
    client = Mock()
    librivox._save_track(client, book, SimpleNamespace(number=2), edition, section,
                         'edition', metadata, voice, ['Reader'], cached_audio=first)
    second = first.with_name('chapter_0002.mp3')
    assert second.read_bytes() == first.read_bytes()
    client.stream.assert_not_called()
    citation = source.citation(book, f'audio/{voice}/{second.name}')
    assert citation['title'] == section['title']
    assert citation['location'] == edition['url_librivox']
    assert citation['cast'] == [{'character': 'Narrator', 'performer': 'Reader'}]
    import json
    receipt = json.loads(second.with_suffix('.librivox.json').read_text())
    assert receipt['section'] == section
    assert receipt['archive_file'] == metadata['files'][0]
    assert receipt['archive_metadata'] == metadata['metadata']
    assert receipt['local_chapter'] == 2
    first.write_bytes(b'corrupted')
    with pytest.raises(ValueError, match='checksum mismatch'):
        librivox._save_track(client, book, SimpleNamespace(number=3), edition, section,
                             'edition', metadata, voice, ['Reader'], cached_audio=first)
    assert not first.with_name('chapter_0003.mp3').exists()


def test_collection_whole_story_recording_covers_all_local_chapters():
    from artifact_editor.book.librivox import _edition_plan
    import pytest
    chapters = [SimpleNamespace(number=n, title='The Monkeys Paw', chapter_title=f'Chapter {n}')
                for n in range(1, 4)]
    story = {'id': '353498', 'section_number': '4', 'title': "The Monkey's Paw"}
    unrelated = {'id': '353495', 'section_number': '1', 'title': 'Lost Hearts'}
    edition = {'title': 'Short Ghost and Horror Collection 028',
               'sections': [unrelated, story]}
    assert _edition_plan(edition, chapters) == [(chapter, story) for chapter in chapters]
    for sections in ([unrelated], [story, dict(story, id='another-reading')]):
        with pytest.raises(ValueError, match='Cannot uniquely match'):
            _edition_plan(dict(edition, sections=sections), chapters)


def test_collection_prefers_128kb_recording():
    section = {'listen_url': 'https://archive.org/download/edition/story_64kb.mp3',
               'file_name': 'story_128kb.mp3'}
    high = {'name': 'story_128kb.mp3', 'sha1': 'a' * 40}
    low = {'name': 'story_64kb.mp3', 'sha1': 'b' * 40}
    assert _recording(section, 'edition', {'files': [low, high]}) == high


def test_catalog_retains_collection_row_metadata():
    from artifact_editor.book.librivox import _catalog_edition
    from unittest.mock import Mock
    section = {'id': '4', 'title': "The Monkey's Paw",
               'listen_url': 'https://www.archive.org/download/edition/story_64kb.mp3'}
    page = Mock(text="""<a href="https://librivox.org/rss/10323">RSS</a>
        <table><tr><td><a href="https://www.archive.org/download/edition/other.mp3">Other</a></td></tr>
        <tr><td><a href="https://www.archive.org/download/edition/story_64kb.mp3">Play</a>04</td>
        <td>The Monkey's Paw</td><td><a href="https://librivox.org/author/924">W. W. Jacobs</a></td>
        <td><a href="http://www.gutenberg.org/files/12122/12122-h/12122-h.htm">Etext</a></td>
        <td><a href="https://librivox.org/reader/10459">Dillon McFarlane</a></td>
        <td>00:24:08</td></tr></table>""")
    api = Mock()
    api.json.return_value = {'books': [{'id': '10323', 'sections': [section]}]}
    client = Mock()
    client.get.side_effect = [page, api]
    edition = _catalog_edition(client, 'https://librivox.org/collection/')
    row = edition['sections'][0]['catalog_row']
    assert '00:24:08' in row['text']
    assert {'text': 'Dillon McFarlane', 'url': 'https://librivox.org/reader/10459'} in row['links']
    assert any(link['text'] == 'Etext' for link in row['links'])
    assert 'Other' not in row['text']
