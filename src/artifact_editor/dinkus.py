"""Whole-line ornaments shared by Text, timeline, and LaTeX."""
from copy import deepcopy
import re

ILLUSTRATION = re.compile(r'^[^\S\n]*\[Illustration:[^\]\n]+\][^\S\n]*(?:\n|$)(?:[^\S\n]*\n)*', re.M | re.I)

STYLES = ('dinkus', 'fleuron', 'simplefleuron', 'asterism', 'tightasterism', 'trueasterism', 'closing')


def validate_style(style):
    if style not in STYLES:
        raise ValueError('Choose a supported dinkus style.')
    return style


def source_dinkuses(sections):
    offset = 0
    for section_index, section in enumerate(sections):
        text = ''.join(op['insert'] for op in section['ops'])
        excluded = {p for m in ILLUSTRATION.finditer(text) for p in range(m.start(), m.end())}
        position = 0
        for op in section['ops']:
            style = op.get('attributes', {}).get('dinkus')
            for character in op['insert']:
                if position not in excluded:
                    if style:
                        yield offset, validate_style(style), section_index, position
                    elif not character.isspace():
                        offset += 1
                position += 1


def narration_ops(operations):
    """An ornament is a phrase boundary, never spoken or sent to the NLP model."""
    result = deepcopy(operations)
    for operation in result:
        if operation.get('attributes', {}).pop('dinkus', None):
            operation['insert'] = '\n\n' * len(operation['insert'])
    return result


def sync_dinkuses(soup, sections):
    """Install source ornaments at existing phrase boundaries without editing words."""
    wanted = list(source_dinkuses(sections))
    phrases = [p for p in soup.find_all('phrase') if p.get('type') != 'dinkus']
    boundaries, offset = {}, 0
    for phrase in phrases:
        boundaries.setdefault(offset, phrase)
        offset += sum(not c.isspace() for c in phrase.get_text())
    if any(point not in boundaries and point != offset for point, *_ in wanted):
        raise ValueError('A dinkus must be at a phrase boundary. Use Remove all Phrases, then Split into phrases again.')
    previous = list(soup.find_all('phrase', attrs={'type': 'dinkus'}))
    # Preserve legacy ornaments when a legacy chapter has no source objects yet.
    if not wanted and any(not p.has_attr('source_dinkus') for p in previous):
        return False
    signature = lambda p: (p.get('style', 'dinkus'), p.get('section_index'), p.get('source_dinkus'))
    expected = [(style, str(section), str(position)) for _, style, section, position in wanted]
    current_points, point = [], 0
    for phrase in soup.find_all('phrase'):
        if phrase.get('type') == 'dinkus':
            current_points.append(point)
        else:
            point += sum(not c.isspace() for c in phrase.get_text())
    if [signature(p) for p in previous] == expected and current_points == [w[0] for w in wanted]:
        return False
    next_index = max((int(p['index']) for p in soup.find_all('phrase')), default=-1) + 1
    for phrase in previous:
        phrase.extract()
    for ordinal, (point, style, section, position) in enumerate(wanted):
        attrs = dict(previous[ordinal].attrs) if ordinal < len(previous) else {'frames': '0'}
        attrs.update(type='dinkus', style=style, index=attrs.get('index', str(next_index + ordinal)),
                     section_index=str(section), source_dinkus=str(position),
                     section_type=sections[section].get('section_type', 'chapter_text'),
                     typesetting_method=sections[section]['typesetting_method'])
        ornament = soup.new_tag('phrase', attrs=attrs)
        if point in boundaries:
            boundaries[point].insert_before(ornament)
        elif phrases:
            # Append after other trailing ornaments, preserving source order.
            tail = soup.find_all('phrase')[-1]
            tail.insert_after(ornament)
        else:
            paragraph = soup.find('paragraph')
            if paragraph is None:
                paragraph = soup.new_tag('paragraph', index='0')
                soup.find('chapter').append(paragraph)
            paragraph.append(ornament)
    return True
