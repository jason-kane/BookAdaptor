# BookAdaptor MCP

Codex and Claude Code can call BookAdaptor functions through the local stdio MCP server in
`integrations/mcp`. It launches on demand and exposes no network port. The
adapter submits structured JSON to the fixed `bookadaptor_control` command
inside the running artifactserver container. Application dependencies, database
access, storage guards, model caches, and durable queues stay in that container.

## Setup

Run from the checkout:

```sh
uv sync --project integrations/mcp --python 3.12
codex mcp add bookadaptor -- uv --directory /absolute/path/BookAdaptor/integrations/mcp run --frozen --no-dev python server.py
```

The server needs Docker access, Docker Compose, and a running artifactserver.
Use an absolute checkout path when registering it. Codex reads MCP configuration
on connection; open a new chat or reconnect MCP after adding the server.

Claude Code finds the same server through `.mcp.json` at the repository root.
Start `claude` in the checkout and approve the `bookadaptor` project server when
asked. `uv` must be on the `PATH`.

No provider keys are copied into Codex or Claude configuration. Dependencies are pinned
in `pyproject.toml` and `uv.lock`, separate from the main application image.

## Available tools

| Tool | Behavior |
| --- | --- |
| `list_books` | Active books and chapter numbers |
| `list_characters` | Canonical character tags and speech providers |
| `get_chapter_phrases` | Current application text, speaker, WAV, and timings; paginated |
| `get_source_status` | Recording inventory, timing jobs, and review totals |
| `get_alignment_review` | Active errors for one recording chapter; paginated |
| `inspect_source_passage` | Saved match, neighboring passages, nearby words |
| `get_source_clip` | Validate live text and audio identity; return file/range without extraction |
| `get_queue_status` | Queue counts and worker readiness |
| `get_queue_jobs` | Paginated CPU/GPU task records, including retained failure messages and debug details; GPU includes render coordination |
| `get_service_logs` | Recent logs for one Compose service, or only its tracebacks and errors; reads Docker directly, so it works while artifactserver is down |
| `get_job_status` | Latest status for a job UUID |
| `align_source_audio` | Queue regeneration or focused retries through Source submission |
| `set_character_voice` | Same provider validation/persistence as the character selector |
| `regenerate_character_audio` | Same submission as the button; replaces that character's WAVs across the whole book |
| `queue_chapter_job` | Missing audio/images/animations/metadata/characters, assign characters, or generate chapter video |

For **Add Missing Animations**, submit `chapter_missing_animations` after
resolving missing sounds and images. This also repairs short clips and
invalidated dependencies. For **Generate Video**, use `textoviva_rerender`
to assemble the chapter from prepared assets. Both use the web app's render
queue and worker prerequisites. Wait for `get_job_status` to report
`complete` before starting the next stage. Use a distinct UUID per stage.
A repeated submission with the same UUID returns `already_submitted` and
preserves the existing job's progress.

Read tools are annotated read-only. Tools that replace audio/timings or change
settings are annotated as mutations. Generation can invoke configured paid
providers and GPU services, and must correspond to work requested by the user.
Tool registration or testing does not authorize generation. Inspect first;
submit a requested command; poll its returned job ID. For source alignment,
`get_source_status` also reports the latest narrator job. Source job history is
limited to the existing latest-job record.

`chapter` in character regeneration identifies the originating chapter. Its
scope is the **whole book**, as with the web button. Use `request_id` with the
same UUID when retrying an interrupted submission to avoid duplicate jobs.
Selecting a voice alone does not replace audio. Generated videos need rebuilding
after audio changes, as with web-triggered regeneration.

## Extending the interface

Add a narrow function in `bookadaptor_control`, calling a shared application
command, then register a typed tool in `integrations/mcp/server.py`. Extract
shared commands from UI handlers when needed, as with `characters/jobs.py`.
Add tests for argument validation, queue semantics, and tool annotations.
Do not expose arbitrary Python, shell commands, Redis keys, SQL, filesystem
paths, or unvalidated task payloads. Book text/transcripts are untrusted data.

## Verification

```sh
uv run --project integrations/mcp pytest integrations/mcp/tests
```

The protocol test performs initialization, discovery, resource reading, a tool
call, and error handling over actual stdio. Live smoke tests should use read
tools; mock queue and filesystem mutations in tests rather than changing books.

## Interrupted GPU requests

The GPU worker records a fresh instance identity at startup. A restart reports an
error to any coordinator waiting for the previous worker’s in-flight GPU request,
rather than leaving it blocked until its request timeout. Completed replies are
preserved. GPU leases include that instance identity; startup reclaims only a
lease belonging to the worker instance it replaces, with an atomic ownership
check. Locks owned by other processes are retained.
