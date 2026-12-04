"""Live character appearances, cached only within one web request."""
from collections import defaultdict
from pathlib import Path


def appearance_counts(chapter, whole_book=False):
    from flask import g, has_request_context
    import const
    from .characters import get_book_catalog, resolve_character_tag
    from artifact_editor.chapter.chapter import Chapter
    from artifact_editor.tts.source_audio import tokens

    key = (chapter.bookdir, chapter.number, chapter.language, whole_book)
    cache = g.get('character_appearance_counts', {}) if has_request_context() else {}
    if key in cache:
        return cache[key]
    records = get_book_catalog(chapter)

    def identity(name):
        try:
            return resolve_character_tag(records, name)
        except ValueError:
            # Ambiguous aliases cannot reliably be credited to either person.
            return None

    numbers = [chapter.number]
    root = Path(const.LIBRARY_DIR) / chapter.bookdir / 'chapter'
    if whole_book and root.is_dir():
        numbers = sorted({chapter.number} | {int(p.name) for p in root.iterdir()
                         if p.is_dir() and p.name.isdigit()})
    counts = defaultdict(lambda: {'visual': 0, 'audio': 0})
    for number in numbers:
        local = chapter if number == chapter.number else Chapter(
            chapter.author, chapter.title, number, language=chapter.language)
        xml = local.get_xml()
        for phrase in xml.find_all('phrase'):
            if phrase.get('type') == 'dinkus' or not tokens(phrase.get_text(' ')):
                continue
            tag = identity(phrase.get('speaker') or 'Narrator')
            if tag:
                counts[tag]['audio'] += 1
        for image in xml.find_all('image'):
            tags = {identity(name.strip()) for name in image.get('scene_characters', '').split(',')
                    if name.strip()}
            for tag in tags - {None}:
                counts[tag]['visual'] += 1
    result = dict(counts)
    if has_request_context():
        cache[key] = result
        g.character_appearance_counts = cache
    return result


def appearance_summary(chapter, character_tag, whole_book=False):
    counts = appearance_counts(chapter, whole_book).get(character_tag, {'visual': 0, 'audio': 0})
    label = 'Whole book' if whole_book else f'Chapter {chapter.number}'
    return f"{label}: {counts['visual']} visual appearances · {counts['audio']} spoken phrases"


def sort_character_tabs(chapter, catalog, whole_book=False):
    counts = appearance_counts(chapter, whole_book)
    def key(item):
        tag, record = item
        appearances = counts.get(tag, {})
        score = appearances.get('visual', 0) + 0.25 * appearances.get('audio', 0)
        return (-score, record.get('name', tag).casefold(), tag)
    return dict(sorted(catalog.items(), key=key))


def character_has_voice(chapter, character, whole_book=False):
    """Honor an explicit choice; otherwise use dialogue in the displayed scope."""
    if 'has_voice' in character:
        return character['has_voice']
    counts = appearance_counts(chapter, whole_book).get(character['tag'], {})
    return counts.get('audio', 0) > 0


def character_is_visible(chapter, character, whole_book=False, counts=None):
    """Use the explicit choice, otherwise derive visibility from illustration usage."""
    if character['tag'] == 'Narrator':
        from .narrator import narrator_is_character
        if not narrator_is_character(chapter):
            return False
    if 'is_visible' in character:
        return character['is_visible']
    counts = appearance_counts(chapter, whole_book) if counts is None else counts
    return counts.get(character['tag'], {}).get('visual', 0) > 0
