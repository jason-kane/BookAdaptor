"""What drafting will take, worked out before anything is sent."""
from dataclasses import dataclass
import json

from . import catalog, comedy, drafting, fullness, jobs, script, steps, writing

LETTERS = 4  # Characters to a token in ordinary English.
PER_WORD = 1.4  # Tokens to a word of finished prose.
THINKING = 500  # Tokens a model usually spends before it answers.
SCRIPT_THINKING, SCRIPT_SECOND = 6_000, 17  # Tokens before a script, and for each second of it. Six real answers thought for 300 to 8,500.
SCRIPT_LETTERS = 38  # Characters of a script's reading copy to a second of it.
ANSWER = {'plan_part': 700, 'summary': 500, 'check': 250}  # Words.


@dataclass(frozen=True)
class Estimate:
    scope: str
    requests: int
    passages: int
    words: int
    usual: float | None = None  # US dollars, or None if this costs nothing or the price isn't known.
    most: float | None = None
    left: float = 0.0  # What is left of the month's limit.
    kept: int = 0  # Scenes a redraft leaves alone, because the person wrote or edited them.

    @property
    def short(self):
        """The month's limit could run out before this is finished."""
        return self.most is not None and self.most > self.left


def _sizes(story, shape, todo, texts):
    """Yield (kind, words, characters sent) for each request.

    Prose that doesn't exist yet is stood in for by text of its target length,
    so later scenes count the earlier ones they will be sent with.
    """
    beats = {beat.key: beat for beat in story.beats}
    for kind, target in todo:
        if kind == 'draft':
            passage = shape.passage[target]
            words = writing.target_words(story, passage)
            sent = writing.request(story, passage, texts, [])
            if shape.script:
                seconds = script.seconds_wanted(story, passage)
                sent = script.request(story, passage, texts, [])
                texts[target] = 'x' * SCRIPT_LETTERS * seconds
                yield 'script', seconds, len(sent) + len(comedy.instructions(story, shape, 'script'))
                # The correction that nearly every scene needs, sent with the version it corrects.
                yield 'script', seconds, (len(sent) + len(comedy.instructions(story, shape, 'script'))
                                          + SCRIPT_SECOND * LETTERS * seconds)
                continue
            texts[target] = 'word, ' * words
            for beat in passage.beats:
                if beats[beat.key].state == 'missing' and not shape.has('plan_part'):
                    yield 'suggest', 60, len(sent)
        else:
            words = ANSWER[kind]
            prose = sum(len(texts.get(passage.key, '')) for passage in shape.in_part(target)) if kind != 'plan_part' else 0
            measure = fullness.settings(story) if kind == 'plan_part' else None
            if measure:
                words += 60 * len(shape.in_part(target))
            sent = json.dumps([steps.background(story, shape, target), steps.episode(story, shape, target),
                               comedy.season(story, shape), story.intake_text if kind == 'plan_part' else '',
                               measure and measure['minutes']], ensure_ascii=False) + ' ' * prose
        yield kind, words, len(sent) + len(comedy.instructions(story, shape, kind))


def of(story, scope, ai):
    shape, todo = catalog.of(story), drafting.work(story, scope)
    drafts, again = [target for kind, target in todo if kind == 'draft'], drafting.is_again(scope)
    sizes = list(_sizes(story, shape, todo, drafting.without(writing.texts(story), drafts if again else ())))
    found = {'scope': scope, 'requests': len(sizes), 'passages': len(drafts),
             'words': sum(writing.target_words(story, shape.passage[key]) for key in drafts),
             'kept': drafting.kept(story, scope) if again else 0}
    if not ai.hosted or len(ai.prices) != 2:
        return Estimate(**found)
    paid_in, paid_out = (price / 1_000_000 for price in ai.prices)
    usual = sum(sent / LETTERS * paid_in + (SCRIPT_THINKING + SCRIPT_SECOND * words if kind == 'script'
                                            else words * PER_WORD + THINKING) * paid_out for kind, words, sent in sizes)
    # What the worker sets aside for each request: half the characters, and every token the answer may use.
    most = sum(sent / 2 * paid_in + jobs._allowance(jobs.HOSTED_MAX_TOKENS, kind, words) * paid_out
               for kind, words, sent in sizes)
    return Estimate(**found, usual=usual, most=most, left=max(0.0, ai.limit - ai.spent))
