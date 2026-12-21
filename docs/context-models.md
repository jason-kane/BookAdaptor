# Context model alternatives

Director and other text-only Llama jobs use `llama_context`. Model selection
reuses its durable GPU queue, handoff lock, and exact chat-template token count.
The default remains Qwen3.5-9B Q5_K_M, with a 196,608-token window. Vision uses
its own Qwen server and is unaffected by context model selection.

## Qwen4 35B A3B trial

Download both [Unsloth UD-Q4_K_M shards](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF/tree/main/UD-Q4_K_M)
into the same directory. Point the server at shard 1. It discovers shard 2 by
filename. The text provider uses the built-in MTP head and needs no projector.
Use an absolute host directory on fast local storage so Home can launch the
same configuration. Check the filesystem with `df -hT` and the device with
`lsblk -o NAME,ROTA,MOUNTPOINTS`. The cache directory can be on a different
drive from the project. A cold start reads about 35 GB across these two
shards, so prefer NVMe when switching between ComfyUI and Llama Context.

```dotenv
LLAMA_CONTEXT_MODEL_DIR=/absolute/path/on/nvme/qwen4
LLAMA_CONTEXT_MODEL_PATH=/models/Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf
LLAMA_CONTEXT_MODEL_NAME=Qwen4-35B-A3B
LLAMA_CONTEXT_SIZE=262144
LLAMA_CONTEXT_ARGS=--override-tensor .ffn_.*_exps.=CPU,per_layer_token_embd.weight=CPU --spec-type draft-mtp --load-mode none --lazy-mode off --threads 22
LLAMA_CONTEXT_IMAGE=ghcr.io/ggml-org/llama.cpp@sha256:70e728349485052fab2736f1b0c168834557e599a118f7b549d4ad5427d8c3a1
```

Build 11913 rejected the Qwen4 pre-tokenizer. The pinned CUDA image runs
build 13186, where `--load-mode none --lazy-mode off` keeps weights resident
without mmap. The tensor overrides place the experts and the large per-layer
embedding table in host RAM. Adjust the thread count to the host (22 here).
The 262,144 tokens include the chat template and generated output. Director
tries a full review first, reserving 16,384 tokens for retry output and 256
for overhead. On the RTX 3060, a synthetic 253,041-token prompt retrieved
three values in order in 470 seconds without truncation. This tests retrieval,
not the quality of a full chapter review.

If only the storage location changes, verify both copies, update
`LLAMA_CONTEXT_MODEL_DIR` in `.env`, and recreate Home and Llama Context when
idle. Home passes the directory to Compose on every automatic GPU switch.
Use `docker compose up -d --no-deps home` followed by
`docker compose --profile llama up --no-start --no-deps llama_context`
if another provider owns the GPU. This leaves Llama Context stopped until
the next handoff. Compare the timestamps for `loading model` and `model loaded`
in `docker compose logs --timestamps llama_context`.

Apply the recreation command below after changing models. To return to Gemma,
remove `LLAMA_CONTEXT_MODEL_DIR`, `LLAMA_CONTEXT_ARGS` and `LLAMA_CONTEXT_IMAGE`
and restore the three Gemma settings below.

## Gemma 4 12B trial

Use Google's instruction-tuned QAT Q4_0 GGUF:
<https://huggingface.co/google/gemma-4-12B-it-qat-q4_0-gguf>.
The tested download is revision `29d097773436b69ff9feafd636ab4cf873786537`,
file `gemma-4-12b-it-qat-q4_0.gguf`, SHA256
`93567e57a8fe10b23569b9d9ec38cd005deedf71e29477c421a4b83f418a538b`.
Place it in `comfy/ComfyUI/models/text_encoders/`. Text-only serving does not
need the separate multimodal projector.

Set these three values together in the Compose environment (see `.env.example`):

```dotenv
LLAMA_CONTEXT_MODEL_PATH=/models/gemma-4-12b-it-qat-q4_0.gguf
LLAMA_CONTEXT_MODEL_NAME=Gemma-4-12B-QAT-Q4_0
LLAMA_CONTEXT_SIZE=65536
```

Wait until chapter/GPU work is idle before switching. Apply the same environment
to every Compose invocation; recreate the server and its clients:

```sh
docker compose up -d --no-deps llama_context artifactserver render_worker video_worker home
```

The model name must match the server alias. The clients receive
`LLAMA_CONTEXT_MODEL_NAME` through Compose; vision retains `Qwen3.5-9B`.
The embedded model chat template is used. Zero-thinking requests and Director
token measurement both disable thinking through the same request options.
Tokenization includes model-specific special tokens, including Gemma's BOS.
Home receives the same context settings so automatic GPU handoffs retain the
selection.
Use a llama.cpp build that supports Gemma 4 and verify `/health`, `/v1/models`,
`/props`, `/apply-template`, `/tokenize`, and a schema-constrained JSON reply.

Start with one slot, Flash Attention, Q8 K/V, and 64K context. Measure actual
VRAM and exact input tokens before expanding. Director reserves output and
retry/template overhead, so the context limit is not all available for input.
QAT weight precision and KV cache precision are independent settings.

Remove the three overrides and recreate the same services to restore Qwen.
A restart alone does not apply changed Compose environment/arguments.

## Detached comparison

`scripts/benchmark_context_model.py` reads saved inputs and saves JSON results;
it never applies patches or writes to books. It requires `httpx`,
`beautifulsoup4`, and `jsonschema`. The saved inputs under
`work/director-context-20261125/inputs.json` are local benchmark data, not a
checked-in fixture. Stop idle GPU/render workers during direct-server trials
so application requests cannot overlap a temporary model/alias switch.

```sh
.venv/bin/python scripts/benchmark_context_model.py \
  --url http://CONTEXT_CONTAINER_IP:8080 \
  --model Gemma-4-12B-QAT-Q4_0 \
  --output work/gemma-context-20261127/gemma.json
```

Compare the same four-shot and 46-shot prompts at 64K, followed by retrieval
of three codes from approximately 48K tokens of document input. Each model uses
its own template/tokenizer. Temperature 0, seed 42, thinking disabled, and
schema-constrained JSON are held constant for this comparison; this does not
claim to tune each model's preferred sampling configuration.

Results include exact tokens, schema validity, output termination, timings,
peak total GPU memory, source-quote matches, and valid target counts. Quote and
target checks are mechanical evidence; assess usefulness and invented claims
by reading the saved responses. Long reviews can hit the 4,096-token benchmark
output cap; classify those as truncated rather than invalid model capability.
Restore the normal Compose configuration in a `finally` block after trials,
including on failure, then verify worker readiness and the active model.

## November 27, 2026 trial

On the RTX 3060 12 GB, both candidates loaded at 64K with Q8 K/V and passed
schema-constrained JSON, four-shot and 46-shot reviews, and all three retrieval
codes from approximately 48K input tokens.

| 46-shot review | Qwen3.5-9B Q5_K_M | Gemma 4 12B QAT Q4_0 |
| --- | ---: | ---: |
| Actual input tokens | 43,400 | 44,318 |
| Time | 125.7 s | 67.2 s |
| Output tokens | 3,357 | 510 |
| Findings | 8 | 2 |
| Quotes passing source check | 8/8 | 2/2 |
| Peak total GPU memory across tests | 8,367 MiB | 8,657 MiB |

Both full reviews ended normally and passed JSON schema validation. Gemma's
shorter answer explains much of the elapsed-time difference: its prompt
processing and generation throughput were slower. Finding fewer issues is not
evidence of higher accuracy. Keep Gemma as a trial alternative pending review
of missed findings and proposed changes. Qwen was restored after the detached comparison; see the current local selection below.

Gemma exposed a one-token BOS omission in the prior token counter. This was
fixed by enabling tokenizer special tokens. The original benchmark JSON keeps
its measured pre-fix counts; use `usage.prompt_tokens` for actual inputs.

Local evidence: `work/gemma-context-20261127/{qwen,gemma,summary}.json`,
JSONL progress logs, and server logs. The running clients were recreated after
the code/configuration changes. A token-count task and tiny structured JSON
completion both passed through the durable GPU queue after restoration.

## Current local selection

On November 27, 2026, the user requested Gemma for Director tasks until further
notice. The local `.env` now selects `Gemma-4-12B-QAT-Q4_0` at 65,536 tokens.
Keep this selection across restarts and GPU handoffs until the user changes it.
Director shares `llama_context` with other text-only tasks, so those tasks also
use Gemma. Vision continues to use its separate Qwen service.

A live Casey at the Bat Chapter 1 retry with Gemma completed its execution but
failed the same Image 63 plot-coverage check after 519.061 seconds. It first
corrected the swing to a miss, reversed it to a hit in later full-plan passes,
and finally produced an inconsistent repair with miss animation but contact
language in the still/character fields. Some full-plan edits were committed
before the final coverage failure; the final coverage draft was not committed.
No media was generated. Evidence is under `work/gemma-casey-20261127/`.

## Director query sandbox

Open **Query sandbox** from the chapter's Director review. Each new Director
run captures complete system/user instructions, request settings (including the
response schema), and the full response for each attempt. JSON retries are
separate records. Cached replies are explicitly labeled because their original
wire formatting is unavailable. Older reports have no complete request history.

Cards have thick green borders when query checks pass and red borders for
request, parsing, evidence-validation, or manual-change failures. Errors from a
blocked Director run are attached to the final query. Passing a query is not
approval of the whole visual plan. The original response remains unchanged when
Director annotates or normalizes its parsed findings.

**Re-run query** creates a separate queued attempt; expand **Edit query before
rerunning** to change the user prompt. The rerun uses the current context model,
the saved system instruction/output limits/schema, and the original chapter
snapshot for the available Director checks. It never applies patches or rebuilds
media. A new query form supports independent experiments. Queries and responses
are stored per chapter/language under `query-sandbox/`; query IDs are validated
UUIDs and cannot select files from another chapter.
