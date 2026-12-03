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
    license_link = soup.find('a', href=re.compile(r'^https://creativecommons.org/(?:licenses|publicdomain)/'))
    creator = meta('og:audio:artist')
    title = meta('og:audio:title')
    description = soup.select_one('#soundDescriptionSection')
    if not license_link or not creator or not title:
        raise ValueError('Could not read Freesound creator, title, and license; nothing was imported')
    return {'title': title, 'creator': creator, 'source_url': url,
            'description': description.get_text('\n', strip=True) if description else meta('twitter:description'),
            'license': license_link.get_text(' ', strip=True), 'license_url': license_link['href'],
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


def add_sound(chapter, phrase_index, position='below'):
    soup = chapter.get_xml()
    target = soup.find('phrase', index=str(phrase_index))
    if target is None or position not in ('above', 'below'):
        raise ValueError('Invalid timeline insertion position or phrase')
    document = soup if isinstance(soup, BeautifulSoup) else BeautifulSoup('', 'xml')
    index = max((int(tag['index']) for tag in soup.find_all('sound')), default=-1) + 1
    sound = document.new_tag('sound', attrs={'index': str(index), 'blocking': '0',
                                           'start': '0', 'stop': '0', 'duration': '0', 'frames': '0'})
    (target.insert_before if position == 'above' else target.insert_after)(sound)
    chapter.save_timeline()
    return sound


def configure_sound(chapter, sound, directory, filename, start, stop, blocking, fps):
    path = sound_path(directory, filename)
    info = metadata(directory, filename)
    source_duration = audio_duration(path)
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
    # Only mutate the record after every field has been validated.
    for key in ('title', 'description', 'creator', 'source_url', 'license', 'license_url', 'download_kind'):
        sound.attrs.pop(key, None)
        if info.get(key):
            sound[key] = info[key]
    sound.attrs.update({'src': filename, 'source_duration': str(source_duration),
                        'start': str(start), 'stop': str(stop), 'blocking': '1' if blocking else '0',
                        'clip_duration': str(frames / fps),
                        'duration': str(frames / fps if blocking else 0),
                        'frames': str(frames if blocking else 0)})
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


def mix_sound_tracks(chapter, tracks, library_dir, sound_dir):
    """Overlay effects on a narration/silence bed, clipping parallel tails at chapter end."""
    from artifact_editor.phrases.phrases import assemble
    directory = Path(library_dir) / chapter.chapterdir
    directory.mkdir(parents=True, exist_ok=True)
    sounds = []
    cursor = 0.0
    for tag in chapter.get_xml().find_all(['phrase', 'silence', 'sound']):
        if tag.name == 'sound':
            if not tag.get('src'):
                raise ValueError(f"Sound effect {tag['index']} needs an audio file")
            sounds.append((tag, cursor))
        cursor += float(tag.get('duration', 0))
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
                           f'asetpts=PTS-STARTPTS,apad,atrim=duration={duration},'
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
    """Plain text credits for publication, including the trim modification."""
    credits = []
    for sound in chapter.get_xml().find_all('sound', src=True):
        if not sound.get('source_url'):
            continue
        credit = (f'{sound.get("title", sound["src"])} by {sound.get("creator", "")}: '
                  f'{sound["source_url"]} — {sound.get("license", "")} {sound.get("license_url", "")}. '
                  f'Excerpt {sound.get("start", "0")}–{sound.get("stop", "")} seconds; mixed with narration.')
        if credit not in credits:
            credits.append(credit)
    return '\n'.join(credits)


def move_sound(chapter, index, target_type, target_index, position):
    if target_type not in ('phrase', 'image', 'scene', 'silence', 'sound') or position not in ('before', 'after'):
        raise ValueError('Invalid timeline destination')
    soup = chapter.get_xml()
    sound = soup.find('sound', index=str(index))
    target = soup.find(target_type, index=str(target_index))
    if sound is None or target is None:
        raise ValueError('Timeline item no longer exists')
    if sound is target:
        return
    sound.extract()
    (target.insert_before if position == 'before' else target.insert_after)(sound)
    from .timeline import update_image_frames
    update_image_frames(soup)
    chapter.save_timeline()
    invalidate_sound_outputs(chapter)
