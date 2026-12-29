"""How full each episode is: the time its plot beats need against its running time.

Plain arithmetic, with no model. The minutes and limits come from the template's
``plot.toml``. Plot beats are for the person's planning only and are never sent
to the AI.
"""
from dataclasses import dataclass

from . import books, catalog, script, writing

KINDS = {'season': 'Season', 'episode': 'Episode', 'both': 'Both'}
SIZES = {'small': 'Small', 'medium': 'Medium', 'large': 'Large'}


@dataclass(frozen=True)
class Scene:
    beat: object
    label: str
    needs: float  # Minutes its plot beats need.
    planned: float  # Minutes its target length allows.
    drafted: float | None  # Minutes its draft runs, if it has one.
    outdated: bool  # Its outline has changed since these beats were written.


@dataclass(frozen=True)
class Part:
    number: int
    season: float  # Minutes. A beat that is both counts half here and half there.
    episode: float
    running: int
    scenes: tuple
    limits: dict

    @property
    def needs(self):
        return self.season + self.episode

    @property
    def percent(self):
        return round(100 * self.needs / self.running)

    @property
    def season_percent(self):
        return round(100 * self.season / self.running)

    @property
    def episode_percent(self):
        return self.percent - self.season_percent  # So that the two always add up to the total shown.

    @property
    def empty(self):
        """How many scenes have no plot beats yet. Until it is none, the part can't be judged."""
        return sum(not scene.beat.plot for scene in self.scenes)

    @property
    def outdated(self):
        return sum(scene.outdated for scene in self.scenes)

    @property
    def labels(self):
        if self.empty:
            return ()
        found, exact = [], 100 * self.needs / self.running
        if exact < self.limits['thin']:
            found.append('Thin')
        elif exact > self.limits['overstuffed']:
            found.append('Overstuffed')
        for name, side in (('season', self.season), ('episode', self.episode)):
            if 100 * side < self.limits['lopsided'] * self.needs:
                found.append(f'Lopsided: little {name} plot')
        return tuple(found) or ('Comfortable',)


def outline_hash(scene):
    return books.text_hash(scene.value)


def settings(story):
    """The template's minutes and limits, or None if its stories aren't measured."""
    return catalog.plot(story.template) if catalog.of(story).repeats else None


def _minutes(rows, sizes):
    season = sum(sizes[row.size] * {'season': 1, 'both': .5}.get(row.kind, 0) for row in rows)
    return season, sum(sizes[row.size] for row in rows) - season


def _drafted(draft, shape):
    if draft.script is not None:
        return script.timing(draft.script, shape.words_per_minute)[0] / 60
    return writing.count_words(draft.text) / shape.words_per_minute


def _scene(story, scene, shape, sizes):
    draft = script.current(story, scene)
    return Scene(scene, shape.beat[scene.key].short, sum(_minutes(scene.plot, sizes)),
                 scene.target_words / shape.words_per_minute,
                 _drafted(draft, shape) if draft else None,
                 any(row.outline_hash != outline_hash(scene) for row in scene.plot))


def parts(story, found):
    """Every episode's measure. ``found`` is what ``settings`` returned."""
    shape, measured = catalog.of(story), []
    for number in shape.parts:
        scenes = [beat for beat in story.beats if beat.chapter == number]
        season, episode = _minutes([row for scene in scenes for row in scene.plot], found['minutes'])
        measured.append(Part(number, season, episode, shape.minutes,
                             tuple(_scene(story, scene, shape, found['minutes']) for scene in scenes), found['bands']))
    return measured


def scale(measured):
    """The percentage at the end of every bar: a round number that fits them all, with 100 clearly inside."""
    return max(125, *(-(-part.percent // 25) * 25 for part in measured))
