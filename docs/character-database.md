# Character database ownership

Characters are canonical book records keyed by `(book_id, tag)`. Chapter and
phrase content references the canonical record for usage and appearance history;
chapter membership is not stored. Normal application reads never import legacy
catalog files. Use `scripts/import_legacy_characters.py` for the explicit
book-scoped import, and `scripts/audit_characters.py` for a read-only inventory.

Alembic revision `0008` merges duplicate rows and redirects phrase and image
references before enforcing the unique book/tag constraint. The same migration
removes the obsolete `characters.chapter_id` and `chapter_characters` table.
