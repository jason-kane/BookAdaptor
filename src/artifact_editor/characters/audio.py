"""Book-wide speech regeneration for one character."""
from contextlib import nullcontext
from pathlib import Path

from filelock import FileLock

import const
from . import characters


def voice_identity(record):
    """Only changes that affect the active speech provider invalidate speech."""
    engine = record.get('tts_engine') or 'kokoro'
    if engine == 'elevenlabs':
        from artifact_editor.tts.elevenlabs import configuration
        return engine, configuration(record)
    if engine == 'kokoro':
        return engine, record.get('voices', []), record.get('voice_language'), record.get('voice_accent')
    return (engine,)


def invalidate_changed_voice(chapter, tag, previous, current, *, book_wide):
    """Remove obsolete phrase audio, preserving provider caches for reuse."""
    if voice_identity(previous) == voice_identity(current):
        return
    from artifact_editor.chapter.chapter import Chapter
    from artifact_editor.phrases.phrases import get_wavfile_filename
    from artifact_editor.chapter.media_invalidation import invalidate_chapter_video, _invalidate_steps

    root = Path(const.LIBRARY_DIR) / chapter.bookdir / 'chapter'
    numbers = sorted(int(path.name) for path in root.iterdir()
                     if path.is_dir() and path.name.isdigit()) if book_wide and root.is_dir() else [chapter.number]
    for number in numbers:
        local = chapter if number == chapter.number else Chapter(
            chapter.author, chapter.title, number, language=chapter.language)
        records = characters.get_all_characters(local, is_global=True)
        records.update(characters.get_all_characters(local))
        records[tag] = previous
        changed = False
        for phrase in local.get_xml().find_all('phrase'):
            if phrase.get('type') == 'dinkus':
                continue
            try:
                speaker = characters.resolve_character_tag(records, phrase.get('speaker') or 'Narrator')
            except ValueError:
                continue
            if speaker != tag:
                continue
            wav = Path(get_wavfile_filename(phrase, local))
            for stale in (wav, Path(str(wav) + '.pronunciation'),
                          Path(str(wav) + '.pronunciation.txt'), wav.with_suffix('.pronunciation.txt')):
                stale.unlink(missing_ok=True)
            changed = True
        if changed:
            invalidate_chapter_video(local)
            _invalidate_steps(local, {'chapter_missing_audio'})


def recorded_preview(chapter, character_tag):
    """Extract a random aligned passage for this character without replacing speech."""
    import random
    import tempfile
    from artifact_editor.chapter.chapter import Chapter
    from artifact_editor.tts.source_audio import extract, locate, tokens

    record = characters.get_character(chapter, character_tag)
    engine = record.get('tts_engine') or ''
    if not engine.startswith('source:'):
        raise ValueError('Select a recorded audio source to preview it.')
    voice = engine.removeprefix('source:')
    tag = record.get('tag') or character_tag
    records = characters.get_all_characters(chapter, is_global=True)
    records.setdefault(tag, record)
    root = Path(const.LIBRARY_DIR) / chapter.bookdir / 'chapter'
    numbers = [int(path.name) for path in root.iterdir()
               if path.is_dir() and path.name.isdigit()] if root.is_dir() else []
    random.shuffle(numbers)
    for number in numbers:
        local = chapter if number == chapter.number else Chapter(
            chapter.author, chapter.title, number, language=chapter.language)
        phrases = []
        for phrase in local.get_xml().find_all('phrase'):
            if phrase.get('type') == 'dinkus' or not tokens(phrase.get_text(' ')):
                continue
            try:
                speaker = characters.resolve_character_tag(records, phrase.get('speaker') or 'Narrator')
            except ValueError:
                continue
            if speaker == tag:
                phrases.append(phrase)
        random.shuffle(phrases)
        for phrase in phrases:
            try:
                locate(local, phrase, voice)
            except (ValueError, OSError):
                continue
            cache = Path(const.LIBRARY_DIR) / chapter.chapterdir / 'audio_temp_cache'
            cache.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=cache, suffix='.wav', delete=False) as output:
                filename = Path(output.name)
            try:
                extract(local, phrase, filename, voice)
            except Exception:
                filename.unlink(missing_ok=True)
                raise
            return filename.name
    raise ValueError('No aligned recording is available for this character in this source. Review the Source tab.')


def regenerate_character_audio(chapter, character_tag, progress=None):
    from artifact_editor.chapter.chapter import Chapter
    from artifact_editor.phrases.phrases import generate_all_audio
    from artifact_editor.llm import configure_character_voice
    from artifact_editor.tts.source_audio import tokens as spoken_tokens
    from artifact_editor.chapter.media_invalidation import (
        invalidate_chapter_video, invalidate_insufficient_animations,
    )

    record = configure_character_voice(chapter, character_tag, infer_demographics=False)
    tag = record['tag']
    records = characters.get_all_characters(chapter, is_global=True)
    records.setdefault(tag, record)
    # Include unambiguous historic display names and aliases as well as tags.
    speaker_tags = {characters.name_to_tag(tag)}
    for name in characters.character_names(tag, record):
        try:
            if characters.resolve_character_tag(records, name) == tag:
                speaker_tags.add(characters.name_to_tag(name))
        except ValueError:
            continue
    root = Path(const.LIBRARY_DIR) / chapter.bookdir / 'chapter'
    numbers = sorted(int(path.name) for path in root.iterdir() if path.is_dir() and path.name.isdigit())
    count = 0
    source_voice = (record.get('tts_engine') or '').removeprefix('source:') if (record.get('tts_engine') or '').startswith('source:') else None
    unmatched = []
    for position, number in enumerate(numbers):
        local = chapter if number == chapter.number else Chapter(
            chapter.author, chapter.title, number, language=chapter.language)
        # The coordinator already holds the originating chapter's render lock.
        lock = nullcontext() if number == chapter.number else FileLock(
            str(Path(const.LIBRARY_DIR) / local.chapterdir / '.render.lock'))
        with lock:
            local.load_xml(force=True)
            matches = [phrase for phrase in local.get_xml().find_all('phrase')
                       if characters.name_to_tag(phrase.get('speaker', 'Narrator')) in speaker_tags
                       and phrase.get('type') != 'dinkus' and spoken_tokens(phrase.get_text(' '))]
            if not matches:
                continue
            source_indices = None
            if source_voice:
                from artifact_editor.tts.source_audio import locate
                source_indices = set()
                for phrase in matches:
                    try:
                        locate(local, phrase, source_voice)
                        source_indices.add(str(phrase['index']))
                    except ValueError:
                        unmatched.append(f'{number}:{phrase.get("index")}')
                if not source_indices:
                    continue
            def report(percent, message):
                if progress:
                    progress((position + percent / 100) / max(1, len(numbers)) * 100,
                             f'Chapter {number}: {message}')
            # Invalidate before the first audio replacement, including when
            # generation later fails after producing only some of the tracks.
            invalidate_chapter_video(local)
            try:
                options = {'phrase_indices': source_indices} if source_indices is not None else {}
                generate_all_audio(local, force=True, batch=True, progress=report,
                                   speaker_tags=speaker_tags, **options)
            finally:
                invalidate_insufficient_animations(local)
            count += len(source_indices) if source_indices is not None else len(matches)
    if unmatched:
        raise ValueError(f'Regenerated {count} tracks from {source_voice}. '
                         f'{len(unmatched)} unmatched passages kept their existing audio. Review the Source tab. '
                         f'Chapter:phrase: {", ".join(unmatched[:20])}')
    return count
