import glob
import hashlib
from datetime import datetime, timezone
from html import escape
import io
import json
import os
import random
import re
import shutil
import textwrap

from flask import (
    Blueprint,
    abort,
    g,
    redirect,
    render_template,
    request,
    send_from_directory,
    send_file,
    url_for,
)

import audio_effects
import const
import logger
from artifact_editor import (
    config,
    llm,
)
from artifact_editor.author.author import Author
from artifact_editor.tts.source_audio import sources as recorded_sources
from artifact_editor.chapter.chapter import (
    Chapter,
    chapter_url_defaults_helper,
    chapter_url_value_preprocessor,
)
from artifact_editor.tools import (
    get_chapterdir,
    get_chapterurl,
)

from . import (
    characters,
    htmx,
    voices,
)

log = logger.log(__name__)

bp = Blueprint(
    "characters",
    __name__,
    template_folder=os.path.join(os.path.dirname(__file__), "templates"),
)


def _update_book_character(chapter, tag, changes):
    """Persist a focused edit and preserve book-wide speech invalidation."""
    current = characters.get_book_character(chapter, tag)
    if current is None:
        return None
    before = current.as_dict()
    proposed = {**before, **changes}
    if any(key in changes for key in (
        "tts_engine", "voices", "voice_gender", "voice_language", "voice_accent",
        "elevenlabs_voice_id", "elevenlabs_model_id", "elevenlabs_stability",
        "elevenlabs_similarity_boost",
    )):
        from artifact_editor.characters.audio import invalidate_changed_voice
        invalidate_changed_voice(chapter, tag, before, proposed, book_wide=True)
    return characters.update_book_character(chapter, tag, changes)


@bp.url_defaults
def my_url_defaults(endpoint, values):
    chapter_url_defaults_helper(endpoint, values)


@bp.url_value_preprocessor
def my_url_value_preprocessor(endpoint, values):
    chapter_url_value_preprocessor(endpoint, values)


@bp.route("/", methods=["GET"])
def base(embedded=False, extraction_message=""):
    from artifact_editor.characters.voice_usage import assignments, usage_label
    log.info(f'author: "{g.author}", title: "{g.title}", chapter: "{g.chapter_number}"')

    if request.args.get("panel") == "1":
        from artifact_editor.characters.narrator import narrator_is_character
        narrator_character = narrator_is_character(g.chapter)
        book_characters = characters.get_book_catalog(g.chapter)
        book_characters = {
            tag: record for tag, record in book_characters.items()
            if tag != "Narrator" or narrator_character
        }
        return render_template(
            "character_timeline_panel.html",
            chapter=g.chapter,
            characters=book_characters,
            starting_descriptions={
                tag: characters.character_description_at(record, g.chapter.number, -1, bookdir=g.chapter.bookdir)
                for tag, record in book_characters.items()
            },
        )

    all_characters = characters.get_book_catalog(g.chapter)
    unattached_speakers = set()
    for phrase in g.chapter.get_xml().find_all("phrase"):
        character_name = phrase.get("speaker")
        if character_name and character_name not in all_characters:
            unattached_speakers.add(character_name)

    from artifact_editor.characters.appearance_counts import sort_character_tabs
    all_characters = sort_character_tabs(g.chapter, all_characters)

    set_name_url = ""
    # set_name_url = url_for(
    #     'characters.set_name',
    #     **chapter.kwargs,
    #     character_name=speaker
    # )

    rename_select = f"""
    <wa-select
        name="rename_to"
        hx-post="{ set_name_url }"
        hx-target="#character_drift_resolution"
        hx-swap="outerHTML transition:true">
        <wa-option value="">Select Character</wa-option>
    """
    for character in all_characters:
        c = all_characters[character]
        rename_select += f'<wa-option value="{ character }">{ c['name'] }</wa-option>'
    rename_select += "</wa-select>"

    return render_template(
        "characters.html",
        extraction_message=extraction_message,
        language="english",
        rename_select=rename_select,
        pretty_language="English",
        author=g.author,
        pretty_author=g.chapter.config["author"],
        title=g.title,
        pretty_title=g.chapter.config["title"],
        chapter=g.chapter,
        characters=all_characters,
        section="characters",
        section_cosmetic="Characters",
        embedded=embedded,
        recorded_sources=recorded_sources(g.chapter),
        recorded_voice_labels={name: name + usage_label(assignments(g.chapter), 'source:' + name)
                               for name in recorded_sources(g.chapter)},
        character_tabs=[
            {"name": character["name"], "card": htmx.character_data(g.chapter, character)}
            for character in all_characters.values()
        ],
        unattached_speakers=unattached_speakers,
        drift_resolution_widget=htmx.drift_resolution_widget(g.chapter),
    )


def _appearance_chapter_numbers():
    root = os.path.join(const.LIBRARY_DIR, g.chapter.bookdir, "chapter")
    return sorted({int(entry) for entry in os.listdir(root)
                   if entry.isdigit() and os.path.isdir(os.path.join(root, entry))}) if os.path.isdir(root) else []


@bp.get("<character_tag>/timeline/location")
def appearance_location_selector(character_tag):
    event_chapter = _timeline_event_chapter(character_tag, allow_new=True)
    phrases = [
        {"index": phrase["index"], "text": phrase.get_text(" ", strip=True)}
        for phrase in event_chapter.get_xml().find_all("phrase")
        if str(phrase.get("index", "")).isdigit() and phrase.get_text(" ", strip=True)
    ]
    return render_template(
        "appearance_location_selector.html", chapter=g.chapter,
        character_tag=character_tag, selected_chapter=event_chapter.number,
        chapter_numbers=_appearance_chapter_numbers(), phrases=phrases,
        phrases_only=request.args.get("phrases_only") == "1",
    )


def _timeline_event_chapter(character_tag, allow_new=False):
    """Keep historical corrections anchored to the event's own chapter."""
    number = request.values.get("event_chapter", str(g.chapter.number))
    if not number.isdigit() or int(number) < 1:
        abort(400, description="Invalid appearance chapter.")
    number = int(number)
    catalog = characters.get_book_catalog(g.chapter)
    if character_tag not in catalog:
        abort(404, description="Book character not found.")
    if number == g.chapter.number:
        return g.chapter
    # Add forms may select any existing chapter; corrections retain their anchor.
    if allow_new:
        if number not in _appearance_chapter_numbers():
            abort(404, description="Book chapter not found.")
    elif not any(int(event.get("chapter", -1)) == number
               for event in catalog[character_tag].get("description_timeline", [])):
        abort(404, description="Appearance history chapter not found.")
    return Chapter(g.chapter.author, g.chapter.title, number, g.chapter.language)


@bp.route("<character_tag>/timeline", methods=["PUT"])
def save_character_timeline_event(character_tag):
    phrase_index = request.form.get("phrase", "")
    description = request.form.get("description", "").strip()
    if not phrase_index.isdigit() or not description:
        return "Choose a phrase and enter the appearance at that point.", 400
    event_chapter = _timeline_event_chapter(character_tag, allow_new=True)
    if event_chapter.get_phrase(phrase_index) is None:
        return "Phrase not found in the appearance change’s chapter.", 404
    characters.save_description_timeline_event(
        event_chapter, character_tag, int(phrase_index), description,
        request.form.get("evidence", ""),
    )
    return render_template(
        "character_timeline_panel.html",
        chapter=g.chapter, active_character=character_tag,
        timeline_message="Appearance change saved.",
        characters=(book_characters := characters.get_book_catalog(g.chapter)),
        starting_descriptions={
            tag: characters.character_description_at(record, g.chapter.number, -1, bookdir=g.chapter.bookdir)
            for tag, record in book_characters.items()
        },
    )


@bp.route("<character_tag>/timeline/extract", methods=["POST"])
def extract_character_timeline(character_tag):
    characters.extract_description_timeline(g.chapter, character_tag)
    book_characters = characters.get_book_catalog(g.chapter)
    return render_template(
        "character_timeline_panel.html",
        chapter=g.chapter,
        characters=book_characters,
        starting_descriptions={
            tag: characters.character_description_at(record, g.chapter.number, -1, bookdir=g.chapter.bookdir)
            for tag, record in book_characters.items()
        },
    )


@bp.route("<character_tag>/timeline/<int:phrase_index>", methods=["DELETE"])
def delete_character_timeline_event(character_tag, phrase_index):
    event_chapter = _timeline_event_chapter(character_tag)
    if not characters.delete_description_timeline_event(event_chapter, character_tag, phrase_index):
        return "Appearance change not found.", 404
    return render_template(
        "character_timeline_panel.html",
        chapter=g.chapter, active_character=character_tag,
        timeline_message="Incorrect appearance change deleted.",
        characters=(book_characters := characters.get_book_catalog(g.chapter)),
        starting_descriptions={
            tag: characters.character_description_at(record, g.chapter.number, -1, bookdir=g.chapter.bookdir)
            for tag, record in book_characters.items()
        },
    )


# PUT /Malory/LeMorteDArthur_V01_B01/0001/characters/Ulfius/pronunciation_filter
@bp.route("<character_name>/pronunciation_filter", methods=["PUT"])
def htmx_pronunciation_filter(character_name):
    """
    Update the character's pronunciation filter.
    """
    character_dict = characters.get_book_character(g.chapter, character_name)
    if character_dict is None:
        return "Character not found.", 404

    pronunciation_filter = request.form.get("pronunciation_filter", 2000)
    try:
        pronunciation_filter = int(pronunciation_filter)
    except (TypeError, ValueError):
        return "Invalid pronunciation filter.", 400

    log.info(
        "Setting pronunciation_filter to %s for character %s",
        pronunciation_filter,
        character_name,
    )
    character_dict = _update_book_character(g.chapter, character_name, {
        "pronunciation_filter": pronunciation_filter})

    return htmx.character_pronunciation_widget(
        g.chapter, character_dict["tag"], pronunciation_filter
    )


@bp.post("<character_tag>/actions/simplify_description")
def simplify_description(character_tag):
    from .description_cleanup import simplify_description as clean_description

    character = characters.get_book_character(g.chapter, character_tag)
    if not character:
        return "Character not found.", 404
    original = character.get("description", "")
    source = request.form.get("description", original)
    if not isinstance(source, str) or not source.strip():
        return "Enter a character description to simplify.", 400
    try:
        description = clean_description(character.get("name", character_tag), source)
    except Exception:
        log.exception("Character description simplification failed", character_tag=character_tag)
        return "Unable to simplify the description. The existing description was kept.", 502
    # Reload after the model call so voice, aliases, and other concurrent edits
    # cannot be replaced by the earlier snapshot of the character record.
    current = characters.get_book_character(g.chapter, character_tag)
    if not current:
        return "Character not found.", 404
    if current.get("description", "") not in (original, source):
        return "The description changed while Simplify was running. Please try again.", 409
    _update_book_character(g.chapter, character_tag, {"description": description})
    return htmx.character_description_response(g.chapter, character_tag, description)


@bp.route("<character_name>/actions/condense_description", methods=["POST"])
def condense_description(character_name):
    """
    Condense the character's description.
    """
    character_dict = characters.get_book_character(g.chapter, character_name)
    if character_dict is None:
        return "Character not found.", 404
    existing_description = character_dict.get("description", "")

    if existing_description:
        description = characters.condense_description(existing_description)
        _update_book_character(g.chapter, character_name, {"description": description})
    else:
        description = ""

    return htmx.character_description_response(g.chapter, character_name, description)


# /L.%20Frank%20Baum/The%20Marvelous%20Land%20of%20Oz/0001/characters/Narrator/actions/generate_description
@bp.route("<character_tag>/actions/generate_description", methods=["POST"])
def generate_description(character_tag):
    """
    Extract a character description from matching passages across the book.
    """
    if characters.get_book_character(g.chapter, character_tag) is None:
        return "Character not found.", 404
    try:
        description = characters.generate_description(g.chapter, character_tag)
    except ValueError as exc:
        return escape(str(exc)), 400
    except Exception:
        log.exception('Character text extraction failed', character_tag=character_tag)
        return 'Unable to extract the description. Existing notes and design were kept.', 502
    return (htmx.character_description_response(g.chapter, character_tag, description)
            + htmx.character_design_panel(g.chapter, character_tag, oob=True))


@bp.post('<character_tag>/actions/update_visual_design')
def update_visual_design(character_tag):
    character = characters.get_book_character(g.chapter, character_tag)
    if character is None:
        return 'Character not found.', 404
    design = request.form.get('visual_design', '').strip()
    enabled = request.form.get('visual_design_enabled') == 'true'
    if enabled and not design:
        return 'Enter a visual design before using it for reference images.', 400
    character = characters.update_book_character(g.chapter, character_tag, {
        'attributes': {'visual_design': design, 'visual_design_enabled': enabled}})
    return htmx.character_design_panel(g.chapter, character_tag, character)


@bp.route("<character_tag>/actions/describe_from_image", methods=["POST"])
def describe_from_image(character_tag):
    """Augment the current field with visible details from the selected source."""
    from markupsafe import escape

    filename = request.form.get("source_image", "")
    if not filename:
        return "Choose a source image", 400
    existing = request.form.get("description")
    if existing is None:
        character = characters.get_character(g.chapter, character_tag)
        if not character:
            return "Character not found", 404
        existing = character.get("description", "")
    try:
        description = characters.augment_description_from_image(
            g.chapter, character_tag, filename, description=existing,
        )
    except FileNotFoundError:
        return "The selected source image is unavailable", 400
    except ValueError as error:
        return str(error), 400
    except (RuntimeError, TimeoutError) as error:
        return str(error), 502
    message = ("Description updated from the selected image." if description != existing.strip()
               else "No additional details to add from this image.")
    status = (f'<small id="{escape(character_tag)}_image_description_status" '
              f'data-image-description-status role="status" aria-live="polite" '
              f'hx-swap-oob="outerHTML">{message}</small>')
    return htmx.character_description_response(g.chapter, character_tag, description) + status


@bp.route("source_image/<path:filename>", methods=["GET"])
def character_source_image(filename):
    from PIL import Image, ImageOps
    from artifact_editor.images.source import source_image_path

    try:
        path = source_image_path(g.chapter, filename)
        height = request.args.get("height", 160, type=int)
        if height not in (160, 800):
            return "Invalid source image size", 400
        with Image.open(path) as original:
            preview = ImageOps.exif_transpose(original)
            preview.thumbnail((height, height))
            output = io.BytesIO()
            preview.save(output, format="PNG")
    except (ValueError, FileNotFoundError, OSError):
        return "Source image not found", 404
    output.seek(0)
    fingerprint = f"{path.stat().st_mtime_ns}-{path.stat().st_size}-{height}"
    return send_file(
        output, mimetype="image/png", etag=fingerprint, max_age=3600,
    )


@bp.route("<character_tag>/actions/source_images", methods=["GET"])
def character_source_images(character_tag):
    if not characters.get_character(g.chapter, character_tag):
        return "Character not found", 404
    return htmx.character_source_image_grid(g.chapter, character_tag)


@bp.route("<character_tag>/actions/fanciful_description", methods=["POST"])
def fanciful_description(character_tag):
    """
    Generate a fanciful description for the character loosely based on the entire chapter.
    """
    try:
        description = characters.fanciful_description(g.chapter, character_tag, request.form.get('description'))
    except ValueError as exc:
        return escape(str(exc)), 400

    return htmx.character_design_panel(g.chapter, character_tag)


# remove_voice_weights
@bp.route("<character_name>/actions/remove_voice_weights", methods=["POST"])
def remove_voice_weights(character_name):
    """
    Remove all voice weights for this character.
    """
    character_dict = characters.get_book_character(g.chapter, character_name)
    if character_dict is None:
        return "Character not found.", 404
    character_dict = _update_book_character(g.chapter, character_name, {"voices": []})

    return htmx.voice_blender(
        character_dict,
        character_name,
        get_chapterurl(
            g.chapter.config["author"],
            g.chapter.config["title"],
            g.chapter.config["number"],
        ),
        gender=character_dict.get("voice_gender", "all"),
        language=character_dict.get("voice_language", "all"),
        accent=character_dict.get("voice_accent", "all"),
    )


# /L.%20Frank%20Baum/The%20Marvelous%20Land%20of%20Oz/0001/characters/Narrator/actions/random_voice_weights
@bp.route("<character_name>/actions/random_voice_weights", methods=["POST"])
def randomize_voice_weights(character_name):
    """
    Randomize the voice weights for this character.
    """
    character_dict = characters.get_book_character(g.chapter, character_name)
    if character_dict is None:
        return "Character not found.", 404
    voice_rows = character_dict.get("voices", [])
    for voice in voice_rows:
        voice["strength"] = int(random.uniform(0, 100))
    character_dict = _update_book_character(g.chapter, character_name, {"voices": voice_rows})

    return htmx.voice_blender(
        g.chapter,
        character_dict,
        character_name,
    )


# http://localhost:5000/Aesop/Fables/0020/characters/The_Mouse/actions/update_name
@bp.route("<character_tag>/actions/update_name", methods=["POST"])
def set_name(character_tag):
    """
    Update the character's name.
    """
    character_dict = characters.get_book_character(g.chapter, character_tag)
    if character_dict is None:
        return "Character not found.", 404

    name = request.form.get("name", "").strip()
    # don't allow a blank name
    if name:
        try:
            character_dict = characters.rename_book_character(g.chapter, character_tag, name)
        except ValueError as error:
            return str(error), 409

    return htmx.character_data(g.chapter, character_dict)


# http://localhost:5000/Aesop/Fables/0020/characters/The_Frog/actions/update_description
@bp.route("<character_tag>/actions/has_voice", methods=["POST"])
def set_has_voice(character_tag):
    character = characters.get_book_character(g.chapter, character_tag)
    if character is None:
        return "Unknown character", 404
    character = _update_book_character(g.chapter, character_tag, {
        "attributes": {"has_voice": request.form.get("has_voice", "false").lower() == "true"}})
    return htmx.character_data(g.chapter, character)


@bp.post("<character_tag>/actions/is_visible")
def set_is_visible(character_tag):
    from artifact_editor.characters.narrator import narrator_is_character
    if character_tag == 'Narrator' and not narrator_is_character(g.chapter):
        return 'Enable Narrator is a character in the book settings first.', 400
    character = characters.get_book_character(g.chapter, character_tag)
    if character is None:
        return "Unknown character", 404
    character = _update_book_character(g.chapter, character_tag, {
        "attributes": {"is_visible": request.form.get('is_visible', 'false').lower() == 'true'}})
    return htmx.character_data(g.chapter, character)


@bp.route("<character_tag>/actions/update_description", methods=["POST"])
def update_character_description(character_tag):
    """
    Update the character's description.
    """
    character_dict = characters.get_book_character(g.chapter, character_tag)
    if character_dict is None:
        return "Character not found.", 404

    description = request.form.get("description", "").strip()

    character_dict = _update_book_character(g.chapter, character_tag, {"description": description})

    return htmx.character_data(g.chapter, character_dict)


# /H.%20P.%20Lovecraft/Cool%20Air/0001/characters/Mechanic/actions/update_gender
@bp.route("<character_tag>/actions/update_gender", methods=["POST"])
def set_gender(character_tag: str):
    """
    Update the character's gender.
    """
    character_dict = characters.get_book_character(g.chapter, character_tag)
    if character_dict is None:
        return "Character not found.", 404

    gender = request.form.get("gender", "").strip()

    if gender:
        character_dict = _update_book_character(g.chapter, character_tag, {"gender": gender})

    return htmx.character_data(g.chapter, character_dict)


@bp.route("<character_tag>/actions/generate_gender_and_age", methods=["POST"])
def generate_gender_and_age(character_tag: str):
    """Infer and save the character's gender and age from the chapter text."""
    character_dict = characters.generate_gender_and_age(g.chapter, character_tag)
    if character_dict is None:
        return "Character not found", 404
    return htmx.character_data(g.chapter, character_dict)


# http://localhost:5000/Aesop/Fables/0020/characters/The_Frog/actions/update_tts_engine
@bp.route("<character_tag>/actions/update_tts_engine", methods=["POST"])
def update_tts_engine(character_tag: str):
    """
    Update the character's TTS engine.
    """
    character_dict = characters.get_book_character(g.chapter, character_tag)
    if character_dict is None:
        return "Character not found.", 404

    tts_engine = request.form.get("tts_engine", "").strip()

    from artifact_editor.characters.jobs import set_voice
    try:
        character_dict = set_voice(g.chapter, character_tag, tts_engine)
    except ValueError:
        pass

    return htmx.character_data(g.chapter, character_dict), 200, {"HX-Trigger-After-Settle": "voiceAssignmentsChanged"}


@bp.route("<character_tag>/actions/tts_engine_options")
def tts_engine_options(character_tag):
    return htmx.tts_engine_selector(g.chapter, characters.get_character(g.chapter, character_tag), character_tag)


@bp.route("<character_tag>/actions/update_tts_setting", methods=["POST"])
def update_tts_setting(character_tag: str):
    """Persist a validated per-character speech provider setting."""
    character_dict = characters.get_book_character(g.chapter, character_tag)
    if character_dict is None:
        return "Character not found.", 404
    field = request.form.get("field", "").strip()
    allowed = {"elevenlabs_voice_id": 128, "elevenlabs_model_id": 128}
    if field not in allowed:
        return "Unknown speech setting.", 400
    value = request.form.get("value", "").strip()
    if len(value) > allowed[field] or any(ord(char) < 32 for char in value):
        return "Invalid speech setting.", 400
    if field == "elevenlabs_voice_id" and value and not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        return "Invalid ElevenLabs voice ID.", 400
    if field == "elevenlabs_model_id" and value and not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        return "Invalid ElevenLabs model ID.", 400
    character_dict = _update_book_character(g.chapter, character_tag, {field: value or None})
    return htmx.character_data(g.chapter, character_dict), 200, {"HX-Trigger-After-Settle": "voiceAssignmentsChanged"}


@bp.route("<character_tag>/actions/elevenlabs_voices", methods=["GET"])
def elevenlabs_voices(character_tag: str):
    """Load voices visible to the configured ElevenLabs account."""
    from artifact_editor.tts.elevenlabs import list_voices

    try:
        available_voices = list_voices()
    except (ValueError, RuntimeError) as error:
        return f'<wa-input label="ElevenLabs voices" value="{escape(str(error))}" readonly></wa-input>'

    from artifact_editor.characters.voice_usage import assignments, usage_label
    usage = assignments(g.chapter)
    selected = characters.get_character(g.chapter, character_tag).get("elevenlabs_voice_id", "")
    options = ['<wa-option value="">Choose a voice</wa-option>']
    for voice in available_voices:
        voice_id = escape(voice["voice_id"])
        name = escape(voice["name"])
        category = escape(voice["category"] or "account")
        label = f"{name} · {category}{escape(usage_label(usage, 'elevenlabs:' + voice['voice_id'], character_tag))}"
        is_selected = " selected" if voice["voice_id"] == selected else ""
        options.append(f'<wa-option value="{voice_id}"{is_selected}>{label}</wa-option>')
    update_url = url_for(
        "library.book.chapter.characters.update_tts_setting",
        **g.chapter.kwargs, character_tag=character_tag,
    )
    selected = escape(str(selected))
    return f'''<wa-select label="ElevenLabs voice" value="{selected}"
        hx-post="{update_url}" hx-trigger="change delay:300ms"
        hx-vals='js:{{"field":"elevenlabs_voice_id","value":this.value}}'
        hx-target="#character_{character_tag}" hx-swap="outerHTML">
        {"".join(options)}
    </wa-select>'''


# http://localhost:5000/H.%20P.%20Lovecraft/Cool%20Air/0001/characters/Esteban_Herrero/actions/update_age
@bp.route("<character_tag>/actions/update_age", methods=["POST"])
def set_age(character_tag):
    """
    Update the character's age.
    """
    character_dict = characters.get_book_character(g.chapter, character_tag)
    if character_dict is None:
        return "Character not found.", 404

    age = request.form.get("age", "").strip()

    if age:
        character_dict = _update_book_character(g.chapter, character_tag, {"age": age})

    return htmx.character_data(g.chapter, character_dict)


@bp.route("<character_tag>", methods=["DELETE"])
def delete_character(character_tag):
    from artifact_editor.characters.deletion import delete_book_character
    if not delete_book_character(g.chapter, character_tag):
        return "Character not found.", 404
    catalog = characters.get_book_catalog(g.chapter)
    return '<div id="character_cards">' + htmx.all_character_cards(g.chapter, catalog) + '</div>'


@bp.route("/", methods=["POST"])
def add_character():
    """
    Add a new book character explicitly.
    """

    all_characters = characters.get_book_catalog(g.chapter)

    # get the name of the new character
    character_name = request.form.get("name", "").strip()

    if not character_name:
        return "Character name is required", 400

    existing_tag = characters.resolve_character_tag(all_characters, character_name)
    if existing_tag:
        return base(embedded=True, extraction_message=f'{character_name} already belongs to {all_characters[existing_tag]["name"]}.')

    # ensure the character name is unique
    if character_name in all_characters:
        return f"Character '{character_name}' already exists", 400

    log.info("Creating new character %s in chapter %s", character_name, g.chapter)
    character_tag = characters.name_to_tag(character_name)
    try:
        characters.create_book_character(g.chapter, character_name, {
            "name": character_name,
            "description": request.form.get("description", ""),
            "tts_engine": request.form.get("tts_engine") or "kokoro",
            "tag": character_tag, "voices": [],
        })
    except ValueError as error:
        return str(error), 400

    log.info("Added new character %s to chapter %s", character_name, g.chapter)

    if request.headers.get("HX-Request"):
        return base(embedded=True)

    return redirect(
        url_for("library.book.chapter.characters.base")
    )


@bp.route("<character_tag>/voice", methods=["POST"])
def add_voice_to_blend(character_tag):
    """
    Add a new voice to the character voice blender.
    """
    chapter = g.chapter

    log.info("Looking for character %s in chapter %s", character_tag, chapter)
    character_dict = characters.get_book_character(chapter, character_tag)
    if character_dict is None:
        return "Character not found.", 404

    log.info("Character is %s", character_dict)
    # get the voice from the form
    voice_id = request.form.get("voice", "").strip()
    voices_by_id = {
        voice["id"]: voice for voice in voices.KOKORO_VOICES.values()
    }
    if not voice_id:
        return "Voice ID is required", 400

    if voice_id == "all":
        voice_ids = htmx.matching_voice_ids(chapter, character_dict)
    elif voice_id in voices_by_id:
        voice_ids = [voice_id]
    else:
        return f"Voice '{voice_id}' not found", 400

    for voice_id in voice_ids:
        voice = voices_by_id[voice_id]
        log.info("Adding voice %s to character %s", voice_id, character_tag)
        character_dict.setdefault("voices", []).append(
            {
                "id": voice["id"],
                "name": voice["name"],
                "strength": 50,
            }
        )
    character_dict = _update_book_character(chapter, character_tag, {"voices": character_dict.get("voices", [])})

    # Refresh the whole character card so controls outside the voice panel
    # reflect the newly populated blend without a page reload.
    return htmx.character_data(chapter, character_dict)


# /Aesop/Fables/0018/characters/The_Woman/add_effect
@bp.route("<character_tag>/add_effect", methods=["POST"])
def htmx_add_effect_to_character(character_tag):
    chapter = g.chapter

    log.info("Looking for character %s in chapter %s", character_tag, chapter)
    character_dict = characters.get_character(chapter, character_tag)

    log.info("Character is %s", character_dict)

    effect_key = request.form.get("effect", "").strip()
    if not effect_key:
        return "Effect key is required", 400

    if "effects" not in character_dict:
        character_dict["effects"] = {}

    if effect_key not in character_dict["effects"]:
        # default config for any effect == empty dict
        # we rely on the effect to fill in defaults as needed.
        # when we request the config widgets.
        character_dict["effects"][effect_key] = {}

    # Default the voice filter to the character's gender when it is known.
    default_voice_gender = character_dict.get("gender")
    if default_voice_gender not in {"male", "female"}:
        default_voice_gender = "all"
    character_dict["voice_gender"] = character_dict.get("voice_gender", default_voice_gender)
    default_voice_language = str(chapter.language).lower()
    available_languages = {
        voice["language"] for voice in voices.KOKORO_VOICES.values()
    }
    if default_voice_language not in available_languages:
        default_voice_language = "all"
    character_dict["voice_language"] = character_dict.get(
        "voice_language", default_voice_language
    )
    character_dict["voice_accent"] = character_dict.get("voice_accent", "all")

    log.info(f"Saving as {character_dict=}")
    characters.save_character(chapter, character_tag, character_dict)

    return htmx.get_character_effects(chapter, character_tag, character_dict)


# /Aesop/Fables/0018/characters/The_Woman/effect/pitch_shift
@bp.route("<character_name>/effect/<effect_key>", methods=["PUT"])
def htmx_update_effect_config(character_name, effect_key):
    """
    Generic handler for updating effect configurations.
    """
    chapter = g.chapter

    log.info("Looking for character %s in chapter %s", character_name, chapter)
    char = characters.get_character(chapter, character_name)

    log.info("Character is %s", char)

    # update the effect config with all form values except effect_key
    effect_cls = audio_effects.registry.get_effect(effect_key)

    effect_config = {}
    for key in effect_cls().get_configuration_keys():
        effect_config[key] = request.form.get(key, effect_config.get(key))

    char["effects"][effect_key] = effect_config

    characters.save_character(chapter, character_name, char)

    return htmx.get_character_effects(chapter, character_name, char)


@bp.route("<character_tag>/audio", methods=["POST"])
def create_audio_sample(character_tag):
    chapter = g.chapter
    log.info("Looking for character %s in chapter %s", character_tag, chapter)

    sample_sentence = request.form.get("sample_sentence", "").strip()
    character = characters.get_character(chapter, character_tag)
    if character is None:
        return "Character not found", 404
    log.info("Character is %s", character)

    try:
        filename = characters.generate_sample_audio(
            chapter,
            character_tag,
            sample_sentence=sample_sentence,
            effects=character.get("effects", {}),
        )
    except ValueError as error:
        return str(error), 400
    except RuntimeError as error:
        return str(error), 502
    if filename is None:
        return "Character has no configured voices", 400

    log.info("Generated audio for %s: %s", character_tag, filename)

    audio_src = url_for(
        "library.book.chapter.characters.sample_audio",
        character_tag=character_tag,
        filename=filename,
        **g.chapter.kwargs,
    )

    return (
        f"""<source
            src="{audio_src}"
            type="audio/wav"></source>""",
        200,
    )


@bp.route("<character_tag>/audio/random-phrase")
def random_sample_phrase(character_tag):
    from artifact_editor.characters.sample_phrases import random_character_phrase
    current = request.args.get('sample_sentence', '')
    text = random_character_phrase(g.chapter, character_tag, current)
    hint = '' if text else 'No spoken phrases found for this character in the book.'
    return htmx.sample_textarea(character_tag, text or current, hint), 200, {'Cache-Control': 'no-store'}


@bp.route("<character_tag>/audio/recorded-preview")
def recorded_audio_preview(character_tag):
    """Load an existing recorded passage, never queue speech generation."""
    from artifact_editor.characters.audio import recorded_preview
    try:
        filename = recorded_preview(g.chapter, character_tag)
    except ValueError as error:
        return f'<p>{escape(str(error))}</p>', 200, {'Cache-Control': 'no-store'}
    audio_src = url_for(
        'library.book.chapter.characters.sample_audio',
        character_tag=character_tag, filename=filename, **g.chapter.kwargs,
    )
    return (f'<audio id="{escape(character_tag)}_audio_player" controls preload="metadata" '
            f'src="{escape(audio_src)}"></audio>', 200, {'Cache-Control': 'no-store'})


# /W.%20W.%20Jacobs/The%20Monkeys%20Paw/0001/characters/Narrator/sample/tmp9we8f2ek.wav
@bp.route("<character_tag>/sample/<filename>")
def sample_audio(character_tag, filename):
    """
    Serve the sample audio file for the character.
    """
    # ensure the filename is safe
    safe_filename = os.path.basename(filename)

    # serve the file from the characters/sample directory
    # W. W. Jacobs/The Monkeys Paw/chapter/0001/audio_temp_cache/tmp9kktq12s.wav
    cachedir = os.path.join(
        const.LIBRARY_DIR,
        g.chapter.chapterdir,
        "audio_temp_cache"
    )
    log.info(
        "Serving sample audio for %s: %s %s", character_tag, cachedir, safe_filename
    )
    return send_from_directory(
        cachedir,
        safe_filename,
        as_attachment=False,
        mimetype="audio/wav"
    )


# /W.%20W.%20Jacobs/The%20Monkeys%20Paw/0001/characters/Narrator/af_sarah/set_voice_strength
@bp.route("<character_tag>/<voice_id>/set_voice_strength", methods=["PUT"])
def voice_set_strength(character_tag, voice_id):
    """
    Set the strength of a voice in the character's voice blender.
    """
    log.info("Looking for character %s in chapter %s", character_tag, g.chapter)
    char = characters.get_character(g.chapter, character_tag)

    log.info("Character is %s", char)

    # get the strengths from the form
    all_voices = char.get("voices", [])
    voices_by_id = {v["id"]: v for v in all_voices}

    strength = request.form[voice_id].strip()

    for key in request.form:
        if key in voices.KOKORO_VOICES:
            # overwrite or create new
            voices_by_id[key] = {
                "id": key,
                "name": voices.KOKORO_VOICES[key]["name"],
                "strength": int(request.form[key].strip()),
            }

    char["voices"] = list(voices_by_id.values())

    # save the updated character
    characters.save_character(g.chapter, character_tag, char)

    # carry through the filters so the UX is not annoying.
    return htmx.single_voice_mixer(
        character_tag,
        voice_id,
        voices.KOKORO_VOICES[voice_id]["name"],
        strength,
        g.chapter,
    ), 200


@bp.route("<character_name>/drift_resolution", methods=["POST"])
def drift_resolution(character_name=""):
    """
    A change was made to the value of this field.  As a result, we need to
    rebuild the language, accent and voices selection fields to take
    the new value of this field into account.
    """
    chapter = g.chapter

    rename_to = request.form.get("rename_to", "").strip()

    character = characters.get_book_character(chapter, rename_to) if rename_to else None

    if character:
        for phrase in chapter.get_xml().find_all("phrase"):
            if phrase.get("speaker") == character_name:
                phrase["speaker"] = character["tag"]
                phrase["speaker_source"] = "manual"
        chapter.save_phrases()

    all_characters = characters.get_book_catalog(chapter)

    unattached_speakers = set()
    for phrase in chapter.get_xml().find_all("phrase"):
        speaker = phrase.get("speaker")
        if speaker and characters.resolve_character_tag(all_characters, speaker) is None:
            unattached_speakers.add(speaker)

    return render_template(
        "character_drift_resolution.html",
        unattached_speakers=unattached_speakers,
        chapterurl=get_chapterurl(chapter.author.name, chapter.title, chapter.number),
        characters=all_characters,
    )


@bp.route("<character_tag>/voice/set_gender", methods=["POST"])
def voice_set_gender(character_tag=""):
    """
    A change was made to the value of this field.  As a result, we need to
    rebuild the language, accent and voices selection fields to take
    the new value of this field into account.
    """
    chapter = g.chapter

    character = characters.get_character(chapter, character_tag)
    character["voice_gender"] = request.form.get("gender", "all")
    characters.save_character(chapter, character_tag, character)

    return htmx.voice_blender(
        chapter,
        character,
        character_tag,
    )


@bp.route("<character_tag>/actions/language_filter", methods=["POST"])
def voice_set_language(character_tag=""):
    """
    A change was made to the value of this field.  As a result, we need to
    rebuild the language, accent and voices selection fields to take
    the new value of this field into account.
    """
    chapter = g.chapter

    character = characters.get_character(chapter, character_tag)
    character["voice_language"] = request.form.get("language", "all")
    characters.save_character(chapter, character_tag, character)

    # the version of htmx.voice_blender() that only includes the selected language
    return htmx.voice_blender(
        chapter,
        character,
        character_tag,
    )


@bp.route("<character_tag>/actions/accent_filter", methods=["POST"])
def voice_set_accent(character_tag=""):
    """
    A change was made to the value of this field.  As a result, we need to
    rebuild the language, accent and voices selection fields to take
    the new value of this field into account.
    """
    chapter = g.chapter

    character = characters.get_character(chapter, character_tag)
    character["voice_accent"] = request.form.get("accent", "all")
    characters.save_character(chapter, character_tag, character)

    # the version of htmx.voice_blender() that only includes the selected gender
    return htmx.voice_blender(
        chapter,
        character,
        character_tag,
    )


@bp.route("<character_tag>/regenerate")
def regenerate_headshot(character_tag):
    chapter = g.chapter
    characters.draw_headshot(chapter, character_tag, force=True)
    character_dict = characters.get_character(chapter, character_tag)
    return htmx.headshot(character_dict, chapter, character_tag), 200


@bp.get("<character_tag>/reference.png")
def reference_image(character_tag):
    """Serve the original, including chapter-specific artwork, for editing."""
    from .references import reference_image_file
    path = reference_image_file(os.path.join(const.LIBRARY_DIR, g.chapter.chapterdir), character_tag)
    if path is None:
        abort(404)
    return send_from_directory(str(path.parent), path.name)


@bp.get("<character_tag>/headshot.png")
def headshot(character_tag):
    """Use the same identity as the book's Characters tab in every timeline."""
    from PIL import Image, ImageOps
    from .portraits import portrait_crop
    from .references import reference_image_file

    # book.views.characters_panel resolves the book reference through chapter 1.
    directory = os.path.join(const.LIBRARY_DIR, g.chapter.bookdir, "chapter", "0001")
    path = reference_image_file(directory, character_tag)
    if path is None:
        abort(404)
    try:
        with Image.open(path) as original:
            output = io.BytesIO()
            thumbnail = ImageOps.fit(portrait_crop(original), (160, 160), Image.Resampling.LANCZOS)
            thumbnail.save(output, format="PNG")
    except OSError:
        abort(404)
    output.seek(0)
    return send_file(output, mimetype="image/png", etag=hashlib.sha256(output.getbuffer()).hexdigest())


@bp.route('/extract', methods=['POST'])
def extract():
    try:
        count = characters.extract_characters(g.chapter)
        message = f'Added {count} new character' + ('s.' if count != 1 else '.')
    except (RuntimeError, TimeoutError) as exc:
        from artifact_editor.generation_feedback import generation_failure_message
        message = generation_failure_message(exc)
    except ValueError as exc:
        message = str(exc)
    return base(embedded=True, extraction_message=message)


@bp.route('/<character_tag>/aliases', methods=['POST'])
def aliases(character_tag):
    try:
        characters.set_aliases(g.chapter, character_tag, request.form.get('aliases', '').splitlines())
        return 'Aliases saved.'
    except ValueError as exc:
        return str(exc)


@bp.route('/<character_tag>/merge', methods=['POST'])
def merge(character_tag):
    try:
        characters.merge_characters(g.chapter, character_tag, request.form.get('target_tag', ''))
        message = 'Characters merged. Names retained as aliases and references updated.'
    except ValueError as exc:
        message = str(exc)
    return base(embedded=True, extraction_message=message)


@bp.route('/<character_tag>/workflow')
def open_workflow(character_tag):
    from artifact_editor.reference_images import open_reference_workflow
    catalog = characters.get_book_catalog(g.chapter)
    character = catalog.get(character_tag)
    if character is None:
        return 'Character not found', 404
    try:
        from .text_description import reference_description
        description = request.args.get('description', character.get('description', '')).strip()
        if character.get('visual_design_enabled') is True and character.get('visual_design', '').strip():
            description = reference_description({**character.as_dict(), 'description': description})
        return redirect(open_reference_workflow(
            'characters', description, chapter=g.chapter,
            character_tag=character_tag if request.args.get('lora_enabled') == 'true' else None,
        ))
    except ValueError as exc:
        return str(exc), 400


@bp.route("<character_tag>/actions/regenerate_audio", methods=["POST"])
def regenerate_audio(character_tag):
    """Queue all of this book character's speech with the current voice."""
    import uuid
    import redis
    from artifact_editor.characters.jobs import enqueue_audio_regeneration

    chapter = g.chapter
    record = characters.get_character(chapter, character_tag)
    if not record:
        return "Character not found", 404
    try:
        nonce = uuid.UUID(request.form.get("nonce", "")).hex
    except (ValueError, AttributeError):
        return "Invalid submission nonce", 400
    tag = record['tag']
    client = redis.Redis(host=os.environ.get("REDIS_HOST", "redis"), decode_responses=True)
    try:
        try:
            enqueue_audio_regeneration(client, chapter, record, nonce)
        except RuntimeError as exc:
            return htmx.regenerate_audio_control(chapter, tag, str(exc))
    finally:
        client.close()
    return htmx.regenerate_audio_control(chapter, tag,
        "Queued for all chapters. Progress appears in the CPU task queue. Rebuild videos when complete.")


@bp.get('/<character_tag>/minimax-reference.png')
def minimax_reference_sheet(character_tag):
    from pathlib import Path
    character = characters.get_book_character(g.chapter, character_tag)
    if character is None:
        abort(404)
    field = 'minimax_portrait_sheet' if request.args.get('portrait') == '1' else 'minimax_reference_sheet'
    relative = character.get(field)
    if not relative:
        abort(404)
    root = (Path(const.LIBRARY_DIR) / g.chapter.bookdir).resolve()
    path = (root / relative).resolve()
    if not path.is_relative_to(root / 'characters' / 'minimax') or not path.is_file():
        abort(404)
    return send_file(path, mimetype='image/png')


@bp.get('/<character_tag>/lora/adapters/<filename>/sample.png')
def character_lora_sample(character_tag, filename):
    """An image rendered with one of this character's adapters."""
    from . import adapters
    if characters.get_book_character(g.chapter, character_tag) is None:
        abort(404)
    try:
        adapters.require(g.chapter, character_tag, filename)
    except ValueError:
        abort(404)
    path = adapters.sample_path(g.chapter, character_tag, filename, sheet=request.args.get('sheet') == '1')
    if path is None:
        abort(404)
    return send_file(path, mimetype='image/png', max_age=0)


@bp.delete('/<character_tag>/lora/images/<path:filename>')
def delete_character_lora_image(character_tag, filename):
    """Delete only a review candidate owned by this character."""
    from . import loras
    from artifact_editor.images.source import source_image_path
    character = characters.get_book_character(g.chapter, character_tag)
    if character is None:
        abort(404)
    if filename not in loras.candidates(g.chapter, character_tag):
        return {'error': 'Choose an image belonging to this character.'}, 404
    try:
        source_image_path(g.chapter, filename).unlink()
    except (ValueError, FileNotFoundError) as exc:
        return {'error': str(exc)}, 404
    from . import lora_dataset
    try:
        status = lora_dataset.ensure(g.chapter, character_tag, retry=True) if lora_dataset.configured(character) else {'state': 'idle'}
    except (ValueError, FileNotFoundError) as exc:
        status = {'state': 'failed', 'message': str(exc)}
    lora_dataset.notify(g.chapter, character_tag)
    return {'deleted': filename, 'generation': status}


@bp.get('/<character_tag>/lora/portrait.png')
def training_portrait(character_tag):
    from .loras import training_portrait_path
    path = training_portrait_path(g.chapter, character_tag)
    return send_from_directory(str(path.parent), path.name)


@bp.route('/<character_tag>/lora', methods=['GET', 'POST'])
def character_lora(character_tag):
    """Review identities and train a book-owned character adapter."""
    from pathlib import Path
    from uuid import uuid4
    from . import loras, lora_dataset
    from .text_description import reference_description
    from artifact_editor.images.source import source_images, source_image_path
    from artifact_editor.book import lora_wizard
    character = characters.get_book_character(g.chapter, character_tag)
    if character is None:
        abort(404)
    error = None
    job_id = request.args.get('job', '')
    if request.method == 'GET' and request.args.get('job_status') == '1':
        from artifact_editor.book.lora_live import character_snapshot
        return character_snapshot(g.chapter, character_tag), 200, {'Cache-Control': 'no-store'}
    try:
        if request.method == 'POST':
            action = request.form.get('action')
            if action in ('set_size', 'fill_missing', 'generate'):
                if action == 'set_size' or not lora_dataset.configured(character):
                    target = int(request.form.get('size', request.form.get('count', '30')))
                    if target not in lora_dataset.SIZES:
                        raise ValueError('Choose a LoRA Size from 5 to 50 in steps of 5.')
                    characters.update_book_character(g.chapter, character_tag,
                        {'attributes': {'krea2_lora_size': target}})
                status = lora_dataset.ensure(g.chapter, character_tag, retry=action != 'fill_missing')
                lora_dataset.notify(g.chapter, character_tag)
                return status
            if action == 'minimax_sheet':
                from .reference_sheets import queue_sheet
                from artifact_editor.book import lora_training
                from pathlib import Path
                adapter = character.get('krea2_lora')
                draft_path = next((path for path in (Path(const.LIBRARY_DIR) / g.chapter.bookdir / 'lora_training').glob('*/draft.json')
                    if json.loads(path.read_text()).get('filename') == adapter
                    and json.loads(path.read_text()).get('character_tag') == character_tag), None)
                if draft_path is None:
                    raise ValueError('Complete a character LoRA before generating the MiniMax sheet.')
                with lora_training.locked(g.chapter, draft_path.parent.name):
                    draft = lora_wizard.load(g.chapter, draft_path.parent.name)
                    queue_sheet(g.chapter, draft)
                    lora_wizard.save(g.chapter, draft)
                return redirect(url_for('.character_lora', **g.chapter.kwargs, character_tag=character_tag))
            if action == 'reset_training_portrait':
                loras.training_portrait_path(g.chapter, character_tag).unlink(missing_ok=True)
                return redirect(url_for('.character_lora', **g.chapter.kwargs, character_tag=character_tag))
            if action in ('choose', 'choose_training_portrait'):
                filename = request.form.get('reference', '')
                if filename not in loras.candidates(g.chapter, character_tag):
                    raise ValueError('Choose an image belonging to this character.')
                selected = source_image_path(g.chapter, filename)
                if action == 'choose_training_portrait':
                    loras.save_training_portrait(g.chapter, character_tag, selected)
                    return redirect(url_for('.character_lora', **g.chapter.kwargs, character_tag=character_tag))
                root = Path(const.LIBRARY_DIR) / g.chapter.bookdir
                from filelock import FileLock
                with FileLock(str(root / '.character-references.lock')):
                    destinations = {root / 'characters' / (character_tag + '.png'),
                                    Path(const.LIBRARY_DIR) / g.chapter.chapterdir / 'characters' / (character_tag + '.png')}
                    destinations.update((root / 'chapter').glob('*/characters/' + character_tag + '.png'))
                    for destination in destinations:
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(selected, destination)
                    characters.register_character_reference(g.chapter, character_tag,
                                                             root / 'characters' / (character_tag + '.png'))
                return redirect(url_for('.character_lora', **g.chapter.kwargs, character_tag=character_tag))
            if action == 'train':
                from werkzeug.datastructures import MultiDict
                selected = list(dict.fromkeys(request.form.getlist('source_images')))
                if not 5 <= len(selected) <= lora_wizard.MAX_TRAINING_IMAGES:
                    raise ValueError('Choose 5–50 reviewed images of this character before training.')
                available = set(loras.candidates(g.chapter, character_tag))
                if any(filename not in available for filename in selected):
                    raise ValueError('A selected image is unavailable.')
                trigger = 'ba_char_' + uuid4().hex[:16]
                draft = lora_wizard.create(g.chapter, {
                    'name': character.get('name', character_tag) + ' · Krea 2',
                    'concept': reference_description(character) or character.get('name', character_tag),
                    'trigger': trigger, 'character_tag': character_tag})
                form = MultiDict([('source_images', filename) for filename in selected]
                                 + [('characters_' + filename, character_tag) for filename in selected])
                lora_wizard.update(g.chapter, draft, 2, form, characters.get_book_catalog(g.chapter))
                from artifact_editor.book import lora_captioning
                lora_captioning.enqueue(g.chapter, draft['id'])
                return redirect(url_for('library.book.lora_creation_wizard',
                                        author=g.chapter.author.name, title=g.chapter.title, draft=draft['id'], step=3))
            if action in ('delete_adapter', 'adapter_sample'):
                from . import adapters
                filename = request.form.get('adapter', '')
                if action == 'delete_adapter':
                    adapters.delete(g.chapter, character_tag, filename)
                else:
                    adapters.queue_sample(g.chapter, character_tag, filename)
                return redirect(url_for('.character_lora', **g.chapter.kwargs, character_tag=character_tag) + '#active-lora')
            if action == 'adapter':
                filename = request.form.get('adapter', '')
                from artifact_editor.loras import catalog
                allowed = {item['filename'] for item in catalog('krea2')
                           if item.get('bookdir') == str(g.chapter.bookdir) and item.get('character_tag') == character_tag}
                if filename and filename not in allowed:
                    raise ValueError('Choose a completed adapter for this character.')
                characters.update_book_character(g.chapter, character_tag, {'attributes': {'krea2_lora': filename}})
                return redirect(url_for('.character_lora', **g.chapter.kwargs, character_tag=character_tag))
            raise ValueError('Unknown character image action.')
    except (ValueError, FileNotFoundError) as exc:
        if request.form.get('action') in ('set_size', 'fill_missing', 'generate'):
            return {'error': str(exc)}, 400
        error = str(exc)
    from artifact_editor.loras import catalog
    drafts = []
    for path in (Path(const.LIBRARY_DIR) / g.chapter.bookdir / 'lora_training').glob('*/draft.json'):
        draft = json.loads(path.read_text())
        if draft.get('character_tag') == character_tag:
            drafts.append(draft)
    training_dates = {
        draft['filename']: datetime.fromtimestamp(draft['completed_at'], timezone.utc).strftime('%Y-%m-%d %H:%M UTC')
        for draft in drafts if draft.get('filename') and draft.get('completed_at')
    }
    portrait = loras.training_portrait_path(g.chapter, character_tag)
    from .adapters import entries as adapter_entries
    return render_template('character_lora.html', training_dates=training_dates, chapter=g.chapter, author=g.chapter.author,
                           portrait_version=portrait.stat().st_mtime_ns if portrait.is_file() else None,
                           title=g.chapter.title, section='characters', character=character,
                           character_tag=character_tag, images=lora_dataset.images(g.chapter, character_tag, character),
                           generated=set(loras.candidates(g.chapter, character_tag)),
                           adapters=adapter_entries(g.chapter, character_tag, character),
                           drafts=drafts, error=error, job_id=job_id, dataset_size=lora_dataset.size(character),
                           dataset_configured=lora_dataset.configured(character))
