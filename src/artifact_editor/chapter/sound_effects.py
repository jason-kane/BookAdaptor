"""Reusable sound assets, Freesound citations, and frame-aligned effect mixing."""
import json
import math
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlparse

from bs4 import BeautifulSoup
from filelock import FileLock
import requests

INTRO_SECONDS = 1.0
BACKGROUND_SECONDS = 5.0
MAX_DOWNLOAD = 100 * 1024 * 1024


def sound_path(directory, filename):
    root = Path(directory).resolve()
    path = (root / filename).resolve()
    if not filename or path.parent != root or path.suffix.lower() not in ('.mp3', '.wav', '.ogg'):
        raise ValueError('Choose a downloaded sound effect')
    if not path.is_file():
        raise ValueError('Sound effect file no longer exists')
    return path


def audio_duration(path):
    result = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
                             '-of', 'default=noprint_wrappers=1:nokey=1', str(path)],
                            capture_output=True, text=True, timeout=30, check=True)
    duration = float(result.stdout.strip())
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError('The sound effect has no playable audio')
    return duration


def metadata(directory, filename):
    path = sound_path(directory, filename)
    sidecar = path.with_suffix(path.suffix + '.json')
    return json.loads(sidecar.read_text()) if sidecar.is_file() else {'title': filename}


def parse_freesound(html, url):
    soup = BeautifulSoup(html, 'html.parser')
    def meta(key):
        tag = soup.find('meta', attrs={'property': key}) or soup.find('meta', attrs={'name': key})
        return tag.get('content', '') if tag else ''
    share = soup.select_one('[data-static-file-url]')
    preview = share.get('data-static-file-url') if share else meta('twitter:player:stream')
    parsed = urlparse(preview or '')
    if parsed.scheme != 'https' or parsed.netloc != 'cdn.freesound.org' or not re.fullmatch(
            r'/previews/\d+/\d+_\d+-(?:hq|lq)\.mp3', parsed.path):
        raise ValueError('Freesound did not provide a downloadable MP3 preview')
    license_link = soup.find('a', href=re.compile(r'^https?://creativecommons.org/(?:licenses|publicdomain)/'))
    creator = meta('og:audio:artist')
    title = meta('og:audio:title')
    description = soup.select_one('#soundDescriptionSection')
    if not license_link or not creator or not title:
        raise ValueError('Could not read Freesound creator, title, and license; nothing was imported')
    date = (soup.find('meta', attrs={'itemprop': 'datePublished'}) or soup.find('time')
            or soup.select_one('.bw-sound-page__user p.text-grey'))
    source_date = (date.get('content') or date.get('datetime') or date.get_text(' ', strip=True)) if date else ''
    return {'source_date': source_date, 'title': title, 'creator': creator, 'source_url': url,
            'description': description.get_text('\n', strip=True) if description else meta('twitter:description'),
            'license': license_link.get_text(' ', strip=True), 'license_url': license_link['href'].replace('http://', 'https://', 1),
            'download_url': preview, 'download_kind': 'Freesound MP3 preview'}


def _fetch(url, limit):
    # Only fixed Freesound hosts are fetched; redirects never reach arbitrary hosts.
    with requests.get(url, timeout=(10, 45), stream=True, allow_redirects=False) as response:
        response.raise_for_status()
        if response.status_code != 200:
            raise ValueError('Freesound did not return the requested file')
        data = bytearray()
        for chunk in response.iter_content(65536):
            data.extend(chunk)
            if len(data) > limit:
                raise ValueError('Freesound response is too large')
        return bytes(data)


def import_freesound(directory, url):
    if not isinstance(url, str):
        raise ValueError('Enter a Freesound sound URL')
    parsed = urlparse(url.strip())
    match = re.fullmatch(r'/people/([A-Za-z0-9_.-]+)/sounds/(\d+)/?', parsed.path)
    if parsed.scheme != 'https' or parsed.netloc != 'freesound.org' or not match or parsed.query or parsed.fragment:
        raise ValueError('Enter a Freesound sound URL: https://freesound.org/people/creator/sounds/123/')
    canonical = f'https://freesound.org/people/{match[1]}/sounds/{match[2]}/'
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    filename = f'freesound_{match[2]}.mp3'
    destination = directory / filename
    with FileLock(str(destination) + '.lock'):
        if destination.is_file() and destination.with_suffix('.mp3.json').is_file():
            return filename
        info = parse_freesound(_fetch(canonical, 4 * 1024 * 1024), canonical)
        data = _fetch(info['download_url'], MAX_DOWNLOAD)
        with tempfile.NamedTemporaryFile(dir=directory, suffix='.mp3') as temp:
            temp.write(data)
            temp.flush()
            info['source_duration'] = audio_duration(temp.name)
            shutil.copyfile(temp.name, destination)
        sidecar = destination.with_suffix('.mp3.json')
        sidecar.write_text(json.dumps(info, ensure_ascii=False, indent=2))
    return filename


def add_sound(chapter, phrase_index, position='below', word_index=0):
    from .timeline import anchor_word
    soup = chapter.get_xml()
    target = soup.find('phrase', index=str(phrase_index))
    if target is None or position not in ('above', 'below'):
        raise ValueError('Invalid timeline insertion position or phrase')
    document = soup if isinstance(soup, BeautifulSoup) else BeautifulSoup('', 'xml')
    index = max((int(tag['index']) for tag in soup.find_all('sound')), default=-1) + 1
    sound = document.new_tag('sound', attrs={'index': str(index), 'anchor_word': str(anchor_word(target, word_index)),
                                           'blocking': '0',
                                           'start': '0', 'stop': '0', 'duration': '0', 'frames': '0'})
    (target.insert_before if position == 'above' else target.insert_after)(sound)
    chapter.save_timeline()
    return sound


def configure_sound(chapter, sound, directory, filename, start, stop, blocking, fps, volume=100, *,
                    end_volume=None, hold=0, fade=0, delay=None, cue=None):
    path = sound_path(directory, filename)
    info = metadata(directory, filename)
    source_duration = audio_duration(path)
    # Initialize only a new Stable Audio assignment. Subsequent mixer edits win.
    if filename != sound.get('src') and info.get('model') == 'stabilityai/stable-audio-3-medium':
        start = 0
        stop = min(INTRO_SECONDS + BACKGROUND_SECONDS, source_duration)
        hold, fade, cue = min(INTRO_SECONDS, stop), 0, 'fade'
        volume, end_volume, delay = 100, 50, None
    try:
        start = float(start or 0)
        stop = float(stop) if str(stop).strip() else math.floor(source_duration * 1000) / 1000
    except (TypeError, ValueError):
        raise ValueError('Start and stop must be seconds')
    if not all(math.isfinite(x) for x in (start, stop)) or not 0 <= start < stop <= source_duration + 0.001:
        raise ValueError(f'Choose a range between 0 and {source_duration:.3f} seconds with stop after start')
    frames = round((stop - start) * fps)
    if frames < 1:
        raise ValueError('Choose at least one video frame of audio')
    try:
        gain = float(volume) / 100
        end_gain = gain if end_volume is None else float(end_volume) / 100
    except (TypeError, ValueError):
        raise ValueError('Volume must be a percentage between 0 and 100')
    if not all(0 <= value <= 1 for value in (gain, end_gain)):
        raise ValueError('Volume must be a percentage between 0 and 100')
    try:
        hold, fade = float(hold), float(fade)
        delay = float(delay) if delay is not None else 0
    except (TypeError, ValueError):
        raise ValueError('Enter hold, fade and narration delay in seconds')
    length = stop - start
    if not (0 <= hold <= length + 1e-6 and 0 <= fade <= length - hold + 1e-6):
        raise ValueError('Hold and fade must fit inside the trimmed clip')
    cue = cue or ('end' if blocking else 'custom' if delay else 'together')
    if cue not in ('end', 'custom', 'together', 'fade'):
        raise ValueError('Choose when narration starts')
    delay = {'end': length, 'together': 0, 'fade': hold, 'custom': delay}[cue]
    if not 0 <= delay <= length + 1e-6:
        raise ValueError('Narration delay must fit inside the trimmed clip')
    if 'anchor_word' in sound.attrs:
        cue, delay = 'together', 0
    wait_frames = min(frames, round(delay * fps))
    # Only mutate the record after every field has been validated.
    for key in ('title', 'description', 'creator', 'source_url', 'license', 'license_url', 'download_kind', 'source_date'):
        sound.attrs.pop(key, None)
        if info.get(key):
            sound[key] = info[key]
    sound.attrs.update({'src': filename, 'volume': str(gain), 'source_duration': str(source_duration),
                        'start': str(start), 'stop': str(stop), 'blocking': '1' if cue == 'end' else '0',
                        'end_volume': str(end_gain), 'hold': str(hold), 'fade': str(fade),
                        'cue': cue, 'delay': str(delay),
                        'clip_duration': str(frames / fps), 'clip_frames': str(frames),
                        'duration': str(wait_frames / fps if wait_frames else 0),
                        'frames': str(wait_frames)})
    from .timeline import update_image_frames
    update_image_frames(chapter.get_xml())
    chapter.save_timing()
    invalidate_sound_outputs(chapter)


def invalidate_sound_outputs(chapter):
    import const
    from .media_invalidation import invalidate_chapter_video
    for filename in ('audio.wav', 'audio_cache.json'):
        (Path(const.LIBRARY_DIR) / chapter.chapterdir / filename).unlink(missing_ok=True)
    invalidate_chapter_video(chapter)


def volume_filter(sound):
    """Apply a sample-accurate, linear amplitude ramp in trimmed clip time."""
    gain = float(sound.get('volume', 1))
    end = float(sound.get('end_volume', gain))
    hold, fade = float(sound.get('hold', 0)), float(sound.get('fade', 0))
    if not (0 <= gain <= 1 and 0 <= end <= 1):
        raise ValueError('Sound volume must be between 0 and 1')
    if not all(math.isfinite(t) and t >= 0 for t in (hold, fade)):
        raise ValueError('Invalid sound fade timing')
    if gain == end:
        return f'volume={gain}'
    progress = f'clip((t-{hold})/{fade},0,1)' if fade else f'gte(t,{hold})'
    return f"aeval=exprs='val(ch)*({gain}+({end-gain})*{progress})':channel_layout=same"


def mix_sound_tracks(chapter, tracks, library_dir, sound_dir):
    """Overlay effects on a narration/silence bed, clipping parallel tails at chapter end."""
    from artifact_editor.phrases.phrases import assemble
    directory = Path(library_dir) / chapter.chapterdir
    directory.mkdir(parents=True, exist_ok=True)
    from .timeline import sound_timings
    soup = chapter.get_xml()
    timings = sound_timings(soup, chapter)
    sounds = []
    for tag in soup.find_all('sound'):
        if not tag.get('src'):
            raise ValueError(f"Sound effect {tag['index']} needs an audio file")
        sounds.append((tag, timings[str(tag['index'])]['start']))
    if not tracks:
        raise ValueError('Parallel sound effects need a timed phrase or silence to play over')
    with tempfile.TemporaryDirectory(dir=directory) as temp:
        bed = Path(temp) / 'bed.wav'
        assemble(tracks, str(bed))
        args = ['ffmpeg', '-v', 'error', '-y', '-i', str(bed)]
        filters, labels = [], ['[0:a]']
        for i, (sound, offset) in enumerate(sounds, 1):
            args += ['-i', str(sound_path(sound_dir, sound['src']))]
            duration = float(sound.get('clip_duration', float(sound['stop']) - float(sound['start'])))
            filters.append(f'[{i}:a]atrim=start={float(sound["start"])}:end={float(sound["stop"])},'
                           f'asetpts=PTS-STARTPTS,{volume_filter(sound)},apad,atrim=duration={duration},'
                           f'adelay={round(offset * 1000)}:all=1[s{i}]')
            labels.append(f'[s{i}]')
        filters.append(''.join(labels) + f'amix=inputs={len(labels)}:duration=first:normalize=0[out]')
        output = directory / 'sound_mix.wav'
        temporary = Path(temp) / 'mix.wav'
        args += ['-filter_complex', ';'.join(filters), '-map', '[out]', '-c:a', 'pcm_s16le', str(temporary)]
        subprocess.run(args, capture_output=True, timeout=300, check=True)
        temporary.replace(output)
    return [str(output)]


def sound_credits(chapter):
    """Credit each assigned recording once, in its first appearance order."""
    import const

    lines = {}
    for sound in chapter.get_xml().find_all('sound', src=True):
        filename = sound['src']
        if not filename or filename in lines:
            continue
        # Sound Factory may have been corrected since the recording was selected.
        # Keep the chapter's saved attribution if the catalog entry is unavailable.
        try:
            info = metadata(const.SOUND_DIR, filename)
        except (OSError, ValueError):
            info = {}

        def field(key):
            return ' '.join((info.get(key) or sound.get(key) or '').split())

        name = field('title') or filename
        if name == filename and sound.get('title'):
            name = sound['title']
        if field('creator'):
            name += ' by ' + field('creator')
        if field('source_date'):
            name += ' (' + field('source_date') + ')'
        license_info = ' '.join(filter(None, (field('license'), field('license_url'))))
        lines[filename] = ' — '.join(filter(None, (name, field('source_url'), license_info)))
    return '\n'.join(lines.values())


def move_sound(chapter, index, target_type, target_index, position, word_index=0):
    from .timeline import anchor_word, update_image_frames
    if target_type != 'phrase':
        raise ValueError('Drop the sound on a narration word.')
    soup = chapter.get_xml()
    sound = soup.find('sound', index=str(index))
    target = soup.find('phrase', index=str(target_index))
    if sound is None or target is None:
        raise ValueError('Timeline item no longer exists')
    ordinal = anchor_word(target, word_index)
    # An older mixer lead-in is independent of the new cue. Leave the wait
    # at its original location as ordinary, editable silence.
    remaining = float(sound.get('duration', 0))
    frames = int(sound.get('frames', 0))
    if remaining:
        next_index = max((int(t['index']) for t in soup.find_all('silence')), default=-1) + 1
        document = BeautifulSoup('', 'xml')
        while remaining > 0:
            duration = min(5, remaining)
            count = round(frames * duration / remaining)
            sound.insert_before(document.new_tag('silence', attrs={
                'index': str(next_index), 'duration': str(duration), 'frames': str(count)}))
            remaining -= duration
            frames -= count
            next_index += 1
    sound.attrs.update(anchor_word=str(ordinal), duration='0', frames='0', blocking='0',
                       cue='together', delay='0')
    sound.extract()
    target.insert_before(sound)
    update_image_frames(soup)
    chapter.save_timeline()
    invalidate_sound_outputs(chapter)


def missing_sounds(chapter, image=None):
    """Unresolved assets, optionally limited to the shot containing their timeline marker."""
    import const
    result = []
    current_image = None
    for tag in chapter.get_xml().find_all(['image', 'sound']):
        if tag.name == 'image':
            current_image = str(tag['index'])
            continue
        if image is not None and current_image != str(image['index']):
            # Leading sounds belong to the first image.
            first = chapter.get_xml().find('image')
            if current_image is not None or first is None or str(first['index']) != str(image['index']):
                continue
        try:
            sound_path(const.SOUND_DIR, tag.get('src', ''))
        except ValueError:
            result.append(tag)
    return result


def generate_missing_sounds(chapter, progress):
    """Resolve Six Shooter requests before computing animation lengths."""
    import const
    from sound_factory.stable_audio import parameters
    from worker_client import call_worker

    chapter.load_xml(force=True)
    for pending in missing_sounds(chapter):
        index = pending['index']
        prompt = pending.get('requested_description', '').strip()
        if not prompt:
            raise ValueError(f'Sound {index} needs a Requested sound description or a recording.')
        progress(f'Sound {index} · Generating with Stable Audio 3 Medium')
        args = parameters(prompt, INTRO_SECONDS + BACKGROUND_SECONDS)
        filename = call_worker('stable_audio_3', **args)
        # Generation can take minutes. Never apply a stale request to an edited row.
        chapter.load_xml(force=True)
        current = chapter.get_xml().find('sound', index=str(index))
        if current is None or str(current) != str(pending):
            raise ValueError(f'Sound {index} changed during generation. Your edits were kept. '
                             f'The generated recording is available in Sound Factory as {filename}.')
        if current in missing_sounds(chapter):
            configure_sound(chapter, current, const.SOUND_DIR, filename, 0, '', False, const.FPS)
