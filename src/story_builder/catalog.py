"""Story templates: finding them, checking them, and reading their prompts.

Each folder in ``story_templates`` is one template. Files are read again when
they change, so an edited prompt is used by the next job. A story keeps a copy
of the definition it was started with, so changing a template's shape never
breaks a story that already exists. See ``story_templates/README.md``.
"""
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
import re
import tomllib

from .models import PLOT_SIZES
from .structure import Shape

ROOT = Path(__file__).parent / 'story_templates'
DEFAULT = 'classic'
PROMPTS = {'sort': 'Sorting notes', 'suggest': 'Suggestions', 'draft': 'Drafting', 'plan_season': 'Planning the season',
           'plan_part': 'Planning one episode', 'summary': 'Summing up an episode', 'check': 'Checking continuity', 'script': 'Writing a script'}
ALWAYS = ('sort', 'suggest', 'draft')
SIZES = {'count': '{}s', 'minutes': 'Minutes in each', 'scenes': 'Scenes in each'}
MAX_WORDS = 5_000  # For one beat or scene.
_FIELD = re.compile(r'\{\{(\w*)\}\}')
_FILLED = {'fields', 'parts', 'minutes', 'part'}
_SCRIPT = {'silent': (0, 90), 'action': (1, 60), 'picture': (1, 120), 'asides': (0, 50)}  # Settings in script.toml and their limits.
_EXTRA = {'comedy': ', in a comedy', 'script': ', from scripts'}


class TemplateError(ValueError):
    """A template file has a mistake. The text names the file and what to fix."""


@dataclass(frozen=True)
class Prompt:
    name: str
    label: str
    path: Path
    shared: bool
    text: str

    @property
    def file(self):
        return f'src/story_builder/story_templates/{self.path.relative_to(ROOT)}'


@dataclass(frozen=True)
class Template:
    key: str
    name: str
    version: int
    description: str
    definition: dict
    limits: dict  # Size name to (least, most), empty if nothing can be chosen.
    prompts: dict
    script: dict | None = None  # Set if scenes are written as film scripts. Read afresh, for stories already started too.

    @property
    def sizes(self):
        """What the person can choose: (name, label, usual, least, most)."""
        part = self.definition['part']
        return [(name, SIZES[name].format(part['word']), part[name], *self.limits[name])
                for name in SIZES if name in self.limits]


# Reading files

_loaded = {}


def _signature(folder):
    """Names, times, and sizes of every file this template can use."""
    files = sorted((*folder.rglob('*.toml'), *folder.rglob('*.md'), *(ROOT / 'shared').rglob('*.md')))
    return tuple((str(path), stat.st_mtime_ns, stat.st_size) for path in files for stat in (path.stat(),))


def load(key):
    folder = ROOT / key
    if not re.fullmatch(r'[a-z0-9_]+', key or '') or key == 'shared' or not (folder / 'template.toml').is_file():
        raise TemplateError(f'There is no story template called “{key}”.')
    signature = _signature(folder)
    found = _loaded.get((ROOT, key))
    if not found or found[0] != signature:
        found = _loaded[ROOT, key] = signature, _read(key, folder)
    return found[1]


def available():
    """Every template, and a message for each one that can’t be used."""
    good, bad = [], []
    for path in sorted(ROOT.glob('*/template.toml'), key=lambda path: (path.parent.name != DEFAULT, path)):
        try:
            good.append(load(path.parent.name))
        except TemplateError as error:
            bad.append(str(error))
    return good, bad


def _read(key, folder):
    path = folder / 'template.toml'
    name = f'{key}/template.toml'
    try:
        found = tomllib.loads(path.read_text(encoding='utf-8'))
    except (ValueError, OSError) as error:
        raise TemplateError(f'{name} can’t be read: {error}') from error
    _check(name, found)
    limits = found['part'].pop('limits', {})
    script = _script(key)
    prompts = {step: _prompt(key, step) for step in (*ALWAYS, *found['steps'], *(('script',) if script else ()))}
    if found.get('scene', {}).get('comedy'):  # What a comedy is told as well, for the steps that have a file for it.
        prompts |= {extra: _prompt(key, extra) for step in list(prompts) for extra in (f'{step}_comedy',)
                    if (folder / 'prompts' / f'{extra}.md').is_file()}
    if script:  # And what the steps that read a draft are told when it is a script.
        prompts |= {extra: _prompt(key, extra) for step in found['steps'] for extra in (f'{step}_script',)
                    if (folder / 'prompts' / f'{extra}.md').is_file()}
    about = {field: found.pop(field) for field in ('name', 'version', 'description')}
    template = Template(key, definition=found, limits=limits, prompts=prompts, script=script, **about)
    try:
        _check_shape(name, Shape(sized(template)))
    except (KeyError, TypeError) as error:
        raise TemplateError(f'{name}: something is missing or misspelled: {error}') from error
    return template


def _prompt(key, step):
    own, shared = ROOT / key / 'prompts' / f'{step}.md', ROOT / 'shared' / 'prompts' / f'{step}.md'
    path = own if own.is_file() else shared
    if not path.is_file():
        raise TemplateError(f'{key}/prompts/{step}.md is missing, and there is no shared one to use instead.')
    text = path.read_text(encoding='utf-8').replace('\r\n', '\n').strip()
    name = path.relative_to(ROOT)
    if not text:
        raise TemplateError(f'{name} is empty.')
    unknown = set(_FIELD.findall(text)) - _FILLED - ({*_SCRIPT, 'clean'} if step.startswith('script') else set())
    if unknown:
        raise TemplateError(f'{name} uses {{{{{sorted(unknown)[0]}}}}}, which isn’t something that can be filled in.')
    if step == 'sort' and '{{fields}}' not in text:
        raise TemplateError(f'{name} needs {{{{fields}}}} where the list of parts belongs.')
    plain, _, extra = step.rpartition('_')
    plain = plain if extra in _EXTRA and plain else step
    return Prompt(step, PROMPTS[plain] + (_EXTRA[extra] if plain != step else ''), path, path == shared, text)


def _script(key):
    """How this template's scripts are measured, or None if its scenes are written as prose."""
    path, name = ROOT / key / 'script.toml', f'{key}/script.toml'
    if not path.is_file():
        return None
    try:
        found = tomllib.loads(path.read_text(encoding='utf-8'))
    except (ValueError, OSError) as error:
        raise TemplateError(f'{name} can’t be read: {error}') from error
    if set(found) != {*_SCRIPT, 'worker', 'clean'} or type(found['worker']) is not int or type(found['clean']) is not bool:
        raise TemplateError(f'{name} needs worker, {", ".join(_SCRIPT)}, and clean, and nothing else.')
    for field, (least, most) in _SCRIPT.items():
        if type(found[field]) is not int or not least <= found[field] <= most:
            raise TemplateError(f'{name}: {field} must be a whole number from {least} to {most}.')
    return found


def script(key):
    return load(key).script


def plot(key):
    """How this template measures plot, or None. It has its own file, so a service running older code can ignore it."""
    path, name = ROOT / key / 'plot.toml', f'{key}/plot.toml'
    if not path.is_file():
        return None
    try:
        found = tomllib.loads(path.read_text(encoding='utf-8'))
    except (ValueError, OSError) as error:
        raise TemplateError(f'{name} can’t be read: {error}') from error
    for table, fields in _PLOT.items():
        values = found.get(table)
        if not isinstance(values, dict) or set(values) != set(fields) or not all(
                type(value) in (int, float) and 0 < value < 1000 for value in values.values()):
            raise TemplateError(f'{name}: [{table}] needs {", ".join(fields)}, each a number more than zero.')
    if found['bands']['thin'] >= found['bands']['overstuffed'] or found['bands']['lopsided'] > 50:
        raise TemplateError(f'{name}: thin must be less than overstuffed, and lopsided at most 50.')
    return found


# Checking a definition

_PLOT = {'minutes': PLOT_SIZES, 'bands': ('thin', 'overstuffed', 'lopsided')}

_TEXT, _WHOLE, _LIST, _TABLE, _YES = str, int, list, dict, bool
_FIELDS = {
    '': ({'name': _TEXT, 'version': _WHOLE, 'worker': _WHOLE, 'description': _TEXT, 'words_per_minute': _WHOLE,
          'memory': _TEXT, 'steps': _LIST, 'part': _TABLE, 'draft': _TABLE, 'questions': _TABLE, 'tabs': _LIST,
          'sections': _TABLE, 'slots': _LIST},
         {'beats': _LIST, 'part_slots': _LIST, 'scene': _TABLE, 'mirrors': _LIST}),
    'part': ({'word': _TEXT}, {'names': _LIST, 'count': _WHOLE, 'minutes': _WHOLE, 'scenes': _WHOLE, 'limits': _TABLE}),
    'draft': ({'intro': _TEXT, 'cost_first': _YES}, {'all': _TEXT}),
    'questions': ({'foundations': _LIST, 'turning_points': _LIST, 'then': _LIST, 'turning_points_label': _TEXT}, {}),
    'tabs': ({'name': _TEXT, 'title': _TEXT}, {'sections': _LIST, 'parts': _YES}),
    'sections': ({'title': _TEXT}, {'label': _TEXT, 'add': _TEXT, 'sort': _TEXT, 'role': _TEXT}),
    'slots': ({'key': _TEXT, 'label': _TEXT, 'section': _TEXT, 'question': _TEXT, 'hint': _TEXT},
              {'named': _YES, 'asked': _YES}),
    'beats': ({'key': _TEXT, 'label': _TEXT, 'part': _WHOLE, 'words': _WHOLE, 'question': _TEXT, 'hint': _TEXT},
              {'inside': _TEXT, 'asked': _YES}),
    'part_slots': ({'key': _TEXT, 'label': _TEXT, 'question': _TEXT, 'hint': _TEXT},
                   {'asked': _YES, 'after_draft': _YES}),
    'scene': ({'label': _TEXT, 'question': _TEXT, 'hint': _TEXT}, {'asked': _YES, 'told_from': _YES, 'comedy': _TEXT, 'lines': _TEXT}),
    'mirrors': ({'key': _TEXT, 'source': _TEXT, 'target': _TEXT, 'question': _TEXT, 'hint': _TEXT}, {}),
}
_NEEDS = {'plan_season': ('title', 'purpose', 'outline'), 'plan_part': ('title', 'outline'),
          'summary': ('summary', 'facts'), 'check': ()}
_KINDS = {str: 'text in quotes', int: 'a whole number', list: 'a list', dict: 'a table', bool: 'true or false'}


def _fields(name, place, values, kind):
    needed, optional = _FIELDS[kind]
    if not isinstance(values, dict):
        raise TemplateError(f'{name}: {place} must be a table.')
    for field in needed:
        if field not in values:
            raise TemplateError(f'{name}: {place} needs {field}.')
    for field, value in values.items():
        expected = needed.get(field) or optional.get(field)
        if expected is None:
            raise TemplateError(f'{name}: {place} has {field}, which isn’t a setting. Check the spelling.')
        if type(value) is not expected or value == '':
            raise TemplateError(f'{name}: {field} in {place} must be {_KINDS[expected]}.')


def _check(name, found):
    _fields(name, 'the template', found, '')
    for table in ('part', 'draft', 'questions', 'scene'):
        if table in found:
            _fields(name, f'[{table}]', found[table], table)
    for table in ('tabs', 'slots', 'beats', 'part_slots', 'mirrors'):
        for position, row in enumerate(found.get(table, ()), 1):
            _fields(name, f'[[{table}]] number {position}', row, table)
    for key, section in found['sections'].items():
        _fields(name, f'[sections.{key}]', section, 'sections')
        if section.get('add') and not (section.get('label') and section.get('sort')):
            raise TemplateError(f'{name}: [sections.{key}] can be added to, so it needs label and sort too.')
        if section.get('role', 'open') not in ('setup', 'joke', 'open'):
            raise TemplateError(f'{name}: role in [sections.{key}] must be "setup", "joke", or "open".')
    part = found['part']
    if ('names' in part) == ('count' in part):
        raise TemplateError(f'{name}: [part] needs either names, for a fixed number, or count.')
    if 'count' in part and not ('minutes' in part and 'scenes' in part and 'scene' in found and 'part_slots' in found):
        raise TemplateError(f'{name}: a [part] with count also needs minutes, scenes, [scene], and [[part_slots]].')
    if 'names' in part and (not found.get('beats') or found['steps']):
        raise TemplateError(f'{name}: a [part] with names needs [[beats]], and can’t have steps.')
    if found['memory'] not in ('full', 'summaries'):
        raise TemplateError(f'{name}: memory must be "full" or "summaries".')
    if found['words_per_minute'] < 1:
        raise TemplateError(f'{name}: words_per_minute must be more than zero.')
    for step in found['steps']:
        if step not in _NEEDS:
            raise TemplateError(f'{name}: steps has “{step}”. It can have {", ".join(_NEEDS)}.')
        missing = set(_NEEDS[step]) - {slot['key'] for slot in found['part_slots']}
        if missing:
            raise TemplateError(f'{name}: the step {step} needs [[part_slots]] called {", ".join(sorted(missing))}.')
    for field, limits in part.get('limits', {}).items():
        if field not in SIZES or not isinstance(limits, list) or len(limits) != 2 or not all(
                type(value) is int for value in limits) or not 1 <= limits[0] <= part.get(field, 0) <= limits[1]:
            raise TemplateError(f'{name}: {field} in [part.limits] must be two whole numbers with the usual size between them.')


def _check_shape(name, shape):
    refs, keys = set(shape.fixed_refs()), [*(slot.key for slot in shape.slots), *(beat.key for beat in shape.beats)]
    repeated = sorted({key for key in keys if keys.count(key) > 1})
    if repeated:
        raise TemplateError(f'{name}: the key “{repeated[0]}” is used more than once.')
    wrong = [ref for ref in (*shape.foundations, *shape.turning_points, *shape.then) if ref not in refs]
    wrong += [ref for mirror in shape.mirrors for ref in (mirror.source, mirror.target) if ref not in refs]
    if wrong:
        raise TemplateError(f'{name}: “{wrong[0]}” doesn’t match any slot or beat. '
                            'Write it as entry:<key> or beat:<key>.')
    if bool(shape.comedy) != bool(shape.joke_section) or shape.comedy and shape.comedy not in refs:
        raise TemplateError(f'{name}: comedy in [scene] must be entry:<key> for a slot, and goes with a section whose '
                            'role is "joke".')
    if shape.lines and shape.lines not in shape.sections:
        raise TemplateError(f'{name}: lines in [scene] is “{shape.lines}”, which isn’t a section.')
    for slot in shape.slots:
        if slot.part is None and slot.section not in shape.sections:
            raise TemplateError(f'{name}: the slot “{slot.key}” is in “{slot.section}”, which isn’t a section.')
    for tab in shape.tabs:
        for section in tab.sections:
            if section not in shape.sections:
                raise TemplateError(f'{name}: the tab “{tab.name}” shows “{section}”, which isn’t a section.')
    shown = [section for tab in shape.tabs for section in tab.sections]
    if sorted(shown) != sorted(shape.sections) or sum(tab.parts for tab in shape.tabs) != 1:
        raise TemplateError(f'{name}: every section must be on exactly one tab, and one tab must have parts = true.')
    if any(tab.name == 'draft' for tab in shape.tabs):
        raise TemplateError(f'{name}: the tab name “draft” is taken.')
    for beat in shape.beats:
        if beat.chapter not in shape.parts or not 1 <= beat.words <= MAX_WORDS:
            raise TemplateError(f'{name}: the beat “{beat.key}” needs a part that exists and 1 to {MAX_WORDS:,} words.')
        if beat.inside and (beat.inside not in shape.beat or shape.beat[beat.inside].inside):
            raise TemplateError(f'{name}: the beat “{beat.key}” is inside “{beat.inside}”, which can’t hold it.')
    for number in shape.parts:
        if not shape.in_part(number):
            raise TemplateError(f'{name}: part {number} has no beats.')


# Using a template

def sized(template, chosen=None):
    """A copy of the definition for one story, with the sizes the person chose.

    ``scenes`` becomes a list with one number per part, so a part can have more or fewer.
    """
    definition, part = deepcopy(template.definition), template.definition['part']
    if 'count' not in part:
        return definition
    sizes = {name: part[name] for name in SIZES}
    for name, label, _, least, most in template.sizes:
        value = (chosen or {}).get(name)
        if value is None:
            continue
        if type(value) is not int or not least <= value <= most:
            raise TemplateError(f'{label} must be a whole number from {least} to {most}.')
        sizes[name] = value
    if sizes['minutes'] * definition['words_per_minute'] / sizes['scenes'] > MAX_WORDS:
        raise TemplateError(f'That makes each scene longer than {MAX_WORDS:,} words. Choose more scenes or fewer minutes.')
    definition['part'].update(count=sizes['count'], minutes=sizes['minutes'], scenes=[sizes['scenes']] * sizes['count'])
    return definition


def _shaped(key, definition):
    shape = Shape(definition)
    shape.script = script(key)
    return shape


def structure(key, chosen=None):
    return _shaped(key, sized(load(key), chosen))


def of(story):
    """The shape of this story, built once for as long as the story is in memory."""
    definition = story.structure
    built = story.__dict__.get('_shape')
    if built is None or built[0] is not definition:
        key = story.template or DEFAULT
        try:
            shape = _shaped(key, definition) if definition else structure(key)
        except TemplateError:
            if not definition:
                raise
            shape = Shape(definition)  # The page says what is wrong with the template, and the story still opens.
        built = definition, shape
        story.__dict__['_shape'] = built
    return built[1]


def fields(shape):
    lines = [f'{ref} ({item.label}): {item.question}' for ref in shape.sortable() for item in (shape.definition(ref),)]
    return '\n'.join(lines + [f'new:{key}: {section.sort}' for key, section in shape.free.items()])


def prompt(key, name, shape):
    """The instructions for one kind of request, as the file says now."""
    filled = {'fields': fields(shape) if name == 'sort' else '', 'parts': str(len(shape.parts)),
              'minutes': str(shape.minutes or ''), 'part': shape.word.lower()}
    if shape.script:
        from .script import CLEAN
        filled |= {**{field: str(shape.script[field]) for field in _SCRIPT}, 'clean': CLEAN.strip() if shape.script['clean'] else ''}
    return _FIELD.sub(lambda match: filled[match[1]], load(key).prompts[name].text)
