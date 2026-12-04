#!/usr/bin/env python3
"""Read-only inventory of relational and legacy character catalogs.

Run from the repository with DATABASE_URL configured:
  python scripts/audit_characters.py --library /path/to/library
The command never writes to the database or library.
"""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path
import sys

ROOT = (Path(__file__).resolve().parents[1]
        if globals().get("__file__", "<stdin>") != "<stdin>" else Path.cwd())
sys.path.insert(0, str(ROOT / "src"))

from sqlalchemy import inspect, select, text  # noqa: E402
from artifact_editor.db.models import Author, Book, Chapter, Character  # noqa: E402
from artifact_editor.db.session import get_engine  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

FIELDS = ("name", "description", "aliases", "age", "gender", "tts_engine",
          "pronunciation_filter", "reference_asset_id", "attributes")


def _jsonable(value):
    if hasattr(value, "hex"):
        return str(value)
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


def database_inventory():
    with Session(get_engine()) as db:
        authors = {row.id: row.name for row in db.scalars(select(Author)).all()}
        books = {row.id: row for row in db.scalars(select(Book)).all()}
        chapters = {row.id: row for row in db.scalars(select(Chapter)).all()}
        has_chapter_id = "chapter_id" in {column["name"] for column in inspect(db.bind).get_columns("characters")}
        chapter_ids = {}
        if has_chapter_id:
            chapter_ids = dict(db.execute(text("SELECT id, chapter_id FROM characters")).all())
        rows = db.scalars(select(Character).order_by(Character.book_id, Character.tag, Character.id)).all()
        records = []
        for row in rows:
            book = books.get(row.book_id)
            chapter_id = chapter_ids.get(row.id)
            chapter = chapters.get(chapter_id) if chapter_id else None
            data = row.as_dict()
            records.append({"id": str(row.id), "book_id": str(row.book_id),
                "book": {"author": authors.get(book.author_id), "title": book.title} if book else None,
                "chapter_id": str(chapter_id) if chapter_id else None,
                "chapter_number": chapter.number if chapter else None, "tag": row.tag,
                **{field: _jsonable(data.get(field)) for field in FIELDS}})
    groups = defaultdict(list)
    for record in records:
        groups[(record["book_id"], record["tag"])].append(record)
    duplicates = []
    for (book_id, tag), group in groups.items():
        if len(group) < 2:
            continue
        conflicts = {field: sorted({json.dumps(item.get(field), sort_keys=True, default=str) for item in group})
                     for field in FIELDS if len({json.dumps(item.get(field), sort_keys=True, default=str) for item in group}) > 1}
        duplicates.append({"book_id": book_id, "tag": tag, "ids": [item["id"] for item in group],
                           "chapter_owned_ids": [item["id"] for item in group if item["chapter_id"]],
                           "conflicting_fields": conflicts})
    return {"rows": records, "chapter_owned_rows": [r for r in records if r["chapter_id"]],
            "duplicate_book_tag": duplicates}


def legacy_inventory(root: Path):
    catalogs = []
    global_refs = []
    for path in sorted(root.rglob("characters.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("catalog root is not an object")
            catalog = {"path": str(path), "scope": "chapter" if "chapter" in path.parts else "book",
                       "entries": []}
            for tag, value in data.items():
                entry = value if isinstance(value, dict) else {"value": value}
                catalog["entries"].append({"tag": tag, "name": entry.get("name"),
                                           "is_global": bool(entry.get("is_global")),
                                           "fields": sorted(entry)})
                if entry.get("is_global"):
                    global_refs.append({"path": str(path), "tag": tag, "name": entry.get("name")})
            catalogs.append(catalog)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            catalogs.append({"path": str(path), "error": str(exc)})
    return {"catalogs": catalogs, "shared_global_catalog_references": global_refs}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path, default=ROOT / "active",
                        help="library root to scan (default: ./active)")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    args = parser.parse_args()
    report = {"database": database_inventory(), "legacy": legacy_inventory(args.library)}
    if args.format == "json":
        print(json.dumps(report, indent=2, ensure_ascii=False, default=str))
        return
    db = report["database"]
    legacy = report["legacy"]
    print(f"Database character rows: {len(db['rows'])}")
    print(f"Chapter-owned rows: {len(db['chapter_owned_rows'])}")
    print(f"Duplicate book/tag groups: {len(db['duplicate_book_tag'])}")
    for item in db["duplicate_book_tag"]:
        print(f"  {item['book_id']} / {item['tag']}: ids={item['ids']}; chapter_owned={item['chapter_owned_ids']}; conflicts={json.dumps(item['conflicting_fields'], ensure_ascii=False)}")
    print(f"Legacy catalogs: {len(legacy['catalogs'])}")
    print(f"References marked is_global: {len(legacy['shared_global_catalog_references'])}")
    for item in legacy["shared_global_catalog_references"]:
        print(f"  {item['path']} :: {item['tag']} ({item['name']})")
    for item in legacy["catalogs"]:
        if "error" in item:
            print(f"  unreadable {item['path']}: {item['error']}")


if __name__ == "__main__":
    main()
