"""ElevenLabs speech with a persistent, process-safe cache of paid results."""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import tempfile
import wave

from filelock import FileLock
from elevenlabs import ElevenLabs, VoiceSettings
import httpx


DEFAULT_MODEL = 'eleven_v4'
SAMPLE_RATE = 24000


def configuration(character):
    """Resolve and validate only settings that influence generated audio."""
    voice = str(character.get('elevenlabs_voice_id') or '').strip()
    model = str(character.get('elevenlabs_model_id') or os.environ.get('ELEVENLABS_MODEL_ID') or DEFAULT_MODEL).strip()
    if voice and not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', voice):
        raise ValueError('Invalid ElevenLabs voice ID.')
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', model):
        raise ValueError('Invalid ElevenLabs model ID.')
    settings = {}
    for key, default in [('stability', 0.5), ('similarity_boost', 0.75)]:
        try:
            value = float(character.get(f'elevenlabs_{key}', default))
        except (TypeError, ValueError):
            raise ValueError(f'ElevenLabs {key} must be between 0 and 1.') from None
        if not math.isfinite(value) or not 0 <= value <= 1:
            raise ValueError(f'ElevenLabs {key} must be between 0 and 1.')
        settings[key] = value
    if model != 'eleven_v4':
        settings.update(style=0.0, use_speaker_boost=True, speed=1.0)
    return voice, model, settings


def _valid_wav(path):
    try:
        with wave.open(str(path), 'rb') as audio:
            return (audio.getnchannels() == 1 and audio.getsampwidth() == 2
                    and audio.getframerate() == SAMPLE_RATE and audio.getnframes() > 0
                    and len(audio.readframes(audio.getnframes())) == audio.getnframes() * 2)
    except (OSError, EOFError, wave.Error):
        return False


def synthesize(text, character, wavfile, *, cache_dir=None):
    """Reuse identical speech even for application-level forced regenerations.

    No automatic retries: a lost response may already have been billed. Publish
    only complete WAVs, and serialize identical requests across all app workers.
    """
    voice, model, settings = configuration(character)
    if not voice:
        raise ValueError('Choose an ElevenLabs voice ID before generating speech.')
    text = text.strip()
    if not text:
        raise ValueError('ElevenLabs speech text is empty.')
    payload = dict(text=text, model_id=model, voice_settings=settings)
    identity = dict(provider='elevenlabs', version=1, voice_id=voice,
                    output_format='pcm_24000', payload=payload)
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False,
                                       separators=(',', ':')).encode()).hexdigest()
    if cache_dir is None:
        from const import COMFY_DIRS
        cache_dir = os.environ.get('ELEVENLABS_CACHE_DIR') or os.path.join(
            COMFY_DIRS['artifactserver']['OUTPUT_DIR'], 'tts-cache', 'elevenlabs')
    cache = Path(cache_dir)
    cache.mkdir(parents=True, exist_ok=True)
    cached = cache / f'{digest}.wav'
    with FileLock(str(cache / f'{digest}.lock'), timeout=180):
        if not _valid_wav(cached):
            if not os.environ.get('ELEVENLABS_API_KEY', '').strip():
                raise ValueError('Set ELEVENLABS_API_KEY on the server before generating speech.')
            try:
                voice_settings = VoiceSettings(
                    stability=settings['stability'],
                    similarity_boost=settings['similarity_boost'],
                )
                transport = httpx.HTTPTransport(retries=0)
                with httpx.Client(
                    timeout=httpx.Timeout(120.0, connect=10.0),
                    transport=transport,
                ) as http_client:
                    client = ElevenLabs(timeout=120.0, httpx_client=http_client)
                    audio_chunks = client.text_to_speech.convert(
                        text=text,
                        voice_id=voice,
                        model_id=model,
                        output_format='pcm_24000',
                        voice_settings=voice_settings,
                    )
                    pcm = b''.join(audio_chunks)
            except Exception:
                raise RuntimeError('ElevenLabs request failed or timed out; it was not retried.') from None
            if not pcm or len(pcm) % 2:
                raise RuntimeError('ElevenLabs returned invalid PCM audio; no result was cached.')
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(dir=cache, suffix='.wav', delete=False) as handle:
                    temporary = Path(handle.name)
                    with wave.open(handle, 'wb') as audio:
                        audio.setnchannels(1)
                        audio.setsampwidth(2)
                        audio.setframerate(SAMPLE_RATE)
                        audio.writeframes(pcm)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, cached)
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
        destination = Path(wavfile)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.resolve() != cached.resolve():
            shutil.copyfile(cached, destination)
    return str(wavfile)


def list_voices():
    """Return the preselected database voice catalog."""
    from sqlalchemy import select
    from artifact_editor.db.models import ElevenLabsVoice
    from artifact_editor.db.session import session_scope
    with session_scope() as session:
        return [{'voice_id': voice.voice_id, 'name': voice.name, 'category': 'Selected'}
                for voice in session.scalars(select(ElevenLabsVoice).where(
                    ElevenLabsVoice.enabled.is_(True)).order_by(ElevenLabsVoice.name)).all()]


def account_voices():
    """Return account voices without exposing credentials or provider errors."""
    if not os.environ.get('ELEVENLABS_API_KEY', '').strip():
        raise ValueError('Set ELEVENLABS_API_KEY on the server to load voices.')
    try:
        with httpx.Client(
            timeout=httpx.Timeout(30.0, connect=10.0),
            transport=httpx.HTTPTransport(retries=0),
        ) as http_client:
            response = ElevenLabs(timeout=30.0, httpx_client=http_client).voices.get_all()
    except Exception:
        raise RuntimeError('Could not load ElevenLabs voices; check the API key and account access.') from None
    results = []
    for voice in getattr(response, 'voices', []) or []:
        voice_id = str(getattr(voice, 'voice_id', '') or '')
        name = str(getattr(voice, 'name', '') or '')
        category = str(getattr(voice, 'category', '') or '')
        if voice_id and name:
            results.append({'voice_id': voice_id, 'name': name, 'category': category})
    return results
