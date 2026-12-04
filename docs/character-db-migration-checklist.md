# Character database migration checklist

Work units follow the supplied plan order. Mark an item complete only after its
implementation and stated verification are finished.

- [x] 1. Read-only audit command; exercised against live database and legacy library.
- [x] 2. Consolidation policy and representative fixture verification.
- [x] 3. Explicit side-effect-free book catalog and lookup reads.
- [x] 4. Explicit book character creation and duplicate handling.
- [x] 5. Targeted character field updates.
- [x] 6. Normalized voice persistence.
- [x] 7. Transactional chapter-row consolidation.
- [x] 8. Legacy catalog importer with dry run and rollback.
- [x] 9. Convert character editing routes.
- [x] 10. Persistent merge and deletion.
- [x] 11. Remove character scope controls and chapter import routes.
- [x] 12. Convert extraction and speaker assignment.
- [x] 13. Convert appearance and Director workflows.
- [x] 14. Convert image and audio consumers.
- [x] 15. Convert MCP and remaining utility readers; runtime file access is isolated to the importer.
- [x] 16. Add the book-owned character schema migration and final ORM model; migration verification remains part of unit 17/18.
- [x] 17. Integrated regression checks; focused suites passed (331 core tests, 64 related tests plus 9 subtests, and 14 MCP control tests). Full repository collection remains unavailable on this host because the vendored `tmp/source-alignment/mamba` tree requires Tkinter, and several broader fixtures depend on `/active` and the `home` package runtime.
- [x] 18. Live cutover; backed up PostgreSQL before writes, imported legacy catalogs, applied revision `0008`, restarted affected workers, verified the live UI/MCP/database, then archived and checksum-verified the legacy catalogs.

## Audit snapshot

The read-only audit on 2026-12-03 reported 43 database character rows, including
4 chapter-owned rows and 3 duplicate `(book_id, tag)` groups. It found 214
legacy `characters.json` catalogs and 520 entries marked `is_global`. The full
machine-readable output was written to `/tmp/character-audit.json` during this
run; rerun `python scripts/audit_characters.py --library <library-root> --format
json` to refresh it. No database or library rows were changed.

## Live cutover record

The pre-cutover PostgreSQL backup is `/tmp/bookadaptor-character-cutover-20261203.dump`. The legacy catalog archive is `/active/.legacy-character-catalogs-20261203.tar.gz`, with checksum manifest at `/active/.legacy-character-catalogs-20261203.manifest.json`. Post-cutover audit found 152 database character rows, zero chapter-owned rows, zero duplicate `(book_id, tag)` groups, and zero remaining legacy catalog files. A sample book returned 41 character cards through both the UI endpoint and MCP. No generation jobs were launched.

## Final character schema

`characters` now has one row per `(book_id, tag)` and no chapter membership
column. `chapter_characters` is removed. Phrases and image associations keep
their existing character foreign keys for usage history; character deletion
continues to clear phrase speaker IDs and delete image associations through
their foreign key actions. Alembic revision `0008` consolidates duplicates,
repoints phrase and image references, records scalar conflicts in character
attributes, and drops the old membership structures.
