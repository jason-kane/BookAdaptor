from artifact_editor.websocket_url import websocket_url
from artifact_editor.tools import (
    generic_button,
)
from flask import (
    render_template,
    url_for,
)
import const
import logger
import os
from markupsafe import escape

from .chapter import Chapter

log = logger.log(__name__)



def import_button(chapter: Chapter):
    import json
    import uuid

    from .import_state import split_fingerprint
    from .workflow import prerequisite_message
    controls = []
    for action, label, button_id in (
        ('chapter_split_phrases', 'Split into phrases', 'split_phrases_btn'),
        ('chapter_import', 'Import phrases', 'import_btn'),
    ):
        job_id = uuid.uuid4().hex
        reason = ('Phrases are already split. Use Remove all Phrases to split again.'
                  if action == 'chapter_split_phrases' and split_fingerprint(chapter)
                  else prerequisite_message(chapter, action))
        disabled = ' disabled' if reason else ''
        tooltip = f' title="{escape(reason)}"' if reason else ''
        task = escape(json.dumps({
            "action": action, "job_id": job_id,
            "author": chapter.author.name, "title": chapter.title,
            "chapter_number": chapter.number, "language": chapter.language,
        }))
        controls.append(f"""<div class="wa-stack" hx-ext="ws" ws-connect="{websocket_url()}"
        data-chapter-import="{job_id}">
        <wa-button id="{button_id}" ws-send hx-trigger="click" hx-vals='{task}'
            data-workflow-action="{action}"{disabled}{tooltip}
            variant="neutral" appearance="accent" size="medium">{label}</wa-button>
        <div id="video-progress-{job_id}" role="status" aria-live="polite"></div>
    </div>""")
    return ''.join(controls) + f"""<wa-button variant="danger" appearance="accent"
        hx-post="{url_for('library.book.chapter.remove_all_phrases', **chapter.kwargs)}"
        hx-swap="none" hx-disabled-elt="this">Remove all Phrases</wa-button>"""



def generate_missing_metadata_button(chapter: Chapter):
    return missing_asset_button(chapter, "chapter_missing_metadata", "Add Missing Metadata")


def director_review_button(chapter: Chapter):
    return (f'<a href="{url_for("library.book.chapter.director_review", **chapter.kwargs)}">Director</a>'
            + missing_asset_button(chapter, "chapter_director_rebuild", "Rebuild Director Changes"))



def time_align_button(chapter: Chapter):
    import json
    import uuid

    job_id = uuid.uuid4().hex
    from .workflow import prerequisite_message
    reason = prerequisite_message(chapter, "textoviva_time_align")
    disabled = ' disabled' if reason else ''
    tooltip = f' title="{escape(reason)}"' if reason else ''
    task = escape(json.dumps({
        "action": "textoviva_time_align", "job_id": job_id,
        "author": chapter.author.name, "title": chapter.title,
        "chapter_number": chapter.number, "language": chapter.language,
    }))
    return f"""<div class="wa-stack" hx-ext="ws" ws-connect="{websocket_url()}" data-workflow-control{tooltip}>
        <wa-button ws-send hx-trigger="click" hx-vals='{task}'
            variant="neutral" appearance="accent" size="medium" data-workflow-action="textoviva_time_align"{disabled}{tooltip}>Time Align</wa-button>
        <div id="video-progress-{job_id}" role="status" aria-live="polite"></div>
    </div>"""


def generate_missing_scenes_button(chapter):
    return missing_asset_button(chapter, "chapter_missing_scenes", "Add Missing Scenes")


def generate_missing_images_button(chapter):
    return missing_asset_button(chapter, "chapter_missing_images", "Add Missing Images")


def generate_missing_animation_button(chapter):
    return missing_asset_button(
        chapter,
        "chapter_missing_animations",
        "Add Missing Animations",
        thumbnail_image_index=first_missing_animation_index(chapter),
    )


def first_missing_animation_index(chapter):
    """Return the first image the missing-animation job is likely to process."""
    from artifact_editor.images.animation_source import animation_frame_count
    from artifact_editor.chapter.timeline import image_timings

    timings = image_timings(chapter.get_xml())
    for image in chapter.images():
        if image.get("do_not_animate") == "1":
            continue
        image_index = int(image["index"])
        paragraph = image.find_parent("paragraph")
        if paragraph is None:
            continue
        paragraph_dir = os.path.join(
            const.LIBRARY_DIR,
            chapter.get_paragraph_dir(int(paragraph["index"])),
        )
        frame_count = animation_frame_count(image, paragraph_dir, const.FPS)
        required = int(
            timings.get(str(image_index), {}).get("frames", image.attrs.get("frames", 0))
        )
        if frame_count is None or frame_count < required:
            return image_index
    return None


def generate_missing_characters_button(chapter):
    return missing_asset_button(chapter, "chapter_missing_characters", "Add Missing Characters")


def generate_missing_props_button(chapter):
    return missing_asset_button(chapter, "chapter_missing_props", "Add Missing Props")


def add_all_button(chapter):
    return missing_asset_button(chapter, "chapter_add_all", "Add All", jumbo=True)


def place_image_slots_button(chapter):
    return missing_asset_button(chapter, "chapter_place_image_slots", "Place Image Slots")


def generate_missing_audio_button(chapter):
    return missing_asset_button(chapter, "chapter_missing_audio", "Add Missing Audio")


def assign_characters_button(chapter):
    return missing_asset_button(chapter, "chapter_assign_characters", "Assign Characters")


def process_character_appearances_button(chapter):
    return missing_asset_button(
        chapter, "chapter_character_appearances", "Process Appearance Changes for All Characters"
    )


def missing_asset_button(chapter, action, label, jumbo=False, thumbnail_image_index=None, *, balance_revision=None):
    import json
    import uuid

    job_id = uuid.uuid4().hex
    from .workflow import prerequisite_message
    reason = prerequisite_message(chapter, action)
    disabled = ' disabled' if reason else ''
    tooltip = f' title="{escape(reason)}"' if reason else ''
    task = escape(json.dumps({
        "action": action, "job_id": job_id,
        "author": chapter.author.name, "title": chapter.title,
        "chapter_number": chapter.number, "language": chapter.language,
        **({"balance_revision": balance_revision} if balance_revision is not None else {}),
        **({"thumbnail_image_index": thumbnail_image_index}
           if thumbnail_image_index is not None else {}),
    }))
    size = "large" if jumbo else "medium"
    variant = "brand" if jumbo else "neutral"
    sound_link = ''
    if reason == 'Missing sound':
        from .sound_effects import missing_sounds
        unresolved = missing_sounds(chapter)
        if unresolved:
            sound_link = f'<a href="#timeline-sound-{int(unresolved[0]["index"])}">Missing sound</a>'
    return f"""<div class="wa-stack" hx-ext="ws" ws-connect="{websocket_url()}"
        data-chapter-assets="{job_id}" data-chapter-action="{action}" data-workflow-control{tooltip}>
        <wa-button ws-send hx-trigger="click" hx-vals='{task}' data-metadata-button
            variant="{variant}" appearance="accent" size="{size}" data-workflow-action="{action}"{disabled}{tooltip}>{label}</wa-button>
        {sound_link}
        <div id="video-progress-{job_id}" role="status" aria-live="polite"></div>
    </div>"""



def chapter_list(author, title):
    """Generate a wa-chapter containing cards for each chapter of this book."""

    chapters_dir = os.path.join(const.LIBRARY_DIR, author.name, title, "chapter")
    chapter_list = []
    # every directory inside 'chapter' that exists shows up as a chapter.
    if os.path.exists(chapters_dir):
        for chapterdir in sorted(os.listdir(chapters_dir)):
            if chapterdir.startswith("."):
                continue

            chapter_path = os.path.join(chapters_dir, chapterdir)

            if not os.path.isdir(chapter_path):
                continue

            # get the chapter index from the directory name
            try:
                index = int(chapterdir.split("_")[0])
            except ValueError:
                log.error(f"Invalid chapter directory name: {chapterdir}")
                continue

            chapter = Chapter(author, title, index)

            # create a chapter entry
            chapter_list.append(chapter.card())

    else:
        log.warning("No chapters found in %s", chapters_dir)

    out = ['<div id="chapter_list">']
    if chapter_list:
        out.append('<div class="wa-grid">')
        for chapter_card in chapter_list:
            chapter = Chapter(author, title, chapter_card["index"], language="english")

            log.debug("Chapter: %s", chapter.number)
            chapter_title = chapter.config["chapter_title"]

            published = ""
            if chapter.config.get("youtube", False):
                published = """<wa-badge class="youtube-badge" appearance="outlined" variant="success">YouTube</wa-badge>"""

            video_finished = os.path.isfile(chapter.get_video_filename())
            finished_class = " chapter-finished" if video_finished else ""

            url_for_text = url_for(
                "library.book.chapter.chapter_base",
                **chapter.kwargs
            )
            if True:
                out.append(f"""
                    <a href="{url_for_text}">
                        <wa-card class="chapter-container{finished_class}">
                            {published}
                            <img slot="media" loading="lazy" src="{chapter.cover_url}"
                                 data-cover-number="{chapter.number}" data-cover-title="{escape(chapter_title)}"
                                 alt="Cover of chapter {chapter.number}" />
                            {chapter.number}: {escape(chapter_title)}
                        </wa-card>
                    </a>
                                    """)
            else:
                out.append(f"""
        <div class="chapter-container">
            {published}
            <a href="{url_for_text}">
                <div class="chapter-card wa-stack wa-gap-2xs" style="max-width: 200px;">
                    <div class="wa-frame:square" slot="image">
                        <img src="{chapter.cover_url}" alt="Cover of {title}" />
                    </div>

                    <div class="wa-stack">
                        <wa-button 
                        href="{url_for_text}" size="small" 
                        appearance="filled" 
                        variant="brand">{chapter.number}: {chapter_title}</wa-button>
                    </div>
                </div>
            </a>
        </div>
                        """)
        out.append("</div>")
    else:
        # if we don't have any chapters we haven't done the breakdown yet.
        book_filename = os.path.join(
            const.LIBRARY_DIR,
            author.name,
            title,
            "book.txt",
        )

        if os.path.exists(book_filename):
            with open(book_filename, "r") as f:
                book = f.read()
        else:
            book = ""

        out.append(
            render_template(
                "breakdown_chapters.html",
                author=author,
                title=title,
                book=book,
                language="english",
            )
        )

    out.append("</div>")
    return "\n".join(out)


def chapter_mood_widget(chapter):
    """Generate a wa-chapter-mood-widget for the chapter."""
    mood_set_url = url_for(
        "library.book.chapter.set_mood",
        **chapter.kwargs
    )
    return f"""
        <wa-textarea
            name="mood"
            hx-vals='js:{{"mood": this.value}}'
            hx-put="{mood_set_url}"
            hx-trigger="change"
            hx-swap="none"
            label="Mood"
            value="{escape(chapter.mood)}">
        </wa-textarea>
    """


def chapter_theme_widget(chapter):
    """Generate a wa-chapter-theme-widget for the chapter."""
    theme_set_url = url_for(
        "library.book.chapter.set_theme",
        **chapter.kwargs
    )
    return f"""
        <wa-textarea
            name="theme"
            hx-vals='js:{{"theme": this.value}}'
            hx-trigger="change"
            hx-swap="none"
            hx-put="{theme_set_url}"
            label="Theme"
            value="{escape(chapter.theme)}">
        </wa-textarea>
    """
