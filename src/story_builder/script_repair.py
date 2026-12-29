"""Put an episode that is already in the book right, without recording it again.

Earlier converters left things out: which picture a pause was written for, that a script's speakers are settled,
which lines nobody in the picture is saying, the names the script uses, and which pictures are shots of the script.
This adds them to the timeline that is there, and gives every shot back what the script says it shows. Pictures that
were added between the shots are placed again as other angles on them, and movement is written again from the script.
Lines keep their recordings unless another voice read them, and a long line that is already one phrase stays one.
"""
from dataclasses import dataclass
from difflib import SequenceMatcher
from glob import escape
import json
from pathlib import Path
import time

from bs4 import BeautifulSoup

from . import books, script_import


@dataclass
class Repair:
    timeline: BeautifulSoup
    voices: list  # (phrase, speaker now, speaker in the script, wording, file of its recording or None)
    chosen: int  # Speakers someone picked by hand in the book. They stay.
    kept: int  # Recordings that stay.
    pauses: int  # Pauses that move to the picture they were written for.
    shots: int  # Pictures that show what the script says again.
    added: int  # Pictures between the shots, placed again as other angles on them.
    movements: int  # Movement directions that are written again.
    redrawn: int  # Pictures already made that no longer fit.
    clips: int  # Animations that no longer fit.
    whole: int  # Recorded lines longer than a new conversion would leave them.

    @property
    def nothing(self):
        return not (self.voices or self.pauses or self.shots or self.added or self.movements or self.redrawn or self.clips)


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


# What the app worked out for a picture from the words around it. The script says it now.
_GUESSED = ('focus_character', 'meta_prompt', 'prompt', 'styled_prompt', 'animation_prompt', 'script_correction', 'script_gag', 'setting')
_OF_PEOPLE = ('_action', '_pose', '_description', '_location', '_motivation')


def _by_hand(image):
    """Somebody put this picture here, or chose what it shows."""
    return bool(image.get('source_image')) or '"origin": "manual"' in json.dumps(dict(image.attrs)).replace('\\', '')


def _shots(tree, wanted):
    """Give the script's shots back what the script says about them. Returns them by number."""
    found = {}
    for shot in wanted.find_all('image'):
        image = tree.find('image', index=shot['index'])
        # The converter numbers its pictures first, so a number it used is that shot. Someone may have deleted one.
        if (image is None or image.get('source_image')
                or image.find_previous('scene')['script_scene'] != shot.find_previous('scene')['script_scene']):
            continue
        found[image['index']] = image
        for name in [name for name in image.attrs if name in _GUESSED or name.endswith(_OF_PEOPLE)]:
            del image[name]
        image.attrs.update({name: value for name, value in shot.attrs.items() if name != 'index'})
    return found


def _angles(tree, shots, before):
    """Take out the pictures added between the shots and place them again. Returns how many there are now."""
    from artifact_editor.directors.video import pictures

    out = [image for image in tree.find_all('image') if image['index'] not in shots and not _by_hand(image)]
    first = max((int(image['index']) + 1 for image in tree.find_all('image')), default=0)
    for image in out:
        image.decompose()
    there = {image['index'] for image in tree.find_all('image')}
    for image in tree.find_all('image', sequence_parent=True):  # An extension of a picture that is gone.
        if image['sequence_parent'] not in there:
            image.decompose()
    if not before:  # No picture has been placed between the shots yet. Score does that once there is sound to fit.
        return 0
    unread = [phrase for phrase in tree.find_all('phrase') if not phrase.get('duration')]
    for phrase in unread:  # Near enough to place by, until it is recorded again.
        phrase['duration'] = str(len(phrase.get_text().split()) / 2.5)
    added = pictures.place(tree, first=first)
    for phrase in unread:
        del phrase['duration']
    return len(added)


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

    wanted = script_import.timeline(state.passages, speakers, const.FPS)
    _pauses(tree, wanted, pairs, state.passages)
    for scene in tree.find_all('scene', script_scene=True):
        scene.attrs.pop('script_names', None)
        if names:
            scene['script_names'] = json.dumps(names, ensure_ascii=False)
    sounds = {row['see'] for _, _, draft in state.passages for row in draft.script['elements'] if row['kind'] == 'sound'}
    for sound in tree.find_all('sound'):
        if sound.get('requested_description') in sounds:
            sound['script_sound'] = '1'

    def shows(image):
        return {name: value for name, value in image.attrs.items() if name in ('description', 'camera', 'scene_characters')
                or name.endswith(('_action', '_pose', '_description'))}
    old = {image['index']: (shows(image), dict(image.attrs)) for image in tree.find_all('image')}
    shots = _shots(tree, wanted)
    between = sum(image['index'] not in shots and not _by_hand(image) for image in tree.find_all('image'))
    movements = sum(bool(attrs.get('animation_prompt')) for _, attrs in old.values())
    gone = [attrs for index, (_, attrs) in old.items() if index not in shots]
    added = _angles(tree, shots, between)

    after, changed, clips, redrawn = image_timings(tree), 0, 0, 0
    kept_pictures = {image['index'] for image in tree.find_all('image')}
    redrawn += sum(bool(attrs.get('src')) for attrs in gone if attrs['index'] not in kept_pictures)
    clips += sum(bool(attrs.get('animated_src')) for attrs in gone if attrs['index'] not in kept_pictures)
    for image in tree.find_all('image'):
        index = image['index']
        if index not in old:
            continue
        different = shows(image) != old[index][0]
        changed += different
        moved = index in heard or any(before.get(index, {}).get(key) != after.get(index, {}).get(key)
                                      for key in ('start', 'frames'))
        if index not in shots:  # Placed by hand. Its picture is that person's, but its movement still has to fit.
            for field in ('prompt', 'styled_prompt'):
                if image.get(field) and plain(image, image[field]) != image[field]:
                    del image[field]
            image.attrs.pop('animation_prompt', None)
        elif different and image.get('src'):
            redrawn += 1
            for field in ('src', 'image_generation_id'):
                image.attrs.pop(field, None)
        if (moved or different or index in shots and old[index][1].get('animation_prompt')) and image.get('animated_src'):
            clips += 1
            del image['animated_src']
        if 'src' not in image.attrs and old[index][1].get('src') or 'animated_src' not in image.attrs and old[index][1].get('animated_src'):
            image['animation_invalidated_ns'] = str(time.time_ns())
    update_image_frames(tree)
    now = _owners(tree)
    return Repair(tree, voices, chosen, kept, sum(owners[index] != now[index] for index in owners), changed, added, movements,
                  redrawn, clips, whole)


def apply(chapter, repair):
    """Save the repaired timeline. Its words, phrase numbers, and other recordings are as they were."""
    import const
    from artifact_editor import config
    from artifact_editor.chapter.director_reset import clear_changes
    from artifact_editor.chapter.media_invalidation import _invalidate_steps, invalidate_chapter_video
    from artifact_editor.chapter.sound_effects import invalidate_sound_outputs

    clear_changes(chapter, 'The timeline was put right from its script.')  # First: it refuses if Director is busy.
    chapter.replace_content(repair.timeline)
    for name in ('plot-outline.json', 'video-director.json'):
        (Path(const.LIBRARY_DIR) / chapter.chapterdir / chapter.language / name).unlink(missing_ok=True)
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
        _invalidate_steps(chapter, {
            'chapter_place_image_slots', 'chapter_missing_metadata', 'chapter_missing_images', 'chapter_missing_animations'})
    return books.chapter_text(chapter)
