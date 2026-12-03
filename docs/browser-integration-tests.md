# Browser integration suite

This is a real Chromium suite against the running application. It retains
**Test Author → Test Book → Test Chapter** in Library. Story content lives in
`tests/e2e/fixtures/story.txt`; the original source-image fixture lives beside it.
The story includes narration, two named speakers, objects, dialogue, an
appearance change, and a change of setting and time of day.

## Run

From the running **Home → Tests** page (`http://localhost:8080/tests/`), choose
**Run UI tests** and either Full journey or Editing checks. The page shows live
output and retains the latest completed UI result independently from unit test
results. Its browser-report link opens Playwright results directly from Home.
See [Home test runner setup](../home/README.md#run-tests-from-home).

```sh
npm ci
npx playwright install chromium
npm run test:e2e
```

The first run creates the author and book through visible forms and uses Single
Chapter in the chapter breakdown form. Fresh mode rejects an existing Test
Author rather than silently treating reuse as creation coverage. To run against
the persistent fixture again:

```sh
BOOKADAPTOR_E2E_RESUME=1 npm run test:e2e
```

The reserved Test Book is edited by resume runs. It must not hold personal work.
Creation is not re-exercised when those entries already exist. Resume skips an
already completed split instead of clicking a disabled button. Keep a fresh
Library environment when specifically validating creation or breakdown changes.
No backend reset or hidden setup endpoint is used.

When the story fixture changes, resume edits the chapter's Text and uses the
visible Remove all Phrases action before splitting it again. Set
`BOOKADAPTOR_E2E_REBUILD=1` to request that same reset even for unchanged text.
It applies only to the reserved Test Chapter, and the app rejects removal while
that chapter has queued/running work.

For a quick run without generation or rendering:

```sh
BOOKADAPTOR_E2E_RESUME=1 npm run test:e2e:editing
npm run test:e2e:report
npm run test:e2e:coverage
```

The editing profile explicitly skips generation/video tests. A green editing
run does not verify workers, generation or video output. Full mode uses the real
configured providers, resources and queues. It does not substitute generated
media or stub worker results. One worker and zero automatic retries prevent
fixture races and accidental duplicate generation submissions. Run only one
copy of this suite against this fixture at a time.

Configuration:

| Variable | Default | Purpose |
| --- | --- | --- |
| `BOOKADAPTOR_E2E_URL` | `http://localhost:8082` | Application origin; Library is `/library/` |
| `BOOKADAPTOR_E2E_RESUME` | unset | Set `1` to reuse the reserved fixture |
| `BOOKADAPTOR_E2E_REBUILD` | unset | Set `1` to remove the fixture's phrases through the UI and split again |
| `BOOKADAPTOR_E2E_PROFILE` | full | Set `editing` to skip model/render jobs |
| `BOOKADAPTOR_E2E_JOB_TIMEOUT_MS` | `3600000` | Completion timeout for each real job |

The app, WebSocket server, database, queues and relevant workers must already
be available. Tests never restart services, change providers, cancel unrelated
jobs, or change queue priorities. Other work can delay completion. Inspect the
UI queue before retrying an interrupted run: a timeout does not cancel a queued
or running job unless the runner can identify its own still-queued command and
use that row's Cancel button. It leaves running jobs and unrelated work alone;
inspect the queue if UI cleanup could not be confirmed.

## UI boundary and evidence

All application changes use rendered forms, shadow-DOM inputs, rich-text
editors, file choosers and clicked buttons. There are no direct HTTP commands,
database/filesystem seeding, app-function calls, request stubs, or injected
browser storage. File reads in the runner supply user upload/story inputs only.
DOM and media-property reads are assertions, not hidden setup.

Save checks observe responses to requests initiated by the UI, then reload to
check persistence. Job checks read the job identity from its rendered button,
require coordinator acknowledgement within 30 seconds, then require a terminal
successful status. The app reloads immediately on completion of many jobs;
the runner also observes the WebSocket HTML received by that UI to retain the
short-lived terminal status. A failed or cancelled status fails immediately.
There are no MCP or backend status calls in the test runner.

Video checks require a positive duration, decoded dimensions and no media error;
downloads must finish successfully. Reports include browser errors, visible
text, visible controls, failure screenshots, and Playwright traces. Diagnostics
can contain the current queue labels, including other books shown in the UI.

Publishing tests open YouTube, TikTok and GitHub panels and exercise local
YouTube settings controls. **They never connect accounts, submit uploads, or
publish commits.** The current YouTube form persists settings as part of upload;
there is no independent save control, so this suite does not claim to verify
persistence of those unsent edits.

## Coverage and extending the fixture

`tests/e2e/workflows.json` is the browser workflow ledger. The coverage command
combines it with the latest actual Playwright results and writes
`test-results/workflow-coverage.json`. It distinguishes passed assertions,
failed assertions, unverified/skipped workflows and workflows not implemented
yet. `npm run test:e2e:coverage -- --strict` exits unsuccessfully until every
listed workflow has passing browser evidence. Catalog/form checks for Styler,
Theater and workflow templates cover only their named interactions.

**This initial suite is not exhaustive coverage of every UI feature.** The
ledger lists the remaining author/source-audio, timeline, image, animation,
Director, queue, Styler, Theater and workflow-editor branches explicitly.
Existing isolated tests in `docs/ui-feature-tests.md` do not fill these browser
coverage gaps.

When adding a feature:

1. Add or refine its workflow in the ledger; leave an empty list until real
   browser assertions exist.
2. Extend the story or upload fixtures with a minimal passage/input that
   exercises it. Keep one book and one final chapter with the fixed names.
3. Add a named test in the journey at its actual prerequisite stage. Use the
   shared UI helpers; never seed prepared state through APIs or internal files.
4. Assert persisted behavior and visible output, not just presence of a button.
5. Map its test IDs in the ledger and run the affected live profile. Update
   coverage claims only from those results.

Do not use blanket retries, force clicks, arbitrary sleeps, or mocked success
responses to make an asynchronous workflow appear healthy. A stalled
"Submitting…" must fail the acknowledgement check, not consume the full model
timeout.

## Live verification on 2026-11-29

- Editing profile against the running app: **19 passed, 16 explicitly skipped**.
- Full journey with a 60-second job timeout: the split request was acknowledged
  and persisted in the real queue, then timed out while still queued behind
  pre-existing work. Its own queued command was cancelled through the UI; a
  read-only queue check confirmed the original queue count was restored.
- No chapter generation or video completion was established by that run.
- Resume annotations distinguish reused author/book/chapter/image fixtures
  from fresh creation coverage. The latest workflow report lists 14 passed
  workflow groups, 13 unverified groups and 22 not implemented yet; strict
  coverage therefore correctly fails.
- JavaScript syntax checks and `git diff --check` passed. Only test tooling and
  documentation changed; no application service restart was required.

The bounded full-run result and trace were retained locally under
`test-results/full-run.json` and `test-results/full-run-generation-failure/`.
