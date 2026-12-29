"""Apply saved Text wording to a single phrase without replacing the split."""
from difflib import SequenceMatcher
from hashlib import sha256
import json
from pathlib import Path

from .phrase_boundaries import apply_projection, invalidate_phrase, phrase_text_edit


def _rebase_cues(soup, first, old_words, new_words):
    """Keep word-anchored sounds on surviving words or their replacements."""
    delta = len(new_words) - len(old_words)
    changes = SequenceMatcher(None, old_words, new_words, autojunk=False).get_opcodes()
    updated = []
    for sound in soup.find_all('sound', anchor_word=True):
        offset = int(sound['anchor_word']) - first
        if offset < 0:
            continue
        if offset >= len(old_words):
            target = offset + delta
        else:
            _, a, _, c, d = next(change for change in changes if change[1] <= offset < change[2])
            target = min(c + min(offset - a, max(d - c - 1, 0)), len(new_words) - 1)
        if offset != target:
            sound['anchor_word'] = str(first + target)
            updated.append(sound)
    return updated


def _recorded_clip(chapter, phrase):
    from artifact_editor.characters.characters import get_character
    from artifact_editor.tts.source_audio import locate

    speaker = get_character(chapter, phrase.get('speaker', 'Narrator')) or {}
    engine = speaker.get('tts_engine') or ''
    if engine.startswith('source:'):
        try:
            return locate(chapter, phrase, engine.removeprefix('source:'))
        except (ValueError, OSError):
            return None
    return None


def apply_saved_phrase_text(chapter, expected_revision, render_latex):
    from filelock import FileLock
    import const
    from artifact_editor.book.pages import load_sections, sections_path, sections_revision, SectionsChangedError
    from .import_state import remember_split
    from .media_invalidation import _invalidate_steps
    from .persistence import save_records
    from .timeline import anchor_word, update_image_frames

    with (FileLock(str(Path(const.LIBRARY_DIR) / chapter.chapterdir / '.render.lock'), timeout=0),
          FileLock(str(sections_path(chapter)) + '.lock')):
        if expected_revision != sections_revision(chapter):
            raise SectionsChangedError('Text changed elsewhere. Reload the chapter and try again.')
        sections = load_sections(chapter)
        chapter.load_xml(force=True)
        soup = chapter.get_xml()
        edit = phrase_text_edit(soup, sections)
        if edit is None:
            return None

        phrase, text = edit
        before = phrase.get_text()
        first = anchor_word(phrase, 0)
        clip = _recorded_clip(chapter, phrase) if phrase.get('src') else None
        phrase.string = text
        evidence = phrase.get('speaker_evidence')
        if evidence and evidence.strip() == before.strip():
            phrase['speaker_evidence'] = evidence.replace(before.strip(), text.strip(), 1)
        audio_kept = clip is not None and _recorded_clip(chapter, phrase) == clip
        if not audio_kept:
            invalidate_phrase(phrase)

        projection = apply_projection(soup, sections)
        records = [item['phrase'] for item in projection]
        phrase['latex'] = render_latex(next(item['ops'] for item in projection if item['phrase'] is phrase))
        records.extend(_rebase_cues(soup, first, before.split(), text.split()))
        if not audio_kept:
            images = [(image, image.get('frames')) for image in soup.find_all('image')]
            update_image_frames(soup)
            records.extend(image for image, frames in images if image.get('frames') != frames)
        save_records(chapter, records)
        fingerprint = sha256(json.dumps(sections, ensure_ascii=False, sort_keys=True,
                                        separators=(',', ':')).encode()).hexdigest()
        remember_split(chapter, fingerprint)
        steps = {'textoviva_rerender'}
        if not audio_kept:
            steps.add('chapter_missing_audio')
        _invalidate_steps(chapter, steps)
        return str(phrase['index']), audio_kept
