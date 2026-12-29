"""Choose the next question. Pure functions over plain values, so the order is easy to test."""
from dataclasses import dataclass, replace

CONTRADICTION, FOUNDATION, TURNING_POINT, MIRROR, REST = range(5)
GROUP_LABELS = {CONTRADICTION: 'Needs settling', FOUNDATION: 'Foundations', MIRROR: 'Echoes', REST: 'Filling in'}


@dataclass(frozen=True)
class Item:
    """The part of a beat or entry that decides whether something needs asking."""
    ref: str
    state: str = 'missing'
    value: str = ''
    revision: int = 0


@dataclass(frozen=True)
class Outcome:
    """What happened the last time a question was asked. Higher sequence is later."""
    key: str
    outcome: str
    sequence: int


@dataclass(frozen=True)
class Contradiction:
    key: str
    target: str
    proposal: str
    evidence: str | None
    sequence: int
    skipped: bool = False


@dataclass(frozen=True)
class Question:
    key: str
    group: int
    target: str
    text: str
    hint: str
    prefill: str = ''
    context_label: str = ''
    context: str = ''
    proposal: str = ''
    evidence: str | None = None
    skipped: bool = False
    group_label: str = ''


def _order(shape):
    """Every part that is asked about, in the order to ask once the first two groups are done."""
    refs = [*shape.then, *(f'beat:{beat.key}' for beat in shape.beats)]
    refs += [ref for slot in shape.slots for ref in (f'entry:{slot.key}',) if ref not in refs]
    return [ref for ref in refs if shape.definition(ref).asked]


def _latest(outcomes):
    latest = {}
    for outcome in sorted(outcomes, key=lambda item: item.sequence):
        latest[outcome.key] = outcome
    return latest


def open_questions(shape, items, outcomes=(), contradictions=()):
    """Return every open question, the one to ask first at the front.

    ``items`` maps fixed refs to Items. Answered and handed-over questions are
    closed, except that a gap opens again if its answer is later cleared.
    Skipped questions stay open behind all others, longest-skipped first.
    """
    latest = _latest(outcomes)
    ranked = []

    def add(question, position, skipped_at):
        label = shape.turning_points_label if question.group == TURNING_POINT else GROUP_LABELS[question.group]
        question = replace(question, group_label=label)
        ranked.append(((0, question.group, position) if skipped_at is None else (1, skipped_at, 0), question))

    def skipped_at(key):
        found = latest.get(key)
        return found.sequence if found and found.outcome == 'skipped' else None

    for position, conflict in enumerate(sorted(contradictions, key=lambda item: item.sequence)):
        item, part = items.get(conflict.target), shape.definition(conflict.target)
        add(Question(key=conflict.key, group=CONTRADICTION, target=conflict.target,
                     text=f'Two versions of {part.label if part else "this entry"} don’t agree. Which is right?',
                     hint='Keep yours, use the other one, or write a new version.',
                     prefill=item.value if item else '', context_label='In your story now',
                     context=item.value if item else '', proposal=conflict.proposal,
                     evidence=conflict.evidence, skipped=conflict.skipped),
            position, conflict.sequence if conflict.skipped else None)

    covered = set()
    for position, mirror in enumerate(shape.mirrors):
        key = f'mirror:{mirror.key}'
        outcome = latest.get(key)
        source, target = items.get(mirror.source), items[mirror.target]
        if outcome and outcome.outcome == 'handed_over':
            covered.add(mirror.target)
            continue
        if outcome and outcome.outcome == 'answered':
            continue
        if source is None or source.state == 'missing':
            continue
        if target.state == 'missing' and mirror.target in shape.turning_points:
            continue  # Asked as a turning point first; the echo is checked once it exists.
        covered.add(mirror.target)
        add(Question(key=key, group=MIRROR, target=mirror.target, text=mirror.question, hint=mirror.hint,
                     prefill=target.value, context_label=shape.definition(mirror.source).label,
                     context=source.value, skipped=skipped_at(key) is not None),
            position, skipped_at(key))

    order = _order(shape)
    for ref in order:
        item, part = items[ref], shape.definition(ref)
        key = f'gap:{ref}'
        outcome = latest.get(key)
        if item.state != 'missing' or ref in covered or (outcome and outcome.outcome == 'handed_over'):
            continue
        if ref in shape.foundations:
            group, position = FOUNDATION, shape.foundations.index(ref)
        elif ref in shape.turning_points:
            group, position = TURNING_POINT, shape.turning_points.index(ref)
        else:
            group, position = REST, order.index(ref)
        add(Question(key=key, group=group, target=ref, text=part.question, hint=part.hint,
                     skipped=skipped_at(key) is not None), position, skipped_at(key))
    return [question for _, question in sorted(ranked, key=lambda pair: pair[0])]


def handed_over(shape, items, outcomes=()):
    """Return the (question key, target ref) pairs still waiting for a suggestion."""
    waiting = []
    for key, outcome in _latest(outcomes).items():
        if outcome.outcome != 'handed_over':
            continue
        kind, _, rest = key.partition(':')
        if kind == 'gap' and rest in items and items[rest].state == 'missing':
            waiting.append((key, rest))
        elif kind == 'mirror':
            mirror = next((m for m in shape.mirrors if m.key == rest), None)
            if mirror and items[mirror.target].state == 'missing':
                waiting.append((key, mirror.target))
    return waiting
