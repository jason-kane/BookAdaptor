"""Persistent input records for rendered video frames."""
import json
import os
import tempfile


def metadata_filename(frame_filename):
    return os.path.splitext(frame_filename)[0] + ".json"


def presentation(frames):
    """What a finished render looks like, as ``artifact_editor.presentation.style`` would name it.

    Renders from before captions existed say nothing about them, and have pages.
    """
    try:
        with open(os.path.join(frames, 'frame_000000.json')) as source:
            saved = json.load(source)
    except (OSError, ValueError):
        return 'pages'
    if saved.get('text_source') == 'full-frame-v1':
        return 'full_frame'
    return 'captions' if 'caption' in saved else 'pages'


def saved_caption(frame_filename):
    try:
        with open(metadata_filename(frame_filename)) as source:
            return json.load(source).get('caption')
    except (OSError, ValueError):
        return None


def frame_is_current(frame_filename, inputs):
    if not os.path.isfile(frame_filename):
        return False
    try:
        with open(metadata_filename(frame_filename)) as source:
            return json.load(source) == inputs
    except (OSError, ValueError):
        return False


def invalidate_frame_metadata(frame_filename):
    try:
        os.unlink(metadata_filename(frame_filename))
    except FileNotFoundError:
        pass


def save_frame_metadata(frame_filename, inputs):
    """Publish metadata atomically, only after the frame was saved successfully."""
    filename = metadata_filename(frame_filename)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", dir=os.path.dirname(filename), suffix=".json.tmp", delete=False
        ) as target:
            temporary = target.name
            json.dump(inputs, target, indent=2)
            target.write("\n")
        os.replace(temporary, filename)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)
