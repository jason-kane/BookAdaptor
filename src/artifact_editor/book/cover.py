"""The explicit book cover is independent of the library's thumbnail fallbacks."""
import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

from PIL import Image, ImageOps

from . import source

MAX_BYTES = 20 * 1024 * 1024
MAX_PIXELS = 32_000_000
STYLE_KEY = 'krea2_cover_style'
ARTWORK_KEY = 'cover_artwork'
# All lettering variants share the original artwork ID, even after a new draft.
CANDIDATE = re.compile(r'(cover-[0-9a-f]{32})(-lettered-[0-9a-f]{32})?\.png')


def original(path):
    match = CANDIDATE.fullmatch(path.name)
    if match and match[2]:
        return path.with_name(match[1] + '.png')
    return path


def saved_artwork(directory, settings):
    name = settings.get(ARTWORK_KEY)
    if isinstance(name, str) and CANDIDATE.fullmatch(name):
        return directory / 'source' / 'images' / name
    return directory / 'cover.png'


def lettering_input(book, upload, source_name):
    """Snapshot the selected art before queueing so a retry never edits an edit."""
    if upload and source_name:
        raise ValueError('Choose one cover image.')
    if upload:
        stream = _upload_stream(upload)
    else:
        if source_name:
            path = source.media_path(book, source_name)
            if path.suffix.lower() not in source.IMAGE_EXTENSIONS:
                raise ValueError('Choose a source image.')
            path = original(path)
        else:
            path = saved_artwork(Path(book.bookdir), book.config)
        if path.is_symlink() or not path.is_file():
            raise ValueError('Generate or select artwork before adding lettering.')
        if path.parent == source.root(book) / 'images' and CANDIDATE.fullmatch(path.name):
            return 'images/' + path.name
        stream = path
    directory = source.root(book) / 'images'
    source.prepare_source_directory(book, directory)
    name = 'cover-' + uuid4().hex + '.png'
    _write_png(book, stream, directory / name)
    return 'images/' + name


def state(book):
    path = Path(book.bookdir) / 'cover.png'
    version = path.stat().st_mtime_ns if path.is_file() and not path.is_symlink() else None
    return dict(version=str(version) if version else '', enabled=bool(version) and book.config.get(STYLE_KEY) is True)


def _upload_stream(upload):
    if upload.stream.seek(0, os.SEEK_END) > MAX_BYTES:
        raise ValueError('Choose an image up to 20 MB.')
    upload.stream.seek(0)
    return upload.stream


def _write_png(book, stream, destination):
    """Decode before publishing. Never copy metadata or use a client filename."""
    try:
        with Image.open(stream) as original:
            if original.width * original.height > MAX_PIXELS:
                raise ValueError('Choose an image with at most 32 million pixels.')
            if getattr(original, 'is_animated', False):
                raise ValueError('Choose a single still image.')
            image = ImageOps.exif_transpose(original).convert('RGBA' if original.has_transparency_data else 'RGB')
            image.info.clear()
    except (Image.DecompressionBombError, OSError, SyntaxError) as error:
        raise ValueError('Choose a valid still image.') from error
    owner = source.source_owner(book)
    with NamedTemporaryFile(dir=book.bookdir, delete=False) as tmp:
        path = Path(tmp.name)
        try:
            image.save(tmp, format='PNG')
            tmp.flush()
            if os.geteuid() == 0:
                os.fchown(tmp.fileno(), owner.st_uid, owner.st_gid)
            os.fchmod(tmp.fileno(), 0o644)
            os.replace(path, destination)
        finally:
            path.unlink(missing_ok=True)


def save(book, upload, source_name, enabled):
    if upload and source_name:
        raise ValueError('Choose one cover image.')
    destination = Path(book.bookdir) / 'cover.png'
    artwork = None
    if upload:
        _write_png(book, _upload_stream(upload), destination)
    elif source_name:
        path = source.media_path(book, source_name)
        if path.suffix.lower() not in source.IMAGE_EXTENSIONS:
            raise ValueError('Choose a source image.')
        clean = original(path)
        if clean != path and clean.parent == source.root(book) / 'images':
            if clean.is_symlink() or not clean.is_file():
                raise ValueError('The original cover artwork is missing.')
            artwork = clean.name
        _write_png(book, path, destination)
    elif not state(book)['version']:
        raise ValueError('Choose a cover image first.')
    else:
        artwork = book.config.get(ARTWORK_KEY)
    if book.config.get(STYLE_KEY) is not enabled or book.config.get(ARTWORK_KEY) != artwork:
        book.config[STYLE_KEY] = enabled
        if artwork:
            book.config[ARTWORK_KEY] = artwork
        else:
            book.config.pop(ARTWORK_KEY, None)
        book.save_config()
    return state(book)
