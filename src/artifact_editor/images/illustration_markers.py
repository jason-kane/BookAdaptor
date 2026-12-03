"""Preserve non-spoken source illustration cues across rich-text edits."""
from collections import Counter
from copy import deepcopy
from difflib import SequenceMatcher
import re

MARKER = re.compile(r'^[^\S\n]*\[Illustration:\s*([^\]\n]+?)\s*\][^\S\n]*(?:\n|$)', re.M | re.I)
WORD = re.compile(r"\w+(?:['’]\w+)?")


def restore_illustration_markers(source_text, sections):
    """Insert missing cues at matching word boundaries without replacing text.

    Source and editor may differ in wrapping, formatting, phrase boundaries,
    and wording. Matching words anchor each cue; its opening quote stays with
    the following paragraph. Leading title artwork belongs before the whole
    chapter-heading section, including its generated chapter-number line.
    """
    markers = list(MARKER.finditer(source_text))
    if not markers:
        return sections
    texts = [''.join(op.get('insert', '') for op in s['ops']) for s in sections]
    target = '\n'.join(texts)
    present = Counter(m[1].strip().casefold() for m in MARKER.finditer(target))
    mask = lambda text: MARKER.sub(lambda m: ' ' * len(m[0]), text)
    source_words = list(WORD.finditer(mask(source_text)))
    target_words = list(WORD.finditer(mask(target)))
    key = lambda m: m[0].casefold().replace('’', "'")
    matcher = SequenceMatcher(None, list(map(key, source_words)), list(map(key, target_words)), autojunk=False)
    matched = [(block.a + n, block.b + n) for block in matcher.get_matching_blocks() for n in range(block.size)]
    offsets, offset = [], 0
    for text in texts:
        offsets.append(offset)
        offset += len(text) + 1
    additions = []
    for order, marker in enumerate(markers):
        name = marker[1].strip()
        if present[name.casefold()]:
            present[name.casefold()] -= 1
            continue
        before = [n for n, word in enumerate(source_words) if word.start() < marker.start()]
        after = [n for n, word in enumerate(source_words) if word.start() >= marker.end()]
        if not before:
            section = next((n for n, s in enumerate(sections) if s.get('section_type') == 'chapter_page'), 0)
            position = offsets[section]
        elif not after:
            section = len(sections) - 1
            position = offsets[section] + len(texts[section])
        else:
            right = next(((a, b) for a, b in matched if a >= after[0]), None)
            if right is None or right[0] - after[0] > 24:
                raise ValueError(f'Cannot locate illustration {name!r} in the edited chapter.')
            position = target_words[right[1]].start()
            line_start = target.rfind('\n', 0, position) + 1
            if not target[line_start:position].strip(' \t“‘\"\'('):
                position = line_start
            else:
                while position and target[position-1] in '“‘\"\'(':
                    position -= 1
            section = next((n for n, start in enumerate(offsets)
                            if start <= position <= start + len(texts[n])), None)
            if section is None:
                raise ValueError(f'Cannot locate the section for illustration {name!r}.')
        local = position - offsets[section]
        prefix = '' if local == 0 or texts[section][:local].endswith('\n\n') else '\n\n'
        additions.append((section, local, order, prefix + f'[Illustration: {name}]\n\n'))
    result = deepcopy(sections)
    # Reverse source order also keeps successive closing illustrations ordered.
    for section, position, _, value in sorted(additions, key=lambda row: row[:3], reverse=True):
        ops = result[section]['ops']
        offset = 0
        for n, op in enumerate(ops):
            end = offset + len(op['insert'])
            if position <= end:
                split = position - offset
                replacement = []
                if split:
                    replacement.append(dict(op, insert=op['insert'][:split]))
                replacement.append({'insert': value})
                if split < len(op['insert']):
                    replacement.append(dict(op, insert=op['insert'][split:]))
                ops[n:n+1] = replacement
                break
            offset = end
        else:
            ops.append({'insert': value})
    return result
