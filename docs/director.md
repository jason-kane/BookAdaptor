# Director

Open **Director** from chapter Timeline actions. **Prepare and Review** prepares
metadata, runs source-grounded reviews, and saves the report without generating
images or animation. **Rebuild Director Changes** remains a separate media job.
The legacy `/director-review` URL and the chapter's `/director` URL open the same view.

Preparation now saves separate checkpoints for plot-outline drafting, outline
review, causal/character analysis, depiction audit, missing metadata, missing
still/animation directions, each continuity review group, each narrative review
group and pass, and each image's final plot coverage. A live preparation progress bar directly above **Loop it** shows the number of
completed saved steps and the current or failed step. **Resume Prepare and Review** continues
at the first unfinished step without repeating successful inference or applying
committed corrections twice. A completed run is reused for the same plan.
Retries bypass the general model-response cache for failed or interrupted review
units, so a cached failure is not mistaken for a fresh assessment. Successful
checkpointed units are still skipped.
For Plot coverage, a saved model assessment is reused only when the regenerated
coverage prompt has the same SHA-256 hash; a changed shot, beat, or prompt gets a
fresh assessment.
Each final coverage check first requests a compact verdict, confidence, explanation,
and exact visual citation, without generating correction fields. A confident pass
with a verified citation completes the image's coverage step. Missing coverage,
uncertainty, or invalid evidence falls back to the full correction review. Repairs
still require re-review before commitment; explicit correction feedback goes
directly to the full reviewer. This check retains the complete source and shot
context, including genre guidance and source-backed actor context.
The preparation-status panel polls every three seconds, including when the page
was opened before a run started. Step completion updates without reloading the
page or replacing the guidance editor.

Coverage corrections are saved as a draft after each correction and committed
only after that image passes re-review. A later image failing preserves earlier
verified corrections. Narrative and continuity groups are validated before their
whole pass is applied. Interrupted groups resume without discarding successful
groups from that pass.

Checkpoints are specific to the chapter/language, script, guidance, plot analysis,
character/prop records, and live plan (including selected media). Changes to those
inputs invalidate the saved run. **Reset saved progress** starts a fresh review
on the next Prepare and Review; it retains existing corrections and media and is
unavailable while a Director run holds the chapter's preparation lock. The durable
state is stored atomically in `director-progress.json`, separately from the readable
`director-review.json` report.

Older reports can seed progress only when their source, guidance, current plot
analysis and committed plan still match. A blocked report must have reached final
coverage to establish that continuity and narrative preparation completed. Only
successful coverage findings with a matching current visual citation are reused;
failed or uncommitted corrections are retried. Merely opening Director reads this
resume preview; it does not start inference or write a checkpoint.

The plot guardian reads the complete narration before visual metadata is generated.
It independently expands and audits the draft outline to include all plot events,
with source phrase anchors, causal explanations, priorities, visual focus,
interpretive tension, character arcs, descriptions, and inventory changes.
Critical events receive priority in image and animation prompts. The existing
final shot coverage checks still require visible staging of the required events.

The causal graph is arranged by dependency, including causes narrated later in
flashbacks; it does not infer links from chronological adjacency. Cycles, missing
references, invalid narration anchors, missing character records, and category labels used
in place of event descriptions are rejected with field-specific diagnostics. One bounded
repair request uses the complete script and failed response; a second invalid result
blocks saving. Missing actor profiles use one smaller completion request with exact
required name keys, followed by the same evidence validation. The tension graph follows
narration order, not causal order or audio duration. Select graph nodes to inspect
the complete event, evidence, causes, and visual requirements.

Use **Director prompt guidance** to record a mistaken decision and the general
rule that should prevent recurrence. This is a prompt adjustment for the current
book and language, not a one-shot media edit. Saving guidance invalidates cached
plot analyses for that book/language. Run Prepare and Review again to apply the
rules consistently before rebuilding changed media. Guidance remains subordinate
to the original story. It does not train model weights or change other books.

`plot-outline.json` version 6 records source/guidance identity, enriched events,
and characters. Older or stale records are not presented as current analysis;
the next requested preparation regenerates them. Analysis is never generated by
opening the Director page. No Graphviz executable or external graph service is
required; the view renders its validated causal graph as SVG.


A separate source-based depiction audit distinguishes required movement from
optional staging. Batting order, precedence, relationships, and background facts
do not mandate an animation of people walking or following one another. Implied
movement remains a useful choice when source-consistent and no more important
plot event competes for attention. A noncontradictory image with narration can
convey an informational relationship; missing optional staging does not block
coverage. Decisive physical actions still require visible movement and outcomes.
Version 5 outlines with unchanged source/guidance are upgraded by this focused
audit without regenerating their full event graph or character analysis.


Supporting priority is a coverage policy, independent of whether the narrated
event involves movement. Supporting speech, crowd outcries and reactions may
remain offscreen while the soundtrack carries them and the image stays coherent.
Their visual focus is a suggestion. Important and critical actions retain mandatory
motion coverage. This policy is shared by planning, still/animation prompt context,
and final coverage review, including saved outlines.

Important and critical state-only coverage citations must come from the starting still description, image
prompt, or extension transformation. If an affirmative review cites animation
or narration instead, the Director first requests an exact visual citation. If
that fails, one bounded reassessment can supply a valid citation or an editable
correction. Unsupported coverage still blocks the review.
Coverage reviews identify the metadata fields containing each contradiction.
Repairs must supply those fields and make a substantive edit to the flagged
correction bundle. A related field, such as cast membership, may remain unchanged
when the description or prompt is corrected; re-review verifies the resulting
plan before committing it. Still and character-pose/action corrections
do not require changing an already suitable animation. A repeated hold or other
ineffective edit receives one focused repair request and an explicit diagnostic
if it still does not address the flagged fields. Such edits do not consume three
apparently successful correction rounds.
Coverage supplies earlier source-anchored events for the beat's named actors to
disambiguate nested first-person accounts and companions. Later events are
excluded from that actor context. It also maps rendered character profiles to
their exact editable per-image description fields. A profile override can repair
a derived character description while related shot fields stay unchanged;
copying the existing effective profile is still an ineffective edit.
Incomplete editable repairs also receive one bounded reassessment. Cast changes
must update the still and extension transformation together; an unchanged old
prompt is not copied into a transformation when no corrected still was supplied.
If that reassessment still marks an editable visual repair as manual, Director
switches to a dedicated recommended-prompt writer. It generates complete
still/animation/extension directions, then an independent sanity check compares
the candidate with the source and shot. Failed candidates are regenerated up to
three times; an accepted candidate is returned as `recommended_new_image_prompt`,
while exhaustion keeps a specific recovery diagnostic instead of treating the
prompt as usable.
Supporting beats may cite their optional animation when animation is enabled,
regardless of the outline's descriptive `needs_motion` flag;
making movement optional does not invalidate an animation that already depicts
the action. Animation opt-outs and source illustrations cannot use this optional evidence.
Visual citations tolerate capitalization, whitespace and punctuation differences
while preserving word order and wording. This normalization does not apply to
narration anchors. Coverage failures include their validation reason in the error.

## Process Changes

After Prepare and Review finishes for the current script and guidance, **Process
Changes** appears near the top of Director. It opens a chapter-specific wizard
and durably queues a separate editorial proposal pass. A progress bar reports
analysis loading, suggestion generation and comparison validation. Opening or
refreshing the wizard does not run inference again. Repeated submissions reuse
the queued session.

Each comparison shows A (the current shot plan), B (the proposed direction), the
problem addressed, the expected audience-visible result, and source evidence.
These are plan comparisons; B is not a newly rendered image or video. This pass
uses causal plot priorities, tension, character arcs and inventory, and proposes
changes to existing whole shots. Sub-phrase inserts remain a separate TODO.

- **Approve** saves the displayed B and records the affected media for rebuilding.
- **Modify** edits B and its expected result, saves it for review, and requires a
  later Approve before changing the chapter.
- **Deny** records the decision while preserving the current shot.

The wizard resumes decisions after a reload, protects against duplicate approval
and edits in another tab, and rejects stale source or timeline plans. Decision
notes are included as feedback in later chapter comparison rounds. They do not
automatically change the book's Director prompt guidance.

At completion, use **Rebuild Approved Changes** to generate the approved result
and dependent frames. No images, video or audio are generated by comparison
preparation or by approving direction. The existing Prepare and Review correction
pass remains unchanged; Process Changes is a separate human decision workflow.
Bulk generation workflows apply eligible automatic proposals and leave other
proposals pending in Process Changes. Pending proposals do not block media
generation with the current plan.

Comparison failure panels include a copy icon beside the heading. New failures
save a Python traceback, and the icon copies it even while Technical details is
collapsed. Runs without a saved traceback copy the available error details and
say that the traceback is unavailable. Generalizing this control to all error
panels is recorded in TODO.md.

Media rebuilds reconcile removed image slots against the latest reviewed timeline.
An obsolete pending ID is archived in `director-media.json` under
`retired_targets` only when the review describes the current set of shots and no
live shot references the removed ID. Current pending work is retained. Unresolved
IDs still stop generation with their exact numbers in the error. Director media
errors and failed rebuild progress messages include a copyable traceback.

Every proposed visual correction now has an **Importance: 0–100** rating and a
short audience-impact explanation. Preparation asks Director to assess importance
independently of confidence: 0 means no perceptible benefit, 1–24 optional polish,
25–49 minor clarity or continuity, 50–74 meaningful story understanding, 75–89 a
major action or causal link, and 90–100 an essential outcome or contradiction.
Ratings appear in preparation findings, Process Changes comparisons, and comparison
navigation, including completed decisions. They help the user rate overall progress; approval thresholds still use confidence. Older saved findings
and synthesized direction completions use explicitly labeled estimates based on
the kind of visual edit, without running inference when a page opens.

A large read-only importance slider uses a track twice the normal thickness and
shows the unweighted average for the currently queued batch. Before processing,
it summarizes eligible prepared findings; in Process Changes it includes only
pending decisions, updating as changes are approved or denied. Empty queues show
no average, and batches containing older estimated scores disclose their count.

The batch display also shows average self-assessed confidence with a matching
thick slider. Lower remaining importance is better when deciding whether the
result is done. Confidence describes how certain Director is that the queued
corrections are justified; it remains separate from importance.

## Loop it

**Loop it**, beside **Process Changes**, repeatedly runs a fresh whole-chapter
Prepare and Review, processes its saved findings, and approves eligible changes
(including the 50–80% confidence proposals that normally await approval).
Changes below the existing 50% eligibility threshold remain excluded.

The loop stops before applying a batch when both its average importance is at
most 25 and its average confidence is at most 50. Expand **Loop thresholds** to
change these limits before starting. It also stops when no eligible changes
remain, pauses when preparation or processing fails, or pauses when **Stop Loop it** is
pressed. Stop requests immediate cancellation of the active coordinator and its
queued child work, retaining completed checkpoints and committed changes. It does
not wait for the current review to finish. An in-flight queued LLM request observes the same cancellation flag, closes
its own HTTP connection and releases its GPU admission lock. Uncommitted results
cannot advance the cancelled loop.
Media rebuilding is separate.

A failed operation pauses the loop and preserves its current round and checkpoint.
**Resume Loop it** continues a stopped or failed round with the same seed, reusing
completed preparation steps and saved comparison decisions. The interrupted
uncommitted operation may repeat. Stop preserves the phase and comparison ID;
resuming an interrupted comparison requeues generation if necessary. Start a new loop to
discard that retry position and begin from the current chapter state.

The elapsed timer beside the button updates every second, includes queue time,
survives page reloads and freezes when the loop stops. Round number, thresholds,
start/end times, status and comparison history are saved in `director-loop.json`.
Duplicate starts reuse the same durable job; a resumed attempt gets a new worker
job ID while keeping the durable loop identity.
Fresh rounds bypass model-response caches for review requests instead of replaying
a completed preparation. Existing source/guidance plot analyses remain reusable.

Preparation progress is now shown above the loop controls, without a separate
Prepare and Review section. A second bar estimates the current model step's
remaining time from comparable successful, uncached query timings. It updates
every second, learns when no history exists, and identifies overruns instead of
claiming completion. Completed round durations are recorded from persisted loop
and decision timestamps in `director-loop-times.json` and shown beside the bars.
The separate processing button is labeled **Loop Once**.

Click the current preparation or loop status message to open a message-history drawer. The clicked message is the top entry,
with earlier updates below it in newest-first order. Entries show local timestamps and the gap since the previous displayed
message. The latest 500 displayed messages are retained in this browser for the
chapter, across reloads and rounds. The viewer preserves its open state and
scroll position during live updates. Timestamps record when a message was first
displayed, not when an unseen worker event originally occurred.

Director shot snapshots include `lora_context`, resolved from the effective image
workflow using the generation selectors. Krea 2 character references include
canonical tags, names, exact trigger words, adapter filenames, and effective
weights (including the workflow strength scale). Z-Image context includes the
image/book selections and linked style adapters. Inspection does not snapshot
LoRA defaults onto the live image. Missing adapters or workflow templates appear
as context errors; unsupported workflows and source illustrations advertise no
adapters. Chapter, focused-image, and action-repair reviews receive this context.
Director must keep character references and cast consistent, bind each trigger
to its character, and never treat prompt text as an adapter-loading command or
assume still-image adapters are loaded by animation/edit workflows.

Loop decisions can change still prompts, animation prompts, character staging,
scene settings and other supported visual metadata. They preserve source text,
audio and timeline boundaries. **Add Missing Images** also refreshes existing
stills invalidated by committed Director changes. **Add Missing Animation** also
refreshes invalidated animations and their changed still prerequisites. Both use
the same dependency ordering and persistent media checkpoints as **Generate for
X Changes**, so completed work is not needlessly repeated and pending work remains
visible until its corresponding asset has been rebuilt.

Reference-to-image workflow exports resolve selected character tags against the
book-owned database catalog, matching Director and LoRA selection. Legacy
chapter-local character JSON is not the production source of character identity.

Shot-prompt authors receive the complete chapter prop catalog, including canonical
tags, exact names, aliases and stored physical descriptions. Director chapter
reviews retain this catalog across context-sized batches; action repairs, focused
corrections, H3 rewriting and structured still-image prompt payloads receive it too.
The catalog lists available identities, not objects to add to a shot. `scene_props`
should contain canonical catalog tags, while prose uses the corresponding names
and descriptions. Reference manifests retain each selected prop's description.

A targeted Director prop-matching review (`director_props.verify_and_correct`)
checks every saved selection against catalog names, aliases, physical descriptions
and shot source context. It applies only complete reviews with catalog-valid,
confident matches, changes only `scene_props`, checks for concurrent edits, and
records its decision in `director-prop-matches.json`. Prop matching does not draw
reference artwork. Uncertain or ambiguous results stop the correction before save.


## Six Shooter

The chapter video column offers **Six Shooter** directly below **One Shot**.
It imports the current text, prepares the chapter assets, runs exactly six full
Director prepare/review/process/apply passes, rebuilds the affected media, and
generates the complete chapter video. Empty reviews and loop thresholds do not
shorten the six passes. The ordinary One Shot workflow is unchanged.

Successful preparation stages are saved in `six-shooter.json`; Director retains
its per-pass, per-task checkpoints and seeds, and media rebuilding retains its
per-item checkpoints. After a failure or interruption, **Resume Six Shooter**
continues the saved run at the failed stage, preserving completed work. It uses
the original submitted text snapshot rather than replacing it with later editor
changes. Failure details remain visible. After successful video completion, the
button starts a new run. Progress and reconnection use WebSocket snapshots.

During a Six Shooter rebuild, extension images get up to three attempts to
match the planned cast. If no exact match passes, the rebuild may use a
confidently reviewed candidate showing one member of an unnumbered group
such as “small snakes”. Every requested subject must be present, with all
explicit counts correct and no extra figures. The warning appears in progress,
in `cast_warnings` keyed by image index in `six-shooter.json`, and in the
image’s `.cast-review.json` file. Manual redraws still require a full match.

## Character scope in visual review

With Vignette chapters enabled, Director uses the current chapter’s speakers, visual
cast, focus characters, existing character metadata, plot participants and whole
names or aliases in the narration. Exact timeline tags take precedence over
duplicate display names. Character description evidence stays within the chapter.
With Vignette chapters disabled, review uses the book catalog.

The model returns character edits in a `character_changes` array inside `changes`.
Each entry identifies a canonical `tag` and the fields to change. Director expands
these edits into the existing timeline attributes before validating or saving a
proposal. This keeps the number of optional grammar rules independent of cast size.
