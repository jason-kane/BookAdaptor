"""Frame cues from the exact PCM tracks used to assemble the chapter."""
from functools import lru_cache
import json
from pathlib import Path
import wave

from PIL import Image, ImageDraw, ImageFont

from artifact_editor.tts.caption_alignment import clip_key, request_alignment


def caption_frames(chapter, tracks, fps, progress=None):
    """Return sparse frame changes, including explicit clears for silence."""
    clips = []
    samples = 0
    rate = None
    for phrase, path in tracks:
        with wave.open(str(path), 'rb') as wav:
            if rate is not None and wav.getframerate() != rate:
                raise ValueError('Narration sample rates differ.')
            rate = wav.getframerate()
            count = wav.getnframes()
        start = samples
        samples += count
        if phrase is None or phrase.get('type') == 'dinkus':
            continue
        text = ' '.join(phrase.get_text().split())
        if not text or not count:
            continue
        key = clip_key(text, path)
        clips.append(dict(key=key, text=text, start=start, count=count, duration=count / rate,
                          paragraph=int(phrase.find_parent('paragraph')['index']), filename=Path(path).name))

    aligned = {}
    if clips and chapter.language.lower() in ('english', 'en'):
        import const
        cache = Path(const.LIBRARY_DIR) / chapter.chapterdir / 'caption-words.json'
        try:
            stored = json.loads(cache.read_text())
        except (OSError, ValueError):
            stored = {}
        aligned = {c['key']: stored[c['key']] for c in clips if c['key'] in stored}
        missing = {c['key']: c for c in clips if c['key'] not in aligned}
        if missing:
            if progress:
                progress(5, f'Aligning action captions with {len(missing)} narration clips')
            aligned.update(request_alignment(chapter, list(missing.values())))
            temporary = cache.with_suffix('.tmp')
            temporary.write_text(json.dumps(aligned))
            temporary.replace(cache)

    changes = {}
    fallback = 0
    for clip in clips:
        words = clip['text'].split()
        times = aligned.get(clip['key'])
        start = round(clip['start'] * fps / rate)
        end = round((clip['start'] + clip['count']) * fps / rate)
        if not times or len(times) != len(words) or not any(times):
            fallback += 1
            changes[start] = (clip['text'], None)
            changes[end] = None
            continue

        # Each burst stays fixed while the emphasis moves. Break at long pauses.
        first = 0
        while first < len(words):
            stop = first + 1
            while stop < len(words) and stop - first < 6:
                if times[stop] and times[stop - 1] and times[stop][0] - times[stop - 1][1] > .4:
                    break
                if len(' '.join(words[first:stop + 1])) > 38:
                    break
                stop += 1
            while stop < len(words) and not times[stop]:
                stop += 1
            text = ' '.join(words[first:stop])
            last = next((i for i in reversed(range(first, stop)) if times[i]), None)
            for index in range(first, stop):
                interval = times[index]
                if interval is None:
                    continue
                begin, finish = interval
                frame = max(start, round((clip['start'] + begin * rate) * fps / rate))
                clear = min(end, round((clip['start'] + finish * rate) * fps / rate))
                if frame < clear:
                    changes[frame] = (text, index - first)
                    changes[clear] = None if index == last else (text, None)
            first = stop
        changes[end] = None
    if fallback and progress:
        progress(5, f'Using phrase timing for {fallback} clips without verified word boundaries')
    return changes


@lru_cache(maxsize=64)
def caption_layer(text, active, width, height):
    """Typeset complete caption text inside the picture's safe area."""
    size = round(min(height * .062, width * .068))
    words = text.split()
    while True:
        try:
            font = ImageFont.truetype('DejaVuSans-Bold.ttf', size)
        except OSError:
            font = ImageFont.truetype(str(Path(__file__).parents[1] / 'static/fonts/cardo/Cardo-Bold.ttf'), size)
        space = font.getlength(' ')
        lines = [[]]
        widths = [0]
        for index, word in enumerate(words):
            length = font.getlength(word)
            if lines[-1] and widths[-1] + space + length > width * .88:
                lines.append([])
                widths.append(0)
            if lines[-1]:
                widths[-1] += space
            lines[-1].append((index, word, widths[-1]))
            widths[-1] += length
        if (len(lines) <= 2 and max(widths) <= width * .88) or size <= 8:
            break
        size = max(8, int(size * .9))
    pad = round(size * .35)
    line_height = round(size * 1.3)
    layer = Image.new('RGBA', (round(max(widths)) + pad * 2, len(lines) * line_height + pad))
    draw = ImageDraw.Draw(layer)
    draw.rounded_rectangle((0, 0, layer.width - 1, layer.height - 1), radius=pad, fill=(8, 9, 13, 203))
    for row, line in enumerate(lines):
        x = (layer.width - widths[row]) / 2
        y = pad // 2 + row * line_height + line_height // 2
        for index, word, offset in line:
            draw.text((x + offset, y), word, font=font, anchor='lm',
                      fill='#ffdb55' if index == active else 'white')
    return layer


def overlay_caption(canvas, cue, has_credit):
    if cue:
        layer = caption_layer(*cue, *canvas.size)
        y = round(canvas.height * .07) if has_credit else round(canvas.height * .91) - layer.height
        canvas.alpha_composite(layer, ((canvas.width - layer.width) // 2, y))
