"""Discover and import LibriVox recordings for a chapter's source audio."""
from hashlib import file_digest
from html import unescape
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unicodedata
from urllib.parse import quote, unquote, urlsplit

import httpx
from bs4 import BeautifulSoup
from filelock import FileLock
from werkzeug.datastructures import FileStorage

from . import source

log = logging.getLogger(__name__)
CATALOG = 'https://librivox.org/api/feed/audiobooks/'
LIMIT = 3
MAX_AUDIO_BYTES = 200 * 1024 * 1024


def _key(value):
    normalized = unicodedata.normalize('NFKD', unescape(value).casefold())
    return ' '.join(re.findall(r'[^\W_]+', ''.join(
        char for char in normalized if not unicodedata.combining(char))))


def _title(value):
    value = re.sub(
        r'(?:\s*(?:\(version\s+\d+\)|\(dramatic reading\)|\bversion\s+\d+))+\s*$',
        '', value, flags=re.I,
    )
    return re.sub(r'^(the|an|a) ', '', _key(value.replace("'", '').replace('’', '')))


def _work_title(value):
    value = re.split(r'\s+\(in\s+', value, maxsplit=1, flags=re.I)[0]
    return _title(re.split(r',\s+by\s+', value, maxsplit=1, flags=re.I)[0])


def _editions(client, book, language):
    response = client.get('https://librivox.org/api/feed/authors/', params={
        'last_name': book.author.name.split()[-1], 'format': 'json',
    })
    if response.status_code == 404:
        return
    response.raise_for_status()
    author = next((item for item in response.json().get('authors', [])
                   if _key(f"{item['first_name']} {item['last_name']}") == _key(book.author.name)),
                  None)
    if author is None:
        return

    seen = set()
    for page in range(1, 11):
        response = client.get('https://librivox.org/author/get_results', params={
            'primary_key': author['id'], 'search_category': 'author', 'sub_category': '',
            'search_page': page, 'search_order': 'catalog_date', 'project_type': 'either',
        }, headers={'X-Requested-With': 'XMLHttpRequest'})
        response.raise_for_status()
        payload = response.json()
        rows = BeautifulSoup(payload['results'], 'html.parser').select('.catalog-result h3 a[href]')
        fresh = False
        for row in rows:
            url = row['href']
            if url in seen:
                continue
            seen.add(url)
            fresh = True
            if _work_title(row.get_text(' ', strip=True)) != _title(book.title):
                continue
            parsed = urlsplit(url)
            if parsed.scheme != 'https' or parsed.netloc != 'librivox.org':
                continue
            try:
                detail = client.get(url)
                detail.raise_for_status()
                rss = BeautifulSoup(detail.text, 'html.parser').select_one('a[href^="https://librivox.org/rss/"]')
                edition_id = urlsplit(rss['href']).path.rsplit('/', 1)[-1] if rss else ''
                if not edition_id.isascii() or not edition_id.isdecimal():
                    continue
                result = client.get(f'{CATALOG}id/{edition_id}', params={'format': 'json', 'extended': '1'})
                result.raise_for_status()
                editions = result.json().get('books', [])
                if editions and _key(editions[0].get('language', '')) == language:
                    yield editions[0]
            except (httpx.HTTPError, KeyError, ValueError) as error:
                log.warning('Could not read LibriVox catalog entry %s: %s', url, error)
        if not fresh or not payload.get('pagination'):
            break


def _matching_sections(edition, chapter, single_chapter):
    sections = edition.get('sections') or []
    if not sections:
        return []
    # Poetry projects can publish multiple readings as numbered sections.
    poem = _title(chapter.title)
    if _title(edition['title']) != poem:
        # The author catalog also includes individual works inside anthologies.
        return [section for section in sections if _work_title(section['title']) == poem] if single_chapter else []
    if single_chapter and all(
        _title(re.split(r'\s+[-–—]\s+read by\b', section['title'], flags=re.I)[0]) == poem
        for section in sections
    ):
        return sections

    number = chapter.number
    local_title = _key(chapter.chapter_title)
    matches = []
    for section in sections:
        if str(section.get('section_number')) != str(number):
            continue
        remote_title = _key(section['title'])
        generic = {'', str(number), f'chapter {number}', f'section {number}'}
        prefix = f'chapter {number} '
        if (local_title and local_title.removeprefix(prefix) == remote_title.removeprefix(prefix)
                or local_title in generic and remote_title in generic
                or single_chapter and len(sections) == 1 and remote_title == poem):
            matches.append(section)
    return matches if len(matches) == 1 else []


def _archive_identifier(edition):
    url = urlsplit(edition['url_iarchive'])
    match = re.fullmatch(r'/details/([\w.-]+)/?', url.path, flags=re.ASCII)
    if url.hostname not in {'archive.org', 'www.archive.org'} or not match:
        raise ValueError('LibriVox edition lacks an Internet Archive item')
    return match[1]


def _recording(section, identifier, metadata):
    path = urlsplit(section['listen_url'])
    prefix = f'/download/{identifier}/'
    if not unquote(path.path).startswith(prefix):
        raise ValueError('LibriVox recording does not match its Archive item')
    name = unquote(path.path)[len(prefix):]
    files = {item['name']: item for item in metadata['files']}
    preferred = re.sub(r'_64kb\.mp3$', '.mp3', name, flags=re.I)
    high_bitrate = re.sub(r'_64kb\.mp3$', '_128kb.mp3', name, flags=re.I)
    track = files.get(preferred) or files.get(high_bitrate) or files.get(name)
    if (not track or not track['name'].lower().endswith('.mp3')
            or not re.fullmatch(r'[a-fA-F0-9]{40}', track.get('sha1', ''))):
        raise ValueError('Archive listing lacks a verifiable MP3')
    return track


def _sha1(handle):
    return file_digest(handle, 'sha1').hexdigest()


def _save_track(client, book, chapter, edition, section, identifier, metadata, voice, readers,
                cached_audio=None):
    track = _recording(section, identifier, metadata)
    filename = f'chapter_{chapter.number:04d}.mp3'
    relative = f'audio/{voice}/{filename}'
    destination = source.root(book) / relative
    if not destination.resolve().is_relative_to(source.root(book).resolve()):
        raise ValueError('LibriVox destination is outside the source directory')
    if not destination.exists() and cached_audio is not None:
        with Path(cached_audio).open('rb') as audio:
            if _sha1(audio) != track['sha1'].lower():
                raise ValueError('Cached LibriVox recording checksum mismatch')
            audio.seek(0)
            source.upload(book, [FileStorage(audio, filename=filename)], 'audio', voice, str(chapter.number))
    if not destination.exists():
        url = f'https://archive.org/download/{identifier}/{quote(track["name"])}'
        with tempfile.TemporaryFile() as audio:
            with client.stream('GET', url) as response:
                response.raise_for_status()
                for chunk in response.iter_bytes():
                    if audio.tell() + len(chunk) > MAX_AUDIO_BYTES:
                        raise ValueError('LibriVox recording exceeds the download limit')
                    audio.write(chunk)
            audio.seek(0)
            if _sha1(audio) != track['sha1'].lower():
                raise ValueError('LibriVox recording checksum mismatch')
            audio.seek(0)
            source.upload(book, [FileStorage(audio, filename=filename)], 'audio', voice, str(chapter.number))
    else:
        with destination.open('rb') as audio:
            if _sha1(audio) != track['sha1'].lower():
                raise ValueError(f'Existing audio differs for {voice}')

    if not source.citation_path(book, relative).exists():
        duration = subprocess.check_output([
            'ffprobe', '-v', 'error', '-show_entries', 'format=duration',
            '-of', 'default=nw=1:nk=1', str(destination),
        ], text=True, timeout=15)
        minutes, seconds = divmod(round(float(duration)), 60)
        hours, minutes = divmod(minutes, 60)
        source.save_citation(book, relative, {
            'artist': ', '.join(readers) or 'LibriVox Volunteers',
            'title': section['title'],
            'year': metadata['metadata'].get('date', '')[:4],
            'medium': 'LibriVox audiobook (MP3)',
            'duration': f'{hours}:{minutes:02d}:{seconds:02d}',
            'location': edition['url_librivox'],
            'cast': '\n'.join(f'Narrator: {reader}' for reader in readers),
        })
    provenance = destination.with_suffix('.librivox.json')
    if not provenance.exists():
        receipt = {
            'catalog_url': edition['url_librivox'],
            'catalog_date': metadata['metadata'].get('date', ''),
            'archive_item': identifier,
            'archive_filename': track['name'],
            'sha1': track['sha1'],
            'readers': section.get('readers', []),
            'edition': {key: value for key, value in edition.items() if key != 'sections'},
            'section': section,
            'archive_metadata': metadata.get('metadata', {}),
            'archive_file': track,
            'local_chapter': chapter.number,
        }
        with tempfile.TemporaryDirectory(dir=destination.parent) as scratch:
            pending = Path(scratch) / provenance.name
            pending.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding='utf-8')
            if os.geteuid() == 0:
                owner = destination.stat()
                os.chown(pending, owner.st_uid, owner.st_gid)
            os.link(pending, provenance)
    return voice


def import_chapter_audio(chapter, progress):
    """Import up to three catalog recordings without changing voice assignments."""
    from artifact_editor.book.book import Book

    if getattr(chapter, 'number', 0) < 1:
        return []
    book = Book(chapter.author, chapter.title)
    chapter_root = Path(book.bookdir) / 'chapter'
    single_chapter = chapter.number == 1 and chapter_root.is_dir() and not any(
        path.is_dir() and path.name.isdecimal() and int(path.name) > 1
        for path in chapter_root.iterdir())
    language = _key(chapter.language)
    if language == 'en':
        language = 'english'
    voices = []
    progress(99, 'Looking for matching LibriVox recordings')
    try:
        with FileLock(Path(book.bookdir) / f'.librivox-{chapter.number}.lock', timeout=1), httpx.Client(
            timeout=httpx.Timeout(20, connect=5), follow_redirects=True,
        ) as client:
            for edition in _editions(client, book, language):
                sections = _matching_sections(edition, chapter, single_chapter)
                if not sections:
                    continue
                try:
                    identifier = _archive_identifier(edition)
                    response = client.get(f'https://archive.org/metadata/{identifier}')
                    response.raise_for_status()
                    metadata = response.json()
                except (httpx.HTTPError, ValueError, KeyError) as error:
                    log.warning('Could not read Archive metadata for %s: %s', edition['title'], error)
                    continue
                for section in sections:
                    readers = list(dict.fromkeys(reader['display_name'].strip()
                                                for reader in section.get('readers', [])
                                                if reader.get('display_name', '').strip()))
                    suffix = f' (LibriVox {edition["id"]})'
                    if len(sections) > 1 or _title(edition['title']) != _title(chapter.title):
                        suffix = f' (LibriVox {edition["id"]}-{section["id"]})'
                    solo = len(readers) == 1 and (single_chapter or all(
                        candidate.get('readers') == section.get('readers')
                        for candidate in edition['sections']))
                    label = readers[0] if solo else edition['title']
                    label = re.sub(r'[/\\:\x00\r\n]', ' ', label).strip(' .')
                    voice = source.voice_name(label[:100 - len(suffix)].rstrip() + suffix)
                    if voice in voices:
                        continue
                    progress(99, f'Checking LibriVox recording · {voice}')
                    try:
                        voices.append(_save_track(client, book, chapter, edition, section,
                                                  identifier, metadata, voice, readers))
                    except (httpx.HTTPError, OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
                        log.warning('Could not import LibriVox recording %s: %s', voice, error)
                        continue
                    if len(voices) == LIMIT:
                        return voices
                    # Keep one reading per catalog result.
                    break
    except (httpx.HTTPError, OSError, ValueError, KeyError, TimeoutError) as error:
        log.warning('Could not check LibriVox for %s: %s', book.title, error)
        progress(99, 'LibriVox lookup unavailable')
    return voices


def catalog_url(value):
    """Accept catalog pages only; never fetch an arbitrary user-supplied host."""
    parsed = urlsplit(value.strip())
    if (parsed.scheme != 'https' or parsed.netloc not in {'librivox.org', 'www.librivox.org'}
            or not re.fullmatch(r'/[a-zA-Z0-9-]+/?', parsed.path)
            or parsed.query or parsed.fragment):
        raise ValueError('Enter a LibriVox catalog URL, such as https://librivox.org/book-title/.')
    return 'https://librivox.org' + parsed.path.rstrip('/') + '/'


def _catalog_edition(client, url):
    response = client.get(catalog_url(url))
    response.raise_for_status()
    catalog = BeautifulSoup(response.text, 'html.parser')
    rss = catalog.select_one('a[href^="https://librivox.org/rss/"]')
    match = re.fullmatch(r'https://librivox.org/rss/(\d+)/?', rss['href']) if rss else None
    if not match:
        raise ValueError('This LibriVox page does not contain an audiobook RSS feed.')
    response = client.get(f'{CATALOG}id/{match[1]}', params={'format': 'json', 'extended': '1'})
    response.raise_for_status()
    editions = response.json().get('books', [])
    if not editions:
        raise ValueError('This LibriVox edition is unavailable.')
    edition = editions[0]
    # API sections omit anthology authors, text sources, and reader profile URLs.
    # Preserve the matching catalog row without relying on a fixed column layout.
    for section in edition.get('sections', []):
        rows = [row for row in catalog.select('tr')
                if any(unquote(urlsplit(link['href']).path) ==
                       unquote(urlsplit(section['listen_url']).path)
                       for link in row.select('a[href]'))]
        if len(rows) == 1:
            section['catalog_row'] = {
                'text': rows[0].get_text(' ', strip=True),
                'links': [{'text': link.get_text(' ', strip=True), 'url': link['href']}
                          for link in rows[0].select('a[href]')],
            }
    edition['url_librivox'] = catalog_url(url)
    return edition


def _edition_plan(edition, chapters):
    """Map existing positive chapters, allowing generic numbered catalog titles."""
    plan = []
    same_work = all(_title(edition['title']) == _title(chapter.title) for chapter in chapters)
    sections = edition.get('sections', [])
    # A collection row names the whole work, even when local text has several
    # chapters. Never use its position in the collection as a chapter number.
    whole_work = [section for section in sections
                  if chapters and all(_work_title(section['title']) == _title(chapter.title)
                                      for chapter in chapters)]
    if not same_work and len(whole_work) == 1:
        return [(chapter, whole_work[0]) for chapter in chapters]
    local_preface = (same_work and chapters and chapters[0].number == 1
                     and _key(chapters[0].chapter_title) == 'preface')
    combined = [section for section in sections
                if str(section.get('section_number')) == '1'
                and re.match(r'^preface and chapter 0*1(?: |$)', _key(section['title']))]
    combined = combined[0] if local_preface and len(combined) == 1 else None
    # Both a separate section zero and an explicitly combined first track anchor
    # the offset between local chapter numbers and the catalog's story numbers.
    offset = -1 if local_preface and (combined is not None or any(
        str(section.get('section_number')) == '0' and _key(section['title']) == 'preface'
        for section in sections)) else 0
    single = len(chapters) == 1 and chapters[0].number == 1 and not offset
    for chapter in chapters:
        matches = [combined] if combined is not None and chapter.number == 1 else []
        number = chapter.number + offset
        if same_work and not matches:
            for section in sections:
                if str(section.get('section_number', '')).isdigit() and int(section['section_number']) == number:
                    remote = _key(section['title'])
                    local = _key(chapter.chapter_title)
                    remote_title = re.sub(r'^(?:preface and )?chapter 0*' + str(number) + r'(?: |$)', '', remote)
                    local_title = re.sub(r'^chapter 0*' + str(chapter.number) + r'(?: |$)', '', local)
                    generic = lambda text, n: bool(re.fullmatch(r'(?:chapter |section )?0*' + str(n), text))
                    if (remote == local or remote_title == local_title
                            or generic(remote, number) or generic(local, chapter.number)):
                        matches.append(section)
        if not matches and not offset:
            matches = _matching_sections(edition, chapter, single)
        if len(matches) != 1:
            raise ValueError(f'Cannot uniquely match LibriVox audio to chapter {chapter.number} '
                             f'({chapter.chapter_title}). No recordings were imported.')
        plan.append((chapter, matches[0]))
    if not plan:
        raise ValueError('Add book chapters before importing LibriVox audio.')
    used = {}
    for chapter, section in plan:
        identity = str(section['id'])
        if identity in used and not (section is combined and used[identity] == 1 and chapter.number == 2):
            raise ValueError('Multiple chapters match the same LibriVox recording.')
        used[identity] = chapter.number
    return plan


def _import_key(book):
    return f'librivox_import:{book.author.name}:{book.title}'


def import_status(book, client):
    job = client.get(_import_key(book))
    return json.loads(client.get(f'cpu_job:{job}') or '{}') if job else {}


def enqueue_import(book, url, voice=''):
    from cpu_queue import Batch
    from worker_startup import ensure_worker_services
    url = catalog_url(url)
    voice = source.voice_name(voice) if voice.strip() else ''
    with FileLock(Path(book.bookdir) / '.librivox-import.lock', timeout=1):
        batch = Batch(chapter=dict(author=book.author.name, title=book.title, language='english'),
                      track_status=True)
        try:
            previous = import_status(book, batch.client)
            if previous.get('state') in {'queued', 'running'}:
                raise ValueError('A LibriVox import is already queued or running for this book.')
            job = batch.submit('import_librivox', dict(author=book.author.name, title=book.title,
                                                     url=url, voice=voice),
                               f'LibriVox import · {book.title}')
            batch.client.set(_import_key(book), job, ex=86400)
            try:
                ensure_worker_services(cpu_only=True)
            except RuntimeError:
                pass  # The submission is durable even if worker startup is delayed.
            return job
        finally:
            batch.client.close()


def execute_import(task):
    from artifact_editor.author.author import Author
    from .book import Book
    from .textoviva import chapters
    from cpu_queue import connection, cancellation_requested, TaskCancelled
    args = task['arguments']
    book = Book(Author(args['author']), args['title'])
    with FileLock(Path(book.bookdir) / '.librivox-download.lock', timeout=1), httpx.Client(
        timeout=httpx.Timeout(60, connect=10), follow_redirects=True,
    ) as client:
        edition = _catalog_edition(client, args['url'])
        plan = _edition_plan(edition, [chapter for chapter in chapters(book) if chapter.number > 0])
        identifier = _archive_identifier(edition)
        response = client.get(f'https://archive.org/metadata/{identifier}')
        response.raise_for_status()
        metadata = response.json()
        all_readers = list(dict.fromkeys(reader['display_name'].strip()
                          for _, section in plan for reader in section.get('readers', [])
                          if reader.get('display_name', '').strip()))
        label = all_readers[0] if len(all_readers) == 1 else edition['title']
        suffix = f' (LibriVox {edition["id"]})'
        label = re.sub(r'[/\\:\x00\r\n]', ' ', label).strip(' .')
        voice = args['voice'] or source.voice_name(label[:100 - len(suffix)].rstrip() + suffix)
        # Resolve every track before publishing any files.
        for _, section in plan:
            _recording(section, identifier, metadata)
        status_client = connection()
        cached_tracks = {}
        try:
            for chapter, section in plan:
                if cancellation_requested(status_client, task):
                    raise TaskCancelled()
                readers = list(dict.fromkeys(reader['display_name'].strip()
                               for reader in section.get('readers', [])
                               if reader.get('display_name', '').strip()))
                try:
                    # Archive's canonical download URL redirects to its storage hosts.
                    with httpx.Client(timeout=httpx.Timeout(60, connect=10), follow_redirects=True) as download:
                        _save_track(download, book, chapter, edition, section, identifier, metadata, voice, readers,
                                    cached_audio=cached_tracks.get(str(section['id'])))
                        cached_tracks[str(section['id'])] = source.root(book) / f'audio/{voice}/chapter_{chapter.number:04d}.mp3'
                except Exception as error:
                    raise ValueError(f'LibriVox import stopped at chapter {chapter.number}: {error}. '
                                     'Completed recordings are preserved; retry to continue.') from error
        finally:
            status_client.close()
