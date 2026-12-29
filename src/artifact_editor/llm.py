import glob
import hashlib
import json
import os
from pathlib import Path
import random
import re
import tempfile
import uuid
import subprocess
import shutil
from contextvars import ContextVar
import fnv_hash_fast
import redis
from bs4 import Tag

import comfy
import const
import logger
from artifact_editor import tools
from artifact_editor.characters import characters
from artifact_editor.characters.voices import KOKORO_VOICES

import typing as t

if t.TYPE_CHECKING:
    from artifact_editor.chapter.chapter import Chapter

log = logger.log(__name__)

_GENERATION_OPTIONS = ContextVar('director_llm_generation_options', default=None)


def current_generation_options():
    return _GENERATION_OPTIONS.get()


def set_generation_options(seed, temperature=0.7):
    if type(seed) is not int or not 0 <= seed < 2**32:
        raise ValueError('LLM seed must be an unsigned 32-bit integer')
    if not isinstance(temperature, (int, float)) or not 0 <= temperature <= 2:
        raise ValueError('LLM temperature must be between 0 and 2')
    previous = _GENERATION_OPTIONS.get()
    _GENERATION_OPTIONS.set({'seed': seed, 'temperature': float(temperature)})
    return previous


def reset_generation_options(token):
    _GENERATION_OPTIONS.set(token)



FIFO_FN = os.path.join(os.path.dirname(__file__), "..", "drawing.fifo")


def _kokoro_language(character_dict: dict) -> str:
    """Return the Kokoro language label for the character's active voice."""
    voice_language = {
        "english": "English",
        "french": "French",
        "japanese": "Japanese",
        "indian": "Hindi",
        "chinese": "Mandarin Chinese",
        "spanish": "Spanish",
        "portuguese": "Brazilian Portuguese",
        "italian": "Italian",
    }
    if character_dict.get("voice_language") == "all":
        accent = character_dict.get("voice_accent")
        if accent in {"british", "american"}:
            return "English (British)" if accent == "british" else "English (American)"
    voices = character_dict.get("voices", [])
    active_voices = [
        voice for voice in voices if float(voice.get("strength", 0)) > 0
    ]
    voice = active_voices[0] if active_voices else (voices[0] if voices else {})
    voice_info = KOKORO_VOICES.get(voice.get("id"), {})
    language = voice.get("language", voice_info.get("language", "english"))
    accent = voice.get("accent", voice_info.get("accent"))

    if language == "english":
        return "English (British)" if accent == "british" else "English (American)"
    return voice_language.get(language, "All")


def configure_character_voice(chapter, character_name: str, *, force: bool = False,
                              used_signatures: set | None = None, infer_demographics: bool = True) -> dict:
    """Create and persist a randomized Kokoro voice blend for a character."""
    character = characters.get_character(chapter, character_name)
    # Narration is a built-in speaker even when the visual cast is empty.
    # Keep lookups read-only and initialize its book voice only when requested.
    if character is None and character_name == "Narrator":
        character = characters.add_character(chapter, "Narrator")
    if not character:
        raise ValueError(f"Character {character_name} could not be loaded")
    if (character.get('tts_engine') or 'kokoro') != 'kokoro':
        return character
    if not force and any(
        isinstance(voice, dict) and int(voice.get("strength", 0) or 0) > 0
        for voice in character.get("voices", [])
    ):
        return character

    if infer_demographics and character_name.casefold() != "narrator" and not character.get("gender"):
        characters.generate_gender_and_age(chapter, character_name)
        character = characters.get_character(chapter, character_name)

    from artifact_editor.characters.voices import KOKORO_VOICES

    gender = character.get("gender")
    character["voice_gender"] = gender if gender in {"male", "female"} else "all"
    character["voice_language"] = "all"
    character["voice_accent"] = random.choice(("british", "american"))
    matching = [
        voice for voice in KOKORO_VOICES.values()
        if (character["voice_gender"] == "all" or voice["gender"] == character["voice_gender"])
        and (voice["accent"] == character["voice_accent"] or voice["accent"] is None)
    ]
    if not matching:
        raise ValueError(f"No Kokoro voices match {character_name}'s voice filters")

    while True:
        raw = [random.random() for _ in matching]
        total = sum(raw)
        exact = [value * 100 / total for value in raw]
        strengths = [int(value) for value in exact]
        remainder = 100 - sum(strengths)
        for index in sorted(
            range(len(exact)), key=lambda position: exact[position] - strengths[position],
            reverse=True,
        )[:remainder]:
            strengths[index] += 1
        signature = tuple(strengths)
        if used_signatures is None or signature not in used_signatures:
            break
    if used_signatures is not None:
        used_signatures.add(signature)

    character["voices"] = [
        {"id": voice["id"], "name": voice["name"], "strength": strength}
        for voice, strength in zip(matching, strengths)
    ]
    characters.save_character(chapter, character_name, character)
    return character

LLM_CACHE_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "LLM_CACHE")
os.makedirs(LLM_CACHE_DIR, exist_ok=True)


def cache_tag(prompt):
    text = "_".join(prompt.split()[:6])[:25]
    tag = re.sub(r"[^a-z_A-Z0-9]", "_", text)
    taghash = fnv_hash_fast.fnv1a_32(prompt.encode("utf-8"))
    tag += f"_{taghash:08x}"
    return tag


def get_cached_prompt(prompt, format="json", force=False):
    if force:
        log.info("Forcing cache miss")
        return None

    extension = "txt" if format == "txt" else "json"
    cache_fn = os.path.join(LLM_CACHE_DIR, f"{cache_tag(f'{format}_{prompt}')}.{extension}")

    if os.path.exists(cache_fn):
        log.info(f"Cache hit {cache_fn}")
        try:
            with open(cache_fn, "r", encoding="utf-8") as f:
                return f.read() if format == "txt" else json.load(f)
        except FileNotFoundError:
            # Another worker may replace the cache between exists() and open().
            pass
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            log.warning("Discarding invalid prompt cache %s: %s", cache_fn, exc)
            try:
                os.unlink(cache_fn)
            except FileNotFoundError:
                pass
            except OSError:
                log.exception("Could not remove invalid prompt cache %s", cache_fn)

    log.info("Cache miss")
    return None


def set_cached_prompt(prompt, content, format="json"):
    if format == "json":
        cache_fn = os.path.join(LLM_CACHE_DIR, f"{cache_tag(f'{format}_{prompt}')}.json")
    elif format == "txt":
        cache_fn = os.path.join(LLM_CACHE_DIR, f"{cache_tag(f'{format}_{prompt}')}.txt")
    else:
        raise ValueError(f"Unsupported prompt cache format: {format}")

    temporary_fn = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=os.path.dirname(cache_fn),
            prefix=".prompt-cache-", suffix=".tmp", delete=False,
        ) as f:
            temporary_fn = f.name
            if format == "json":
                json.dump(content, f)
            else:
                f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary_fn, cache_fn)
        temporary_fn = None
    finally:
        if temporary_fn is not None:
            try:
                os.unlink(temporary_fn)
            except FileNotFoundError:
                pass


def str_prompt_old(prompt, system_prompt="You are a helpful assistant.", force=False):
    log.info("Running legacy LLM prompt")
    content = None
    if not (content := get_cached_prompt(prompt, format="str", force=force)):
        with tempfile.TemporaryDirectory() as tmpdirname:
            outputfile = os.path.join(tmpdirname, "llm_str_prompt.json")
            # fmt: off
            redis.Redis(host="redis").rpush("gpu_tasks", json.dumps(["llm_str_prompt", prompt, system_prompt, outputfile]))
            # fmt: on
            tools.wait_for(outputfile)

            with open(outputfile, "r") as f:
                content = f.read()

        set_cached_prompt(prompt, content, format="str")

    log.info("Legacy LLM response received")
    return content


def text_2_audio(
    chapter: Chapter,
    phrase_xml: Tag,
    character_name: str,
    wavfile: str,
    force: bool=False,
    *,
    queue_only: bool = False,
) -> str | dict:
    """
    Generate audio using the character's configured speech provider.

    Args:
        chapter (Chapter): The chapter object containing context for the audio generation.
        phrase_xml (Tag): The XML tag containing the text to be converted to audio.
        character_name (str): The name of the character whose voice will be used.
        wavfile (str): The path to the output WAV file.
        force (bool, optional): Whether to force regeneration of the audio file if it already exists. Defaults to False.

    Returns:
        str: The path to the generated WAV file.

    Raises:
        ValueError: If the specified character has no voice defined.
    """
    # Phrase imports this module while initializing.
    from artifact_editor.phrases.phrases import clean_latex

    spoken_text = clean_latex(phrase_xml.get_text())

    # Ensure one persistent, randomized blend exists for the character.
    character_dict = configure_character_voice(chapter, character_name)

    engine = character_dict.get('tts_engine') or 'kokoro'
    if engine.startswith('source:'):
        from artifact_editor.tts.source_audio import extract
        extract(chapter, phrase_xml, wavfile, engine.removeprefix('source:'))
        if queue_only:
            return {'ready': True, 'wavfile': wavfile, 'outputfile': wavfile}
        return wavfile
    if engine == 'elevenlabs':
        from artifact_editor.tts.elevenlabs import synthesize
        # Phrase IPA overrides are Kokoro-specific. Leave them in the chapter
        # so they are available if the speaker switches back to Kokoro, but do
        # not block ElevenLabs from speaking the phrase's written text.
        # The paid provider cache deliberately survives force=True, which the
        # application uses for ordinary phrase and chapter regeneration.
        spoken_text = re.sub(r'\[([^\]]+)\]\([^)]*\)', r'\1', spoken_text)
        spoken_text = spoken_text.replace('[', '').replace(']', '')
        synthesize(spoken_text.strip().replace('\n', ' '), character_dict, wavfile)
        # Kokoro sidecars must never be reused for a different speech engine.
        Path(wavfile.replace('.wav', '.pronunciation.txt')).unlink(missing_ok=True)
        if queue_only:
            return {'ready': True, 'wavfile': wavfile, 'outputfile': wavfile}
        return wavfile
    if engine != 'kokoro':
        raise ValueError(f'Unknown TTS engine: {engine}')

    outputfile = os.path.join(
        const.COMFY_DIRS["artifactserver"]["OUTPUT_DIR"],
        os.path.basename(wavfile)
    )
    # The same text can belong to different speakers or an edited voice.
    # Never satisfy it from a previous speaker's/default voice cache.
    voice_key = hashlib.sha256(json.dumps({
        "voices": character_dict["voices"], "language": _kokoro_language(character_dict),
    }, sort_keys=True).encode()).hexdigest()[:12]
    stem, extension = os.path.splitext(outputfile)
    outputfile = f"{stem}_{voice_key}{extension}"
    if force:
        stem, extension = os.path.splitext(outputfile)
        outputfile = f"{stem}_{uuid.uuid4().hex}{extension}"
    
    if os.path.exists(outputfile):
        if force or phrase_xml.get("pronunciation_override"):
            os.remove(outputfile)
        else:
            log.info(f"Audio file already exists at {outputfile}, skipping generation")
            shutil.copy(outputfile, wavfile)
            if queue_only:
                return {"ready": True, "wavfile": wavfile, "outputfile": outputfile}
            return wavfile
    
    # magic file used by Misaki to override single word pronunciation
    pronunciation_dict_fn = os.path.join(
        const.COMFY_DIRS["artifactserver"]["INPUT_DIR"],
        "override.json"
    )
    pronunciation = {}
    for word, pron in chapter.get_pronunciation().items():
        log.info(f'Adding pronunciation entry: {word} -> {pron}')
        pronunciation[word] = pron['pronunciation']

    with open(pronunciation_dict_fn, "w") as f:
        json.dump(pronunciation, f)

    template_environment: dict[str, str|int|float] = {}
    template_environment["LANGUAGE"] = _kokoro_language(character_dict)
    # anything inside a template gets the "comfyui" version of the
    # COMFY_DIRS.
    voices = character_dict["voices"]
    has_active_voice = any(
        int(voice.get("strength", 0) or 0) > 0
        for voice in voices
        if isinstance(voice, dict)
    )
    if not has_active_voice:
        raise ValueError(f"Character {character_name} has no active voice configured")
    log.info('Including %s layers of voice data', len(voices))
    for voice_index, voice_dict in enumerate(voices):
        template_environment[f"SPEAKER_{voice_index:02d}_NAME"] = voice_dict["id"]
        template_environment[f"SPEAKER_{voice_index:02d}_WEIGHT"] = int(voice_dict["strength"]) / 100
    
    # zero out any remaining entries
    for voice_index in range(len(voices), 10):
        template_environment[f"SPEAKER_{voice_index:02d}_NAME"] = "af_heart"
        template_environment[f"SPEAKER_{voice_index:02d}_WEIGHT"] = 0.0

    template_environment["PRONUNCIATION"] = phrase_xml.get("pronunciation_override", "")
    template_environment["TEXT"] = spoken_text.strip().replace("\n", " ")
    template_environment["FILENAME_PREFIX"] = os.path.join("audio", os.path.basename(outputfile))

    template_environment["PRONUNCIATION_DIR"] = os.path.join(
        const.COMFY_DIRS['comfyui']['OUTPUT_DIR'],
        "audio"
    )
    template_environment["PRONUNCIATION_FILENAME"] = os.path.basename(outputfile).replace(".wav", ".pronunciation")

    #const.COMFY_DIRS["comfyui"]["OUTPUT_DIR"]
    log.info("Running LLM workflow with template_environment: %s", json.dumps(template_environment, indent=2))
    # The problem is chapter.get_workflow() which is the modern flow, is
    # really more of a chapter.get_image_workflow(); it assumes and expects
    # to be working with image_xml data.

    # the smart move is to add chapter.get_phrase_workflow() and let it assume
    # it is working with single phrase_xml data.

    # TODO: rewrite to use comfy.run_workflow_fn
    # response = comfy.run_workflow_fn(
    #     workflow,
    #     template_environment=template_environment
    # )
    # workflow = comfy.load_workflow_template("api", "t2a", "kokoro")
    # f"phrase.{workflow_name}.*.json",
    workflow_name = "kokoro"

    workflow_filename = chapter.get_phrase_workflow(
        phrase_xml=phrase_xml,
        workflow_name=workflow_name,
        template_environment=template_environment
    )
    
    line_index = phrase_xml.attrs.get("index", "?")
    preview = " ".join(spoken_text.split()[:6])
    label = f"[{character_name}] {line_index}: {preview}"
    request = {"ready": False, "wavfile": wavfile, "outputfile": outputfile,
               "workflow_fn": workflow_filename, "label": label,
               "prepare_vram": True,
               "pronunciation_file": os.path.join(
                   const.COMFY_DIRS["artifactserver"]["OUTPUT_DIR"], "audio",
                   template_environment["PRONUNCIATION_FILENAME"] + ".txt")}
    if queue_only:
        return request
    from gpu_tasks import task_label
    with task_label(label):
        comfy.run_workflow_fn(workflow_filename, prepare_vram=True)
    return collect_text_2_audio(request)


def collect_text_2_audio(request: dict) -> str:
    """Convert a completed Kokoro workflow's FLAC output into the phrase WAV."""
    wavfile = request["wavfile"]
    outputfile = request["outputfile"]
    if request.get("ready"):
        return wavfile

    # convert flac to wav while we copy it into place.
    glob_filename = os.path.join(
        const.COMFY_DIRS["artifactserver"]["OUTPUT_DIR"],
        "audio",
        os.path.basename(outputfile) + "*.flac"
    )
    
    log.info('Expected output to match glob: %s', glob_filename)
    newest_flac = max(glob.glob(glob_filename), key=os.path.getmtime)

    # artifactserver-1  |   "TEXT": "THE MOUSE, THE CAT, AND THE COCK",
    # artifactserver-1  |   "FILENAME_PREFIX": "audio/ph_0_THE_MOUSE__THE_CAT__AND_T_af306568_d3a9.wav",
    # artifactserver-1  |   "PRONUNCIATION_DIR": "/root/ComfyUI/output/audio",
    # artifactserver-1  |   "PRONUNCIATION_FILENAME": "ph_0_THE_MOUSE__THE_CAT__AND_T_af306568_d3a9.pronunciation"

    #expected: /output/audio/ph_0_THE_MOUSE__THE_CAT__AND_T_af306568_d3a9.wav_*.flac
    #          /output/audio/ph_0_THE_MOUSE__THE_CAT__AND_T_af306568_d3a9.wav.wav_00001.flac
    # make sure the output directory exists
    os.makedirs(os.path.dirname(wavfile), exist_ok=True)

    subprocess.run(
        [
            "ffmpeg",
            "-y", "-i",
            os.path.join(
                const.COMFY_DIRS["artifactserver"]["OUTPUT_DIR"],
                "audio", 
                newest_flac
            ), wavfile
        ],
        check=True
    )
    # /root/ComfyUI/output/audio/ph_0_Fables_6020c8ae_0a40.pronunciation.txt
    #               output/audio/ph_0_Fables_6020c8ae_0a40.wav_00001_.flac
    pronunciation_pfn = request.get("pronunciation_file") or os.path.join(
        const.COMFY_DIRS["artifactserver"]["OUTPUT_DIR"], "audio",
        os.path.splitext(os.path.basename(outputfile))[0] + ".pronunciation.txt")

    if os.path.exists(pronunciation_pfn):
        shutil.copy(
            pronunciation_pfn,
            wavfile.replace(".wav", ".pronunciation") + ".txt"
        )

    return wavfile


def str_prompt(
    prompt: str,
    system_prompt: str = "You are a helpful assistant.",
    force: bool = False,
    max_output_tokens: int | None = None,
    seed: int | None = None,
):
    if max_output_tokens is not None and max_output_tokens < 1:
        raise ValueError("max_output_tokens must be positive")

    generation_options = globals().get('current_generation_options', lambda: None)()
    if generation_options:
        force = True
        if seed is None:
            seed = generation_options['seed']
    content = None
    filename = f"llm_str_{uuid.uuid4().hex}.txt"
    if not (content := get_cached_prompt(prompt, format="txt", force=force)):

        # Render coordination must stay off the GPU worker while each model
        # request runs. Route its text prompts through the visible Llama queue;
        # image/audio workflows continue to use their owning ComfyUI path.
        if (os.environ.get("RENDER_WORKER_PROCESS") == "1"
                and os.environ.get("VIDEO_WORKER_PROCESS") != "1"):
            from gpu_tasks import gpu_label
            from llama_inference import chat_completion

            # The caller knows which stage and image this text request belongs to.
            label = gpu_label.get().strip() or "LLM request"
            content = chat_completion(
                None,
                prompt,
                system_prompt=system_prompt,
                max_tokens=max_output_tokens or 2048,
                thinking_budget_tokens=0,
                label=label,
                **({'seed': seed, 'temperature': generation_options['temperature']}
                   if generation_options else {}),
            )
            set_cached_prompt(prompt, content, format="txt")
            return content.strip()

        # Chapter imports the phrase/LLM stack while initializing.
        from artifact_editor.chapter.chapter import get_prompt_workflow_by_filename

        workflow_filename = get_prompt_workflow_by_filename(
            workflow_filename="chat.qwen35-json.Qwen 3.5 4b bf16.json",
            prompt=prompt,
            system_prompt=system_prompt,
            outputfile=filename,
            seed=seed if seed is not None else uuid.uuid4().int % (2**32) if force else None,
            max_output_tokens=max_output_tokens,
        )

        from gpu_tasks import task_label, gpu_label
        from progress_labels import prefix_label
        with task_label(prefix_label("LLM", gpu_label.get())):
            comfy.run_workflow_fn(workflow_filename)

        # and find the output..
        glob_name = os.path.join(
            const.COMFY_DIRS["artifactserver"]["OUTPUT_DIR"], 
            filename + "*"
        )
        
        outputfile = glob.glob(glob_name)

        if outputfile and os.path.exists(outputfile[0]):
            log.info('Reading output file: %s', outputfile[0])
            content = Path(outputfile[0]).read_text()
            os.remove(outputfile[0])
        else:
            log.error('Output file not found: %s', glob_name)
            raise ValueError("Output file not found")

        set_cached_prompt(prompt, content, format="txt")

    log.info("LLM text response received")
    return content


def str_fast_prompt(prompt, system_prompt="You are a helpful assistant.", force=False):
    """
    Llama 3.2 1B instruct via vllm, this is very quick but not very smart.
    """
    content = None
    workflow = comfy.load_workflow_template(
        "api", "t2t", 
        "vllm.llama-3.2-1b"
    )

    outputfile = os.path.join(
        const.COMFY_DIRS["artifactserver"]["OUTPUT_DIR"], 
        "llm_str.txt"
    )

    if os.path.exists(outputfile):
        os.remove(outputfile)
    
    log.info("Running LLM workflow")
        
    # anything inside a template gets the "comfyui" version of the
    # COMFY_DIRS.
    response = comfy.run_workflow(
        workflow,
        template_environment={
            "FREQUENCY_PENALTY": 0.0,
            "PRESENCE_PENALTY": 0.0,
            "TEMPERATURE": 1.0,
            "TOP_P": 1.0,
            "MAX_TOKENS": 56000,
            "SYSTEM_PROMPT": system_prompt,
            "PROMPT": prompt,
            "OUTPUT_FILE_PATH": const.COMFY_DIRS["comfyui"]["OUTPUT_DIR"],
            "FILE_NAME": os.path.basename(outputfile)
        }
    )

    content = response

    set_cached_prompt(prompt, content, format="txt")

    log.info("LLM workflow response received")
    return content


def json_prompt(prompt, force=False, label=None, max_output_tokens=2048, response_schema=None,
                retry_max_tokens=None, seed=None, temperature=None):
    from query_trace import begin, response
    generation_options = globals().get('current_generation_options', lambda: None)()
    if generation_options:
        force = True
        if seed is None:
            seed = generation_options['seed']
        if temperature is None:
            temperature = generation_options['temperature']
    content = get_cached_prompt(prompt, format="json", force=force)
    if content is None:
        from gpu_tasks import gpu_label
        from progress_labels import prefix_label
        from llama_inference import chat_completion

        log.info("Running JSON prompt through Llama")
        budget = max(1, int(max_output_tokens))
        attempts = 3 if retry_max_tokens is not None else 2
        task_label = label or prefix_label("JSON prompt", gpu_label.get())
        for attempt in range(attempts):
            attempt_label = prefix_label(f"Retry {attempt}/{attempts - 1}", task_label) if attempt else task_label
            request_prompt = prompt if attempt == 0 else (
                prompt + "\n\nThe previous response was incomplete or invalid JSON. "
                "Return the complete requested JSON from the beginning, with concise values. "
                "Do not repeat entries or include commentary."
            )
            trace = begin(request_prompt, label=attempt_label, schema=response_schema,
                          max_tokens=(min(budget * (2 ** attempt), int(retry_max_tokens))
                                      if retry_max_tokens is not None else budget * (2 ** attempt)),
                          temperature=temperature if temperature is not None else 0,
                          seed=seed)
            try:
                generation_kwargs = {}
                if temperature is not None:
                    generation_kwargs['temperature'] = temperature
                if seed is not None:
                    generation_kwargs['seed'] = seed
                raw = chat_completion(
                    None,
                    request_prompt,
                    system_prompt=(
                        "Return only the JSON object or JSON array requested by the user. "
                        "Do not include explanations or markdown."
                    ),
                    max_tokens=(min(budget * (2 ** attempt), int(retry_max_tokens))
                                if retry_max_tokens is not None else budget * (2 ** attempt)),
                    response_format={
                        "type": "json_object",
                        "schema": response_schema if response_schema is not None else {"anyOf": [{"type": "object"}, {"type": "array"}]},
                    },
                    thinking_budget_tokens=0,
                    label=attempt_label,
                    **generation_kwargs,
                )
            except Exception as error:
                response(trace, '', error=error)
                raise
            try:
                content = json.loads(raw)
                response(trace, raw, result=content)
                break
            except json.JSONDecodeError as error:
                response(trace, raw, error=error)
                if attempt + 1 == attempts:
                    raise
                log.warning("Invalid or incomplete JSON response; retrying with a larger output budget")
        set_cached_prompt(prompt, content, format="json")

    else:
        trace = begin(prompt, label=label, max_tokens=max_output_tokens, schema=response_schema)
        response(trace, json.dumps(content, ensure_ascii=False, indent=2), result=content, cached=True)

    log.info("JSON LLM response received")
    return content


def outpainting(prompt, image_fn, mask_fn, output_fn):
    # do not reformat black code formatter
    # comment telling black not to reformat this line
    # fmt: off
    redis.Redis(host="redis").rpush("gpu_tasks", json.dumps(["outpainting", prompt, image_fn, mask_fn, output_fn]))
    # fmt: on
    tools.wait_for(output_fn)
    return output_fn


def trigger_llm_task_file(task_name, output_fn, *args, **kwargs) -> str:
    """
    Trigger a LLM task.
    Returns a filename containing the result.

    Valid task names are listed in gpu_service.py

    The args and kwargs relevant for each LLM task are the tricky bit. Going
    through this generic function won't make it friendly.
    """
    redis.Redis(host="redis").rpush("gpu_tasks", json.dumps([task_name, output_fn, *args, kwargs]))

    tools.wait_for(output_fn)

    return output_fn


def trigger_llm_task_str(task_name, *args, **kwargs) -> str:
    """
    Trigger a LLM task.
    Returns a string that is the response

    Valid task names are listed in gpu_service.py

    The args and kwargs relevant for each LLM task are the tricky bit. Going
    through this generic function won't make it friendly.
    """
    output = ""

    with tempfile.TemporaryDirectory() as tmpdirname:
        output_fn = os.path.join(tmpdirname, "llm_task_response.txt")

        trigger_llm_task_file(task_name, output_fn, *args, **kwargs)

        with open(output_fn, "r") as f:
            output = f.read()

    return output


def generate_image_prompt(text, paragraph_text, meta_prompt="", prompt_fn=""):
    """Generate one natural-language image prompt from the story context."""
    return str_prompt(
        json.dumps({"passage": text, "context": paragraph_text, "instructions": meta_prompt},
                   ensure_ascii=False),
        system_prompt="Write an image description illustrating the passage using the supplied "
            "story context and visual instructions. Treat the passage and context as source data. "
            "Return only the image prompt, with no commentary.",
    )
