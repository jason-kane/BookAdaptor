"""Live character appearances, cached only within one web request."""
from collections import defaultdict
from pathlib import Path


def appearance_counts(chapter, book_scope=False):
    from flask import g, has_request_context
    import const
    from .characters import get_all_characters, resolve_character_tag
    from artifact_editor.chapter.chapter import Chapter
    from artifact_editor.tts.source_audio import tokens

    key = (chapter.bookdir, chapter.number, chapter.language, book_scope)
    cache = g.get('character_appearance_counts', {}) if has_request_context() else {}
    if key in cache:
        return cache[key]
    records = get_all_characters(chapter, is_global=True)

    def identity(name):
        try:
            return resolve_character_tag(records, name)
        except ValueError:
            # Ambiguous aliases cannot reliably be credited to either person.
            return None

    numbers = [chapter.number]
    if book_scope:
        root = Path(const.LIBRARY_DIR) / chapter.bookdir / 'chapter'
        if root.is_dir():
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


def appearance_summary(chapter, character_tag, book_scope=False):
    counts = appearance_counts(chapter, book_scope).get(character_tag, {'visual': 0, 'audio': 0})
    scope = 'Whole book' if book_scope else f'Chapter {chapter.number}'
    return f"{scope}: {counts['visual']} visual appearances · {counts['audio']} spoken phrases"


def sort_character_tabs(chapter, catalog, book_scope=False):
    counts = appearance_counts(chapter, book_scope)
    def key(item):
        tag, record = item
        appearances = counts.get(tag, {})
        score = appearances.get('visual', 0) + 0.25 * appearances.get('audio', 0)
        return (-score, record.get('name', tag).casefold(), tag)
    return dict(sorted(catalog.items(), key=key))


def character_has_voice(chapter, character, book_scope=False):
    """Honor an explicit choice; otherwise use dialogue in the displayed scope."""
    if 'has_voice' in character:
        return character['has_voice']
    counts = appearance_counts(chapter, book_scope).get(character['tag'], {})
    return counts.get('audio', 0) > 0


def character_is_visible(chapter, character, book_scope=False, counts=None):
    """Use the explicit choice, otherwise derive visibility from illustration usage."""
    if character['tag'] == 'Narrator':
        from .narrator import narrator_is_character
        if not narrator_is_character(chapter):
            return False
    if 'is_visible' in character:
        return character['is_visible']
    counts = appearance_counts(chapter, book_scope) if counts is None else counts
    return counts.get(character['tag'], {}).get('visual', 0) > 0
