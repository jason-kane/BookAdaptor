"""Delete canonical book characters independently of the current chapter's cast."""

from artifact_editor.db.models import Character, Book
import artifact_editor.db.session as session
from sqlalchemy.orm import Session
from sqlalchemy import select


def delete_book_character(chapter, character_tag):
    
    with Session(session.get_engine(), expire_on_commit=False) as db:
        book = db.scalar(select(Book).where(Book.id == chapter.book_id))
        character = db.scalar(select(Character).where(Character.tag == character_tag, Character.book_id == book.id))
        db.delete(character)
        db.commit()
    
    # # Read affected references before writing, so a malformed catalog cannot
    # # silently leave a dangling reference or cause unrelated records to be lost.
    # updates = []
    # root = Path(const.LIBRARY_DIR) / chapter.bookdir / 'chapter'
    # for path in root.glob('*/characters.json'):
    #     try:
    #         references = json.loads(path.read_text())
    #         if not isinstance(references, dict):
    #             raise ValueError('Character catalog must be an object')
    #     except (OSError, ValueError) as error:
    #         raise ValueError(f'Cannot read chapter character catalog: {path.parent.name}') from error
    #     if character_tag in references:
    #         references.pop(character_tag)
    #         reference_chapter = SimpleNamespace(chapterdir=str(path.parent.relative_to(const.LIBRARY_DIR)))
    #         updates.append((reference_chapter, references))
    # for reference_chapter, references in updates:
    #     save_characters(reference_chapter, references)
    # catalog.pop(character_tag)
    # save_characters(chapter, catalog, is_global=True)
    return True
