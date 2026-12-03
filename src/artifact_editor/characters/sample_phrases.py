"""Read dialogue for voice previews without generating audio."""
from pathlib import Path
import random


def random_character_phrase(chapter, character_tag, current=''):
    import const
    from .characters import get_all_characters, get_character, resolve_character_tag
    from artifact_editor.chapter.chapter import Chapter
    from artifact_editor.tts.source_audio import tokens

    record = get_character(chapter, character_tag)
    if not record:
        return None
    tag = record.get('tag') or character_tag
    records = get_all_characters(chapter, is_global=True)
    records.setdefault(tag, record)
    root = Path(const.LIBRARY_DIR) / chapter.bookdir / 'chapter'
    numbers = sorted(int(path.name) for path in root.iterdir()
                     if path.is_dir() and path.name.isdigit()) if root.is_dir() else [chapter.number]
    phrases = set()
    for number in numbers:
        local = chapter if number == chapter.number else Chapter(
            chapter.author, chapter.title, number, language=chapter.language)
        for phrase in local.get_xml().find_all('phrase'):
            text = phrase.get_text(' ', strip=True)
            if phrase.get('type') == 'dinkus' or not tokens(text):
                continue
            try:
                speaker = resolve_character_tag(records, phrase.get('speaker') or 'Narrator')
            except ValueError:
                continue
            if speaker == tag:
                phrases.add(text)
    alternatives = phrases - {current.strip()}
    return random.choice(sorted(alternatives or phrases)) if phrases else None
