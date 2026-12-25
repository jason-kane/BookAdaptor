"""Put an episode that is already in the book right, without recording it again.

The first converter left four things out: which picture a pause was written for, that a script's speakers are
settled, which lines nobody in the picture is saying, and the names the script uses. This adds them to the
timeline that is there. Lines keep their recordings unless another voice read them, and a long line that is
already one phrase stays one.
"""
from dataclasses import dataclass
from difflib import SequenceMatcher
from glob import escape
import json
from pathlib import Path

from bs4 import BeautifulSoup

from . import books, script_import


@dataclass
class Repair:
    timeline: BeautifulSoup
    voices: list  # (phrase, speaker now, speaker in the script, wording, file of its recording or None)
    chosen: int  # Speakers someone picked by hand in the book. They stay.
    kept: int  # Recordings that stay.
    pauses: int  # Pauses that move to the picture they were written for.
    prompts: int  # Pictures whose prompts are written again.
    clips: int  # Animations that no longer fit.
    whole: int  # Recorded lines longer than a new conversion would leave them.

    @property
    def nothing(self):
        return not (self.voices or self.pauses or self.prompts or self.clips)


def _lines(phrases, passages):
    """Pair every phrase with its line of the script, or None if the wording doesn't match."""
    rows = [row for _, _, draft in passages for row in draft.script['elements'] if row['kind'] == 'line']
    waiting, pairs = iter(phrases), []
    for number, row in enumerate(rows):
        words = row['text'].split()
        while words:
            phrase = next(waiting, None)
            said = phrase.get_text().split() if phrase is not None else []
            if not said or words[:len(said)] != said:
                return None
            pairs.append((phrase, number, row))
            words = words[len(said):]
    return pairs if next(waiting, None) is None else None


def _order(tree, line_of):
    """The lines and pauses of a timeline in order, a token to each."""
    tokens, tags, last = [], [], None
    for tag in tree.find_all(['phrase', 'silence']):
        if tag.name == 'phrase':
            if (number := line_of.get(tag['index'])) == last:
                continue
            last = number
            tokens.append(('line', number))
        else:
            tokens.append(('pause', round(float(tag.get('duration', 0)), 1)))
        tags.append(tag)
    return tokens, tags


def _pauses(tree, wanted, pairs, passages):
    """Mark the pauses that came from the script. One added by hand in the book isn't in it."""
    there, tags = _order(tree, {phrase['index']: number for phrase, number, _ in pairs})
    planned = _lines(wanted.find_all('phrase'), passages)
    script, _ = _order(wanted, {phrase['index']: number for phrase, number, _ in planned})
    for start, _, size in SequenceMatcher(None, there, script, autojunk=False).get_matching_blocks():
        for tag in tags[start:start + size]:
            if tag.name == 'silence':
                tag['script_pause'] = '1'


def _owners(tree):
    from artifact_editor.chapter.timeline import image_stream
    owners, image = {}, None
    for tag in image_stream(tree):
        if tag.name == 'image':
            image = tag['index']
        elif tag.name == 'silence':
            owners[tag['index']] = image
    return owners


def plan(chapter, state, published_hash):
    """Work out the repair without saving anything, or return None if the book no longer matches the script."""
    from artifact_editor.chapter.phrase_boundaries import invalidate_phrase
    from artifact_editor.chapter.timeline import image_timings, update_image_frames
    from artifact_editor.images.script_shots import is_off_screen, plain
    from artifact_editor.phrases.phrases import get_wavfile_filename
    import const

    if (not chapter.config.get('story_script') or state.in_book != 'same'
            or books.text_hash(books.chapter_text(chapter)) != published_hash):
        return None
    tree = BeautifulSoup(str(chapter.get_xml()), 'xml')
    pairs = _lines(tree.find_all('phrase'), state.passages)
    if not pairs:
        return None
    speakers, shown = script_import.cast(chapter, state.passages, create=False)
    names = script_import.short_names(state.passages, speakers, shown)
    owners, before = _owners(tree), image_timings(tree)

    voices, chosen, kept, heard, whole = [], 0, 0, set(), 0
    for phrase, _, row in pairs:
        said, image = script_import.said(row, speakers), phrase.find_previous('image')
        if phrase.get('speaker') != said['speaker'] and phrase.get('speaker_source') == 'manual':
            chosen += 1
            said['speaker'] = phrase['speaker']
        if is_off_screen(said) and image is not None:
            heard.add(image['index'])
        if phrase.get('speaker') == said['speaker']:
            kept += bool(phrase.get('src'))
            whole += bool(phrase.get('src')) and len(script_import.phrases_of(phrase.get_text())) > 1
        else:
            recording = get_wavfile_filename(phrase, chapter) if phrase.get('src') else None
            voices.append((phrase['index'], phrase.get('speaker', 'Narrator'), said['speaker'], phrase.get_text(), recording))
            invalidate_phrase(phrase)
            if image is not None:
                heard.add(image['index'])
        phrase.attrs.update(said)
        for name in ('speaker_turn', 'speaker_evidence'):
            phrase.attrs.pop(name, None)

    _pauses(tree, script_import.timeline(state.passages, speakers, const.FPS), pairs, state.passages)
    for scene in tree.find_all('scene', script_scene=True):
        scene.attrs.pop('script_names', None)
        if names:
            scene['script_names'] = json.dumps(names, ensure_ascii=False)
    sounds = {row['see'] for _, _, draft in state.passages for row in draft.script['elements'] if row['kind'] == 'sound'}
    for sound in tree.find_all('sound'):
        if sound.get('requested_description') in sounds:
            sound['script_sound'] = '1'

    after, prompts, clips = image_timings(tree), 0, 0
    for image in tree.find_all('image'):
        index = image['index']
        moved = index in heard or any(before.get(index, {}).get(key) != after.get(index, {}).get(key)
                                      for key in ('start', 'frames'))
        named = [field for field in ('prompt', 'styled_prompt', 'animation_prompt')
                 if image.get(field) and plain(image, image[field]) != image[field]]
        stale = {*named, *(['animation_prompt'] if moved and image.get('animation_prompt') else [])}
        prompts += bool(stale)
        for field in stale:
            del image[field]
        if moved and image.get('animated_src'):
            clips += 1
            del image['animated_src']
    update_image_frames(tree)
    now = _owners(tree)
    return Repair(tree, voices, chosen, kept, sum(owners[index] != now[index] for index in owners), prompts, clips, whole)


def apply(chapter, repair):
    """Save the repaired timeline. Its words, phrase numbers, pictures, and other recordings are as they were."""
    from artifact_editor import config
    from artifact_editor.chapter.media_invalidation import _invalidate_steps, invalidate_chapter_video
    from artifact_editor.chapter.sound_effects import invalidate_sound_outputs

    chapter.replace_content(repair.timeline)
    for *_, recording in repair.voices:
        if recording:  # A new recording would get the same file name, so the old one would be taken for it.
            path = Path(recording)
            for file in path.parent.glob(f'{escape(path.stem)}.*'):
                file.unlink()
    own = config.get_config(chapter.chapterdir)
    own['story_script_layout'] = script_import.LAYOUT
    config.save_config(chapter.chapterdir, own)
    chapter.config['story_script_layout'] = script_import.LAYOUT
    if repair.voices:
        invalidate_sound_outputs(chapter)
        _invalidate_steps(chapter, {'chapter_missing_audio'})
    if not repair.nothing:
        invalidate_chapter_video(chapter)
        _invalidate_steps(chapter, {'chapter_missing_metadata', 'chapter_missing_animations'})
    return books.chapter_text(chapter)
