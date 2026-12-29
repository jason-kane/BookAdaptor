"""Timeline phrases partition authoritative section text; they never edit it."""
from copy import deepcopy
from hashlib import sha256
import html
import json
import re
import time

from artifact_editor.dinkus import ILLUSTRATION


def words(text):
    return list(re.finditer(r'\S+', text))


def source_document(sections):
    """Return visible runs and original Quill character coordinates."""
    rows, cleaned = [], []
    texts = [''.join(op['insert'] for op in s['ops']) for s in sections]
    fingerprint = sha256(json.dumps(texts, ensure_ascii=False).encode()).hexdigest()
    for section_index, section in enumerate(sections):
        excluded = set()
        for match in ILLUSTRATION.finditer(texts[section_index]):
            excluded.update(range(match.start(), match.end()))
        ops, position = [], 0
        for op in section['ops']:
            for character in op['insert']:
                if position not in excluded:
                    attributes = dict(op.get('attributes') or {})
                    rows.append((character, attributes, section_index, position))
                    if ops and ops[-1].get('attributes', {}) == attributes:
                        ops[-1]['insert'] += character
                    else:
                        ops.append({'insert': character, 'attributes': attributes})
                position += 1
        cleaned.append(dict(section, ops=ops))
        if section_index + 1 < len(sections):
            rows.append(('\n', {}, section_index, None))
    return rows, cleaned, fingerprint


def phrase_text_edit(soup, sections):
    """Find the one phrase that can absorb the edit with its neighbors intact."""
    rows, _, _ = source_document(sections)
    positions = [index for index, row in enumerate(rows) if not row[0].isspace()]
    current = ''.join(rows[index][0] for index in positions)
    phrases = [p for p in soup.find_all('phrase') if p.get('type') != 'dinkus']
    originals = [''.join(p.get_text().split()) for p in phrases]
    previous = ''.join(originals)
    if previous == current:
        return None
    if not phrases:
        raise ValueError('Split the chapter into phrases first.')

    prefix = 0
    while prefix < min(len(previous), len(current)) and previous[prefix] == current[prefix]:
        prefix += 1
    suffix = 0
    while suffix < min(len(previous), len(current)) and previous[-1 - suffix] == current[-1 - suffix]:
        suffix += 1
    start = 0
    candidates = []
    for phrase, original in zip(phrases, originals):
        end = start + len(original)
        tail = len(previous) - end
        stop = len(current) - tail
        if original and start <= prefix and tail <= suffix and start < stop:
            first, last = positions[start], positions[stop - 1]
            section = rows[first][2]
            if rows[last][2] == section and sections[section]['section_type'] == phrase.get('section_type', 'chapter_text'):
                text = ''.join(row[0] for row in rows[first:last + 1])
                old = phrase.get_text()
                leading = old[:len(old) - len(old.lstrip())]
                trailing = old[len(old.rstrip()):]
                candidates.append((phrase, leading + text + trailing))
        start = end
    if len(candidates) != 1:
        raise ValueError('Apply an edit within one existing phrase at a time. Use the Timeline controls to change phrase boundaries.')
    return candidates[0]


def phrase_projection(soup, sections, *, exclude_phrase=None):
    """Resolve every phrase exactly, including repeated words and inline styles."""
    rows, cleaned, fingerprint = source_document(sections)
    positions = [n for n, row in enumerate(rows) if not row[0].isspace()]
    source = ''.join(rows[n][0] for n in positions)
    phrases = [p for p in soup.find_all('phrase') if p.get('type') != 'dinkus' and p is not exclude_phrase]
    spoken = ''.join(c for p in phrases for c in p.get_text() if not c.isspace())
    if source != spoken:
        raise ValueError('Text and the timeline differ. For a wording edit within one phrase, choose Text actions → Apply Text to Phrase, then try again.')
    result, consumed = [], 0
    for phrase in phrases:
        count = sum(not c.isspace() for c in phrase.get_text())
        start = positions[consumed] if consumed < len(positions) else len(rows)
        end_count = consumed + count
        end = positions[end_count] if end_count < len(positions) else len(rows)
        selected = rows[start:end] if count else []
        ops, spans = [], []
        for character, attributes, section, position in selected:
            if attributes.get('dinkus'):
                continue
            if ops and ops[-1].get('attributes', {}) == attributes:
                ops[-1]['insert'] += character
            else:
                ops.append({'insert': character, 'attributes': attributes})
            if position is not None:
                if spans and spans[-1]['section'] == section and spans[-1]['end'] == position:
                    spans[-1]['end'] += 1
                else:
                    spans.append({'section': section, 'start': position, 'end': position + 1})
        first_section = selected[0][2] if selected else 0
        result.append(dict(phrase=phrase, ops=ops, source_spans=spans,
                           source_text_sha256=fingerprint, section=first_section,
                           character_start=consumed, character_end=end_count))
        consumed = end_count
    return result, cleaned


def apply_projection(soup, sections, render_latex=None):
    projection, _ = phrase_projection(soup, sections)
    for item in projection:
        phrase = item['phrase']
        phrase['delta'] = json.dumps(item['ops'])  # Derived render cache, never an editor input.
        phrase['source_spans'] = json.dumps(item['source_spans'])
        phrase['source_text_sha256'] = item['source_text_sha256']
        section = sections[item['section']]
        phrase['section_index'] = str(item['section'])
        phrase['section_type'] = section.get('section_type', 'chapter_text')
        phrase['typesetting_method'] = section['typesetting_method']
        if render_latex is not None:
            phrase['latex'] = html.escape(render_latex(item['ops']).replace('\n', r'\n'))
        phrase.attrs.pop('latex_rainbow', None)
    return projection


def refresh_source_mapping(chapter):
    from artifact_editor.book.pages import load_sections
    projection = apply_projection(chapter.get_xml(), load_sections(chapter))
    chapter.save_timeline()
    return projection


def compatible_neighbors(left, right):
    if left is None or right is None or left.get('type') == 'dinkus' or right.get('type') == 'dinkus':
        return False
    if left.find_next(['phrase', 'image', 'silence', 'scene', 'sound']) is not right:
        return False
    return left.get('section_type', 'chapter_text') == right.get('section_type', 'chapter_text')


def invalidate_phrase(phrase):
    for name in ('src', 'duration', 'audio_generation_id', 'pronunciation',
                 'pronunciation_override', 'filtered_pronunciation', 'latex_rainbow'):
        phrase.attrs.pop(name, None)
    phrase['frames'] = '0'


def change_boundary(soup, sections, phrase_index, action, cut=None, expected_text=None):
    """Validate first, then change only ownership of the existing words."""
    phrase = soup.find('phrase', index=str(phrase_index))
    if phrase is None:
        raise ValueError('Phrase no longer exists; reload the timeline.')
    projection, _ = phrase_projection(soup, sections)
    if expected_text is not None and phrase.get_text() != expected_text:
        raise ValueError('Phrase changed while editing; reload the timeline.')
    if action == 'merge':
        left, right = phrase.find_previous('phrase'), phrase
    elif action == 'boundary':
        left, right = phrase, phrase.find_next('phrase')
    elif action == 'split':
        left, right = phrase, None
    else:
        raise ValueError('Choose split, merge, or boundary.')
    if action != 'split' and not compatible_neighbors(left, right):
        raise ValueError('Phrase boundaries cannot cross an image, silence, scene, sound effect, or page boundary.')
    combined = left.get_text()
    if right is not None:
        if combined and right.get_text() and not combined[-1].isspace() and not right.get_text()[0].isspace():
            # Only separate words when the source has a gap at this boundary.
            # An unconditional space turns a merged comma into '"deck" ,'.
            source_left = ''.join(op['insert'] for item in projection if item['phrase'] is left
                                  for op in item['ops'])
            if source_left and source_left[-1].isspace():
                combined += ' '
        combined += right.get_text()
    if action != 'merge':
        tokens = words(combined)
        try:
            cut = int(cut)
        except (TypeError, ValueError):
            raise ValueError('Choose a word boundary.')
        if not 0 < cut < len(tokens):
            raise ValueError('Each phrase must contain at least one word.')
        offset = tokens[cut].start()
    owners = {id(owner): owner for p in (left, right) if p is not None
              if (owner := p.find_previous('image')) is not None}
    if action == 'split':
        right = soup.new_tag('phrase', attrs=deepcopy(left.attrs))
        right.attrs.pop('visual_beat', None)
        left.insert_after(right)
    if action == 'merge':
        left.string = combined
        right.decompose()
        changed = [left]
    else:
        left.string, right.string = combined[:offset], combined[offset:]
        changed = [left, right]
    for item in changed:
        invalidate_phrase(item)
    for index, item in enumerate(soup.find_all('phrase')):
        item['index'] = str(index)
    apply_projection(soup, sections)
    for owner in owners.values():
        owner['animation_invalidated_ns'] = str(time.time_ns())
        owner.attrs.pop('animation_prompt', None)
    return changed


def save_boundary_change(chapter, phrase_index, action, cut=None, expected_text=None):
    from bs4 import BeautifulSoup
    from artifact_editor.book.pages import load_sections
    from artifact_editor.chapter.timeline import update_image_frames
    from ncdeltaprocess import TranslatorQuillJS

    sections = load_sections(chapter)
    original = chapter.get_xml()
    working = BeautifulSoup(str(original), 'xml')
    changed = change_boundary(working, sections, phrase_index, action, cut, expected_text)
    translator = TranslatorQuillJS()
    apply_projection(working, sections,
                     lambda ops: translator.ops_to_internal_representation(ops).render_tree(mode='latex'))
    update_image_frames(working)
    chapter.soup = working
    try:
        chapter.save_timeline()
    except Exception:
        chapter.soup = original
        raise
    return changed


def remove_phrase_words(soup, sections, phrase_index, expected_text):
    from artifact_editor.book.pages import slice_ops
    from artifact_editor.chapter.timeline import anchor_word, update_image_frames

    phrase = soup.find('phrase', index=str(phrase_index))
    if phrase is None or phrase.get('type') == 'dinkus' or phrase.get_text() != expected_text:
        raise ValueError('Phrase changed while editing. Reload the chapter before deleting it.')
    try:
        projection, _ = phrase_projection(soup, sections)
    except ValueError as mismatch:
        # Text saves may already have removed these words. Only complete the
        # timeline deletion if that one phrase accounts for the entire mismatch.
        try:
            phrase_projection(soup, sections, exclude_phrase=phrase)
        except ValueError:
            raise mismatch from None
        updated, spans = sections, []
    else:
        spans = next(row['source_spans'] for row in projection if row['phrase'] is phrase)
        updated = deepcopy(sections)
    # Cut from right to left so offsets stay valid. Retain section endings
    # and the whitespace separating the remaining phrases.
    for span in reversed(spans):
        section = updated[span['section']]
        ops = section['ops']
        text = ''.join(op['insert'] for op in ops)
        start, end = span['start'], span['end']
        end = start + len(text[start:end].rstrip())
        if end > start:
            section.pop('template', None)
            section['ops'] = slice_ops(ops, 0, start) + slice_ops(ops, end, len(text))
            if not section['ops']:
                section['ops'] = [{'insert': '\n'}]

    first = anchor_word(phrase, 0)
    count = len(phrase.get_text().split())
    remaining = sum(len(p.get_text().split()) for p in soup.find_all('phrase')
                    if p.get('type') != 'dinkus') - count
    for sound in soup.find_all('sound', anchor_word=True):
        index = int(sound['anchor_word'])
        if index >= first + count:
            sound['anchor_word'] = str(index - count)
        elif index >= first:
            if remaining:
                sound['anchor_word'] = str(min(first, remaining - 1))
            else:
                del sound['anchor_word']
    owner = phrase.find_previous('image')
    if owner is not None:
        owner['animation_invalidated_ns'] = str(time.time_ns())
        owner.attrs.pop('animation_prompt', None)
    phrase.decompose()
    update_image_frames(soup)
    apply_projection(soup, updated)
    return updated


def delete_phrase_from_text(chapter, phrase_index, expected_text):
    from bs4 import BeautifulSoup
    from artifact_editor.book.pages import sections_snapshot, save_sections
    from .sound_effects import invalidate_sound_outputs

    sections, revision = sections_snapshot(chapter)
    original = chapter.get_xml()
    working = BeautifulSoup(str(original), 'xml')
    updated = remove_phrase_words(working, sections, phrase_index, expected_text)
    def save_timeline():
        chapter.soup = working
        try:
            chapter.save_timeline()
        except Exception:
            chapter.soup = original
            raise

    save_sections(chapter, updated, revision, update_timeline=save_timeline)
    invalidate_sound_outputs(chapter)
