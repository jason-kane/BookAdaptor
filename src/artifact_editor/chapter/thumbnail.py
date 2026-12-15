"""Read the exact image source recorded when a video frame was composed."""
import json
from pathlib import Path

from PIL import Image


def original_frame(chapter, frame):
    from artifact_editor.library.storage import location_roots
    import const

    directory = Path(const.LIBRARY_DIR) / chapter.chapterdir
    record = directory / 'frames' / chapter.get_aspect() / f'frame_{frame:06d}.json'
    metadata = json.loads(record.read_text())
    source = Path(metadata['image_path']).resolve()
    roots = [(root / chapter.author.name / chapter.title).resolve()
             for root in location_roots().values()]
    if not any(source.is_relative_to(root) for root in roots):
        raise ValueError('Frame image is outside this book.')
    with Image.open(source) as image:
        if metadata.get('source_motion'):
            from artifact_editor.images.source_motion import render_frame
            first, last = metadata['first_frame_index'], metadata['max_frame_index']
            return render_frame(image, metadata['source_motion'],
                                (frame - first) / max(1, last - first),
                                tuple(metadata['source_motion_target']))
        return image.convert('RGB')
