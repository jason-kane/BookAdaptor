import glob
import os
import shutil

from flask import (
    Blueprint,
    Response,
    render_template,
    request,
    send_from_directory,
    url_for,
)

import const
import logger
from artifact_editor import (
    config,
    tools,
)
from artifact_editor.author.author import Author
from artifact_editor.author.profile import bibliography, bibliography_groups


log = logger.log(__name__)


def _location_speeds(paths):
    """Measure each physical device once with a temporary 10 MB file."""
    import json
    import time
    import uuid

    from cpu_queue import connection

    size = 10 * 1024 * 1024
    results = {}
    try:
        client = connection()
    except Exception:
        return results
    try:
        devices = {}
        for name, root in paths.items():
            try:
                if root.is_dir():
                    devices[name] = root.stat().st_dev
            except OSError:
                continue
        for device in set(devices.values()):
            names = [name for name, value in devices.items() if value == device]
            cache_key = f'library_device_speed:{device}'
            try:
                cached = client.get(cache_key)
                result = json.loads(cached) if cached else None
            except Exception:
                result = None
            if not isinstance(result, dict):
                # Active/Shelf are writable roots. Storage is read-only, so its
                # paired transfer mount provides the writable side of the same disk.
                target = paths[names[0]]
                if 'storage' in names:
                    writable = paths['storage'].parent / 'storage-transfer'
                    if not writable.is_dir():
                        # The on-demand artifactserver may not have the alias
                        # that CPU workers use for storage transfers.
                        writable = paths['storage']
                    if writable.is_dir() and writable.stat().st_dev == device:
                        target = writable
                probe = target / f'.library-speed-{uuid.uuid4().hex}.tmp'
                payload = b'\0' * size
                write_start = time.perf_counter()
                try:
                    with probe.open('xb') as handle:
                        handle.write(payload)
                        handle.flush()
                        os.fsync(handle.fileno())
                    write_seconds = max(time.perf_counter() - write_start, 1e-9)
                    read_start = time.perf_counter()
                    with probe.open('rb') as handle:
                        while handle.read(1024 * 1024):
                            pass
                    read_seconds = max(time.perf_counter() - read_start, 1e-9)
                    result = {
                        'write_mbps': round(size / write_seconds / (1024 * 1024), 1),
                        'read_mbps': round(size / read_seconds / (1024 * 1024), 1),
                    }
                    client.set(cache_key, json.dumps(result), nx=True)
                    cached = client.get(cache_key)
                    result = json.loads(cached) if cached else result
                except (OSError, ValueError):
                    result = None
                finally:
                    try:
                        probe.unlink(missing_ok=True)
                    except OSError:
                        pass
            for name in names:
                results[name] = result
    finally:
        client.close()
    return results

bp = Blueprint(
    'library',
    __name__,
    template_folder=os.path.join(
        os.path.dirname(__file__),
        "templates"
    ),
)

@bp.after_app_request
def record_library_access(response):
    """Track successful page visits, excluding assets and background requests."""
    from time import time
    from cpu_queue import connection
    import redis

    author = (request.view_args or {}).get('author')
    if (author and request.method == 'GET' and response.status_code == 200
            and response.mimetype == 'text/html'
            and request.headers.get('Sec-Fetch-Dest', 'document') == 'document'
            and not request.headers.get('HX-Request')):
        client = connection()
        try:
            client.hset('library:author_access', author, time())
        except redis.RedisError:
            log.warning('Unable to record library access', exc_info=True)
        finally:
            client.close()
    return response


def library_sections(authors, access):
    """Group each author's books by location, with recent Active authors first."""
    from copy import copy

    sections = []
    for location in ('active', 'shelf', 'storage'):
        entries = []
        for author in authors:
            books = [book for group in author.book_groups for book in group['books']
                     if book['location'] == location]
            if not books and (location != 'active' or author.book_count):
                continue
            entry = copy(author)
            entry.book_groups = bibliography_groups(books)
            entry.book_count = len(books)
            entry.processed_count = sum(book['processed'] for book in books)
            entries.append(entry)
        entries.sort(key=lambda author: (
            -float(access.get(author.name, 0)) if location == 'active' else 0,
            author.name.casefold(), author.name))
        sections.append(dict(location=location, authors=entries))
    return sections


def library_authors():
    """Inventory the Active catalog and reconcile whole-book external links."""
    from pathlib import Path
    from .storage import location_roots, placements, sync_shelf_catalog
    sync_shelf_catalog()
    paths = location_roots()
    active = paths['active']
    excluded = {'home', 'active', 'lost+found', 'global_characters', 'Theater',
                'loras', 'sounds', 'stockpile', 'style_exploration', '__pycache__'}
    names = set()
    if active.is_dir():
        names.update(p.name for p in active.iterdir() if p.is_dir() and not p.is_symlink()
                     and not p.name.startswith('.') and p.name not in excluded)
    authors = []
    for name in sorted(names):
        author = Author(name)
        books = []
        directory = active / name
        if directory.is_dir():
            for book in bibliography(directory):
                copies = placements(name, book['title'])
                if not copies:
                    continue
                book['location'] = next(iter(copies))
                book['conflict'] = False
                books.append(book)
        author.book_groups = bibliography_groups(books)
        author.book_count = len(books)
        author.processed_count = sum(book['processed'] for book in books)
        author.is_active = (active / name).is_dir()
        authors.append(author)
    return authors


def library_page(section):
    from .storage import location_roots, status_key, move_controls
    from cpu_queue import connection
    import redis
    statuses = {}
    access = {}
    client = connection()
    try:
        access = client.hgetall('library:author_access')
        keys = list(client.scan_iter('library_transfer:*'))
        if keys:
            with client.pipeline() as pipe:
                for key in keys:
                    pipe.hgetall(key)
                statuses = dict(zip(keys, pipe.execute()))
    except redis.RedisError:
        pass
    finally:
        client.close()
    authors = library_authors()
    size_client = connection()
    try:
        from .book_size import cached_sizes
        size_paths = location_roots()
        size_books = [
            (author.name, book['title'], book['location'])
            for author in authors for group in author.book_groups for book in group['books']
        ]
        sizes = cached_sizes(size_client, size_books, size_paths)
        for author in authors:
            for group in author.book_groups:
                for book in group['books']:
                    book['disk_size'] = sizes.get(
                        (author.name, book['title'], book['location']), '—'
                    )
    finally:
        size_client.close()
    for author in authors:
        for group in author.book_groups:
            for book in group['books']:
                book['transfer'] = statuses.get(status_key(author.name, book['title']), {})
                book['move_controls'] = move_controls(author.name, book['title'], book['location'], book['transfer'])
    paths = location_roots()
    capacity = {}
    for name, root in paths.items():
        try:
            if root.is_dir():
                usage = shutil.disk_usage(root)
                capacity[name] = {
                    'total': usage.total,
                    'used': usage.used,
                    'free': usage.free,
                    'percent': round(usage.used / usage.total * 100) if usage.total else 0,
                    'device': root.stat().st_dev,
                }
            else:
                capacity[name] = None
        except OSError:
            capacity[name] = None
    speeds = _location_speeds(paths)
    return render_template('library.html', authors=authors, library_sections=library_sections(authors, access), section=section,
                           storage_available=paths['storage'].is_dir(), shelf_available=paths['shelf'].is_dir(),
                           capacity=capacity, speeds=speeds)


@bp.route('/textoviva')
def textoviva():
    return library_page('textoviva')


@bp.route('/')
def library():
    return library_page('library')


@bp.route('/<author>/<title>/cover.png')
def book_cover(author, title):
    from .storage import placements
    from .covers import first_frame
    directories = list(placements(author, title).values())
    for directory in directories:
        for relative in ('cover.png', 'chapter/0001/cover.png'):
            path = directory / relative
            if path.is_file():
                return send_from_directory(directory, relative)
    for directory in directories:
        path = first_frame(directory, author, title)
        if path is not None:
            return send_from_directory(path.parent, path.name)
    return send_from_directory(os.path.join(os.path.dirname(__file__), 'static'), 'placeholder_cover.png')


@bp.post('/<author>/<title>/location')
def move_book(author, title):
    import uuid
    import redis
    from flask import jsonify
    from cpu_queue import Batch, connection
    from .storage import (StorageError, location_roots, placements, book_path, book_lock, check_jobs,
                          pending_key, status_key, transfer_identity, can_resume,
                          TRANSFER_SLOT, release_transfer_slot, managed_link_location, linked_media_locations)
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        return jsonify(error='Choose Active, Shelf, or Storage.'), 400
    target = payload.get('target')
    paths = location_roots()
    if not isinstance(target, str) or target not in paths:
        return jsonify(error='Choose Active, Shelf, or Storage.'), 400
    if not paths[target].is_dir():
        return jsonify(error=f'{target.title()} is not mounted.'), 503
    client = connection()
    reserved = False
    transfer_slot_reserved = False
    submitted = False
    try:
        with book_lock(author, title, exclusive=True):
            previous = client.hgetall(status_key(author, title))
            source = payload.get('source')
            if source is None:
                candidates = set(placements(author, title)) - {target}
                source = next(iter(candidates)) if len(candidates) == 1 else None
            if not isinstance(source, str) or source not in paths or source == target:
                raise StorageError('Choose the source location for this book.')
            if not paths[source].is_dir():
                raise StorageError(f'{source.title()} is not mounted.')
            destination = book_path(paths[target], author, title) if target != 'active' else paths['active'] / author / title
            virtual_destination = (target == 'active'
                                   and managed_link_location(destination, author, title) == source)
            resumable = not virtual_destination and can_resume(destination, previous, target)
            consolidated = (source == 'active' and previous.get('source') == 'active'
                            and previous.get('target') == target
                            and previous.get('state') in ('failed', 'cancelled')
                            and managed_link_location(paths['active'] / author / title, author, title) == 'shelf')
            if not consolidated and not book_path(paths[source], author, title).is_dir() and not resumable:
                raise StorageError('The source book was not found.')
            if not virtual_destination and destination.exists() and not resumable and not (
                source == 'active' and (target == 'shelf' or target in linked_media_locations(author, title))
            ):
                raise StorageError('A book already exists at the destination. Nothing was overwritten.')
            if destination.is_symlink() and not virtual_destination:
                raise StorageError('Books must not be arbitrary symbolic links.')
            check_jobs(client, author, title)
            reserved = bool(client.set(pending_key(author, title), '1', nx=True))
            if not reserved:
                raise StorageError('A move is already queued for this book.')
            transfer_id = (previous.get('transfer_id') if previous.get('state') in ('failed', 'cancelled')
                           and previous.get('target') == target else None) or uuid.uuid4().hex
            transfer_slot_reserved = bool(client.set(TRANSFER_SLOT, transfer_id, nx=True))
            if not transfer_slot_reserved:
                raise StorageError('Another book is already moving. Wait for it to finish before starting another move.')
            client.hset(status_key(author, title), mapping=dict(
                state='queued', source=source, target=target, author=author, title=title,
                transfer_id=transfer_id,
                job_id='', phase='', bytes_done=0, bytes_total=0, message='Waiting for a CPU worker…'))
            batch = Batch(client, chapter=dict(author=author, title=title), track_status=True)
            job_id = batch.submit('move_book', dict(author=author, title=title, source=source, target=target,
                                                  transfer_id=transfer_id, mount_identity=transfer_identity(paths, source, target)),
                                  f'Move to {target} · {title}')
            submitted = True
            client.hset(status_key(author, title), 'job_id', job_id)
        if not client.get('cpu_jobs:pool'):
            from worker_startup import ensure_worker_services
            try:
                ensure_worker_services(cpu_only=True)
            except RuntimeError:
                client.hset(status_key(author, title), 'message', 'Queued; CPU worker needs to be started.')
        return jsonify(job_id=job_id, state='queued'), 202
    except StorageError as error:
        return jsonify(error=str(error)), 409
    except redis.RedisError:
        return jsonify(error='The task service is unavailable. Try again shortly.'), 503
    finally:
        if reserved and not submitted:
            client.delete(pending_key(author, title))
            if transfer_slot_reserved:
                release_transfer_slot(client, transfer_id)
            client.hset(status_key(author, title), mapping=dict(state='failed', message='Unable to queue the move.'))
        client.close()


@bp.get('/<author>/<title>/location')
def transfer_status(author, title):
    from flask import jsonify
    from cpu_queue import connection
    from .storage import status_key
    from .transfer_events import snapshot
    client = connection()
    try:
        return jsonify(snapshot(client, status_key(author, title)))
    finally:
        client.close()


@bp.route("/author/add", methods=["POST"])
def add_author():
    from artifact_editor.author.profile import safe_name

    author_name = request.form.get("author_name", "").strip()
    if not author_name:
        return Response("Missing author name", status=400, mimetype="text/plain")

    try:
        author_name = safe_name(author_name)
    except ValueError as error:
        return Response(str(error), status=400, mimetype="text/plain")

    author = Author(author_name)
    from_form = request.headers.get("HX-Request") == "true"
    message = f"Author {author_name} created"
    try:
        os.mkdir(author.authordir)
    except FileExistsError:
        message = f"Author {author_name} already exists"
        if not from_form or not os.path.isdir(author.authordir) or os.path.islink(author.authordir):
            return Response(message, status=400, mimetype="text/plain")

    response = Response(message, mimetype="text/plain")
    if from_form:
        response.headers["HX-Redirect"] = url_for("library.author.author_base", author=author_name)
    return response


@bp.route("/<author>/<title>/<chapter_number>/video/cover.png")
@bp.route("/<author>/<title>/<chapter_number>/cover.png")
def chapter_cover(author, title, chapter_number):
    """if we have a cover image, use it."""
    log.info(f"Request for chapter cover: {author}/{title}/{chapter_number}")
    chapter = int(chapter_number.lstrip("0"))
    chapterdir = tools.get_chapterdir(author, title, chapter)
    
    if not chapterdir:
        log.info(f"Chapter directory not found for {author}/{title}/{chapter_number}")
        return render_template("404.html"), 404

    cover_path = os.path.join(
        const.LIBRARY_DIR, chapterdir, "cover.png"
    )
    
    if not os.path.exists(cover_path):
        log.info(f"Cover image not found for {chapterdir}, generating from first paragraph.")
        first_paragraph_dir = os.path.join(
            const.LIBRARY_DIR,
            chapterdir,
            "paragraphs", 
            "000000"
        )
        
        try:
            first_frame = glob.glob(
                os.path.join(
                    first_paragraph_dir,
                    "img*.png"
                )
            )[0]
        except IndexError:
            log.error(f"No images found in {first_paragraph_dir} to use as cover.")
            return send_from_directory(
                os.path.join(
                    os.path.dirname(__file__), 
                    "static"
                ),
                "placeholder_cover.png"
            )

        # copy the first image as the cover image   
        shutil.copyfile(
            os.path.join(first_paragraph_dir, first_frame),
            cover_path
        )
    
    return send_from_directory(
        os.path.join(const.LIBRARY_DIR, chapterdir),
        "cover.png"
    )



@bp.route("/sounds/<src>")
def sounds_src(src):
    sound_path = os.path.join(const.SOUND_DIR, src)

    if not os.path.exists(sound_path):
        log.error(f"Sound file not found: {sound_path}")
        return "Sound file not found", 404

    return send_from_directory(
        const.SOUND_DIR,
        src
    )
