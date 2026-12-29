"""Apply wording revisions without replacing the BookAdaptor timeline."""
from dataclasses import dataclass
from difflib import SequenceMatcher
from hashlib import sha256
import html
import json
from pathlib import Path
import time

from bs4 import BeautifulSoup

from . import books, drafting


@dataclass
class Patch:
    timeline: BeautifulSoup
    sections: list
    revision: str
    text: str
    changes: list
    shots: list

    @property
    def recordings(self):
        return sum(bool(change[3]) for change in self.changes)


def _script_edits(state):
    """Match dialogue and shot descriptions when the screenplay layout is unchanged."""
    def layout(written):
        return {**written, 'elements': [
            {key: value for key, value in row.items() if key not in {
                'line': ('text', 'yours'), 'action': ('see', 'yours'),
            }.get(row['kind'], ())}
            for row in written['elements']
        ]}

    pairs, shot_edits = [], []
    for passage, beat, draft in state.passages:
        if draft is None or draft.script is None:
            return None
        previous = next((old for old in reversed(beat.drafts) if old.script is not None
                         and drafting.book_fingerprint(old) == beat.book_text_hash), None)
        if previous is None or layout(previous.script) != layout(draft.script):
            return None
        for before, after in zip(previous.script['elements'], draft.script['elements']):
            if before['kind'] == 'line':
                pairs.append((before['text'].split(), after['text'].split()))
            elif before['kind'] == 'action' and before['see'] != after['see']:
                shot_edits.append((passage.key, before['see'], after['see']))
    return pairs, shot_edits


def _shots(timeline, edits):
    """Update only an unambiguous shot with no manually selected source or extensions."""
    targets = []
    for scene_key, previous, wording in edits:
        matches = [image for image in timeline.find_all('image', description=previous)
                   if (scene := image.find_previous('scene')) and scene.get('script_scene') == scene_key]
        if len(matches) != 1:
            return None
        image = matches[0]
        index = image['index']
        if image.has_attr('sequence_parent') or image.get('source_image') or timeline.find('image', sequence_parent=index):
            return None
        targets.append((image, previous, wording))
    if len({image['index'] for image, _, _ in targets}) != len(targets):
        return None
    changes = []
    for image, previous, wording in targets:
        index = image['index']
        changes.append((index, previous, wording, image.get('src'), image.get('animated_src')))
        image['description'] = wording
        if image.get('script_see'):
            image['script_see'] = wording
        image['animation_invalidated_ns'] = str(time.time_ns())
        for field in ('src', 'animated_src', 'prompt', 'styled_prompt', 'negative_prompt',
                      'animation_prompt', 'image_generation_id'):
            image.attrs.pop(field, None)
    return changes


def _operations(groups):
    """Diff inside each source line so repeated dialogue cannot align across speakers."""
    old_offset = new_offset = 0
    for previous, new in groups:
        for kind, start, stop, new_start, new_stop in SequenceMatcher(
            None, previous, new, autojunk=False,
        ).get_opcodes():
            yield (kind, old_offset + start, old_offset + stop, new_offset + new_start,
                   new_offset + new_stop, old_offset, old_offset + len(previous))
        old_offset += len(previous)
        new_offset += len(new)


def _one_line(left, right):
    """Two halves of a script's long line, with nothing between them that a new word could belong to."""
    return (bool(left.get('script_mode')) and left.find_next(['phrase', 'image', 'silence', 'scene', 'sound']) is right
            and all(left.get(name) == right.get(name) for name in ('speaker', 'script_mode', 'script_delivery')))


def _edits(phrases, text, groups=None):
    """Map word edits to existing phrases and keep sound cues on their original words."""
    old_words, owners = [], []
    for index, phrase in enumerate(phrases):
        tokens = phrase.get_text().split()
        old_words.extend(tokens)
        owners.extend([index] * len(tokens))
    new_words = text.split()
    if groups is None:
        groups = [(old_words, new_words)]
    elif ([word for previous, _ in groups for word in previous] != old_words
          or [word for _, new in groups for word in new] != new_words):
        return None
    updated = [[] for _ in phrases]
    anchors = {}
    for operation, start, stop, new_start, new_stop, line_start, line_stop in _operations(groups):
        incoming = new_words[new_start:new_stop]
        affected = owners[start:stop]
        if operation == 'equal':
            anchors.update(zip(range(start, stop), range(new_start, new_stop)))
        elif operation == 'insert':
            # In the middle of a phrase, ownership is clear. At a boundary
            # between phrases there may be a speaker or shot change.
            adjacent = owners[max(line_start, start - 1):min(start + 1, line_stop)]
            if len(set(adjacent)) != 1 and not (adjacent and _one_line(phrases[adjacent[0]], phrases[adjacent[-1]])):
                return None
            affected = [adjacent[0]] * len(incoming)
        elif incoming and len(set(affected)) == 1:
            affected = [affected[0]] * len(incoming)
        elif incoming and len(affected) != len(incoming):
            return None
        for index, token in zip(affected, incoming):
            updated[index].append(token)

    if not all(updated):
        return None  # Removing a timeline item can change shot and cue ownership.
    changes = []
    for phrase, tokens in zip(phrases, updated):
        old = phrase.get_text()
        if old.split() != tokens:
            changes.append((phrase, ' '.join(tokens)))
    return changes, anchors


def plan(chapter, state, published_hash):
    """Return a validated phrase patch, or defer ambiguous edits to explicit replacement."""
    from artifact_editor.book.pages import sections_snapshot
    from artifact_editor.chapter.phrase_boundaries import apply_projection, invalidate_phrase, phrase_projection
    from artifact_editor.chapter.timeline import image_timings

    if books.text_hash(books.chapter_text(chapter)) != published_hash or books.sections_edited(chapter):
        return None
    groups, shot_edits = None, []
    if chapter.config.get('story_script'):
        edits = _script_edits(state)
        if edits is None:
            return None
        groups, shot_edits = edits
    text = drafting.whole_text(state)
    sections, revision = sections_snapshot(chapter)
    body = [index for index, section in enumerate(sections) if section.get('section_type', 'chapter_text') == 'chapter_text']
    if len(body) != 1:
        return None
    body_index = body[0]
    working = BeautifulSoup(str(chapter.get_xml()), 'xml')
    if not working.find('phrase'):
        return None
    shots = _shots(working, shot_edits)
    if shots is None:
        return None
    try:
        projection, _ = phrase_projection(working, sections)
    except ValueError:
        return None
    phrases = [row['phrase'] for row in projection if row['section'] == body_index]
    if not phrases or any({span['section'] for span in row['source_spans']} - {row['section']}
                          for row in projection):
        return None
    old_body = ''.join(op['insert'] for op in sections[body_index]['ops'])
    if old_body.split() != [word for phrase in phrases for word in phrase.get_text().split()]:
        return None
    edits = _edits(phrases, text, groups)
    if edits is None:
        return None
    pending, anchors = edits
    earlier_words = sum(len(row['phrase'].get_text().split()) for row in projection
                        if row['section'] < body_index)
    later_offset = earlier_words + len(old_body.split())
    shift = len(text.split()) - len(old_body.split())
    for sound in working.find_all('sound', anchor_word=True):
        try:
            ordinal = int(sound['anchor_word'])
        except ValueError:
            return None
        if ordinal >= later_offset:
            sound['anchor_word'] = str(ordinal + shift)
        elif ordinal >= earlier_words:
            location = anchors.get(ordinal - earlier_words)
            if location is None:
                return None  # This cue explicitly points to a word being edited.
            sound['anchor_word'] = str(earlier_words + location)

    previous_timing = image_timings(working)
    changes = []
    for phrase, wording in pending:
        changes.append((phrase['index'], phrase.get_text(), wording, phrase.get('src')))
        phrase.string = wording
        invalidate_phrase(phrase)
        phrase.attrs.pop('latex', None)
    sections[body_index]['ops'] = [{'insert': text + '\n'}]

    # Projection refreshes derived coordinates on every phrase. Only changed
    # phrases lose their text-dependent rendering caches.
    rainbow = {phrase['index']: phrase['latex_rainbow']
               for phrase in working.find_all('phrase', latex_rainbow=True)}
    try:
        mapped = apply_projection(working, sections)
    except ValueError:
        return None
    changed_ids = {index for index, _, _, _ in changes}
    if changed_ids:
        from ncdeltaprocess import TranslatorQuillJS

        translator = TranslatorQuillJS()
        for item in mapped:
            phrase = item['phrase']
            if phrase['index'] in changed_ids:
                latex = translator.ops_to_internal_representation(item['ops']).render_tree(mode='latex')
                phrase['latex'] = html.escape(latex.replace('\n', r'\n'))
    for phrase in working.find_all('phrase'):
        if phrase['index'] in rainbow:
            phrase['latex_rainbow'] = rainbow[phrase['index']]
    current_timing = image_timings(working)
    for image in working.find_all('image'):
        index = image['index']
        previous = previous_timing.get(index, {}).get('frames', 0)
        current = current_timing.get(index, {}).get('frames', 0)
        if current != previous:
            image['frames'] = str(current)
    return Patch(working, sections, revision, text, changes, shots)


def apply(chapter, patch):
    """Save the authoritative text and exactly the timeline planned for it."""
    from artifact_editor.book.pages import save_sections
    from artifact_editor.chapter.import_state import clear_prepared_import, remember_split
    from artifact_editor.chapter.media_invalidation import _invalidate_steps, invalidate_chapter_video
    from artifact_editor.chapter.sound_effects import invalidate_sound_outputs
    import const

    save_sections(chapter, patch.sections, patch.revision, update_timeline=lambda: chapter.replace_content(patch.timeline))
    chapter.save_txt(patch.text)
    fingerprint = sha256(json.dumps(patch.sections, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    remember_split(chapter, fingerprint)
    clear_prepared_import(chapter)
    if patch.changes:
        invalidate_sound_outputs(chapter)
        _invalidate_steps(chapter, {'chapter_missing_audio'})
        (Path(const.LIBRARY_DIR) / chapter.chapterdir / chapter.language / 'chapter.pdf').unlink(missing_ok=True)
    elif patch.shots:
        invalidate_chapter_video(chapter)
    if patch.shots:
        _invalidate_steps(chapter, {'chapter_missing_metadata', 'chapter_missing_images', 'chapter_missing_animations'})
    return books.chapter_text(chapter)
