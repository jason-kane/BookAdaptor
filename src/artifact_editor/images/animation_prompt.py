"""Resolve character references only when constructing animation workflow fields."""
import re


def expand_character_references(chapter, image, prompt):
    """Keep authored prompts intact; use fresh character appearances for each export."""
    if not prompt or not re.search(r'\[[^\[\]\n]+\]', prompt):
        return prompt

    from artifact_editor.characters import characters
    from artifact_editor.images.script_shots import called

    catalog = characters.get_book_catalog(chapter)

    phrase = image.find_next('phrase')
    if phrase is None:
        phrase = image.find_previous('phrase')
    phrase_index = int(phrase.get('index', -1)) if phrase is not None else -1

    def replace(match):
        tag = characters.resolve_character_tag(catalog, match.group(1).strip())
        if tag is None:
            return match.group(0)
        record = catalog[tag]
        description = image.get(f'{tag}_description', '')
        if not description:
            description = characters.character_description_at(record, chapter.number, phrase_index, bookdir=getattr(chapter, "bookdir", None))
        if not description or not description.strip():
            return match.group(0)
        name = called(image, record.get('name') or tag.replace('_', ' '))
        return f'{name} ({description.strip()})'

    return re.sub(r'\[([^\[\]\n]+)\]', replace, prompt)
