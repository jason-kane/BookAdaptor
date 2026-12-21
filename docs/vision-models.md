# Vision model (the `llama` service)

The `llama` Compose service (container `llama-vision`) is the llama.cpp server
that answers every image request: LoRA dataset captions, image tags, and other
vision prompts sent through `llama_inference` with an `image_path`. It runs
Qwen3.5-9B with its vision projector unless `.env` says otherwise; this
install's `.env` selects Qwen4-35B-A3B (the example below) as of 2026-12-20.

## Swapping the model

Set these in `.env.local` (all optional; the defaults are Qwen3.5-9B):

| Variable | Default | Meaning |
|---|---|---|
| `LLAMA_VISION_MODEL_DIR` | `./comfy/ComfyUI/models/text_encoders` | Host folder mounted at `/models` |
| `LLAMA_VISION_MODEL_PATH` | `/models/Qwen_Qwen3.5-9B-Q5_K_M.gguf` | Language model GGUF (first shard if split) |
| `LLAMA_VISION_MMPROJ_PATH` | `/models/mmproj-Qwen3.5-9B-f16.gguf` | Vision projector GGUF for that model |
| `LLAMA_VISION_MODEL_NAME` | `Qwen3.5-9B` | Server alias; also recorded as a caption's `caption_source` |
| `LLAMA_VISION_CONTEXT_SIZE` | `16384` | `--ctx-size` |
| `LLAMA_VISION_ARGS` | empty | Extra llama-server flags |
| `LLAMA_VISION_IMAGE` | `ghcr.io/ggml-org/llama.cpp:server-cuda` | llama.cpp server image |

Home, the web app and the workers read `LLAMA_VISION_MODEL_NAME` too, so
recreate them with the `llama` service after a change:

```sh
docker compose --profile llama up -d --force-recreate llama
docker compose up -d --force-recreate home artifactserver websocket render_worker video_worker cpu_worker
```

A projector only works with its own model family: always change the model and
the mmproj together.

### Example: Qwen4-35B-A3B

Qwen4-35B-A3B is a mixture-of-experts model (about 3B active parameters) from
`unsloth/Qwen4-35B-A3B-GGUF`. Its projector type is `qwen3vl_merger`. The
Oct 27 `server-cuda` image (build 11913) cannot load it ("unknown pre-tokenizer
type: 'qwen4'"); build 13537 can, and is tagged locally as
`llama.cpp:server-cuda-qwen4` so the default image is unchanged. It does not
fit a 12 GB GPU, so keep the expert weights in system RAM with `--n-cpu-moe`
(about 5.4 GB of VRAM, about 5 s per caption on the RTX 3060):

```sh
LLAMA_VISION_IMAGE=llama.cpp:server-cuda-qwen4
LLAMA_VISION_MODEL_DIR=./active/.model-cache/qwen4
LLAMA_VISION_MODEL_PATH=/models/Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf
LLAMA_VISION_MMPROJ_PATH=/models/mmproj-F16.gguf
LLAMA_VISION_MODEL_NAME=Qwen4-35B-A3B
LLAMA_VISION_ARGS=--n-cpu-moe 99
```

## Comparing models without changing a dataset

`scripts/compare_vision_captions.py` captions a LoRA draft's images with any
llama.cpp server using the app's own caption prompt, writes the results to a
separate JSON file, and builds a side-by-side HTML page against the captions
saved in the draft. It only reads the draft. Output goes under the ignored
`caption-comparisons/` folder by convention.
