"""Who directs a chapter: the Book Director illustrates narration, the Video Director films a script.

Both are a ``Director``. This is the one place that picks which, from the choice kept in the chapter's settings.
"""
from .base import Director, RunBelongsElsewhere
from .book import BookDirector
from .video import VideoDirector

KINDS = {director.kind: director for director in (BookDirector, VideoDirector)}
SETTING = 'director'

__all__ = ['BookDirector', 'Director', 'KINDS', 'RunBelongsElsewhere', 'VideoDirector', 'choose', 'of', 'others', 'suggested']


def suggested(chapter):
    """The kind for a chapter nobody has chosen one for."""
    config = getattr(chapter, 'config', None) or {}
    return next((kind for kind, director in KINDS.items() if director.made_for(config)), BookDirector.kind)


def of(chapter):
    """The director of this chapter."""
    chosen = (getattr(chapter, 'config', None) or {}).get(SETTING)
    return KINDS[chosen if chosen in KINDS else suggested(chapter)](chapter)


def others(chapter):
    """The other directors that could take this chapter."""
    chosen, found = of(chapter).kind, []
    for kind, director in KINDS.items():
        try:
            if kind != chosen:
                director(chapter).check()
                found.append(director)
        except ValueError:
            pass  # A chapter that isn't from a script can't have the Video Director.
    return found


def choose(chapter, kind):
    """Keep another director for this chapter. A run that has started keeps the one it has."""
    from artifact_editor import config
    from artifact_editor.chapter import six_shooter

    if kind not in KINDS:
        raise ValueError('Choose the Book Director or the Video Director.')
    state = six_shooter.read(chapter)
    if state and state.get('status') != 'complete':
        raise ValueError('A run is unfinished, and it keeps the director it started with. Finish it first.')
    KINDS[kind](chapter).check()
    own = config.get_config(chapter.chapterdir)
    own[SETTING] = kind
    config.save_config(chapter.chapterdir, own)
    chapter.config[SETTING] = kind
    return of(chapter)
