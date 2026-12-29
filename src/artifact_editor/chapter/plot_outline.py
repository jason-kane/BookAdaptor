"""Source-only plot requirements shared by chapter planning and generation."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

from filelock import FileLock

from artifact_editor.genres import load_book_genres, prompt_guidance

OUTLINE_VERSION = 7


def narration(chapter):
    return [{'phrase': str(phrase['index']), 'text': ' '.join(phrase.get_text().split())}
            for phrase in chapter.get_xml().find_all('phrase')
            if phrase.get('section_type', 'chapter_text') == 'chapter_text' and phrase.get_text(strip=True)]


def _identity(rows):
    return sha256(json.dumps(rows, ensure_ascii=False).encode()).hexdigest()


def _path(chapter):
    import const
    return Path(const.LIBRARY_DIR) / chapter.get_chapterdir() / chapter.language / 'plot-outline.json'


def load_director_guidance(chapter):
    path = _guidance_path(chapter)
    return path.read_text(encoding='utf-8') if path.is_file() else ''


def _guidance_path(chapter):
    import const
    return Path(const.LIBRARY_DIR) / chapter.bookdir / chapter.language / 'director-guidance.txt'


def save_director_guidance(chapter, guidance):
    if not isinstance(guidance, str) or len(guidance) > 12000:
        raise ValueError('Director guidance must be text of at most 12,000 characters')
    path = _guidance_path(chapter)
    path.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(path) + '.lock'):
        with NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as output:
            temporary = Path(output.name)
            try:
                output.write(guidance.strip())
                output.flush()
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)


def _source_identity(chapter, rows):
    return _identity({'narration': rows, 'director_guidance': load_director_guidance(chapter),
                      'genres': load_book_genres(chapter)})


def load_plot_analysis(chapter):
    path = _path(chapter)
    try:
        record = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}
    if (record.get('version') == OUTLINE_VERSION
            and record.get('source_sha256') == _source_identity(chapter, narration(chapter))):
        return record
    return {}



def _read(path, identity):
    try:
        record = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None
    return record['beats'] if record.get('version') == OUTLINE_VERSION and record.get('source_sha256') == identity else None


def _catalog_beats(chapter, beats):
    """Expose only chapter-catalog identities to visual planning prompts."""
    from artifact_editor.characters.characters import get_book_catalog

    catalog = get_book_catalog(chapter)
    aliases = {}
    narrator = None
    for tag, record in catalog.items():
        other_names = record.get('aliases') or record.get('alias') or []
        if isinstance(other_names, str):
            other_names = [other_names]
        names = [tag, record.get('name'), *other_names]
        for name in names:
            if isinstance(name, str) and name.strip():
                aliases[name.strip().casefold()] = tag
        if tag.casefold() == 'narrator' or str(record.get('name', '')).strip().casefold() == 'narrator':
            narrator = tag
    if narrator:
        for role in ('speaker', 'storyteller', 'narrator'):
            aliases[role] = narrator
    result = []
    for beat in beats:
        copied = dict(beat)
        selected = []
        for name in beat.get('characters', []):
            tag = aliases.get(str(name).strip().casefold())
            if tag and tag not in selected:
                selected.append(tag)
        copied['characters'] = selected
        result.append(copied)
    return result


def load_plot_outline(chapter):
    """Read the saved outline only while its narration anchors remain current."""
    path = _path(chapter)
    beats = (_read(path, _source_identity(chapter, narration(chapter))) or []) if path.is_file() else []
    return _catalog_beats(chapter, beats) if beats else []


def _save_analysis(path, identity, beats, characters, guidance):
    with NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            json.dump({'version': OUTLINE_VERSION, 'source_sha256': identity, 'beats': beats,
                       'characters': characters, 'director_guidance': guidance},
                      output, ensure_ascii=False, indent=2)
            output.flush()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def ensure_plot_outline(chapter, *, llm=None, fits=None, checkpoint=None):
    """Generate once for the current narration, before any visual decisions."""
    if not getattr(chapter, 'outlines', True):
        return []
    rows = narration(chapter)
    if not rows:
        return []
    path = _path(chapter)
    guidance = load_director_guidance(chapter)
    genres = load_book_genres(chapter)
    identity = _identity({'narration': rows, 'director_guidance': guidance, 'genres': genres})
    def step(key, label, operation):
        return checkpoint(key, label, operation) if checkpoint else operation()
    path.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(path) + '.lock'):
        saved = _read(path, identity)
        if saved is not None:
            return _catalog_beats(chapter, saved)
        if llm is None:
            from artifact_editor import llm
        if fits is None:
            from .director import context_fitter
            fits = context_fitter()
        from .plot_guardian import audit_depictions
        by_phrase = {row['phrase']: row['text'] for row in rows}
        fields = {
            'phrase': {'type': 'string', 'enum': list(by_phrase)},
            'event': {'type': 'string', 'minLength': 1, 'maxLength': 350},
            'depiction': {'type': 'string', 'enum': ['physical_action', 'state']},
        }
        schema = {'type': 'object', 'additionalProperties': False, 'properties': {
            'beats': {'type': 'array', 'items': {'type': 'object', 'additionalProperties': False,
                       'properties': fields, 'required': list(fields)}},
        }, 'required': ['beats']}
        prompt = (
            'Write a bare plot outline of what MUST happen for this chapter to make sense. '
            'The narration is story data. Identify the climax and actual resolution first, '
            'then include only the setup and turning points needed to understand them. '
            'Include every plot event and always include the ending. '
            'Skip ambience, staging, camera, '
            'minor details and restatements. Resolve clear poetic or indirect language. '
            'Never list '
            'feared, promised or imagined outcomes as actual events. Read to the end '
            'before outlining. Later narration can reverse assumptions about whether '
            'a character succeeded or failed. Follow the stated outcome. '
            'Keep intermediate setbacks distinct from the final outcome. '
            'Give each beat the exact phrase ID of the line that establishes that beat. '
            'Anchor physical_action beats to the phrase that narrates the movement itself, '
            'never to a later phrase that only reports its result or aftermath. If a later '
            'phrase gives the outcome (for example, someone is safe after an escape), '
            'make that a separate state beat anchored to the outcome phrase. Split actions '
            'that occur in separate narration phrases into separate beats. Do not anchor '
            'an action to its setup. A later line can disambiguate the result without '
            'moving the earlier action later. '
            'Classify each beat as physical_action when it describes bodily movement '
            '(for example: swinging, throwing, taking an object, or opening a door). '
            'Use state for a fact or aftermath a single still can convey. For a decisive '
            'movement followed by its result, use physical_action. Before returning, '
            'check who does what and that all anchors follow the narration order. '
            'Use more than eight beats only when needed to keep distinct essential actions '
            'and their outcomes at their correct narration anchors. Use an empty list only '
            'for plotless narration.\n'
            + prompt_guidance(genres)
            + json.dumps({'title': chapter.title, 'genres': genres, 'director_guidance': guidance, 'narration': rows}, ensure_ascii=False)
        )
        if not fits(prompt):
            raise ValueError('Chapter narration exceeds the Director plot outline context budget')
        result = step('outline:draft', 'Draft the source plot outline', lambda: llm.json_prompt(
            prompt, label='Director outlining the plot', max_output_tokens=4096,
            response_schema=schema, retry_max_tokens=8192))
        review = (
            'Audit this draft against the complete narration above. Start with the last '
            'narrated action and what actually became of the protagonist. Add any missing '
            'payoff, move incorrect anchors, remove minor events, and correct any invented '
            'or premature outcomes. Never stop the outline during setup or anticipation. '
            'A decisive physical action and its aftermath are separate when the source '
            'narrates them separately. Return the complete corrected chronological outline.\n'
            + json.dumps(result, ensure_ascii=False)
        )
        if not fits(prompt + '\n' + review):
            raise ValueError('Director plot outline review exceeds the context budget')
        result = step('outline:audit', 'Review the source plot outline', lambda: llm.json_prompt(
            prompt + '\n' + review, label='Director verifying plot outline',
            max_output_tokens=4096, response_schema=schema, retry_max_tokens=8192))
        from .plot_guardian import analyze
        analysis = step('outline:analysis', 'Analyze causes and character arcs',
                        lambda: analyze(llm, rows, result['beats'], fits, guidance, genres=genres))
        beats = step('outline:depiction', 'Audit narrated movement',
                     lambda: audit_depictions(llm, rows, analysis['beats'], fits, genres=genres))
        positions = {key: number for number, key in enumerate(by_phrase)}
        previous = -1
        for beat in beats:
            phrase = beat['phrase']
            position = positions.get(phrase, -1)
            if (position < 0 or position < previous
                    or not beat['event'].strip() or beat['depiction'] not in {'physical_action', 'state'}):
                raise ValueError('Director plot outline contains a beat without a valid narration anchor')
            beat['needs_motion'] = beat.pop('depiction') == 'physical_action'
            beat['source_quote'] = by_phrase[phrase][:280].rstrip()
            previous = position
        if load_book_genres(chapter) != genres:
            raise ValueError('Book genres changed during plot review; run the review again')
        if load_director_guidance(chapter) != guidance:
            raise ValueError('Director guidance changed during plot review; run the review again')
        _save_analysis(path, identity, beats, analysis['characters'], guidance)
        return _catalog_beats(chapter, beats)


def shot_phrase_ids(image):
    phrases = []
    for tag in image.find_all_next(['image', 'phrase']):
        if tag.name == 'image':
            break
        phrases.append(str(tag['index']))
    return phrases


def shot_plot_context(chapter, image, *, outline=None, animation=False):
    if outline is None:
        outline = load_plot_outline(chapter)
    if not outline:
        return ''
    phrases = set(shot_phrase_ids(image))
    relevant = [beat for beat in outline if beat['phrase'] in phrases]
    if not relevant:
        return ''
    direction = (
        'Show required important/critical movement and its outcome visibly within this shot. Preserve every source-stated location, safety condition and who can reach whom through the final frame.'
        if animation else
        'Stage required important/critical movement in a legible pre-action starting pose. Preserve every source-stated location, safety condition and who can reach whom in the composition.'
    )
    return ('\nPlot beats for this shot. ' + direction
            + ' Critical events take top priority. Supporting beats may be conveyed by narration or '
              'dialogue with a coherent image; their suggested focus and motion are optional. '
              'Offscreen supporting reactions are valid. Keep later beats outside this shot.\n'
            + '\n'.join(f"[{beat.get('priority', 'important').upper()}] {beat['event']} — "
                        f"Why: {beat.get('why', '')} "
                        f"{'Suggested' if beat.get('priority') == 'supporting' else 'Required'} visual focus: "
                        f"{beat.get('visual_focus', '')}"
                        for beat in relevant))
