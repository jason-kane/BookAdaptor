"""Book page templates and explicit roles for editable chapter sections."""
from copy import deepcopy
import json
from pathlib import Path
import re

ROLES = {'book_page', 'chapter_page', 'chapter_text'}


def validate_delta(delta):
    if not isinstance(delta, dict) or not isinstance(delta.get('ops'), list):
        raise ValueError('Expected a Quill document.')
    for op in delta['ops']:
        if (not isinstance(op, dict) or not isinstance(op.get('insert'), str)
                or not isinstance(op.get('attributes', {}), dict)):
            raise ValueError('Page templates support text and text formatting only.')
    return delta


def validate_sections(sections):
    if not isinstance(sections, list) or not sections:
        raise ValueError('At least one section is required')
    for section in sections:
        if (not isinstance(section, dict)
                or section.get('typesetting_method') not in {'verse', 'plain'}
                or section.get('section_type', 'chapter_text') not in ROLES
                or section.get('template', '') not in {'', 'book_page', 'chapter_page'}
                or (section.get('template') and section['template'] != section.get('section_type'))):
            raise ValueError('Invalid chapter section')
        validate_delta({'ops': section.get('ops')})
        from artifact_editor.dinkus import validate_style
        text = ''.join(op['insert'] for op in section['ops'])
        offset = 0
        for op in section['ops']:
            style = op.get('attributes', {}).get('dinkus')
            if style is not None:
                validate_style(style)
                if not op['insert'] or op['insert'].strip('\n') or (offset and text[offset - 1] != '\n'):
                    raise ValueError('A dinkus must occupy an empty whole line.')
            offset += len(op['insert'])

    return sections


def templates(book):
    return {
        'book_page': deepcopy(book.config.get('title_page_delta', {'ops': [
            {'insert': book.config.get('pretty_title', book.title), 'attributes': {'bold': True}},
            {'insert': '\n', 'attributes': {'align': 'center'}},
            {'insert': 'by ' + book.author.pretty_name},
            {'insert': '\n', 'attributes': {'align': 'center'}},
        ]})),
        'chapter_page': deepcopy(book.config.get('chapter_page_delta', {'ops': [
            {'insert': 'Chapter <CHAPTER NUMBER>', 'attributes': {'bold': True}},
            {'insert': '\n', 'attributes': {'align': 'center'}},
            {'insert': '<CHAPTER TITLE>'},
            {'insert': '\n', 'attributes': {'align': 'center'}},
        ]})),
    }


def expand(delta, chapter):
    """Replace macros even when Quill split a token across formatting runs."""
    result = deepcopy(delta)
    title = chapter.chapter_title or ''
    # The default title is already represented by the chapter number line.
    if title == f'Chapter {chapter.number}':
        title = ''
    for token, value in (('<CHAPTER TITLE>', title), ('<CHAPTER NUMBER>', str(chapter.number))):
        text = ''.join(op['insert'] for op in result['ops'])
        for match in reversed(list(re.finditer(re.escape(token), text))):
            offset = 0
            for op in result['ops']:
                end = offset + len(op['insert'])
                if offset < match.end() and end > match.start():
                    left, right = max(0, match.start() - offset), min(len(op['insert']), match.end() - offset)
                    op['insert'] = op['insert'][:left] + (value if offset <= match.start() < end else '') + op['insert'][right:]
                offset = end
    return result


def book_for(chapter):
    from types import SimpleNamespace
    from artifact_editor import config, tools
    return SimpleNamespace(author=chapter.author, title=chapter.title,
                           bookdir=tools.get_bookdir(chapter.author.name, chapter.title),
                           config=config.get_config(str(Path(chapter.author.name) / chapter.title)))


def template_section(kind, book, chapter):
    delta = templates(book)[kind]
    if kind == 'chapter_page':
        delta = expand(delta, chapter)
    return dict(section_type=kind, template=kind, typesetting_method='plain', ops=delta['ops'])


def enabled_pages(book, chapter):
    """Respect the book's page switch and intentionally blank templates."""
    if chapter.config.get('story_script'):
        return []
    return [kind for kind in ('book_page', 'chapter_page')
            if not (kind == 'chapter_page' and book.config.get('disable_chapter_page', False))
            and any(op['insert'].strip()
                    for op in template_section(kind, book, chapter)['ops'])]


def slice_ops(ops, start, end):
    result, offset = [], 0
    for op in ops:
        stop = offset + len(op['insert'])
        if stop > start and offset < end:
            result.append(dict(deepcopy(op), insert=op['insert'][max(0, start-offset):end-offset]))
        offset = stop
    return result


def _translator_credit(text):
    """An explicit, short one- or two-line translator attribution."""
    match = re.fullmatch(r'translated[ \t]+by[ \t]*(?:\r?\n[ \t]*)?([^\n]+)', text.strip(), re.I)
    return bool(match and len(match[1]) <= 200
                and not re.match(r'(?:chapter|book|letter)\s+(?:\d+|[IVXLCDM]+)\b', match[1], re.I))


def recover_translator_credits(sections):
    """Repair explicit credits between a book page and chapter page only."""
    chapter_page = next((i for i, s in enumerate(sections) if s.get('section_type') == 'chapter_page'), None)
    if chapter_page is None:
        return sections
    result = deepcopy(sections)
    book_page_seen = False
    for section in result[:chapter_page]:
        if section.get('section_type') == 'book_page':
            book_page_seen = True
        elif (book_page_seen and section.get('section_type') == 'chapter_text'
              and _translator_credit(''.join(op['insert'] for op in section['ops']))):
            section['section_type'] = 'book_page'
        else:
            book_page_seen = False
    return result


def classify(ops, chapter, method='verse'):
    """Recognize only exact leading book/author lines and explicit chapter headings.

    Unknown front matter stays editable as chapter text; never guess from caps.
    """
    book = book_for(chapter)
    text = ''.join(op['insert'] for op in ops)
    author_name = getattr(chapter.author, 'pretty_name', chapter.author.name)
    chapter_title = getattr(chapter, 'chapter_title', '')
    title_lines = {book.title.casefold(), book.config.get('pretty_title', book.title).casefold(),
                   chapter.author.name.casefold(), author_name.casefold(),
                   ('by ' + chapter.author.name).casefold(), ('by ' + author_name).casefold()}
    spans, offset, body = [], 0, False
    lines = text.splitlines(keepends=True)
    credit_lines = set()
    for position, line in enumerate(lines):
        if _translator_credit(line):
            credit_lines.add(position)
        elif (line.strip().casefold() == 'translated by' and position + 1 < len(lines)
              and _translator_credit(line + lines[position + 1])):
            credit_lines.update((position, position + 1))
    for position, line in enumerate(lines):
        clean = line.strip().strip('_*').strip()
        role = 'chapter_text'
        if not body:
            standalone_by = (clean.casefold() == 'by' and spans and spans[-1][2] == 'book_page'
                             and position + 1 < len(lines)
                             and lines[position+1].strip().casefold() in
                             {chapter.author.name.casefold(), author_name.casefold()})
            if clean.casefold() in title_lines or standalone_by or position in credit_lines:
                role = 'book_page'
            elif (re.fullmatch(r'(?:chapter|letter|book)\s+(?:\d+|[IVXLCDM]+)(?:[.:\s—–-].*)?', clean, re.I)
                  or (book.config.get('HAS_NUMBERED_CHAPTERS') and re.fullmatch(r'\d+\.?', clean))
                  or (book.config.get('HAS_ROMAN_NUMERAL_CHAPTERS') and re.fullmatch(r'[IVXLCDM]+\.?', clean))
                  or (clean and clean == chapter_title)):
                role = 'chapter_page'
            elif not clean:
                role = spans[-1][2] if spans else 'book_page'
            else:
                body = True
        if spans and spans[-1][2] == role:
            spans[-1] = (spans[-1][0], offset + len(line), role)
        else:
            spans.append((offset, offset + len(line), role))
        offset += len(line)
    return [dict(section_type=role, typesetting_method=method, ops=slice_ops(ops, start, end))
            for start, end, role in spans if text[start:end].strip()]


def merge_section_fragments(sections):
    """Join paragraph fragments belonging to the same editor section."""
    result = []
    keys = ('section_type', 'typesetting_method', 'section_index', 'template')
    for section in sections:
        section = deepcopy(section)
        if result and all(result[-1].get(key) == section.get(key) for key in keys):
            result[-1]['ops'].extend(section['ops'])
        else:
            result.append(section)
    return result


def apply_body_typography(ops, book_config):
    """Resolve Quill's default font/size from the book without changing custom runs."""
    result = deepcopy(ops)
    defaults = {'font': ('Helvetica', 'default_body_font'),
                'size': ('16px', 'default_body_font_size')}
    for op in result:
        attributes = dict(op.get('attributes') or {})
        for field, (quill_default, config_key) in defaults.items():
            selected = book_config.get(config_key)
            if selected and attributes.get(field) in (None, False, '', quill_default):
                attributes[field] = selected
        if attributes:
            op['attributes'] = attributes
    return result


def prepare_sections(chapter, sections=None, delta=None):
    """Initialize legacy text once; refresh only copies explicitly tied to templates."""
    book = book_for(chapter)
    page_kinds = enabled_pages(book, chapter)
    if sections is not None and chapter.config.get('story_script'):
        sections = [s for s in sections if s.get('section_type', 'chapter_text') == 'chapter_text']
    if sections is not None and book.config.get('disable_chapter_page', False):
        sections = [s for s in sections if s.get('section_type') != 'chapter_page']
    if sections is not None:
        sections = recover_translator_credits(sections)
        sections = recover_embedded_pages(sections, book, chapter)
    initialize_templates = sections is None or any(key in book.config for key in ('title_page_delta', 'chapter_page_delta'))
    if sections is None:
        sections = classify((delta or {'ops': []})['ops'], chapter)
        # New imports use the book's templates in place of recognized raw headers.
        sections = [s for s in sections if s['section_type'] == 'chapter_text']
    else:
        prepared = []
        for section in merge_section_fragments(sections):
            if 'section_type' in section:
                # Older chapter editors saved a plain copy of the generated
                # heading without its template link. Reattach only matching
                # headings that still use Quill's default typography.
                if (section.get('section_type') == 'chapter_page'
                        and not section.get('template')
                        and 'chapter_page_delta' in book.config):
                    expected = template_section('chapter_page', book, chapter)
                    text = lambda ops: ''.join(''.join(op['insert'].split()) for op in ops)
                    unformatted = all(
                        (op.get('attributes') or {}).get('font') in (None, False, '', 'Helvetica')
                        and (op.get('attributes') or {}).get('size') in (None, False, '', '16px')
                        for op in section['ops'])
                    if unformatted and text(section['ops']) == text(expected['ops']):
                        section['template'] = 'chapter_page'
                prepared.append(deepcopy(section))
            else:
                for part in classify(section['ops'], chapter, section['typesetting_method']):
                    if part['section_type'] in {'book_page', 'chapter_page'}:
                        part['template'] = part['section_type']
                    prepared.append(part)
        sections = merge_section_fragments(prepared)
    if initialize_templates:
        for kind in reversed(page_kinds):
            if not any(s.get('section_type') == kind for s in sections):
                sections.insert(0, template_section(kind, book, chapter))
    from artifact_editor.images.illustration_markers import restore_illustration_markers
    result = []
    for section in sections:
        if section.get('template'):
            if section['template'] not in page_kinds:
                continue
            refreshed = dict(section, ops=template_section(section['template'], book, chapter)['ops'])
            text = ''.join(op['insert'] for op in section['ops'])
            section = restore_illustration_markers(text, [refreshed])[0]
        result.append(section)
    return [dict(s, ops=apply_body_typography(s['ops'], book.config))
            if s.get('section_type') == 'chapter_text' else s for s in result]


def recover_embedded_pages(sections, book, chapter):
    """Repair legacy body sections containing the exact configured page pair.

    Require BOTH full headings at the start of the story. An isolated title or
    a custom heading remains editable story text, even when it resembles a page.
    This also repairs sections saved after templates had already been prepended.
    """
    if len(enabled_pages(book, chapter)) != 2:
        return sections
    first = next((i for i, section in enumerate(sections)
                  if section.get('section_type') == 'chapter_text'), None)
    if first is None:
        return sections
    expected = [template_section(kind, book, chapter) for kind in ('book_page', 'chapter_page')]
    normalize = lambda ops: ''.join(''.join(op['insert'].split()) for op in ops).casefold()
    for section in sections[:first]:
        matching = next((page for page in expected if page['section_type'] == section.get('section_type')), None)
        if matching is None or normalize(section['ops']) != normalize(matching['ops']):
            return sections
    source = sections[first]
    text = ''.join(op['insert'] for op in source['ops'])
    offset = 0
    for page in expected:
        canonical = ''.join(op['insert'] for op in page['ops'])
        pattern = r'\s*' + r'\s*'.join(re.escape(c) for c in canonical if not c.isspace())
        match = re.match(pattern, text[offset:], re.I)
        if match is None:
            return sections
        offset += match.end()
    # The known heading pair must end at a word boundary, not mid-story word.
    if offset < len(text):
        separator = re.match(r'[ \t]*\r?\n(?:[ \t]*\r?\n)*', text[offset:])
        if separator is None:
            return sections
        offset += separator.end()
    result = deepcopy(sections[:first])
    for page in expected:
        if not any(s.get('section_type') == page['section_type'] for s in result):
            result.append(page)
    if text[offset:].strip():
        result.append(dict(deepcopy(source), ops=slice_ops(source['ops'], offset, len(text))))
    result.extend(deepcopy(sections[first+1:]))
    return result


def sections_path(chapter):
    import const
    return Path(const.LIBRARY_DIR) / chapter.get_chapterdir() / chapter.language / 'chapter.sections.json'


class SectionsChangedError(ValueError):
    pass


def sections_revision(chapter):
    from hashlib import sha256
    path = sections_path(chapter)
    if path.is_file():
        content = path.read_bytes()
    else:
        content = json.dumps(chapter.load_delta() or chapter.load_txt() or '',
                             ensure_ascii=False, sort_keys=True).encode()
    return sha256(content).hexdigest()


def sections_snapshot(chapter):
    """Read editor data and its revision from the same saved version."""
    from filelock import FileLock
    path = sections_path(chapter)
    path.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(path) + '.lock'):
        return load_sections(chapter), sections_revision(chapter)


def save_sections(chapter, sections, expected_revision, *, update_timeline=None):
    """A stale editor may not replace newer authoritative sections."""
    from filelock import FileLock
    import uuid
    validate_sections(sections)
    path = sections_path(chapter)
    path.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(path) + '.lock'):
        if not expected_revision or expected_revision != sections_revision(chapter):
            raise SectionsChangedError('Text sections changed elsewhere. Reload the chapter before saving text or changing phrase boundaries.')
        previous = path.read_bytes() if update_timeline is not None and path.is_file() else None
        temporary = path.with_name(f'.{path.name}.{uuid.uuid4().hex}.tmp')
        try:
            temporary.write_text(json.dumps(sections, ensure_ascii=False, indent=2), encoding='utf-8')
            temporary.replace(path)
            if update_timeline is not None:
                try:
                    update_timeline()
                except Exception:
                    if previous is None:
                        path.unlink()
                    else:
                        temporary.write_bytes(previous)
                        temporary.replace(path)
                    raise
        finally:
            temporary.unlink(missing_ok=True)
        return sections_revision(chapter)


def load_sections(chapter):
    path = sections_path(chapter)
    if path.is_file():
        return prepare_sections(chapter, sections=validate_sections(json.loads(path.read_text())))
    delta = chapter.load_delta()
    if not delta or not delta.get('ops'):
        delta = {'ops': [{'insert': chapter.load_txt() or ''}]}
    return prepare_sections(chapter, delta=delta)


def save_raw_chapter(chapter, text, book_config, heading=None):
    """Retain the raw source and use the selected parser's heading conventions."""
    path = sections_path(chapter)
    path.parent.mkdir(parents=True, exist_ok=True)
    chapter.save_txt(text)
    lines = text.splitlines()
    if heading and (book_config.get('HAS_ALLCAPS_BREAKS') or book_config.get('HAS_UNPUNCTUATED_SINGLE_LINE')):
        chapter.set_chapter_title(heading.strip().strip('_*'))
    # Only consume a following title line when that format was explicitly selected.
    for index, line in enumerate(lines):
        match = re.fullmatch(r'\s*(?:CHAPTER|LETTER|BOOK)\s+(?:\d+|[IVXLCDM]+)\.?\s*(.*)', line, re.I)
        if not match:
            continue
        heading = match[1].lstrip('.:—–- ').strip()
        if not heading and book_config.get('HAS_CHAPTER_TITLE') and not book_config.get('CHAPTER_TITLE_ON_SAME_LINE'):
            heading = next((value.strip() for value in lines[index+1:] if value.strip()), '')
        if heading:
            chapter.set_chapter_title(heading)
        break
    path.write_text(json.dumps(prepare_sections(chapter, delta={'ops': [{'insert': text}]}), indent=2))
