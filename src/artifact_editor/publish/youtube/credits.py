"""Public attribution from saved book metadata and canonical voice assignments."""
from functools import lru_cache
import json
import time
import re
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode

FIELDS = (
    ('author', 'Author'), ('text_source_url', 'Text source URL'),
    ('translator', 'Translator'), ('original_illustrator', 'Original illustrator'),
    ('publication_date', 'Publication date'), ('original_publisher', 'Original publisher'),
)
GUTENBERG_CREDIT = 'With gratitude and appreciation to Project Gutenberg for providing the text.'


def metadata_values(config, author):
    return {key: config.get(key) or fallback for key, fallback in (
        ('author', author), ('text_source_url', config.get('source_url', '')),
        ('translator', ''), ('original_illustrator', config.get('illustrator', '')),
        ('publication_date', config.get('publication_year', '')),
        ('original_publisher', config.get('publisher', '')))}


def research_url(title, author):
    return 'https://www.google.com/search?' + urlencode({
        'q': f'{title} {author} original publication publisher translator illustrator text source'})


def book_credits(config, author):
    values = metadata_values(config, author)
    lines = ['Book credits:']
    for key, label in FIELDS:
        value = values[key]
        if not value:
            continue
        if key == 'text_source_url' and re.match(r'https?://(?:www\.)?gutenberg\.org/', value.strip(), re.I):
            lines.append(f'{GUTENBERG_CREDIT} {value.strip()}')
        else:
            lines.append(f'{label}: {value}')
    return '\n'.join(lines)


@lru_cache(maxsize=1)
def account_voice_names(cache_period):
    from artifact_editor.tts.elevenlabs import account_voices
    return {voice['voice_id']: voice['name'] for voice in account_voices()}


def friendly_voice_names(names):
    if any(not name or name == voice_id for voice_id, name in names.items()):
        try:
            names = dict(names, **account_voice_names(int(time.monotonic() // 300)))
        except (ValueError, RuntimeError):
            pass
    return {voice_id: name for voice_id, name in names.items() if name and name != voice_id}


def elevenlabs_names():
    from sqlalchemy import select
    from artifact_editor.db.models import ElevenLabsVoice
    from artifact_editor.db.session import session_scope
    with session_scope() as session:
        names = {voice.voice_id: voice.name for voice in session.scalars(select(ElevenLabsVoice))}
    return friendly_voice_names(names)


def _metadata(path):
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _recording_credit(book, voice, number):
    """Use the aligned recording, never another chapter's readers in the same voice folder."""
    from artifact_editor.book.source import AUDIO_EXTENSIONS, citation, recording_chapter

    directory = book.bookdir / 'source/audio' / voice
    if not directory.is_dir():
        return {}, {}
    audio = _metadata(directory / 'alignment' / f'{number:04d}.json').get('audio')
    files = [p for p in directory.iterdir() if p.suffix.lower() in AUDIO_EXTENSIONS and p.is_file()]
    if audio:
        matches = [p for p in files if p == book.bookdir / audio]
    else:
        matches = [p for p in files if recording_chapter(book.bookdir, p) == number]
    if len(matches) != 1:
        return {}, {}
    path = matches[0]
    credit = citation(book, str(path.relative_to(book.bookdir / 'source')))
    receipt = _metadata(path.with_suffix('.librivox.json'))
    if not receipt:
        # Older imports kept one provenance record for the voice, with per-track casts.
        receipt = _metadata(directory / 'provenance.json')
        if receipt.get('chapters'):
            track = next((row for row in receipt['chapters'] if row.get('chapter') == number), None)
            if not track:
                return credit, {}
            receipt.update(track)
    return credit, receipt


def _key(value):
    return ' '.join(value.split()).casefold()


def _reader_link(performer, readers, cast, links):
    ids = {str(row['reader_id']) for row in readers
           if _key(row.get('display_name', '')) == _key(performer)
           and re.fullmatch(r'[0-9]+', str(row.get('reader_id')))}
    for row in [*cast, *links]:
        if _key(row.get('performer') or row.get('text') or '') != _key(performer):
            continue
        match = re.fullmatch(r'https?://(?:www\.)?librivox\.org/reader/([0-9]+)/?', row.get('url') or '')
        if match:
            ids.add(match[1])
    # A shared display name is not enough to distinguish two reader accounts.
    return 'https://librivox.org/reader/' + ids.pop() if len(ids) == 1 else ''


def _recorded_cast(voice, roles, credit, receipt):
    section = receipt.get('section') or {}
    readers = receipt.get('readers') or section.get('readers') or []
    links = (section.get('catalog_row') or {}).get('links') or []
    cast = credit.get('cast') or receipt.get('cast') or []
    performers = [row['performer'] for row in cast if _key(row['character']) in roles]
    # Only a solo reader can safely be credited for an unmatched role.
    names = {_key(row['display_name']): row['display_name'] for row in readers if row.get('display_name')}
    names.update({_key(row['performer']): row['performer'] for row in cast})
    if not performers and len(names) == 1:
        performers = list(names.values())
    if not performers and not names and credit.get('artist'):
        performers = [credit['artist']]
    lines = []
    for performer in dict.fromkeys(performers):
        profile = _reader_link(performer, readers, [*cast, *receipt.get('cast', [])], links)
        lines.append(performer + (f' — LibriVox reader: {profile}' if profile else ''))
    if not lines:
        lines.append(f'{voice} (recorded audio; performer not credited)')

    location = credit.get('location', '')
    edition = receipt.get('edition') or {}
    catalog = receipt.get('catalog_url') or edition.get('url_librivox') or location
    result = '; '.join(lines)
    if not re.fullmatch(r'https?://(?:www\.)?librivox\.org/[\w-]+/?', catalog):
        catalog = ''
    if catalog:
        details = [edition.get('title') or receipt.get('edition_title')]
        if section.get('section_number'):
            details.append(f"track {section['section_number']}")
        details.append(section.get('title'))
        label = ', '.join(filter(None, details))
        result += '\nLibriVox recording: ' + (label + ' — ' if label else '') + catalog
    if location and location.rstrip('/') != catalog.rstrip('/'):
        result += ' — ' + location
    return result


def cast_credits(chapter):
    import const
    from artifact_editor.characters.characters import get_book_catalog
    from artifact_editor.characters.appearance_counts import appearance_counts
    from artifact_editor.characters.voices import KOKORO_VOICES

    book = SimpleNamespace(bookdir=Path(const.LIBRARY_DIR) / chapter.bookdir)
    counts = appearance_counts(chapter)
    catalog = {tag: character for tag, character in get_book_catalog(chapter).items()
               if character.get('has_voice') is not False and counts.get(tag, {}).get('audio', 0) > 0}
    voice_names = (elevenlabs_names() if any(
        value.get('tts_engine') == 'elevenlabs' for value in catalog.values()) else {})
    recordings = {}
    lines = []
    for tag, character in sorted(catalog.items(), key=lambda item: (item[1].get('name') or item[0]).casefold()):
        name = character.get('name') or tag
        engine = character.get('tts_engine') or 'kokoro'
        credits = []
        if engine.startswith('source:'):
            voice = engine.removeprefix('source:')
            if voice not in recordings:
                recordings[voice] = _recording_credit(book, voice, int(chapter.number))
            roles = {_key(value) for value in [tag, name, *character.get('aliases', [])]}
            credits = [_recorded_cast(voice, roles, *recordings[voice])]
        elif engine == 'elevenlabs':
            voice_id = character.get('elevenlabs_voice_id')
            voice_name = voice_names.get(voice_id) or 'Voice name unavailable'
            credits = [f'ElevenLabs: {voice_name} — https://elevenlabs.io' if voice_id
                       else 'ElevenLabs (voice not assigned) — https://elevenlabs.io']
        elif engine == 'kokoro':
            voices = [voice for voice in character.get('voices', []) if float(voice.get('strength', 1)) > 0]
            names = [KOKORO_VOICES.get(voice.get('id'), {}).get('name') or voice.get('id', 'Unknown')
                     for voice in voices]
            credits = [('Kokoro: ' + ', '.join(names) if names else 'Kokoro (voice not assigned)')
                       + ' — https://huggingface.co/hexgrad/Kokoro-82M']
        else:
            credits = [engine]
        lines.append(f'{name}: ' + '; '.join(credits))
    return 'Cast:\n' + '\n'.join(lines) if lines else ''


def append_credits(description, sections, *, sounds=None):
    """Keep the author's notes first and regenerate the ordered credit sections."""
    description = description.replace('\r\n', '\n').strip()
    if any(section.startswith('Book credits:\n') for section in sections):
        prefixes = '|'.join([re.escape(label + ':') for _, label in FIELDS] + [re.escape(GUTENBERG_CREDIT)])
        description = re.sub(
            rf'(?:^|\n\n)Book credits:(?:\n(?:{prefixes}) [^\n]*)+',
            '', description).strip()
    # Refresh generated blocks in saved descriptions, including legacy sound
    # credits that listed excerpt times. Notes are separate paragraphs.
    headings = 'Cast|Sound effects' if sounds is not None else 'Cast'
    description = re.sub(rf'(?:^|\n\n)(?:{headings}):\n.*?(?=\n\n|\Z)', '', description,
                         flags=re.DOTALL).strip()
    parts = [description, *sections]
    if sounds:
        parts.append('Sound effects:\n' + sounds)
    return '\n\n'.join(filter(None, parts))
