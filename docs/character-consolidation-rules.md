# Character consolidation rules

These rules apply to duplicate database rows with the same book and stable tag,
and to legacy catalog imports. Characters remain book-owned; chapter and phrase
references are history anchors, not membership.

## Survivor and field precedence

1. If a book-owned row already exists, retain its UUID. Otherwise retain the
   chapter-owned row with the earliest chapter number, then oldest `created_at`,
   then lexicographically smallest UUID. This makes retries deterministic.
2. Existing nonempty database values win. Empty database fields may be filled
   from the survivor candidate rows in that same order, then from matching
   book/chapter legacy entries. A legacy global entry is eligible only if that
   book's legacy catalog has a reference to its stable tag.
3. Aliases merge in stable candidate order and retain first occurrence. Do not
   drop an alias that differs only by capitalization.
4. Empty description, age, gender, pronunciation filter, reference asset,
   attributes, and normalized voice settings may be filled from a candidate.
   Nonempty competing values are preserved as unresolved conflicts rather than
   guessed or overwritten.
5. Voice settings are considered per provider. Switching the active engine does
   not erase inactive provider settings. A reference image conflict is unresolved
   when both rows point to different non-null assets.
6. Appearance timeline events merge by `(chapter, phrase)`. Identical events
   collapse; differing descriptions or evidence at the same anchor are reported
   as conflicts. Scanned-chapter history is the ordered union.
7. Repoint all phrase/speaker/image references to the survivor before deleting
   duplicate rows, inside the same transaction. Preserve the stable tag during
   display-name changes.

## Representative fixture cases

| Input | Expected result |
| --- | --- |
| Book row UUID `B`, plus chapter rows `C1`, `C2` with same tag | `B` survives; both chapter refs target `B`. |
| No book row; chapter rows in chapters 4 and 2 | Chapter 2 row survives, regardless of query order. |
| Empty description and age on survivor, nonempty values on candidate | Fill the empty fields. |
| Two nonempty descriptions, two non-null reference assets, or different same-anchor appearance events | Keep survivor values and emit a review conflict. |
| Repeated alias in multiple candidates | Keep one copy in deterministic source order. |
| Global legacy entry without a book-local reference | Do not import it. |
