# Dinkuses

In Text, place the cursor at a section break and choose **Add dinkus**. Quill
inserts an atomic block with an ornament preview. Backspace/Delete removes it;
insertion and removal support Undo. Import the chapter to put the ornament in
the timeline. If it divides an existing spoken phrase, remove the old phrases
and split again first, as with other changes to phrase boundaries.

All ornaments use the **Dinkus** timeline panel. Select the panel to choose
Dinkus, Fleuron, Simple fleuron, Asterism, Tight asterism, True asterism, or
Closing. The selection updates both Text and the timeline without generating
audio or invoking models. Typeset again to update the PDF and Rainbow preview.

## Representation

The editor registers a Quill `BlockEmbed` named `dinkus`, whose value is one of
these seven style keys. Its contents cannot be edited as prose. At the section
storage boundary, the embed becomes an empty whole line:

```json
{"insert": "\n", "attributes": {"dinkus": "fleuron"}}
```

The preceding line must end with a newline. Consecutive ornament lines may be
compressed into one newline-only operation. The adapter restores one block
embed per newline. This keeps existing string-based source offsets, section
classification, illustration extraction, and text persistence compatible.
Validation rejects inline ornament text and unsupported style names.

Import replaces ornament lines with paragraph boundaries for segmentation, then
adds `phrase type="dinkus"` records at the corresponding word offsets. Spoken
phrase indices and assets stay intact when ornaments are added at existing
boundaries. `section_index` and `source_dinkus` map each panel to its original
section and Unicode character position. Source projection excludes dinkus
records and ornament formats from spoken phrase caches.

LaTeX renders each line as `\froufrou[style]` in an isolated full-width box,
using the bundled Cardo font so the true asterism glyph is available. Both
plain and verse layouts use the same style whitelist. Rainbow output gives
each ornament its own phrase color without consuming spoken-character ranges.
Legacy XML dinkus phrases remain supported when no saved sections exist.

## Checks

- `node --test tests/test_dinkus_js.cjs tests/test_chapter_sections_js.cjs`
- `PYTHONPATH=src python -m pytest --confcutdir=tests tests/test_dinkus.py`

The Python checks use application dependencies and configured storage paths;
run them in an application container when those are unavailable on the host.
Where LuaLaTeX is installed, they compile all seven styles in both documents
and layouts and reject missing glyphs. The importer test mocks NLP and external
jobs; it does not invoke models or change a real book.
