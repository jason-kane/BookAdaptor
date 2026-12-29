"""The script page's editor, for the Script tab of the chapter that was made from that script."""
import logging

from . import books, catalog, jobs, render, store

log = logging.getLogger(__name__)
LANGUAGE = 'english'  # The only language a script is put in a book in.


class Unavailable(Exception):
    """Why this chapter's script can't be edited here, in words for the page."""


def has_script(chapter):
    config = chapter.config
    return bool(config.get('story_script') and config.get('story_id')) and chapter.language == LANGUAGE


def _episode(chapter, shape):
    """The episode the chapter's own scenes were written for, which a moved chapter's number no longer is."""
    keys = {scene['script_scene'] for scene in chapter.get_xml().find_all('scene', script_scene=True)}
    numbers = {shape.passage[key].beat.chapter for key in keys if key in shape.passage}
    if len(numbers) != 1:
        raise Unavailable('This chapter’s scenes no longer match one script in StoryBuilder.')
    return numbers.pop()


def script_view(chapter):
    """What ``_script_view.html`` and ``_script_dialog.html`` need, or None for a chapter without a script."""
    if not has_script(chapter):
        return None
    try:
        client = jobs.redis_connection()
        try:
            ai = jobs.ai_help(client)
        finally:
            client.close()
        with store.reading(chapter.config['story_id']) as story:
            shape = catalog.of(story)
            number = _episode(chapter, shape)
            link = books.find_book(story.id, story.book_author, story.book_title)
            # Saving updates the book the story is linked to, at the script's own number. Never let that be another chapter.
            if (link.state, link.author, link.title, number) != ('linked', chapter.author.name, chapter.title, int(chapter.number)):
                raise Unavailable(f'StoryBuilder keeps this script as {shape.word.lower()} {number} of “{link.title}”, '
                                  'which isn’t this chapter, so it can’t be edited here.')
            return {'number': number, 'live': shape.live, 'story_id': story.id, 'base': f'{render.ROOT}/{story.id}',
                    'scenes': [f'story-script-{passage.key}' for passage in shape.in_part(number)],
                    'parts': {name: html for name, (_, html) in render.script_fragments(story, ai, number).items()}}
    except store.NotFound:
        raise Unavailable('The story this script came from is no longer in StoryBuilder.') from None
