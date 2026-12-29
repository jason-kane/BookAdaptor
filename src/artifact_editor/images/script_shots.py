"""What a shot keeps from the film script it was written for.

StoryBuilder marks the scenes and phrases it converts from a script. Every
function here returns its input unchanged, or nothing, for any other book.
"""
import json
import re

OFF_SCREEN = {'voice_over', 'off_screen'}  # Heard, but nobody in the picture is saying it.


def _names(image):
    """The names a scene's script uses in place of longer ones from the character list."""
    scene = image.find_previous('scene') if hasattr(image, 'find_previous') else None
    try:
        names = json.loads(scene.get('script_names') or '{}') if scene is not None else {}
    except ValueError:
        return {}
    return names if isinstance(names, dict) else {}


def called(image, name):
    """What the script calls this character, or ``name``."""
    return _names(image).get(name, name)


def plain(image, text):
    """Use the script's names throughout a finished prompt."""
    names = _names(image)
    if not names or not text:
        return text
    longest = '|'.join(re.escape(name) for name in sorted(names, key=len, reverse=True))
    return re.sub(rf'(?<!\w)(?:{longest})(?!\w)', lambda match: names[match[0]], text)


def is_off_screen(phrase):
    return phrase.get('script_mode') in OFF_SCREEN


def voice_note(image):
    """Say which lines of this shot are heard without anyone in it speaking them."""
    lines = []
    for tag in image.find_all_next(['phrase', 'image']):
        if tag.name == 'image':
            break
        if is_off_screen(tag):
            lines.append({'speaker': called(image, str(tag.get('speaker', 'Narrator'))),
                          'heard_as': tag['script_mode'].replace('_', ' '), 'text': tag.get_text(' ', strip=True)})
    if not lines:
        return ''
    return ('\n\nVOICE-OVER AND OFF-SCREEN LINES in this shot (source text): ' + json.dumps(lines, ensure_ascii=False)
            + '\nThese are heard, not spoken in the picture, even when the speaker is visible: a voice-over is that '
              'person’s thoughts or narration. Keep every visible person’s lips naturally closed while they play.')
