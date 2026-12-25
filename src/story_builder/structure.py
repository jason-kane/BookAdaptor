"""The shape of a story: its parts, beats, named slots, and the questions that fill them.

A ``Shape`` is built from a template's definition (see ``catalog``). Plain data
with no database, Flask, or model imports. Items are addressed by a ``ref``:
``beat:<key>`` for a beat or scene, ``entry:<slot>`` for a named slot, and
``entry:<uuid>`` for a character, note, or thread the person adds.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Beat:
    key: str
    label: str
    chapter: int  # The part of the story it belongs to, which is one chapter of the book.
    words: int
    question: str
    hint: str
    inside: str | None = None  # It is told somewhere within this other beat; its words still count.
    short: str = ''  # A label for places where the part is already clear.
    asked: bool = True


@dataclass(frozen=True)
class Slot:
    key: str
    label: str
    section: str
    question: str
    hint: str
    named: bool = False
    part: int | None = None  # Set for a slot that every part has, such as an episode's purpose.
    role: str = ''  # What it is within its part.
    short: str = ''
    asked: bool = True
    after_draft: bool = False  # Written from the finished prose, not planned.


@dataclass(frozen=True)
class Mirror:
    """A later part that has to answer something established earlier."""
    key: str
    source: str
    target: str
    question: str
    hint: str


@dataclass(frozen=True)
class Section:
    key: str
    title: str
    label: str = ''
    add: str = ''  # Set if the person can add their own entries.
    sort: str = ''
    role: str = ''  # setup, joke, or open, which are handled apart when prose is written.


@dataclass(frozen=True)
class Tab:
    name: str
    title: str
    sections: tuple = ()
    parts: bool = False


@dataclass(frozen=True)
class Passage:
    """One stretch of prose: a beat, along with any beat that is told within it."""
    beat: Beat
    inner: tuple = ()

    @property
    def key(self):
        return self.beat.key

    @property
    def beats(self):
        return (*self.inner, self.beat)


def part_key(number, name):
    return f'part{number}_{name}'


class Shape:
    def __init__(self, definition):
        part, questions = definition['part'], definition['questions']
        self.words_per_minute = definition['words_per_minute']
        self.memory, self.worker = definition['memory'], definition['worker']
        self.steps = tuple(definition['steps'])
        self.draft = definition['draft']
        self.word = part['word']  # What one part is called: Chapter or Episode.
        self.repeats = 'count' in part
        # Whether each scene can say whose perspective it is told from.
        self.told_from = definition.get('scene', {}).get('told_from', False)
        # The slot that says how the comedy works. Until it or a joke is filled in, scenes have no jokes.
        self.comedy = definition.get('scene', {}).get('comedy', '')
        # The section whose entries can have sample lines of speech.
        self.lines = definition.get('scene', {}).get('lines', '')
        self.minutes = part.get('minutes')
        self.script = None  # Set by ``catalog`` if this template's scenes are written as film scripts now.
        count = part['count'] if self.repeats else len(part['names'])
        self.parts = {number: '' if self.repeats else part['names'][number - 1] for number in range(1, count + 1)}
        self.sections = {key: Section(key, **values) for key, values in definition['sections'].items()}
        self.joke_section = next((key for key, section in self.sections.items() if section.role == 'joke'), None)
        self.tabs = tuple(Tab(tab['name'], tab['title'], tuple(tab.get('sections', ())), tab.get('parts', False))
                          for tab in definition['tabs'])
        self.slots = tuple(Slot(**slot) for slot in definition['slots'])
        self.beats = tuple(Beat(**{('chapter' if name == 'part' else name): value for name, value in beat.items()})
                           for beat in definition.get('beats', ()))
        if self.repeats:
            for number in self.parts:
                self.slots += tuple(self._part_slot(number, slot) for slot in definition['part_slots'])
                self.beats += tuple(self._scene(number, scene, part['scenes'][number - 1], definition['scene'])
                                    for scene in range(1, part['scenes'][number - 1] + 1))
        self.mirrors = tuple(Mirror(**mirror) for mirror in definition.get('mirrors', ()))
        self.foundations, self.turning_points = tuple(questions['foundations']), tuple(questions['turning_points'])
        self.then, self.turning_points_label = tuple(questions['then']), questions['turning_points_label']
        self.beat = {beat.key: beat for beat in self.beats}
        self.slot = {slot.key: slot for slot in self.slots}
        self.passages = tuple(Passage(beat, tuple(inner for inner in self.beats if inner.inside == beat.key))
                              for beat in self.beats if not beat.inside)
        self.passage = {passage.key: passage for passage in self.passages}

    def _part_slot(self, number, slot):
        return Slot(key=part_key(number, slot['key']), label=f'{self.word} {number}: {slot["label"]}', section='part',
                    question=slot['question'].replace('{n}', str(number)),
                    hint=slot['hint'].replace('{n}', str(number)), part=number, role=slot['key'],
                    short=slot['label'], asked=slot.get('asked', True), after_draft=slot.get('after_draft', False))

    def _scene(self, number, scene, count, text):
        def fill(value):
            return value.replace('{n}', str(number)).replace('{s}', str(scene))
        total = self.minutes * self.words_per_minute
        words = total // count + (total % count if scene == count else 0)
        return Beat(key=part_key(number, f'scene{scene}'), label=f'{self.word} {number}, {fill(text["label"]).lower()}',
                    chapter=number, words=words, question=fill(text['question']), hint=fill(text['hint']),
                    short=fill(text['label']), asked=text.get('asked', False))

    @property
    def live(self):
        """The oldest live service that can keep this story's page up to date."""
        return max(self.worker, self.script['worker'] if self.script else 0)

    # Looking things up

    def fixed_refs(self):
        return tuple(f'entry:{slot.key}' for slot in self.slots) + tuple(f'beat:{beat.key}' for beat in self.beats)

    def sortable(self):
        """What the person's notes can be sorted into: the plan, but not scenes or what was drafted."""
        if not self.repeats:
            return self.fixed_refs()
        return tuple(f'entry:{slot.key}' for slot in self.slots if not slot.after_draft)

    def definition(self, ref):
        """Return the Beat or Slot behind a fixed ref, or None for a free entry."""
        kind, _, key = ref.partition(':')
        return {'beat': self.beat, 'entry': self.slot}.get(kind, {}).get(key)

    @property
    def free(self):
        return {key: section for key, section in self.sections.items() if section.add}

    def in_part(self, number):
        return tuple(passage for passage in self.passages if passage.beat.chapter == number)

    def part_slots(self, number):
        return tuple(slot for slot in self.slots if slot.part == number)

    def part_ref(self, number, role):
        return f'entry:{part_key(number, role)}'

    def has(self, step):
        return step in self.steps

    def part_words(self, targets):
        """Sum target words per part."""
        totals = dict.fromkeys(self.parts, 0)
        for beat in self.beats:
            totals[beat.chapter] += targets.get(beat.key, beat.words)
        return totals
