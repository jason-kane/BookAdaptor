"""Keep narration and quoted dialogue in separate import phrase runs."""
from itertools import groupby
import re
import unicodedata


def fold_phrase_fragments(phrases, illustration_positions, render_latex):
    """Attach trailing punctuation across quote runs, retaining speaker boundaries."""
    # A separately formatted opening quote belongs to the following dialogue,
    # rather than to the preceding narration.
    index = 0
    while index + 1 < len(phrases):
        left, right = phrases[index:index + 2]
        text = left['spoken'].strip()
        opening = bool(text) and all(char in '“‘([{¿¡' for char in text)
        if text in ('"', "'"):
            run = left['delta'][0].get('speech_run') if left['delta'] else None
            following_run = right['delta'][0].get('speech_run') if right['delta'] else None
            opening = run is not None and run == following_run
        if (opening and left['section_type'] != 'book_page'
                and left['section_index'] == right['section_index']
                and left['section_type'] == right['section_type']
                and left['typesetting_method'] == right['typesetting_method']
                and '\n\n' not in left['spoken']
                and not any(position == index + 1 for position, _ in illustration_positions)):
            right['spoken'] = left['spoken'] + right['spoken']
            right['delta'] = left['delta'] + right['delta']
            right['latex'] = render_latex(right['delta']).strip() + right['spoken'][len(right['spoken'].rstrip()):]
            del phrases[index]
            illustration_positions = [(position - 1 if position > index else position, filename)
                                      for position, filename in illustration_positions]
        else:
            index += 1
    phrase_index = 1
    while phrase_index < len(phrases):
        phrase, previous = phrases[phrase_index], phrases[phrase_index - 1]
        punctuation_only = bool(phrase['spoken'].strip()) and all(
            char.isspace() or unicodedata.category(char).startswith('P')
            for char in phrase['spoken'])
        if (phrase['section_type'] == 'book_page'
                or (not punctuation_only and len(phrase['spoken'].split()) != 1)
                or phrase['section_index'] != previous['section_index']
                or phrase['section_type'] != previous['section_type']
                or phrase['typesetting_method'] != previous['typesetting_method']
                or '\n\n' in previous['spoken']
                or any(position == phrase_index for position, _ in illustration_positions)):
            phrase_index += 1
            continue
        previous_run = previous['delta'][0].get('speech_run') if previous['delta'] else None
        phrase_run = phrase['delta'][0].get('speech_run') if phrase['delta'] else None
        if previous_run != phrase_run and not punctuation_only:
            phrase_index += 1
            continue
        previous['spoken'] += phrase['spoken']
        previous['delta'].extend(phrase['delta'])
        previous['latex'] = render_latex(previous['delta']).strip() + previous['spoken'][len(previous['spoken'].rstrip()):]
        del phrases[phrase_index]
        illustration_positions = [
            (position - 1 if position > phrase_index else position, filename)
            for position, filename in illustration_positions
        ]
    return illustration_positions


def book_page_runs(operations, author_names=()):
    """Keep the complete title and the source byline in separate atomic runs."""
    part = 0
    def section_key(op):
        attrs = op.get('attributes') or {}
        return (attrs.get('_section_type'), attrs.get('_section_index'), 'illustration' in op)

    for (role, _, illustration), grouped in groupby(operations, section_key):
        group = list(grouped)
        if role != 'book_page' or illustration:
            yield from group
            continue
        text = ''.join(op.get('insert', '') for op in group)
        byline = None
        byline_end = None
        for name in author_names:
            if not name or not name.strip():
                continue
            author = r'\s+'.join(re.escape(word) for word in name.split())
            match = re.search(r'(?<!\S)by\s+' + author + r'(?=[ \t]*(?:\r?\n|\Z))', text, re.I)
            if match and (byline is None or match.start() < byline):
                byline = match.start()
                byline_end = match.end()
                while byline_end < len(text) and text[byline_end].isspace():
                    byline_end += 1
        cuts = [0, byline, byline_end, len(text)] if byline and text[:byline].strip() else [0, len(text)]
        cuts = list(dict.fromkeys(cuts))
        for start, stop in zip(cuts, cuts[1:]):
            offset = 0
            for op in group:
                end = offset + len(op.get('insert', ''))
                if end > start and offset < stop:
                    yield dict(op, insert=op['insert'][max(0, start-offset):stop-offset],
                               book_page_part=part)
                offset = end
            part += 1


def speech_runs(operations, *, author_names=()):
    """Split Quill operations at double quotes without losing text or styling.

    Run IDs survive formatting changes. Closing quotes stay with the dialogue;
    apostrophes and nested single quotes do not change the outer speaker.
    """
    run = 0
    in_dialogue = False
    for operation in book_page_runs(operations, author_names):
        if 'book_page_part' in operation:
            operation = dict(operation)
            part = operation.pop('book_page_part')
            yield dict(operation, speech_run=f'book-page-{part}')
            continue
        if 'illustration' in operation or not isinstance(operation.get('insert'), str):
            yield dict(operation, speech_run=run)
            continue
        text = operation['insert']
        start = 0
        for index, char in enumerate(text):
            opens = char == '“' or (char == '"' and not in_dialogue)
            closes = char == '”' or (char == '"' and in_dialogue)
            if opens and not in_dialogue:
                if index > start:
                    yield dict(operation, insert=text[start:index], speech_run=run)
                run += 1
                start = index
                in_dialogue = True
            elif closes and in_dialogue:
                yield dict(operation, insert=text[start:index + 1], speech_run=run)
                run += 1
                start = index + 1
                in_dialogue = False
        if start < len(text):
            yield dict(operation, insert=text[start:], speech_run=run)
