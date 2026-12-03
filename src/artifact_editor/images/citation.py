"""Draw optional source-image credits after framing and camera movement."""
from functools import lru_cache
from PIL import Image, ImageDraw, ImageFont


@lru_cache(maxsize=128)
def tag_image(fields, width, height):
    artist, title, year, medium, source_width, source_height, location = fields
    lines = [artist or 'Unknown Artist',
             ', '.join(filter(None, [title or 'Untitled', year])),
             ', '.join(filter(None, [medium, ' × '.join(filter(None, [source_width, source_height]))])),
             location]
    size = max(10, round(height / 70))
    try:
        font = ImageFont.truetype('DejaVuSans.ttf', size)
    except OSError:
        font = ImageFont.load_default()
    padding = max(4, size // 2)
    max_width = max(1, int(width * .42) - 2 * padding)
    wrapped = []
    for line in filter(None, lines):
        current = ''
        for character in line:
            if current and font.getlength(current + character) > max_width:
                wrapped.append(current)
                current = ''
            current += character
        wrapped.append(current)
    line_height = size + 4
    max_lines = max(1, (int(height * .35) - 2 * padding) // line_height)
    if len(wrapped) > max_lines:
        wrapped = wrapped[:max_lines]
        wrapped[-1] = wrapped[-1][:-1] + '…'
    tag = Image.new('RGB', (min(width, int(max(font.getlength(line) for line in wrapped)) + 2 * padding),
                            min(height, len(wrapped) * line_height + 2 * padding)), 'white')
    draw = ImageDraw.Draw(tag)
    for index, line in enumerate(wrapped):
        draw.text((padding, padding + index * line_height), line, font=font, fill='black')
    return tag


def overlay(canvas, values):
    if not values.get('show_citation'):
        return
    from artifact_editor.book.source import CITATION_FIELDS
    tag = tag_image(tuple(values.get(key, '') for key, _ in CITATION_FIELDS), *canvas.size)
    margin = max(2, round(canvas.height / 100))
    canvas.paste(tag, (max(0, canvas.width - tag.width - margin),
                       max(0, canvas.height - tag.height - margin)))
