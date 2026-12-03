"""Reusable frame snapshots from nearby, earlier timeline images."""
from hashlib import sha256
from pathlib import Path
import subprocess
import time
import uuid


def preceding_images(chapter, image, limit=4):
    images = []
    for candidate in chapter.get_xml().find_all('image'):
        if str(candidate['index']) == str(image['index']):
            return list(reversed(images[-limit:]))
        images.append(candidate)
    return []


def frame_asset(chapter, source):
    import const
    from artifact_editor.images.animation_source import animation_filename

    directory = Path(const.LIBRARY_DIR) / chapter.get_paragraph_dir(source.find_parent('paragraph')['index'])
    video = animation_filename(source, directory)
    if video:
        return directory / video, True
    filename = chapter.get_image_filename(source)
    if filename and Path(filename).is_file():
        return Path(filename), False
    raise ValueError('This image has no available frames.')


def recent_frame_choices(chapter, image):
    choices = []
    for source in preceding_images(chapter, image):
        try:
            asset, animated = frame_asset(chapter, source)
            version = f'{asset.stat().st_mtime_ns}-{asset.stat().st_size}-{source.get("frames", "")}'
        except (ValueError, OSError):
            continue
        for mode in (('first', 'last') if animated else ('first',)):
            choices.append(dict(index=str(source['index']), mode=mode, version=version,
                                label='First frame' if mode == 'first' else 'Last frame'))
    return choices


def recent_frame(chapter, image, source_index, mode):
    if mode not in ('first', 'last'):
        raise ValueError('Choose the first or last frame.')
    source = next((candidate for candidate in preceding_images(chapter, image)
                   if str(candidate['index']) == str(source_index)), None)
    if source is None:
        raise ValueError('Choose a frame from one of the four preceding images.')
    asset, animated = frame_asset(chapter, source)
    if not animated:
        if mode == 'last':
            raise ValueError('This image has no animation for a last frame.')
        return asset

    import const
    from artifact_editor.images.extensions import displayed_frames
    from artifact_editor.images.animation_source import animation_frame_count

    frame = 0
    if mode == 'last':
        displayed = displayed_frames(chapter, source)
        available = animation_frame_count(source, asset.parent, const.FPS)
        count = min(displayed, available) if available is not None else displayed
        if count <= 0:
            raise ValueError('This animation has no displayed frames.')
        frame = count - 1
    stat = asset.stat()
    fingerprint = sha256(f'{asset}:{stat.st_mtime_ns}:{stat.st_size}:{const.FPS}:{frame}'.encode()).hexdigest()[:24]
    directory = asset.parent / 'animation'
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f'chooser-{fingerprint}.png'
    if not target.is_file():
        temporary = directory / f'.chooser-{uuid.uuid4().hex}.png'
        try:
            subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-i', str(asset),
                            '-vf', f'fps={const.FPS},select=eq(n\\,{frame})',
                            '-frames:v', '1', '-y', str(temporary)],
                           check=True, capture_output=True, timeout=60)
            if not temporary.is_file():
                raise ValueError('The selected animation frame is unavailable.')
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
    return target


def select_recent_frame(chapter, image, source_index, mode):
    import const
    import shutil
    from PIL import Image

    source = recent_frame(chapter, image, source_index, mode)
    directory = Path(const.LIBRARY_DIR) / chapter.get_paragraph_dir(image.find_parent('paragraph')['index'])
    target = directory / f'img_{image["index"]}_frame_{uuid.uuid4().hex}.png'
    if source.suffix.lower() == '.png':
        shutil.copyfile(source, target)
    else:
        with Image.open(source) as still:
            still.save(target, format='PNG')
    image['src'] = target.name
    image['image_generation_id'] = uuid.uuid4().hex
    image['animation_invalidated_ns'] = str(time.time_ns())
    image.attrs.pop('animated_src', None)
    chapter.save_image(image)
    return target
