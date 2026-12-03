"""Resolve character references only when constructing animation workflow fields."""
import re


def expand_character_references(chapter, image, prompt):
    """Keep authored prompts intact; use fresh character appearances for each export."""
    if not prompt or not re.search(r'\[[^\[\]\n]+\]', prompt):
        return prompt

    from artifact_editor.characters import characters

    catalog = characters.get_all_characters(chapter, is_global=True)
    for tag, local in characters.get_all_characters(chapter).items():
        if tag in catalog:
            catalog[tag] = {**catalog[tag], 'alias': local.get('alias', catalog[tag].get('alias', []))}
        else:
            catalog[tag] = local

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
            description = characters.character_description_at(record, chapter.number, phrase_index)
        if not description or not description.strip():
            return match.group(0)
        name = record.get('name') or tag.replace('_', ' ')
        return f'{name} ({description.strip()})'

    return re.sub(r'\[([^\[\]\n]+)\]', replace, prompt)
