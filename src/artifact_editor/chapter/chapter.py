import base64
import glob
import json
import math
import os
import re
import shutil
import subprocess
import traceback
import uuid
from hashlib import md5
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Generator, Iterable

import comfy
import const
import logger
import numpy as np
from bs4 import BeautifulSoup, ResultSet, Tag
from flask import g, url_for
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session
from styler import styles

import artifact_editor.db.session as session
from artifact_editor import (
    camera,
    config,
    presentation,
    tools,
)
from artifact_editor.author.author import Author as AuthorOld
from artifact_editor.characters import characters
from artifact_editor.db.models import Author, Book, Chapter as ChapterModel
from artifact_editor.masterplan import masterplan
from artifact_editor.phrases.pronunciation.pronunciation import (
    get_global_pronunciations,
)
from artifact_editor.textoviva.textoviva import Textoviva
from artifact_editor.tools import as_float, as_int, as_str, tags_to_dict
from artifact_editor.types import aspect
from artifact_editor.typography import page_segment

from .persistence import remember_content, replace_content, save_records, uses_postgres

log = logger.log(__name__)


def chapter_url_defaults_helper(endpoint: str, values: dict[str, str | int]):
    """
    Automatically add author, title, chapter_number, and language to the URL
    if they are not already present.
    """

    if "author" not in values and hasattr(g, "author"):
        values["author"] = g.author.name
    if "title" not in values and hasattr(g, "title"):
        values["title"] = g.title
    if "chapter_number" not in values and hasattr(g, "chapter_number"):
        values["chapter_number"] = int(g.chapter_number)
    if "language" not in values and hasattr(g, "language"):
        values["language"] = g.language
    return endpoint, values


def chapter_url_value_preprocessor(endpoint: str, values: dict[str, str | int]):
    """
    Extract author, title, chapter_number, and language from the URL and store
    them in the Flask global context (g).
    """
    log.debug("Pulling higher nesting values", endpoint=endpoint, values=values)
    if "author" in values:
        g.author = AuthorOld(str(values.pop("author")))
    if "title" in values:
        g.title = str(values.pop("title"))
    if "chapter_number" in values:
        g.chapter_number = int(values.pop("chapter_number"))
    if "language" in values:
        g.language = str(values.pop("language"))
    g.chapter = Chapter(
        author=g.author,
        title=g.title,
        number=g.chapter_number,
        language=g.language,
    )


def phrase_images(
    paragraph_dir: str, aspect: str, phrase_index: int
) -> Generator[Any, Any, Any]:
    """
    Generator that yields back all the text_layer image filenames [first...last]
    with this phrase_id highlighted.  Not doing any real work, this bit is fast.
    """
    at_least_one = False
    aspect_dir = os.path.join(const.LIBRARY_DIR, paragraph_dir.lstrip("/"), aspect)

    if os.path.exists(os.path.join(aspect_dir, f"text_layer_{phrase_index}.png")):
        yield os.path.join(aspect_dir, f"text_layer_{phrase_index}.png")
        return

    for image in sorted(
        glob.glob(os.path.join(aspect_dir, f"text_layer_{phrase_index}-*.png"))
    ):
        if "done" in image:
            # just skip it
            continue

        if os.path.exists(os.path.join(aspect_dir, image)):
            at_least_one = True
            yield image
        else:
            log.warning("Disappearing image: %s", image)

    if not at_least_one:
        log.warning(
            "No images found for %s"
            % os.path.join(aspect_dir, f"text_layer_{phrase_index}-*.png")
        )


class Phrase:
    def __init__(self, chapter: "Chapter", phrase_xml: Tag):
        log.debug("NEW Phrase(chapter, %s)", phrase_xml)
        self.attrs = []
        for attr in phrase_xml.attrs:
            self.attrs.append(attr)
            setattr(self, attr, phrase_xml.attrs[attr])

        self.chapter = chapter
        self.phrase_xml = phrase_xml
        # Unsaved and legacy phrases may not have Quill formatting yet.
        # Keep the JSON string interface expected by the phrase editor.
        if "delta" not in phrase_xml.attrs:
            text = phrase_xml.get_text()
            self.delta = json.dumps([{"insert": text}] if text else [])
        phrase_index = self.phrase_xml.attrs.get("index", "-1")
        # strong
        self.index = as_int(phrase_index)

        # wimpy
        self.phrase_index = self.index

    def simple_text(self) -> str:
        text = self.phrase_xml.text or ""
        # text = text.replace('\n', '\\n')
        return text

    def get_highlight_dimensions(self, aspect: str, force: bool) -> dict[str, int]:
        """
        Iterate chapter images accumulating height until we find the highlighted
        phrase.  Return a ct_layer dictionary with top/right/bottom/left pixel
        indices.
        """
        if not force:
            try:
                return {
                    "top": as_int(self.phrase_xml.attrs["top"]),
                    "bottom": as_int(self.phrase_xml.attrs["bottom"]),
                    "left": as_int(self.phrase_xml.attrs["left"]),
                    "right": as_int(self.phrase_xml.attrs["right"]),
                }
            except KeyError:
                log.debug("No highlight dimensions cached, calculating from images...")

        paragraph = self.phrase_xml.find_parent("paragraph")
        if paragraph is None:
            raise ValueError("Phrase is not inside a paragraph.")
        paragraph_dir = self.chapter.get_paragraph_dir(as_int(paragraph.attrs["index"]))
        total_height = 0

        all_phrase_images = list(
            phrase_images(
                paragraph_dir,
                aspect,
                self.phrase_index,
            )
        )
        log.info(f"{all_phrase_images=}")

        if not all_phrase_images:
            fn = f"{paragraph_dir}/{aspect}/text_layer_{self.phrase_index}*.png"
            log.warning(f"No phrase images found matching glob: {fn}")

        for fn in all_phrase_images:
            log.debug("Examining %s for highlight block...", fn)
            img = Image.open(fn)

            black_bg = Image.new("RGBA", img.size, "BLACK")
            img = Image.alpha_composite(black_bg, img)

            bbox = img.getchannel("R").getbbox()
            if bbox is None:
                log.info(f"Skipping {fn=}, it has no highlighted region.")
                # there is no highlighted text in this image.
                # move on to the next one.
                total_height += img.height
                continue
            else:
                # TODO:
                #   what if the highlight spans pages?
                #
                hleft, htop, hright, hbottom = bbox
                # this is good for top/bottom, but left/right need some fancy.
                # no, this is shit.

                topstrip = img.crop((hleft, htop, hright, htop + 1))
                topstrip_bb = topstrip.getchannel("R").getbbox()
                if topstrip_bb is None:
                    raise ValueError(f"Top strip has no highlighted region in {fn}")

                left, _, _, _ = topstrip_bb

                bottomstrip = img.crop((hleft, hbottom - 1, hright, hbottom))
                bottomstrip_bb = bottomstrip.getchannel("R").getbbox()
                if bottomstrip_bb is None:
                    raise ValueError(f"Bottom strip has no highlighted region in {fn}")
                _, _, right, _ = bottomstrip_bb

                self.phrase_xml.attrs["top"] = str(total_height + htop)
                self.phrase_xml.attrs["bottom"] = str(total_height + hbottom)
                self.phrase_xml.attrs["left"] = str(left)
                self.phrase_xml.attrs["right"] = str(right)
                break

        return {
            "top": as_int(self.phrase_xml.attrs["top"]),
            "bottom": as_int(self.phrase_xml.attrs["bottom"]),
            "left": as_int(self.phrase_xml.attrs["left"]),
            "right": as_int(self.phrase_xml.attrs["right"]),
        }


class Speaker:
    def __init__(self, **kwargs: str):
        # Sinner!
        self.args = []
        for arg in kwargs:
            self.args.append(arg)
            setattr(self, arg, kwargs[arg])

    def __repr__(self) -> str:
        return f"Speaker({', '.join([f'{arg}={getattr(self, arg)}' for arg in self.args])})"

# override if you want something other than .title()
# for the "pretty" version of the language name.
PRETTY_LANGUAGE: dict[str, str] = {}


def get_prompt_workflow_by_filename(
    workflow_filename: str,
    system_prompt: str | None,
    prompt: str,
    outputfile: str,
    seed: int | None = None,
    max_output_tokens: int | None = None,
):

    common_string_nodes = {
        "PrimitiveString": "value",
        "BetterString": "string"
    }

    with open(
        os.path.join(
            const.COMFY_DIRS["artifactserver"]["WORKFLOW_TEMPLATES_DIR"],
            os.path.basename(workflow_filename)
        ),
        "r"
    ) as f:
        workflow = json.load(f)

    # we've got a _lot_ of variables to fill in.
    out_nodes = []
    for node in workflow.get("nodes", []):
        if node.get("type") == "TextGenerate":
            widget_names = [item["widget"]["name"] for item in node["inputs"] if "widget" in item]
            if seed is not None:
                node["widgets_values_named"]["sampling_mode.seed"] = seed
                node["widgets_values"][widget_names.index("sampling_mode.seed")] = seed
            if max_output_tokens is not None:
                node["widgets_values_named"]["max_length"] = max_output_tokens
                node["widgets_values"][widget_names.index("max_length")] = max_output_tokens
        if node.get("type") in common_string_nodes:
            if node.get("title") in ["PROMPT", "Prompt"]:
                node["widgets_values"] = [ prompt ]
                node["widgets_values_named"] = {
                    common_string_nodes[node.get("type")]: prompt
                }
            elif node.get("title") in ["SYSTEM_PROMPT", "System Prompt"]:
                value = system_prompt or ""
                node["widgets_values"] = [value]
                node["widgets_values_named"] = {
                    common_string_nodes[node.get("type")]: value
                }
            elif node.get("title") in ["Output Filename"]:
                node["widgets_values"] = [ outputfile ]
                node["widgets_values_named"] = {
                    common_string_nodes[node.get("type")]: outputfile
                }
            elif node.get("title") in ["OUTPUT_DIR"]:
                node["widgets_values"] = [
                    const.COMFY_DIRS["comfyui"]["OUTPUT_DIR"],
                ]
                node["widgets_values_named"] = {
                    common_string_nodes[node.get("type")]: const.COMFY_DIRS["comfyui"]["OUTPUT_DIR"]
                }

            elif node.get("title") in ["PROMPT_FN"]:
                if "index" in image_xml.attrs:
                    prompt_fn = f"{self.nice}_img_{image_xml.attrs['index']}_{workflow_name}.prompt"
                else:
                    prompt_fn = f"{self.nice}_{workflow_name}.prompt"

                node["widgets_values"] = [prompt_fn]
                node["widgets_values_named"] = {common_string_nodes[node.get("type")]: prompt_fn}

            elif node.get("title") in ["SCENE_DESCRIPTION_FN"]:
                if "index" in image_xml.attrs:
                    scene_description_fn = f"{self.nice}_img_{image_xml.attrs['index']}_{workflow_name}.txt"
                else:
                    scene_description_fn = f"{self.nice}_{workflow_name}.txt"
                node["widgets_values"] = [scene_description_fn]
                node["widgets_values_named"] = {common_string_nodes[node.get("type")]: scene_description_fn}

            elif node.get("title") in ["LAST_FRAME"]:
                if last_frame:
                    node["widgets_values"] = [last_frame]
                    node["widgets_values_named"] = {common_string_nodes[node.get("type")]: last_frame}
                else:
                    log.warning(
                        "No last frame found for node %s", node.get("title")
                    )

        elif node.get("type") == "PrimitiveInt":
            if node.get("title") == "HEIGHT":
                node["widgets_values"] = [height, "fixed"]
                node["widgets_values_named"] = {"value": height, "fixed": "fixed"}
            elif node.get("title") == "WIDTH":
                node["widgets_values"] = [width, "fixed"]
                node["widgets_values_named"] = {"value": width, "fixed": "fixed"}

        elif node.get("type") == "PrimitiveFloat":
            if node.get("title") in ["DURATION"]:
                node["widgets_values"] = [float(duration_in_seconds)]
                node["widgets_values_named"] = {
                    "value": float(duration_in_seconds)
                }

        elif node.get("type") == "PrimitiveStringMultiline":
            if node.get("title") in ["META"]:
                value = json.dumps(self.get_meta_dict(), indent=2).replace(
                    "\n", r"\n"
                )
                node["widgets_values"] = [value]
                node["widgets_values_named"] = {"value": value}

            elif node.get("title") in ["NEGATIVE_PROMPT"]:
                negative_prompt = (
                    "pc game, console game, video game, cartoon, childish, ugly"
                )
                node["widgets_values"] = [negative_prompt]
                node["widgets_values_named"] = {"value": negative_prompt}

            elif node.get("title") in ["SYSTEM_PROMPT"]:
                system_prompt = (
                    "You are a helpful assistant for generating images based on the text of a book.  You are given a snippet of text from the book, and you use that snippet to generate an image that captures the essence of that text.  You have access to the full text of the book, but you should focus on the snippet provided.  You can also use the scene description and meta information to inform your image generation.  Your goal is to create an image that is faithful to the source material and captures the mood and details of the scene.",
                )
                node["widgets_values"] = [system_prompt]
                node["widgets_values_named"] = {"value": system_prompt}

            elif node.get("title") in ["PROMPT"]:
                prompt = template_environment.get(
                    "PROMPT",
                    self.get_prompt(image_xml),
                )
                node["widgets_values"] = [prompt]
                node["widgets_values_named"] = {"value": prompt}

            elif node.get("title") in ["SCENE"]:
                value = json.dumps(
                    self.get_scene(image_xml), indent=2, ensure_ascii=False
                )
                node["widgets_values"] = [value]
                node["widgets_values_named"] = {"value": value}

            elif node.get("title") in ["SOURCE"]:
                # the portion of the text between this image and the next image.
                next_phrase = image_xml.find_next("phrase")
                next_image = image_xml.find_next("image")

                phrase_before_next_image = None
                if next_image:
                    phrase_before_next_image = next_image.find_previous("phrase")

                if (
                    next_phrase is not None
                    and next_image is not None
                    and phrase_before_next_image is not None
                ):
                    our_source = self.get_paragraph_snippet(
                        image_xml,
                        context_before=3,
                        context_after=0,
                        focus_marker="FOCUS_PARAGRAPH",
                        focus_phrases=list(
                            range(
                                as_int(next_phrase.attrs["index"]),
                                1 + as_int(phrase_before_next_image.attrs["index"]),
                            )
                        ),
                    )
                else:
                    our_source = ""
                value = json.dumps(our_source, indent=2).replace("\n", r"\n")
                node["widgets_values"] = [value]
                node["widgets_values_named"] = {"value": value}

        elif node.get("type") == "CustomStyler":
            if node.get("title") in ["STYLE"]:
                style_tag = self.get_image_style(image_xml)
                style = styles.Style(style_tag)
                log.warning(
                    "** Using style %s for image %s",
                    style,
                    image_xml.attrs["index"],
                )
                node["widgets_values"][2] = style.name
                node["widgets_values_named"]["Custom"] = style.name

        out_nodes.append(node)

    workflow["nodes"] = out_nodes

    # one shot workflow
    workflow_fn = os.path.join(
        const.COMFY_DIRS["artifactserver"]["WORKFLOWS_DIR"],
        f"prompt_workflow_{uuid.uuid4().hex}.json"
    )
    with open(workflow_fn, "w") as f:
        json.dump(workflow, f, indent=2)

    return os.path.basename(workflow_fn)


class Chapter:
    def __init__(
        self, author: Author, title: str, number: int, language: str = "english"
    ):
        from artifact_editor.library.storage import guard_task
        guard_task({'author': author.name, 'title': title})
        log.debug("Initializing Chapter")
        # unique key used for redis, doorway for reconstructing this chapter from a redis task.
        self.key = str(json.dumps([author.name, title, number, language]))
        self.author = author
        self.title = title

        self.number = int(number)
        self.language = language
        if language:
            self.pretty_language = PRETTY_LANGUAGE.get(language, language.title())

        self.soup = None
        self.nice = "invalid"
        self.chapter_title = ""
        self.mood = "dark,occult,mombi the witch is scary"
        self.theme = "Secrets, Hidden Childhood, Supernatural Threat, Survival"

        if self.author:
            ## backwards compatability
            self.bookdir = os.path.join(self.author.name, self.title)
            self.languagedir = os.path.join(self.chapterdir, self.language)

            self.config = self.get_config()

            self.chapter_title: str = self.config.get(
                "chapter_title", f"Chapter {number}"
            )

            self.mood = self.config.get("mood", self.mood)
            self.theme = self.config.get("theme", self.theme)

            # todo: roman number support?

            # feeds self.card(), which is used on the table of contents page not the
            # actual book contents.
            self.cosmetic = self.chapter_title

            self.nice = self.make_it_nice()
            self._max_image_index = None

            self.aspect = self.get_aspect()  # enforce aspect is set in config

            # unique key used for redis
            # self.key = (
            #     self.config.get("title")
            #     + "_"
            #     + self.config.get("chapter_title")
            #     + "_"
            #     + self.aspect
            # )
            # text structure used for this text.
            self.structure = self.config.get("TEXT_STRUCTURE", "novel")
            self.stub = False
        else:
            self.stub = True
            self.author = Author("invalid")

        self.translator = None
        self.subtitle = ""

        self.textoviva = Textoviva(self)
        log.debug("Chapter initialized complete with key", key=self.key)

    @property
    def book_id(self):
        if not hasattr(self, "author") or not hasattr(self, "title"):
            return None

        if hasattr(self, "_book_id"):
            return self._book_id

        with Session(session.get_engine()) as db:
            book_id = db.scalar(
                select(Book.id).join(Author).where(Author.name == self.author.name, Book.title == self.title)
            )
        self._book_id = book_id
        return self._book_id

    @property
    def id(self):
        """
        Database id for this chapter.
        """
        if not hasattr(self, "author") or not hasattr(self, "title") or not hasattr(self, "number"):
            return None

        if hasattr(self, "_chapter_id"):
            return self._chapter_id

        with Session(session.get_engine()) as db:
            chapter_id = db.scalar(
                select(ChapterModel.id)
                .join(Book)
                .join(Author)
                .where(
                    Author.name == self.author.name,
                    Book.title == self.title,
                    ChapterModel.number == self.number
                )
            )
        self._chapter_id = chapter_id
        return self._chapter_id

    def mkdirs(self):
        # make sure the basic directories exist.
        os.makedirs(self.chapterdir, exist_ok=True)
        os.makedirs(self.languagedir, exist_ok=True)

    def make_it_nice(self):
        # make a nice string for filenames and such.
        nice: list[str] = []
        # first four characters of the authors last name
        if self.author.name:
            last_name: str = self.author.name.split()[-1]
            if last_name:
                nice.append(last_name[:4])

        # first four characters of the title skipping "the" if it's there.
        title = self.title
        if title:
            if title.lower().startswith("the "):
                title = title[4:]
            nice.append(title.split()[0][:4])

        # the chapter number, zero-padded to 3 digits
        nice.append(f"{self.number:0>3}")

        # 4 character hash of full author name, title, chapter number and language
        # 4 characters should be unique enough.
        unique = md5(
            (self.author.name + self.title + str(self.number) + self.language).encode()
        ).digest()
        # base64 gives us a lot more bits of uniqueness than hex would.
        # Standard Base64 can contain '/', which creates unintended directories
        # when this identity is used as a workflow or audio filename prefix.
        unique = base64.b64encode(unique).decode()[:4].replace('/', '_')
        nice.append(unique)

        return "-".join(nice).replace(" ", "_").lower()

    def get_pronunciation(self):
        """
        Get the global_pronunciations.json for this chapter.
        """
        return get_global_pronunciations(chapter=self)

    @classmethod
    def from_chapterdir(cls, chapterdir: str):
        log.warning("Obsolete do not use from_chapterdir")
        # /Aesop/Fables/chapter/0001
        parts = chapterdir.strip("/").split("/")
        if len(parts) < 4:
            raise ValueError(f"Invalid chapterdir: {chapterdir}")
        author, title, _, number = parts[-4:]
        number = int(number)
        return cls(Author(author), title, number, "english")

    def get_paragraphdir(self, paragraph_index: int) -> str:
        return os.path.join(
            self.chapterdir,
            "paragraphs",
            f"{paragraph_index:0>6}",
        )

    def find_all_tag(self, tag_name: str) -> Iterable[Tag]:
        self.load_xml()
        if self.soup:
            all_tags: ResultSet[Tag] = self.soup.find_all(tag_name)
            for tag in all_tags:
                yield tag

    def phrases(self) -> Iterable[Phrase]:
        return [
            Phrase(
                chapter=self,
                phrase_xml=phrase_xml
            ) for phrase_xml in self.find_all_tag("phrase")
        ]

    def images(self) -> Iterable[Tag]:
        return self.find_all_tag("image")

    def timeline(self):
        """Yield phrases and image slots in chapter document order."""
        from .timeline import image_timings, phrase_audio_missing, phrase_timings, sound_timings
        from artifact_editor.images.extensions import stale_image_indices

        self.load_xml()
        if self.soup:
            timings = phrase_timings(self.soup)
            silence_times = phrase_timings(self.soup, item_type="silence")
            image_times = image_timings(self.soup)
            sound_times = sound_timings(self.soup, self)
            from .readiness import animation_is_complete
            image_animation_ready = {}
            image_animation_available = {}
            from artifact_editor.images.animation_source import (
                animation_filename,
                animation_frame_count,
            )
            images = self.soup.find_all("image")
            stale = stale_image_indices(self, images, image_times)
            for image in images:
                timing = image_times.get(str(image["index"]))
                directory = Path(const.LIBRARY_DIR) / self.get_paragraph_dir(
                    int(image.find_parent("paragraph")["index"]))
                image_animation_available[str(image["index"])] = bool(animation_filename(image, directory))
                count = animation_frame_count(image, directory, const.FPS)
                required = int(timing["frames"] if timing is not None else image.get("frames", 0))
                image_animation_ready[str(image["index"])] = (
                    str(image["index"]) not in stale and animation_is_complete(image, count, required)
                )
                if timing is not None:
                    timing["animation_frames"] = count
                    timing["animation_shortfall"] = count is not None and count < timing["frames"]

            for tag in self.soup.find_all(["phrase", "image", "silence", "scene", "sound"]):
                if tag.name == "phrase":
                    if tag.get('type') == 'dinkus':
                        from artifact_editor.dinkus import STYLES
                        yield {"type": "dinkus", "dinkus": tag, "dinkus_styles": STYLES,
                               "timing": timings.get(str(tag["index"]))}
                        continue
                    yield {"type": "phrase", "phrase": Phrase(self, tag),
                           "missing_audio": phrase_audio_missing(self, tag, const.LIBRARY_DIR),
                           "timing": timings.get(str(tag["index"]))}
                elif tag.name == "scene":
                    from .scenes import LIGHTING_CHOICES
                    yield {"type": "scene", "scene": tag, "lighting_choices": LIGHTING_CHOICES}
                elif tag.name == "sound":
                    from sound_factory.catalog import choices as sound_choices
                    yield {"type": "sound", "sound": tag, "sound_choices": sound_choices(const.SOUND_DIR),
                           "timing": sound_times.get(str(tag["index"]))}
                elif tag.name == "silence":
                    yield {"type": "silence", "silence": tag,
                           "timing": silence_times.get(str(tag["index"]))}
                else:
                    image_filename = self.get_image_filename(tag)
                    yield {"type": "image", "image": tag,
                           "animation_ready": image_animation_ready.get(str(tag["index"]), False),
                           "animation_available": image_animation_available.get(str(tag["index"]), False),
                           "missing_image": not image_filename or not os.path.isfile(image_filename) or str(tag["index"]) in stale,
                           "timing": image_times.get(str(tag["index"]))}

    def speakers(self) -> list[Speaker]:
        """
        Offer every book character, including those not yet extracted here.
        """
        all_characters = characters.get_book_catalog(self)
        appearance_counts = characters.book_audio_appearance_counts(self)
        speakers = []
        ordered_characters = sorted(
            all_characters.items(),
            key=lambda item: (
                -appearance_counts.get(item[0], 0),
                item[1].get('name', item[0]).casefold(),
                item[0]
            ),
        )
        for _, character in ordered_characters:
            speakers.append(character)
        return speakers

    def paragraphs(self) -> Iterable[Tag]:
        return self.find_all_tag("paragraph")

    def get_paragraph(self, paragraph_index: int) -> Tag | None:
        self.load_xml()
        if self.soup is None:
            return None

        return self.soup.find("paragraph", attrs={"index": str(paragraph_index)})

    def get_phrase_rainbow(
        self, phrase_xml: Tag
    ) -> tuple[np.ndarray, int, int, int, int]:
        """
        Find the portion of rainbow for the given phrase.
        """
        r, g, b = self.index_to_highlight_color(as_int(phrase_xml.attrs["index"]))
        text_layer_rainbow_fn = os.path.join(
            const.LIBRARY_DIR,
            self.chapterdir,
            self.language,
            "chapter.rainbow-1.png",
        )

        with open(text_layer_rainbow_fn, "rb") as h:
            img = Image.open(h)
            img = img.convert("RGBA")

        data = np.array(img)
        highlight_mask = (
            (data[:, :, 0] == r) & (data[:, :, 1] == g) & (data[:, :, 2] == b)
        )
        coordinates = np.argwhere(highlight_mask)
        if coordinates.size == 0:
            # Empty or hidden phrases have no colored glyphs in the text layer.
            return highlight_mask, 0, 0, 0, 0

        y_min, x_min = coordinates.min(axis=0)
        y_max, x_max = coordinates.max(axis=0)
        # bottom, left, top, right
        return highlight_mask, y_min, x_min, y_max, x_max

    def get_bottom_height(self, force: bool = False) -> int:
        text_layer_fn = os.path.join(
            const.LIBRARY_DIR,
            self.chapterdir,
            self.language,
            "chapter-1.png",
        )
        with Image.open(text_layer_fn) as text_layer:
            bounds = text_layer.getchannel("A").getbbox()
        return max(0, bounds[3] - 1) if bounds else 0

    def get_text_height(self, force: bool = False) -> int:
        all_phrases = list(self.phrases())
        last_phrase = Phrase(self, all_phrases[-1], self.aspect)
        total_height = 0

        # find the top of the first phrase _with_ text.
        for phrase in all_phrases:
            paragraph = phrase.find_parent("paragraph")
            if paragraph is None:
                continue
            paragraph_tags = tags_to_dict(as_str(paragraph.attrs.get("tags", "")))
            if not paragraph_tags.get("has-text", True):
                log.info(
                    "Skipping paragraph with no text highlight...",
                    chapter=self.key,
                    force=force,
                )
                continue

            first_phrase = Phrase(self, phrase, self.aspect)
            break
        else:
            first_phrase = None

        if not first_phrase:
            raise ValueError("No phrase with text found.")
        first_phrase_dimensions = first_phrase.get_highlight_dimensions(force=force)
        last_phrase_dimensions = last_phrase.get_highlight_dimensions(force=force)

        bottom = last_phrase_dimensions["bottom"]
        top = first_phrase_dimensions["top"]

        total_height = bottom - top
        log.debug(
            f"Chapter {self.key} text height is {bottom} - {top} = {total_height}"
        )

        self.save_layout()  # save any cached dimensions
        return total_height

    def get_highlighted_text_snippet_fn(self, phrase_xml: Tag) -> str:
        paragraph_xml = phrase_xml.find_parent("paragraph")
        if not paragraph_xml:
            raise ValueError("Phrase is not inside a paragraph.")

        paragraph_index = as_int(paragraph_xml.get("index", "-1"))
        return os.path.join(
            const.LIBRARY_DIR,
            self.get_paragraph_dir(paragraph_index),
            f"phrase_{as_int(phrase_xml.attrs['index'])}.png",
        )

    def index_to_highlight_color(self, index: int) -> tuple[int, int, int]:
        index = 10 + 2654435 * index  # reversible hop through the 24-bit color space
        rainbow_int = index % 16777216  # limit to 24 bits

        rainbow_bytes = rainbow_int.to_bytes(3, "big")
        r, g, b = rainbow_bytes
        return r, g, b

    def get_highlighted_text_image(
        self, phrase_xml: Tag, scroll_lock: int, force: bool = False, cache_only: bool = False
    ):
        """
        Not the snippet, the real-deal.  That means we need to obey scroll_lock.
        That is exactly how many pixels the text should be scrolled at this
        moment in the text.  We are told the answer, we just need to do it.
        """
        return page_segment.from_offset(
            chapter=self, phrase_xml=phrase_xml, top_index=scroll_lock, force=force,
            cache_only=cache_only
        )

    def get_highlighted_text_snippet(self, phrase_xml: Tag, force: bool = False):
        """ """
        fn = self.get_highlighted_text_snippet_fn(phrase_xml)

        if not force and os.path.exists(fn):
            log.info(
                "Highlighted text snippet already exists for phrase, returning existing file.",
                phrase_index=as_int(phrase_xml.attrs["index"]),
            )
            return url_for(
                "library.book.chapter.phrases.text_snippet",
                phrase_index=as_int(phrase_xml.attrs["index"]),
            )

        highlight_mask, y_min, _, y_max, _ = self.get_phrase_rainbow(phrase_xml)

        with open(
            os.path.join(
                const.LIBRARY_DIR,
                self.chapterdir,
                self.language,
                "chapter-1.png",
            ),
            "rb",
        ) as h:
            img = Image.open(h)
            img = img.convert("RGBA")

        # white canvas
        white_bg = Image.new("RGBA", img.size, "WHITE")

        # every pixel in highlight_mask that is (r,g,b) should be a yellow pixel in img.
        img_data = np.array(white_bg)
        img_data[highlight_mask] = [255, 255, 0, 255]
        white_bg = Image.fromarray(img_data)

        # paste text on white background
        img = Image.alpha_composite(white_bg, img)

        # crop, highlighted region with padding.
        img = img.crop((0, y_min - 75, img.size[0], y_max + 75))

        # the possibility exists.
        os.makedirs(os.path.dirname(fn), exist_ok=True)
        img.save(fn)

        return url_for(
            "library.book.chapter.phrases.text_snippet",
            phrase_index=phrase_xml.attrs["index"],
        )

    def get_image_citation_filename(self, index: int):
        """
        Citation images live next door to the image described.
        """
        image_xml = self.get_image(index)
        if image_xml is None:
            raise ValueError(f"No image found with index {index}")

        base_image = image_xml.attrs.get("src")
        paragraph = image_xml.find_parent("paragraph")
        if paragraph is None:
            raise ValueError(f"No paragraph found for image with index {index}")

        if base_image:
            citation_image_fn = (
                os.path.splitext(os.path.basename(base_image))[0] + "_cite.png"
            )

            return os.path.join(
                self.get_paragraphdir(as_int(paragraph.attrs["index"])),
                citation_image_fn,
            )

        return None

    def get_image_prompt_filename(self, image_xml: Tag):
        """
        Prompt images live next door to the image described.
        No guarantee the file or directory exist.
        """
        base_image = image_xml.attrs.get("src")
        paragraph = image_xml.find_parent("paragraph")
        if paragraph is None:
            raise ValueError(
                f"No paragraph found for image with index {image_xml.attrs['index']}"
            )

        if base_image:
            prompt_image_fn = (
                os.path.splitext(os.path.basename(base_image))[0] + ".prompt"
            )

            return os.path.join(
                self.get_paragraphdir(as_int(paragraph.attrs["index"])),
                prompt_image_fn,
            )
        else:
            # we don't have a src, so the question
            # becomes.. what might it be?
            return os.path.join(
                self.get_paragraphdir(as_int(paragraph.attrs["index"])),
                f"image_{as_int(image_xml.attrs['index']):06d}.prompt",
            )

    def get_image(self, index: int) -> Tag | None:
        """
        Get a specific image by index
        """
        self.load_xml()
        if self.soup is None:
            raise ValueError("XML not loaded properly.")

        image = self.soup.find("image", attrs={"index": str(index)})
        if image is None:
            log.warning(
                f"No image found with attr index={index} in {self.kwargs}",
            )
            return None

        return image

    def get_image_frames(self, image_xml: Tag):
        """
        How many frames of duration will we display this image?
        """
        return as_int(image_xml.attrs.get("frames", 1))

    def get_image_filename(self, image_xml: Tag) -> str | None:
        """
        Get the filename for a given image, if it exists.
        """
        try:
            base_image = as_str(image_xml.attrs.get("src"))
        except ValueError:
            base_image = None

        paragraph = image_xml.find_parent("paragraph")

        if paragraph is None:
            raise ValueError("Parent paragraph not found (%s)" % image_xml)

        if base_image:
            return os.path.join(
                const.LIBRARY_DIR,
                self.get_paragraphdir(as_int(paragraph.attrs["index"])),
                base_image,
            )
        else:
            return None

    def get_chapter_style(self) -> str | None:
        """
        Get the style for this chapter, if it exists.
        """
        self.load_xml()
        if self.soup is None:
            raise ValueError("XML not loaded properly.")

        chapter = self.soup.find("chapter")
        if chapter is None:
            raise ValueError("Chapter not found in XML.")

        return as_str(chapter.attrs.get("style", None))

    def set_chapter_style(self, style: str | None):
        """
        Set the style for this chapter.

        style is ultimately from get_chapter_style()
        """
        self.load_xml()
        if self.soup is None:
            raise ValueError("XML not loaded properly.")
        chapter = self.soup.find("chapter")
        if chapter is None:
            raise ValueError("Chapter not found in XML.")

        if style:
            chapter.attrs["style"] = style
        else:
            del chapter.attrs["style"]

        self.save_chapter_metadata()

    def get_image_style(self, image_xml: Tag) -> str:
        from artifact_editor.images.style_selection import resolve_image_style
        return resolve_image_style(self, image_xml)

    def get_prompt(self, image_xml: Tag) -> str:
        """
        Get the prompt for a given image, if it exists.
        """
        from artifact_editor.props.props import include_in_prompt
        from artifact_editor.images.script_shots import plain
        return plain(image_xml, include_in_prompt(self, image_xml, as_str(image_xml.attrs.get("prompt") or "")))

    def get_last_frame(
        self,
        image_xml: Tag,
        frame_index: int | None = None,
        recursed: bool = False,
        video_index: int | None = None,
    ) -> str | None:
        """
        If this image is part of a video, get the filename of the last frame.
        """
        log.info(
            "get_last_frame()",
            image_xml_index=image_xml.attrs["index"],
            frame_index=frame_index,
        )

        paragraph_xml = image_xml.find_parent("paragraph")
        if paragraph_xml is None:
            log.error("Image does not have a parent paragraph.")
            return None

        # Source pan/zoom motion has no MP4 or extracted frame directory until
        # the chapter is rendered. Materialize its actual endpoint so callers
        # that chain images receive the zoomed final crop, not the original still.
        if frame_index is None:
            from artifact_editor.images.source_motion import (
                active_motion,
                output_size,
                render_frame,
            )

            motion = active_motion(image_xml)
            if motion:
                from artifact_editor.images.animation_source import animation_filename

                paragraph_dir = os.path.join(
                    const.LIBRARY_DIR,
                    self.get_paragraphdir(as_int(paragraph_xml.attrs["index"])),
                )
                if animation_filename(image_xml, paragraph_dir):
                    motion = None
            if motion:
                from artifact_editor.images.source import source_image_path

                source_filename = (str(source_image_path(self, image_xml['source_image']))
                                   if image_xml.get('source_image') else self.get_image_filename(image_xml))
                if source_filename and os.path.isfile(source_filename):
                    source_stat = os.stat(source_filename)
                    target_size = output_size(self, image_xml)
                    fingerprint = md5(
                        json.dumps(
                            [source_stat.st_mtime_ns, source_stat.st_size, motion, target_size],
                            sort_keys=True,
                        ).encode()
                    ).hexdigest()[:16]
                    output_dir = os.path.join(
                        const.LIBRARY_DIR,
                        self.get_paragraphdir(as_int(paragraph_xml.attrs["index"])),
                        "animation",
                    )
                    last_frame = os.path.join(
                        output_dir,
                        f"image_{as_int(image_xml.attrs['index']):06d}_source_motion_{fingerprint}_last.png",
                    )
                    if not os.path.isfile(last_frame):
                        os.makedirs(output_dir, exist_ok=True)
                        with Image.open(source_filename) as source_image:
                            render_frame(source_image, motion, 1.0, target_size).save(last_frame)
                    return last_frame

        if video_index is None:
            # all animation dirs for this image, regardless of video_index, we're going to start looking
            # for last frame in the highest sorted dirname.
            all_animation_dirs = glob.glob(
                os.path.join(
                    const.LIBRARY_DIR,
                    self.get_paragraphdir(as_int(paragraph_xml.attrs["index"])),
                    "animation",
                    f"image_{as_int(image_xml.attrs['index']):06d}_*",
                )
            )
        else:
            # we are looking for a specific video_index, so we only want the animation dir for that video_index.
            # rather unnecessary glob for easy consistency.
            all_animation_dirs = glob.glob(
                os.path.join(
                    const.LIBRARY_DIR,
                    self.get_paragraphdir(as_int(paragraph_xml.attrs["index"])),
                    "animation",
                    f"image_{as_int(image_xml.attrs['index']):06d}_{video_index:02d}",
                )
            )

        # Frame extraction keeps an adjacent ``.extract.lock`` file next to
        # each frame directory. The image-number glob also matches that lock,
        # so discard non-directories before attempting to enumerate frames.
        all_animation_dirs = [
            animation_dir for animation_dir in all_animation_dirs
            if os.path.isdir(animation_dir)
        ]

        def animation_frames(animation_dir):
            # Ignore extraction markers and lock files; only extracted images
            # are valid frame candidates. Glob also tolerates a directory
            # being removed by a concurrent re-extraction.
            return sorted(
                frame for frame in glob.glob(os.path.join(animation_dir, "*.png"))
                if os.path.isfile(frame)
            )

        if frame_index:
            # Absolute frame_index across all video_index values.
            index_to_fn: list[str] = []
            for animation_dir in sorted(all_animation_dirs):
                index_to_fn.extend(animation_frames(animation_dir))

            frame_index = min(frame_index, len(index_to_fn) - 1)

            if frame_index >= 0:
                log.info(
                    "Index of %s frame constructed, selecting frame %s",
                    len(index_to_fn),
                    frame_index,
                )
                return index_to_fn[frame_index]

        # the last frame, start with highest numbered animation dir
        for animation_dir in sorted(all_animation_dirs, reverse=True):
            frames = animation_frames(animation_dir)
            if frames:
                return frames[-1]

        if not recursed:
            # re-generate the frames from the video file(s) (if it/they exist(s))
            self.video_to_frames(image_xml)
            return self.get_last_frame(
                image_xml, frame_index=frame_index, recursed=True
            )

        # fallback to the image.src
        return self.get_image_filename(image_xml)

    def video_to_frames(self, image_xml: Tag):
        """
        Convert a video into frames, and return the list of frame filenames.
        Dupe of tools.extract_frames() (oops)
        """
        video_fn = None
        for video_index in range(as_int(image_xml.attrs.get("animation_count", 1))):
            image_fn = self.get_image_filename(image_xml)

            if image_fn is None:
                log.error(
                    "Image filename is None, cannot extract frames from video.",
                    image_xml_index=image_xml.attrs["index"],
                )
                return

            if video_index == 0:
                video_fn = image_fn.replace(".png", ".mp4")
            else:
                video_fn = image_fn.replace(".png", f"_{video_index:02d}.mp4")

            # A missing animation output is common while a workflow is being
            # generated (or after it fails). Don't invoke ffmpeg with a path
            # that cannot exist; get_last_frame() will fall back to the still.
            if not os.path.isfile(video_fn):
                log.warning("Animation video does not exist; skipping frame extraction", video_fn=video_fn)
                continue

            paragraph = image_xml.find_parent("paragraph")
            if paragraph is None:
                raise ValueError("Image not inside a paragraph in XML.")

            output_dir = os.path.join(
                const.LIBRARY_DIR,
                self.get_paragraphdir(as_int(paragraph.attrs["index"])),
                "animation",
                f"image_{as_int(image_xml.attrs['index']):06d}_{video_index:02d}",
            )

            tools.extract_frames(video_fn, output_dir)

        if not video_fn or not os.path.exists(video_fn):
            log.error("Video file does not exist", video_fn=video_fn)

    def get_phrase_workflow(
        self,
        phrase_xml: Tag | None,
        workflow_name: str,
        template_environment: dict[str, str | int | float] | None,
    ) -> str:
        """
        Get the workflow for a given phrase XML element and workflow name.
        If a template environment is provided, it will be used to provide variables
        to the workflow template during its generation.

        Returns the filename of the generated workflow JSON file.
        """
        if template_environment is None:
            template_environment = {}

        try:
            glob_path = os.path.join(
                const.COMFY_DIRS["artifactserver"]["WORKFLOW_TEMPLATES_DIR"],
                f"phrase.{workflow_name}.*.json",
            )
            log.info("Looking for template", glob_path=glob_path)
            template_fn = glob.glob(glob_path)[0]
        except IndexError:
            log.error(
                "No workflow template found for workflow_name",
                workflow_name=f"phrase.{workflow_name}.*.json",
                templates_dir=const.COMFY_DIRS["artifactserver"][
                    "WORKFLOW_TEMPLATES_DIR"
                ],
            )
            raise FileNotFoundError(
                f"No workflow template found for workflow_name: phrase.{workflow_name}.*.json"
            )

        return self.get_phrase_workflow_by_filename(
            phrase_xml=phrase_xml,
            workflow_filename=template_fn,
            template_environment=template_environment,
        )

    def get_phrase_workflow_by_filename(
        self,
        phrase_xml: Tag | None,
        workflow_filename: str,
        template_environment: dict[str, str | int | float] | None,
    ):
        """
        Returns the filename of a workflow JSON file
        created inside your workflow directory.
        """

        if template_environment is None:
            template_environment = {}

        with open(workflow_filename, "r") as f:
            workflow: dict[str, Any] = json.load(f)

        # Set helpful variables we want to have available to the workflow
        out_nodes = []
        for node in workflow.get("nodes", []):
            # apply any transformations based on template_environment
            # voice index valid 0-10 for blending kokoro voices

            # template_environment[f"SPEAKER_{voice_index:02d}_NAME"] = voice_dict["id"]
            # template_environment[f"SPEAKER_{voice_index:02d}_WEIGHT"] = int(voice_dict["strength"]) / 100
            # template_environment["TEXT"] = spoken_text.strip().replace("\n", " ")
            # template_environment["FILENAME_PREFIX"] = os.path.join("audio", os.path.basename(outputfile))
            # template_environment["PRONUNCIATION_DIR"] = os.path.join(
            # template_environment["PRONUNCIATION_FILENAME"] = os.path.basename(outputfile).replace(".wav", ".pronunciation")

            # Actual
            # "TEXT": "THE MOUSE, THE CAT, AND THE COCK",
            # "FILENAME_PREFIX": "audio/ph_0_THE_MOUSE__THE_CAT__AND_T_af306568_d3a9.wav",
            # "PRONUNCIATION_DIR": "/root/ComfyUI/output/audio",
            # "PRONUNCIATION_FILENAME": "ph_0_THE_MOUSE__THE_CAT__AND_T_af306568_d3a9.pronunciation"

            # Actual output (thats right):
            # /output/audio/ph_0_THE_MOUSE__THE_CAT__AND_T_af306568_d3a9.wav.wav_00001.flac

            if node["type"] == "KokoroGenerator":
                text_value = template_environment.get(
                    "TEXT", phrase_xml.get_text() if phrase_xml is not None else ""
                )
                language_value = template_environment.get(
                    "LANGUAGE",
                    node.get("widgets_values_named", {}).get(
                        "lang", "English (American)"
                    ),
                )
                widget_values = list(node.get("widgets_values", []))
                pronunciation_value = template_environment.get("PRONUNCIATION", "")
                while len(widget_values) < 4:
                    widget_values.append(None)
                widget_values[0] = text_value
                widget_values[2] = language_value
                widget_values[3] = pronunciation_value
                node["widgets_values"] = widget_values
                node.setdefault("widgets_values_named", {}).update(
                    {"text": text_value, "lang": language_value, "pronunciation": pronunciation_value}
                )

            elif node["type"] == "KokoroWeightedSpeaker":
                if node["title"] == "Required Voice Selection":
                    # the one required voice
                    node["widgets_values"] = [
                        template_environment.get("SPEAKER_00_NAME", ""),
                        template_environment.get("SPEAKER_00_WEIGHT", ""),
                    ]
                else:
                    # any other voice layers with the weights
                    voice_layer_index = int(node["title"].split()[-1])
                    node["widgets_values"] = [
                        template_environment.get(
                            f"SPEAKER_{voice_layer_index:02d}_NAME", ""
                        ),
                        template_environment.get(
                            f"SPEAKER_{voice_layer_index:02d}_WEIGHT", ""
                        ),
                    ]

            elif node["type"] == "SaveAudio" and template_environment:
                outputfile = (
                    as_str(template_environment.get("FILENAME_PREFIX", "sample"))
                    + ".wav"
                )
                node["widgets_values"] = [outputfile]
                node["widgets_values_named"]["filename"] = outputfile

            elif node["type"] == "saveText":
                node["widgets_values"] = [
                    template_environment["FILENAME_PREFIX"],
                    "txt",
                ]
                node["widgets_values_named"] = {
                    "filename_prefix": template_environment["FILENAME_PREFIX"],
                    "file_extension": "txt",
                }
            elif node["type"] == "easy saveText":
                node["widgets_values"] = [
                    template_environment["PRONUNCIATION_DIR"],
                    template_environment["PRONUNCIATION_FILENAME"],
                    "txt",
                    True,
                ]
                node["widgets_values_named"] = {
                    "output_file_path": template_environment["PRONUNCIATION_DIR"],
                    "file_name": template_environment["PRONUNCIATION_FILENAME"],
                    "file_extension": "txt",
                    "overwrite": True,
                }

            out_nodes.append(node)

        workflow["nodes"] = out_nodes
        workflow_name = os.path.splitext(os.path.basename(workflow_filename))[0]
        phrase_identifier = None
        if phrase_xml is not None:
            phrase_identifier = phrase_xml.get("index") or phrase_xml.get("id")
        if not phrase_identifier:
            output_prefix = template_environment.get("FILENAME_PREFIX")
            phrase_identifier = (
                os.path.splitext(os.path.basename(as_str(output_prefix)))[0]
                if output_prefix
                else "unlinked"
            )
        phrase_identifier = re.sub(r"[^A-Za-z0-9_-]+", "_", as_str(phrase_identifier))
        workflow_fn = os.path.join(
            const.COMFY_DIRS["artifactserver"]["WORKFLOWS_DIR"],
            f"{self.nice}_phrase_{phrase_identifier}_{workflow_name}.json",
        )

        with open(workflow_fn, "w") as f:
            json.dump(workflow, f, indent=2)

        return os.path.basename(workflow_fn)

    def get_workflow(
        self,
        image_xml: Tag,
        workflow_name: str,  # flux_phrasechain
        video_index: int | None = None,
        template_environment: dict[str, str] | None = None,
        force_name: str | None = None,
        use_image_source: bool = False,
    ):
        """
        We want the indicated workflow, with variables based on
        the provided image_xml and surrounding material.

        template_environment is an override dict.
        """
        # we load the workflow template,
        # fill in the variables,
        # save a copy in the workflow directory with a suitable filename
        # return the name of that file.

        # It is easy to go from there to a one-click workflow load.

        # ui.ti2i.flux_phrasechain-Flux Klein Image Edit.json
        #               ^-- workflow_name, global unique.
        #
        if template_environment is None:
            template_environment = {}

        try:
            template_fn = glob.glob(
                os.path.join(
                    const.COMFY_DIRS["artifactserver"]["WORKFLOW_TEMPLATES_DIR"],
                    f"ui.*.{workflow_name}*.json",
                )
            )[0]
        except IndexError:
            log.error(
                "No workflow template found for workflow_name",
                workflow_name=f"ui.*.{workflow_name}*.json",
                templates_dir=const.COMFY_DIRS["artifactserver"][
                    "WORKFLOW_TEMPLATES_DIR"
                ],
            )
            return None

        return self.get_workflow_by_filename(
            image_xml=image_xml,
            workflow_filename=template_fn,
            video_index=video_index,
            template_environment=template_environment,
            force_name=force_name,
            use_image_source=use_image_source,
            draw_missing_references=True,
        )

    def get_workflow_by_filename(
        self,
        image_xml: Tag,
        workflow_filename: str,
        video_index: int | None = None,
        template_environment: dict[str, str] | None = None,
        force_name: str | None = None,
        use_image_source: bool = False,
        draw_missing_references: bool = False,
    ) -> str:
        """
        Returns the filename of a workflow JSON file
        created inside your workflow directory.

        image_xml: BeautifulSoup Tag for an <image> block

        workflow_filename: filename of a /template JSON

        video_index: if this is a video, it may be part of a sequence of videos.  If that is the case, which number in the
        sequence is it? (matters for file naming reasons)

        template_environment: dict of variable overrides for the workflow template.

        force_name: if provided, this will be used as the output filename for the workflow JSON, instead of the generated name.
        """
        with open(workflow_filename, "r") as f:
            workflow = json.load(f)

        try:
            workflow_name = os.path.splitext(os.path.basename(workflow_filename))[
                0
            ].split(".", 2)[2]
        except IndexError:
            workflow_name = os.path.splitext(os.path.basename(workflow_filename))[0]

        template_environment = dict(template_environment or {})
        h3_last_frame = template_environment.pop("H3_LAST_FRAME_PATH", None)
        reference_template = workflow.get('extra', {}).get('bookadaptor', {}).get('character_references', False)
        if reference_template and image_xml.name == 'image' and video_index in (None, ''):
            from artifact_editor.characters.loras import template_references
            template_environment['CHARACTER_REFERENCES'] = template_references(
                self, image_xml, strength_scale=workflow['extra']['bookadaptor'].get('character_lora_strength_scale', 1.0))
        from artifact_editor import presentation
        if image_xml.name == "image":
            if video_index not in (None, ""):
                from artifact_editor.images.animation_quality import (
                    animation_output_size,
                    dimensions_for_quality,
                    prepare_animation_source,
                )

                # Repair must leave both existing stills untouched.
                target_size = (animation_output_size(self, image_xml) if h3_last_frame
                               else prepare_animation_source(self, image_xml))
                if workflow_name.split("_", 1)[0] == "h3turbo":
                    model_width, model_height = dimensions_for_quality(
                        image_xml.get("animation_quality", "low"), *target_size
                    )
                    template_environment.setdefault("WIDTH", model_width)
                    template_environment.setdefault("HEIGHT", model_height)
                elif presentation.is_video(self) and workflow_name.split("_", 1)[0] != "h3ref":
                    # H3 Reference takes its shape from the still. The others would draw a square.
                    model_width, model_height = presentation.drawing_size(target_size)
                    template_environment.setdefault("WIDTH", model_width)
                    template_environment.setdefault("HEIGHT", model_height)
            elif os.path.basename(workflow_filename).split(".")[1] in ("t2i", "ti2i", "ref2i"):
                picture_width, picture_height = presentation.picture_size(self)
                template_environment.setdefault("UPSCALE_WIDTH", picture_width)
                template_environment.setdefault("UPSCALE_HEIGHT", picture_height)
                if presentation.is_video(self):
                    model_width, model_height = presentation.drawing_size((picture_width, picture_height))
                    template_environment.setdefault("WIDTH", model_width)
                    template_environment.setdefault("HEIGHT", model_height)

        height = int(template_environment.get("HEIGHT", 1024))
        width = int(template_environment.get("WIDTH", 1024))

        try:
            duration_in_frames = self.get_image_frames(image_xml)
        except AttributeError:
            duration_in_frames = 1

        duration_in_seconds = duration_in_frames / const.FPS

        # Global samplers pass a chapter stub rather than a paragraph image.
        source_image = (
            self.get_image_filename(image_xml) if image_xml.name == "image" else None
        )
        if video_index not in [None, ""] and not use_image_source:
            source_image = self.get_last_frame(image_xml, video_index=video_index)

        # our last frame generally the _next_ image.
        last_frame = None
        if image_xml.attrs.get("styler_sample") != "true":
            try:
                next_image_xml = self.get_image(as_int(image_xml.attrs["index"]) + 1)
                if next_image_xml:
                    next_image_filename = self.get_image_filename(next_image_xml)
                    if next_image_filename:
                        last_frame = os.path.basename(next_image_filename)
            except TypeError:
                last_frame = None
            except KeyError:
                last_frame = None

        if not last_frame:
            last_frame = source_image

        # reasonable default
        prior_frame = None
        if image_xml.attrs.get("styler_sample") != "true":
            try:
                prior_image_xml = self.get_image(as_int(image_xml.attrs["index"]) - 1)
                if prior_image_xml:
                    prior_image_filename = self.get_image_filename(prior_image_xml)
                    if prior_image_filename:
                        prior_frame = os.path.basename(prior_image_filename)
            except TypeError:
                prior_frame = None
            except KeyError:
                prior_frame = None

        if os.path.basename(workflow_filename).startswith("ui.ref2i."):
            from artifact_editor.chapter.scenes import active_scene, scene_image_path
            from artifact_editor.ref2i import prepare_workflow, reference_inputs
            scene = active_scene(image_xml)
            reference_scene_image = (
                (scene_image_path(self, scene, const.LIBRARY_DIR) if scene.get("src") else None)
                if scene is not None else source_image
            )
            if image_xml.has_attr('sequence_parent'):
                from artifact_editor.images.extensions import (
                    sequence_root,
                    source_mode,
                    workflow_inputs,
                )
                for key, value in workflow_inputs(self, image_xml).items():
                    template_environment.setdefault(key, value)
                from artifact_editor.ref2i import extension_references, reference_instructions
                from artifact_editor.characters.characters import get_book_catalog
                from artifact_editor.characters.narrator import narrator_is_character
                final_cast = template_environment.pop('FINAL_CAST', None)
                rebuild_cast = template_environment.pop('CAST_REBUILD', False)
                repair_image = template_environment.get('CAST_REPAIR_IMAGE')
                if repair_image:
                    template_environment['IMAGE_1'] = repair_image
                    references = [{'slot': 'IMAGE_1', 'image': '<image1>', 'kind': 'continuation',
                                   'name': 'Previous candidate for cast repair', 'path': Path(repair_image)}]
                else:
                    root = self.get_image(int(sequence_root(image_xml)))
                    group_image = self.get_image_filename(root) if root is not None else None
                    references = extension_references(
                        template_environment['IMAGE_1'], None if rebuild_cast else group_image,
                        os.path.join(const.LIBRARY_DIR, self.chapterdir), image_xml,
                        character_catalog=get_book_catalog(self),
                        allow_narrator=narrator_is_character(self),
                        generation_chapter=self if draw_missing_references else None,
                        excluded_portraits=template_environment.pop('EXCLUDED_PORTRAITS', ()),
                        supporting_portraits=template_environment.pop('SUPPORTING_PORTRAITS', ()),
                    )
                    if final_cast is not None:
                        from artifact_editor.ref2i import redraw_instructions
                        template_environment['PROMPT'] += '\n' + redraw_instructions(references, final_cast)
                    else:
                        template_environment['PROMPT'] += '\n' + reference_instructions(references)
            elif template_environment.get('CAST_REPAIR_IMAGE'):
                repair_image = template_environment['CAST_REPAIR_IMAGE']
                template_environment['IMAGE_1'] = repair_image
                references = [{'slot': 'IMAGE_1', 'image': '<image1>', 'kind': 'continuation',
                               'name': 'Still being corrected', 'path': Path(repair_image)}]
                references += [{'slot': f'IMAGE_{number}', 'image': f'<image{number}>', 'kind': kind, 'name': name, 'path': Path(path)}
                               for number, (kind, name, path) in enumerate(template_environment.pop('CAST_REPAIR_ALSO', ()), 2)]
            else:
                from artifact_editor.characters.narrator import narrator_is_character
                from artifact_editor.characters.characters import get_book_catalog
                references = reference_inputs(
                    reference_scene_image, os.path.join(const.LIBRARY_DIR, self.chapterdir), image_xml,
                    allow_narrator=narrator_is_character(self),
                    generation_chapter=self if draw_missing_references else None,
                    character_catalog=get_book_catalog(self),
                )
            prepare_workflow(
                workflow, references,
                const.COMFY_DIRS["artifactserver"]["INPUT_DIR"],
                template_environment,
            )

        is_h3_reference = any(node.get('type') == 'MiniMaxH3ReferenceToVideo'
                              for node in workflow.get('nodes', []))
        if is_h3_reference:
            from artifact_editor.images.h3_reference import prepare_workflow
            video_tag = f"_{int(video_index):02d}" if video_index not in (None, '') else '_00'
            prepare_workflow(
                workflow, self, image_xml, const.COMFY_DIRS['artifactserver']['INPUT_DIR'],
                template_environment.get('ANIMATION_PROMPT', image_xml.get('animation_prompt')
                                         or image_xml.get(f'animation_prompt{video_tag}', '')),
            )

        # we've got a _lot_ of variables to fill in.
        out_nodes = []
        for node in workflow.get("nodes", []):
            # Named primitive inputs support structured values as JSON text,
            # allowing templates to add list/object inputs without new node cases.
            variable = node.get('title')
            if (node.get('type') in ('PrimitiveString', 'PrimitiveStringMultiline')
                    and variable in template_environment):
                value = template_environment[variable]
                if not isinstance(value, str):
                    value = json.dumps(value, ensure_ascii=False)
                node['widgets_values'] = [value]
                node['widgets_values_named'] = {'value': value}
            # Some ComfyUI UI templates expose a primitive variable as a
            # linked input on a custom node. The API conversion can retain
            # the custom node's original widget value (for H3 Turbo, the
            # five second default) even though the linked primitive was
            # updated above. Keep the custom node's widget in sync as well.
            widget_offset = 0
            widget_values = node.get("widgets_values")
            if isinstance(widget_values, list):
                for workflow_input in node.get("inputs", []):
                    widget = workflow_input.get("widget")
                    if not widget:
                        continue
                    input_name = workflow_input.get("name")
                    environment_key = {
                        "width": "WIDTH",
                        "height": "HEIGHT",
                        "value_1": "DURATION",
                        "noise_seed": "SEED",
                    }.get(input_name)
                    if environment_key == "DURATION":
                        value = duration_in_seconds
                    else:
                        value = template_environment.get(environment_key) if environment_key else None
                    if value is not None and widget_offset < len(widget_values):
                        value = float(value) if environment_key == "DURATION" else value
                        widget_values[widget_offset] = value
                        node.setdefault("widgets_values_named", {})[input_name] = value
                        if (
                            environment_key == "DURATION"
                            and workflow_name.startswith("h3turbo")
                            and workflow_input.get("link") is not None
                        ):
                            duration_link = workflow_input["link"]
                            workflow_input["link"] = None
                            workflow["links"] = [
                                link for link in workflow.get("links", [])
                                if link[0] != duration_link
                            ]
                    widget_offset += 1

            if "SEED" in template_environment:
                named = node.get("widgets_values_named", {})
                for seed_key in ("seed", "noise_seed"):
                    if seed_key in named:
                        named[seed_key] = int(template_environment["SEED"])
                        seed_index = None
                        widget_offset = 0
                        for workflow_input in node.get("inputs", []):
                            widget = workflow_input.get("widget")
                            if not widget:
                                continue
                            if seed_key in (workflow_input.get("name"), widget.get("name")):
                                seed_index = widget_offset
                                break
                            widget_offset += 1
                        if seed_index is None:
                            seed_index = list(named).index(seed_key)
                        node["widgets_values"][seed_index] = named[seed_key]
            if node.get("type") == "LoadImage":
                if node.get("title") in ["INPUT_IMAGE", "FIRST_FRAME"]:
                    if source_image:
                        target = os.path.join(
                            const.COMFY_DIRS["artifactserver"]["INPUT_DIR"],
                            os.path.basename(source_image),
                        )

                        log.info("Copying %s to %s", source_image, target)

                        shutil.copyfile(source_image, target)
                        node["widgets_values"] = [os.path.basename(target), "image"]
                        node["widgets_values_named"] = {
                            "image": os.path.basename(target),
                            "upload": "image",
                        }

                if node.get("title") in ["LAST_FRAME"]:
                    if last_frame:
                        target = os.path.join(
                            const.COMFY_DIRS["artifactserver"]["INPUT_DIR"],
                            os.path.basename(last_frame),
                        )

                        log.info("Copying %s to %s", last_frame, target)

                        shutil.copyfile(last_frame, target)
                        node["widgets_values"] = [os.path.basename(target), "image"]
                        node["widgets_values_named"] = {
                            "image": os.path.basename(target),
                            "upload": "image",
                        }

            elif node.get("type") == "PrimitiveString":
                if node.get("title") in ["FILE_NAME", "FILENAME_PREFIX"]:
                    if "FILENAME_PREFIX" in template_environment:
                        filename_prefix = template_environment["FILENAME_PREFIX"]
                    else:
                        filename_prefix = f"{self.nice}_img_{image_xml.attrs['index']}_{workflow_name}"
                        if video_index not in [None, ""]:
                            filename_prefix += f"_{video_index:02d}"

                    node["widgets_values"] = [filename_prefix]
                    node["widgets_values_named"] = {"value": filename_prefix}

                elif node.get("title") in ["PREVIOUS_IMAGE", "PRIOR_FRAME"]:
                    node["widgets_values"] = [prior_frame]
                    node["widgets_values_named"] = {"value": prior_frame}

                elif node.get("title") in ["INPUT_IMAGE_PATH"]:
                    node["widgets_values"] = [const.COMFY_DIRS["comfyui"]["INPUT_DIR"]]
                    node["widgets_values_named"] = {
                        "value": const.COMFY_DIRS["comfyui"]["INPUT_DIR"]
                    }

                elif node.get("title") in ["OUTPUT_DIR"]:
                    node["widgets_values"] = [
                        const.COMFY_DIRS["comfyui"]["OUTPUT_DIR"],
                    ]
                    node["widgets_values_named"] = {
                        "value": const.COMFY_DIRS["comfyui"]["OUTPUT_DIR"]
                    }

                elif node.get("title") in ["PROMPT_FN"]:
                    if "index" in image_xml.attrs:
                        prompt_fn = f"{self.nice}_img_{image_xml.attrs['index']}_{workflow_name}.prompt"
                    else:
                        prompt_fn = f"{self.nice}_{workflow_name}.prompt"

                    node["widgets_values"] = [prompt_fn]
                    node["widgets_values_named"] = {"value": prompt_fn}

                elif node.get("title") in ["SCENE_DESCRIPTION_FN"]:
                    if "index" in image_xml.attrs:
                        scene_description_fn = f"{self.nice}_img_{image_xml.attrs['index']}_{workflow_name}.txt"
                    else:
                        scene_description_fn = f"{self.nice}_{workflow_name}.txt"
                    node["widgets_values"] = [scene_description_fn]
                    node["widgets_values_named"] = {"value": scene_description_fn}

                elif node.get("title") in ["LAST_FRAME"]:
                    if last_frame:
                        node["widgets_values"] = [last_frame]
                        node["widgets_values_named"] = {"value": last_frame}
                    else:
                        log.warning(
                            "No last frame found for node %s", node.get("title")
                        )

            elif node.get("type") == "PrimitiveInt":
                if node.get("title") == "HEIGHT":
                    node["widgets_values"] = [height, "fixed"]
                    node["widgets_values_named"] = {"value": height, "fixed": "fixed"}
                elif node.get("title") == "WIDTH":
                    node["widgets_values"] = [width, "fixed"]
                    node["widgets_values_named"] = {"value": width, "fixed": "fixed"}

            elif node.get("type") == "PrimitiveFloat":
                if node.get("title") in ["DURATION"]:
                    node["widgets_values"] = [float(duration_in_seconds)]
                    node["widgets_values_named"] = {
                        "value": float(duration_in_seconds)
                    }

            elif node.get("type") == "PrimitiveStringMultiline":
                if node.get("title") in ["META"]:
                    metadata = (self.get_meta_dict()
                                if image_xml.name == "image" and image_xml.attrs.get("styler_sample") != "true"
                                else {})
                    value = json.dumps(metadata, indent=2).replace(
                        "\n", r"\n"
                    )
                    node["widgets_values"] = [value]
                    node["widgets_values_named"] = {"value": value}

                elif node.get("title") in ["NEGATIVE_PROMPT"]:
                    negative_prompt = (
                        "pc game, console game, video game, cartoon, childish, ugly"
                    )
                    node["widgets_values"] = [negative_prompt]
                    node["widgets_values_named"] = {"value": negative_prompt}

                elif node.get("title") in ["SYSTEM_PROMPT"]:
                    system_prompt = (
                        "You are a helpful assistant for generating images based on the text of a book.  You are given a snippet of text from the book, and you use that snippet to generate an image that captures the essence of that text.  You have access to the full text of the book, but you should focus on the snippet provided.  You can also use the scene description and meta information to inform your image generation.  Your goal is to create an image that is faithful to the source material and captures the mood and details of the scene.",
                    )
                    node["widgets_values"] = [system_prompt]
                    node["widgets_values_named"] = {"value": system_prompt}

                elif node.get("title") == "ANIMATION_PROMPT":
                    video_tag = f"_{int(video_index):02d}" if video_index not in [None, ""] else "_00"
                    prompt = template_environment.get(
                        "ANIMATION_PROMPT",
                        image_xml.attrs.get("animation_prompt")
                        or image_xml.attrs.get(f"animation_prompt{video_tag}", ""),
                    )
                    from artifact_editor.images.animation_prompt import (
                        expand_character_references,
                    )
                    from artifact_editor.images.extensions import (
                        segment_animation_prompt,
                    )
                    from artifact_editor.images.h3_prompt import is_structured_base_prompt
                    if not is_h3_reference and not is_structured_base_prompt(workflow_filename, prompt):
                        prompt = expand_character_references(self, image_xml, prompt)
                        prompt = segment_animation_prompt(image_xml, prompt)
                        from artifact_editor.chapter.plot_outline import (
                            shot_plot_context,
                        )
                        if image_xml.name == 'image' and image_xml.get('styler_sample') != 'true':
                            prompt += shot_plot_context(self, image_xml, animation=True)
                    from artifact_editor.images.script_shots import plain
                    prompt = plain(image_xml, prompt)
                    node["widgets_values"] = [prompt]
                    node["widgets_values_named"] = {"value": prompt}

                elif node.get("title") in ["PROMPT"]:
                    prompt = (
                        template_environment["PROMPT"]
                        if "PROMPT" in template_environment
                        else self.get_prompt(image_xml)
                    )
                    if ("PROMPT" not in template_environment and image_xml.name == "image"
                            and image_xml.get("styler_sample") != "true"):
                        from artifact_editor.chapter.plot_outline import (
                            shot_plot_context,
                        )
                        prompt += shot_plot_context(self, image_xml)
                    node["widgets_values"] = [prompt]
                    node["widgets_values_named"] = {"value": prompt}

                elif node.get("title") in ["SCENE"]:
                    # Global style samples have no book scene or source passage.
                    scene = (self.get_scene(image_xml)
                             if image_xml.name == "image" and image_xml.attrs.get("styler_sample") != "true"
                             else {})
                    value = json.dumps(scene, indent=2, ensure_ascii=False)
                    node["widgets_values"] = [value]
                    node["widgets_values_named"] = {"value": value}

                elif node.get("title") in ["SOURCE"]:
                    # the portion of the text between this image and the next image.
                    next_phrase = image_xml.find_next("phrase")
                    next_image = image_xml.find_next("image")

                    phrase_before_next_image = None
                    if next_image:
                        phrase_before_next_image = next_image.find_previous("phrase")

                    if (
                        next_phrase is not None
                        and next_image is not None
                        and phrase_before_next_image is not None
                    ):
                        our_source = self.get_paragraph_snippet(
                            image_xml,
                            context_before=3,
                            context_after=0,
                            focus_marker="FOCUS_PARAGRAPH",
                            focus_phrases=list(
                                range(
                                    as_int(next_phrase.attrs["index"]),
                                    1 + as_int(phrase_before_next_image.attrs["index"]),
                                )
                            ),
                        )
                    else:
                        our_source = ""
                    value = json.dumps(our_source, indent=2).replace("\n", r"\n")
                    node["widgets_values"] = [value]
                    node["widgets_values_named"] = {"value": value}

            elif node.get("type") == "CustomStyler":
                if node.get("title") in ["STYLE"] and image_xml.name == "image":
                    style_tag = self.get_image_style(image_xml)
                    style = styles.Style(style_tag)
                    log.warning(
                        "** Using style %s for image %s",
                        style,
                        image_xml.attrs["index"],
                    )
                    node["widgets_values"][2] = style.name
                    node["widgets_values_named"]["Custom"] = style.name
            else:
                log.info("Skipping node type: %s", node.get("type"))

            out_nodes.append(node)

        workflow["nodes"] = out_nodes

        if h3_last_frame:
            from artifact_editor.images.h3_repair import connect_last_frame
            connect_last_frame(workflow, h3_last_frame,
                               const.COMFY_DIRS["artifactserver"]["INPUT_DIR"])

        # Final sizing for Library and Theater Generate Image workflows.
        # It stays inside the ComfyUI graph so the collected candidate is
        # already at the selected film dimensions.
        if "UPSCALE_WIDTH" in template_environment and "UPSCALE_HEIGHT" in template_environment:
            save_node = next(
                (node for node in workflow["nodes"] if node.get("type") == "SaveImage"),
                None,
            )
            if save_node is None:
                raise ValueError("The selected image workflow has no SaveImage node for final sizing")
            image_input = next(
                (item for item in save_node.get("inputs", []) if item.get("name") == "images"),
                None,
            )
            if image_input is None or image_input.get("link") is None:
                raise ValueError("The selected image workflow has no connected image input to scale")
            source_link_id = image_input["link"]
            source_link = next(
                (link for link in workflow.get("links", []) if link[0] == source_link_id),
                None,
            )
            if source_link is None:
                raise ValueError("Could not find the image workflow's SaveImage connection")

            node_id = max(
                [int(node.get("id", 0)) for node in workflow["nodes"]]
                + [int(workflow.get("last_node_id", 0))]
            ) + 1
            link_id = max(
                [int(link[0]) for link in workflow.get("links", [])]
                + [int(workflow.get("last_link_id", 0))]
            ) + 1
            scaled_link_id = link_id + 1
            source_node = next(
                node for node in workflow["nodes"] if node.get("id") == source_link[1]
            )
            source_output = source_node["outputs"][source_link[2]]
            source_output["links"] = [
                existing for existing in (source_output.get("links") or [])
                if existing != source_link_id
            ] + [link_id]
            image_input["link"] = scaled_link_id
            workflow["links"] = [
                link for link in workflow["links"] if link[0] != source_link_id
            ] + [
                [link_id, source_link[1], source_link[2], node_id, 0, "IMAGE"],
                [scaled_link_id, node_id, 0, save_node["id"], 0, "IMAGE"],
            ]
            workflow["nodes"].append({
                "id": node_id,
                "type": "ImageScale",
                "pos": [float(save_node.get("pos", [0, 0])[0]) - 360, float(save_node.get("pos", [0, 0])[1])],
                "size": [315, 130],
                "flags": {},
                "order": max((int(node.get("order", 0)) for node in workflow["nodes"]), default=0) + 1,
                "mode": 0,
                "inputs": [
                    {"name": "image", "type": "IMAGE", "link": link_id},
                    {"name": "upscale_method", "type": "COMBO", "widget": {"name": "upscale_method"}, "link": None},
                    {"name": "width", "type": "INT", "widget": {"name": "width"}, "link": None},
                    {"name": "height", "type": "INT", "widget": {"name": "height"}, "link": None},
                    {"name": "crop", "type": "COMBO", "widget": {"name": "crop"}, "link": None},
                ],
                "outputs": [{"name": "IMAGE", "type": "IMAGE", "links": [scaled_link_id]}],
                "properties": {"Node name for S&R": "ImageScale"},
                "widgets_values": ["lanczos", int(template_environment["UPSCALE_WIDTH"]), int(template_environment["UPSCALE_HEIGHT"]), "disabled"],
                "widgets_values_named": {
                    "upscale_method": "lanczos",
                    "width": int(template_environment["UPSCALE_WIDTH"]),
                    "height": int(template_environment["UPSCALE_HEIGHT"]),
                    "crop": "disabled",
                },
            })
            workflow["last_node_id"] = node_id
            workflow["last_link_id"] = scaled_link_id

        if image_xml.name == "image" and video_index in (None, ""):
            from artifact_editor.loras import apply_to_workflow, image_selection
            if (reference_template or "krea2" in workflow_name.lower()) and image_xml.attrs.get("styler_sample") != "true":
                from artifact_editor.characters.loras import apply_character_loras
                from artifact_editor.book.cover_style import apply_cover_style
                apply_character_loras(self, image_xml, workflow)
                apply_cover_style(self, workflow)
                self.save_image(image_xml)
            elif "zit" in workflow_name.lower():
                apply_to_workflow(workflow, image_selection(self, image_xml))
                if image_xml.attrs.get("styler_sample") != "true":
                    self.save_image(image_xml)
            if presentation.is_video(self) and image_xml.attrs.get("styler_sample") != "true":
                from artifact_editor.directors.video import scene as settled
                from artifact_editor.directors.video.people import facts
                from artifact_editor.images.still_prompt import for_video
                for_video(workflow, correction=template_environment.get("STILL_CORRECTION", ""),
                          name=template_environment.get("FILENAME_PREFIX", ""), people=(known := facts(self, image_xml)),
                          place=settled.told(image_xml),
                          wears=' '.join(settled.wears(image_xml, [tag for tag, row in known.items() if row['seen']])))

        if force_name:
            workflow_fn = os.path.join(
                const.COMFY_DIRS["artifactserver"]["WORKFLOWS_DIR"],
                force_name,
            )
        else:
            # KeyErrors?  Use force_name.
            workflow_fn = os.path.join(
                const.COMFY_DIRS["artifactserver"]["WORKFLOWS_DIR"],
                f"{self.nice}_workflow_{image_xml['index']}_{workflow_name}.json",
            )

        with open(workflow_fn, "w") as f:
            json.dump(workflow, f, indent=2)

        return os.path.basename(workflow_fn)

    get_image_workflow = get_workflow
    get_image_workflow_by_filename = get_workflow_by_filename


    def get_prompt_workflow_by_filename(
        self,
        workflow_filename: str,
        system_prompt: str,
        prompt: str,
        outputfile: str,
    ) -> str:
        return get_prompt_workflow_by_filename(
            workflow_filename=workflow_filename,
            system_prompt=system_prompt,
            prompt=prompt,
            outputfile=outputfile
        )

    def get_comfy_workflow(
        self,
        image_xml: Tag,
        interface: str = "ui",
        mode: str = "*",
        workflow_name: str = "",
        video_index: int | None = None,
        template_environment: dict[str, str | int | float] | None = None,
    ):
        """
        The problem is we don't know if this is an animation or an image gen (or
        text gen);
        """
        log.warning(
            "Obsolete get_comfy_workflow() called.  Rewrite for get_workflow() and comfy.run_workflow_fn()"
        )
        if template_environment is None:
            template_environment = {}

        if interface != "ui":
            log.warning(
                "get_comfy_workflow() !OBSOLETE! called with interface=%s, which is not 'ui'.  This may not work as expected.",
                interface,
            )

        log.info(
            "get_comfy_workflow(image_xml=%s, interface=%s, workflow_name=%s, video_index=%s)",
            image_xml.attrs["index"],
            interface,
            workflow_name,
            video_index,
        )

        video_tag = ""
        if video_index not in [None, ""]:
            video_tag = f"_{video_index:02d}"

        height = 1024
        width = 1024

        # is an image an input to this workflow?  If so we need to copy it to the comfyUI input directory.

        previous_image_xml = self.get_image(as_int(image_xml.attrs["index"]) - 1)
        prior_frame = None

        # reasonable default
        if previous_image_xml:
            prior_image_filename = self.get_image_filename(previous_image_xml)
            if prior_image_filename:
                prior_frame = os.path.basename(prior_image_filename)

        # copy the current version of "this" image as an input image
        source_image = self.get_image_filename(image_xml) or "image.png"

        if video_index == 0:
            # we are a "base" video ie: there is an <image> for us
            # okay.. so we're not a subsequent video in a stream, but we might be the second
            # animation in a paragraph.  In that case our source image is the last frame of the previous animation.
            if previous_image_xml is not None:
                # ok, so not to get too personal, but exactly which frame do you want?
                # we want the frame that corresponds with the duration of the audio track.
                # for this kind of work, we can use the masterplan.
                mplan = self.get_masterplan()
                try:
                    image_plan = mplan.images[as_int(previous_image_xml.attrs["index"])]
                except IndexError:
                    # try again with a new masterplan
                    # TODO: why is this such shit when the video->"regenerate master plan"
                    # appears to be doing it correctly?
                    mplan = self.get_masterplan(force=True)
                    image_plan = mplan.images[as_int(previous_image_xml.attrs["index"])]

                frame_index = image_plan.frames
                prior_frame = self.get_last_frame(
                    previous_image_xml, frame_index=frame_index
                )
            else:
                prior_frame = ""
        elif video_index not in [None, ""]:
            # we are one of the subsequent videos in a sequence of videos, our
            # source image is the last frame of the _previous_ video.
            # (the critical -1 is buried in here)

            # get_comfy_workflow(image_xml=6, interface=ui, workflow_template=LTX23, video_index=1)
            image_index = as_int(image_xml.attrs["index"])

            source_dir = os.path.join(
                const.LIBRARY_DIR,
                self.get_paragraphdir(
                    as_int(image_xml.find_parent("paragraph").attrs["index"])
                ),
                "animation",
                f"image_{image_index:06d}_{video_index - 1:02d}",
            )

            source_image = os.path.join(source_dir, max(os.listdir(source_dir)))
            log.info("Source image for video_index %s is %s", video_index, source_image)

        next_image_xml = self.get_image(as_int(image_xml.attrs["index"]) + 1)
        next_image_src = ""

        if next_image_xml is not None:
            paragraph_xml = next_image_xml.find_parent("paragraph")
            if paragraph_xml is None:
                log.warning("Next image does not have a parent paragraph.")
            else:
                next_image_src = os.path.join(
                    const.LIBRARY_DIR,
                    self.get_paragraphdir(as_int(paragraph_xml.attrs["index"])),
                    as_str(next_image_xml.attrs["src"]),
                )

        if prior_frame is None:
            # we need to survive an os.path.join, even if the result is discarded.
            prior_frame = ""

        files_to_copy = [
            (
                source_image,
                os.path.join(
                    const.COMFY_DIRS["artifactserver"]["INPUT_DIR"],
                    os.path.basename(source_image),
                ),
            ),
            (
                prior_frame,
                os.path.join(
                    const.COMFY_DIRS["artifactserver"]["INPUT_DIR"],
                    os.path.basename(prior_frame),
                ),
            ),
            (
                next_image_src,
                os.path.join(
                    const.COMFY_DIRS["artifactserver"]["INPUT_DIR"],
                    os.path.basename(next_image_src),
                ),
            ),
        ]
        log.info("preparing files_to_copy into comfy", files_to_copy=files_to_copy)

        for source, destination in files_to_copy:
            if not source:
                continue

            log.info(
                "Copying source image to comfyUI input directory",
                source_image=source,
                dest_image=destination,
            )

            if os.path.exists(source) and os.path.isfile(source):
                shutil.copy(source, destination)
            else:
                log.info("Input Image file does not exist", image_fn=source)

        log.info("Using workflow template", workflow_name=workflow_name)

        workflow = comfy.load_workflow_template(interface, mode, workflow_name)

        ####
        # Useful variables for workflow construction.  These get substituted
        # into the workflow template to create the actual workflow.
        ####
        log.info("Gathering Text and Image metadata for workflow construction...")

        animation_prompt = ""
        if video_index not in [None, ""]:
            animation_prompt = as_str(
                image_xml.attrs.get(f"animation_prompt{video_tag}", "")
            )
            log.info(
                "Using animation prompt: %s (from %s)",
                animation_prompt,
                f"animation_prompt{video_tag}",
            )

        negative_prompt = "pc game, console game, video game, cartoon, childish, ugly"
        scene = self.get_scene(image_xml)

        duration_in_frames = self.get_image_frames(image_xml)
        duration_in_seconds = duration_in_frames / const.FPS

        # so we can wildcard to pull output images into the right place.
        filename_prefix = f"{self.nice}_img_{image_xml.attrs['index']}_{workflow_name}"

        if video_index not in [None, ""]:
            filename_prefix += video_tag

        # we want two paragraphs before and two after the paragraph containing this image.
        # we also want to prefix this paragraph with "#FOCUS_PARAGRAPH" so make it easier for the
        # LLM to manipulate it.
        # next_image_xml = image_xml
        # if "ti2i" in modes:
        next_image_xml = self.get_image(as_int(image_xml.attrs["index"]) + 1)

        next_phrase = image_xml.find_next("phrase")

        if next_phrase is not None:
            first_phrase_index = next_phrase.attrs["index"]
        else:
            first_phrase_index = None

        last_phrase_index = None
        if next_image_xml is not None:
            last_phrase = next_image_xml.find_previous("phrase")
            if last_phrase is not None:
                last_phrase_index = last_phrase.attrs["index"]

        log.info(
            "Collecting snippet focused on phrases %s - %s",
            first_phrase_index,
            last_phrase_index,
        )

        our_source = ""
        if first_phrase_index is not None and last_phrase_index is not None:
            our_source = self.get_paragraph_snippet(
                image_xml,
                context_before=3,
                context_after=0,
                focus_marker="FOCUS_PARAGRAPH",
                focus_phrases=list(
                    range(as_int(first_phrase_index), as_int(last_phrase_index) + 1)
                ),
            )

        meta = self.get_meta_dict()
        prompt_fn = f"{self.nice}_img_{image_xml.attrs['index']}_{workflow_name}.prompt"
        # previous_image = image_xml.find_previous_sibling("image")
        scene_description_fn = (
            f"{self.nice}_img_{image_xml.attrs['index']}_{workflow_name}.txt"
        )

        # for first frame/last frame interpolation
        # if prior_frame:
        #     first_frame = os.path.basename(prior_frame)
        # else:
        first_frame = os.path.basename(source_image)

        if next_image_src:
            last_frame = os.path.basename(next_image_src)
        else:
            last_frame = os.path.basename(source_image)

        # for animation workflows the input image is the source_image, which is to say the
        # output of the text-to-image stage.

        # For non-animation workflows, the input image when relevant is the
        # image frame immediately prior to the image we want to draw.
        input_image = os.path.basename(source_image)

        style_name = self.get_image_style(image_xml)
        style = styles.Style(style_tag=style_name)
        log.info("style: %s", style)
        #  Using image style: gothic_manuscript_illumination name=artifact_editor.chapter.chapter

        # the funky "blah:int" syntax is what lets us
        # have a valid json template with {"cow": "{{blah:int}}"} in it
        # and get {"cow": 5} instead of {"cow": "5"} in the final workflow.
        base_template_environment: dict[str, str | int | float] = {
            "WIDTH": str(width),
            "HEIGHT": str(height),
            "DURATION": str(duration_in_seconds),  # float
            "FILENAME_PREFIX": filename_prefix,
            "FILE_NAME": filename_prefix,
            "FIRST_FRAME": first_frame,
            "INPUT_IMAGE_PATH": const.COMFY_DIRS["comfyui"]["INPUT_DIR"],
            "INPUT_IMAGE": input_image,
            "LAST_FRAME": last_frame,
            "META": json.dumps(meta, indent=2),
            "NEGATIVE_PROMPT": negative_prompt,
            "OUTPUT_DIR": const.COMFY_DIRS["comfyui"]["OUTPUT_DIR"],
            "PREVIOUS_IMAGE": os.path.basename(prior_frame),
            "PRIOR_FRAME": os.path.basename(prior_frame)
            if prior_frame is not None
            else "",
            "PRIOR_RESULT": "",
            "PROMPT_FN": prompt_fn,
            "PROMPT": self.get_prompt(image_xml),
            "SCENE_DESCRIPTION_FN": scene_description_fn,
            "SCENE": json.dumps(scene, indent=2),
            "SOURCE": our_source,
            "STYLE": style.name,
            "SYSTEM_PROMPT": "You are a helpful assistant for generating images based on the text of a book.  You are given a snippet of text from the book, and you use that snippet to generate an image that captures the essence of that text.  You have access to the full text of the book, but you should focus on the snippet provided.  You can also use the scene description and meta information to inform your image generation.  Your goal is to create an image that is faithful to the source material and captures the mood and details of the scene.",
        }

        if video_index not in [None, ""]:  # we need 0 to be valid.
            # this is a video.
            base_template_environment["ANIMATION_PROMPT"] = animation_prompt

            if video_index and video_index > 0:
                # our first frame is the last frame of the previous video, not
                # the source image.
                base_template_environment["FIRST_FRAME"] = os.path.join(
                    os.path.basename(source_image)
                )
                base_template_environment["INPUT_IMAGE"] = os.path.join(
                    os.path.basename(source_image)
                )
                # how many frames have we already generated? we can somewhat
                # assume each prior video is 4 seconds long because of the min()
                # calls below.
                prior_video_frames = video_index * 4 * const.FPS
                base_template_environment["TOTAL_FRAMES"] = str(
                    min(
                        duration_in_frames - prior_video_frames,
                        4
                        * const.FPS,  # 4 seconds max, for more you have to chain videos together.
                    )
                )
            else:
                # first video for this image
                base_template_environment["TOTAL_FRAMES"] = str(
                    min(
                        self.get_image_frames(image_xml),
                        4
                        * const.FPS,  # 4 seconds max, for more you have to chain videos together.
                    )
                )

        # overwrite template environment settings from template_envionment arg
        base_template_environment.update(template_environment)

        # workflow = comfy.apply_template_environment(
        #     workflow=workflow,
        #     template_environment=base_template_environment
        # )
        return workflow

    def get_paragraph_snippet(
        self,
        image_xml: Tag,
        context_before: int = 2,
        context_after: int = 1,
        focus_marker: str = "FOCUS PARAGRAPH",
        focus_phrases: list[int] | None = None,
    ) -> str:
        # point 'previous' at the paragraph <context> paragraphs before the one
        # containing this image.
        if focus_phrases is None:
            focus_phrases = []
        else:
            focus_phrases = list(focus_phrases)

        parent_paragraph = image_xml.find_parent("paragraph")
        out = []

        # back 'previous_paragraph' up to the Nth paragraph before the current one
        previous_paragraph = parent_paragraph
        for _ in range(context_before):
            if previous_paragraph is not None:
                previous_paragraph = previous_paragraph.find_previous_sibling(
                    "paragraph"
                )

        for _ in range(context_before):
            if previous_paragraph is not None:
                previous_paragraph = previous_paragraph.find_next_sibling("paragraph")
                if previous_paragraph is not None:
                    out.append(
                        as_str(previous_paragraph.get_text()).replace("\n", "") + "\n\n"
                    )

        out.append("#" + focus_marker)
        # should be the same as previous_paragraph
        parent_paragraph = image_xml.find_parent("paragraph")
        if parent_paragraph is None:
            raise ValueError("Image does not have a parent paragraph")

        for phrase in parent_paragraph.find_all("phrase"):
            if as_int(phrase.attrs["index"]) in focus_phrases:
                out.append("<PHRASE>" + phrase.get_text() + "</PHRASE>\n")
            else:
                # log.info("Nope", phrase_index=int(phrase.attrs['index']), focus_phrases=focus_phrases)
                out.append(phrase.get_text().replace("\n", ""))

        # out.append(previous.get_text().replace("\n", "") + "\n\n")
        out.append("\n\n")

        # keep rolling with previous paragraph so even if we bork it up
        # we keep continuity.
        for _ in range(context_after):
            if previous_paragraph is not None:
                previous_paragraph = previous_paragraph.find_next_sibling("paragraph")

            if previous_paragraph:
                out.append(
                    as_str(previous_paragraph.get_text()).replace("\n", "") + "\n\n"
                )

        out = "\n".join(out)
        while "  " in out:
            out = out.replace("  ", " ")

        # combine any adjacent <PHRASE> blocks
        out = re.sub("</PHRASE>[\n ]*<PHRASE>", "\n", out)

        log.info(
            "Generated paragraph snippet for image",
            focus_phrases=focus_phrases,
            context_before=context_before,
            context_after=context_after,
            snippet=out,
        )
        return out

    def is_first_image(self, image_xml: Tag):
        """
        is this the first image in the paragraph?
        """
        return image_xml.find_previous_sibling("image") is None

    def is_last_image(self, image_xml: Tag):
        """
        is this the last image in the paragraph?
        """
        return image_xml.find_next_sibling("image") is None

    def get_scene(self, image_xml: Tag) -> dict[str, Any]:
        from .plot_outline import shot_plot_context
        from .scenes import lighting, setting_description, time_of_day
        ch = {}
        character_tags = {}
        characters = as_str(image_xml.attrs.get("scene_characters") or "").split(",")
        character_records = {}
        if any(name.strip() for name in characters):
            from artifact_editor.characters import characters as character_data

            character_records = character_data.get_book_catalog(self)

        phrase_at_scene = image_xml.find_next("phrase") or image_xml.find_previous("phrase")
        try:
            phrase_index = as_int(phrase_at_scene.get("index", "-1")) if phrase_at_scene else -1
        except (TypeError, ValueError):
            phrase_index = -1

        for character_name in characters:
            if character_name:
                try:
                    character_tag = character_data.resolve_character_tag(
                        character_records, character_name
                    ) if character_records else None
                except ValueError:
                    character_tag = character_data.name_to_tag(character_name)
                description = as_str(
                    image_xml.attrs.get(
                        f"{character_tag or character_name}_description",
                        image_xml.attrs.get(f"{character_name}_description", ""),
                    ) or ""
                )

                if character_tag and not description:
                    record = character_records.get(character_tag)
                    if record:
                        description = as_str(record.description or "")

                ch[character_name] = {
                    "pose": as_str(image_xml.attrs.get(f"{character_name}_pose") or ""),
                    "action": as_str(
                        image_xml.attrs.get(f"{character_name}_action") or ""
                    ),
                    "location": as_str(
                        image_xml.attrs.get(f"{character_name}_location") or ""
                    ),
                    "description": description,
                }
                if character_tag:
                    character_tags[character_name] = character_tag

        from artifact_editor.props.props import selected_props, get_all_props
        out = {}
        if ch:
            out["characters"] = ch
        focus_character = as_str(image_xml.attrs.get("focus_character") or "")
        if focus_character:
            try:
                focus_tag = character_data.resolve_character_tag(
                    character_records, focus_character
                ) if character_records else None
            except ValueError:
                focus_tag = character_data.name_to_tag(focus_character)
            focus_name = next(
                (name for name, tag in character_tags.items() if tag == focus_tag),
                None,
            )
            if focus_name:
                out["character_focus"] = focus_name

        out.update({
            # Carry source truth through the ComfyUI prompt-rewriting stage too.
            "source_passage": tools.get_text_to_next(image_xml, image_xml.find_next("image")),
            "visual_constraints": tools.get_image_narration_context(image_xml) + shot_plot_context(self, image_xml),
            "interpretation_priority": (
                "The source_passage and visual_constraints override conflicting description, "
                "character actions, poses, and other generated metadata. The description is "
                "a draft, not source truth. Preserve depicted objects as pictures on their "
                "stated surfaces; do not turn them into physical objects. "
                "prop_catalog contains available prop identities, not a list of objects to add. "
                "Use its exact names and physical descriptions for selected props; never invent "
                "a replacement prop name. scene_props selections must use canonical catalog tags."
            ),
            "description": as_str(image_xml.attrs.get("description") or ""),
            "setting": as_str(setting_description(image_xml)),
            "props": selected_props(self, image_xml),
            "prop_catalog": get_all_props(self),
            "tod": as_str(time_of_day(image_xml)),
            "camera": as_str(image_xml.attrs.get("camera") or ""),
            "lighting": lighting(image_xml),
        })
        from artifact_editor import directors
        out.update(directors.of(self).scene_notes(image_xml))

        # deep-remove every key with an empty value,
        # we want to descent into dicts inside 'out' and remove empty values there too.
        def deep_clean(d: Any) -> Any:
            if isinstance(d, dict):
                return {k: deep_clean(v) for k, v in d.items() if v}
            return d

        out = deep_clean(out)

        # These fields define the core scene context and should remain present
        # in SCENE even when the source metadata is empty.
        out["setting"] = as_str(setting_description(image_xml))
        out["tod"] = as_str(time_of_day(image_xml))
        out["camera"] = as_str(image_xml.attrs.get("camera") or "")
        out["lighting"] = lighting(image_xml)

        return out

    def get_meta_dict(self):
        return {
            "title": self.title,
            "chapter_title": self.chapter_title,
            "author": self.author.name,
            "chapter": self.number,
            "mood": self.mood,
            "theme": self.theme,
        }

    def get_phrase(self, phrase_index: int | str) -> Tag | None:
        """
        Get a specific phrase by XML index or stable phrase id.

        Masterplan entries carry the source phrase id, while rainbow colors
        are keyed by the phrase's numeric XML index. Resolve the source tag
        first so callers do not accidentally treat a per-paragraph id as a
        rainbow index.
        """
        self.load_xml()  # cached load
        identifier = str(phrase_index)
        if isinstance(phrase_index, str):
            phrase = self.soup.find("phrase", id=identifier)
            if phrase is not None:
                return phrase
        phrase = self.soup.find("phrase", index=identifier)
        if phrase is not None:
            return phrase
        return self.soup.find("phrase", id=identifier)

    def get_sound(self, sound_index: int) -> Tag | None:
        """
        Get a specific sound by index
        """
        self.load_xml()  # cached load
        return self.soup.find("sound", index=str(sound_index))

    @property
    def outlines(self) -> bool:
        """Whether this chapter's director works from an outline of the narration."""
        from artifact_editor import directors
        return directors.of(self).outlines

    def get_aspect(self) -> aspect:
        """
        What is the aspect ratio for this chapter?
        valid outputs are "widescreen" and "portrait"

        If the config is invalid, we default to "widescreen".
        """
        aspect = self.config.get("aspect_ratio", "widescreen")
        if aspect not in ["widescreen", "portrait"]:
            # one more chance..
            try:
                aspect = {
                    "landscape": "widescreen",
                }[aspect]
            except KeyError:
                log.error(
                    "Invalid aspect ratio in config, defaulting to widescreen",
                    aspect=aspect,
                )
                aspect = "widescreen"

        return aspect

    def text_cleanup(self, raw):
        """
        Do some basic cleanup on the raw text before we save it.
        """
        # en-dash; latex wants two hyphens
        # U+2013
        cleaned = raw.replace("–", "--")

        # em-dash; latex wants three hyphens
        # U+2014
        cleaned = cleaned.replace("—", "---")

        # reduce _any_ sequence of 3 or more dashes to 3 dashes, because we use
        # --- as a special marker for em-dashes.
        cleaned = re.sub(r"-{4,}", "---", cleaned)

        return cleaned.strip()

    def has_text(self):
        txt_fn = self.get_txt_fn()
        return os.path.exists(txt_fn) and os.path.getsize(txt_fn) > 0

    def load_txt(self):
        txt_fn = self.get_txt_fn()
        # os.makedirs(os.path.dirname(txt_fn), exist_ok=True)

        if not os.path.exists(txt_fn):
            alternate_1 = os.path.join(
                const.LIBRARY_DIR, self.chapterdir, "chapter.txt"
            )
            if os.path.exists(alternate_1):
                shutil.copy(alternate_1, txt_fn)
            else:
                alternate_2 = os.path.join(
                    const.LIBRARY_DIR, self.chapterdir, "book.txt"
                )
                if os.path.exists(alternate_2):
                    shutil.copy(alternate_2, txt_fn)

        if os.path.exists(txt_fn):
            with open(txt_fn, "r") as f:
                return f.read()

        log.error("Chapter text file not found", txt_fn=txt_fn)
        return ""

    def save_txt(self, raw):
        txt_fn = self.get_txt_fn()
        with open(txt_fn, "w") as f:
            f.write(raw)

    def get_delta_fn(self, tag=""):
        return os.path.join(
            const.LIBRARY_DIR,
            self.chapterdir,
            self.language,
            f"chapter{'.' + tag if tag else ''}.delta.json",
        )

    def save_delta(
        self, delta: dict[str, list[dict[str, str | dict[str, bool]]]], tag=""
    ):
        delta_fn = self.get_delta_fn(tag)
        os.makedirs(os.path.dirname(delta_fn), exist_ok=True)
        log.info("Saving delta to file", delta_fn=delta_fn)
        with open(delta_fn, "w") as f:
            json.dump(delta, f, indent=2)

    def load_delta(self) -> dict[str, list[dict[str, str | dict[str, bool]]]]:
        """
        Example:
        delta = {
            'ops': [
                {
                    "attributes": {
                        "bold": true
                    },
                    "insert": "Real Computers"
                },
                ...
            ]
        }
        """
        delta_fn = self.get_delta_fn()
        if os.path.exists(delta_fn):
            with open(delta_fn, "r") as f:
                return json.load(f)
        else:
            log.warning("Delta file not found", delta_fn=delta_fn)
            return {}

    def get_title_delta_fn(self):
        return os.path.join(
            const.LIBRARY_DIR,
            self.chapterdir,
            self.language,
            "chapter.title.delta.json",
        )

    def save_title_delta(
        self, delta: dict[str, list[dict[str, str | dict[str, bool]]]]
    ):
        delta_fn = self.get_title_delta_fn()
        os.makedirs(os.path.dirname(delta_fn), exist_ok=True)
        log.info("Saving title delta to file", delta_fn=delta_fn)
        with open(delta_fn, "w") as f:
            json.dump(delta, f, indent=2)

    def load_title_delta(self) -> dict[str, list[dict[str, str | dict[str, bool]]]]:
        delta_fn = self.get_title_delta_fn()
        if os.path.exists(delta_fn):
            with open(delta_fn, "r") as f:
                return json.load(f)
        else:
            log.warning("Title delta file not found", delta_fn=delta_fn)
            return {}

    def delete(self):
        """
        Delete this chapter and compact all later chapter numbers.
        """
        chapter_root = os.path.join(const.LIBRARY_DIR, self.bookdir, "chapter")
        full_path = os.path.join(const.LIBRARY_DIR, self.chapterdir)
        os.makedirs(chapter_root, exist_ok=True)
        later = []
        for entry in os.scandir(chapter_root):
            if entry.is_dir() and entry.name.isdigit() and int(entry.name) > self.number:
                later.append((int(entry.name), entry.path))
        later.sort()

        operation_id = uuid.uuid4().hex
        tombstone = os.path.join(chapter_root, f".deleting-{self.number:04}-{operation_id}")
        moved_to_temp = []
        installed = []
        if os.path.isdir(full_path):
            os.rename(full_path, tombstone)
        else:
            tombstone = None

        try:
            # Vacate all source names first, then install their compacted names.
            for index, (number, source) in enumerate(later):
                temporary = os.path.join(chapter_root, f".renumber-{operation_id}-{index}")
                os.rename(source, temporary)
                moved_to_temp.append((number, source, temporary))
            for index, (number, source, temporary) in enumerate(moved_to_temp):
                destination_number = self.number + index
                destination = os.path.join(chapter_root, f"{destination_number:04}")
                os.rename(temporary, destination)
                installed.append((number, source, destination))

            if uses_postgres():
                from artifact_editor.db.chapter_content import delete_content
                delete_content(self)
        except Exception:
            # Restore chapter folders if staging or the database transaction fails.
            for number, source, destination in reversed(installed):
                if os.path.exists(destination):
                    os.rename(destination, source)
            for number, source, temporary in moved_to_temp:
                if os.path.exists(temporary):
                    os.rename(temporary, source)
            if tombstone and os.path.exists(tombstone):
                os.rename(tombstone, full_path)
            raise

        if tombstone and os.path.exists(tombstone):
            try:
                shutil.rmtree(tombstone)
            except OSError:
                log.exception("Could not remove staged deleted chapter directory: %s", tombstone)

    def insert_after(self):
        """Insert an empty chapter after this one and shift later chapters."""
        chapter_root = os.path.join(const.LIBRARY_DIR, self.bookdir, "chapter")
        os.makedirs(chapter_root, exist_ok=True)
        later = []
        for entry in os.scandir(chapter_root):
            if entry.is_dir() and entry.name.isdigit() and int(entry.name) > self.number:
                later.append((int(entry.name), entry.path))
        later.sort()

        inserted_number = self.number + 1
        operation_id = uuid.uuid4().hex
        stage = os.path.join(chapter_root, f".inserting-{operation_id}")
        new_chapter = Chapter(self.author, self.title, inserted_number, self.language)
        new_chapter_root = os.path.join(const.LIBRARY_DIR, new_chapter.chapterdir)
        os.mkdir(stage)
        moved_to_temp = []
        installed = []

        try:
            for number, source in later:
                temporary = os.path.join(stage, f"{number:04}")
                os.rename(source, temporary)
                moved_to_temp.append((number, source, temporary))
            for number, source, temporary in moved_to_temp:
                destination = os.path.join(chapter_root, f"{number + 1:04}")
                os.rename(temporary, destination)
                installed.append((number, source, destination))

            os.makedirs(os.path.join(const.LIBRARY_DIR, new_chapter.languagedir), exist_ok=True)
            new_chapter.save_config()

            if uses_postgres():
                from artifact_editor.db.chapter_content import insert_chapter_after
                insert_chapter_after(self, new_chapter)
        except Exception:
            if os.path.isdir(new_chapter_root):
                shutil.rmtree(new_chapter_root)
            for number, source, destination in reversed(installed):
                if os.path.exists(destination):
                    os.rename(destination, os.path.join(stage, f"{number:04}"))
            for number, source, temporary in moved_to_temp:
                if os.path.exists(temporary):
                    os.rename(temporary, source)
            os.rmdir(stage)
            raise

        os.rmdir(stage)
        return new_chapter

    # syntax sugar
    @property
    def cover_url(self):
        from artifact_editor.book.chapter_covers import version as cover_version
        version = cover_version(Path(const.LIBRARY_DIR) / self.chapterdir, self.config)
        return url_for(
            "library.chapter_cover",
            author=self.author.name,
            title=self.title,
            chapter_number=self.number,
            v=version,
        )

    @property
    def args(self):
        return [self.author.name, self.title, self.number, self.language]

    @property
    def kwargs(self):
        return {
            "author": self.author.name,
            "title": self.title,
            "chapter_number": self.number,
            "language": self.language,
        }

    def previous(self):
        number = self.number
        while number > 1:
            number -= 1
            c = Chapter(
                self.author,
                self.title,
                number,
                self.language,
            )

            if c.has_text():
                return c
        return None

    @property
    def url(self):
        log.warning("Obsolete chapter.url reference")
        if not hasattr(self, "_url"):
            self._url = tools.get_chapterurl(self.author.name, self.title, self.number)
        return self._url

    @property
    def chapterdir(self):
        if not hasattr(self, "_chapterdir"):
            self._chapterdir = tools.get_chapterdir(
                self.author.name, self.title, self.number
            )
        return self._chapterdir

    def get_chapterdir(self):
        return self.chapterdir

    def get_paragraph_dir(self, paragraph_index: int) -> str:
        return os.path.join(self.chapterdir, "paragraphs", f"{paragraph_index:0>6}")

    def get_xml(self):
        self.load_xml()
        return self.soup

    def load_xml(self, force=False):
        """
        Load the chapter's parsed-tag view from the selected storage backend.

        PostgreSQL imports legacy XML only on the first load.
        """
        if self.stub:
            self.soup = BeautifulSoup("<chapter></chapter>", "xml")
            remember_content(self)
            return self.soup

        if self.soup is not None:
            log.debug("Chapter XML already loaded")
            if not force:
                log.debug("Cache hit")
                return self.soup
            else:
                log.debug("** Forced reload of chapter XML **")

        if uses_postgres():
            from artifact_editor.db.chapter_content import load_content
            return load_content(self, upgrade=lambda chapter, tree: xml_upgrade(chapter, tree, migrate_files=False))

        xml_fn = self.get_xml_fn()

        log.info("Cache not loaded, loading fresh XML for chapter", xml_fn=xml_fn)

        if os.path.exists(xml_fn):
            with open(xml_fn, "r") as h:
                self.soup = BeautifulSoup(h.read(), "xml")
            remember_content(self)

            chapter_xml = self.soup.find("chapter")
            if chapter_xml is None:
                chapter_xml = self.soup.new_tag("chapter")

            old_version = as_float(chapter_xml.attrs.get("version", "0.0"))
            self.soup = xml_upgrade(self, self.soup)

            new_version = as_float(chapter_xml.attrs.get("version", "0.0"))
            if f"{old_version}" != f"{new_version}":
                self.save_timeline()
                log.info(
                    "Upgraded XML from version %s to version %s",
                    old_version,
                    new_version,
                )
        else:
            self.soup = BeautifulSoup("<chapter></chapter>", "xml")
            remember_content(self)

        return self.soup

    def get_xml_fn(self):
        best = os.path.join(
            const.LIBRARY_DIR, self.chapterdir, self.language, "chapter.xml"
        )
        if os.path.exists(best):
            return best

        common = os.path.join(const.LIBRARY_DIR, self.chapterdir, "book.xml")
        if os.path.exists(common):
            return common

        return best

    def save_xml(self):
        """Report callers that still bypass the explicit persistence API."""
        log.error(
            "Chapter.save_xml() is obsolete; use a record save, save_timeline(), or replace_content()",
            traceback="".join(traceback.format_stack()[:-1]),
        )

    def replace_content(self, content):
        """Replace all chapter content during import or a storage migration."""
        replace_content(self, content)

    def save_timeline(self):
        """Persist added, removed, moved, or reindexed timeline records."""
        if self.soup is None:
            self.load_xml()
        replace_content(self, self.soup)

    def _save_entities(self, kind, records):
        records = [record if isinstance(record, Tag) else getattr(record, "phrase_xml", record)
                   for record in records]
        if any(not isinstance(record, Tag) or record.name != kind for record in records):
            raise TypeError(f"Expected {kind} records")
        save_records(self, records)

    def save_image(self, image):
        self._save_entities("image", [image])

    def save_images(self, images=None):
        self._save_entities("image", self.get_xml().find_all("image") if images is None else images)

    def save_phrase(self, phrase):
        self._save_entities("phrase", [phrase])

    def save_phrases(self, phrases=None):
        self._save_entities("phrase", self.get_xml().find_all("phrase") if phrases is None else phrases)

    def save_scene(self, scene):
        self._save_entities("scene", [scene])

    def save_sound(self, sound):
        self._save_entities("sound", [sound])

    def save_paragraph(self, paragraph):
        self._save_entities("paragraph", [paragraph])

    def save_paragraphs(self):
        save_records(self, self.get_xml().find_all("paragraph"), include_contents=False)

    def save_chapter_metadata(self):
        content = self.get_xml()
        root = content if content.name in ("chapter", "book") else content.find(["chapter", "book"])
        if root is None:
            raise ValueError("Chapter content has no root record")
        save_records(self, [root], include_contents=False)

    def save_layout(self):
        """Persist typography geometry and chapter/paragraph layout metadata."""
        save_records(self, self.get_xml().find_all(["chapter", "book", "paragraph", "phrase"]),
                     include_contents=False)

    def save_timing(self):
        """Persist measured audio and frame timing without replacing the timeline."""
        save_records(self, self.get_xml().find_all(["chapter", "book", "paragraph", "phrase", "image", "silence", "sound"]),
                     include_contents=False)

    def get_txt_fn(self):
        best = os.path.join(
            const.LIBRARY_DIR,
            self.chapterdir,
            self.language,
            "chapter.txt",
        )
        if os.path.exists(best):
            return best

        common = os.path.join(
            const.LIBRARY_DIR,
            self.chapterdir,
            "book.txt",
        )

        os.makedirs(os.path.dirname(best), exist_ok=True)
        if os.path.exists(common):
            shutil.copy(common, best)

        return best

    def card(self):
        return {
            "index": self.number,
            "slug": f"{self.number:06}",
            "chapter_title": self.cosmetic,
        }

    def save_config(self):
        config.save_config(
            self.chapterdir,
            self.config,
        )

    def get_config(self, force: bool = False) -> dict[str, str]:
        if hasattr(self, "config") and self.config and not force:
            return self.config

        # Start with and config for the parent book
        if os.path.exists(os.path.join(const.LIBRARY_DIR, self.bookdir)):
            log.debug("Loading config", bookdir=self.bookdir)
            unified_config = config.get_config(self.bookdir).copy()
        else:
            log.debug("Book config not found", bookdir=self.bookdir)
            unified_config = {}
        # log.info(f"Got parent configdict: {unified_config}")

        # is there a chapter config?
        if os.path.exists(os.path.join(const.LIBRARY_DIR, self.chapterdir)):
            log.debug("Augmenting config", chapterdir=self.chapterdir)
            try:
                chapter_configdict = config.get_config(self.chapterdir)
            except json.JSONDecodeError:
                log.warning(
                    "Chapter config.json is malformed, ignoring",
                    chapterdir=self.chapterdir,
                )
                chapter_configdict = {}
        else:
            log.debug("Chapter config not found", chapterdir=self.chapterdir)
            chapter_configdict = {}

        # ultimate default with the path values
        # Book-wide settings override even previously saved chapter snapshots.
        chapter_configdict.pop("vignette_chapters", None)
        chapter_configdict.pop("action_captions", None)
        for setting in presentation.BOOK_SETTINGS:
            chapter_configdict.pop(setting, None)
        book_aspect = unified_config.get("aspect_ratio")
        unified_config.update(chapter_configdict)
        if book_aspect and presentation.is_video(SimpleNamespace(config=unified_config)):
            # A chapter's saved copy may be from before the book's shape was changed.
            unified_config["aspect_ratio"] = book_aspect

        # feed some defaults
        if "author" not in unified_config:
            unified_config["author"] = self.author.name

        if "title" not in unified_config:
            unified_config["title"] = self.title

        if "chapter_title" not in unified_config:
            unified_config["chapter_title"] = f"Chapter {int(self.number)}"

        if "dialog" not in unified_config:
            unified_config["dialog"] = "dialog"
        self.config = unified_config

        return unified_config

    def get_masterplan(self, force: bool = False) -> masterplan.Plan:
        """
        Generate a plan for the chapter
        """
        mp = masterplan.Masterplan(self)
        return mp.get(force=force)

    def build_frame_to_camera(self, aspect="widescreen", force=False):
        """
        output is a camera.json

        given a frame index, return the scroll lock.
        What _matters_ is leaving things nice for the next person
        Calculate each inter-paragraph gap directly instead of assuming a constant.
        """
        log.info("=== Building frame to camera (%s) ===", aspect)
        mplan = self.get_masterplan()
        saved = camera.load_camera(self)
        if saved and not force:
            log.debug("Camera loaded from disk, skipping build_frame_to_camera")
            return

        if not mplan.words:
            raise ValueError(
                "The chapter timeline has no timed speech or silence to render."
            )
        last_frame = mplan.words[-1].end_frame
        # Slots for every frame, we want the scroll_lock value for each frame.
        _frame_to_camera: list[float|None] = [None] * (last_frame + 1)
        G = const.GEOMETRY[aspect]
        viewport_center = G["TEXT_HEIGHT"] / 2
        # Full-screen phrases have no scrolling text layer. Theater drafts
        # deliberately use that presentation, so do not require chapter-1.png
        # when every timeline word is fullscreen.
        has_scrolling_text = any(not word.fullscreen for word in mplan.words)
        max_scroll = (
            max(0, self.get_bottom_height(force=force) - int(viewport_center))
            if has_scrolling_text else 0
        )

        # A chapter's phrases are irregular in both line count and spoken
        # duration. Distributing the complete text height uniformly across
        # frames makes later highlights drift away from their actual lines.
        # Use each phrase's exact rainbow-color mask to find its vertical text
        # bounds, then smoothly interpolate camera positions through those
        # phrase centers.
        camera_keyframes: list[tuple[float, float]] = []
        for word in mplan.words:
            if word.fullscreen:
                continue

            phrase_identifier = word.id if word.id is not None else word.index
            phrase_xml = self.get_phrase(phrase_identifier)
            if phrase_xml is None:
                log.warning(
                    "No XML phrase found while building camera",
                    phrase_id=phrase_identifier,
                    phrase_index=word.index,
                )
                continue

            phrase_mask, y_min, _, y_max, _ = self.get_phrase_rainbow(phrase_xml)
            if not phrase_mask.any():
                log.warning(
                    "No rainbow geometry found while building camera",
                    phrase_id=phrase_identifier,
                    phrase_index=phrase_xml.attrs.get("index"),
                )
                continue

            # The color bounds include extra vertical whitespace below the
            # descenders. Shift the highlight region upward by half that
            # excess; five pixels is the midpoint of the observed 3–8 px range.
            phrase_center = (y_min + y_max) / 2 - 5
            scroll_target = min(
                max_scroll,
                max(0.0, phrase_center - viewport_center),
            )
            midpoint = (word.start_frame + word.end_frame) / 2
            camera_keyframes.append((midpoint, scroll_target))

        camera_keyframes.sort(key=lambda item: item[0])
        if not camera_keyframes:
            # Preserve a usable fallback if typesetting has not produced the
            # rainbow layer yet. Normal video renders should use phrase masks.
            active_frames = [
                frame
                for frame in range(last_frame + 1)
                if not self.frame_to_word(mplan, frame).fullscreen
            ]
            rate = max_scroll / len(active_frames) if active_frames else 0.0
            log.warning("Falling back to uniform camera movement; no phrase masks were found")
            for position, frame in enumerate(active_frames):
                _frame_to_camera[frame] = min(max_scroll, position * rate)
        else:
            from artifact_editor.chapter.scroll import scroll_offsets

            active_frames = [
                frame
                for frame in range(last_frame + 1)
                if not self.frame_to_word(mplan, frame).fullscreen
            ]
            offsets = scroll_offsets(active_frames, camera_keyframes, const.FPS)
            for frame, offset in zip(active_frames, offsets):
                _frame_to_camera[frame] = float(offset)

        log.info(
            "Built phrase-aligned camera using %s rainbow geometry keyframes",
            len(camera_keyframes),
        )

        log.info("Frame to camera built with %s frames", len(_frame_to_camera))
        camera.set_frame_to_camera(_frame_to_camera)
        camera.save_camera(self)
        return

    def time_to_frame(self, duration_in_seconds):
        """
        Given a time in seconds, return the frame index.
        """
        return math.floor(const.FPS * duration_in_seconds)

    def frame_to_image(self, mplan, frame_index):
        """
        Given a frame index, return the image dict for that frame.
        """
        image = masterplan.frame_to_image(mplan, frame_index)
        return image.as_dict() if image is not None else None

    def frame_to_word(self, mplan: masterplan.Plan, frame_index: int):
        """
        Based on the 'words' section of masterplan, determine which 'word'
        object governs the given frame_index.
        """
        # quick access to get the last word.
        if frame_index == -1:
            return mplan.words[-1]

        for word in mplan.words:
            if (word.start_frame <= frame_index) and (word.end_frame >= frame_index):
                return word

        log.error("No word found for frame index %s", frame_index)
        return None

    def get_all_audio_tracks(self, *, caption_tracks=None) -> list[str]:
        from artifact_editor.phrases.phrases import wav_append_delay

        from .timeline import chapter_audio_tracks

        return chapter_audio_tracks(self, const.LIBRARY_DIR, wav_append_delay, caption_tracks=caption_tracks)

    def safe_title(self):
        full_title = self.config["title"]
        safe_title = re.sub(r"[/\\?%*:|\"<>\x7F\x00-\x1F]", "-", full_title)
        return safe_title.replace(" ", "_")

    def set_chapter_title(self, new_title):
        self.config["chapter_title"] = new_title
        self.chapter_title = new_title
        self.save_config()

    def get_video_filename(self):
        video_pfn = os.path.join(
            const.LIBRARY_DIR,
            self.chapterdir.lstrip("/"),
            self.safe_title() + ".mp4",
        )
        return video_pfn

    def max_image_index(self) -> int:
        """
        Return the highest image ID, independently of timeline order.
        """
        return max(
            (int(image["index"]) for image in self.get_xml().find_all("image")),
            default=-1,
        )


def xml_upgrade(chapter: Chapter, soup: Tag, *, migrate_files=True) -> Tag:
    """
    Upgrade the XML to the latest version.

    Database import disables historical media cleanup/renames so importing
    content never changes the source XML or its associated media files.
    """
    log.info("xml_upgrade called")
    chapter_xml = soup.find("chapter")
    if chapter_xml is None:
        # upgrade old 'book' to 'chapter'
        chapter_xml = soup.find("book")
        chapter_xml.name = "chapter"

    version = float(chapter_xml.attrs.get("version", "0.0"))

    if version < 1.0:
        log.warning("Upgrading XML from version %s to 1.0", version)

        # enforce some hard types
        for index, image in enumerate(soup.findAll("image")):
            if "frames" in image.attrs:
                image.attrs["frames"] = int(float(image.attrs["frames"]))
            image.attrs["index"] = int(index)

        for index, phrase in enumerate(soup.findAll("phrase")):
            if "frames" in phrase.attrs:
                phrase.attrs["frames"] = int(float(phrase.attrs["frames"]))

            phrase.attrs["index"] = int(index)

        for index, sound_xml in enumerate(soup.findAll("sound")):
            if "frames" in sound_xml.attrs:
                sound_xml.attrs["frames"] = int(float(sound_xml.attrs["frames"]))

            sound_xml.attrs["index"] = int(index)

        # This is going to get messy.  The paragraph index reflects the directory
        # that files for the paragraph are stored in so they can't change after creation.
        paragraph_indexes = set()
        missing = False
        for index, paragraph in enumerate(soup.findAll("paragraph")):
            if "index" not in paragraph.attrs:
                missing = True

        if missing:
            for index, paragraph in enumerate(soup.findAll("paragraph")):
                if "index" not in paragraph.attrs:
                    if index not in paragraph_indexes:
                        # the easy case
                        paragraph_indexes.add(index)
                        paragraph.attrs["index"] = int(index)
                    else:
                        # the ugly case.
                        # TODO:
                        # re-index every paragraph after this one and rename all the directories.
                        # mostly because this should be stupid-rare.
                        log.warning(
                            "Duplicate paragraph index found",
                            index=index,
                            assigning_unique_index=True,
                        )
                        log.error("THIS WILL PROBABLY BREAK YOUR SHIT")
                        unique = str(index) + "_a"
                        paragraph_indexes.add(unique)
                        paragraph.attrs["index"] = unique

        # remove 'image_index'
        for image in soup.findAll("image"):
            if "image_index" in image.attrs:
                del image.attrs["image_index"]

        chapter_xml.attrs["version"] = "1.0"

    if version < 1.1:
        log.warning("Upgrading XML from version %s to 1.1", version)
        for image_xml in soup.findAll("image"):
            if "animation_method" in image_xml.attrs:
                log.info("Fixing up animation_method to be versioned")
                # update "bare" animation metadata to be clearly versioned for multiple-video sequences.
                # these are numbered from 0 and typically are :02d
                image_xml.attrs["animation_method_00"] = image_xml.attrs[
                    "animation_method"
                ]
                del image_xml.attrs["animation_method"]

            if "animation_prompt" in image_xml.attrs:
                log.info("Fixing up animation_prompt to be versioned")
                image_xml.attrs["animation_prompt_00"] = image_xml.attrs[
                    "animation_prompt"
                ]
                del image_xml.attrs["animation_prompt"]

            if "workflow_i2v_template" in image_xml.attrs:
                log.info("Fixing up workflow_i2v_template to be versioned")
                image_xml.attrs["workflow_animation_template_00"] = image_xml.attrs[
                    "workflow_i2v_template"
                ]
                del image_xml.attrs["workflow_i2v_template"]

            # and some obsolete fields
            if "meta_prompt" in image_xml.attrs:
                log.info("Removing obsolete meta_prompt field")
                del image_xml.attrs["meta_prompt"]

            if "workflow_name" in image_xml.attrs:
                log.info("Removing obsolete workflow_name field")
                del image_xml.attrs["workflow_name"]

            if "workflow_template" in image_xml.attrs:
                log.info("Renaming workflow_template to workflow_image_template")
                image_xml.attrs["workflow_image_template"] = image_xml.attrs[
                    "workflow_template"
                ]
                del image_xml.attrs["workflow_template"]

            if "workflow_t2i_template" in image_xml.attrs:
                log.info("Renaming workflow_t2i_template to workflow_image_template")
                image_xml.attrs["workflow_image_template"] = image_xml.attrs[
                    "workflow_t2i_template"
                ]
                del image_xml.attrs["workflow_t2i_template"]

            if "workflow_animation_template" in image_xml.attrs:
                log.info(
                    "Renaming workflow_animation_template to workflow_animation_template_00"
                )
                image_xml.attrs["workflow_animation_template_00"] = image_xml.attrs[
                    "workflow_animation_template"
                ]
                del image_xml.attrs["workflow_animation_template"]

            # obsolete
            if "styled_prompt" in image_xml.attrs:
                log.info("Removing obsolete styled_prompt field")
                del image_xml.attrs["styled_prompt"]

            if "t5_prompt" in image_xml.attrs:
                log.info("Renaming t5_prompt to prompt")
                if "prompt" not in image_xml.attrs:
                    image_xml.attrs["prompt"] = image_xml.attrs["t5_prompt"]

                del image_xml.attrs["t5_prompt"]

            if "tab" in image_xml.attrs:
                log.info("Removing obsolete tab field")
                del image_xml.attrs["tab"]

            if "¬" in image_xml.attrs.get("prompt", ""):
                log.info("Cleaning up prompt field to remove styled prompt metadata")
                # we have a styled prompt, we do not want that.  These are often nested a few layers, so we'll unwrap it.
                while "¬" in image_xml.attrs.get("prompt", ""):
                    first_comma = image_xml.attrs["prompt"].find(",")
                    last_weird = image_xml.attrs["prompt"].rfind("¬")

                    if (
                        first_comma != -1
                        and last_weird != -1
                        and last_weird > first_comma
                    ):
                        # we have a comma and a weird char, and the weird char
                        image_xml.attrs["prompt"] = image_xml.attrs["prompt"][
                            first_comma + 1 : last_weird
                        ]
                    else:
                        break

            if "styled" in image_xml.attrs:
                log.info("Removing obsolete styled field")
                del image_xml.attrs["styled"]

            if "workflow_animation_template_1" in image_xml.attrs:
                log.info(
                    "Renaming workflow_animation_template_1 to workflow_animation_template_01"
                )
                image_xml.attrs["workflow_animation_template_01"] = image_xml.attrs[
                    "workflow_animation_template_1"
                ]
                del image_xml.attrs["workflow_animation_template_1"]

            if "animation_method_1" in image_xml.attrs:
                log.info("Renaming animation_method_1 to animation_method_01")
                image_xml.attrs["animation_method_01"] = image_xml.attrs[
                    "animation_method_1"
                ]
                del image_xml.attrs["animation_method_1"]

            if "animation_mode_1" in image_xml.attrs:
                log.info("Renaming animation_mode_1 to animation_mode_01")
                image_xml.attrs["animation_mode_01"] = image_xml.attrs[
                    "animation_mode_1"
                ]
                del image_xml.attrs["animation_mode_1"]

            if "Narrator_action" in image_xml.attrs:
                log.info("Removing obsolete Narrator_action field")
                del image_xml.attrs["Narrator_action"]

            if "Narrator_description" in image_xml.attrs:
                log.info("Removing obsolete Narrator_description field")
                del image_xml.attrs["Narrator_description"]

            if "Narrator_location" in image_xml.attrs:
                log.info("Removing obsolete Narrator_location field")
                del image_xml.attrs["Narrator_location"]

            if "None_location" in image_xml.attrs:
                log.info("Removing obsolete None_location field")
                del image_xml.attrs["None_location"]

            for key in ["animation_method_00", "animation_method_01"]:
                if key in image_xml.attrs:
                    if image_xml.attrs[key] == "comfy_ui":
                        log.info(
                            "Updating animation_method to use a specific comfy_ui workflow"
                        )
                        if image_xml.find_next_sibling("image"):
                            # there is an image after this one, with this paragraph.
                            image_xml.attrs[key] = "comfy_ui_flf2v"
                        else:
                            # this is the final (or only) image in this paragraph.
                            image_xml.attrs[key] = "comfy_ui_i2v"

            if "clip_prompt" in image_xml.attrs:
                log.info("Removing obsolete clip_prompt field")
                del image_xml.attrs["clip_prompt"]

        if migrate_files:
            for paragraph_xml in chapter_xml.findAll("paragraph"):
                paragraph_dir = chapter.get_paragraph_dir(paragraph_xml.attrs["index"])
                animation_dir = os.path.join(const.LIBRARY_DIR, paragraph_dir, "animation")

                if os.path.exists(animation_dir):
                    for dirname in os.listdir(animation_dir):
                        if dirname.endswith(","):
                            # remove animation directories ending with a comma (was a bug)
                            dirpath = os.path.join(animation_dir, dirname)
                            if os.path.isdir(dirpath):
                                shutil.rmtree(dirpath)

                        split_under = dirname.split("_")
                        image_index = split_under[-1]
                        if image_index[0] != "0":
                            # different bug, the first digit would only legit be
                            # non-zero if there are more than 100000, we can just delete it.
                            dirpath = os.path.join(animation_dir, dirname)
                            if os.path.isdir(dirpath):
                                shutil.rmtree(dirpath)
                                # os.rmdir(dirpath)

                        if len(split_under) == 3:
                            # good... ish.
                            _, image_index, video_index = split_under

                            if len(image_index) != 6:
                                # we have a problem.
                                if len(video_index) == 2:
                                    # image_00_03 sort of directory name (oops), the trouble
                                    # is we don't really know which is supposed to be the image_index and which is the video_index.
                                    # so we guess.
                                    if image_index == "00" and video_index != "00":
                                        # odds are the video index is the one that is _supposed_ to be 00
                                        video_index, image_index = image_index, video_index

                                image_index = int(image_index)
                                video_index = int(video_index)

                                new_dirname = f"image_{image_index:06d}_{video_index:02d}"

                                new_dirpath = os.path.join(animation_dir, new_dirname)
                                old_dirpath = os.path.join(animation_dir, dirname)

                                if os.path.exists(new_dirpath):
                                    log.warning(
                                        "New animation directory already exists, skipping rename and deleting old directory.",
                                        old_dirpath=old_dirpath,
                                        new_dirpath=new_dirpath,
                                    )
                                    shutil.rmtree(old_dirpath)
                                else:
                                    log.info(
                                        "Renaming animation directory",
                                        old_dirpath=old_dirpath,
                                        new_dirpath=new_dirpath,
                                    )
                                    os.rename(old_dirpath, new_dirpath)

                        elif len(split_under) == 2:
                            video_index = 0
                            image_index = int(split_under[-1])
                            new_dirname = f"image_{image_index:06d}_{video_index:02d}"

                            new_dirpath = os.path.join(animation_dir, new_dirname)
                            old_dirpath = os.path.join(animation_dir, dirname)
                            if os.path.exists(new_dirpath):
                                log.warning(
                                    "New animation directory already exists, skipping rename",
                                    new_dirpath=new_dirpath,
                                )
                            else:
                                log.info(
                                    "Renaming animation directory",
                                    old_dirpath=old_dirpath,
                                    new_dirpath=new_dirpath,
                                )
                                os.rename(old_dirpath, new_dirpath)

        chapter_xml.attrs["version"] = "1.1"
    else:
        log.info("XML version is up to date (%s), no upgrade needed", version)

    return soup
