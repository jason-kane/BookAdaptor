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
from markupsafe import escape
import audio_effects
from .voices import KOKORO_VOICES
from .characters import (
    get_book_catalog,
    condense_description,
    save_character,
    book_audio_durations,
)

from artifact_editor.db.models import Character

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


def voice_filters(chapter, character):
    """Return each active filter and its choices in dependency order."""
    gender = _voice_gender(character)
    genders = ("male", "female")
    if gender not in genders:
        gender = "all"

    by_gender = [
        voice for voice in KOKORO_VOICES.values()
        if gender == "all" or voice["gender"] == gender
    ]
    languages = sorted({voice["language"] for voice in by_gender})
    language = _voice_language(chapter, character)
    if language not in languages:
        language = "all"

    accents = sorted({
        voice["accent"] for voice in by_gender
        if voice["accent"] and (language == "all" or voice["language"] == language)
    })
    accent = character.get("voice_accent", "all")
    if accent not in accents:
        accent = "all"

    return {
        "gender": (gender, ("all", *genders)),
        "language": (language, ("all", *languages)),
        "accent": (accent, ("all", *accents)),
    }


def matching_voice_ids(chapter, character):
    """Return unused voices that match all current filters."""
    filters = voice_filters(chapter, character)
    existing_ids = {voice["id"] for voice in character.get("voices", [])}
    return [
        voice["id"]
        for voice in KOKORO_VOICES.values()
        if voice["id"] not in existing_ids
        and all(value == "all" or voice[field] == value
                for field, (value, _) in filters.items())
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


def headshot(character: Character, chapter, tag):
    from .text_description import reference_description
    import uuid
    from markupsafe import escape

    from .references import reference_image_file
    image_path = reference_image_file(os.path.join(const.LIBRARY_DIR, chapter.chapterdir), tag)
    job_id = uuid.uuid4().hex
    task = escape(json.dumps({
        "action": "character_image", "job_id": job_id,
        "author": chapter.author.name, "title": chapter.title,
        "chapter_number": chapter.number, "language": chapter.language,
        "character_tag": tag,
        "character_name": character.get("name"),
        "description": reference_description(character),
    }))
    src = url_for("library.book.chapter.characters.reference_image", **chapter.kwargs, character_tag=tag)
    image = (f'<img src="{escape(src)}?v={job_id}" alt="Full-body character image" '
             'style="display:block;width:100%;max-height:600px;object-fit:contain;object-position:left top">'
             if image_path else '<span>No Image</span>')
    sheet_link = ''
    if character.get('minimax_reference_sheet'):
        sheet_url = url_for('library.book.chapter.characters.minimax_reference_sheet', character_tag=tag, **chapter.kwargs)
        sheet_link = f'<a href="{escape(sheet_url)}" target="_blank" rel="noopener">MiniMax reference sheet</a>'
    label = "Regenerate Image" if image_path else "Generate Image"
    return f"""<div class="wa-stack" id="headshot_{escape(tag)}" hx-ext="ws"
        ws-connect="{websocket_url()}" data-character-image="{job_id}"
        data-character-tag="{escape(tag)}" data-image-src="{escape(src)}">
        <div data-character-preview>{image}</div>
        <div class="wa-cluster">
        <wa-button type="button" ws-send hx-trigger="click" hx-vals='{task}'>{label}</wa-button>
        {render_template('reference_workflow_button.html', workflow_url=url_for('library.book.chapter.characters.open_workflow', character_tag=tag, **chapter.kwargs), description_id=tag + '_description', description=reference_description(character), subject='character image')}
        </div>
        <wa-switch checked data-character-lora-toggle>LoRA Enabled</wa-switch>
        <a href="{url_for('library.book.chapter.characters.character_lora', **chapter.kwargs, character_tag=tag)}">Character images and Krea 2 LoRA</a>
        {sheet_link}
        <div id="video-progress-{job_id}" role="status" aria-live="polite"></div>
    </div>"""


# Tip is a young boy from the country of the Gillikins in the Land of Oz. He was raised by an old woman named Mombi, who was rumored to have magical abilities. Despite being brought up by Mombi, Tip does not remember anything
def character_description_response(chapter, character_name, description):
    from .characters import _appearance_description
    from html import escape
    html_escaped_description = escape(_appearance_description(description), quote=True)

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
        rows="8"
        resize="auto"
        size="large"
        style="width: 100%"
    ></wa-textarea>
    """


def character_design_panel(chapter, character_tag, character=None, oob=False):
    """Keep adaptation choices visibly separate from extracted source facts."""
    from html import escape
    from .characters import get_book_character
    character = character or get_book_character(chapter, character_tag)
    if character is None:
        return ''
    tag = escape(character_tag, quote=True)
    design = escape(character.get('visual_design', ''), quote=True)
    url = escape(url_for('library.book.chapter.characters.update_visual_design',
                         **chapter.kwargs, character_tag=character_tag), quote=True)
    generate_url = escape(url_for('library.book.chapter.characters.fanciful_description',
                                  **chapter.kwargs, character_tag=character_tag), quote=True)
    evidence = ''.join(
        f'<li>Chapter {escape(str(item.get("chapter", "")))}: '
        f'{escape(str(item.get("quote", "")))}</li>'
        for item in character.get('description_evidence', []) if isinstance(item, dict))
    status = ''
    if character.get('description_extracted') and not evidence:
        status = '<p>No attributable source evidence found. Add aliases or enter a visual design.</p>'
    elif character.get('description_extracted') and not character.get('description'):
        status = '<p>No explicit physical traits found. Review the proposed visual design.</p>'
    gaps = ', '.join(str(value) for value in character.get('description_missing_traits', []))
    checked = 'checked' if character.get('visual_design_enabled') is True else ''
    values = escape('js:{visual_design: document.getElementById(' + json.dumps(character_tag + '_visual_design')
                    + ').value, visual_design_enabled: document.getElementById('
                    + json.dumps(character_tag + '_visual_design_enabled') + ').checked ? "true" : "false"}', quote=True)
    return f'''<div id="{tag}_visual_design_panel" class="wa-stack" hx-vals="{values}" {'hx-swap-oob="outerHTML"' if oob else ''}>
        {status}
        <details><summary>Book evidence</summary>
            {('<ul>' + evidence + '</ul>') if evidence else '<p>No source evidence recorded yet.</p>'}
        </details>
        <div style="position: relative; padding-top: 1rem">
            <wa-textarea id="{tag}_visual_design" label="Proposed visual design" name="visual_design" value="{design}" rows="8" resize="auto"
                hint="Adaptation choices for the reference image. These details are not all stated in the book."
                hx-post="{url}" hx-trigger="change delay:500ms" hx-include="#{tag}_visual_design_panel"
                hx-swap="none"></wa-textarea>
            <div style="position: absolute; inset: 0 0 auto auto; display: flex; gap: .25rem">
                <wa-button type="button" size="small"
                    aria-label="Simplify proposed visual design" title="Simplify proposed visual design"
                    hx-post="{url_for('library.book.chapter.characters.simplify_description', **chapter.kwargs, character_tag=character_tag)}"
                    hx-params="visual_design"
                    hx-target="#{tag}_visual_design_panel" hx-swap="outerHTML transition:true"
                    hx-disabled-elt="this" hx-on::before-request="this.loading = true"
                    hx-on::after-request="this.loading = false">
                    <wa-icon name="compress" aria-hidden="true"></wa-icon>
                </wa-button>
                <wa-button type="button" size="small"
                    aria-label="Generate proposed visual design" title="Generate proposed visual design"
                    hx-post="{generate_url}" hx-include="#{tag}_description" hx-vals="unset"
                    hx-target="#{tag}_visual_design_panel" hx-swap="outerHTML transition:true"
                    hx-disabled-elt="this" hx-on::before-request="this.loading = true"
                    hx-on::after-request="this.loading = false">
                    <wa-icon name="wand-magic-sparkles" aria-hidden="true"></wa-icon>
                </wa-button>
            </div>
        </div>
        {('<p>Unspecified in the text: ' + escape(gaps) + '</p>') if gaps else ''}
        <wa-checkbox id="{tag}_visual_design_enabled" name="visual_design_enabled" value="true" {checked}
            hx-post="{url}" hx-trigger="change" hx-include="#{tag}_visual_design_panel"
            hx-target="#{tag}_visual_design_panel" hx-swap="outerHTML">
            Use this design for reference images
        </wa-checkbox>
        <small>The wand beside Description proposes a design when none is saved. Existing design edits are kept.</small>
    </div>'''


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
            <wa-button type="button" data-character-image-augment
                hx-post="{url_for('library.book.chapter.characters.describe_from_image', **chapter.kwargs, character_tag=character_tag)}"
                hx-include="closest .character-image-description-picker, #{character_tag}_description"
                hx-target="#{character_tag}_description"
                hx-swap="outerHTML transition:true"
                hx-disabled-elt="this">Augment from Image</wa-button>
            <small id="{character_tag}_image_description_status" data-image-description-status role="status" aria-live="polite"></small>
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


def voice_selector(character_tag, matching_ids):
    matching_ids = set(matching_ids)
    options = "".join(
        f'<wa-option value="{voice["id"]}">{voice["name"]}</wa-option>'
        for voice in KOKORO_VOICES.values()
        if voice["id"] in matching_ids
    )
    if matching_ids:
        options += '<wa-option value="all">All</wa-option>'
    placeholder = "Choose a voice" if matching_ids else "No matching voices"
    return f"""
        <wa-select id="{character_tag}_voice_selector" label="Voice" name="voice"
            placeholder="{placeholder}" required {"" if matching_ids else "disabled"}>
            {options}
        </wa-select>"""


def voice_filter_selector(chapter, character_tag, field, value, choices):
    update_url = url_for(
        f"library.book.chapter.characters.voice_set_{field}",
        **chapter.kwargs,
        character_tag=character_tag,
    )
    options = "".join(
        f'<wa-option value="{choice}">{choice.capitalize()}</wa-option>'
        for choice in choices
    )
    return f"""
        <wa-select label="{field.capitalize()}" name="{field}" value="{value}"
            hx-target="#{character_tag}_engine" hx-post="{update_url}"
            hx-trigger="change" hx-swap="outerHTML">
            {options}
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

    all_voices = character.get("voices", [])
    tts_engine = character.get("tts_engine") or "kokoro"

    if all_voices:
        mixer = f"""<div
            id='{character_tag}_voice_selection_panel'
            class='wa-cluster'
        >"""

        for voice in all_voices:
            voice_id = voice["id"]
            voice_name = voice.get("name") or KOKORO_VOICES.get(voice_id, {}).get("name", voice_id)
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

    effects = get_character_effects(chapter, character_tag, character) if tts_engine == "kokoro" else ""

    create_audio_src = url_for(
        "library.book.chapter.characters.create_audio_sample",
        character_tag=character_tag,
        **chapter.kwargs,
    )

    random_phrase_url = url_for(
        'library.book.chapter.characters.random_sample_phrase',
        character_tag=character_tag, **chapter.kwargs,
    )

    playsample = f"""
    <form>
        <div class="wa-stack">
            <style>
                .character-sample-text.wa-cluster {{ display: block; position: relative; width: 100%; }}
                .character-sample-text wa-textarea {{ display: block; width: 100%; }}
                .character-sample-text wa-textarea::part(textarea) {{ padding-inline-end: 3.5rem; }}
            </style>
            <div class="character-sample-text wa-cluster">
                {sample_textarea(character_tag)}
                <wa-button type="button" size="small" pill
                    style="position: absolute; top: .5rem; right: .5rem; z-index: 1"
                    aria-label="Random phrase from this character" title="Random phrase from this character"
                    hx-get="{random_phrase_url}" hx-include="#{character_tag}_sample"
                    hx-target="#{character_tag}_sample" hx-swap="outerHTML" hx-disabled-elt="this">
                    <wa-icon src="/static/fontawesome7/svgs/solid/dice.svg" aria-hidden="true"></wa-icon>
                </wa-button>
            </div>

            <div class="wa-cluster">
                <wa-button type="button"
                    hx-post="{create_audio_src}"
                    hx-target="#{character_tag}_audio_player"
                    hx-swap="outerHTML" hx-disabled-elt="this">
                    <wa-icon src="/static/fontawesome7/svgs/solid/refresh.svg" label="Generate"></wa-icon>
                </wa-button>

                {sample_audio_player(chapter, character_tag, filename)}
            </div>
        </div>
    </form>"""

    add_voice_url = url_for(
        "library.book.chapter.characters.add_voice_to_blend",
        **chapter.kwargs,
        character_tag=character_tag,
    )

    kokoro_controls = ""
    if tts_engine == "kokoro":
        filter_controls = "".join(
            voice_filter_selector(chapter, character_tag, field, value, choices)
            for field, (value, choices) in voice_filters(chapter, character).items()
        )
        matching_ids = matching_voice_ids(chapter, character)
        kokoro_controls = f"""
                <div class="wa-cluster wa-align-items-end" hx-sync="#{character_tag}_engine:drop">
                    {filter_controls}
                    <form class="wa-cluster wa-align-items-end"
                        hx-post="{add_voice_url}" hx-target="#character_{character_tag}"
                        hx-swap="outerHTML" hx-disabled-elt="find wa-button">
                        {voice_selector(character_tag, matching_ids)}
                        <wa-button type="submit" {"" if matching_ids else "disabled"}>
                            <wa-icon src="/static/fontawesome7/svgs/solid/plus.svg" label="Add Voice"></wa-icon>
                        </wa-button>
                    </form>
                </div>"""

    if all_voices:
        kokoro_controls += f"""
                <div id="{character_tag}_mixer" class="wa-cluster wa-align-items-start">
                    {mixer}
                    {effects}
                </div>
                """

    provider_controls = ""
    if tts_engine.startswith('source:'):
        provider_controls = '<p>Uses matching passages from the original recording. Edited or unmatched phrases require alignment review.</p>'
        preview_url = url_for(
            'library.book.chapter.characters.recorded_audio_preview',
            character_tag=character_tag, **chapter.kwargs,
        )
        provider_controls += f'''
            <div class="wa-stack">
                <wa-button hx-get="{preview_url}" hx-target="#{character_tag}_recorded_preview">
                    Try another sample
                </wa-button>
                <div id="{character_tag}_recorded_preview" hx-get="{preview_url}"
                    hx-trigger="load" hx-swap="innerHTML" role="status">Loading recorded sample…</div>
            </div>'''
    if tts_engine == "elevenlabs":
        update_setting_url = url_for(
            "library.book.chapter.characters.update_tts_setting",
            **chapter.kwargs, character_tag=character_tag,
        )
        voices_url = url_for(
            "library.book.chapter.characters.elevenlabs_voices",
            **chapter.kwargs, character_tag=character_tag,
        )
        provider_controls = f"""
            <a href="https://elevenlabs.io/app/voice-library" target="_blank" rel="noopener noreferrer">Browse Voices</a>
            <div hx-get="{voices_url}" hx-trigger="load, voiceAssignmentsChanged from:body"
                hx-swap="innerHTML" class="wa-cluster">
                <wa-input label="Loading ElevenLabs voices…" disabled></wa-input>
            </div>
            <div class="wa-cluster">
                <wa-input label="ElevenLabs Model ID" name="value"
                    value="{escape(character.get('elevenlabs_model_id', 'eleven_v4'))}"
                    hx-post="{update_setting_url}" hx-trigger="change delay:500ms"
                    hx-vals='js:{{"field":"elevenlabs_model_id","value":this.value}}'
                    hx-target="#character_{character_tag}" hx-swap="outerHTML"></wa-input>
            </div>
        """
    sample_controls = playsample if (tts_engine == 'kokoro' and all_voices) or tts_engine == "elevenlabs" else ""
    out = f"""
            <div id="{character_tag}_engine" class="wa-stack">
                {kokoro_controls if tts_engine == 'kokoro' else ''}
                {provider_controls}
                {sample_controls}
            </div>
    """

    return out


def sample_audio_player(chapter, character_tag, filename=None, *, autoplay=False):
    media = ""
    if filename:
        url = url_for("library.book.chapter.characters.sample_audio",
                      **chapter.kwargs, character_tag=character_tag, filename=filename)
        media = f' src="{escape(url)}"'
        if autoplay:
            media += " autoplay"
    return f'<audio id="{escape(character_tag)}_audio_player" controls preload="metadata"{media}></audio>'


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
            one_character = character_data(chapter, character, active="image")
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


CHARACTER_SECTIONS = {
    "image": "Image",
    "sheet": "Reference Sheet",
    "design": "Design",
    "meta": "Meta",
    "voice": "Voice",
}


def _requested_character_view():
    """Keep the viewed sub-tab and scope when an action re-renders a card."""
    from flask import has_request_context, request
    if not has_request_context():
        return "image", False
    section = request.headers.get("X-Character-Section", "").lower()
    whole_book = request.headers.get("X-Character-Whole-Book") == "1"
    return (section if section in CHARACTER_SECTIONS else "image"), whole_book


def _prepare_character(chapter, character):
    description = character.description
    if isinstance(description, list):
        character.description = condense_description(description)
        save_character(chapter, character.tag, character)
    return character


def _has_appearance(chapter, character):
    from artifact_editor.characters.narrator import narrator_is_character
    return character.tag != "Narrator" or narrator_is_character(chapter)


def _no_appearance_note():
    return ('<p>The narrator has no physical appearance. '
            'Enable <strong>Narrator is a character</strong> to design one.</p>')


def _current_page_url():
    """The page an HTMX request came from, so posted forms can return to it (hash included)."""
    from flask import has_request_context, request
    from urllib.parse import urlsplit
    current = urlsplit(request.headers.get('HX-Current-URL', '') if has_request_context() else '')
    if not current.path:
        return '/'
    return current.path + (f'?{current.query}' if current.query else '') + (
        f'#{current.fragment}' if current.fragment else '')


def character_image_section(chapter, character, whole_book=False):
    if not _has_appearance(chapter, character):
        return _no_appearance_note()
    from .views import character_lora_context
    context = character_lora_context(chapter, character.tag, character, next_url=_current_page_url())
    adapters = render_template('character_lora_adapters.html', **context)
    lora = render_template('character_lora_content.html', **context)
    queue_slot = ''
    if whole_book:
        from urllib.parse import urlencode
        query = urlencode(dict(author=chapter.author.name, title=chapter.title, chapter=chapter.number,
                               language=chapter.language, character=character.tag, output_only=1))
        output_url = websocket_url('/character-lora-ws?' + query)
        queue_slot = f'<div data-character-queue-slot data-training-output-url="{escape(output_url)}"></div>'
    # Beside the reference image: choose the active LoRA, or train a new one.
    return f"""<div class="wa-stack" style="min-width: 0">
        <div style="display: flex; flex-wrap: wrap; gap: 1.25rem; align-items: flex-start">
            <div class="wa-stack" id="{character.tag}_right_column" style="flex: 0 1 420px; min-width: 260px">
                {headshot(character, chapter, character.tag)}
                {queue_slot}
            </div>
            <wa-tab-group active="character-lora-choose" style="flex: 1 1 320px; min-width: 0">
                <wa-tab panel="character-lora-choose">Choose LoRA</wa-tab>
                <wa-tab panel="character-lora-train">Train</wa-tab>
                <wa-tab-panel name="character-lora-choose">{adapters}</wa-tab-panel>
                <wa-tab-panel name="character-lora-train">{lora}</wa-tab-panel>
            </wa-tab-group>
        </div>
    </div>"""


def character_sheet_section(chapter, character, whole_book=False):
    if not _has_appearance(chapter, character):
        return _no_appearance_note()
    return render_template(
        'character_reference_sheet.html', chapter=chapter, character=character,
        character_tag=character.tag, next_url=_current_page_url(),
        lora_url=url_for('library.book.chapter.characters.character_lora', **chapter.kwargs, character_tag=character.tag),
    )


def character_design_section(chapter, character, whole_book=False):
    if not _has_appearance(chapter, character):
        return _no_appearance_note()
    tag = character.tag
    # Keep lines near 70 characters so long descriptions stay readable.
    return f"""<div class="wa-stack" style="max-width: 70ch">
        <div style="position: relative; padding-top: 1rem">
            {character_description_response(chapter, tag, character.description)}
            <div style="position: absolute; inset: 0 0 auto auto; display: flex; gap: .25rem">
                <wa-button type="button" size="small"
                    aria-label="Simplify description" title="Simplify description"
                    hx-post="{url_for('library.book.chapter.characters.simplify_description', **chapter.kwargs, character_tag=tag)}"
                    hx-target="#{tag}_description" hx-include="#{tag}_description"
                    hx-swap="outerHTML transition:true" hx-disabled-elt="this"
                    hx-on::before-request="this.loading = true" hx-on::after-request="this.loading = false">
                    <wa-icon name="compress" aria-hidden="true"></wa-icon>
                </wa-button>
                <wa-button type="button" size="small"
                    aria-label="Extract text description" title="Extract text description"
                    hx-post="{url_for('library.book.chapter.characters.generate_description', **chapter.kwargs, character_tag=tag)}"
                    hx-target="#{tag}_description"
                    hx-params="none"
                    hx-disabled-elt="this" data-character-description="{tag}"
                    hx-swap="outerHTML transition:true">
                    <wa-icon name="wand-magic-sparkles" aria-hidden="true"></wa-icon>
                </wa-button>
            </div>
        </div>
        <small id="{tag}_description_status" role="status" aria-live="polite"></small>
        {character_design_panel(chapter, tag, character)}
        <div class="wa-cluster">
            {character_image_description_picker(chapter, tag)}

            <wa-button
                hx-post="{url_for('library.book.chapter.characters.condense_description', **chapter.kwargs, character_name=tag)}"
                hx-target="#{tag}_description"
                {"disabled" if not character.description else ""}
                hx-swap="outerHTML transition:true">Condense Description</wa-button>
        </div>
    </div>"""


def character_meta_section(chapter, character, whole_book=False):
    from artifact_editor.characters.appearance_counts import (
        appearance_summary, character_has_voice, character_is_visible,
    )
    tag = character.tag
    has_appearance = _has_appearance(chapter, character)
    appearances = appearance_summary(chapter, tag, whole_book)
    audio_duration_html = ""
    if whole_book:
        seconds = book_audio_durations(chapter).get(tag, 0)
        hours, remainder = divmod(round(seconds), 3600)
        minutes, remaining_seconds = divmod(remainder, 60)
        audio_duration_html = (
            f'<p data-character-audio-seconds="{seconds:.6f}">Total audio duration: '
            f'{hours}:{minutes:02d}:{remaining_seconds:02d}</p>'
        )
    has_voice = character_has_voice(chapter, character, whole_book)
    is_visible = character_is_visible(chapter, character, whole_book)
    aliases = render_template(
        'character_aliases.html', chapter=chapter, character=character, tag=tag,
        catalog=get_book_catalog(chapter),
    ) if has_appearance else ""
    return f"""<div class="wa-stack" id="{tag}_meta" style="max-width: 70ch">
        <span data-character-appearances>{appearances}</span>
        {audio_duration_html}
        <wa-input label="Character Name" name="name" value="{escape(character.name)}"
            hx-post="{url_for('library.book.rename_book_character', author=chapter.author.name, title=chapter.title, character_tag=tag)}"
            hx-trigger="change delay:500ms"
            hx-target="#character_{tag}"
            hx-swap="outerHTML"></wa-input>
        {aliases}
        <div class="wa-cluster">
            {gender_selection(chapter, character, tag)}
            {age_selection(chapter, character, tag)}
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
        <wa-checkbox name="is_visible" {'checked' if is_visible else ''}
            {'' if has_appearance else 'disabled'}
            hx-post="{url_for('library.book.chapter.characters.set_is_visible', **chapter.kwargs, character_tag=tag)}"
            hx-trigger="change" hx-include="#{tag}_meta"
            hx-vals='js:{{"is_visible": event.target.checked}}'
            hx-target="#character_{tag}" hx-swap="outerHTML">Is Visible</wa-checkbox>
    </div>"""


def character_voice_section(chapter, character, whole_book=False):
    from artifact_editor.characters.appearance_counts import character_has_voice
    tag = character.tag
    if not character_has_voice(chapter, character, whole_book):
        return '<p>This character has no voice. Enable <strong>Has voice</strong> on the Meta tab to configure one.</p>'
    blender = voice_blender(chapter=chapter, character=character, character_tag=tag)
    if character.tts_engine == 'kokoro' and character.kokoro_config:
        has_positive_voice_weights = any(voice.weight > 0 for voice in character.kokoro_config.voices)
    else:
        has_positive_voice_weights = False
    has_voice_weights = "voice_selection_panel" in blender
    pronunciation = (character_pronunciation_widget(chapter, tag, character.pronunciation_filter)
                     if character.tts_engine == 'kokoro' else '')
    return f"""
        {tts_engine_selector(chapter, character, tag)}
        {blender}
        {pronunciation}
        <div class="wa-cluster" id="{tag}_after_split">
            {regenerate_audio_control(chapter, tag)}
            <wa-button {'' if has_positive_voice_weights else 'disabled'}
                id="{tag}_remove_voices"
                hx-post="{url_for('library.book.chapter.characters.remove_voice_weights', **chapter.kwargs, character_name=tag)}"
                hx-target="#{tag}_engine"
                hx-swap="outerHTML transition:true">Remove Voice</wa-button>
            <wa-button
                id="{tag}_randomize_voices"
                hx-post="{url_for('library.book.chapter.characters.randomize_voice_weights', **chapter.kwargs, character_name=tag)}"
                hx-target="#{tag}_engine"
                {'disabled' if not has_voice_weights else ''}
                hx-swap="outerHTML transition:true">Randomize Voice Weights</wa-button>
        </div>
    """


_SECTION_RENDERERS = {
    "image": character_image_section,
    "sheet": character_sheet_section,
    "design": character_design_section,
    "meta": character_meta_section,
    "voice": character_voice_section,
}


def character_section(chapter, character, section, whole_book=False):
    """One lazily loaded sub-tab of a character card."""
    character = _prepare_character(chapter, character)
    return _SECTION_RENDERERS[section](chapter, character, whole_book)


def character_data(chapter, character, whole_book=False, active=None):
    """
    Card shell for a single character: a sub-tab per section, each injected
    the first time its tab is hovered, focused, or shown. Actions that re-render the card keep the
    sub-tab the person was viewing (sent as X-Character-Section).
    """
    log.info("Rendering character card for %s", character)
    requested, requested_whole_book = _requested_character_view()
    active = active if active in CHARACTER_SECTIONS else requested
    whole_book = whole_book or requested_whole_book
    character = _prepare_character(chapter, character)
    tag = character.tag

    card_id = f"character_{tag}"
    headers = escape(
        'js:{"X-Character-Section": document.getElementById(' + json.dumps(card_id)
        + ')?.querySelector("[data-character-sections]")?.active?.replace("character-section-", "") || "image", '
        + '"X-Character-Whole-Book": ' + json.dumps("1" if whole_book else "0") + '}'
    )
    # Panel names are prefixed: unprefixed names such as "meta" collide with
    # the book page's own section tabs and switch the whole page.
    tabs = "".join(
        f'<wa-tab panel="character-section-{key}">{label}</wa-tab>' for key, label in CHARACTER_SECTIONS.items()
    )
    panels = "".join(
        f'''<wa-tab-panel name="character-section-{key}">
            <div hx-get="{escape(url_for('library.book.chapter.characters.character_section_view', **chapter.kwargs, character_tag=tag, section=key, whole_book=int(whole_book)))}"
                hx-trigger="intersect once, mouseenter once from:previous wa-tab[panel=character-section-{key}], focus once from:previous wa-tab[panel=character-section-{key}]"
                hx-sync="this:drop" hx-swap="outerHTML" aria-busy="true" aria-label="Loading {label.lower()}"
                style="min-height: 1px"></div>
        </wa-tab-panel>'''
        for key, label in CHARACTER_SECTIONS.items()
    )

    return f"""
    <div
        style="border: none; padding: 16px; border-radius: var(--wa-border-radius-m); position: relative;"
        id="{card_id}"
        data-character-panel
        class="wa-stack"
        hx-headers="{headers}"
    >
        <wa-button class="trashcan" type="button" size="small" variant="danger" appearance="plain" pill
            aria-label="Delete character" title="Delete character"
            style="position: absolute; top: 8px; right: 8px; z-index: 1"
            hx-delete="{url_for('library.book.delete_book_character', author=chapter.author.name, title=chapter.title, character_tag=tag)}"
            hx-target="#book-characters-panel"
            hx-swap="outerHTML transition:true">
            <wa-icon name="trash" aria-hidden="true"></wa-icon>
        </wa-button>
        <div class="wa-cluster" style="padding-right: 40px">
            <h2>{escape(character.name)}</h2>
            <h4>({escape(tag)})</h4>
        </div>
        <wa-tab-group id="{tag}_scope" data-character-sections active="character-section-{active}" style="min-width: 0">
            {tabs}
            {panels}
        </wa-tab-group>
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
    all_characters = get_book_catalog(chapter)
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
