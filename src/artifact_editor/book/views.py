import os
from pathlib import Path
import re
import json
from html import escape
from artifact_editor import loras

from flask import (
    Blueprint,
    redirect,
    render_template,
    request,
    url_for,
)

import styler.htmx as styles_htmx
import const
import logger
import roman
from artifact_editor import (
    config,
    presentation,
    tools,
)
from artifact_editor.author.author import Author
from artifact_editor.chapter import htmx as chapter_htmx
from artifact_editor.chapter.chapter import Chapter
from artifact_editor.characters import characters as character_store
from artifact_editor.characters import htmx as character_htmx

from . import htmx
from .book import Book

log = logger.log(__name__)

bp = Blueprint(
    "book",
    __name__,
    template_folder=os.path.join(os.path.dirname(__file__), "templates"),
)


@bp.post('/cover/generate')
def generate_cover(author, title):
    from flask import jsonify
    from cpu_queue import connection
    from . import cover, cover_generation
    if request.content_length and request.content_length > cover.MAX_BYTES + 65536:
        return jsonify(error='Choose an image up to 20 MB.'), 413
    book = Book(Author(author), title)
    try:
        with connection() as client:
            return jsonify(cover_generation.enqueue(client, book, request.form, request.files.get('image'))), 202
    except ValueError as error:
        return jsonify(error=str(error)), 400
    except RuntimeError as error:
        return jsonify(error=str(error)), 503


@bp.post('/cover')
def save_cover(author, title):
    from flask import jsonify
    from . import cover
    book = Book(Author(author), title)
    if request.content_length and request.content_length > cover.MAX_BYTES + 65536:
        return jsonify(error='Choose an image up to 20 MB.'), 413
    try:
        result = cover.save(book, request.files.get('image'), request.form.get('source', ''),
                            request.form.get('enabled') == 'true')
    except ValueError as error:
        return jsonify(error=str(error)), 400
    except OSError:
        log.exception('Unable to save book cover')
        return jsonify(error='Could not save the cover. Check the book directory and free space.'), 500
    return jsonify(result)


@bp.route('/source', methods=['GET', 'POST'])
def source_panel(author, title):
    from . import source, librivox
    book = Book(Author(author), title)
    message, error = '', False
    if request.method == 'POST':
        try:
            if request.form.get('action') == 'source_exclusions':
                source.save_excluded_characters(book, request.form.get('voice', ''),
                                                request.form.get('excluded_characters', ''))
                message = 'Excluded characters saved.'
            elif request.form.get('kind') == 'audio' and request.form.get('librivox_url', '').strip():
                if any(file.filename for file in request.files.getlist('files')):
                    raise ValueError('Choose either local files or a LibriVox URL.')
                if request.form.get('chapter', '').strip():
                    raise ValueError('Leave Chapter number empty to import a LibriVox edition.')
                librivox.enqueue_import(book, request.form['librivox_url'], request.form.get('voice', ''))
                message = 'LibriVox import queued. Recordings will appear here when complete.'
            else:
                count = source.upload(book, request.files.getlist('files'), request.form.get('kind'),
                                  request.form.get('voice', ''), request.form.get('chapter', ''))
                message = f'Uploaded {count} source file(s).'
        except (ValueError, OSError) as exc:
            message, error = str(exc), True
    from cpu_queue import connection
    client = connection()
    try:
        librivox_job = librivox.import_status(book, client)
    finally:
        client.close()
    images, voices = source.inventory(book)
    return render_template('book_source.html', librivox_job=librivox_job, book=book, author=book.author, title=title,
                           images=images, voices=voices, message=message, error=error,
                           citation_fields=source.citation_fields,
                           timing_panel_id=source.timing_panel_id,
                           source_exclusions={voice: source.excluded_characters(source.root(book) / 'audio' / voice)
                                              for voice in voices},
                           citations={name: source.citation(book, name) for name in images +
                                      [item['path'] for files in voices.values() for item in files]})


@bp.route('/source/citation', methods=['POST'])
def source_citation(author, title):
    from . import source
    book = Book(Author(author), title)
    name = request.form.get('file', '')
    try:
        values = source.save_citation(book, name, request.form)
    except (ValueError, OSError) as exc:
        # Keep the form and entered values available for correction/retry.
        values = {key: request.form.get(key, '') for key, _ in source.citation_fields(name)}
        values['show_citation'] = request.form.get('show_citation') == 'true'
        values['cast_text'] = request.form.get('cast', '')
        message, error = str(exc), True
    else:
        message, error = 'Citation saved.', False
    return render_template('book_source_citation.html', author=book.author, title=title,
                           citation_file=name, citation_values=values,
                           citation_fields=source.citation_fields,
                           citation_message=message, citation_error=error)


@bp.route('/source/file')
def source_file(author, title):
    from .source import media_path
    from flask import send_file
    try:
        path = media_path(Book(Author(author), title), request.args.get('file', ''))
    except ValueError as error:
        return str(error), 404
    response = send_file(path, conditional=True)
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response


@bp.route('/source/text/<int:number>')
def source_chapter_text(author, title, number):
    from flask import jsonify
    if number < 1:
        return 'Invalid chapter.', 404
    chapter = Chapter(Author(author), title, number, language='english')
    return jsonify(phrases=[dict(id=p.get('id'), index=p.get('index'),
                                speaker=p.get('speaker', 'Narrator'), type=p.get('type'),
                                text=p.get_text(' ')) for p in chapter.get_xml().find_all('phrase')])


@bp.route('/source/timings', methods=['GET', 'POST'])
def source_timings(author, title):
    from . import source
    from cpu_queue import connection
    if request.method == 'GET':
        return 'Timing status is streamed over WebSocket.', 405
    book = Book(Author(author), title)
    selected_voice = request.form.get('voice', '')
    client = connection()
    message = ''
    try:
        try:
            chapter = request.form.get('chapter', '')
            source.enqueue(client, book, selected_voice, int(chapter) if chapter else None,
                           retry_only=request.form.get('mode') == 'retry_gaps')
        except ValueError as error:
            message = str(error)
        entries = source.timing_status(client, book, selected_voice=selected_voice)
        ready = bool(client.exists('source_audio:worker'))
        return render_template('book_source_timings.html', author=book.author, title=title,
                               entries=entries, timing_message=message,
                               selected_voice=selected_voice,
                               selected_voice_id=source.timing_panel_id(selected_voice),
                               timings_id=source.timing_panel_id(selected_voice),
                               worker_ready=ready,
                               include_chapter_timings=False,
                               timings_url=url_for('library.book.source_timings', author=book.author.name,
                                                   title=title),
                               source_file_url=lambda file: url_for('library.book.source_file',
                                                                    author=book.author.name,
                                                                    title=title, file=file),
                               timing_panel_id=source.timing_panel_id)
    finally:
        client.close()


@bp.route('/pages/<kind>', methods=['PUT'])
def save_page_template(author, title, kind):
    from flask import jsonify
    from .pages import validate_delta
    keys = {'book_page': 'title_page_delta', 'chapter_page': 'chapter_page_delta'}
    if kind not in keys:
        return jsonify(error='Unknown page template.'), 404
    try:
        payload = request.get_json(silent=True)
        delta = validate_delta(payload)
        if kind == 'chapter_page' and 'disabled' in payload and type(payload['disabled']) is not bool:
            raise ValueError('Chapter page disabled must be a boolean.')
    except ValueError as error:
        return jsonify(error=str(error)), 400
    book = Book(Author(author), title)
    book.config[keys[kind]] = {'ops': delta['ops']}
    if kind == 'chapter_page' and 'disabled' in payload:
        book.config['disable_chapter_page'] = payload['disabled']
    book.save_config()
    return jsonify(saved=True)


@bp.route('/textoviva', methods=['GET', 'POST'])
def book_textoviva(author, title):
    from flask import jsonify
    from .textoviva import availability, chapter_updates, enqueue, published_transition
    book = Book(Author(author), title)
    if request.method == 'POST':
        payload = request.get_json(silent=True) if request.is_json else {}
        if not isinstance(payload, dict):
            return jsonify(error='Expected book video settings.'), 400
        try:
            return jsonify(job_id=enqueue(book, transition=payload.get('chapter_transition'))), 202
        except (ValueError, OSError) as error:
            return jsonify(error=str(error)), 409
    from cpu_queue import connection
    client = connection()
    try:
        job_id = client.get(f'book_textoviva:{author}:{title}')
        job = json.loads(client.get(f'cpu_job:{job_id}') or '{}') if job_id else {}
        return jsonify(**availability(book), chapter_updates=chapter_updates(book),
                       chapter_transition=published_transition(book), job={key: job[key] for key in
                       ('job_id', 'state', 'message', 'duration_seconds') if key in job})
    finally:
        client.close()


@bp.route('/textoviva/video')
def book_textoviva_video(author, title):
    from flask import send_file
    from .textoviva import output_path
    path = output_path(Book(Author(author), title))
    if not path.is_file():
        return 'Create the book video first.', 404
    response = send_file(path, mimetype='video/mp4', conditional=True,
                         as_attachment=request.args.get('download') == '1', download_name=f'{title}.mp4')
    response.cache_control.no_cache = True
    return response


@bp.route('/textoviva/companion/<kind>')
def book_textoviva_companion(author, title, kind):
    from flask import send_file
    from .textoviva import companion_path, output_path
    if kind not in ('chapters', 'toc'):
        return 'Unknown companion file.', 404
    book = Book(Author(author), title)
    path = companion_path(book, kind)
    if not path.is_file():
        return 'Create the book video to generate its chapter companion files.', 404
    # A crash between publication steps must not expose an older cut map for
    # a newer video. The manifest is published last and identifies its MP4.
    import json
    try:
        manifest = json.loads(companion_path(book, 'chapters').read_text(encoding='utf-8'))
        stat = output_path(book).stat()
        if (manifest['video_size_bytes'], manifest['video_mtime_ns']) != (stat.st_size, stat.st_mtime_ns):
            return 'Chapter companion files do not match the book video. Create the book video again.', 409
    except (OSError, ValueError, KeyError):
        return 'Chapter companion files are unavailable. Create the book video again.', 409
    response = send_file(path, as_attachment=True, download_name=f'{title}{path.suffixes[-2]}{path.suffix}',
                         mimetype='application/json' if kind == 'chapters' else 'text/plain')
    response.cache_control.no_cache = True
    return response


@bp.route("/", methods=["PUT"])
def set_book_metadata(author, title):
    author = Author(author)
    book = Book(author, title)

    if not book.bookdir:
        return render_template("404.html"), 404

    if 'genres' in request.form:
        from artifact_editor.genres import normalize
        try:
            selected_genres = normalize(json.loads(request.form['genres']))
        except (ValueError, TypeError):
            return 'Invalid genre selection', 400

    if 'default_image_template' in request.form:
        from artifact_editor.textoviva.workflow import image_engine_choices
        if request.form['default_image_template'] not in dict(image_engine_choices()):
            return "Invalid image generation engine", 400

    if 'default_i2v_template' in request.form:
        from artifact_editor.textoviva.workflow import video_engine_choices
        if request.form['default_i2v_template'] not in dict(video_engine_choices()):
            return "Invalid video generation engine", 400

    if 'vignette_chapters' in request.form and request.form['vignette_chapters'] not in {'true', 'false'}:
        return "Invalid vignette chapters setting", 400

    if 'action_captions' in request.form and request.form['action_captions'] not in {'true', 'false'}:
        return "Invalid action captions setting", 400

    if 'video_mode' in request.form and request.form['video_mode'] not in presentation.MODES:
        return "Invalid Video mode setting", 400

    if 'video_captions' in request.form and request.form['video_captions'] not in {'true', 'false'}:
        return "Invalid Video mode captions setting", 400

    if 'auto_chapter_title_pan' in request.form:
        if request.form['auto_chapter_title_pan'] not in {'true', 'false'}:
            return "Invalid chapter opening illustration setting", 400

    if "default_loras" in request.form:
        try:
            selected = loras.normalize(json.loads(request.form["default_loras"]))
            available = {item["filename"] for item in loras.catalog()}
            if any(value not in available for value in selected):
                raise ValueError("Unknown LoRA")
        except (ValueError, TypeError):
            return "Invalid LoRA selection", 400
        book.config["default_loras"] = selected

    if 'genres' in request.form:
        book.config['genres'] = selected_genres

    for name, value in request.form.items():
        if name in {"default_loras", "genres"}:
            continue
        match name:
            case "auto_chapter_title_pan" | "vignette_chapters" | "action_captions" | "video_captions":
                book.config[name] = value == 'true'
            case "style":
                log.info('Setting book config "default_style" to "%s"', value)
                book.config["default_style"] = value
            case _:
                log.info('Setting book config "%s" to "%s"', name, value)
                book.config[name] = value

    book.save_config()

    book_metadata = get_book_metadata(book)
    return book_metadata


@bp.route("/loras/new", methods=["GET", "POST"])
def lora_creation_wizard(author, title):
    from artifact_editor.book import lora_wizard
    from artifact_editor.book.lora_training import training_progress, training_steps

    author_obj = Author(author)
    book = Book(author_obj, title)
    if not book.bookdir:
        return render_template("404.html"), 404
    character_catalog = character_store.get_book_catalog(book)
    draft_id = request.args.get("draft", "")
    draft = None
    error = None
    try:
        if draft_id:
            draft = lora_wizard.load(book, draft_id)
        step = int(request.args.get("step", draft.get("step", 1) if draft else 1))
        if step not in range(1, 5) or (not draft and step != 1) or (draft and step > draft['step']):
            return "Complete the previous wizard steps first.", 400
    except (ValueError, FileNotFoundError):
        return "LoRA draft not found.", 404
    if request.method == "POST":
        try:
            from artifact_editor.book import lora_training
            if request.form.get('action') == 'save_source_selection':
                if not draft or step != 2:
                    return "Source image selection is unavailable.", 400
                with lora_training.locked(book, draft_id):
                    draft = lora_wizard.load(book, draft_id)
                    if draft['status'] in (*lora_training.ACTIVE, 'complete'):
                        return "This dataset is locked because training has been submitted.", 409
                    lora_wizard.save_source_selection(book, draft, request.form, character_catalog)
                return {"saved": True}
            if draft and draft['status'] in (*lora_training.ACTIVE, 'complete') and step != 4:
                return "This dataset is locked because training has been submitted.", 409
            if step == 4:
                draft = lora_training.enqueue(book, draft_id)
                from gpu_service import queue_manual_switch
                import os
                import redis
                client = redis.Redis(host=os.environ.get("REDIS_HOST", "redis"), decode_responses=True)
                try:
                    lora_training.publish_training_event(client, book)
                    queue_manual_switch(client, "training")
                finally:
                    client.close()
                return redirect(url_for("library.book.lora_creation_wizard", author=author,
                                        title=title, draft=draft['id'], step=4))
            if draft is None:
                draft = lora_wizard.create(book, request.form)
            else:
                with lora_training.locked(book, draft_id):
                    draft = lora_wizard.load(book, draft_id)
                    if step == 3 and request.form.get('remove_image'):
                        if draft.get('character_tag'):
                            raise ValueError('All character training images are included.')
                        if draft['status'] in (*lora_training.ACTIVE, 'complete'):
                            return "This dataset is locked because training has been submitted.", 409
                        draft = lora_wizard.remove_image(book, draft, request.form['remove_image'],
                                                        request.form, character_catalog)
                        return redirect(url_for("library.book.lora_creation_wizard", author=author,
                                                title=title, draft=draft['id'], step=3))
                    if (draft['status'] in (*lora_training.ACTIVE, 'complete')
                            or draft.get('caption_state') in ('queued', 'running')):
                        return "This dataset is locked while captions or training are being generated.", 409
                    draft = lora_wizard.update(book, draft, step, request.form, character_catalog)
            if step == 2:
                from artifact_editor.book import lora_captioning
                lora_captioning.enqueue(book, draft['id'])
            return redirect(url_for("library.book.lora_creation_wizard", author=author,
                                    title=title, draft=draft['id'], step=draft['step']))
        except ValueError as exc:
            error = str(exc)
    from artifact_editor.images.source import source_images
    references = source_images(book) if step == 2 else []
    if step == 2 and draft and draft.get('character_tag'):
        references = list(draft.get('selected_source_images') or lora_wizard.available_sources(book, draft))
    return render_template("lora_creation_wizard.html", book=book, draft=draft,
                           training_progress=training_progress(lora_wizard.directory(book, draft['id'])) if draft and draft.get('status') == 'training' else {},
                           training_steps=training_steps(len(draft['images'])) if draft else 0,
                           uncaptioned_count=sum(lora_wizard.needs_caption(item, draft['trigger']) for item in draft['images']) if draft else 0,
                           source_images=references, character_catalog=character_catalog,
                           source_characters={item.get('source_path'): item.get('character_tags', []) for item in (draft or {}).get('images', [])},
                           caption_text=lambda item: lora_wizard.caption_text(item, (draft or {}).get('trigger', '')),
                           selected_sources={item.get('source_path') for item in (draft or {}).get('images', [])},
                           author=author_obj, title=title, section="book", step=step,
                           steps=lora_wizard.STEPS, error=error,
                           values=request.form if request.method == "POST" and step == 1 else draft or {})


@bp.route("/loras/drafts/<draft_id>/images/<image_id>", methods=["PATCH"])
def autosave_lora_image(author, title, draft_id, image_id):
    from flask import jsonify
    from artifact_editor.book import lora_wizard, lora_training
    book = Book(Author(author), title)
    if not book.bookdir:
        return jsonify(error="Book not found."), 404
    changes = request.get_json(silent=True)
    if not isinstance(changes, dict) or not changes or set(changes) - {'caption', 'character_tags'}:
        return jsonify(error="Invalid image edit."), 400
    try:
        with lora_training.locked(book, draft_id):
            draft = lora_wizard.load(book, draft_id)
            if (draft['status'] in (*lora_training.ACTIVE, 'complete')
                    or draft.get('caption_state') in ('queued', 'running')):
                return jsonify(error="Image editing is locked while captioning or training is running."), 409
            catalog = character_store.get_book_catalog(book)
            item = lora_wizard.save_image_edit(book, draft, image_id, changes, catalog)
        return jsonify(saved=True, image_id=image_id, caption=lora_wizard.caption_text(item))
    except FileNotFoundError:
        return jsonify(error="Image draft not found."), 404
    except ValueError as exc:
        return jsonify(error=str(exc)), 400


@bp.route("/loras/drafts/<draft_id>/images/<image_id>/caption", methods=["GET", "POST"])
def generate_one_lora_caption(author, title, draft_id, image_id):
    from flask import jsonify
    from artifact_editor.book import lora_wizard, lora_captioning
    book = Book(Author(author), title)
    if not book.bookdir:
        return jsonify(error="Book not found."), 404
    try:
        draft = (lora_captioning.enqueue(book, draft_id, image_id=image_id)
                 if request.method == "POST" else lora_wizard.load(book, draft_id))
        item = next((item for item in draft['images'] if item['id'] == image_id), None)
        if item is None:
            return jsonify(error="Image not found."), 404
        return jsonify(caption_job_id=draft.get('caption_job_id'), state=draft.get('caption_state', 'draft'),
                       ready=bool(item.get('caption_generated')), caption=item['caption'],
                       error=draft.get('caption_error'))
    except (ValueError, FileNotFoundError) as exc:
        return jsonify(error=str(exc)), 400


@bp.route("/loras/drafts/<draft_id>/captions", methods=["POST"])
def generate_lora_captions(author, title, draft_id):
    from artifact_editor.book import lora_captioning
    book = Book(Author(author), title)
    if not book.bookdir:
        return render_template("404.html"), 404
    try:
        replace_all = request.form.get('replace_all') == 'true'
        lora_captioning.enqueue(book, draft_id, replace_all=replace_all)
    except (ValueError, FileNotFoundError) as exc:
        return str(exc), 400
    return redirect(url_for("library.book.lora_creation_wizard", author=author,
                            title=title, draft=draft_id, step=3))


@bp.route("/loras/characters", methods=["POST"])
def add_lora_character(author, title):
    from flask import jsonify
    book = Book(Author(author), title)
    if not book.bookdir:
        return jsonify(error="Book not found."), 404
    name = request.form.get('name', '').strip()
    if not name or len(name) > 160:
        return jsonify(error="Enter a character name of 1–160 characters."), 400
    tag = character_store.name_to_tag(name)
    if not tag:
        return jsonify(error="Enter a character name containing letters or numbers."), 400
    catalog = character_store.get_book_catalog(book)
    for existing_tag, character in catalog.items():
        existing_name = character.get('name', name) if hasattr(character, 'get') else character.name
        if existing_tag == tag or existing_name.casefold() == name.casefold():
            return jsonify(tag=existing_tag, name=existing_name)
    try:
        character_store.create_book_character(book, name, {
            'name': name, 'tag': tag, 'description': '',
            'tts_engine': 'kokoro', 'voices': [], 'aliases': [],
        })
    except ValueError as error:
        return jsonify(error=str(error)), 400
    return jsonify(tag=tag, name=name), 201


@bp.route("/loras/source")
def lora_book_source_image(author, title):
    from artifact_editor.images.source import source_image_path
    from flask import send_file
    book = Book(Author(author), title)
    if not book.bookdir:
        return render_template("404.html"), 404
    try:
        path = source_image_path(book, request.args.get('file', ''))
    except (ValueError, FileNotFoundError):
        return "Source image not found.", 404
    return send_file(path)


@bp.route("/loras/drafts/<draft_id>/images/<image_id>")
def lora_reference_image(author, title, draft_id, image_id):
    from artifact_editor.book import lora_wizard
    from flask import send_file
    book = Book(Author(author), title)
    if not book.bookdir:
        return render_template("404.html"), 404
    try:
        draft = lora_wizard.load(book, draft_id)
        item = next(item for item in draft['images'] if item['id'] == image_id)
    except (ValueError, FileNotFoundError, StopIteration):
        return "Reference image not found.", 404
    return send_file(lora_wizard.directory(book, draft_id) / 'dataset' / item['filename'])


@bp.route("/loras/drafts/<draft_id>/log")
def lora_training_log(author, title, draft_id):
    from artifact_editor.book import lora_wizard
    from flask import Response
    book = Book(Author(author), title)
    if not book.bookdir:
        return render_template("404.html"), 404
    try:
        lora_wizard.load(book, draft_id)
        path = lora_wizard.directory(book, draft_id) / 'training.log'
        if path.exists():
            with path.open('rb') as stream:
                stream.seek(max(0, path.stat().st_size - 65536))
                content = stream.read().decode('utf-8', errors='replace')
        else:
            content = "Waiting for the local training worker."
    except (ValueError, FileNotFoundError):
        return "LoRA draft not found.", 404
    return Response(content, mimetype='text/plain')


@bp.route("/loras/status")
def lora_status(author, title):
    book = Book(Author(author), title)
    if not book.bookdir:
        return render_template("404.html"), 404
    return lora_training_controls(book)


def lora_training_controls(book):
    from artifact_editor.book import lora_training
    entries = lora_training.queue_entries(const.LIBRARY_DIR, bookdir=book.bookdir)
    return render_template(
        "book_lora_training.html", book=book, entries=entries,
        training_active=any(entry['state'] in ('queued', 'running') for entry in entries),
    )


def lora_field(book):
    selected = loras.normalize(book.config.get("default_loras", []))
    options = "".join(
        f'<wa-option value="{escape(item["filename"], quote=True)}" {"selected" if item["filename"] in selected else ""}>{escape(item["name"])}</wa-option>'
        for item in loras.catalog()
    )
    return f"""<div class="wa-cluster" style="align-items: center">
        <wa-select label="Z-Image Turbo LoRAs" multiple clearable
        placeholder="Choose LoRAs" value="{escape(' '.join(selected), quote=True)}"
        hint="Default LoRAs for new Z-Image Turbo images in this book."
        hx-put="{book.set_book_metadata_url}" hx-trigger="change"
        hx-target="#book_metadata" hx-swap="outerHTML"
        hx-vals='js:{{default_loras: JSON.stringify(this.value)}}'>
        {options}</wa-select>
        {lora_training_controls(book)}
        </div>"""



def genres_field(book):
    """Edit book-wide genre selections through the existing metadata endpoint."""
    from artifact_editor.genres import GENRES, normalize
    selected = normalize(book.config.get('genres', []))
    options = ''.join(
        f'<wa-option value="{key}" {"selected" if key in selected else ""}>{escape(label)}</wa-option>'
        for key, label in GENRES.items())
    # Web Awesome 3.14 hydrates a multi-select from selected options. A joined
    # value attribute is treated as one option and overrides those defaults.
    return f'''<div class="wa-cluster">
        <wa-select label="Genres" multiple with-clear
            placeholder="Choose genres"
            hint="Applies to all chapters. Leave empty for general story interpretation."
            hx-put="{book.set_book_metadata_url}" hx-trigger="change"
            hx-target="#book_metadata" hx-swap="outerHTML"
            hx-vals='js:{{genres: JSON.stringify(this.value)}}'>
            {options}</wa-select>
        </div>'''


def publication_metadata_fields(book):
    from markupsafe import escape
    from artifact_editor.publish.youtube.credits import FIELDS, metadata_values, research_url
    values = metadata_values(book.config, book.author.pretty_name)
    fields = ''.join(
        f'<wa-input label="{escape(label)}" name="{key}" value="{escape(values[key])}" '
        f'hx-put="{escape(book.set_book_metadata_url)}" hx-trigger="change" '
        'hx-target="#book_metadata" hx-swap="outerHTML"></wa-input>'
        for key, label in FIELDS)
    return ('<wa-details summary="Source and publication credits">' + fields +
            f'<wa-button href="{escape(research_url(book.title, values["author"]))}" '
            'target="_blank" rel="noopener noreferrer">Research</wa-button>'
            '<p>Look up the source edition and enter verified credits. These appear in YouTube descriptions.</p></wa-details>')


def get_book_metadata(book):
    from artifact_editor.textoviva.workflow import default_image_workflow, image_engine_choices, default_video_workflow, video_engine_choices
    body_font_choices = [
        ("Helvetica", "Helvetica"),
        ("Cardo", "Cardo"),
        ("Roboto Condensed", "Roboto Condensed"),
        ("Times New Roman", "Times New Roman"),
        ("Calibri", "Calibri"),
        ("Calibri Light", "Calibri Light"),
        ("Sans-Serif", "Sans-Serif"),
    ]
    body_size_choices = [(f"{size}px", f"{size}px") for size in (12, 14, 16, 18, 20, 24, 28, 32)]
    body_font_styles = {
        "Helvetica": 'font-family: Helvetica, Arial, sans-serif;',
        "Cardo": 'font-family: Cardo, serif;',
        "Roboto Condensed": 'font-family: "Roboto Condensed", sans-serif;',
        "Times New Roman": 'font-family: "Times New Roman", serif;',
        "Calibri": 'font-family: Calibri, sans-serif;',
        "Calibri Light": 'font-family: "Calibri Light", sans-serif;',
        "Sans-Serif": 'font-family: sans-serif;',
    }
    def body_font_field():
        selected = book.config.get("default_body_font", "Helvetica")
        options = "".join(
            f'<wa-option value="{escape(font, quote=True)}" {"selected" if font == selected else ""} style="{style}">{escape(font)}</wa-option>'
            for font, style in body_font_styles.items()
        )
        return f'''<div class="wa-cluster">
            <div class="label">Body font:</div>
            <wa-select name="default_body_font" value="{escape(selected, quote=True)}"
                hx-put="{book.set_book_metadata_url}" hx-trigger="change"
                hx-target="#book_metadata" hx-swap="outerHTML transition:true">
                {options}
            </wa-select>
        </div>'''
    book_metadata = "".join(
        [
            book.input_field(
                "Title:", "pretty_title", book.config.get("pretty_title", book.title)
            ),
            book.input_field(
                "Subtitle:", "subtitle", book.config.get("subtitle", book.subtitle)
            ),
            publication_metadata_fields(book),
            genres_field(book),
            book.choice_field(
                "Style:",
                "default_style",
                book.config.get("default_style"),
                styles_htmx.get_style_choices(),
            ),
            book.choice_field(
                "T2I engine:", "default_image_template",
                default_image_workflow(book, const.DEFAULT_IMAGE_TEMPLATE), image_engine_choices(),
            ),
            book.choice_field(
                "Video engine:", "default_i2v_template",
                default_video_workflow(book), video_engine_choices(),
            ),
            lora_field(book),
            book.choice_field(
                "Aspect:",
                "aspect_ratio",
                book.config.get("aspect_ratio", ""),
                htmx.get_aspect_ratio_choices(),
            ),
            book.choice_field(
                "Layout:", "video_mode", presentation.selected(book), presentation.MODES.items(),
            ),
            f'''<wa-checkbox name="video_captions"
                {'checked' if book.config.get('video_captions') is True else ''}
                hint="Show captions over chapters in Video mode. Video mode fills the frame with the pictures, in the book's aspect ratio, and has no text page. Automatic uses it for chapters made from a film script. Render chapters again after changing this."
                hx-put="{book.set_book_metadata_url}" hx-trigger="change"
                hx-target="#book_metadata" hx-swap="outerHTML"
                hx-vals='js:{{video_captions: this.checked ? "true" : "false"}}'>
                Captions in Video mode
            </wa-checkbox>
            <wa-checkbox name="action_captions"
                {'checked' if book.config.get('action_captions') is True else ''}
                hint="For chapters that are not in Video mode: fill the frame with artwork and show captions over it as the narrator speaks. Re-render existing chapters before assembling the book."
                hx-put="{book.set_book_metadata_url}" hx-trigger="change"
                hx-target="#book_metadata" hx-swap="outerHTML"
                hx-vals='js:{{action_captions: this.checked ? "true" : "false"}}'>
                Action captions
            </wa-checkbox>''',
            body_font_field(),
            book.choice_field(
                "Body font size:", "default_body_font_size",
                book.config.get("default_body_font_size", "16px"), body_size_choices,
            ),
            f'''<wa-checkbox name="vignette_chapters"
                {'checked' if book.config.get('vignette_chapters') is True else ''}
                hint="Treat each chapter as a separate story. Characters start from their book appearance and keep their shared voices. Changes stay within the chapter."
                hx-put="{book.set_book_metadata_url}" hx-trigger="change"
                hx-target="#book_metadata" hx-swap="outerHTML"
                hx-vals='js:{{vignette_chapters: this.checked ? "true" : "false"}}'>
                Vignette Chapters
            </wa-checkbox>''',
            f'''<wa-checkbox name="auto_chapter_title_pan"
                {'checked' if book.config.get('auto_chapter_title_pan') is True else ''}
                hint="Keep the opening artwork and decorative title, remove body text, and pan left to right. Existing manual framing is preserved."
                hx-put="{book.set_book_metadata_url}" hx-trigger="change"
                hx-target="#book_metadata" hx-swap="outerHTML"
                hx-vals='js:{{auto_chapter_title_pan: this.checked ? "true" : "false"}}'>
                Automatically pan chapter opening illustrations
            </wa-checkbox>''',
        ]
    )
    return f"""<div id="book_metadata">
    {book_metadata}
    </div>"""


def _cover_previews(book):
    """Pair older Source selections as well as the most recent draft."""
    from filecmp import cmp
    from . import cover

    directory = Path(book.bookdir)
    images = directory / 'source' / 'images'
    saved = directory / 'cover.png'
    plain = cover.saved_artwork(directory, book.config)
    saved_pair = {}
    if plain != saved and plain.is_file() and not plain.is_symlink() and saved.is_file():
        saved_pair = dict(plain='images/' + plain.name, lettered='')
    pairs, latest = {}, {}
    # Prefer the most recent lettering pass when selecting the original.
    variants = (p for p in images.glob('cover-*-lettered-*.png') if p.is_file() and not p.is_symlink())
    for image in sorted(variants, key=lambda p: p.stat().st_mtime_ns, reverse=True):
        art = cover.original(image)
        if art != image and art.is_file() and not art.is_symlink():
            name, original = 'images/' + image.name, 'images/' + art.name
            pairs[name] = original
            latest.setdefault(original, name)
    if not saved_pair and saved.is_file() and not saved.is_symlink():
        for original, lettered in latest.items():
            if cmp(saved, directory / 'source' / original, shallow=False):
                saved_pair = dict(plain='', lettered=lettered)
                break
    return dict(saved=saved_pair, originals=pairs, latest=latest)


@bp.route("/")
def table_of_contents(author, title):
    """Display the table of contents for the selected layer."""
    author = Author(author)
    book = Book(author, title)

    if not book.bookdir:
        return render_template("404.html"), 404

    style = book.config.get("default_style", "")

    book_metadata = get_book_metadata(book)

    from artifact_editor.library.storage import location_roots, placements, status_key, move_controls
    from cpu_queue import connection
    import redis
    locations = location_roots()
    book_locations = placements(author.name, title)
    book_location = next(iter(book_locations), 'active')
    transfer = {}
    client = connection()
    try:
        transfer = client.hgetall(status_key(author.name, title))
    except redis.RedisError:
        pass
    finally:
        client.close()
    storage_conflict = len(book_locations) > 1

    from . import cover
    from .pages import templates
    from .textoviva import availability, chapter_updates, published_transition
    return render_template(
        "book.html",
        book=book,
        cover=cover.state(book),
        cover_previews=_cover_previews(book),
        page_templates=templates(book),
        textoviva_status=availability(book),
        textoviva_updates=chapter_updates(book),
        textoviva_transition=published_transition(book),
        storage_available=locations['storage'].is_dir(),
        shelf_available=locations['shelf'].is_dir(),
        book_location=book_location,
        book_move_controls=move_controls(author.name, title, book_location, transfer),
        storage_transfer=transfer,
        storage_conflict=storage_conflict,
        section="book",
        book_metadata=book_metadata,
        language="english",
        pretty_language="English",
        bookurl=book.bookurl,
        author=author,
        pretty_author=book.config.get("author", author),
        title=title,
        subtitle=book.config.get("subtitle", ""),
        pretty_title=book.config.get("pretty_title", title),
        bookdir=book.bookdir,
        chapter_list=chapter_htmx.chapter_list(author=author, title=title),
    )


@bp.route("/characters", methods=["GET"])
def characters_panel(author, title, message=""):
    author_obj = Author(author)
    chapter = Chapter(author_obj, title, 1, language="english")
    catalog = character_store.get_book_catalog(chapter)
    from artifact_editor.characters.appearance_counts import sort_character_tabs
    catalog = sort_character_tabs(chapter, catalog, whole_book=True)
    character_cards = {
        tag: character_htmx.character_data(chapter, character, whole_book=True, active="image")
        for tag, character in catalog.items()
    }
    from cpu_queue import connection
    from artifact_editor.characters.references import job_key
    from artifact_editor.characters.narrator import narrator_is_character
    with connection() as client:
        reference_job_id = client.get(job_key(chapter))
        reference_job = client.hgetall(f'video_job:{reference_job_id}') if reference_job_id else {}
    return render_template(
        "book_characters_panel.html",
        author=author_obj,
        title=title,
        chapter=chapter,
        characters=catalog,
        character_cards=character_cards,
        message=message,
        reference_job=reference_job,
        narrator_is_character=narrator_is_character(chapter),
    )


@bp.post('/characters/narrator-is-character')
def set_narrator_is_character(author, title):
    value = request.form.get('narrator_is_character')
    if value not in ('true', 'false'):
        return 'Invalid narrator setting.', 400
    book = Book(Author(author), title)
    book.config['narrator_is_character'] = value == 'true'
    book.save_config()
    if value == 'true' and character_store.get_book_character(book, 'Narrator') is None:
        narrator = dict(const.NARRATOR)
        narrator.update(name='Narrator', tag='Narrator')
        narrator.setdefault('aliases', [])
        character_store.create_book_character(book, 'Narrator', narrator)
    return characters_panel(author, title)


@bp.post('/characters/references')
def generate_character_references(author, title):
    from cpu_queue import connection
    from artifact_editor.characters.references import enqueue_references
    chapter = Chapter(Author(author), title, 1, language='english')
    try:
        with connection() as client:
            job_id = enqueue_references(client, chapter)
    except (RuntimeError, ValueError) as exc:
        return escape(str(exc)), 503
    return character_references_status(author, title, job_id)


@bp.get('/characters/references/<job_id>')
def character_references_status(author, title, job_id):
    import uuid
    from cpu_queue import connection
    from flask import make_response
    try:
        job_id = uuid.UUID(job_id).hex
    except ValueError:
        return 'Invalid job ID.', 400
    with connection() as client:
        job = client.hgetall(f'video_job:{job_id}')
    if not job or job.get('author') != author or job.get('title') != title or job.get('action') != 'book_character_references':
        return 'Character reference job not found.', 404
    response = make_response(render_template('character_reference_job.html',
        reference_job=job, author=Author(author), title=title))
    # Upgrade already-open editors still running the old interval fragment.
    if request.method == 'GET':
        response.headers['HX-Refresh'] = 'true'
    if job.get('state') in ('complete', 'failed'):
        response.headers['HX-Trigger'] = 'character-references-complete'
    return response


@bp.route("/characters/<character_tag>", methods=["DELETE"])
def delete_book_character(author, title, character_tag):
    from artifact_editor.characters.deletion import delete_book_character as delete_record

    chapter = Chapter(Author(author), title, 1, language="english")
    try:
        deleted = delete_record(chapter, character_tag)
    except ValueError as error:
        return str(error), 409
    if not deleted:
        return "Book character not found.", 404
    return characters_panel(author, title, message="Character deleted.")


@bp.route("/characters/<character_tag>/aliases", methods=["POST"])
def set_book_character_aliases(author, title, character_tag):
    chapter = Chapter(Author(author), title, 1, language="english")
    try:
        character_store.set_aliases(
            chapter, character_tag, request.form.get("aliases", "").splitlines()
        )
    except ValueError as error:
        return str(error), 400
    return "Aliases saved."


@bp.route("/characters", methods=["POST"])
def add_book_character(author, title):
    author_obj = Author(author)
    chapter = Chapter(author_obj, title, 1, language="english")
    name = request.form.get("name", "").strip()
    if not name:
        return "Enter a character name.", 400
    tag = character_store.name_to_tag(name)
    catalog = character_store.get_book_catalog(chapter)
    if tag in catalog:
        return "That character already exists in this book.", 409
    try:
        character_store.create_book_character(chapter, name, {
            "name": name, "tag": tag,
            "description": request.form.get("description", "").strip(),
            "tts_engine": "kokoro", "voices": [], "aliases": [],
        })
    except ValueError as error:
        return str(error), 400
    return characters_panel(author, title)


@bp.route("/characters/<character_tag>/rename", methods=["POST"])
def rename_book_character(author, title, character_tag):
    chapter = Chapter(Author(author), title, 1, language="english")
    try:
        character = character_store.rename_book_character(
            chapter, character_tag, request.form.get("name", "")
        )
    except ValueError as error:
        return str(error), 400
    return character_htmx.character_data(chapter, character, whole_book=True)


def ireplace(old, new, text):
    """
    replace only the _first_ instance of `old` in `text` with `new`.
    """
    index_l = text.lower().index(old.lower())
    out = text[:index_l] + new + text[index_l + len(old) :]
    log.info(f"{index_l} {text} -> {out}")
    return out


def indicates_a_new_chapter(book_config, index, book_lines):
    # line, previous_line, next_line):
    """
    Given config settings, does this line indicate we are starting a new chapter?
    """
    line = book_lines[index]
    previous_line = book_lines[index - 1] if index - 1 >= 0 else ""
    next_line = book_lines[index + 1] if index + 1 < len(book_lines) else ""

    clean_line = line.replace("*", "").strip().strip("_")
    as_list = clean_line.split()
    if not clean_line:
        return False

    if book_config.get("BIBLE_BREAKDOWN", False):
        # Each "book" of the bible is a chapter within
        # the system.  In our text file there are multiple
        # ways to differentiate them, I'm going simple.

        # two or more blank lines before
        # chapter title
        # two or more blank lines after

        # for the purpose of this function, we just need
        # to respond 'True' or 'False', we cam make it easy:
        if index < 2:
            # skip the first two lines, they are title/subtitle
            return False

        # the two previous lines are not blank
        if [l.strip() for l in book_lines[index - 2 : index]] != ["", ""]:
            return False

        # the two next lines are not blank
        if [l.strip() for l in book_lines[index + 1 : index + 3]] != ["", ""]:
            return False

        return True

    if book_config["HAS_NUMBERED_CHAPTERS"]:
        # 2
        try:
            int(as_list[0])
            return True
        except ValueError:
            return False
        except IndexError:
            # empty line
            return False

    elif book_config["HAS_ROMAN_NUMERAL_CHAPTERS"]:
        # the whole line is a valid roman numeral
        if book_config.get("CALL_THEM_CHAPTERS", False):
            if "CHAPTER" in clean_line.upper():
                clean_line = ireplace("CHAPTER", "", clean_line)
                if "." in clean_line and book_config.get(
                    "CHAPTER_TITLE_ON_SAME_LINE", False
                ):
                    # strip everything after the period
                    clean_line = clean_line[: clean_line.find(".")]
        elif book_config.get("CALL_THEM_CHAPTERS_OR_LETTERS", False):
            if "CHAPTER" in clean_line.upper():
                clean_line = ireplace("CHAPTER", "", clean_line)
                if "." in clean_line and book_config.get(
                    "CHAPTER_TITLE_ON_SAME_LINE", False
                ):
                    # strip everything after the period
                    clean_line = clean_line[: clean_line.find(".")]
            elif "LETTER" in clean_line.upper():
                clean_line = ireplace("LETTER", "", clean_line)
                if "." in clean_line and book_config.get(
                    "CHAPTER_TITLE_ON_SAME_LINE", False
                ):
                    # strip everything after the period
                    clean_line = clean_line[: clean_line.find(".")]
        elif book_config.get("CALL_THEM_BOOKS", False):
            if "BOOK" in clean_line.upper():
                clean_line = ireplace("BOOK", "", clean_line)

        clean_line = clean_line.strip(".").strip()
        if clean_line:
            return roman.is_roman_numeral(clean_line)
        else:
            # log.info(f"NOT roman numeral: {clean_line}")
            return False

    elif book_config["HAS_ALLCAPS_BREAKS"]:
        if clean_line:
            return clean_line.upper() == clean_line
        return False

    elif book_config["HAS_UNPUNCTUATED_SINGLE_LINE"]:
        if (
            (
                previous_line.strip() == ""  # preceded by a blank line
            )
            and (
                next_line.strip() == ""  # followed by a blank line
            )
            and (line[0] not in ["“"])
            and (
                line[0] == line[0].upper()  # starts with a capital letter
            )
            and (
                line[-1]
                not in ["]", ".", "!", "?", ";", ":"]  # does not end with punctuation
            )
        ):
            return True

        return False

    elif book_config["CALL_THEM_CHAPTERS_OR_LETTERS"]:
        if "CHAPTER" in clean_line.upper():
            remainder = clean_line.upper().replace("CHAPTER", "").strip().strip(".").strip()
            try:
                if int(remainder):
                    return True
            except ValueError:
                return False

            return False
        elif "LETTER" in clean_line.upper():
            remainder = clean_line.upper().replace("LETTER", "").strip().strip(".").strip()
            try:
                if int(remainder):
                    return True
            except ValueError:
                return False
            return False
        else:
            return False

    log.error('Unknown chapter break method in config: "%s"', book_config)
    return False


def bible_cleanup(chapter_text_list):
    """
            Input looks like:

    ---
    6:6 And it repented the LORD that he had made man on the earth, and it
    grieved him at his heart.



    6:7 And the LORD said, I will destroy man whom I have created from the
    face of the earth; both man, and beast, and the creeping thing, and
    the fowls of the air; for it repenteth me that I have made them.
    ----
            We want each verse on one line.
    """
    # print(chapter_text_list)

    verse = ""
    verse_text = ""

    as_list = []
    in_header = True

    for line in chapter_text_list:
        if in_header:
            if line[:4] == "1:1 ":
                in_header = False
            else:
                as_list.append(line)
                continue

        if line.strip() == "":
            continue

        # is this a new verse?
        m = re.match(r"(\d+:\d+)( ?.*)", line)
        if m:
            if verse and verse_text:
                # getting a new verse means the previous verse is complete.
                as_list.append(f"{verse} {verse_text}")

            verse = m.group(1)
            verse_text = str(m.group(2)).strip()
        else:
            # not a new verse == more text for the current verse.
            verse_text += " " + line.strip()

    if verse and verse_text:
        as_list.append(f"{verse} {verse_text}")

    # print(f"{as_list=}")
    # raise Exception("debug bible cleanup")
    return as_list


@bp.route("breakdown_chapters", methods=["POST"])
def breakdown_chapters(author, title):
    """
    Break down the book into chapters and return a list of chapters.

    the form POST body should include "raw" with the raw text of the book.
    """
    language = "english"
    author = Author(author)
    log.info("Author: %s, Title: %s", author, title)

    bookdir = os.path.join(author.name, title)
    book_config = config.get_config(bookdir)

    # we have:
    # mybook.config['HAS_NUMBERED_CHAPTERS'] = True
    #
    #                1.
    #
    # or
    #
    #             Chapter 1.
    #

    # mybook.config['HAS_ROMAN_NUMERAL_CHAPTERS'] = True
    #
    #                I.
    #
    # or
    #
    #             Chapter I.
    #

    # mybook.config['HAS_ALLCAPS_BREAKS'] = True
    #
    #             PART TWO
    #

    # mybook.config['HAS_CHAPTER_TITLE'] = True
    #
    #
    #             Chapter I.
    #             The Beginning
    # or
    #             Chapter I. The Beginning
    # log.info("request.form: %s", request.form)
    splitstyle = request.form.get("splitstyle")

    # default values
    book_config["BIBLE_BREAKDOWN"] = False

    if splitstyle == "number":
        book_config["HAS_NUMBERED_CHAPTERS"] = True
        book_config["HAS_ROMAN_NUMERAL_CHAPTERS"] = False
        book_config["HAS_ALLCAPS_BREAKS"] = False
        book_config["HAS_UNPUNCTUATED_SINGLE_LINE"] = False
        book_config["CALL_THEM_CHAPTERS_OR_LETTERS"] = False

    elif splitstyle == "roman":
        book_config["HAS_NUMBERED_CHAPTERS"] = False
        book_config["HAS_ROMAN_NUMERAL_CHAPTERS"] = True
        book_config["HAS_ALLCAPS_BREAKS"] = False
        book_config["HAS_UNPUNCTUATED_SINGLE_LINE"] = False
        book_config["CALL_THEM_CHAPTERS_OR_LETTERS"] = False

    elif splitstyle == "all_caps_title":
        book_config["HAS_NUMBERED_CHAPTERS"] = False
        book_config["HAS_ROMAN_NUMERAL_CHAPTERS"] = False
        book_config["HAS_ALLCAPS_BREAKS"] = True
        book_config["HAS_UNPUNCTUATED_SINGLE_LINE"] = False
        book_config["CALL_THEM_CHAPTERS_OR_LETTERS"] = False

    elif splitstyle == "unpunctuated_single_line":
        book_config["HAS_NUMBERED_CHAPTERS"] = False
        book_config["HAS_ROMAN_NUMERAL_CHAPTERS"] = False
        book_config["HAS_ALLCAPS_BREAKS"] = False
        book_config["HAS_UNPUNCTUATED_SINGLE_LINE"] = True
        book_config["CALL_THEM_CHAPTERS_OR_LETTERS"] = False

    elif splitstyle == "allcaps_and_chapter_roman":
        book_config["HAS_NUMBERED_CHAPTERS"] = False
        book_config["HAS_ROMAN_NUMERAL_CHAPTERS"] = True
        book_config["HAS_ALLCAPS_BREAKS"] = True
        book_config["HAS_UNPUNCTUATED_SINGLE_LINE"] = False
        book_config["CALL_THEM_CHAPTERS"] = True
        book_config["CALL_THEM_CHAPTERS_OR_LETTERS"] = False

    elif splitstyle == "CHAPTER_roman_title":
        book_config["HAS_NUMBERED_CHAPTERS"] = False
        book_config["HAS_ROMAN_NUMERAL_CHAPTERS"] = True
        book_config["HAS_ALLCAPS_BREAKS"] = False
        book_config["HAS_UNPUNCTUATED_SINGLE_LINE"] = False
        book_config["CALL_THEM_CHAPTERS"] = True
        book_config["CALL_THEM_CHAPTERS_OR_LETTERS"] = False
        book_config["CHAPTER_TITLE_ON_SAME_LINE"] = True

    elif splitstyle == "letter_or_chapter_arabic":
        book_config["HAS_NUMBERED_CHAPTERS"] = False
        book_config["HAS_ROMAN_NUMERAL_CHAPTERS"] = False
        book_config["HAS_ALLCAPS_BREAKS"] = False
        book_config["HAS_UNPUNCTUATED_SINGLE_LINE"] = False
        book_config["CALL_THEM_CHAPTERS"] = False
        book_config["CALL_THEM_CHAPTERS_OR_LETTERS"] = True

    elif splitstyle == "bible_breakdown":
        # based on the king james .txt I have
        book_config["BIBLE_BREAKDOWN"] = True

    elif splitstyle == "single_chapter":
        book_config["SINGLE_CHAPTER"] = True
    else:
        log.error("Unknown splitstyle: %s", splitstyle)

    config.save_config(bookdir, book_config)

    log.info("config: %s", book_config)
    index = 0
    chapter_text_list = []
    chapter_heading = None
    chapter_list = []

    raw = request.form.get("raw", "")

    if book_config.get("SINGLE_CHAPTER", False):
        log.info("Applying single chapter mode")
        chapter = Chapter(
            author=author,
            title=title,
            number=1,
            language=language,
        )
        os.makedirs(os.path.join(const.LIBRARY_DIR, chapter.languagedir), exist_ok=True)
        from .pages import save_raw_chapter
        save_raw_chapter(chapter, raw, book_config)
    else:
        previous_line = ""
        log.info("Breaking book into chapters (%s characters)", len(raw))

        book_lines = raw.splitlines()
        log.info("Found %d lines of text in book", len(book_lines))
        first = True
        for lineindex, line in enumerate(book_lines):
            log.info('Processing line %d: "%s"', lineindex, line)
            if indicates_a_new_chapter(
                book_config,
                lineindex,
                book_lines,
            ):
                log.info('New Chapter: "%s"', line)

                # start of a new (or first) chapter.
                # if the chapter title is on that same line this will
                # catch it.
                if chapter_text_list and not first:
                    log.info("Recording chapter %d", index + 1)
                    # we have a previous chapter, so we save it.
                    if book_config["BIBLE_BREAKDOWN"]:
                        chapter_text_list = bible_cleanup(chapter_text_list)

                    chapter = Chapter(
                        author=author,
                        title=title,
                        number=index + 1,
                        language=language,
                    )

                    os.makedirs(os.path.join(const.LIBRARY_DIR, chapter.languagedir), exist_ok=True)

                    from .pages import save_raw_chapter
                    save_raw_chapter(chapter, "\n".join(chapter_text_list), book_config, heading=chapter_heading)

                    index = len(chapter_list) + 1
                    chapter_list.append(
                        {
                            "index": index,
                            "slug": f"{index:04}",
                        }
                    )
                    chapter_text_list = [line]
                    chapter_heading = line
                elif first:
                    log.info("Starting first chapter")
                    first = False
                    chapter_heading = line
                    chapter_text_list.append(line)
                else:
                    chapter_text_list = [line]
                    chapter_heading = line
            else:
                if book_config["BIBLE_BREAKDOWN"]:
                    # some cleanup, want verses separated by newlines
                    # most of them already are, but there are many mistakes.
                    matching = True
                    while matching:
                        m = re.match(r"(.*[^[0-9])([0-9]+:[0-9]+)( ?.*)", line)

                        if m:
                            # there is a verse indicator inside the paragraph.
                            prefix = m.group(1)
                            verse = m.group(2)
                            rest = m.group(3).strip()
                            log.info(f"Splitting {verse}")

                            # record prefix
                            chapter_text_list.append(prefix)
                            # include everything else in the next line to evaluate
                            line = f"{verse} {rest}"

                        else:
                            # we are done
                            log.info('No more verses in line: "%s"', line)
                            chapter_text_list.append(line)
                            matching = False
                else:
                    chapter_text_list.append(line)

            previous_line = line

        # the leftover chapter
        if chapter_text_list:
            log.info("Recording final chapter %d", len(chapter_list) + 1)
            if book_config["BIBLE_BREAKDOWN"]:
                chapter_text_list = bible_cleanup(chapter_text_list)

            chapter = Chapter(
                author=author,
                title=title,
                number=index + 1,
                language=language,
            )

            os.makedirs(os.path.join(const.LIBRARY_DIR, chapter.languagedir), exist_ok=True)

            from .pages import save_raw_chapter
            save_raw_chapter(chapter, "\n".join(chapter_text_list), book_config, heading=chapter_heading)

            chapter_list.append(
                {
                    "index": index + 1,
                    "slug": f"chapter_{index + 1}",
                }
            )

    # return htmx_chapter_list(bookurl, author, title, chapter_list)
    book_url = url_for(
        "library.book.table_of_contents",
        author=author.name,
        title=title,
    )
    return redirect(book_url, code=302)


@bp.route("/characters/<character_tag>/merge", methods=["POST"])
def merge_book_character(author, title, character_tag):
    chapter = Chapter(Author(author), title, 1, language="english")
    try:
        character_store.merge_characters(
            chapter, character_tag, request.form.get("target_tag", "")
        )
        message = "Characters merged. Names retained as aliases and references updated."
    except ValueError as exc:
        message = str(exc)
    return characters_panel(author, title, message=message)
