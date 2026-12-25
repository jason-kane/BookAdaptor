"""Relocate image slots while preserving their paragraph-local assets."""

from pathlib import Path
import shutil
import filecmp
from decimal import Decimal, InvalidOperation
from bs4 import BeautifulSoup

MAX_ANIMATION_DURATION_SECONDS = Decimal("8")


def ensure_opening_image(soup):
    """Give front matter and leading silence a visual before any audio starts."""
    first = soup.find(['image', 'illustration', 'phrase', 'silence'])
    if first is None or first.name in ('image', 'illustration'):
        return None
    document = soup if isinstance(soup, BeautifulSoup) else BeautifulSoup('', 'xml')
    index = max((int(image['index']) for image in soup.find_all('image')), default=-1) + 1
    image = document.new_tag('image', attrs={'index': str(index)})
    first.insert_before(image)
    return image


def validate_opening_image(entries):
    media = [tag for tag in entries if tag.name in ('image', 'phrase', 'silence')]
    if media and media[0].name != 'image':
        raise ValueError('The timeline must start with an image. Add another opening image before removing or moving this one.')


def delete_timeline_item(chapter, item_type, item_index):
    """Remove a timeline entry while preserving other entries' asset indices."""
    if item_type not in ("phrase", "image", "silence", "scene", "sound"):
        raise ValueError("Invalid timeline item")
    soup = chapter.get_xml()
    item = soup.find(item_type, index=str(item_index))
    if item is None:
        raise ValueError("Timeline item no longer exists; reload the chapter")
    if item_type == 'phrase' and item.get_text(strip=True):
        raise ValueError('Merge phrases to remove a boundary. Edit chapter wording in Text.')
    if item_type == 'image':
        validate_opening_image([tag for tag in soup.find_all(['image', 'phrase', 'silence']) if tag is not item])
        following = item.find_next('image')
        children = soup.find_all('image', sequence_parent=str(item['index']))
        if children or (following is not None and following.has_attr('sequence_parent')):
            raise ValueError('Remove the following extensions before deleting their source image.')
    item.decompose()
    update_image_frames(soup)
    chapter.save_timeline()
    if item_type == "sound":
        from .sound_effects import invalidate_sound_outputs
        invalidate_sound_outputs(chapter)


def recent_image_candidates(paths, current_path=None, limit=18):
    """Keep the latest slot images and the current selection if it is older."""
    candidates = {Path(path) for path in paths if Path(path).is_file()}
    current = Path(current_path) if current_path else None
    if current is not None and current.is_file():
        candidates.add(current)
    recent = sorted(candidates, key=lambda path: (path.stat().st_mtime_ns, path.name), reverse=True)[:limit]
    if current in candidates and current not in recent:
        recent = recent[:max(0, limit - 1)] + [current]
    return [{"filename": path.name, "selected": path == current} for path in recent]


def image_stream(soup):
    """Cut at speech starts, keeping intervening pauses with the previous shot.

    The opening image covers any lead-in. Illustration-only shots (including a
    silent final shot) retain their own pauses even when there is no speech.
    A pause from a film script (``script_pause``) was written for the shot it
    follows, so it cuts to that shot instead of holding the one before.
    """
    pending = []
    seen_image = False
    for item in soup.find_all(["phrase", "silence", "image", "sound"]):
        if item.name == "image":
            yield from pending
            pending = []
            if seen_image:
                pending.append(item)
            else:
                yield item
                seen_image = True
        elif pending and item.name == "phrase":
            yield from pending[1:]
            yield pending[0]
            pending = []
            yield item
        elif pending and item.get("script_pause"):
            yield from pending
            pending = []
            yield item
        elif pending:
            pending.append(item)
        else:
            yield item
    yield from pending


def anchor_word(phrase, word_index):
    """Use a chapter word ordinal so splitting or renumbering phrases keeps the cue."""
    words = phrase.get_text().split()
    if phrase.get('type') == 'dinkus' or not 0 <= word_index < len(words):
        raise ValueError('Select a word in a narration phrase.')
    return word_index + sum(len(p.get_text().split()) for p in phrase.find_all_previous('phrase')
                            if p.get('type') != 'dinkus')


def sound_timings(soup, chapter=None):
    """Resolve sound cues against the same clock for drawing, preview and mixing."""
    phrases, sounds = [], []
    seconds, frame, ordinal = Decimal(0), 0, 0
    for tag in soup.find_all(['phrase', 'silence', 'sound']):
        if tag.name == 'sound':
            sounds.append((tag, seconds, frame, ordinal))
        elif tag.name == 'phrase' and tag.get('type') != 'dinkus':
            words = tag.get_text().split()
            if words:
                phrases.append((ordinal, tag, words, seconds, frame))
                ordinal += len(words)
        # Only old, unanchored mixer records can carry a narration pause.
        seconds += Decimal(str(tag.get('duration', 0)))
        frame += int(tag.get('frames', 0))

    timings = {}
    for sound, cursor, first_frame, following in sounds:
        start, frame_start = cursor, first_frame
        wait = Decimal(str(sound.get('duration', 0)))
        length = Decimal(str(sound.get('clip_duration') or
                             (Decimal(sound.get('stop', '0')) - Decimal(sound.get('start', '0'))) or wait))
        data = dict(pause_start=cursor, pause_duration=wait)
        if phrases:
            index = min(int(sound.get('anchor_word', following)), ordinal - 1)
            base, phrase, words, begin, first = next(row for row in reversed(phrases) if row[0] <= index)
            word = index - base
            duration = Decimal(str(phrase.get('duration', 0)))
            offset = Decimal(0)
            estimated = False
            if word and duration:
                measured = recorded_word_offset(chapter, phrase, word) if chapter else None
                if measured is not None and 0 <= measured < duration:
                    offset = Decimal(str(measured))
                else:
                    offset = duration * word / len(words)
                    estimated = True
            # Legacy narration delays are lead-ins to the following word.
            if 'anchor_word' in sound.attrs or (not wait and following < ordinal):
                start = begin + offset
                frame_start = first + (round(int(phrase.get('frames', 0)) * offset / duration) if duration else 0)
            data.update(anchor_phrase=phrase.get('index'), anchor_word=word, word=words[word],
                        estimated=estimated, lead=max(Decimal(0), begin - start))
        length = max(Decimal(0), min(length, seconds - start))
        fps = Decimal(frame) / seconds if seconds else 0
        frames = int(sound.get('clip_frames', round(length * fps)))
        if start + length == seconds:
            frames = max(0, frame - frame_start) if length else 0
        timings[str(sound['index'])] = dict(data, start=start, duration=length, end=start + length,
            frame_start=frame_start, frames=frames, frame_end=frame_start + frames - 1 if frames else None)
    return timings


def recorded_word_offset(chapter, phrase, word):
    """Use the saved recording alignment only if it matches the spoken words."""
    if not hasattr(chapter, 'bookdir') or not phrase.get('src'):
        return None
    from artifact_editor.characters.characters import get_character
    from artifact_editor.tts.source_audio import word_offset
    character = get_character(chapter, phrase.get('speaker') or 'Narrator') or {}
    engine = character.get('tts_engine') or ''
    if engine.startswith('source:'):
        return word_offset(chapter, phrase, engine.removeprefix('source:'), word)
    return None


def phrase_timings(soup, item_type="phrase"):
    """Return chapter-relative audio times and inclusive, zero-based video frames."""
    if item_type == "sound":
        return sound_timings(soup)
    seconds = Decimal(0)
    frame = 0
    timings = {}
    for phrase in soup.find_all(["phrase", "silence", "sound"]):
        duration = Decimal(str(phrase.get("duration", 0)))
        frames = int(phrase.get("frames", 0))
        if phrase.name == item_type and "duration" in phrase.attrs and "frames" in phrase.attrs:
            timings[str(phrase["index"])] = {
                "start": seconds,
                "end": seconds + duration,
                "duration": duration,
                "frame_start": frame,
                "frame_end": frame + frames - 1 if frames else None,
                "frames": frames,
            }
        seconds += duration
        frame += frames
    return timings


def image_timings(soup):
    """Aggregate phrases up to the next image, across paragraph boundaries."""
    phrases = phrase_timings(soup)
    seconds, frame = Decimal(0), 0
    timings = {}
    current = None
    for tag in image_stream(soup):
        if tag.name == "image":
            current = str(tag["index"])
            timings[current] = {
                "start": seconds, "end": seconds, "duration": Decimal(0),
                "frame_start": frame, "frame_end": None, "frames": 0,
            }
        else:
            duration = Decimal(str(tag.get("duration", 0)))
            frames = int(tag.get("frames", 0))
            seconds += duration
            frame += frames
            if current is not None:
                timing = timings[current]
                timing["end"] = seconds
                timing["duration"] += duration
                timing["frames"] += frames
                timing["frame_end"] = frame - 1 if timing["frames"] else None
    for timing in timings.values():
        timing["exceeds_animation_duration"] = (
            timing["duration"] > MAX_ANIMATION_DURATION_SECONDS
        )
    return timings if phrases or soup.find("silence", duration=True) else {}


def add_image_below(chapter, phrase_index, position="below"):
    if position not in ("above", "below"):
        raise ValueError("Invalid timeline insertion position")
    soup = chapter.get_xml()
    phrase = soup.find("phrase", attrs={"index": str(phrase_index)})
    if phrase is None:
        raise ValueError("Phrase no longer exists; reload the chapter")
    following = phrase.find_next('image')
    if following is not None and following.has_attr('sequence_parent'):
        raise ValueError('An independent image cannot be inserted inside an image sequence.')
    image_index = max((int(image["index"]) for image in soup.find_all("image")), default=-1) + 1
    image = soup.new_tag("image", attrs={"index": str(image_index)})
    (phrase.insert_before if position == "above" else phrase.insert_after)(image)
    update_image_frames(soup)
    chapter.save_timeline()
    return image


def move_image(chapter, image_index, target_type, target_index, position, library_dir="."):
    if target_type not in ("phrase", "image", "silence", "scene", "sound") or position not in ("before", "after"):
        raise ValueError("Invalid timeline destination")
    soup = chapter.get_xml()
    image = soup.find("image", attrs={"index": str(image_index)})
    target = soup.find(target_type, attrs={"index": str(target_index)})
    if image is None or target is None:
        raise ValueError("Timeline item no longer exists; reload the chapter")
    if image is target:
        return
    entries = [tag for tag in soup.find_all(['image', 'phrase', 'silence', 'scene', 'sound']) if tag is not image]
    destination = next(i for i, tag in enumerate(entries) if tag is target)
    entries.insert(destination + (position == 'after'), image)
    validate_opening_image(entries)
    following = image.find_next('image')
    in_sequence = image.has_attr('sequence_parent') or (
        following is not None and following.has_attr('sequence_parent'))
    if in_sequence:
        # A segment boundary may slide across phrases without breaking the
        # reference chain. Crossing another image would reorder that chain.
        entries = list(soup.find_all(['image', 'phrase', 'silence', 'scene', 'sound']))
        original_order = [entry['index'] for entry in entries if entry.name == 'image']
        entries = [entry for entry in entries if entry is not image]
        destination = next(i for i, entry in enumerate(entries) if entry is target)
        entries.insert(destination + (position == 'after'), image)
        if [entry['index'] for entry in entries if entry.name == 'image'] != original_order:
            raise ValueError('Moving a sequence segment across another image would break its extensions; move its phrase boundary instead.')
    else:
        next_image = target if target.name == 'image' and position == 'before' else target.find_next('image')
        if next_image is not None and next_image.has_attr('sequence_parent'):
            raise ValueError('An independent image cannot be inserted inside an image sequence.')
    old_parent = image.find_parent("paragraph")
    new_parent = target.find_parent("paragraph")
    if old_parent is None or new_parent is None:
        raise ValueError("Timeline items must belong to a paragraph")
    if old_parent is not new_parent:
        old_dir = Path(library_dir) / chapter.get_paragraphdir(int(old_parent["index"]))
        new_dir = Path(library_dir) / chapter.get_paragraphdir(int(new_parent["index"]))
        stem = Path(image.get("src", "")).stem
        prefixes = [f"image_{int(image_index):06d}"]
        if stem:
            prefixes.append(stem)
        assets = [p for p in old_dir.iterdir() if any(
            p.name == prefix or p.name.startswith(prefix + ".") or p.name.startswith(prefix + "_")
            for prefix in prefixes
        )] if old_dir.exists() else []
        animation_dir = old_dir / "animation"
        if animation_dir.exists():
            assets.extend(animation_dir.glob(f"image_{int(image_index):06d}_*"))
        for source in assets:
            destination = new_dir / source.relative_to(old_dir)
            if destination.exists() and (source.is_dir() or not filecmp.cmp(source, destination, shallow=False)):
                raise ValueError("Image assets conflict with files in the destination paragraph")
        new_dir.mkdir(parents=True, exist_ok=True)
        for source in assets:
            destination = new_dir / source.relative_to(old_dir)
            if not destination.exists():
                destination.parent.mkdir(parents=True, exist_ok=True)
                if source.is_dir():
                    shutil.copytree(source, destination)
                else:
                    shutil.copy2(source, destination)
    image.extract()
    if position == "before":
        target.insert_before(image)
    else:
        target.insert_after(image)
    # Image indices identify workshop assets and remain stable after a move.
    update_image_frames(soup)
    chapter.save_timeline()


def move_silence(chapter, silence_index, target_type, target_index, position):
    """Move an added silence beside another timeline item."""
    if target_type not in ("phrase", "image", "silence", "scene", "sound") or position not in ("before", "after"):
        raise ValueError("Invalid timeline destination")
    soup = chapter.get_xml()
    silence = soup.find("silence", attrs={"index": str(silence_index)})
    target = soup.find(target_type, attrs={"index": str(target_index)})
    if silence is None or target is None:
        raise ValueError("Timeline item no longer exists; reload the chapter")
    if silence is target:
        return
    silence.extract()
    if position == "before":
        target.insert_before(silence)
    else:
        target.insert_after(silence)
    update_image_frames(soup)
    chapter.save_timeline()


def update_image_frames(soup):
    last_image = None
    frames = 0
    for tag in image_stream(soup):
        if tag.name == "image":
            if last_image is not None:
                last_image["frames"] = str(frames)
            last_image, frames = tag, 0
        else:
            frames += int(tag.get("frames", "0"))
    if last_image is not None:
        last_image["frames"] = str(frames)


def silence_duration(value):
    try:
        duration = Decimal(str(value))
    except InvalidOperation:
        raise ValueError("Silence must be a number between 0 and 5 seconds")
    if not duration.is_finite() or not 0 <= duration <= 5:
        raise ValueError("Silence must be between 0 and 5 seconds")
    return duration.quantize(Decimal("0.001"))


def save_silence(chapter, silence, value, fps):
    duration = silence_duration(value)
    silence["duration"] = format(duration, ".3f")
    silence["frames"] = str(round(duration * fps))
    update_image_frames(chapter.get_xml())
    chapter.save_timing()


def add_silence(chapter, target_type, target_index, fps, position="below"):
    if target_type not in ("phrase", "image", "silence", "scene", "sound"):
        raise ValueError("Invalid timeline item")
    if position not in ("above", "below"):
        raise ValueError("Invalid timeline insertion position")
    soup = chapter.get_xml()
    target = soup.find(target_type, index=str(target_index))
    if target is None:
        raise ValueError("Timeline item no longer exists; reload the chapter")
    index = max((int(tag["index"]) for tag in soup.find_all("silence")), default=-1) + 1
    duration = silence_duration("0.500")
    silence = soup.new_tag("silence", attrs={
        "index": str(index), "duration": format(duration, ".3f"),
        "frames": str(round(duration * fps)),
    })
    (target.insert_before if position == "above" else target.insert_after)(silence)
    update_image_frames(soup)
    # New entries need a structural save before timing-only updates can use them.
    chapter.save_timeline()
    return silence


def add_phrase_below(chapter, phrase_index, position="below"):
    """Insert an empty phrase with its predecessor's speaker, then renumber."""
    if position not in ("above", "below"):
        raise ValueError("Invalid timeline insertion position")
    soup = chapter.get_xml()
    target = soup.find("phrase", index=str(phrase_index))
    if target is None:
        raise ValueError("Phrase no longer exists; reload the chapter")
    phrase = soup.new_tag("phrase", attrs={"speaker": target.get("speaker", "Narrator")})
    (target.insert_before if position == "above" else target.insert_after)(phrase)
    for index, tag in enumerate(soup.find_all("phrase")):
        tag["index"] = str(index)
    chapter.save_timeline()
    return phrase


def phrase_requires_audio(phrase):
    """Include timed narration even when its displayed text is empty."""
    from artifact_editor.tts.source_audio import tokens

    return (phrase.get('type') == 'dinkus'
            or int(phrase.get('frames', 0) or 0) > 0
            or bool(tokens(phrase.get_text(' '))))


def chapter_audio_tracks(chapter, library_dir, make_silence, *, caption_tracks=None):
    """Collect narration and generated silence WAVs in XML document order."""
    import wave
    from contextlib import closing

    soup = chapter.get_xml()
    items = soup.find_all(["phrase", "silence", "sound"])
    items = [tag for tag in items if tag.name != 'phrase' or phrase_requires_audio(tag)]

    def paragraph_dir(tag):
        paragraph = tag.find_parent("paragraph")
        return Path(library_dir) / chapter.get_paragraph_dir(int(paragraph["index"]))

    def phrase_path(tag):
        return paragraph_dir(tag) / Path(tag["src"]).name

    # Assembly copies raw samples, so silence must match the narration format.
    reference = next((phrase_path(tag) for tag in items
                      if tag.name == "phrase" and tag.get("src")
                      and phrase_path(tag).is_file()), None)
    params = (1, 2, 16000, 0, "NONE", "not compressed")
    if reference is not None:
        with closing(wave.open(str(reference), "rb")) as source:
            params = source.getparams()

    tracks = []
    for tag in items:
        if tag.name == "phrase":
            if not tag.get("src") or not phrase_path(tag).is_file():
                raise ValueError(f"Phrase {tag.get('index', '?')} is missing narration audio")
            tracks.append(str(phrase_path(tag)))
            if caption_tracks is not None:
                caption_tracks.append((tag, tracks[-1]))
            continue
        duration = (Decimal(tag.get("duration", "0")) if tag.name == "sound"
                    else silence_duration(tag.get("duration", "0")))
        if duration == 0:
            continue
        filename = paragraph_dir(tag) / f"{tag.name}_{tag['index']}.wav"
        filename.parent.mkdir(parents=True, exist_ok=True)
        # Start empty each time: wav_append_delay appends to an existing WAV.
        with closing(wave.open(str(filename), "wb")) as target:
            target.setparams(params)
            target.writeframes(b"")
        make_silence(str(filename), float(duration), outfile=None)
        tracks.append(str(filename))
        if caption_tracks is not None:
            caption_tracks.append((None, tracks[-1]))
    if soup.find("sound") is not None:
        import const
        from .sound_effects import mix_sound_tracks
        return mix_sound_tracks(chapter, tracks, library_dir, const.SOUND_DIR)
    return tracks


def add_import_silences(soup, fps):
    """Add sentence, paragraph, and final pauses to a freshly imported chapter."""
    import re

    phrases = [tag for tag in soup.find_all("phrase") if tag.get_text().strip()]
    silence_index = 0

    def append_pause(phrase, duration):
        nonlocal silence_index
        pause = soup.new_tag("silence", attrs={
            "index": str(silence_index), "duration": format(duration, ".3f"),
            "frames": str(round(duration * fps)),
        })
        phrase.insert_after(pause)
        silence_index += 1

    for previous, following in zip(phrases, phrases[1:]):
        before, after = previous.get_text(), following.get_text()
        whitespace = before[len(before.rstrip()):] + after[:len(after) - len(after.lstrip())]
        if re.search(r"\n[^\S\n]*\n", whitespace):
            append_pause(previous, 0.5)
        elif before.rstrip().rstrip('\"\'”’»)]}').endswith('.'):
            append_pause(previous, 0.25)
    if phrases:
        append_pause(phrases[-1], 2.0)

    # Consecutive illustrations need screen time without inventing narration.
    # Document order also covers image runs that cross paragraph boundaries.
    items = soup.find_all(["image", "phrase", "silence", "sound"])
    for previous, following in zip(items, items[1:]):
        if previous.name == following.name == "image":
            append_pause(previous, 5.0)

    # Import can place a source illustration after the final narration phrase.
    # The chapter-ending pause belongs after that last image so it receives
    # frames; a pause before the image leaves the final shot with zero duration.
    last_item = items[-1] if items else None
    if last_item is not None and last_item.name == "image":
        append_pause(last_item, 2.0)
    update_image_frames(soup)


def phrase_audio_missing(chapter, phrase, library_dir):
    """Check the paragraph-local WAV used by phrase audio generation."""
    source = phrase.get("src")
    if not source:
        return True
    paragraph = phrase.find_parent("paragraph")
    directory = Path(library_dir) / chapter.get_paragraph_dir(int(paragraph["index"]))
    return not (directory / Path(source).name).is_file()


def place_image_slots(chapter, *, long_phrases_only=False):
    """Place generated slots once narration timing is available."""
    soup = chapter.get_xml()
    original_images = list(soup.find_all('image'))
    original_indices = {str(image['index']) for image in original_images}
    if any("duration" not in phrase.attrs or "frames" not in phrase.attrs
           for phrase in soup.find_all("phrase")):
        raise ValueError("Add missing audio before placing image slots")
    planned = soup.find('phrase', visual_scene=True) is not None
    if planned and not long_phrases_only:
        from artifact_editor.images.import_sequences import pace_visual_beats
        pace_visual_beats(soup)
    existing = {str(image['index']) for image in soup.find_all('image')}
    add_import_images(soup, long_phrases_only=long_phrases_only)
    if planned:
        from artifact_editor.images.import_sequences import configure_sequences
        configure_sequences(soup, new_indices={str(image['index']) for image in soup.find_all('image')} - existing)
        update_image_frames(soup)
    # A split moves the old segment's final displayed moment to its new tail.
    # Keep existing endpoint consumers attached to that moment within the same
    # sequence, and regenerate motion directions for the shortened source shot.
    for image in original_images:
        if image.parent is None:
            continue
        inserted = []
        following = image.find_next('image')
        while following is not None and str(following['index']) not in original_indices:
            inserted.append(following)
            following = following.find_next('image')
        if not any(slot.get('duration_boundary') == 'long_phrase' for slot in inserted):
            continue
        image.attrs.pop('animation_prompt', None)
        root = str(image.get('sequence_parent', image['index']))
        previous = image
        for slot in inserted:
            if slot.get('duration_boundary') == 'long_phrase':
                slot['sequence_parent'] = root
                slot['extension_source_image'] = str(previous['index'])
                slot['extension_source_frame'] = 'displayed_end'
                slot['workflow_image_template'] = 'extend'
                slot['extension_prompt'] = slot.get('extension_prompt') or slot.get('description', '')
                if slot.get('sequence_seed'):
                    slot['extension_seed'] = slot.attrs.pop('sequence_seed')
            previous = slot
        tail = inserted[-1]
        if str(tail.get('sequence_parent', tail['index'])) == root:
            for consumer in original_images:
                if (consumer.parent is not None
                        and consumer.get('extension_source_image') == str(image['index'])
                        and consumer.get('extension_source_frame', 'displayed_end') == 'displayed_end'):
                    consumer['extension_source_image'] = str(tail['index'])
    chapter.save_timeline()


def _script_cuts(starts, left, right):
    """Cut a script's shot at its phrases so that no picture outlasts a clip, where the phrases allow it."""
    cuts, shortest = [], 2
    while right - left > MAX_ANIMATION_DURATION_SECONDS:
        later = [item for item in starts if item[0] - left >= shortest and right - item[0] >= shortest]
        if not later:
            break
        fits = [item for item in later if item[0] - left <= MAX_ANIMATION_DURATION_SECONDS]
        cuts.append(fits[-1] if fits else later[0])
        left = cuts[-1][0]
    return cuts


def add_import_images(soup, *, long_phrases_only=False):
    """Place timed slots, isolating long phrases after at least two seconds."""
    # Chapter.get_xml() can return either a document or its <chapter> tag.
    # Only BeautifulSoup documents implement new_tag, including for detached tags.
    document = soup if isinstance(soup, BeautifulSoup) else BeautifulSoup("", "xml")
    elapsed = Decimal(0)
    starts, anchors = [], []
    audio_times = {}
    for tag in soup.find_all(["phrase", "silence", "sound", "illustration", "image"]):
        if tag.name in ("illustration", "image"):
            anchors.append((elapsed, tag))
        elif tag.name == "phrase":
            starts.append((elapsed, tag))
        if tag.name in ("phrase", "silence", "sound"):
            audio_times[id(tag)] = elapsed
            elapsed += Decimal(str(tag.get("duration", 0)))
    if not starts and not anchors:
        return

    if long_phrases_only:
        entries = [(time, tag, True) for time, tag in anchors]
        if starts and not any(time == starts[0][0] for time, _ in anchors):
            entries.append((starts[0][0], starts[0][1], False))
    elif anchors:
        # Fixed source illustrations take precedence. Fill each interval evenly
        # so a generated slot cannot crowd the upcoming illustration.
        selected = []
        occupied = [time for time, _ in anchors]
        # A script already says what is on screen when the first line is spoken.
        opened = starts and starts[0][1].get("script_mode") and occupied[0] <= starts[0][0]
        if starts and starts[0][0] not in occupied and not opened:
            selected.append(starts[0])
            occupied.append(starts[0][0])
        boundaries = sorted(set([*occupied, elapsed]))
        for left, right in zip(boundaries, boundaries[1:]):
            inside = [(time, tag) for time, tag in starts if left <= time < right]
            if inside and all(tag.get("script_mode") for _, tag in inside):
                selected += _script_cuts(inside, left, right)
                continue
            count = max(1, int(((right - left) / MAX_ANIMATION_DURATION_SECONDS).to_integral_value()))
            for step in range(1, count):
                target = left + (right - left) * step / count
                candidates = [(time, tag) for time, tag in starts
                              if left < time < right
                              and all(abs(time - other) >= 6 for other in occupied)]
                if candidates:
                    choice = min(candidates, key=lambda item: abs(item[0] - target))
                    selected.append(choice)
                    occupied.append(choice[0])
        entries = [(time, tag, False) for time, tag in selected]
        entries += [(time, tag, True) for time, tag in anchors]
        entries.sort(key=lambda item: item[0])
    else:
        selected = {0}
        mark = MAX_ANIMATION_DURATION_SECONDS
        while mark < elapsed:
            nearest = min(range(len(starts)), key=lambda i: abs(starts[i][0] - mark))
            selected.add(nearest)
            mark += MAX_ANIMATION_DURATION_SECONDS
        entries = [(starts[position][0], starts[position][1], False) for position in sorted(selected)]

    # A long phrase is indivisible here: give it a dedicated shot rather than
    # combining it with earlier/later speech. These boundaries override the
    # usual six-second spacing used for optional evenly distributed slots.
    required = set()
    for time, phrase in starts:
        if Decimal(str(phrase.get('duration', 0))) <= MAX_ANIMATION_DURATION_SECONDS:
            continue
        previous = max((at for at, _, _ in entries if at <= time), default=Decimal(0))
        if time != previous and time - previous < Decimal('2'):
            continue
        targets = [(time, phrase)]
        following = phrase.find_next(['phrase', 'sound'])
        if following is not None and id(following) in audio_times:
            targets.append((audio_times[id(following)], following))
        for at, target in targets:
            matches = [(existing_target, fixed) for existing_time, existing_target, fixed in entries
                       if existing_time == at]
            if not matches:
                entries.append((at, target, False))
                required.add(id(target))
            for existing_target, fixed in matches:
                if fixed and existing_target.name == 'image':
                    existing_target['duration_boundary'] = 'long_phrase'
                elif not fixed:
                    required.add(id(existing_target))
    entries.sort(key=lambda item: item[0])

    next_index = max((int(image["index"]) for image in soup.find_all("image")), default=-1) + 1
    for _, target, fixed in entries:
        if fixed and target.name == "image":
            continue  # Keep source assets and their persisted identities stable.
        image = document.new_tag("image", attrs={"index": str(next_index)})
        if id(target) in required:
            image['duration_boundary'] = 'long_phrase'
        next_index += 1
        if fixed:
            image["source_image"] = target["source_image"]
            target.replace_with(image)
        else:
            target.insert_before(image)
    ensure_opening_image(soup)
    update_image_frames(soup)


def remove_timeline_markers(chapter, kind):
    if kind not in ("silence", "scene"):
        raise ValueError("Invalid timeline marker")
    soup = chapter.get_xml()
    markers = soup.find_all(kind)
    if not markers:
        return
    for marker in markers:
        marker.decompose()
    if kind == "silence":
        update_image_frames(soup)
    chapter.save_timeline()


def remove_all_image_panels(chapter):
    """Remove every image slot, including sequence extensions, in one edit."""
    soup = chapter.get_xml()
    for image in soup.find_all('image'):
        image.decompose()
    chapter.save_timeline()


def detach_all_images(chapter):
    """Remove generated still candidates and invalidate prompts for regeneration."""
    import const

    for image in chapter.get_xml().find_all("image"):
        paragraph = image.find_parent("paragraph")
        if paragraph is not None:
            image_index = int(image["index"])
            paragraph_dir = Path(const.LIBRARY_DIR) / chapter.get_paragraphdir(
                int(paragraph["index"])
            )
            for generated_image in paragraph_dir.glob(f"img_{image_index}_*.png"):
                if generated_image.is_file():
                    generated_image.unlink()

            comfy_output = Path(const.COMFY_DIRS["artifactserver"]["OUTPUT_DIR"])
            for generated_image in comfy_output.glob(
                f"{chapter.nice}_img_{image_index}_*.png"
            ):
                if generated_image.is_file():
                    generated_image.unlink()

        image.attrs.pop("src", None)
        image.attrs.pop("prompt", None)
        image.attrs.pop("styled_prompt", None)
        for key in list(image.attrs):
            if key != "description" and key.endswith("_description"):
                image.attrs.pop(key, None)
    chapter.save_images()


def remove_image_animation(chapter, image):
    """Delete one image's generated videos and extracted animation frames."""
    import const

    paragraph = image.find_parent("paragraph")
    if paragraph is None:
        return
    paragraph_dir = Path(const.LIBRARY_DIR) / chapter.get_paragraphdir(
        int(paragraph["index"])
    )
    image_index = int(image["index"])
    animation_dir = paragraph_dir / "animation"
    for frame_path in animation_dir.glob(f"image_{image_index:06d}_*"):
        if frame_path.is_dir():
            shutil.rmtree(frame_path)
        elif frame_path.is_file():
            frame_path.unlink()
    legacy_frames = animation_dir / f"animation_{image_index:06d}"
    if legacy_frames.is_dir():
        shutil.rmtree(legacy_frames)

    library_root = Path(const.LIBRARY_DIR).resolve()
    explicit_video = image.get("animated_src")
    if explicit_video:
        explicit_path = Path(explicit_video)
        if not explicit_path.is_absolute():
            explicit_path = library_root / explicit_video.lstrip("/")
        try:
            explicit_path = explicit_path.resolve()
            within_library = (explicit_path.is_relative_to(library_root)
                              or explicit_path.is_relative_to(Path(const.SHELF_DIR).resolve()))
            if within_library and explicit_path.is_relative_to(paragraph_dir.resolve()) and explicit_path.is_file():
                explicit_path.unlink()
        except (OSError, ValueError):
            pass
    image.attrs.pop("animated_src", None)
    for key in list(image.attrs):
        if key.startswith("animation_oom_"):
            image.attrs.pop(key, None)

    generated_videos = set(paragraph_dir.glob(f"img_{image_index}_*.mp4"))
    source = image.get("src")
    if source:
        source_path = Path(source)
        if source_path.suffix.lower() == ".png":
            generated_videos.add(paragraph_dir / f"{source_path.stem}.mp4")
            try:
                animation_count = max(1, int(image.get("animation_count", "1")))
            except ValueError:
                animation_count = 1
            generated_videos.update(
                paragraph_dir / f"{source_path.stem}_{video_index:02d}.mp4"
                for video_index in range(1, animation_count)
            )
    for video in generated_videos:
        if video.is_file():
            video.unlink()

    comfy_output = Path(const.COMFY_DIRS["artifactserver"]["OUTPUT_DIR"])
    for video in comfy_output.glob(f"{chapter.nice}_img_{image_index}_*.mp4"):
        if video.is_file():
            video.unlink()


def remove_all_audio(chapter):
    """Remove chapter-local generated speech, preserving source recordings and text."""
    import const
    from .media_invalidation import invalidate_chapter_video, _invalidate_steps

    chapter_dir = (Path(const.LIBRARY_DIR) / chapter.chapterdir).resolve()
    soup = chapter.get_xml()
    files = set()
    for paragraph in soup.find_all('paragraph'):
        directory = (Path(const.LIBRARY_DIR) / chapter.get_paragraph_dir(int(paragraph['index']))).resolve()
        if not directory.is_relative_to(chapter_dir):
            raise ValueError('Paragraph audio must be inside this chapter')
        files.update(directory.glob('ph_*.wav'))
        for phrase in paragraph.find_all('phrase'):
            if phrase.get('src'):
                files.add(directory / Path(phrase['src']).name)
    for audio in files:
        if audio.is_file():
            audio.unlink()
        for sidecar in (Path(str(audio) + '.pronunciation'), Path(str(audio) + '.pronunciation.txt'),
                        audio.with_suffix('.pronunciation.txt')):
            sidecar.unlink(missing_ok=True)
    for filename in ('audio.wav', 'audio_cache.json'):
        (chapter_dir / filename).unlink(missing_ok=True)
    for phrase in soup.find_all('phrase'):
        phrase.attrs.pop('src', None)
        phrase.attrs.pop('audio_generation_id', None)
        if phrase.get('type') != 'dinkus':
            phrase.attrs.pop('duration', None)
            phrase['frames'] = '0'
        phrase.attrs.pop('latex_rainbow', None)
    chapter.save_phrases()
    invalidate_chapter_video(chapter)
    _invalidate_steps(chapter, {'chapter_missing_audio'})


def remove_all_animations(chapter):
    """Delete generated animation videos and extracted frames for this chapter."""
    for image in chapter.get_xml().find_all("image"):
        remove_image_animation(chapter, image)
    chapter.save_images()


def remove_all_image_metadata(chapter):
    """Clear generated scene details and prompts while preserving assets and timing."""
    fields = {
        "style", "setting", "tod", "camera", "scene_characters", "focus_character",
        "description", "animation_prompt", "prompt",
        "styled_prompt", "negative_prompt", "styled",
    }
    character_suffixes = ("_pose", "_location", "_action", "_motivation", "_description")
    for image in chapter.get_xml().find_all("image"):
        for key in list(image.attrs):
            if key in fields or key.startswith("lighting_") or key.endswith(character_suffixes):
                del image.attrs[key]
    chapter.save_images()
