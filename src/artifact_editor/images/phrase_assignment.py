"""Assign adjacent phrases to image segments without moving any source text."""
from pathlib import Path
import filecmp
import shutil
import time


def _copy_segment_assets(chapter, image, new_parent, library_dir):
    old_parent = image.find_parent('paragraph')
    if old_parent is new_parent:
        return
    old_dir = Path(library_dir) / chapter.get_paragraph_dir(old_parent['index'])
    new_dir = Path(library_dir) / chapter.get_paragraph_dir(new_parent['index'])
    index = int(image['index'])
    stem = Path(image.get('src', '')).stem
    candidates = [path for path in old_dir.iterdir() if path.is_file() and (
        path.name.startswith(f'img_{index}_') or path.name.startswith(f'image_{index:06d}')
        or (stem and (path.stem == stem or path.name.startswith(stem + '_')))
    )] if old_dir.is_dir() else []
    for source in candidates:
        target = new_dir / source.name
        if target.exists() and not filecmp.cmp(source, target, shallow=False):
            raise ValueError('Image assets conflict in the destination paragraph.')
    new_dir.mkdir(parents=True, exist_ok=True)
    for source in candidates:
        target = new_dir / source.name
        if not target.exists():
            shutil.copy2(source, target)
    if image.get('src'):
        image['src'] = Path(image['src']).name


def assign_phrase(chapter, phrase_index, image_index, library_dir='.'):
    """Expand an adjacent segment's range by moving its shared image boundary.

    Moving the left boundary includes this phrase and all later phrases before
    the old cut. Moving the right boundary includes all phrases up to this one.
    A segment must retain a phrase so extension sources remain renderable.
    """
    from artifact_editor.chapter.timeline import update_image_frames

    soup = chapter.get_xml()
    phrase = soup.find('phrase', index=str(phrase_index))
    image = soup.find('image', index=str(image_index))
    if phrase is None or image is None:
        raise ValueError('Phrase or image no longer exists; reload the chapter.')
    owner = phrase.find_previous('image')
    if owner is image:
        return False
    if phrase.find_previous('scene') is not image.find_previous('scene'):
        raise ValueError('Phrases cannot be assigned across a scene boundary.')
    before = image.find_previous('image')
    after = image.find_next('image')
    if owner is not None and owner is before:
        # Move the destination's start earlier. Keep the source nonempty.
        earlier = phrase.find_previous(['phrase', 'image'])
        if earlier is None or earlier.name != 'phrase':
            raise ValueError('Leave at least one phrase in the preceding image segment.')
        boundary, position = image, 'before'
    elif owner is not None and owner is after:
        # Move the next segment's start later, including the dragged phrase.
        later = phrase.find_next(['phrase', 'image', 'scene'])
        if later is None or later.name != 'phrase':
            raise ValueError('Leave at least one phrase in the following image segment.')
        boundary, position = after, 'after'
    else:
        raise ValueError('Drop a phrase from an adjacent image segment; spoken order is preserved.')
    new_parent = phrase.find_parent('paragraph')
    if new_parent is None or boundary.find_parent('paragraph') is None:
        raise ValueError('Timeline items must belong to a paragraph.')
    _copy_segment_assets(chapter, boundary, new_parent, library_dir)
    boundary.extract()
    (phrase.insert_before if position == 'before' else phrase.insert_after)(boundary)
    stamp = str(time.time_ns())
    for segment in (owner, image):
        segment['animation_invalidated_ns'] = stamp
        segment.attrs.pop('animated_src', None)
    update_image_frames(soup)
    chapter.save_timeline()
    return True
