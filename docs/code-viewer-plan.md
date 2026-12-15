# Code viewer implementation handoff

## First deliverable — one Home visit

Start at GET http://localhost:8080/ in a fresh tab. Show a read-only call tree of the work needed to display Home. A stack at one instant would lose completed calls. Preserve those calls as siblings in invocation order under their caller. Use separate trees for subsequent requests connected by browser initiators. Zoom changes visible nesting depth. There is no execution cursor. Debugging is deferred to TODO.md.

**Scope and evidence.** A fresh Chromium visit returned 200 for all four application requests below. The function relationships come from source inspection, not runtime instrumentation. Label those two kinds of evidence separately. Exclude static assets, third-party internals, startup, timer repeats and user actions from this first view. A generated link is not a route invocation. Do not start services or perform probes from the viewer.

1. GET / → Flask dispatch → home.views root lambda → render_template('home.html'). Show the panels() context processor, service_table.html include and ten direct service_panel calls. Redis and Postgres each call home_panel.render() → render_template → panels() and service_panel, for twelve panel occurrences in this snapshot. Expand the macro to panel_members(), member template or caller where applicable, and panel_destination(). Preserve repeated occurrences in template order when expanded. Treat create_app and blueprint registration as provenance outside the visit.
2. HTML response → browser. Render three independent branches without imposing an order between them.
   - Deferred panel-versions.js IIFE → refresh() → fetch GET /programs/panels/versions → versions() → panel_versions() → load Compose configuration, _docker inspections and image_version() → jsonify → refresh continuation → updateLauncher(), label and cell updates, service-table-data listener and conditional redraw.
   - Redis member HTMX load → GET /programs/redis/panel-status → bound status() → running() → Redis PING check → render_template with panels() → make_response → HTMX swap.
   - Postgres member HTMX load → GET /programs/postgres/panel-status → its own status() → running() → SSL negotiation check → render_template with panels() → make_response → HTMX swap.
3. Start with manually verified data and open-source JointJS. Give each occurrence an id, caller id, sibling ordinal, display label, evidence span and relation (call, return, browser trigger, HTTP or continuation). Group repeated calls with counts. At depth zero show the visit and three follow-ups. Increase depth to reveal nested calls in place, retaining parent labels and readable text. Support independent branch expansion, pan, fit and reset. No debugger controls. Test the zoom knobs here before building a repository index.
4. Next replace fixture edges with source-derived registration, template and JS links for this path only. Use a fresh Playwright context to record method, path, initiator and status, ignoring assets. Match by method and path, never response order. Compare the four roots, nested call sites and counts to this baseline. Update counts as Home evolves. Test that two status methods remain distinct, that an unvisited link adds no call, and that an unavailable dependency shows an incomplete branch. Record conditional paths as possible unless actually observed. Do not require new server tracing or the global cache for this slice.

## Later rollout — whole repository

The remaining sections describe later expansion after the Home prototype has been reviewed. Start the production page in Home visit mode. Provide an explicit switch to the repository overview when available.

This is a static map of possible execution. Never run application code, submit a task, claim a branch was taken or invent a chronological order between independent triggers. The overview covers everything by aggregation. Full detail means every source operation can be reached and read in the canvas. Fitting the entire expanded repository in one screen would contradict readability. Fit changes the amount of detail first.

### Decisions to preserve

- Directory, filename, import proximity, file size and source order across definitions contribute **zero** to grouping, ranking, coordinates, colors or labels. Physical paths are necessary for discovery, import resolution and provenance only. Reveal them in an optional inspector. Lexical order **within** a block determines execution where the language specifies it.
- Distinguish a canonical definition, a source call site and an occurrence in the current view. Cycles and shared helpers must never cause unbounded expansion. Keep layout independent of the rendering library.
- Interpret 1:1 as one source-backed object per statement or compound header at the deepest level, including declaration headers. Nested calls have individually selectable spans inside the owning object. No concatenating three assignments into a single leaf, no fake source for routing joints. Offer expression drill-in for nested calls, short circuits, conditional expressions and comprehensions. Keep the parent as context, highlight the exact subrange and avoid duplicating the same instruction as a sibling. Show the exact original text including comments and whitespace in a selectable source view. This is source granularity, not bytecode.
- Use deterministic rules and local assets. No LLM, external indexing service, paid JointJS plugins or runtime network dependency. Show uncertainty and coverage. No graph editing, runtime tracing or source writes.

## 1. Build the smallest useful screen

1. Add Flask blueprint `code_viewer` at `/code/` in `home/code_viewer/__init__.py`, register in `home/app.py`. Use Home's existing configured `POLISH_WORKSPACE` as root, injectable for tests. Home already sees the checkout. Do not expose the workspace via static serving.
2. Add `code` to both panel mappings in `home/service_info.py`, service home, path /code/, port 8080. Follow the unmanaged Polish panel in `home/templates/home.html`, add `home/static/images/code.svg`. Check shared home member metadata and duplicate service IDs so Polish still opens correctly. No program launcher or worker dependency.
3. Create `home/templates/code.html` and `home/static/code/` with code.css, main.mjs, store.mjs, projection.mjs, measure.mjs, layout.mjs, paper.mjs, controls.mjs and transport.mjs. Use pure modules outside the DOM adapter. Version the **entire** asset graph via a versioned URL prefix or fingerprinted build, including imports. Serve locally. Pin an available exact open-source @joint/core 4.3.x release in package.json and lockfile after verifying the package. Copy its browser distribution and license to Home static vendor assets with a reproducible script and checksum test. Home's Python image has no npm runtime. Validate loading without a CDN. Check [JointJS Paper API](https://docs.jointjs.com/api/dia/Paper/) and the JointJS MCP against the installed version.
4. Use a single viewport-sized dia.Graph and dia.Paper with async rendering, initially frozen, interactive false, explicit shape namespaces. Use core SVG elements with custom markup for header, body lines, badges and expansion affordance. Render strings as text nodes only. Use standard links with explicit vertices. Freeze, diff by occurrence ID, remove obsolete links before nodes, update changed geometry/attributes only, add links last, unfreeze in batches. Use model geometry during asynchronous rendering. Wait for render completion before measuring actual painted results. No PaperScroller dependency. Implement pan and pointer-centered transforms with paper.translate/scale and clientToLocalPoint. Keep world coordinates unbounded in both axes. Only put the viewport plus one screen of overscan in JointJS. Include crossing links with clipped endpoints or labeled boundary stubs. Keep any full graph outside JointJS.
5. Top bar with Home, search, back/forward, breadcrumb, Fit, fullscreen, settings. Small bottom control with minus, continuous detail slider, plus, current detail and visible/hidden counts. Inspector opens beside the graph and resizes its available area. Show signature, inbound/outbound sites, edge proof, exact source, location and diagnostics. Search by action, route, symbol, label or source text. Page results, center and highlight the selected occurrence. Use a compact legend. Provide visible buttons as well as shortcuts, keyboard focus, parallel accessible list of current steps, reduced motion and adequate contrast. Do not hijack browser zoom or text input shortcuts.
6. Before writing parsers, feed transport a **test-only** fixture with two routes calling the same helper, sequential calls, a fork and join, a loop, a recursive call, queue handoff, unresolved dispatch, disconnected definition, a 100-way fan-out and one 400-character line. Include enough nested calls to descend at least six times. No fake content on a real empty workspace.

## 2. Implement zoom as reversible decisions

**The unit of zoom is a decision to open one particular box.** Do not swap the entire diagram at fixed global levels. A single view can contain a closed workflow, one open handler and one full statement. Maintain a stack of reversible replacements for the active lens, separate from browser navigation history.

| Closed box | First expansion | Further expansion |
|---|---|---|
| Behavior family | related triggers and independent flows | one trigger's causal chain |
| Flow | ordered stages and asynchronous boundaries | one stage's calls and decisions |
| Routine invocation | branches, calls, effects and folded straight runs | individual headers and statements |
| Call within a statement | inline callee between call and continuation | callee steps under a new frame |
| Source leaf | full text and operand highlights | magnify text, never create fictitious detail |

Start with these user-adjustable values. Treat them as hypotheses. Use a drawer labeled Zoom lab. Include reset, named presets, copy/paste validated JSON, localStorage schema version and live metrics. Never put source text into settings.

| Control | Initial | Bounds or meaning |
|---|---:|---|
| Wheel travel per opening | 180 normalized px | 60–600, fewer means faster |
| Reversal dead band | 0.20 steps | 0–0.5 |
| Automatic call depth | 2 | 0–8 relative to current focus, 0 keeps callee bodies folded |
| Neighbor radius | 1 | 0–4 flow hops eligible for automatic opening |
| Context on each side | 2 | 0–8 predecessor/successor boxes retained |
| Branch preview | 3 | 1–12 arms before grouping remainder |
| Straight run length | 5 | 1–20 statements per intermediate block, ignored at leaf detail |
| Visible box cap | 32 | 4–120 including continuation boxes |
| Target occupancy | 0.60 | 0.3–0.85 of usable viewport area |
| Minimum text | 15 CSS px | 14–22, applies to edge labels too |
| Card width | 42 ch | 24–90, limited by usable width |
| Horizontal / vertical gaps | 36 / 48 px | 16–120 each |
| Transition | 160 ms | 0–400, zero for reduced motion |

**Input and state**

- Track snapshot, focus occurrence, path of frames, camera, positive fractional zoom progress, open/closed overrides by occurrence, selection, anchor, layout version and history. Store prior replacement, geometry and camera for undo. Serialize a compact focus path and settings reference in the URL fragment. Validate paths against snapshot on restore. Never put raw code in URLs.
- Wheel up advances detail under pointer, wheel down reverses. Convert deltaMode lines to 16 px and pages to viewport height, accumulate signed travel, process at animation frames. Lock the target for a gesture until 150 ms idle or deliberate pointer movement beyond 24 px. Ignore jitter after reversal until the dead band is crossed, then count only excess. Blank space targets nearest visible box, then focus. Drag background or Space+drag pans. Two-finger pinch on touch changes detail around midpoint. Plus/minus each perform one decision, slider scrubs the same decision stack, with a moving upper bound as more children become known. Display depth separately from the optical scale.
- During partial travel magnify around the anchor up to 1.18×. On commit rebase geometry at readable scale and interpolate positions, keeping the header or selected call port fixed. Translate by old screen anchor minus new screen anchor. Never scale below the text floor, even during transition. Reverse by popping the matching replacement. When focus changes, restore its ancestor chain before unwinding unrelated frames. Fit packs the current scope, folding lowest priority automatic expansions until measured bounds fit. Overview explicitly returns to roots. Preserve pinned choices for return.
- Double-click or Enter toggles a box. Keep explicit expansions local to the selected occurrence. Show recursive references as links to ancestors. Back/forward restores focus, camera and overrides.

**Projection algorithm** in projection.mjs, same inputs always yield same output

1. Begin with the last committed frontier. Resolve mandatory focus path and explicit choices first. For each opening choose the pointed closed occurrence, otherwise the nearest eligible descendant on the selected path, then siblings by flow distance, screen distance to anchor, estimated extra area, semantic ID. Skip closed locks, recursive repeats, unknown targets and automatic depth overflow. An explicit click on an unknown target opens its evidence. On reaching automatic depth offer focus to re-root there. Avoid zoom drifting to a distant branch at a leaf.
2. Request only missing children. Retain old geometry and show a local pending badge. Coalesce by snapshot and ID. On completion check gesture generation, focus and snapshot again. A reversed gesture may warm cache but cannot change the picture. Replace one box with its entry, child frontier and exits. Redirect incoming/outgoing edges through matching ports, preserving return, error and queue semantics. Combine parallel summary edges by type and count, never discard the underlying IDs.
3. Estimate budget as min(box cap, floor(usable area × occupancy / median padded card area)), minimum one. Actually measure and lay out before accepting. If over budget, collapse farthest automatic siblings first, then group contiguous runs or arms with exact counts and clickable “Show next N” links. If still too big, enter a local frame with caller and continuation breadcrumbs. For a giant routine use a sliding window with previous/next anchors and stable line ordinals. Any hidden object must be reachable. No hard cap on manual exploration. Keep existing pins dormant outside the frame.
4. Save replacement and inverse plus anchor. On zoom out restore the earlier frontier without recomputing a different cluster. Invalidate geometry on font, size or settings change and relayout from the same semantic state. Only recompute affected regions. A fast multi-step gesture must end in the same state as discrete steps.

**Readability and placement**

Measure after document.fonts.ready with canvas measureText using the rendered font. Use monospaced source, line height 1.45, 14 px padding, explicit SVG tspans and measured badges. Wrap at token boundaries then grapheme boundaries, preserve indentation with hanging wraps and retain original copy text. Never ellipsize visible object text. If one object exceeds the window, use a dedicated full-width reading frame with vertically scrollable complete content, no nested tiny scroll boxes. Fullscreen uses Fullscreen API with CSS fallback and ResizeObserver. Repack on inspector or display changes.

Use a top-to-bottom structured layout. Recursively size sequence by max width and summed heights, fork by summed arm widths and max height, merge beneath arms, reserve outer lanes for loopbacks and exceptions. Keep calls inline, async handoffs dashed and labeled, unknowns dotted and labeled. Use a border accent plus icon for focus. Keep arrow and label lanes clear of boxes. For nonstructured graphs condense strongly connected components, rank the resulting DAG by longest predecessor chain, sort ties by previous order then semantic key. Pack independent roots in a grid without connecting them. Use orthogonal waypoints and boundary references for long cross-links. Reserve the old parent slot when possible, shift only colliding neighbors. Never run a global force simulation. Cache measured sizes and local layouts by children, font, available width and settings.

**Prototype gate** — demonstrate the same fixture at depth 0, 2 and 5 with identical camera size. At depth 0 procedural statements still unfold. After repeated zoom at depth 2 the second nested routine is open and the third is closed. Explicit expansion opens the third without opening its peers. Test a wide and a deep path. Record a short comparison and leave all knobs available. Do not freeze a preferred preset without user feedback.

## 3. Build the source index

Implement in `home/code_viewer/`. Keep parsing, resolution, grouping and storage separate. No Flask imports in the analysis core.

### Discovery and coverage — inventory.py

- Inventory the working tree, including modified and untracked first-party files. Use fixed argument git ls-files -co --exclude-standard -z under the configured root, filter missing/deleted files and deduplicate. Supply a bounded directory walker for fixtures without Git. Review a checked-in source manifest for first-party roots including src, home, integrations, scripts, tests, docs scripts, docker tooling, root entry points and relevant templates/workflows. Explicitly classify archive/backup copies, third-party bundles including bundled editor code and declaration files, generated maps, caches, environments, run output, books and models. Do not assume every JS file is ours. File rules select eligible inputs only.
- Never read .env files, credentials, private settings, arbitrary paths, ignored runtime stores or symlinks. Open regular files relative to trusted root with no-follow checks on each component. Reject traversal, special files and oversized inputs before reading, bound aggregate work. Give files over 4 MiB a visible review reason. Use trusted local access only. Restrict page, API and socket to authorized local developers, validate Host and socket Origin, reject cross-origin requests, disable CORS and HTTP source caching. Check actual client address through Docker before release. If local access cannot be enforced, bind Home locally or add explicit authentication before exposing source. Do not silently broaden access or change unrelated Home availability.
- Publish counts by language and status with drill-down for parsed, source-only, failed, excluded and unsupported. Count every candidate once. Do not expose sensitive excluded contents. Include tests, tooling, disconnected declarations and the viewer itself. Filters can hide them with visible counts. No silent omissions. A local sample across src, home, scripts, tests and integrations found 632 Python candidates and about 85k statements. Benchmark the actual filtered checkout again.

### Data types — model.py and a shared JSON fixture

Use a versioned schema. Store normalized tables, not a nested copy of every possible path.

| Record | Required fields |
|---|---|
| Source | opaque id, language, content hash, encoding, relative provenance, status, diagnostics |
| Span | source id, start byte inclusive, end byte exclusive, start/end display line and column |
| Definition | id, kind, lexical owner, name, signature, header span, body ref, semantic tags |
| Operation | id, owner, kind, ordinal within block, span, label, child block refs, call sites |
| Edge | id, from, to or unresolved ref, kind, guard, call site, confidence, evidence spans, candidate ids |
| Summary | id, label, member refs, entry/exit ports, counts by kind, estimated child size |
| Occurrence | parent occurrence, site id, target id, frame ordinal, expansion state |

Use length-delimited hashes of language, lexical symbol chain, signature and structural disambiguator for definitions. Use owner plus normalized syntax fingerprint and identical-sibling ordinal for sites. Keep a separate opaque storage ID for genuinely indistinguishable duplicates. Do not merge identical functions across scopes. Do not use file order to resolve ties. Remap unchanged symbols on refresh, fall back to nearest surviving ancestor on ambiguity. Use normalized UTF-8 parser offsets with a mapping back to original bytes and JS UTF-16 positions. Test CRLF, tabs, non-ASCII, emoji and multiline strings.

### Extractors — extract/python.py, javascript.py, templates.py, other.py

1. Python first. Parse without imports via ast and tokenize. First pass stores scopes, imports, aliases, definitions, decorators, literal values, call sites, control/effect summaries and spans. Include top-level initialization, class bodies, closures, defaults, async functions and lambdas. Second pass on demand builds block structure and control edges. Use token boundaries for decorators, elif, else, except, finally, match/case and compound headers, since parent AST end offsets include bodies. Retain comments and blank gaps for lossless reconstruction. Semicolon-separated statements have separate spans.
2. Build blocks with explicit normal and exceptional continuations. Sequence exits feed the next entry. Branch arms rejoin only if reachable. Model break, continue, loop else, early returns, raise, exception handlers, finally on abrupt exits, context manager cleanup, yield/resume and await. Keep definitions separate from invoking bodies. For nested calls evaluate operands in language order and attach distinct site IDs. Flag unsupported semantics conservatively, never imply exact runtime coverage.
3. JavaScript via pinned Python tree-sitter and tree-sitter-javascript bindings, tested in Home and the isolated unit image. Include ES modules, CommonJS, IIFEs, arrows, methods, event listeners, promises, async/await, optional chaining, DOM events, fetch, HTMX and socket sends. Extract inline script ranges with original offsets. Mark syntax error regions while indexing valid siblings. Add TypeScript grammar if first-party TS exists.
4. For Jinja/HTML use template tokens with original spans for blocks, macros, includes, forms, HTMX attributes and script boundaries. Never render templates. For CSS expose selectors, rules and declarations. For first-party shell, SQL, Docker, workflow JSON/YAML and other discovered executable formats, add grammar or structured adapters, e.g. workflow nodes linked by explicit input references. Parse data safely without expanding aliases or executing expressions. Provide exact source-line fallback and a diagnostic for unknowns. Source-only fallback is a coverage gap, not completion of a semantic adapter. Record a language matrix and close gaps for first-party executable formats before claiming whole-code support.

### Linker — resolve.py and bridges.py

- Resolve lexical binding, import aliases and exports, known receiver types and self/cls before heuristics. Record exact, inferred, ambiguous or unresolved with proof. Never globally join on a bare shared name. Keep external calls as boundary objects. Support inverse queries for callers and readers. Distinguish contains, next, true/false, case, loop, exception, call/return, await, trigger, publish/consume, enqueue/dispatch, read/write and reference. Do not treat containment or a shared table as execution.
- Build keyed registries for Flask blueprint prefixes + method + route, URL builders, template references, DOM event targets, socket action literals, queue names + task discriminators, worker dispatch maps and subscriptions. Propagate constants through literal dictionaries, wrappers, local aliases and simple parameter substitution with a bounded worklist. Track guards, including membership tests and early returns. A queue edge represents possible delivery. Never draw a synchronous return from another process. Dotted candidates require user selection. Keep evidence accessible from either endpoint.
- Real acceptance path: locate assign_characters_button and missing_asset_button in src/artifact_editor/chapter/htmx.py. Follow the literal chapter_assign_characters through the generated action to the matching socket dispatch in src/websocket/server.py, enqueue_task with VIDEO_QUEUE, the matching consumer and run_video_job branch, then assign_phrase_speakers in src/artifact_editor/characters/characters.py. Inspect src/render_worker.py for delegation. Prove the actual dispatch guards in the current checkout. Keep run_chapter_add_all's separate call distinct. Status-label maps are not consumers. Derive the path from syntax, never hardcode these symbols as graph edges. No generation during verification.

### Logical overview — group.py

1. Identify entry events from registrations, commands, scheduled tasks, UI handlers, consumers, tests and initialization. Extract verbs and objects from action strings, UI labels, signatures and known effects. Prefer exact displayed labels. Use humanized symbols as fallback. Keep evidence for each label.
2. Condense recursive components. From each entry follow causal edges to depth 6 for grouping only, weighting each reachable symbol by 1/(1+distance) and inverse entry frequency. Discount generic hubs. Build candidate pairs using inverted postings for rare shared operations, event keys, resources and meaningful tokens. Ignore common stop words. No all-pairs repository matrix.
3. Start similarity at 0.5 weighted Jaccard of reachable operations, 0.3 shared event/resource keys and 0.2 label token Jaccard. Renormalize for missing signals. Merge highest-scoring adjacent groups above 0.35 with deterministic semantic tie breaks, recomputing group features. Cache the merge tree. Expose threshold and hub cutoff in advanced settings. Never force unrelated entries into a named workflow to hit a box count. Page independent families if necessary. Label from shared action/object pairs, otherwise show representative trigger labels and counts.
4. Split a flow at decisions, queue boundaries, externally visible effects and joins. Fold straight regions. Show shared helpers as references from each caller. Assign disconnected components their own searchable roots by behavior or declaration type. Every canonical operation must be reachable via containment even without incoming calls. Deduplicate counts by canonical ID. Test by physically moving/renaming files and fixing imports while preserving behavior. Compare normalized groups, ranks and layout, excluding provenance and opaque IDs.

## 4. Fetch and cache only what is needed

### Server — cache.py, indexer.py, socket.py

Use SQLite WAL on a private local writable cache volume outside the checkout, with per-workspace namespaces and restrictive permissions. Never use pickle. Home has two synchronous Gunicorn workers today. Do not hold those workers open with persistent sockets. Add a tested threaded Gunicorn configuration with sufficient spare request threads and Flask-Sock/simple-websocket support, or isolate the socket endpoint if Home responsiveness fails. Pin new dependencies in home/requirements.txt and tests/requirements.txt. Check test image Python compatibility. Use a separate bounded indexing process, not per-client scans. Start on first viewer connection. One writer elected by OS file lock, readers use short transactions. Workers share committed state and progress via local IPC, e.g. Unix domain socket with snapshot on subscribe. Clean up dead sockets under lock. Bound queued work, client count and idle lifetime. Never route source through BookAdaptor's job queues.

- Cold open immediately paint shell, index entry signatures and links first, publish partial coverage, then complete summaries. Parse bodies for detailed control flow only when requested. Prioritize the selected definition over background work. Warm open serves last complete graph immediately with revision and freshness badge while validating. On open, explicit Refresh and debounced filesystem notifications reconcile creates, edits, renames and deletes. No recurring browser HTTP checks or page reloads.
- Manifest stat hints include inode, size, mtime_ns and ctime_ns. Hash changed bytes, force hash on explicit refresh. Cache extraction by hash + language + parser/schema versions. Attach provenance separately. Re-resolve changed exports, callers, unresolved-name subscribers, action registries and reverse dependencies. Rebuild affected summaries and ancestors. Initially permit a full relink of cached facts for correctness. Compare incremental results to clean rebuilds. Cache negative results by hash too.
- Publish immutable revision only after consistent linking in one transaction. On partial failure keep other entries usable and show errors. Never combine new source with old spans. Check content hash before source reads, return stale if changed. Retain two revisions plus active readers, prune unreferenced detail LRU at 512 MiB initial target. Recover from corruption by rebuilding derived data. Handle read-only/cache-full cases via bounded memory mode with a warning.
- Browser stores only the active working set, previous layouts and bounded LRU of detail responses (initially 32 MiB). Prefetch one hop on stable focus when idle. Cancel obsolete work and deduplicate concurrent requests. No whole-repo JSON download.

### Transport contract

Same-origin WebSocket /code/ws. On connect or reconnect send a fresh snapshot with schema, revision, indexing state, coverage, roots and diagnostics summary. Stream progress, revision-ready and invalidation events. Reconnect with capped exponential backoff. Resume by semantic focus, never replay stale mutations. HTTP GET /code/ serves shell and assets. Use explicit request/response messages for data.

```json
{"type":"expand","requestId":"r17","revision":"v9","id":"s42","cursor":null,"limit":40}
{"type":"result","requestId":"r17","revision":"v9","nodes":[{"id":"a","kind":"call","label":"Assign speakers","hasChildren":true}],"edges":[],"ports":{"entry":["a"],"exit":["a"]},"next":null,"total":1}
```

Also implement roots, search(query, filters), callers(id), source(spanId), evidence(edgeId), locate(id), refresh and cancel(requestId). Use opaque cursors tied to revision/query. Include group counts and continuation refs for unloaded targets. Validate enum, ID membership, query length ≤256, limits 1–100 and message size. Bound response bytes, paginate long source on valid character boundaries. Return typed invalid, missing, stale, busy, parse_error and unavailable results. No arbitrary file reads, evaluation, shell input, SQL fragments or regular expressions from client. Discard responses for superseded request generations. On failure retain last usable view and show Retry. Log timings and counts only.

## 5. Delivery order and proof

Each row is a separate reviewable change. Write tests alongside the implementation. Finish the row's checks before proceeding. Do not leave a production fixture switch.

| Milestone | Deliverable | Required proof |
|---|---|---|
| A | Home entry, local JointJS and fixture prototype | Fullscreen opens, pan/zoom/undo, readability and depth comparison pass |
| B | Inventory, records, Python extraction, SQLite | Exact spans and control-flow goldens, cold/warm identity, no executed fixture side effects |
| C | Socket, real Python projection and search | Open actual Home, drill from search to exact statement, reconnect and recover |
| D | JS, templates, queue bridges and logical clustering | Assign Characters path, ambiguity and relocation tests pass |
| E | Remaining adapters, coverage and incremental refresh | Every eligible input accounted for, stable unrelated IDs, no stale source, no orphaned operations |
| F | Performance, accessibility and tuning | Record results below, screenshots and unresolved limitations in docs/code-viewer-validation.md |

**Automated suites**

- Add tests/test_code_viewer_*.py with temporary workspaces, no reliance on .git or network in the isolated suite. Include two identical names, duplicate bodies, invalid syntax, file deletion during parse, adversarial symlink, HTML/script strings, stale span, huge file, cycles, concurrent readers, process crash before commit, cache version bump, denied origin and malformed messages. Verify each source statement has exactly one canonical owner, each leaf maps to its exact slice, block and trivia reconstruction is lossless and synthetic connectors have no invented source. Compare actual checked-in small integration samples where available.
- Add tests/test_code_viewer_js.cjs using node:test and dynamic imports of pure modules. Freeze fixture inputs. Assert deterministic projection, override isolation, counted hidden children, depth 0/2/5, loop bounds, slider parity, reversal jitter, out-of-order replies, undo after 20 steps, resize, Unicode wrapping and no overlaps. Use seeded random graphs to check every projected edge endpoint exists or has an explicit stub.
- Add tests/e2e/code-viewer.spec.cjs with explicit http://localhost:8080/code/ since Playwright defaults to 8082. Test Home navigation first. Use real browser font and SVG bounds. Exercise mouse, keyboard, touch, fullscreen, inspector, search, deep link, Back, branch choice, large card, disconnection and two concurrent tabs while Home still responds. Use intercepted transport fixtures for deterministic extremes and a separate real read-only integration test. Never edit the actual checkout for a live refresh test. Never click a generation control.
- At 1366×768 and 1920×1080 assert screen-space text height via computed font size × SVG transform scale meets configured floor. Test all line boxes inside card padding, no clip/ellipsis, no label collision, complete long text via reading frame, no unrelated overlay, anchor drift ≤4 CSS px after settling unless constrained at an edge. Verify same focus and neighboring positions on inverse steps. Check screenshot manually at overview, mixed depth and deepest source. Check reduced motion and browser zoom at 200%.
- Measure on this checkout and a generated 100k-operation fixture. Record hardware, revision, candidate counts, cache state, payload bytes, mounted cells, cache hits, peak RSS, p50/p95 across 30 interactions. Initial targets on local desktop: shell <500 ms, first useful cold roots <3 s, warm roots <500 ms, cached expansion p95 <100 ms to first changed paint, uncached local expansion <400 ms, pan frame p95 <20 ms, no unbounded memory growth after 100 reversals. Measure transitions separately. These are targets, not measured results. If slow, profile parse, link, transport, layout and paint separately. Do not shrink fonts to pass.
- Compare three presets on identical tasks: follow a queue hop, collapse a helper, trace one branch to source and return. Start with Quiet (depth 0, radius 0, cap 14), Balanced (2, 1, 32), Deep (5, 2, 56). Record wheel travel, accidental openings, anchor drift, backtracks and time to target. Keep Balanced as provisional default. Leave knobs available after tuning.

**Running application and handoff**

Follow AGENTS.md. Inspect docker compose ps and recent logs for active work. Rebuild Home for dependency/image changes and recreate for Compose changes. Restart only affected services after Python edits. Verify Home readiness, socket acknowledgment, live data, versioned assets after browser reload and existing Polish and Tests links. No generation job is needed. Rebuild changed runners with `BUILDX_BUILDER=default docker compose --profile test build test_unit test_ui`. Launch the full Python and JS suites via Home → Tests → Run unit tests. Launch UI checks through Run UI tests with Editing checks and verify the new spec is discovered. Keep viewer tests read-only. Record run IDs, reports, screenshots, coverage matrix, timings and any unverified behavior. Passing unit tests alone does not establish live readiness.
