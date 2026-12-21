"""Chapter card artwork and exact, locally typeset titles."""
import filecmp
from functools import lru_cache
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from . import cover

FONT = Path(__file__).parents[1] / 'static/fonts/cardo/Cardo-Bold.ttf'
VIGNETTE = 'vignette.png'


def custom_cover(directory):
    """Older chapter GETs cached a verbatim copy of a paragraph-zero image."""
    saved = directory / 'cover.png'
    if saved.is_symlink() or not saved.is_file():
        return None
    book_cover = directory.parents[1] / 'cover.png'
    if book_cover.is_file() and filecmp.cmp(saved, book_cover, shallow=False):
        return None
    for frame in directory.glob('paragraphs/000000/img*.png'):
        if frame.is_file() and filecmp.cmp(saved, frame, shallow=False):
            return None
    return saved


def version(directory, settings):
    # Include the title so renaming a vignette updates the lettering immediately.
    vignette = settings.get('vignette_chapters') is True
    parts = [directory.parents[1] / 'cover.png', directory / 'cover.png']
    if vignette:
        parts.extend([directory / VIGNETTE, directory / 'config.json'])
    return '-'.join(['vignette' if vignette else 'chapter',
                     *(str(path.stat().st_mtime_ns) for path in parts if path.is_file())])


def selection(book, number, settings, chapter_title):
    """Read only. Generation is an explicit job, never a side effect of browsing."""
    directory = book / 'chapter' / f'{number:04d}'
    saved = directory / 'cover.png'
    image = book / 'cover.png'
    if not image.is_file() or image.is_symlink():
        if saved.is_file() and not saved.is_symlink():
            return saved, ''
        return next((p for p in sorted(directory.glob('paragraphs/000000/img*.png'))
                     if p.is_file()), None), ''
    manual = custom_cover(directory)
    if manual:
        return manual, ''
    label = f'Chapter {number}'
    if settings.get('vignette_chapters') is True:
        label = ' '.join((chapter_title or '').split()) or label
        art = directory / VIGNETTE
        if art.is_file() and not art.is_symlink():
            return art, label
        # Use existing chapter art while awaiting a dedicated illustration.
        if saved.is_file() and not saved.is_symlink():
            return saved, label
        clean = cover.saved_artwork(book, settings)
        if clean.is_file() and not clean.is_symlink():
            image = clean
    return image, label


@lru_cache(maxsize=4)
def _base(path, modified):
    with Image.open(path) as original:
        original.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
        return original.convert('RGBA')


def _layout(label, width, height):
    """Wrap words and shrink to fit long titles, including unbroken names."""
    low, high = 1, max(1, min(width, height) // 9)
    best = ImageFont.truetype(str(FONT), 1), label
    while low <= high:
        size = (low + high) // 2
        font = ImageFont.truetype(str(FONT), size)
        lines = ['']
        for word in label.split():
            candidate = (lines[-1] + ' ' + word).strip()
            if font.getlength(candidate) <= width * .9:
                lines[-1] = candidate
            else:
                lines.append(word)
        if (all(lines) and len(lines) * size * 1.25 <= height * .42
                and all(font.getlength(line) <= width * .9 for line in lines)):
            best = font, '\n'.join(lines)
            low = size + 1
        else:
            high = size - 1
    return best


def labelled_png(path, label):
    image = _base(path, path.stat().st_mtime_ns).copy()
    width, height = image.size
    font, text = _layout(label, width, height)
    draw = ImageDraw.Draw(image)
    spacing = max(1, font.size // 8)
    left, top, right, bottom = draw.multiline_textbbox((0, 0), text, font=font, spacing=spacing, align='center')
    x = (width - right - left) // 2
    band = max(height // 5, bottom - top + font.size * 2 // 3)
    y = height - (band + bottom + top) // 2
    draw.rectangle((0, height - band, width, height), fill='#151515')
    draw.line((0, height - band, width, height - band), fill='#c3ab81', width=max(1, height // 400))
    draw.multiline_text((x, y), text, font=font, fill='#fff9eb', spacing=spacing, align='center')
    data = BytesIO()
    image.save(data, format='PNG', compress_level=2)
    return data.getvalue()
