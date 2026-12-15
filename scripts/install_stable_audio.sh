#!/usr/bin/env bash
# Run from the repository root with video_worker running.
set -euo pipefail
: "${HF_TOKEN:?Export a Hugging Face read token with access to Stable Audio 3 Medium}"
converter=$(mktemp)
trap 'rm -f "$converter"' EXIT
revision=de988b7ee77c393a63865d265d19e267ef9c7bf5
curl -fsSL "https://raw.githubusercontent.com/huggingface/diffusers/$revision/scripts/convert_stable_audio_3_to_diffusers.py" -o "$converter"
echo "ee782fa2dfacc637251d00add7cee93f6c3aafcbed6abf111ff209947d98267f  $converter" | sha256sum -c -
docker compose exec -T -e HF_TOKEN video_worker python -c '
import runpy, sys, tempfile
from pathlib import Path
from huggingface_hub import snapshot_download
from sound_factory.stable_audio import MODEL, MODEL_DIR
import diffusers.utils.import_utils as imports
imports._torchao_available = False
if MODEL_DIR.exists():
    sys.exit(f"{MODEL_DIR} already exists")
MODEL_DIR.parent.mkdir(parents=True, exist_ok=True)
with tempfile.TemporaryDirectory(dir=MODEL_DIR.parent) as stage, tempfile.TemporaryDirectory() as cache:
    repo = Path(snapshot_download(MODEL, cache_dir=cache, allow_patterns=["model.safetensors", "model_config.json", "t5gemma-b-b-ul2/*"]))
    sys.argv = ["convert_stable_audio_3_to_diffusers.py",
                "--checkpoint_path", str(repo / "model.safetensors"),
                "--model_config_path", str(repo / "model_config.json"),
                "--text_encoder_repo", str(repo / "t5gemma-b-b-ul2"),
                "--output_dir", stage, "--dtype", "float32"]
    with tempfile.NamedTemporaryFile(suffix=".py") as script:
        script.write(sys.stdin.buffer.read())
        script.flush()
        runpy.run_path(script.name, run_name="__main__")
    from diffusers import StableAudio3Pipeline
    pipeline = StableAudio3Pipeline.from_pretrained(stage, local_files_only=True)
    if not pipeline.scheduler.config.stochastic_sampling:
        sys.exit("Expected the distilled Medium scheduler")
    Path(stage).rename(MODEL_DIR)
' < "$converter"
