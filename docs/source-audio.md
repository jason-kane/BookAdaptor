# Book source files and recorded voices

The book's **Source** tab browses and uploads source images and chapter audio.

In **Upload source files**, choose **Audio** to reveal the **LibriVox URL** field.
Paste a catalog page URL and click **Import LibriVox audio**. Leave narrator blank
for an edition-qualified reader/source name, or supply a source name. Use either
a URL or local files per submission. URL imports run on the CPU queue; the Source
tab polls until completion and displays failures. Imports preserve existing audio,
citations, and character voice choices. Identical recordings can be retried;
conflicting recordings are never replaced. Catalog sections must map unambiguously to
existing chapters; a local opening Preface anchors catalog section zero. An
explicitly labeled “Preface and Chapter 1” track can serve both local chapters:
it is downloaded once and stored under both chapter numbers, with the original
track title and provenance. Each chapter aligns its own text against that full
recording, so no guessed audio split is introduced. The import
validates the complete mapping before downloading, verifies Archive checksums,
and saves per-chapter citations and reader credits. Generate timings from the
source's timing controls after importing.
Images go into `source/images/`; recordings are grouped by narrator, for example
`source/audio/Paul Harvey/`. Each narrator becomes a choice in a character's
**TTS Engine** selector alongside Kokoro and Eleven Labs.

Audio filenames must contain the chapter number (the last number in the filename
is used), or the upload form can assign a chapter to one recording. Supported
audio formats are MP3, WAV, FLAC, M4A, and OGG. Existing files are not overwritten.

## Timing generation

The web/CPU containers can run as root while the aligner runs as UID 1000.
Source uploads use the book owner, falling back to the nearest non-root library
ancestor for legacy root-owned books. Timing submission repairs root-owned source
output directories and the book config owner, keeping private config permissions
intact, so the unprivileged worker can create alignment output and read chapter
mapping settings.

Build and start the dedicated worker:

```sh
docker compose --profile on-demand build source_aligner
docker compose --profile on-demand up -d source_aligner
```

Use **Generate / regenerate word timings** for a narrator or **Regenerate** on a
chapter's result row. The worker reads the current chapter phrases from the web
app, segments recordings with faster-whisper, and uses Montreal Forced Aligner
3.3.9 with the English US ARPA acoustic model, dictionary, and G2P model to
determine word boundaries. Short ASR differences surrounded by matching text are
corrected to book spellings; the corrections are retained for review.

The worker runs independently of web requests and the generation workers. Redis
retains queued and active jobs; interrupted jobs resume after a worker restart.
A shared filesystem lock prevents concurrent processing of the same narrator.
The worker uses CPU inference; it does not change the app's active GPU provider.
Installed acoustic, dictionary, and G2P models are reused without contacting
GitHub. Only missing or empty model files trigger a download; download failures
and their underlying messages are retained in the processing log.

**Retry uncertain segments** (or a chapter's **Retry gaps**) uses the existing
alignment to cut bounded gaps of 2–30 seconds and run MFA against the expected
book text for just that interval. No full-chapter ASR is repeated. Neighboring
passages are preserved, and fragment word times are offset back into the source
recording. Borrowed headings cannot provide time anchors for another file.
Validated retries are cached against the audio identity, interval, and expected
text. Normal generation also attempts these retries automatically.

Short passages of up to four normalized words that fail sentence coverage also
get a focused retry when bounded by two local matched passages no more than six
seconds apart. This handles interjections such as "Heh!" transcribed as "Hee,
he" without lowering the sentence coverage threshold, inventing global word
equivalences, or extending into introductions or trailing credits.

If the focused retry also fails, the bounded fragment is assigned to the expected
text. Leading and trailing silence is trimmed at -45 dBFS (lowered for quiet
fragments) with a 50 ms guard;
internal pauses are preserved. Equal silence padding centers the remaining audio
in the original gap. Multiple phrase slices concatenate back to that exact padded
gap. These passages count as available, with `gap_audio` provenance and the cached
WAV reference in their JSON. Cached assignments survive reindexing and are checked
against both the original recording and the padded WAV at playback.
Sentence-anchor drift also uses this assignment directly, including short gaps
down to 50 ms, without another MFA pass. Neighboring same-file anchors still bound
the fragment; borrowed recordings never supply its time coordinates.

Results are stored under `source/audio/<narrator>/alignment/`:

- `0001.json`: original audio identity, word start/end times in seconds from the
  original recording, and chapter phrase matches.
- `0001/transcript.json`: cached ASR transcription and segmentation seeds.
- `0001/transcript_corrections.json`: book spelling corrections supplied to MFA.
- `0001/review.json`: unmatched or suspicious phrases.
- `text/0001.json`: snapshot of the current database-backed chapter phrases.
- `runs/`: MFA inputs, raw output, quality analysis, and logs for each pass.
- `worker.log`: most recent web-triggered processing log.

Opening metadata recovery uses speech detection disabled on a short crop. If the
wider crop still misses a title or byline, it retries just the first 12 seconds
and merges recovered words with the later opening narration. This prevents a
later Preface segment from hiding the title announcement.

Regeneration reuses ASR when the recording has not changed, rebuilds alignment
against current text, and publishes manifests atomically. Changed recordings
invalidate their transcription and decoded audio caches. Existing generated
speech and character choices are not changed by alignment.

## Playback

Empty and punctuation-only text fragments are ignored as non-speaking noise.
They are omitted from timing manifests, review counts, speech generation, and
audio assembly. Explicit silence and dinkus entries retain their intended role.

Choosing a narrator uses the existing recording for matching passages. It does
not synthesize new speech. Recordings are decoded and cut into 24 kHz mono PCM
WAVs using word boundaries. The source file identity and current phrase text are
checked before playback. Repeated dialogue is matched in chapter order.

When a recording omits the book title or author, those opening passages reuse
the nearest earlier chapter that contains the same text in the same narrator's
recording. Source shows the donor chapter. Story passages are never borrowed. A short uppercase heading at the very end
of a chapter may use one exact occurrence in the immediately following recording’s
opening when the previous narration reaches the local recording’s end. The donor
recording and heading identity are validated during extraction; distant or
ambiguous matches remain errors. Regenerating a donor chapter refreshes its dependent
headings; playback validates the donor audio's identity and duration.

Passage matching follows sentence order rather than requiring an exact word
transcript. Contractions and equivalent number forms are normalized. Matching
also recognizes Saw-Horse/Saw Horse/sawhorse as the same spoken compound.
Stretched exclamations such as O--h, O-o-o-o-o, and O-o-h normalize to the
spoken "oh" for matching and MFA reference correction. Older MFA letter
intervals for O-o-h can share that same spoken form. Original text is retained.
Blank lines separate headings from story sentences for coverage calculations,
so unrecorded book headings cannot lower the first story sentence's coverage.
A unique spoken chapter number also separates opening book metadata from the
chapter narration during matching. Roman, written, and numeric chapter numbers
are equivalent, so a missing book title cannot consume repeated words in the
chapter heading.
MFA input uses spoken chapter numbers ("twenty", rather than "XX" or "20"),
including across ASR word boundaries. These conversions are included in
`transcript_corrections.json`; word intervals and original book text are retained.
This avoids the G2P single-pronunciation failure on Roman-number letter tokens.
If an opening chapter heading is absent from the cached transcription,
regeneration retranscribes only the first 30–60 seconds without speech filtering
before rebuilding MFA timings. The recovered chapter number must be present
before that crop replaces the opening transcript; later words are preserved.
At the end of the book text, a single spelling variant such as quoits/quites
may use its existing word interval when it immediately follows an exact anchor
and has at least 70% character similarity. It stays approximate and records the
variant; unrelated or distant closing material cannot extend the passage.
Small gaps
use rough boundaries between nearby matched words, with bounded sharing of
neighboring intervals when ASR absorbed a word. Approximate passages retain their
sentence anchor coverage and are counted separately in Source. Preface material
outside the matched narration is not assigned to story passages.

A final "The End" missed by the full-recording speech detector gets a focused
tail transcription during retries. The spoken "End" may omit the article. Only
the first spoken word after the matched story is eligible, with a confidence
floor and bounded timing; chapter announcements and credits are excluded. The
result and omitted article are recorded in the manifest and reused on reindex.

Automatic alignment still needs review when a sentence has fewer than half its
words anchored, a boundary cannot be inferred nearby, or the recording drifts
too far. Entirely unmatched sentences are not inferred from neighboring ones.
Titles such as Mr./Dr. and initials such as H. M. are not split into separate
sentences. JSON records include the measured sentence anchor coverage and the
minimum required coverage, including for rejected passages.
Expand **Needs review** in
the Source tab to see them. Character regeneration processes available passages
and reports unmatched ones while preserving their existing audio. It never
silently synthesizes replacement speech with another provider.
