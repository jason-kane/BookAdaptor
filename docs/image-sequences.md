# Image sequences in the chapter timeline

The Text column owns wording, inline styles, and section typography. The
timeline displays plain words and edits their phrase boundaries with split,
merge, and a boundary slider. These operations never rewrite Text sections or
illustration cues. Media and silence cuts are preserved, and changed phrases
require fresh speech and animation timing.

Phrase `source_spans` record section indices and original character ranges,
with `source_text_sha256` identifying the mapped section text. Formatting
caches are derived from the sections. Rainbow uses exact phrase ranges to
color the authoritative source, including repeated words, inline style changes,
and illustrations between phrases. Changed wording must be imported before
phrase editing or Rainbow generation; old phrase formatting cannot override it.

Fresh chapter imports plan source-grounded visual beats across stable scenes,
including narration, action, discoveries, object details, reactions, and dialogue.
The first beat establishes a base image; subsequent beats become **Inject Image
Change** segments with explicit transformation instructions. Location/time changes,
uncertain continuity, source illustrations, and non-story pages break the sequence.
Explicit `[Illustration: ...]` cues are retained in saved chapter text through
phrase edits and page-template refreshes. A chapter-title cue uses its original
source scan; when it is missing, import can resolve the illustration adjacent
to the matching heading in the book's source HTML. It adds a dedicated source-image slot,
frames the printed title and artwork, and keeps it out of AI animation. Existing
title selections are preserved; nearby story illustrations are not substitutes.
Import starts a fresh base after three to five extensions in a stable scene.
Saved seeds make those cuts repeatable. Director aims for **five or fewer
extensions per base** to limit how far a redraw can propagate. The count excludes
the original base and includes holds, branches and every image in a group being
adopted. Continuous action can justify a longer sequence, up to Director's
existing limit of ten extensions. At five extensions the image editor suggests
a new base at the next cut. This suggestion leaves existing sequences and
manual editing available.

A pacing pass combines closely related micro-beats, using a word budget before
audio exists and actual speech timing afterward. Real scene changes, source
artwork, manual edits, and generated assets remain fixed. Injection instructions
specify the complete target state so combining intermediate beats does not leave
an edit dependent on a skipped image.

Before stills or animation, One Shot and Add All run a chapter-wide director
review of the prepared metadata, structured image-generation scene payloads,
image prompts, extension instructions, and animation directions against the
complete source text and ordered shot passages. The director distinguishes
actual events from threats, fears, and conditional outcomes, checks the ending,
and requires each animation to reach one goal once and hold its final state.
Reveal timing and repeated plot actions are reviewed before individual-shot
polish. Announcements and teasers hold the already justified state rather than
showing a later capture, rescue, or outcome. Similar animation directions across
nonadjacent shots are surfaced as review candidates. Corrections citing only
later narration are rejected, even when the quotation is real and confidence is
high; a story-wide fact is not permission to reveal it early.
Image corrections include both a complete animation direction and a motion
scope. An `ambient_only` decision enforces a held starting frame with subtle
natural movement; free-form text cannot sneak a rescuer's arrival, prop action,
or plot progression back into that hold. A `single_action` decision permits one
event actually narrated in that shot. Holds and ongoing ambience are not treated
as repeated plot events merely because their directions are similar.
Subtle mouth movement remains allowed for an already visible assigned speaker
during source dialogue.
**Genres**, in the book's Metadata tab, is a saved multi-select shared by all
chapters. Leave it empty for general story interpretation. Selected genres supply
context to plot outlining, causal and depiction analysis, narrative and continuity
review, action coverage, and focused corrections. Baseball interpretation lives in
`src/artifact_editor/genres/baseball.py`; it supplies vocabulary and rules without
prescribing a cast, score, setting, camera composition or ending. The source always
controls the actual story. There are no title- or character-name overrides.
Changing genres invalidates saved plot analysis, review checkpoints and prepared
comparisons; run Prepare and Review again. Old outlines are regenerated on the next
requested review, so earlier global baseball assumptions cannot be reused.

To add a genre, register a stable ID and label in `artifact_editor/genres/__init__.py`.
Optional domain knowledge belongs in its own module, registered in `RULES`. Keep
that knowledge reusable across stories and subordinate to the narration. Shared
Director code validates evidence, corrections and timing; it must not synthesize
story-specific scenes or approve coverage from keywords.

Director uses one workflow with two sections. **Prepare and Review** performs the
upfront analysis and saves proposed corrections on a detached plan. **Process Changes**
reads those saved findings without another model call: validated changes **above 80%**
apply automatically, **50–80% inclusive** await approval, modification or denial, and
changes **below 50%** are omitted. Bulk generation uses these same sections and stops
before generating media when decisions remain pending.
Qualifying corrections are retained even when further findings remain at the
review limit. A finding whose quotation cannot be verified against source text
is rejected individually, regardless of confidence; other valid findings in
that pass still apply. Quotes copied from generated metadata are not source
evidence. Structural response errors or high-confidence errors that require manual
timeline changes stop visual generation. The report marks each finding as
applied, awaiting approval, skipped for low confidence, rejected for an unsupported citation, or
requiring a manual change.
A dedicated compact continuity pass now runs before the detailed narrative passes.
It evaluates scene boundaries and materially similar independent shots as separate
planning objectives, including already accurate shots. Its schema supplies exact
shot-local source quotations, preventing paraphrased evidence from silently excluding
otherwise useful structural proposals. The report labels this stage separately.

The director can also add a scene panel immediately before an existing image at a
source-supported setting/time boundary, and convert independent image/phrase
segments into a continuous conversation using **Inject Image Change**. Similar
shots share an earlier base or final displayed frame; an empty transformation
holds that exact frame. These structural findings use the same verified source
quotes and confidence approval policy, and appear explicitly in the director report.
A conversation cannot cross a scene boundary or source illustration, skip an
unrelated image, or split an existing sequence with a new scene panel. Existing
children of an adopted base retain their source choices within the joined sequence.
All structural edits in a pass are checked together before applying any of them.
Identical proposals apply once and are marked as duplicates in the report;
different structural operations for the same image still stop the pass as a conflict.
Concurrent timeline edits stop the commit instead of overwriting the user's work.
Source text, phrase order/ranges, audio, timing, image indices, and existing media
are preserved. The resulting structure is reviewed again on the next pass;
existing images and animations must be regenerated separately.

Timeline actions also offers **Prepare and Review Visual Plan** for this phase
alone. It fills missing visual metadata and prompt text, with no images, video,
or audio generated. **View director report** shows source-backed findings and
corrections by pass, plus original and reviewed plans. Reports are persisted as
`director-review.json` beside the chapter's workflow state. Existing media must
be regenerated separately to reflect corrected metadata.

**Process Changes** uses the same confidence ranges for prepared proposals:
changes above 80% apply automatically, 50–80% are presented for approval, modification
or denial, and below 50% are omitted with a reason. Automatic applications are labeled
separately from human approvals and do not become human preference feedback. Both
application paths validate evidence, preserve existing media, detect concurrent edits,
and track media that needs rebuilding.

**Rebuild Director Changes**, beside the review control in Timeline actions, rebuilds
only media affected by committed director changes. The report shows pending image
and animation counts. Still changes rebuild the image and its animation; animation-only
changes retain the still. Selected final-frame consumers, their descendants, and edited
extensions using a changed base identity reference are included. Unrelated shots and
unchanged first-frame branches are retained. Source illustrations, audio and phrase
ranges stay selected, and animation opt-outs are respected. Existing shared backdrop
art is refreshed before its consumers when the director changes that scene.

Outstanding work is stored in `director-media.json`, including changes from earlier
reviews. Each successful image or animation is checkpointed so retrying a failure
resumes unfinished work. Existing reports are recognized without rerunning the director.
Director treats style selections as read-only catalog references. Missing legacy
image styles inherit the chapter or book style, then the default style. Rebuilds
check affected image styles and sequence prerequisites before generating media.
The action generates images/animations only; final chapter video assembly remains a
separate step.

Once speech timing is available, image-slot placement subdivides long beats at
the usual audio intervals. These subdivisions hold their source image directly;
meaningful visual beats use image-to-image changes. Automatic injections start
from the preceding base frame so the still-image stage can finish before
animations exist. The source grid remains editable afterward. Existing generated
assets and edited slots are preserved, and unchanged imports still skip rebuilding
the timeline, including manually arranged sequences.

If planning is interrupted, Import can resume from the prepared text only when
both the saved source sections and the whole prepared timeline still match.
Changed sections or timeline edits invalidate that checkpoint. A successful
import clears it; later unchanged imports retain their usual no-op behavior.

After a phrase, expand **Inject Image Change**, optionally describe the visual change, and choose
**Add extension after this phrase**. This adds a continuation of the current
image, rather than an independent image. The new segment covers the following
phrases up to the next image, extension, or end of the chapter. If an image
already sits immediately after the selected phrase, Extend adopts that image
as the continuation, preserving its index, phrases and saved assets. Its image
can then be regenerated from the preceding segment. A continuation cannot
cross a scene boundary or occupy a slot with no following phrases.

The image panel's sequence navigator lists the base image, extensions, and
their phrase ranges. Extensions are indented in the timeline. Phrase text,
speaker assignments, recordings, and audio timing are preserved.

Drag a phrase by the grip beside its number and drop it onto an adjacent image
or extension to change its phrase range. The chapter's spoken order never
changes: the shared image boundary moves instead. Dropping a preceding phrase
moves the extension's start to that phrase; dropping a following phrase extends
its end through that phrase. All phrases between the old and new cuts move
with the boundary. Each neighboring segment must retain at least one phrase,
and the boundary cannot cross a scene. Affected animations require re-rendering.
Phrases and silence blocks within an extension are indented to match its image
panel. Their indentation updates as image boundaries or silence positions move.

The injection's **Source frame** grid offers every earlier segment in the same
sequence, with a **Base frame** thumbnail and a **Final displayed frame**
thumbnail for each. Base images can be reused without requiring their animation.
Final displayed frames require an available animation and stop at that segment's
current timeline cut, excluding the model's padded tail. Unavailable sources are
disabled with an explanation. Current, later, and unrelated images cannot be
selected. Click a thumbnail, then save or generate to retain the choice. The
comparison previews the exact selected frame immediately.

Then choose **Generate extension image**. The Qwen reference-image workflow
transforms that source, with the original sequence image as a second identity
and setting reference. No legacy text-to-image prompt rewriting
runs on the transformation instruction. Each extension has a saved, editable
seed; the same seed and inputs reproduce the workflow's random choices.

An empty or whitespace-only **Image transformation** uses an independent copy
of the selected source frame directly. It does not start GPU services or submit
an image-to-image job. The injection's preview and selected image update as
usual; its animation must be rendered for the new base frame.

Animate the resulting image using its Animation tab. Sequence animation prompts
include the exact dialogue assigned to that segment, with instructions for
visible speakers and silent listeners. This guides mouth movement; it is not
audio-driven lip synchronization. Existing chapter speech remains the final
audio track.

Changing a transformation, seed, selected source still, or selected animation
endpoint makes that extension stale. Only consumers of the changed frame and
their descendants need new images. A first-frame consumer does not depend on
its source's animation or displayed duration. Remove extensions from the end of a chain before deleting or moving
their source segments. Independent image workflows and style sampler discovery
remain separate from the dedicated extension workflow.

Automatic imports continue action from the **final displayed frame of the
previous animation**. They preserve the action and positions reached at that
cut, rather than starting each injection from the previous still. A planned
change of character focus can instead use the group base for a reverse shot.

The visual planner chooses either a decisive cut or an exact hold. Cut prompts
specify a substantial change of shot size, viewpoint, composition, or major
action state. Minor pose, gaze, and expression variants are avoided. Holds have
an empty transformation and copy the selected endpoint exactly without image
inference. Bulk image generation and **Redraw Extensions** build the required
images and animations sequentially so every endpoint exists before it is used.

**Redraw Extensions** follows `extension_source_image` links within the image
group, including indirect descendants, rather than all later timeline images.
The selected extension is redrawn explicitly; automatic missing-asset repair
reuses completed work. Only missing or short prerequisite animations are made,
once per job. Selecting an earlier still can create a sibling branch that stays
untouched when a different branch changes. Prompts, seeds and selected source
frames are not changed during replay. Unchanged legacy signatures remain valid
without an upgrade redraw; new signatures describe the selected source frame.

Storage uses ordinary image records with `sequence_parent`, `sequence_seed`,
`extension_prompt`, `extension_seed`, and `extension_source_signature` attributes.
This preserves the existing renderer's image/phrase boundaries and asset IDs.
Extension generation uses the existing `timeline_image` queue action.


Director uses the text-only `llama_context` GPU provider. Its Qwen3.5-9B Q5_K_M
server has a 196,608-token window, Flash Attention, and Q8 K/V caches. The existing
`llama` provider retains the vision projector and its smaller window for image
requests. Both share the same durable GPU queue and Redis handoff lock with
ComfyUI; changing between the Llama services stops the inactive model containers
before loading the target. Training/Python modes also clear both Llamas.
`LLAMA_CONTEXT_SIZE` can lower the context window when more desktop VRAM is needed.

Live reviews count their exact chat-template tokens using the context server,
reserving 16,384 output tokens plus retry/template overhead. Detailed reviews
can return up to sixteen findings per group; compact continuity planning can
cover the full chapter when it fits. Offline/injected reviewers retain bounded
byte-based fallback behavior. A whole 46-shot Chapter 1 review measured about
43,400 input tokens, so 64K is already sufficient for that chapter; larger
windows primarily accommodate larger plans. Context benchmarks under `work/`
use detached inputs and never apply proposed patches to books.

Timed image insertion isolates a narration phrase longer than eight seconds when
at least two seconds precede it in the current image. It places a boundary before
that phrase and another before the following phrase, so the long phrase is the
only spoken phrase in its image. A long phrase already at an image opening is
isolated from subsequent speech too. Source audio remains intact; trailing pauses
stay with the preceding phrase. Required duration boundaries survive automatic
visual-beat pacing and take precedence over optional six-second slot spacing.

### Qwen Image 2.1 transformation references

Extension transformations use Qwen Image 2.1. The exported workflow supplies the
selected source frame first, the original sequence image second (when it is a
different file), then selected character portraits and prop references. The same
book catalog and alias resolution used for paragraph images resolves these
selections. Missing selected references fail explicitly. The ten-image limit
includes both scene images; references are never silently truncated.

Each numbered image has an explicit job. The source supplies the current action
state; the original supplies setting and visual continuity; portraits determine
individual identities; prop images determine object appearance. People repeated
across scene and portrait references represent the same person, not extra cast.
An offscreen character can be restored from their portrait. The requested edit
controls framing and action, while supported lighting, palette and medium stay
consistent. Prompts describe the shot, subjects, actions and spatial relationships,
setting, explicitly requested lettering, then the visual finish. Lettering must
be quoted exactly and located; reference labels are not image text.

This follows the five-part prompt and numbered-reference guidance in
[Pixel Dojo's Qwen Image 2.1 guide](https://pixeldojo.ai/guides/qwen-image-2-1-prompting-guide).
Existing generated images remain unchanged until explicitly regenerated.

### Cast validation and retries

Generated extensions with selected scene characters now establish an intended
visible cast from the requested edit and current source passage before drawing.
Offscreen characters are excluded from that target. The generated prompt states
the exact visible count and one instance of each identity.

Before selecting a new output, the vision model inventories all physical figures
without receiving the expected headcount. The application compares the count and
identity inventory against the target; extra, repeated, missing, unknown, or
uncertain identities fail the check. A rejected candidate triggers a new seed and
feedback in the next prompt, with at most three cast attempts. Invalid
review responses stop the job rather than approving unchecked media.

Each checked output has a `.cast-review.json` sidecar with the expected cast,
observed figures, decision, seed, attempt, and image digest. Pending or rejected
outputs are excluded from the candidate gallery. No files are deleted. The
selected image, animation, and saved extension seed change only after a candidate
passes. These checks use local text and vision models and add inference time and
GPU provider transitions; they reduce duplicates but cannot make vision infallible.

When all required identities are already visible and the failure is an extra or
duplicated figure, the retry edits the failed candidate itself. The vision
inventory supplies spatial anchors identifying which figures to keep and which
to remove. This corrective pass uses one image reference, avoiding reintroducing
portrait subjects as new people. Missing or uncertain identities use a fresh
full-reference generation instead. If the second attempt fails, the final attempt uses two edits.
The first removes all people and animals from the source frame. Its output
stays outside the gallery and must pass an empty-cast review. The second
repopulates that setting with the requested cast and available portraits from
a substantially different camera position. The original occupied frame and
group image are excluded. The redraw undergoes the normal cast check.
