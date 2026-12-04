"""Book voice assignments used to annotate, rather than prohibit, reuse."""
from pathlib import Path
from types import SimpleNamespace


def assignments(chapter):
    from flask import g, has_request_context
    key = (chapter.bookdir, chapter.chapterdir)
    if has_request_context() and key in g.get('voice_assignments', {}):
        return g.voice_assignments[key]
    import const
    from .characters import get_book_catalog
    from artifact_editor.book.source import AUDIO_EXTENSIONS, citation

    book = SimpleNamespace(bookdir=Path(const.LIBRARY_DIR) / chapter.bookdir)
    audio = book.bookdir / 'source/audio'
    multi_actor = set()
    if audio.is_dir():
        for directory in audio.iterdir():
            if not directory.is_dir():
                continue
            performers = set()
            for path in directory.iterdir():
                if not path.is_file() or path.suffix.lower() not in AUDIO_EXTENSIONS:
                    continue
                credit = citation(book, str(path.relative_to(book.bookdir / 'source')))
                cast = {c['performer'].strip().casefold() for c in credit.get('cast', [])
                        if c.get('performer', '').strip()}
                performers.update(cast or {credit.get('artist', '').strip().casefold()} - {''})
            if len(performers) > 1:
                multi_actor.add(directory.name)
    result = {}
    records = get_book_catalog(chapter)
    for tag, record in records.items():
        if record.get('has_voice') is False:
            continue
        engine = record.get('tts_engine') or 'kokoro'
        if engine == 'elevenlabs' and record.get('elevenlabs_voice_id'):
            key = 'elevenlabs:' + record['elevenlabs_voice_id']
        elif engine.startswith('source:') and engine.removeprefix('source:') not in multi_actor:
            key = engine
        else:
            continue
        result.setdefault(key, {})[tag] = record.get('name') or tag
    if has_request_context():
        if 'voice_assignments' not in g:
            g.voice_assignments = {}
        g.voice_assignments[key] = result
    return result


def usage_label(usage, key, character_tag=None):
    names = sorted({name for tag, name in usage.get(key, {}).items() if tag != character_tag})
    return ' · Used by ' + ', '.join(names) if names else ''
