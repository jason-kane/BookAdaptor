"""Delete canonical book characters independently of the current chapter's cast."""

from .characters import _book_id_for
from artifact_editor.db.models import Book, Character
import artifact_editor.db.session as session
from sqlalchemy.orm import Session
from sqlalchemy import select


def delete_book_character(chapter, character_tag):
    with Session(session.get_engine(), expire_on_commit=False) as db:
        book_id = _book_id_for(chapter, db)
        if book_id is None:
            return False
        record = db.scalar(select(Character).where(
            Character.book_id == book_id, Character.tag == character_tag,
        ).with_for_update())
        if record is None:
            return False
        # Phrase.speaker_id uses ON DELETE SET NULL and image associations use
        # ON DELETE CASCADE. Historical speaker text remains as an orphan anchor;
        # side-effect-free lookup prevents it from recreating this identity.
        book = db.get(Book, book_id, with_for_update=True)
        deleted_tags = list((book.settings or {}).get("deleted_character_tags", []))
        if character_tag not in deleted_tags:
            deleted_tags.append(character_tag)
        book.settings = {**(book.settings or {}), "deleted_character_tags": deleted_tags}
        db.delete(record)
        db.commit()
        return True
