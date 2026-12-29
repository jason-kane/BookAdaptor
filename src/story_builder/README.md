# StoryBuilder

Turns an idea into a short story or a season of episodes, one question at a time, at `/story-builder/`.

| File | Holds |
| --- | --- |
| `story_templates/` | The kinds of story: shape, questions, and every prompt. Start with its README |
| `catalog.py` | Finding, checking, and reading templates |
| `structure.py` | The shape of a story, built from its template |
| `questions.py` | Which question comes next (pure functions) |
| `store.py` | Every change to a story, and the ownership rules |
| `books.py` | The linked Library book |
| `intake.py` | Sorting notes, suggesting one part, and checking quotes against the person's notes |
| `jobs.py` | Model jobs, on the shared GPU queue (Local) or their own queue (Hosted) |
| `providers.py`, `usage.py` | The hosted model service, and what each call cost |
| `worker.py` | The `story_worker` service, which does the hosted jobs |
| `comedy.py` | Running jokes: their part in each scene, what a request is told, and what is missing |
| `fullness.py` | How full each episode is, from its scenes' plot beats |
| `writing.py` | What the model is asked when it writes prose, and cleaning its answer |
| `steps.py` | Every other kind of request: what is sent, how the answer is checked, and what it changes |
| `drafting.py` | Drafting a passage at a time, every version of it, and putting a chapter in the book |
| `estimate.py` | What a part or a range will take, before it is asked for |
| `render.py`, `pages/` | HTML fragments shared by the web app and the WebSocket service |
| `views.py`, `live.py` | Pages, and live updates at `/story-builder-ws` |

## Rules

- A part is `missing`, `suggested`, or `yours`. `origin` separately says who wrote the words, and
  keeping a suggestion does not change it.
- The model never changes anything `yours`. If it disagrees, a contradiction is stored and asked first.
- Words count as the person's only if their quote is found in the intake text. The model's own claim is not used.
- Results are dropped if the person changed that part after the job was queued.

## Templates

A story records its template, the template's version, and a copy of the shape it was started with. Prompts are always
read from the template's files as they are now. Code asks the shape what a story has (`shape.has('check')`,
`shape.repeats`); it never asks which template it is.

A template names the oldest `worker` version that can do its jobs. Workers announce theirs, and a story whose template
needs a newer one is refused until the worker is restarted. Raise `jobs.VERSION` when a template needs something new.

With `memory = "summaries"`, a scene is written from the season plan, the summary and facts of each earlier episode, the
setups due in this episode, and this episode's prose. What a setup turns out to mean is left out until the episode that
pays it off; the continuity check is told, so that it can recognise a secret given away. If a scene of that episode is
linked to the setup, the scenes before it aren't told either. Any other note with a `pays_off_in` is held back the same
way: a fact that would give something away is missing from every request about an earlier scene, except the check's. So is any
sentence elsewhere in the season's notes that repeats one of these word for word. The person's own answer about
what the audience learns and when is sent with every scene.

## Comedy

A season is a comedy once “How the comedy works” or a running joke is filled in. Until then no request, check, or page
mentions jokes. A joke is an entry like a setup, but its link to a scene (`story_beat_entries`) holds the part it has
there, because a setup has one payoff and a joke comes back many times. How a joke is delivered is left out of anything
written before the scene that delivers it. A joke marked “Happens every time” is a rule: every scene's draft gets it,
linked or not, and the check looks for scenes that break it. `comedy.gaps` works out what the plan lacks without asking a model.

A scene's visual gag is written into its prose. BookAdaptor makes the plot outline, pictures, and animation from the
narration, so nothing else has to carry the gag to them, and it lands on the phrases that describe it.

A character's sample lines are the person's own. They go with scenes that character tells, is linked to, or is named in.
A line that is already in the prose is marked as used.

## How full an episode is

A template with a `plot.toml` measures plot. Each scene lists its plot beats (`story_plot_beats`): what happens, which plot
it moves (the season's, the episode's own, or both), and its size. Fullness is the minutes those sizes stand for, divided by
the episode's running time. The scenes' target lengths can't show this, because they always add up to the running time.

Plan the scenes suggests plot beats from the notes, season plan, and episode outline. A new plan refreshes the suggestions
and keeps beats the writer has added or saved. Stored plot beats stay out of model requests because they may name a secret
before its scene. Fullness is calculated from the stored sizes. A beat remembers the outline it was written from, and the
page says so when the outline has changed.

## The book

Each story creates an empty book under `STORY_BUILDER_AUTHOR` (default `Jason Kane`; set it in
`configuration.toml`). The book's `config.json` holds `story_id`, which is how a renamed or moved book is found
again. There is no foreign key: a `books` row does not exist until a chapter is saved. Deleting a story keeps its book.

Putting a chapter in the book uses the same `save_raw_chapter` as the app's text import, so BookAdaptor's own steps
carry on from there. `book_text_hash` on chapters and beats records what was written; a different hash later means the
book was edited. Once a chapter is in the book, saving a prose or script edit syncs it while the book still holds the
original text and has no timeline or rendered work. If BookAdaptor has edits or work to replace, StoryBuilder saves the
draft and opens a confirmation dialog with the estimated re-render time. Confirming keeps a restorable chapter backup
before applying the edit. When the changes map to the existing timeline, StoryBuilder retires the affected recordings
and the selected media on individually matched shots whose descriptions changed. Other recordings, shots, and sound
cues remain available when the final video is rebuilt. Structural edits and BookAdaptor changes that do not map safely
to the timeline require the chapter replacement dialog. Estimates use available render history or a rough range based
on the affected work.

A script goes in through `script_import.py`, which makes the timeline: each scene, picture, line, pause, and sound.
“Put in the book” first shows what that would be. A line of more than 16 words becomes several phrases, cut where a
speaker would breathe, with every word kept. The timeline is marked so the shared steps can tell a script from prose:

| Mark | On | Effect |
| --- | --- | --- |
| `script_mode` | phrase | “Assign Characters” leaves the speaker alone. Voice-over and off-screen lines move nobody's lips. “Place image slots” cuts a long shot at its phrases, to keep each picture within one clip. |
| `script_pause` | silence | The pause belongs to the picture it was written for. Other pauses hold the picture before. |
| `script_names` | scene | Prompts use the script's name for a character, unless the episode says the full name. |

Nothing changes for a chapter without these marks. `story_script_layout` in the chapter's `config.json` is the version
of the converter. An episode from an older one can be put right (`script_repair.py`) without new recordings, except for
lines another voice read. Raise `script_import.LAYOUT` only together with a repair for the version before.

A chapter takes its episode's title when it is put in the book. The chapter's `config.json` remembers the title given as
`story_chapter_title`; if the chapter has since been renamed in the book, the book's title stays and the Draft tab shows both.

## Drafting

- A passage is one beat, plus any beat told inside it (Theme Stated is told inside Set-Up).
- `story_drafts` holds every version; the highest number is current, and versions are never changed.
- A run (`story_draft_runs`) skips passages that have prose, so trying again resumes at the first unfinished one.
- The AI replaces prose only when one passage is asked for by name, or a whole part is redrafted (`again:<number>`),
  and never prose the person wrote or edited. A redraft is written from its own new scenes, not the ones it replaces. If
  it fails, asking again carries on with the scenes it had not reached.
- With steps, a run also sums up earlier episodes that changed, plans an episode whose scenes are empty, and sums up and
  checks each finished one. A first publication requires the continuity check. Syncing a manual edit leaves its check
  due in StoryBuilder.
- With `cost_first`, a part or a range is drafted only once its estimate has been shown.
- An empty beat gets a suggested plan first. Empty slots and unsettled contradictions are sent as `left_open`, and
  whatever the model says it invented is listed under the passage. Both depend on the model following instructions.

## Model jobs

The choice between Hosted and Local is one setting for all stories, saved on each job when it is queued.

**Local**: `story_builder_llm` runs in `video_worker` on `llama_context`. The AI buttons stay off until a worker that
knows the action has started: it copies `gpu:worker-instance` to `story_builder:worker-ready`, and to
`story_builder:worker-drafts` if it can also draft. Restart `video_worker` after changing this code.

**Hosted**: `story_worker` takes jobs from `story_builder_hosted_jobs`, never the GPU queue. Only it reads the key,
from the git-ignored `.env.story` (start from `.env.story.example`). It reports what it can do in Redis, and the page shows that. The
most a call could cost is reserved against the monthly limit before it is sent. Run one copy.

After changing `render.py`, `live.py`, or `pages/`, restart `websocket`, which renders live updates.

## Tests

`tests/test_story_builder.py` needs nothing. `tests/test_story_builder_store.py` needs `BOOKADAPTOR_TEST_DATABASE_URL`
pointing at a disposable PostgreSQL; it uses its own schema.
