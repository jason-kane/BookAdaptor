#!/usr/bin/env python3
"""Explicitly import one book's legacy character catalogs into PostgreSQL."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from artifact_editor.characters.consolidation import import_legacy_book_characters  # noqa: E402
from artifact_editor.db.session import get_engine  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--book-id", required=True)
    parser.add_argument("--book-root", required=True, type=Path)
    parser.add_argument("--global-catalog", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    with Session(get_engine(), expire_on_commit=False) as db:
        report = import_legacy_book_characters(
            db, args.book_id, args.book_root,
            global_catalog=args.global_catalog, dry_run=args.dry_run,
        )
        if not args.dry_run:
            db.commit()
        print(json.dumps(report, indent=2, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
