"""Translate legacy voice records at the database boundary."""
from decimal import Decimal
import math

from .models import CharacterKokoroConfig, CharacterKokoroVoice, CharacterElevenLabsConfig, ElevenLabsVoice

VOICE_KEYS = {'voice_gender', 'voice_language', 'voice_accent', 'voices', 'kokoro_voice',
              'elevenlabs_voice_id', 'elevenlabs_model_id', 'elevenlabs_stability',
              'elevenlabs_similarity_boost', 'tts_engine'}


def read_voice(character):
    result = {'tts_engine': character.tts_engine or 'kokoro'}
    if character.kokoro_config is not None:
        config = character.kokoro_config
        result.update(voice_gender=config.gender, voice_language=config.language,
                      voice_accent=config.accent,
                      voices=[{'id': voice.voice_id, 'strength': float(voice.weight)}
                              for voice in config.voices])
    if character.elevenlabs_config is not None:
        config = character.elevenlabs_config
        result.update(elevenlabs_voice_id=config.voice_id or '', elevenlabs_model_id=config.model_id,
                      elevenlabs_stability=float(config.stability),
                      elevenlabs_similarity_boost=float(config.similarity_boost))
    return result


def write_voice(character, record, session, *, importing=False):
    engine = record.get('tts_engine', character.tts_engine) or 'kokoro'
    if engine not in {'kokoro', 'elevenlabs'} and not (engine.startswith('source:') and engine[7:].strip()):
        raise ValueError('Unknown TTS engine.')
    character.tts_engine = engine
    if any(key in record for key in ('voice_gender', 'voice_language', 'voice_accent', 'voices', 'kokoro_voice')):
        config = character.kokoro_config or CharacterKokoroConfig(voices=[])
        config.gender = record.get('voice_gender', config.gender) or 'all'
        config.language = record.get('voice_language', config.language) or 'all'
        config.accent = record.get('voice_accent', config.accent) or 'all'
        if 'voices' in record or 'kokoro_voice' in record:
            voices = record.get('voices', [])
            if not voices and record.get('kokoro_voice'):
                voices = [{'id': record['kokoro_voice'], 'strength': 100}]
            rows, seen = [], set()
            for position, voice in enumerate(voices):
                name = str(voice['id']).strip()
                weight = float(voice['strength'])
                if not name or name in seen or not math.isfinite(weight) or weight < 0:
                    raise ValueError('Kokoro voices must have unique IDs and finite nonnegative weights.')
                seen.add(name)
                rows.append(CharacterKokoroVoice(position=position, voice_id=name, weight=Decimal(str(weight))))
            if config.character_id is not None:
                config.voices.clear()
                session.flush()
            config.voices = rows
        character.kokoro_config = config
    if any(key.startswith('elevenlabs_') for key in record):
        voice_id = record.get('elevenlabs_voice_id') or None
        if voice_id:
            voice = session.get(ElevenLabsVoice, voice_id)
            if voice is None:
                if not importing:
                    raise ValueError('Choose a voice from the ElevenLabs voice catalog.')
                session.add(ElevenLabsVoice(voice_id=voice_id, name=voice_id, enabled=True))
            elif not voice.enabled and not importing:
                raise ValueError('This ElevenLabs voice is not enabled.')
        config = character.elevenlabs_config or CharacterElevenLabsConfig()
        config.voice_id = voice_id
        config.model_id = record.get('elevenlabs_model_id') or 'eleven_v4'
        for field, default in (('stability', .5), ('similarity_boost', .75)):
            value = float(record.get('elevenlabs_' + field, default))
            if not math.isfinite(value) or not 0 <= value <= 1:
                raise ValueError('ElevenLabs settings must be between zero and one.')
            setattr(config, field, Decimal(str(value)))
        character.elevenlabs_config = config
    character.attributes = {key: value for key, value in (character.attributes or {}).items() if key not in VOICE_KEYS}
