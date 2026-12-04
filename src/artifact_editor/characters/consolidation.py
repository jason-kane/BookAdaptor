"""Deterministic, reviewable rules for consolidating duplicate characters."""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy

SCALAR_FIELDS = ("name", "description", "age", "gender", "pronunciation_filter",
                 "reference_asset_id")
VOICE_FIELDS = ("tts_engine", "voices", "kokoro_config", "elevenlabs_config")


def survivor_key(record):
    """Prefer a book row, then earliest chapter, creation time, and UUID."""
    return (0 if not record.get("chapter_id") else 1,
            int(record.get("chapter_number") or 0),
            str(record.get("created_at") or ""), str(record.get("id") or ""))


def merge_character_data(records, *, preferred_id=None):
    """Return `(survivor, conflicts)` without mutating any input record.

    The first item after deterministic sorting supplies the UUID and nonempty
    values. Missing fields are filled from later records. Conflicting nonempty
    values are retained in the report for human review.
    """
    if not records:
        raise ValueError("At least one character record is required")
    ordered = sorted((deepcopy(record) for record in records),
                     key=lambda row: (0 if preferred_id is not None
                                      and str(row.get("id")) == str(preferred_id) else 1,
                                      survivor_key(row)))
    result = ordered[0]
    conflicts = {}

    def nonempty(value):
        return value is not None and value != "" and value != [] and value != {}

    def normalized(field, value):
        if field != "voices" or not isinstance(value, list):
            return value
        result = []
        for voice in value:
            if not isinstance(voice, dict) or not voice.get("id"):
                continue
            item = {"id": str(voice["id"])}
            if voice.get("strength") is not None:
                item["strength"] = float(voice["strength"])
            result.append(item)
        return result

    def merge_scalar(field):
        values = []
        for row in ordered:
            value = normalized(field, row.get(field))
            if nonempty(value) and value not in values:
                values.append(value)
        if values:
            result[field] = values[0]
        if len(values) > 1:
            conflicts[field] = values

    for field in SCALAR_FIELDS + VOICE_FIELDS:
        merge_scalar(field)

    aliases = []
    for row in ordered:
        for alias in row.get("aliases") or row.get("alias", []) or []:
            if alias not in aliases:
                aliases.append(alias)
    result["aliases"] = aliases
    result.pop("alias", None)

    attributes = dict(result.get("attributes") or {})
    for row in ordered[1:]:
        for key, value in (row.get("attributes") or {}).items():
            if key not in attributes or not nonempty(attributes[key]):
                attributes[key] = deepcopy(value)
            elif nonempty(value) and attributes[key] != value:
                conflicts.setdefault(f"attributes.{key}", [attributes[key]])
                if value not in conflicts[f"attributes.{key}"]:
                    conflicts[f"attributes.{key}"].append(value)
    result["attributes"] = attributes
    for field in ("is_global", "chapter_id", "alias"):
        result.pop(field, None)
        result["attributes"].pop(field, None)

    events = {}
    scanned = []
    for row in ordered:
        for event in row.get("description_timeline", []) or []:
            anchor = (int(event.get("chapter", -1)), int(event.get("phrase", -1)))
            prior = events.get(anchor)
            if prior is None:
                events[anchor] = deepcopy(event)
            elif prior != event:
                conflicts.setdefault(f"description_timeline.{anchor}", [prior])
                if event not in conflicts[f"description_timeline.{anchor}"]:
                    conflicts[f"description_timeline.{anchor}"].append(deepcopy(event))
        for number in row.get("description_timeline_scanned", []) or []:
            if number not in scanned:
                scanned.append(number)
    if events or any("description_timeline" in row for row in ordered):
        result["description_timeline"] = [events[key] for key in sorted(events)]
    if scanned or any("description_timeline_scanned" in row for row in ordered):
        result["description_timeline_scanned"] = sorted(scanned)
    return result, conflicts


def merge_book_character_rows(db, book_id, source_tag, target_tag):
    """Merge a selected source into a selected book target transactionally."""
    from sqlalchemy import select
    from artifact_editor.db.models import Character, ImageCharacter, Phrase
    from artifact_editor.db.voices import write_voice

    with db.begin_nested():
        rows = db.scalars(select(Character).where(
            Character.book_id == book_id, Character.tag.in_([source_tag, target_tag]),
        ).with_for_update()).all()
        by_tag = {row.tag: row for row in rows}
        if source_tag == target_tag or source_tag not in by_tag or target_tag not in by_tag:
            raise ValueError("Choose two different existing characters.")
        source, target = by_tag[source_tag], by_tag[target_tag]
        source_data, target_data = source.as_dict(), target.as_dict()
        for data, row in ((source_data, source), (target_data, target)):
            data.update(id=str(row.id), attributes=dict(row.attributes or {}))
        merged, conflicts = merge_character_data([target_data, source_data], preferred_id=target.id)
        target.aliases = list(dict.fromkeys([
            *(target.aliases or []), source.name,
            *(source.aliases or []), *(merged.get("aliases") or []),
        ]))
        target.aliases = [alias for alias in target.aliases
                          if alias and alias.casefold() != (target.name or target.tag).casefold()]
        for field in ("description", "age", "gender", "pronunciation_filter", "reference_asset_id"):
            if getattr(target, field) in (None, "", 2000 if field == "pronunciation_filter" else object()):
                value = merged.get(field)
                if value is not None:
                    setattr(target, field, value)
        target.attributes = merged.get("attributes") or target.attributes or {}
        if conflicts:
            target.attributes["character_merge_conflicts"] = conflicts
        voice_data = {key: merged[key] for key in (
            "tts_engine", "voice_gender", "voice_language", "voice_accent", "voices",
            "elevenlabs_voice_id", "elevenlabs_model_id", "elevenlabs_stability",
            "elevenlabs_similarity_boost") if key in merged}
        if voice_data:
            write_voice(target, voice_data, db, importing=True)
        db.query(Phrase).filter(Phrase.speaker_id == source.id).update(
            {Phrase.speaker_id: target.id, Phrase.speaker_source: target_tag},
            synchronize_session=False)
        for ref in db.scalars(select(ImageCharacter).where(
                ImageCharacter.character_id == source.id).with_for_update()).all():
            existing = db.get(ImageCharacter, (ref.image_id, target.id))
            if existing is None:
                ref.character_id = target.id
            else:
                for field in ("pose", "location", "action", "motivation", "description_override"):
                    if not getattr(existing, field):
                        setattr(existing, field, getattr(ref, field))
                db.delete(ref)
        db.delete(source)
        db.flush()
    return target, conflicts


def consolidate_book_characters(db, book_id):
    """Merge duplicate tags into book rows and redirect relational references.

    The caller owns the outer transaction. A savepoint keeps this operation
    atomic when used inside a larger importer or migration transaction.
    """
    from sqlalchemy import select
    from artifact_editor.db.models import Character, Chapter, ImageCharacter, Phrase
    from artifact_editor.db.voices import read_voice, write_voice

    report = {"merged": [], "conflicts": []}
    with db.begin_nested():
        rows = db.scalars(select(Character).where(
            Character.book_id == book_id
        ).with_for_update()).all()
        groups = {}
        for row in rows:
            groups.setdefault(row.tag, []).append(row)
        for tag, group in groups.items():
            if len(group) < 2:
                continue
            records = []
            for row in group:
                data = row.as_dict()
                data.update(id=str(row.id), created_at=row.created_at.isoformat() if row.created_at else "")
                data["description_timeline"] = (row.attributes or {}).get("description_timeline", [])
                data["description_timeline_scanned"] = (row.attributes or {}).get("description_timeline_scanned", [])
                records.append(data)
            merged, conflicts = merge_character_data(records)
            by_id = {str(row.id): row for row in group}
            survivor = by_id[merged["id"]]
            survivor.name = merged.get("name") or survivor.name
            for field in ("description", "age", "gender", "pronunciation_filter", "reference_asset_id"):
                if field in merged and merged[field] not in (None, ""):
                    setattr(survivor, field, merged[field])
            survivor.aliases = merged.get("aliases", [])
            survivor.attributes = {**(survivor.attributes or {}), **(merged.get("attributes") or {})}
            survivor.attributes["description_timeline"] = merged.get("description_timeline", [])
            survivor.attributes["description_timeline_scanned"] = merged.get("description_timeline_scanned", [])
            voice_data = {key: merged[key] for key in (
                "tts_engine", "voice_gender", "voice_language", "voice_accent", "voices",
                "elevenlabs_voice_id", "elevenlabs_model_id", "elevenlabs_stability",
                "elevenlabs_similarity_boost") if key in merged}
            if voice_data:
                try:
                    write_voice(survivor, voice_data, db, importing=True)
                except (TypeError, ValueError) as exc:
                    conflicts.setdefault("voice", []).append(str(exc))
            duplicate_rows = [row for row in group if row.id != survivor.id]
            for duplicate in duplicate_rows:
                db.query(Phrase).filter(Phrase.speaker_id == duplicate.id).update(
                    {Phrase.speaker_id: survivor.id}, synchronize_session=False)
                for ref in db.scalars(select(ImageCharacter).where(
                        ImageCharacter.character_id == duplicate.id).with_for_update()).all():
                    existing = db.get(ImageCharacter, (ref.image_id, survivor.id))
                    if existing is None:
                        ref.character_id = survivor.id
                    else:
                        for field in ("pose", "location", "action", "motivation", "description_override"):
                            old, new = getattr(existing, field), getattr(ref, field)
                            if not old and new:
                                setattr(existing, field, new)
                            elif old and new and old != new:
                                conflicts.setdefault(f"image_character.{field}", []).append(
                                    {"image_id": str(ref.image_id), "kept": old, "other": new})
                        db.delete(ref)
                db.delete(duplicate)
            report["merged"].append({"tag": tag, "survivor_id": str(survivor.id),
                                     "removed_ids": [str(row.id) for row in duplicate_rows]})
            if conflicts:
                report["conflicts"].append({"tag": tag, "fields": conflicts})
        db.flush()
    return report


def import_legacy_book_characters(db, book_id, book_root, *, global_catalog=None, dry_run=False):
    """Import missing/empty character fields from explicitly selected catalogs.

    Reads the book root catalog and direct chapter catalogs under `chapter/`.
    An optional shared global catalog contributes only tags referenced by one
    of those book-local catalogs. No normal read path calls this function.
    """
    import json
    from datetime import datetime, timezone
    from pathlib import Path
    from uuid import UUID

    from sqlalchemy import select
    from artifact_editor.db.models import Book, Character
    from artifact_editor.db.voices import write_voice

    root = Path(book_root)
    book = db.get(Book, book_id)
    if book is None:
        raise LookupError("Book not found")

    def read(path):
        if not path.is_file():
            return {}
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            raise ValueError(f"Character catalog is not an object: {path}")
        return value

    catalog_files = []
    book_file = root / "characters.json"
    if book_file.is_file():
        catalog_files.append(book_file)
    chapter_root = root / "chapter"
    if chapter_root.is_dir():
        catalog_files.extend(sorted(chapter_root.glob("*/characters.json")))
    local_by_tag = {}
    provenance = defaultdict(list)
    for path in catalog_files:
        for tag, value in read(path).items():
            if not isinstance(value, dict):
                continue
            normalized = dict(value)
            normalized.setdefault("tag", tag)
            normalized.setdefault("name", tag.replace("_", " "))
            normalized["aliases"] = normalized.pop("aliases", normalized.pop("alias", [])) or []
            local_by_tag.setdefault(tag, []).append((str(path.relative_to(root)), normalized))
            provenance[tag].append(str(path.relative_to(root)))
    global_data = read(Path(global_catalog)) if global_catalog else {}
    referenced = set(local_by_tag)

    result = {"created": [], "updated": [], "unchanged": [], "conflicts": [],
              "catalogs_read": [str(path) for path in catalog_files]}
    existing = {row.tag: row for row in db.scalars(select(Character).where(
        Character.book_id == book_id
    ).with_for_update()).all()}
    for tag in sorted(referenced):
        sources = [data for _, data in local_by_tag[tag]]
        if tag in global_data and isinstance(global_data[tag], dict):
            sources.append({**global_data[tag], "tag": tag})
        current = existing.get(tag)
        rows = []
        if current is not None:
            current_data = current.as_dict()
            current_data.update(id=str(current.id), attributes=dict(current.attributes or {}))
            rows.append(current_data)
        rows.extend(sources)
        merged, conflicts = merge_character_data(rows)
        if current is None:
            raw_id = merged.get("id")
            try:
                character_id = UUID(str(raw_id)) if raw_id else None
            except (ValueError, TypeError):
                character_id = None
            current = Character(id=character_id, book_id=book_id,
                tag=tag, name=merged.get("name") or tag, description=merged.get("description") or "",
                aliases=merged.get("aliases", []), age=merged.get("age") or "",
                gender=merged.get("gender") or "", pronunciation_filter=merged.get("pronunciation_filter", 2000),
                attributes=merged.get("attributes") or {})
            reference_id = merged.get("reference_asset_id")
            try:
                current.reference_asset_id = UUID(str(reference_id)) if reference_id else None
            except (ValueError, TypeError):
                current.reference_asset_id = None
            db.add(current)
            result["created"].append(tag)
        else:
            changed = False
            for field in ("name", "description", "age", "gender", "pronunciation_filter"):
                value = merged.get(field)
                old = getattr(current, field)
                if (old in (None, "") or field == "pronunciation_filter" and old == 2000) and value not in (None, ""):
                    setattr(current, field, value)
                    changed = True
            if merged.get("aliases") != current.aliases:
                current.aliases = merged.get("aliases", [])
                changed = True
            current.attributes = merged.get("attributes") or current.attributes or {}
            if conflicts:
                result["conflicts"].append({"tag": tag, "fields": conflicts})
                current.attributes["character_import_conflicts"] = conflicts
                changed = True
            result["updated" if changed else "unchanged"].append(tag)
        for path in provenance[tag]:
            item = {"source": path, "imported_at": datetime.now(timezone.utc).isoformat()}
            history = (current.attributes or {}).setdefault("character_import_provenance", [])
            if not any(entry.get("source") == path for entry in history):
                history.append(item)
                current.attributes = {**(current.attributes or {}),
                                      "character_import_provenance": history}
        voice_data = {key: merged[key] for key in (
            "tts_engine", "voice_gender", "voice_language", "voice_accent", "voices",
            "elevenlabs_voice_id", "elevenlabs_model_id", "elevenlabs_stability",
            "elevenlabs_similarity_boost") if key in merged}
        if voice_data and not dry_run:
            write_voice(current, voice_data, db, importing=True)
    if not dry_run:
        db.flush()
    else:
        db.rollback()
    return result
