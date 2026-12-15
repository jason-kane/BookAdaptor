"""Read-only cover fallbacks shared by library image requests."""
from pathlib import Path

from bs4 import BeautifulSoup


def first_frame(book, author, title):
    """Find the first available timeline image, then unselected frame assets."""
    from artifact_editor.chapter.persistence import uses_postgres

    from .storage import location_roots

    book = Path(book)
    allowed = [book.resolve(), *( (root / author / title).resolve()
                                for root in location_roots().values())]

    def available(path):
        return path.is_file() and any(path.resolve().is_relative_to(root) for root in allowed)

    chapters = book / 'chapter'
    if not chapters.is_dir():
        return None
    directories = sorted(
        (path for path in chapters.iterdir()
         if path.is_dir() and path.name.split('_')[0].isdigit()),
        key=lambda path: (int(path.name.split('_')[0]), path.name),
    )
    for chapter in directories:
        tree = None
        if uses_postgres():
            from artifact_editor.db.chapter_content import read_content
            tree = read_content(author=author, title=title,
                                number=int(chapter.name.split('_')[0]), language='english')
        if tree is None:
            for source in (chapter / 'english/chapter.xml', chapter / 'book.xml'):
                if source.is_file():
                    tree = BeautifulSoup(source.read_text(), 'xml')
                    break
        if tree is not None:
            for image in tree.find_all('image'):
                paragraph = image.find_parent('paragraph')
                if paragraph is None or not image.get('src'):
                    continue
                try:
                    index = int(paragraph['index'])
                except (KeyError, ValueError):
                    continue
                candidate = chapter / 'paragraphs' / f'{index:06d}' / image['src']
                if available(candidate):
                    return candidate
        # Older or unselected frames can exist without a saved timeline selection.
        for candidate in sorted(chapter.glob('paragraphs/*/img*.png')):
            if available(candidate):
                return candidate
    return None
