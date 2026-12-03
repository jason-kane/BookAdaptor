from artifact_editor.websocket_url import websocket_url
import json
import os
from typing import Any

import logger
import const
from artifact_editor.tools import (
    generic_button,
)
from flask import url_for, render_template
import audio_effects
from .voices import KOKORO_VOICES
from .characters import (
    get_global_character,
    get_all_characters,
    condense_description,
    save_character,
)

log = logger.log(__name__)


def _voice_gender(character):
    """Use the character's gender as the voice filter's default when possible."""
    voice_gender = character.get("voice_gender")
    if voice_gender is not None:
        return voice_gender
    character_gender = character.get("gender")
    return character_gender if character_gender in {"male", "female"} else "all"


def _voice_language(chapter, character):
    """Use the chapter language as the voice filter default when supported."""
    voice_language = character.get("voice_language")
    if voice_language is not None:
        return voice_language
    story_language = str(chapter.language).lower()
    available_languages = {voice["language"] for voice in KOKORO_VOICES.values()}
    return story_language if story_language in available_languages else "all"


def matching_voice_ids(chapter, character):
    """Return voices that match the character's active voice filters."""
    gender = _voice_gender(character)
    language = _voice_language(chapter, character)
    accent = character.get("voice_accent", "all")
    existing_ids = {voice.get("id") for voice in character.get("voices", [])}
    return [
        voice["id"]
        for voice in KOKORO_VOICES.values()
        if voice["id"] not in existing_ids
        and (gender == "all" or gender == voice["gender"])
        and (language == "all" or language == voice["language"])
        and (
            accent == "all"
            or accent == voice["accent"]
            or voice["accent"] is None
        )
    ]


def age_selection(chapter, character_dict, tag):
    update_age_url = url_for(
        "library.book.chapter.characters.set_age", **chapter.kwargs, character_tag=tag
    )
    return f"""
        <wa-select
            label="Age"
            name="age"
            value="{character_dict.get('age', '')}"
            hx-post="{update_age_url}"
            hx-target="#character_{tag}"
            hx-swap="outerHTML transition:true"
            hx-trigger="change delay:500ms"
        >
            <wa-option value="child">Child</wa-option>
            <wa-option value="young">Young Adult</wa-option>
            <wa-option value="middle_aged">Middle Aged</wa-option>
            <wa-option value="old">Old</wa-option>
        </wa-select>
"""


def gender_selection(chapter, character_dict, tag):
    update_gender_url = url_for(
        "library.book.chapter.characters.set_gender",
        **chapter.kwargs,
        character_tag=tag,
    )
    return f"""
    <wa-select
        label="Gender"
        name="gender"
        value="{character_dict.get('gender', '')}"
        hx-post="{update_gender_url}"
        hx-target="#character_{tag}"
        hx-swap="outerHTML transition:true"
        hx-trigger="change delay:500ms"
    >
        <wa-option value="male">Male</wa-option>
        <wa-option value="female">Female</wa-option>
        <wa-option value="other">Other/Unknown</wa-option>
    </wa-select>
    """


def headshot(character_dict, chapter, tag):
    import uuid
    from markupsafe import escape

    job_id = uuid.uuid4().hex
    task = escape(json.dumps({
        "action": "character_image", "job_id": job_id,
        "author": chapter.author.name, "title": chapter.title,
        "chapter_number": chapter.number, "language": chapter.language,
        "character_tag": tag,
        "description": character_dict.get("description", ""),
    }))
    src = url_for("library.book.chapter.characters.headshot", **chapter.kwargs, character_tag=tag)
    image = (f'<img src="{escape(src)}?v={job_id}" alt="Full-body character image" '
             'style="max-width:100%;max-height:600px;object-fit:contain">'
             if character_dict.get("headshot") else '<span>No Image</span>')
    label = "Regenerate Image" if character_dict.get("headshot") else "Generate Image"
    return f"""<div class="wa-stack" id="headshot_{escape(tag)}" hx-ext="ws"
        ws-connect="{websocket_url()}" data-character-image="{job_id}"
        data-character-tag="{escape(tag)}" data-image-src="{escape(src)}">
        <div data-character-preview>{image}</div>
        <div class="wa-cluster">
        <wa-button type="button" ws-send hx-trigger="click" hx-vals='{task}'>{label}</wa-button>
        {render_template('reference_workflow_button.html', workflow_url=url_for('library.book.chapter.characters.open_workflow', character_tag=tag, **chapter.kwargs), description_id=tag + '_description', subject='character image')}
        </div>
        <div id="video-progress-{job_id}" role="status" aria-live="polite"></div>
    </div>"""


# Tip is a young boy from the country of the Gillikins in the Land of Oz. He was raised by an old woman named Mombi, who was rumored to have magical abilities. Despite being brought up by Mombi, Tip does not remember anything
def character_description_response(chapter, character_name, description):
    html_escaped_description = description.replace('"', "&quot;").replace("'", "&#39;")

    update_description_url = url_for(
        "library.book.chapter.characters.update_character_description",
        **chapter.kwargs,
        character_tag=character_name,
    )

    return f"""
    <wa-textarea 
        label="Description"
        name="description"
        id="{character_name}_description"
        value="{html_escaped_description}"
        hx-post="{update_description_url}"
        hx-trigger="change delay:500ms"
        rows="4"
        size="large"
        style="width: 100%"
    ></wa-textarea>
    """


def character_image_description_picker(chapter, character_tag):
    from flask import g, has_request_context
    from markupsafe import escape
    from artifact_editor.images.source import source_images

    filenames = getattr(g, "_character_source_images", None) if has_request_context() else None
    if filenames is None:
        filenames = source_images(chapter)
        if has_request_context():
            g._character_source_images = filenames
    if not filenames:
        return '<small>No source images are available for this book.</small>'
    return f"""
        <div class="character-image-description-picker">
            <details class="character-source-chooser"
                hx-get="{url_for('library.book.chapter.characters.character_source_images', **chapter.kwargs, character_tag=character_tag)}"
                hx-trigger="toggle once"
                hx-target="find .character-source-image-grid"
                hx-swap="innerHTML">
                <summary>Choose from Source</summary>
                <div class="character-source-image-grid" role="group" aria-label="Book source images">
                    <small>Open to load source images.</small>
                </div>
            </details>
            <wa-button
                hx-post="{url_for('library.book.chapter.characters.describe_from_image', **chapter.kwargs, character_tag=character_tag)}"
                hx-include="closest .character-image-description-picker"
                hx-target="#{character_tag}_description"
                hx-swap="outerHTML transition:true"
                hx-disabled-elt="this">Augment from Image</wa-button>
        </div>
    """


def character_source_image_grid(chapter, character_tag):
    from flask import g, has_request_context
    from markupsafe import escape
    from artifact_editor.images.source import source_images

    filenames = getattr(g, "_character_source_images", None) if has_request_context() else None
    if filenames is None:
        filenames = source_images(chapter)
        if has_request_context():
            g._character_source_images = filenames
    choices = []
    for filename in filenames:
        preview = url_for(
            "library.book.chapter.characters.character_source_image",
            **chapter.kwargs, filename=filename, height=160,
        )
        choices.append(f"""
            <label class="character-source-image-option" title="{escape(filename)}">
                <input type="radio" name="source_image" value="{escape(filename)}" required>
                <img loading="lazy" src="{escape(preview)}" alt="{escape(filename)}">
                <span>{escape(filename)}</span>
            </label>
        """)
    return ''.join(choices) if choices else '<small>No source images are available for this book.</small>'


def voice_selector(chapter, character, character_name):
    out = f"""<wa-select
        id="{character_name}_voice_selector"
        label="Voice"
        name="voice">"""

    matching_ids = set(matching_voice_ids(chapter, character))
    for voice in KOKORO_VOICES.values():
        if voice["id"] in matching_ids:
            out += f'<wa-option value="{voice["id"]}">{voice["name"]}</wa-option>'

    out += '<wa-option value="all">All</wa-option>'

    out += "</wa-select>"
    return out


def accent_selector(
    chapter, character, character_tag, gender="all", language="all", accent="all"
):
    gender = character.get("voice_gender", _voice_gender(character))
    language = character.get("voice_language", _voice_language(chapter, character))
    accent = character.get("voice_accent", accent)

    set_accent_url = url_for(
        "library.book.chapter.characters.voice_set_accent",
        **chapter.kwargs,
        character_tag=character_tag,
    )

    out = f"""<wa-select 
        label="Accent" 
        name="accent"
        value="{accent}"
        hx-target="#{character_tag}_engine" 
        hx-post="{set_accent_url}"
        hx-trigger="change">"""

    out += '<wa-option value="all">All</wa-option>'

    # only include accents that comply with the current gender and language filters
    accents = set()
    for voice_name in KOKORO_VOICES:
        voice = KOKORO_VOICES[voice_name]
        if gender == "all" or gender == voice["gender"]:
            if language == "all" or language == voice["language"]:
                accents.add(voice["accent"])

    if accent and accent not in accents:
        accent = "all"

    for accent in accents:
        out += f'<wa-option value="{accent}">{accent}</wa-option>'

    out += "</wa-select>"
    return out


def language_selector(chapter, character, character_tag, gender="all", language="all"):
    # only include languages that comply with these filters
    set_language_url = url_for(
        "library.book.chapter.characters.voice_set_language",
        **chapter.kwargs,
        character_tag=character_tag,
    )

    gender = character.get("voice_gender", _voice_gender(character))
    language = character.get("voice_language", _voice_language(chapter, character))

    out = f"""<wa-select 
        label="Language"
        value="{language}"
        name="language"
        hx-target="#{character_tag}_engine" 
        hx-post="{set_language_url}"
        hx-trigger="change">"""

    out += '<wa-option value="all">All</wa-option>'

    languages = set()
    for voice_name in KOKORO_VOICES:
        voice = KOKORO_VOICES[voice_name]
        if gender == "all" or gender == voice["gender"]:
            languages.add(voice["language"])

    for language in languages:
        out += f'<wa-option value="{language}">{language}</wa-option>'

    out += "</wa-select>"
    return out


def gender_selector(chapter, character, character_tag):
    set_voice_gender_url = url_for(
        "library.book.chapter.characters.voice_set_gender",
        **chapter.kwargs,
        character_tag=character_tag,
    )

    gender = _voice_gender(character)

    return f"""<wa-select 
        label="Gender" 
        value="{gender}" 
        name="gender" 
        hx-target="#{character_tag}_engine" 
        hx-post="{set_voice_gender_url}"
        hx-trigger="change">
        <wa-option value="all">All</wa-option>
        <wa-option value="male">Male</wa-option>
        <wa-option value="female">Female</wa-option>                        
    </wa-select>"""


def get_character_effects(chapter, character_name, character: dict | None = None):
    # we don't want to allow adding the same effect twice.
    effects_selector = audio_effects.registry.selector(
        skip=character.get("effects", {}).keys(), ns=f"{character_name}"
    )

    effects_configuration = ""
    log.info("character effects: %s", character.get("effects", {}))
    for effect_key, effect_config in character.get("effects", {}).items():
        effect = audio_effects.registry.get_effect(effect_key)
        if effect is None:
            log.error("Effect %s not found in registry", effect_key)
            continue

        log.info("Rendering configuration for effect %s", effect_key)
        widget = effect().get_configuration_widgets(
            chapter=chapter,
            character_name=character_name,
            effect_config_dict=effect_config,
        )
        effects_configuration += widget

    return f"""
    <div class="wa-stack" id="{character_name}_effects">
        <div class="wa-cluster wa-align-items-end">
            {effects_selector}

            <wa-button 
                hx-post="{url_for('library.book.chapter.characters.htmx_add_effect_to_character', character_tag=character_name, **chapter.kwargs)}"
                hx-target="#{character_name}_effects"
                hx-include="#{character_name}_effect_selector"
                hx-swap="outerHTML">
                <wa-icon src="/static/fontawesome7/svgs/solid/plus.svg" label="Add Effect"></wa-icon>
            </wa-button>
        </div>
        {effects_configuration}
    </div>
    """


def single_voice_mixer(chapter, character_tag, voice_id, voice_name, voice_strength):
    set_voice_strength_url = url_for(
        "library.book.chapter.characters.voice_set_strength",
        **chapter.kwargs,
        character_tag=character_tag,
        voice_id=voice_id,
    )

    mixer = f"""
        <wa-slider {"class='inactive'" if voice_strength in [0, '0', ''] else ''}
            id="{character_tag}_{voice_id}_mixer"
            name="{voice_id}"
            orientation="vertical"
            value="{voice_strength}"
            label="{voice_name}" 
            hx-put="{set_voice_strength_url}"
            hx-trigger="change"
            hx-target="#{character_tag}_{voice_id}_mixer"
            hx-swap="outerHTML"
            hx-on::after-request="voice_weights_have_changed('{character_tag}')"
            min="0"
            max="100"
            step="1"
            with-tooltip
            with-markers>
        </wa-slider> 
    """
    return mixer


def voice_blender(
    chapter,
    character: dict,
    character_tag: str,
    filename=None,
):
    if not character_tag:
        log.error("voice_blender invoked with no character name!")

    gender = _voice_gender(character)
    language = _voice_language(chapter, character)
    accent = character.get("voice_accent", "all")

    all_voices = character.get("voices", [])

    if all_voices:
        mixer = f"""<div 
            id='{character_tag}_voice_selection_panel' 
            class='wa-cluster'
        >"""

        for voice in all_voices:
            voice_name = voice.get("name", "")
            voice_id = voice.get("id", "")
            voice_strength = voice.get("strength", 50)
            mixer += single_voice_mixer(
                chapter, character_tag, voice_id, voice_name, voice_strength
            )

            # don't delete.  just let the bottom be zero.  good enough.
            # <wa-button
            #     hx-post="/{chapterurl}/characters/{character_name}/actions/remove_voice"
            #     hx-target="#{character_name}_mixer"
            #     hx-swap="outerHTML transition:true"
            #     hx-include="true"
            #     name="voice_id" value="{voice_id}">-</wa-button>
        mixer += "</div>"

        log.info("character: %s", character)
        log.info("gender: %s, language: %s, accent: %s", gender, language, accent)

    effects = get_character_effects(chapter, character_tag, character)

    if filename is None:
        filename = "sample_audio.wav"

    else:
        log.info("No voices for character %s", character_tag)

    log.info(
        "Generating audio sample source with %s",
        json.dumps(
            {
                "character_tag": character_tag,
                "filename": filename,
                "**": chapter.kwargs,
            }
        ),
    )

    audio_src = url_for(
        "library.book.chapter.characters.sample_audio",
        character_tag=character_tag,
        filename=filename,
        **chapter.kwargs,
    )

    audio_sample_source = f"""<source
        src="{audio_src}"
        type="audio/wav"></source>"""

    create_audio_src = url_for(
        "library.book.chapter.characters.create_audio_sample",
        character_tag=character_tag,
        **chapter.kwargs,
    )

    playsample = f"""
    <form>
        <div class="wa-stack">
            <wa-textarea 
                id="{character_tag}_sample"
                name="sample_sentence"
                value="It makes me uncomfortable when you look at me like that." 
                placeholder="Type a sample sentence to test the voice."></wa-textarea>

            <div class="wa-cluster">
                <wa-button
                    hx-post="{create_audio_src}"
                    hx-include="#{character_tag}_voice_selector"
                    hx-target="#{character_tag}_audio_player">
                    <wa-icon src="/static/fontawesome7/svgs/solid/refresh.svg" label="Generate"></wa-icon>
                </wa-button>

                <audio 
                    id="{character_tag}_audio_player"
                    hx-on::after-swap="console.log('loading...'); this.load(); this.play()"
                    controls
                >
                {audio_sample_source}
                </audio> 
            </div>
        </div>
    </form>"""

    add_voice_url = url_for(
        "library.book.chapter.characters.add_voice_to_blend",
        **chapter.kwargs,
        character_tag=character_tag,
    )

    out = f"""
            <div id="{character_tag}_engine" class="wa-stack">
                <!-- Kokoro Voice Configuration --> 
                <div class="wa-cluster wa-align-items-end">
                    {gender_selector(chapter, character, character_tag)} 
                    {language_selector(chapter, character, character_tag)} 
                    {accent_selector(chapter, character, character_tag)}
                    {voice_selector(chapter, character, character_tag)}

                    <wa-button 
                        hx-post="{add_voice_url}"
                        hx-include="#{character_tag}_voice_selector"
                        hx-target="#character_{character_tag}"
                        hx-swap="outerHTML">
                        <wa-icon src="/static/fontawesome7/svgs/solid/plus.svg" label="Add"></wa-icon>
                    </wa-button>
                </div>"""

    if all_voices:
        out += f"""
                <div id="{character_tag}_mixer" class="wa-cluster wa-align-items-start">
                    {mixer}
                    {effects}
                    {playsample}
                </div>
                """
    out += "</div>"

    return out


def sample_textarea(character_tag, text='It makes me uncomfortable when you look at me like that.', hint=''):
    return f'''<wa-textarea id="{escape(character_tag)}_sample" name="sample_sentence"
        value="{escape(text)}" hint="{escape(hint)}"
        aria-label="Voice sample text" placeholder="Type a sample sentence to test the voice."></wa-textarea>'''


def tts_engine_selector(chapter, character, tag):
    from artifact_editor.tts.source_audio import sources
    from artifact_editor.characters.voice_usage import assignments, usage_label
    usage = assignments(chapter)
    options = ''.join(
        f'<wa-option value="source:{escape(name)}">{escape(name + usage_label(usage, "source:" + name, tag))}</wa-option>'
        for name in sources(chapter, tag)
    )
    refresh = url_for('library.book.chapter.characters.tts_engine_options',
                      **chapter.kwargs, character_tag=tag)
    update = url_for('library.book.chapter.characters.update_tts_engine',
                     **chapter.kwargs, character_tag=tag)
    return f'''<div hx-get="{refresh}" hx-trigger="voiceAssignmentsChanged from:body"
        hx-swap="outerHTML" class="wa-cluster">
        <wa-select label="TTS Engine" value="{escape(character.get('tts_engine') or 'kokoro')}"
            hx-post="{update}" hx-trigger="change delay:500ms"
            hx-target="#character_{tag}" hx-swap="outerHTML" name="tts_engine">
            <wa-option value="kokoro">Kokoro</wa-option>
            <wa-option value="elevenlabs">Eleven Labs</wa-option>
            {options}
        </wa-select>
    </div>'''


def all_character_cards(chapter, characters: dict[str, dict[str, Any]]):
    out = ""
    for character_tag, character in characters.items():
        try:
            one_character = character_data(chapter, character)
        except TypeError as e:
            log.error(
                "Error rendering character %s: Character data: %s",
                character_tag,
                character,
            )
            raise
        if one_character is not None:
            out += one_character
    return out


def character_pronunciation_widget(chapter, tag, pronunciation):
    return f"""
    <wa-slider
        label="Pronunciation Filter"
        hint="Enunciate as if part of this era"
        name="pronunciation_filter"
        value="{pronunciation}"
        min="700"
        max="2000"
        step="50"
        hx-put="{url_for('library.book.chapter.characters.htmx_pronunciation_filter', character_name=tag, **chapter.kwargs)}"
        hx-trigger="change delay:500ms"
        hx-target="#phrase-{tag}-pronunciation-filter"
        id="phrase-{tag}-pronunciation-filter"
        hx-swap="outerHTML"
        indicator-offset="0"
        with-markers
        with-tooltip
    >
        <span slot="reference">Old</span>
        <span slot="reference">Middle</span>
        <span slot="reference">Early</span>
        <span slot="reference">Late</span>
        <span slot="reference">Now</span>
    </wa-slider>  
    """


def regenerate_audio_control(chapter, tag, message=""):
    import uuid
    from markupsafe import escape
    endpoint = url_for('library.book.chapter.characters.regenerate_audio',
                       **chapter.kwargs, character_tag=tag)
    return f"""<div id="{escape(tag)}_regenerate_audio" class="wa-stack">
        <wa-button hx-post="{endpoint}" hx-target="#{escape(tag)}_regenerate_audio"
            hx-swap="outerHTML" hx-sync="this:drop" hx-disabled-elt="this"
            hx-vals='{json.dumps({"nonce": uuid.uuid4().hex})}'
            title="Regenerate this character's speech throughout the book using the current voice. Rebuild videos afterward.">
            Regenerate Character Audio</wa-button>
        <span role="status">{escape(message)}</span>
    </div>"""


def character_data(chapter, character_dict: dict[str, Any], book_scope=False):
    """
    Full edit block for a single character.
    None for an invalid character
    """
    log.info("Rendering character data for %s", character_dict)
    # things called multiple times
    tag = character_dict["tag"]
    name = character_dict["name"]

    global_character = character_dict.get("is_global", False)

    # fields with defaults
    if global_character:
        # no buddy, this is a _global_ character.
        # override the character dict on every
        # load with the global character data.
        character_dict = get_global_character(chapter, character_dict["name"])
        tag = character_dict["tag"]

    is_narrator = tag == "Narrator"
    if is_narrator:
        # Keep the configured narrator voice as the default when older character
        # data does not include the voice settings.
        for key in ("voice_gender", "voice_language", "voice_accent"):
            if key in const.NARRATOR:
                character_dict.setdefault(key, const.NARRATOR[key])
        if not character_dict.get("voices"):
            character_dict["voices"] = const.NARRATOR.get("voices", [])

    if "(" in tag:
        # invalid
        return None

    description = character_dict.get("description", "")
    if isinstance(description, list):
        description = condense_description(description)
        character_dict["description"] = description
        save_character(chapter, character_dict["tag"], character_dict)

    panel_background = ""
    headshot_fn = os.path.join(
        const.LIBRARY_DIR, chapter.chapterdir, "characters", f"{tag}.png"
    )
    if character_dict.get("headshot") and os.path.isfile(headshot_fn):
        image_url = url_for(
            "library.book.chapter.characters.headshot",
            **chapter.kwargs,
            character_tag=tag,
        )
        panel_background = (
            "background-image: linear-gradient(rgba(0,0,0,.38), "
            f"rgba(0,0,0,.38)), url('{image_url}?v={int(os.path.getmtime(headshot_fn))}'); "
            "background-size: cover; background-position: center 20%; background-repeat: no-repeat;"
        )

    tts_engine = character_dict.get("tts_engine", "kokoro")
    visual_appearances = character_dict.get("visual_appearances", 0)
    audio_appearances = character_dict.get("audio_appearances", 0)

    has_voice = character_dict.get("has_voice", True)
    blender = voice_blender(
        chapter=chapter,
        character=character_dict,
        character_tag=tag,
    ) if has_voice else ""

    pronunciation_filter = character_dict.get("pronunciation_filter", 2000)

    character_pronunciation_widget_html = character_pronunciation_widget(
        chapter, tag, pronunciation_filter
    ) if has_voice else ""

    description_editor = "" if is_narrator else f"""
        {character_description_response(chapter, tag, description)}
        <div class="wa-cluster">
            <wa-button
                hx-post="{url_for('library.book.chapter.characters.generate_description', **chapter.kwargs, character_tag=tag)}"
                hx-target="#{tag}_description"
                hx-params="none"
                hx-swap="outerHTML transition:true">Extract Text Description</wa-button>

            {character_image_description_picker(chapter, tag)}

            <wa-button
                hx-post="{url_for('library.book.chapter.characters.fanciful_description', **chapter.kwargs, character_tag=tag)}"
                hx-target="#{tag}_description"
                hx-swap="outerHTML transition:true">Fanciful Description</wa-button>

            <wa-button
                hx-post="{url_for('library.book.chapter.characters.condense_description', **chapter.kwargs, character_name=tag)}"
                hx-target="#{tag}_description"
                {"disabled" if not description else ""}
                hx-swap="outerHTML transition:true">Condense Description</wa-button>
        </div>
    """
    headshot_editor = "" if is_narrator else f"""
        <div class="wa-stack" id="{tag}_right_column" style="flex: 0 1 auto; min-width: 0; max-width: 40%">
            {headshot(character_dict, chapter, tag)}
        </div>
    """

    has_positive_voice_weights = any(
        voice["strength"] > 0 for voice in character_dict.get("voices", [])
    )
    has_voice_weights = "voice_selection_panel" in blender

    voice_controls = f"""
                <wa-select
                    label="TTS Engine"
                    value="{tts_engine}"
                    hx-post="{ url_for('library.book.chapter.characters.update_tts_engine', **chapter.kwargs, character_tag=tag) }"
                    hx-trigger="change delay:500ms"
                    name="tts_engine">
                    <wa-option value="kokoro">Kokoro</wa-option>
                </wa-select>

                {blender}
                {character_pronunciation_widget_html}
    """ if has_voice else ""
    voice_buttons = f"""
                {regenerate_audio_control(chapter, tag)}
                <wa-button {'' if has_positive_voice_weights else 'disabled'}
                    id="{tag}_remove_voices"
                    hx-post="{ url_for('library.book.chapter.characters.remove_voice_weights', **chapter.kwargs, character_name=tag) }"
                    hx-target="#{tag}_engine"
                    hx-swap="outerHTML transition:true">Remove Voice</wa-button>

                <wa-button
                    id="{tag}_randomize_voices"
                    hx-post="{ url_for('library.book.chapter.characters.randomize_voice_weights', **chapter.kwargs, character_name=tag) }"
                    hx-target="#{tag}_engine"
                    {'disabled' if not has_voice_weights else ''}
                    hx-swap="outerHTML transition:true">Randomize Voice Weights</wa-button>


    """ if has_voice else ""

    return f"""
    <div 
        style="border: 1px solid #e0e0e0; padding: 16px; border-radius: var(--wa-border-radius-m); position: relative; {panel_background}"
        id="character_{tag}"
        data-character-panel
        class="wa-stack"
    >
        <wa-button class="trashcan" type="button" size="small" variant="danger" appearance="plain" pill
            aria-label="Delete character" title="Delete character"
            style="position: absolute; top: 8px; right: 8px; z-index: 1"
            hx-delete="{url_for('library.book.chapter.characters.delete_character', **chapter.kwargs, character_tag=tag)}"
            hx-target="#character_cards" hx-include="#{tag}_scope"
            hx-swap="outerHTML transition:true">
            <wa-icon name="trash" aria-hidden="true"></wa-icon>
        </wa-button>
        <div id="{tag}_scope" class="wa-stack" style="width: 100%; min-width: 0">
                <div class="wa-cluster" style="padding-right: 40px">
                    <h2>{name}</h2>
                    <h4>({tag})</h4>
                    [{visual_appearances}/{audio_appearances} visual/audio]
                </div>

                <wa-input 
                    label="Character Name" 
                    name="name" 
                    value="{name}"
                    hx-post="{url_for('library.book.rename_book_character', author=chapter.author.name, title=chapter.title, character_tag=tag) if book_scope else url_for('library.book.chapter.characters.set_name', **chapter.kwargs, character_tag=tag)}"
                    hx-trigger="change delay:500ms"
                    hx-target="{'#character_' + tag if book_scope else '#' + tag + '_scope'}"
                    hx-swap="{'outerHTML' if book_scope else 'innerHTML'}">
                </wa-input>

                {render_template('character_aliases.html', chapter=chapter, character=character_dict, tag=tag, catalog=get_all_characters(chapter, is_global=book_scope), book_scope=book_scope)}
                {description_editor}

            <div class="wa-split wa-gap-0">
            <div class="wa-stack" id="{tag}_left_column" style="flex: 1; min-width: 0">
                <div class="wa-cluster">
                    {gender_selection(chapter, character_dict, tag)}
                    {age_selection(chapter, character_dict, tag)}
                    <wa-button
                        hx-post="{url_for('library.book.chapter.characters.generate_gender_and_age', **chapter.kwargs, character_tag=tag)}"
                        hx-target="#character_{tag}"
                        hx-swap="outerHTML transition:true">Generate</wa-button>
                </div>

                <wa-checkbox name="has_voice" {'checked' if has_voice else ''}
                    hx-post="{url_for('library.book.chapter.characters.set_has_voice', **chapter.kwargs, character_tag=tag)}"
                    hx-trigger="change"
                    hx-vals='js:{{"has_voice": event.target.checked}}'
                    hx-target="#character_{tag}"
                    hx-swap="outerHTML">Has voice</wa-checkbox>
                {voice_controls}


            </div>
            
            {headshot_editor}
            </div>
        </div>

        <div class="wa-stack" id="{tag}_after_split">

            <div class="wa-cluster">

                {voice_buttons}

            </div>
        </div>
    </div>
    """


def drift_resolution_widget(chapter):
    out = f"""
    <div id="character_drift_resolution">
    <h2>Character Drift Resolution</h2>

    <p>Unattached Speakers - these are speakers referenced in the xml but we do not have a character with that name.</p>
    <p>We want to either create a character using the new character form (above), or rename references from this unattached speaker to another, valid speaker.</p>
    <p>These should be so obvious as to make this feel stupid.</p>
    <div class="wa-stack">
    """
    all_characters = get_all_characters(chapter)
    unattached_speakers = set()
    for phrase in chapter.get_xml().find_all("phrase"):
        character_name = phrase.get("speaker")
        if character_name and character_name not in all_characters:
            unattached_speakers.add(character_name)

    for speaker in unattached_speakers:
        set_name_url = url_for(
            "library.book.chapter.characters.set_name",
            **chapter.kwargs,
            character_tag=speaker,
        )
        out += f"""
            <h3>"{ speaker }"</h3>
            <form>
                <div class="wa-cluster">
                    <wa-select
                        name="rename_to"
                        hx-post="{ set_name_url }"
                        hx-target="#character_drift_resolution"
                        hx-swap="outerHTML transition:true">
                        <wa-option value="">Select Character</wa-option>"""

        for character in all_characters:
            c = all_characters[character]
            out += f'<wa-option value="{ character }">{ c['name'] }</wa-option>'

        out += f"""  </wa-select>
               
                  <wa-button
                    hx-post="{ url_for('library.book.chapter.characters.drift_resolution', **chapter.kwargs, character_name=speaker) }"
                    hx-target="#character_drift_resolution"
                    hx-swap="outerHTML transition:true">Rename</wa-button>
                
                </div>               
            </form>
            """
