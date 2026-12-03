"""Source-only plot requirements shared by chapter planning and generation."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

from filelock import FileLock

OUTLINE_VERSION = 6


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
    return _identity({'narration': rows, 'director_guidance': load_director_guidance(chapter)})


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


def load_plot_outline(chapter):
    """Read the saved outline only while its narration anchors remain current."""
    path = _path(chapter)
    return (_read(path, _source_identity(chapter, narration(chapter))) or []) if path.is_file() else []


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
    rows = narration(chapter)
    if not rows:
        return []
    path = _path(chapter)
    guidance = load_director_guidance(chapter)
    identity = _identity({'narration': rows, 'director_guidance': guidance})
    def step(key, label, operation):
        return checkpoint(key, label, operation) if checkpoint else operation()
    path.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(path) + '.lock'):
        saved = _read(path, identity)
        if saved is not None:
            return saved
        if llm is None:
            from artifact_editor import llm
        if fits is None:
            from .director import context_fitter
            fits = context_fitter()
        from .plot_guardian import audit_depictions
        # Version 5 already has a complete source-grounded causal model. Audit
        # its depiction semantics without spending another full analysis pass.
        if path.is_file():
            legacy = json.loads(path.read_text(encoding='utf-8'))
            if legacy.get('version') == 5 and legacy.get('source_sha256') == identity:
                beats = step('outline:depiction', 'Audit narrated movement',
                             lambda: audit_depictions(llm, rows, legacy['beats'], fits))
                for beat in beats:
                    beat.pop('depiction', None)
                if load_director_guidance(chapter) != guidance:
                    raise ValueError('Director guidance changed during plot review; run the review again')
                _save_analysis(path, identity, beats, legacy['characters'], guidance)
                return beats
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
            'In baseball, "died at first" means the batter was retired as an out at first base; '
            'it never means death or injury. When successive phrases describe batters out at '
            'first, represent the necessary state as two outs, anchored to the phrase that '
            'establishes the second out. Do not make beats that imply dead or fallen players. '
            'For example, a batter striking out after a blow through the air must swing '
            'and miss. A pitch and a sad crowd alone would omit the payoff. Never list '
            'feared, promised or imagined outcomes as actual events. Read to the end '
            'before outlining. Later narration can reverse assumptions about whether '
            'a runner got on base or a character succeeded. Follow the stated outcome. '
            'Keep intermediate setbacks distinct from the final outcome. In baseball, '
            'the first and second strikes do not retire the batter. '
            'Give each beat the exact phrase ID of the line that establishes that beat. '
            'Anchor physical_action beats to the phrase that narrates the movement itself, '
            'never to a later phrase that only reports its result or aftermath. If a later '
            'phrase gives the outcome (for example, a runner is safe on a base after a hit), '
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
            + json.dumps({'title': chapter.title, 'director_guidance': guidance, 'narration': rows}, ensure_ascii=False)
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
                        lambda: analyze(llm, rows, result['beats'], fits, guidance))
        beats = step('outline:depiction', 'Audit narrated movement',
                     lambda: audit_depictions(llm, rows, analysis['beats'], fits))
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
        if load_director_guidance(chapter) != guidance:
            raise ValueError('Director guidance changed during plot review; run the review again')
        _save_analysis(path, identity, beats, analysis['characters'], guidance)
        return beats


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
        'Show required important/critical movement and its outcome visibly within this shot.'
        if animation else
        'Stage required important/critical movement in a legible pre-action starting pose.'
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
