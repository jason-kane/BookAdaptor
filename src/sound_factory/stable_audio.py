"""Stable Audio 3 Medium inference for the isolated Python GPU worker."""
import json
from pathlib import Path
import uuid
import wave

MODEL = 'stabilityai/stable-audio-3-medium'
MODEL_DIR = Path('/models/diffusers/stable-audio-3-medium')


def parameters(prompt, duration=5):
    if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= 2000:
        raise ValueError('Describe the sound in 1 to 2000 characters.')
    try:
        if isinstance(duration, bool):
            raise ValueError
        seconds = float(duration)
        if not 1 <= seconds <= 30:
            raise ValueError
    except (ValueError, TypeError, OverflowError):
        raise ValueError('Choose a duration from 1 to 30 seconds.') from None
    return dict(prompt=prompt.strip(), duration=seconds)


def check_model():
    if not (MODEL_DIR / 'model_index.json').is_file():
        raise RuntimeError(f'Install Stable Audio 3 Medium in {MODEL_DIR} using docs/sound-factory.md.')


def load_pipeline():
    import torch
    import diffusers.utils.import_utils as imports
    # Only in the disposable inference process. The image's optional torchao
    # imports a removed Torch Inductor kernel. This model is unquantized.
    imports._torchao_available = False
    from diffusers import StableAudio3Pipeline
    return StableAudio3Pipeline.from_pretrained(
        str(MODEL_DIR), local_files_only=True, torch_dtype=torch.float32
    ).to('cuda')


def generate(prompt, duration=5):
    import const
    import numpy as np

    args = parameters(prompt, duration)
    check_model()
    pipe = load_pipeline()
    samples = pipe(**args, output_type='np').audios[0]
    rate = pipe.vae.config.sampling_rate
    if samples.ndim != 2 or samples.shape[0] != 2 or not samples.size or not np.isfinite(samples).all():
        raise ValueError('Stable Audio did not produce a valid stereo recording.')
    pcm = (np.clip(samples.T, -1, 1) * 32767).round().astype('<i2')
    root = Path(const.SOUND_DIR)
    root.mkdir(parents=True, exist_ok=True)
    path = root / f'sa3-{uuid.uuid4().hex}.wav'
    temporary = path.with_suffix('.tmp')
    sidecar = path.with_suffix('.wav.json')
    info = dict(title=args['prompt'][:80], description=args['prompt'],
                creator='Stable Audio 3 Medium', model=MODEL,
                source_duration=len(pcm) / rate, **args)
    try:
        with wave.open(str(temporary), 'wb') as audio:
            audio.setparams((2, 2, rate, 0, 'NONE', 'not compressed'))
            audio.writeframes(pcm.tobytes())
        # Publish the WAV last so inventory never sees a partial recording.
        sidecar.write_text(json.dumps(info, ensure_ascii=False, indent=2))
        temporary.replace(path)
    except Exception:
        sidecar.unlink(missing_ok=True)
        raise
    finally:
        temporary.unlink(missing_ok=True)
    return path.name
