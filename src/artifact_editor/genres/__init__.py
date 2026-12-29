"""Book-selected genre context shared by source analysis and visual review.

Selections live in the book's config.json as a list of stable IDs. They are read
fresh at review boundaries, never inferred from a title, actor, or draft prompt.
Add labels to GENRES and optional reusable domain knowledge to a sibling module;
register those modules in RULES. Rules interpret source data, not prescribe a
particular story's cast, outcome, setting, or camera composition.
"""
from collections.abc import Iterable
import json
from pathlib import Path

from . import baseball, litrpg

# IDs contain no whitespace so the same values work in the book multi-select.
GENRES = {
    'adventure': 'Adventure',
    'baseball': 'Baseball',
    'comedy': 'Comedy',
    'drama': 'Drama',
    'fable': 'Fable',
    'fantasy': 'Fantasy',
    'folklore': 'Folklore',
    'historical-fiction': 'Historical fiction',
    'horror': 'Horror',
    'litrpg': 'LitRPG',
    'mystery': 'Mystery',
    'poetry': 'Poetry',
    'romance': 'Romance',
    'science-fiction': 'Science fiction',
    'sports': 'Sports',
}
RULES = {'baseball': baseball.GUIDANCE, 'litrpg': litrpg.GUIDANCE}


def normalize(value: object) -> list[str]:
    """Validate persisted/form selections and canonicalize order and duplicates."""
    if not isinstance(value, list) or any(not isinstance(item, str) or item not in GENRES for item in value):
        raise ValueError('Genres must be a list of supported genre IDs')
    return [key for key in GENRES if key in value]


def load_book_genres(book: object) -> list[str]:
    """Read book-level selections, ignoring chapter overrides and stale config caches."""
    import const

    path = Path(const.LIBRARY_DIR) / book.bookdir / 'config.json'
    try:
        config = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return []
    return normalize(config.get('genres', []))


def prompt_guidance(genres: Iterable[str]) -> str:
    """Supply only selected genre knowledge, subordinate to the actual narration."""
    selected = normalize(list(genres))
    if not selected:
        return ''
    rules = '\n'.join(RULES[key] for key in selected if key in RULES)
    return ('\nBOOK GENRES: ' + ', '.join(GENRES[key] for key in selected)
            + '\nUse genre knowledge only where the source establishes that context. '
            'The narration controls the actors, setting, sequence and actual outcome; '
            'genre conventions are not evidence that an event occurred.\n' + rules + '\n')
