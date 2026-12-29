"""Film scripts: what a scene's script holds, how the model is asked for one, and the checks that need no model.

A template with a ``script.toml`` has its scenes written as scripts instead of
prose. A script is a list of elements: actions, lines, sounds, and pauses. It is
kept with its version, beside a plain reading copy in the version's text, which
is what later scenes, the summary, and the continuity check are sent.
"""
from copy import deepcopy
import hashlib
import json
import re

from . import catalog, comedy, intake

KIND = 'script'
MODES = {'on_screen': 'on screen', 'off_screen': 'off screen', 'voice_over': 'voice-over', 'aside': 'aside'}
KINDS = {'action': 'Action', 'line': 'Line', 'sound': 'Sound', 'pause': 'Pause'}
FRAMINGS = ('close_up', 'portrait', 'medium_shot', 'full_body', 'wide_shot', 'establishing_shot', 'overhead', 'low_angle',
            'high_angle')
POSES = ('floating', 'flying', 'kneeling', 'leaning', 'lying_down', 'running', 'sitting', 'standing', 'swimming', 'walking')
PLACES = {'interior': 'INT.', 'exterior': 'EXT.'}
TIMES = ('predawn', 'dawn', 'morning', 'day', 'afternoon', 'dusk', 'evening', 'night')
LIGHT = {'direction': ('backlit', 'frontal', 'side', 'three_quarter', 'top', 'underlit'),
         'source': ('ambient', 'artificial', 'candlelight', 'natural', 'spotlight', 'sunlight', 'theatrical'),
         'quality': ('dappled', 'dim', 'dramatic', 'harsh', 'low_key', 'moody', 'natural', 'soft')}
NARRATOR = 'Narrator'
MAX_ELEMENTS, MAX_TEXT, MAX_SECONDS = 120, 1_500, 60
LAST_STEP = 15  # Seconds a scene may go on after its last step has begun.
MAX_OWN = 8_000  # Characters of the person's own version of a scene.
CLEAN = '\nNo swearing in anything said, seen or written, mild or disguised words included, and nobody is seen undressed.'
_SWEARING = re.compile(r'\b(?:god)?damn(?:ed|it)?\b|\bhell\b|\bcrap(?:py)?\b|\b(?:bull)?shit\w*|\bf+u+ck\w*|\bbitch\w*|\bbastards?\b'
                       r'|\b(?:jack|dumb)?ass(?:es|holes?)?\b|\bpiss\w*|\bbollocks\b|\bnaked\b|\bnud(?:e|ity)\b|\btopless\b|\bundressed\b',
                       re.IGNORECASE)
# Words a character who is always fair wouldn't use: hiding something, gloating, or telling people too late.
_UNFAIR = re.compile(r'none of your (?:business|concern)|not (?:obliged|required|allowed) to (?:say|tell)|(?:won|can)[’\']t tell you why'
                     r'|you (?:should|could|might) have (?:asked|read|thought)|too late (?:now|for)|would have (?:needed|cost|been|taken|required) (?:less|cheaper|easier)'
                     r'|nice try|foolish|\bfools?\b|\bidiots?\b|\bstupid\b|\bpathetic\b|I lied|trick(?:ed)? you|serves you right|\bha(?:,? ha)+\b',
                     re.IGNORECASE)
_STEP = re.compile(r'(?<=[.!?”])\s+(?=[A-Z“])')
_STOP = re.compile(r'(?:hard |smash )?(?:cut|end|blackout|fade out)(?: to black| there| here)?\.?', re.IGNORECASE)  # Says where to stop, which isn't shown.
_QUOTED = re.compile(r'“([^”]+)”')
_NAME = re.compile(r'\b[A-Z][\w’\']+(?: [A-Z][\w’\']+){2,}')


# Which versions count

def current(story, beat):
    """The newest version of a scene in the form this story is written in, or None.

    Prose from before a season was written as scripts stays in its versions, but the scene still needs its script.
    """
    draft = beat.drafts[-1] if beat.drafts and beat.drafts[-1].text else None
    if draft and settings(story) and draft.script is None:
        return None
    return draft


def settings(story):
    return getattr(catalog.of(story), 'script', None)


def token(draft):
    """Names one state of a scene, so an edit made from an old copy is noticed."""
    if draft is None:
        return ''
    return hashlib.sha256(json.dumps([draft.number, draft.script], sort_keys=True).encode()).hexdigest()[:16]


# What is asked for

def _one(*values):
    return {'type': 'string', 'enum': list(values)}


def _object(**properties):
    return {'type': 'object', 'additionalProperties': False, 'required': list(properties), 'properties': properties}


def _list(item):
    return {'type': 'array', 'items': item}


_TEXT, _WHOLE = {'type': 'string'}, {'type': 'integer'}
_COVERS = {'covers': _list(_WHOLE)}
SCHEMA = _object(
    heading=_object(place=_TEXT, inside=_one(*PLACES), time=_one(*TIMES)), set=_TEXT,
    light=_object(**{name: _one(*values) for name, values in LIGHT.items()}), props=_list(_TEXT),
    wears=_list(_object(name=_TEXT, clothes=_TEXT)),
    elements=_list({'anyOf': [
        _object(kind=_one('action'), see=_TEXT, who=_list(_object(name=_TEXT, doing=_TEXT, pose=_one(*POSES))),
                framing=_one(*FRAMINGS), seconds=_WHOLE, gag={'type': 'boolean'}, **_COVERS, joke=_TEXT),
        _object(kind=_one('line'), speaker=_TEXT, mode=_one(*MODES), delivery=_TEXT, text=_TEXT, **_COVERS, joke=_TEXT),
        _object(kind=_one('sound'), see=_TEXT, **_COVERS),
        _object(kind=_one('pause'), seconds=_WHOLE, **_COVERS)]}),
    invented=_list(_TEXT))


def _plan(story, passage):
    beats = {beat.key: beat for beat in story.beats}
    return ' '.join(beats[beat.key].value for beat in passage.beats if beats[beat.key].value)


def steps_of(plan):
    """The plan one sentence at a time, so that each can be accounted for."""
    return [step.strip() for step in _STEP.split(plan) if step.strip() and not _STOP.fullmatch(step.strip())]


def _bare(name):
    return re.sub(r'^the\s+', '', ' '.join(name.split()), flags=re.IGNORECASE).casefold()


def _within(name, longer):
    """Whether one name is part of another, but not as its owner: “Bea” is in “Bea Marsh” and not in “Bea’s dog”."""
    return bool(re.search(rf'(?<!\w){re.escape(_bare(name))}(?![\w])(?![’\']s)', longer.casefold()))


def people(story):
    """What to call everyone: whoever tells a scene by that name, and every other character by their own."""
    found = list(dict.fromkeys(beat.told_from.strip() for beat in story.beats if beat.told_from.strip()))
    for entry in story.entries:
        name = entry.name.strip()
        if entry.section == catalog.of(story).lines and name and not any(_within(known, name) for known in found):
            found.append(name)
    return [*found, NARRATOR]


def seconds_wanted(story, passage):
    from . import writing
    return round(writing.target_words(story, passage) / catalog.of(story).words_per_minute * 60)


def _split(story, passage):
    """How many words of speech a scene has, and how many seconds without any."""
    wanted, shape = seconds_wanted(story, passage), catalog.of(story)
    quiet = round(wanted * shape.script['silent'] / 100)
    return round((wanted - quiet) / 60 * shape.words_per_minute), quiet


def _held(story, passage):
    """Names and phrases that belong to something kept back until after this scene."""
    from . import steps
    shape, found = catalog.of(story), set()
    for entry in story.entries:
        if steps.held_back(story, shape, entry, passage.beat.chapter, passage.key):
            role = shape.sections[entry.section].role if entry.section in shape.sections else ''
            text = entry.payoff if role == 'setup' else f'{entry.name}\n{entry.value}'
            found |= {phrase for phrase in _QUOTED.findall(text) if len(phrase.split()) > 1} | set(_NAME.findall(text))
            found |= {sentence for sentence in re.split(r'(?<=[.!?])\s+', text) if len(sentence.split()) > 4}
    return found


def _own_words(story, passage, held):
    """The person's own version of a scene: prose they wrote or edited here, or the part of their notes the plan quotes."""
    beat = next(beat for beat in story.beats if beat.key == passage.key)
    own = next((draft.text for draft in reversed(beat.drafts)
                if draft.text and draft.script is None and draft.origin == 'person'), '')
    if not own:
        notes, places = story.intake_text, []
        for phrase in _QUOTED.findall(_plan(story, passage)):
            quote = intake.find_quote(notes, phrase) if len(phrase.split()) > 2 else None
            if quote:
                places.append(notes.index(quote))
        if places and max(places) - min(places) < MAX_OWN - 2_000:
            own = notes[notes.rfind('\n\n', 0, max(0, min(places) - 700)) + 1:max(places) + 900]
            own = own[:own.rfind('\n') if '\n' in own[-600:] else None]
    kept = [piece for piece in own.split('\n') if not any(intake.find_quote(piece, phrase) for phrase in held)]
    return '\n'.join(kept).strip()[:MAX_OWN]


def request(story, passage, texts, invented):
    from . import writing
    found = json.loads(writing.request(story, passage, texts, invented))
    now, held = found['write_now'], _held(story, passage)
    now.pop('words')
    for scene in found.get('episode', {}).get('scenes', ()):
        scene['seconds'] = round(scene.pop('words') / catalog.of(story).words_per_minute * 60)
    own = _own_words(story, passage, held)
    wanted, (say, quiet) = seconds_wanted(story, passage), _split(story, passage)
    found['write_now'] = {**now, 'seconds': wanted, 'words_to_say': say, 'seconds_without_speech': quiet, 'people': people(story),
                          'steps': [{'step': number, 'plan': step} for number, step in enumerate(steps_of(_plan(story, passage)), 1)],
                          **({'own_words': own} if own else {})}
    return json.dumps(found, ensure_ascii=False)


def again(prompt, script, found):
    """The same request with the last version and what the checks found in it, for one correction."""
    return json.dumps({**json.loads(prompt), 'last_version': script, 'problems': [problem['text'] for problem in found],
                       'correct_it': 'Return the whole scene again with these problems put right. '
                                     'Keep every element that isn’t mentioned. Change nothing else.'}, ensure_ascii=False)


# Reading a script

def _words(value, limit=MAX_TEXT):
    if not isinstance(value, str):
        raise intake.BadResult('A part of the script was not text.')
    return ' '.join(value.replace('\x00', '').split())[:limit]


def _chosen(value, allowed, usual):
    return value if value in allowed else usual


def _seconds(value):
    whole = isinstance(value, (int, float)) and not isinstance(value, bool) and value == value and abs(value) < 1e6
    return max(0, min(MAX_SECONDS, round(value))) if whole else 0


def element(record):
    """One element with the fields its kind has and no others."""
    if not isinstance(record, dict) or record.get('kind') not in KINDS:
        raise intake.BadResult('The script had something in it that isn’t an action, line, sound, or pause.')
    kind, covers = record['kind'], record.get('covers')
    found = {'kind': kind}
    if kind in ('action', 'sound'):
        found['see'] = _words(record.get('see'))
    if kind == 'action':
        who = [{'name': _words(row.get('name'), 200), 'doing': _words(row.get('doing', ''), 500),
                'pose': _chosen(row.get('pose'), POSES, 'standing')}
               for row in record.get('who') or () if isinstance(row, dict)]
        found |= {'who': [row for row in who if row['name']], 'framing': _chosen(record.get('framing'), FRAMINGS, 'medium_shot'),
                  'seconds': _seconds(record.get('seconds')), 'gag': record.get('gag') is True}
    if kind == 'line':
        speaker = _words(record.get('speaker'), 200)
        found |= {'speaker': speaker, 'mode': 'aside' if speaker == NARRATOR else _chosen(record.get('mode'), MODES, 'on_screen'),
                  'delivery': _words(record.get('delivery', ''), 300), 'text': _words(record.get('text')).strip('“”"').strip()}
    if kind == 'pause':
        found['seconds'] = max(1, _seconds(record.get('seconds')))
    if not found.get('see', found.get('text', 'x')) or kind == 'line' and not found['speaker']:
        raise intake.BadResult('An element of the script was empty.')
    found['covers'] = [step for step in covers if type(step) is int] if isinstance(covers, list) else []
    if kind in ('action', 'line') and isinstance(record.get('joke'), str) and record['joke'].strip():
        found['joke'] = _words(record['joke'], 200)
    if record.get('yours') is True:
        found['yours'] = True
    return found


def tidy(record):
    """A whole script with every field present and in its place, or BadResult."""
    heading, light = (record.get(name) if isinstance(record.get(name), dict) else {} for name in ('heading', 'light'))
    rows = record.get('elements')
    if not isinstance(rows, list) or len(rows) > MAX_ELEMENTS:
        raise intake.BadResult('The script had no usable list of elements.')
    wears = {}
    for row in record.get('wears') or ():
        if isinstance(row, dict) and _words(row.get('name', '')):
            wears.setdefault(_words(row['name'], 200), _words(row.get('clothes', ''), 500))
    return {'heading': {'place': _words(heading.get('place', ''), 200), 'inside': _chosen(heading.get('inside'), PLACES, 'interior'),
                        'time': _chosen(heading.get('time'), TIMES, 'day')},
            'set': _words(record.get('set', '')),
            'light': {name: _chosen(light.get(name), values, usual) for (name, values), usual in
                      zip(LIGHT.items(), ('side', 'natural', 'soft'))},
            'props': [_words(prop, 200) for prop in record.get('props') or () if isinstance(prop, str) and prop.strip()][:40],
            'wears': [{'name': name, 'clothes': clothes} for name, clothes in wears.items()],
            'elements': [element(row) for row in rows]}


def read(text):
    """The model's answer as (script, what it made up)."""
    from . import writing
    found = intake.parse_object(text)
    script, invented = tidy(found), found.get('invented')
    if not isinstance(invented, list) or not all(isinstance(item, str) for item in invented):
        raise intake.BadResult('The list of made-up details was missing.')
    if len(script['elements']) < 2 or not script['heading']['place']:
        raise intake.BadResult('The script was empty.')
    seen = set()
    for row in script['elements']:
        row.pop('yours', None)
        if row['kind'] == 'action':
            seen = {_bare(one['name']) for one in row['who']}
        elif row.get('mode') == 'on_screen' and _bare(row['speaker']) not in seen:
            row['mode'] = 'off_screen'  # Nobody in the picture has a mouth to move for it.
    return script, list(dict.fromkeys(' '.join(item.split())[:300] for item in invented if item.strip()))[:writing.MAX_INVENTED]


def blank():
    """What a person starts from when they write a scene themselves."""
    return tidy({'heading': {'place': 'Somewhere'}, 'elements': []})


# Reading it back

def words_of(value):
    return value.replace('_', ' ')


def slug(script):
    heading = script['heading']
    return f"{PLACES[heading['inside']]} {heading['place']}, {heading['time']}"


def readable_element(row):
    if row['kind'] == 'action':
        who = '; '.join(f"{one['name']}, {words_of(one['pose'])}: {one['doing']}" for one in row['who'])
        time = f"{row['seconds']} s" if row['seconds'] else 'under the lines'
        return f"[{words_of(row['framing'])}, {time}] {row['see']}" + (f' ({who})' if who else '')
    if row['kind'] == 'line':
        how = ', '.join(filter(None, (MODES[row['mode']], row['delivery'])))
        return f"{row['speaker']} ({how}): {row['text']}"
    return f"[Sound: {row['see']}]" if row['kind'] == 'sound' else f"[Pause, {row['seconds']} s]"


def readable(script):
    """The script as plain text."""
    light = script['light']
    lines = [slug(script)]
    if script['set']:
        lines.append(f"Set: {script['set']}")
    lines.append(f"Light: {words_of(light['quality'])} {words_of(light['source'])} light, {words_of(light['direction'])}.")
    if script['props']:
        lines.append(f"Props: {', '.join(script['props'])}.")
    lines += [f"{row['name']} wears: {row['clothes']}" for row in script['wears']]
    blocks = ['\n'.join(lines)]
    return '\n\n'.join([*blocks, *map(readable_element, script['elements'])])


def spoken(script):
    """Only the words that are said, a line to a paragraph."""
    return '\n\n'.join(row['text'] for row in script['elements'] if row['kind'] == 'line')


def lasts(row, rate):
    """How long an element takes, in seconds. ``rate`` is words a minute."""
    return len(row['text'].split()) / rate * 60 if row['kind'] == 'line' else row.get('seconds', 0)


def timing(script, rate):
    """Seconds in all, and how many of them have nobody speaking."""
    silent = sum(lasts(row, rate) for row in script['elements'] if row['kind'] != 'line')
    return silent + sum(lasts(row, rate) for row in script['elements'] if row['kind'] == 'line'), silent


# Checks that need no model

def _has(text, phrase):
    """Whether some words are in a text, whatever punctuation they end with there."""
    return intake.find_quote(text, phrase.strip(' .,;:!?…'))


def _find(rows, phrase):
    """Where a phrase is said, by position."""
    return [position for position, row in enumerate(rows) if row['kind'] == 'line' and _has(row['text'], phrase)]


def _visible(script):
    """Every piece of text in a script, with the position of its element or None."""
    yield None, ' '.join([script['heading']['place'], script['set'], *script['props'],
                          *(row['clothes'] for row in script['wears'])])
    for position, row in enumerate(script['elements']):
        yield position, ' '.join([row.get('see', ''), row.get('text', ''), row.get('delivery', ''),
                                  *(one['doing'] for one in row.get('who', ()))])


def _always_fair(story):
    """Characters the person has said are always fair or ethical."""
    rules = [entry.value for entry in story.entries if entry.state == 'yours'
             and re.search(r'\balways\b|\b_always_\b', entry.value, re.IGNORECASE) and re.search(r'\bfair|\bethical|\bhonest', entry.value, re.IGNORECASE)]
    return {name for name in people(story) if any(_within(name, rule) for rule in rules)}


def _short(text, length=70):
    return text if len(text) <= length else text[:length].rsplit(' ', 1)[0] + '…'


def problems(story, passage, script):
    """What is wrong with a scene's script, as {kind, text, at}. ``at`` is the position of the element, or None."""
    from . import writing
    shape, limits, rows, found = catalog.of(story), settings(story), script['elements'], []
    beat = next(beat for beat in story.beats if beat.key == passage.key)
    plan, rate, wanted = _plan(story, passage), shape.words_per_minute, seconds_wanted(story, passage)

    def add(kind, text, at=None):
        found.append({'kind': kind, 'text': text, 'at': at})

    total, silent = timing(script, rate)
    if not rows:
        return [{'kind': 'length', 'text': 'Nothing happens in this scene yet.', 'at': None}]
    say, quiet = _split(story, passage)
    now = sum(len(row['text'].split()) for row in rows if row['kind'] == 'line')

    def differ(have, want, unit):
        return f'{abs(want - have):.0f} {"more" if want > have else "fewer"} {unit}' if abs(want - have) > .1 * want else ''
    needs = ' and '.join(filter(None, (differ(now, say, 'words of speech'), differ(silent, quiet, 'seconds without speech'))))
    if not 0.85 * wanted <= total <= 1.1 * wanted:
        add('length', f'It runs {total:.0f} seconds, and the scene has {wanted}. It needs {needs}, '
                      'within what the plan’s steps already do, and nothing after the last one.')
    share = 100 * silent / total if total else 0
    if abs(share - limits['silent']) > 12:
        add('silence', f'Nobody speaks for {share:.0f}% of it. It should be about {limits["silent"]}%, so it needs {needs}.')

    # Pictures
    if rows[0]['kind'] == 'line' or rows[0]['kind'] == 'pause':
        add('picture', 'It has to start with an action, so there is something to see.', 0)
    shown, since, cuts = None, 0.0, []
    for position, row in enumerate([*rows, {'kind': 'action', 'seconds': 0}]):
        if row['kind'] == 'action':
            if cuts:
                places = ', and another before '.join(f'“{_short(readable_element(rows[cut]), 60)}”' for cut in cuts)
                add('picture', f'The picture “{_short(rows[shown]["see"])}” stays up too long. It can stay for {limits["picture"]} seconds. '
                               f'Put a new action before {places}.', shown)
            shown, since, cuts = position, 0.0, []
            if row['seconds'] > limits['action']:
                add('picture', f'The action “{_short(row["see"])}” runs {row["seconds"]} seconds with nobody speaking. '
                               f'The most is {limits["action"]}.', position)
        elif since and shown is not None and since + lasts(row, rate) > limits['picture'] + 1:
            cuts, since = [*cuts, position], 0.0
        since += lasts(row, rate)

    # Who speaks, who is seen, and in what
    known = {_bare(name) for name in people(story)}
    around = f'{plan} {beat.gag} ' + ' '.join(link.note for link in beat.links)

    def unknown(name):
        return _bare(name) not in known and not any(
            len(word) > 3 and re.search(rf'\b{re.escape(word)}', around, re.IGNORECASE) for word in re.findall(r'\w+', _bare(name)))
    dressed, named, bare = {_bare(row['name']) for row in script['wears'] if row['clothes']}, set(), set()
    for position, row in enumerate(rows):
        for name in [row['speaker']] if row['kind'] == 'line' else [one['name'] for one in row.get('who', ())]:
            if unknown(name) and name not in named:
                named.add(name)
                add('name', f'“{name}” isn’t one of the characters or in this scene’s plan. Use a name from the list.', position)
            if row['kind'] == 'action' and _bare(name) not in dressed and name not in bare:
                bare.add(name)
                add('clothes', f'It doesn’t say what {name} has on. Add it to what everyone wears.', position)
    asides = [position for position, row in enumerate(rows) if row.get('mode') == 'aside']
    for position in asides:
        if rows[position]['speaker'] != NARRATOR:
            add('name', f'An aside belongs to the {NARRATOR}, not to {rows[position]["speaker"]}.', position)
    if len(asides) > limits['asides']:
        add('aside', f'It has {len(asides)} asides. The most is {limits["asides"]}.', asides[limits['asides']])

    # Words that have to be there, and words that can't be
    for phrase in dict.fromkeys(_QUOTED.findall(plan)):
        said = _find(rows, phrase)
        if not said and not any(_has(text, phrase) for _, text in _visible(script)):
            add('words', f'The plan’s exact words “{phrase}” are missing.')
        elif len(said) > 1 and len(phrase.split()) > 2:
            add('words', f'“{phrase}” is said {len(said)} times. Say it once.', said[1])
    texts = {key: text for key, text in writing.texts(story).items() if key != beat.key}
    for row in writing.sample_lines(story, shape, beat, texts).get('sample_lines', ()):
        for line in row['lines']:
            for position in _find(rows, line['line']) if len(line['line'].split()) > 2 else ():
                if line.get('reserved'):
                    add('reserved', f'“{_short(line["line"])}” is saved for another scene.', position)
                elif line['used']:
                    add('reserved', f'“{_short(line["line"])}” has been said in another scene already.', position)
    for other in shape.passages:
        for phrase in _QUOTED.findall(_plan(story, other)) if other.key != passage.key else ():
            for position in _find(rows, phrase) if len(phrase.split()) > 3 and not _has(around, phrase) else ():
                add('reserved', f'“{_short(phrase)}” belongs to another scene.', position)
    secrets = [phrase for phrase in _held(story, passage) if not _has(around, phrase)]
    fair = {_bare(name) for name in _always_fair(story)}
    for position, text in _visible(script):
        for phrase in secrets:
            if _has(text, phrase):
                add('secret', f'“{_short(phrase)}” is still a secret here.', position)
        rude = _SWEARING.search(text) if limits['clean'] else None
        if rude:
            add('clean', f'“{rude[0]}” isn’t allowed. Say it another way.', position)
        row = rows[position] if position is not None else {}
        harsh = _UNFAIR.search(row.get('text', '')) if _bare(row.get('speaker', '')) in fair else None
        if harsh:
            add('fair', f'“{harsh[0]}” doesn’t sound fair, and {row["speaker"]} always is. It tells people what they need '
                        'to know, plainly and in time, and never mocks them.', position)

    # The plan, carried out and then over
    steps = steps_of(plan)
    done = {step for row in rows for step in row['covers']}
    for number, step in enumerate(steps, 1):
        if number not in done and not any(row.get('yours') for row in rows):
            add('plan', f'Nothing carries out step {number} of the plan: “{_short(step)}”')
    last = max((position for position, row in enumerate(rows) if row['covers']), default=len(rows) - 1)
    if last < len(rows) - 1 and not any(row.get('yours') for row in rows[last + 1:]):
        add('ending', 'It goes on after the plan’s last step. Cut everything after that.', last + 1)
    begun = next((position for position, row in enumerate(rows) if steps and len(steps) in row['covers']), None)
    if begun is not None and sum(lasts(row, rate) for row in rows[begun + 1:last + 1]) > LAST_STEP:
        add('ending', f'The plan’s last step, “{_short(steps[-1])}”, goes on too long. Stop soon after it.', begun)
    if beat.gag and comedy.on(story, shape):
        gags = [position for position, row in enumerate(rows) if row.get('gag')]
        if len(gags) != 1:
            add('gag', 'The visual gag needs one action of its own.' if not gags else 'Only one action can be the visual gag.',
                gags[1] if gags else None)
        elif not rows[gags[0]]['seconds']:
            add('gag', 'The visual gag has to be seen in silence, so give it its own seconds.', gags[0])
    return found


def weight(found):
    """How bad the problems are together. Timing is easy to put right by hand, and a story that goes wrong isn't."""
    return sum({'length': 1, 'silence': 1, 'picture': 1, 'ending': 6}.get(problem['kind'], 3) for problem in found)


# The person's changes

def changed(script, action, at=None, **values):
    """A copy of a script with one change made, marked as the person's."""
    found = deepcopy(script)
    rows = found['elements']
    if action == 'scene':
        found = tidy({**found, **values})
        found['elements'] = rows
        return found
    if at is None or not 0 <= at <= len(rows) - (action != 'add'):
        raise LookupError('No such element')
    if action == 'save':
        rows[at] = element({**rows[at], **values, 'yours': True})
    elif action == 'add':
        rows.insert(at, element({**values, 'yours': True}))
    elif action == 'delete':
        gone = rows.pop(at)
        if rows and gone['covers']:  # What it carried out was the person's to drop, so no check asks for it back.
            near = rows[min(at, len(rows) - 1) if at == 0 else at - 1]
            near['covers'] = sorted({*near['covers'], *gone['covers']})
    elif action in ('up', 'down'):
        to = at + (1 if action == 'down' else -1)
        if 0 <= to < len(rows):
            rows[at], rows[to] = rows[to], rows[at]
            rows[to]['yours'] = True
    else:
        raise LookupError('No such change')
    return found
