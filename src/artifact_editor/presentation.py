"""What a chapter's finished frames look like: pages of text beside the pictures, or pictures that fill the frame.

``video_mode`` in the book's settings is ``on``, ``off`` or, until somebody chooses, ``auto``: chapters made from a film
script get Video mode and prose keeps its pages. Video mode has the book's aspect ratio and no text page. Its captions are
``video_captions``. ``action_captions`` is the older setting, for full-frame pictures with captions over prose.
"""
import math

MODES = {'auto': 'Automatic', 'on': 'Video mode', 'off': 'Read-along pages'}
BOOK_SETTINGS = ('video_mode', 'video_captions')  # A chapter's saved copy never overrides these.


def _config(chapter):
    return getattr(chapter, 'config', None) or {}


def selected(item):
    """The saved choice of a book or chapter, or ``auto``."""
    chosen = _config(item).get('video_mode')
    return chosen if chosen in MODES else 'auto'


def is_video(chapter):
    chosen = selected(chapter)
    return chosen == 'on' or (chosen == 'auto' and _config(chapter).get('story_script') is True)


def fills_frame(chapter):
    """Whether pictures take the whole frame, so that no text page is needed."""
    return is_video(chapter) or _config(chapter).get('action_captions') is True


def text_name(chapter):
    """What the chapter page calls the column that holds its words."""
    return 'Script' if is_video(chapter) else 'Text'


def has_captions(chapter):
    return _config(chapter).get('video_captions' if is_video(chapter) else 'action_captions') is True


def style(chapter):
    """What a render made now would look like. ``frames.frame_cache.presentation`` says what an earlier one does."""
    return 'captions' if has_captions(chapter) else 'full_frame' if fills_frame(chapter) else 'pages'


# Sizes

def picture_size(chapter):
    """The size stills and clips are saved at: the whole frame in Video mode, and the square beside a page otherwise."""
    import const
    if is_video(chapter):
        return tuple(const.GEOMETRY[chapter.get_aspect()]['SIZE'])
    return const.IMG_TARGET_WIDTH, const.IMG_TARGET_HEIGHT


def drawing_size(size):
    """What an image model draws at for this shape: as many pixels as its usual 1024 by 1024, scaled up afterwards."""
    width, height = size
    long_way = math.sqrt(width / height)
    return round(1024 * long_way / 16) * 16, round(1024 / long_way / 16) * 16
