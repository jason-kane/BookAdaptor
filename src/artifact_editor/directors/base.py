"""What every director does: take a chapter from its text to a finished video, in steps that can be resumed.

The steps, their order, and their checkpoints are here. How pictures are placed, described and moved, what a review
looks for, and what it may change belong to each director.
"""
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Callable
import uuid

from filelock import FileLock

RENDERED = {'rebuild', 'final_image', 'final_animation', 'video'}


class RunBelongsElsewhere(ValueError):
    """A saved run was started by another director, so this one can't carry it on."""


@dataclass
class Run:
    """A run's saved state, and its place in the progress bar."""
    label: str
    rounds: int
    state: dict
    keep: Callable
    progress: Callable
    task: dict = field(default_factory=dict)

    def save(self):
        self.keep(self.state)

    def checkpoint(self, name, operation):
        if name in self.state['completed']:
            return
        self.state['phase'] = name
        self.save()
        operation()
        self.state['completed'].append(name)
        self.save()

    def forget(self, steps):
        self.state['completed'] = [step for step in self.state['completed'] if step not in steps]


class Director(ABC):
    kind: str
    label: str
    about: str  # One line, shown by the Score button.
    runs: dict  # What each button is called and how many review passes it makes: {action: (label, passes)}.
    passes: str  # Shown under each button. {rounds} is filled in.
    restart = 'Choose the director it started with, or cancel it and start again.'  # What to do about another's run.
    outlines = True  # Whether it works from an outline of the plot, made from the narration.

    def __init__(self, chapter: Any):
        self.chapter = chapter

    @staticmethod
    def made_for(config):
        """Whether chapters with these settings get this director unless someone chooses otherwise."""
        return False

    # What each director decides

    def check(self):
        """Raise ValueError if this chapter doesn't have what this director works from."""

    @abstractmethod
    def place_pictures(self, progress=None):
        """Add the pictures the chapter still needs, now that its sound has a length."""

    @abstractmethod
    def describe_pictures(self, progress=None):
        """Complete what every picture shows."""

    @abstractmethod
    def complete(self, image, again=False, progress=None):
        """Fill in what one picture still lacks, or with ``again`` all of it."""

    @abstractmethod
    def rewrite_description(self, image):
        """Write again what one picture shows, and nothing else about it."""

    def describe(self, image, progress=None):
        """Work out again what one picture shows."""
        report = progress or (lambda percent, message: None)
        self.complete(image, again=True, progress=progress)
        report(90, 'Writing illustration description')
        self.rewrite_description(image)

    @abstractmethod
    def movement(self, image, **options):
        """Write, save on the picture, and return how it moves."""

    def scene_notes(self, image):
        """What the picture models are told about a picture, in place of the usual notes."""
        return {}

    def before_drawing(self, images, progress=None):
        """Look over what the image models will be told about some pictures, just before they are drawn."""

    @abstractmethod
    def restore_pictures(self):
        """Put back the pictures of a chapter that had them all removed during a run."""

    @abstractmethod
    def review(self, run, rounds):
        """Review the plan ``rounds`` times and apply what this director allows."""

    def settle(self, run):
        """Make last changes to the timeline, once every sound has its length."""

    @abstractmethod
    def analyse(self, progress=None):
        """One review outside a run. Returns what to tell the person."""

    @abstractmethod
    def review_all(self, progress=None):
        """The review that is part of adding everything a chapter is missing."""

    def check_loop(self):
        """Raise ValueError if this director doesn't use the Director page's proposals and loop."""

    # A run

    def belongs(self, state):
        """Say why a saved run can't be carried on by this director, or return nothing."""
        started = state.get('director', 'book')  # Runs from before there were two are the Book Director's.
        if not state or state.get('status') == 'complete' or started == self.kind:
            return ''
        return f'This run was started by the {started.title()} Director, so the {self.label} can’t carry it on. ' + self.restart

    def obstacle(self, state):
        """Why pressing a button would only fail, or nothing."""
        if reason := self.belongs(state):
            return reason
        try:
            self.check()
        except ValueError as error:
            return str(error)
        return ''

    def action_of(self, state):
        """The button a saved run was started with."""
        passes = state.get('rounds', 6)
        return next((action for action, (_, rounds) in self.runs.items() if rounds == passes), next(iter(self.runs)))

    def _begin(self, store, task):
        action = task.get('action') or 'textoviva_six_shooter'
        if action not in self.runs:
            raise ValueError(f'The {self.label} doesn’t make this run. Use {" or ".join(name for name, _ in self.runs.values())}.')
        label, rounds = self.runs[action]
        state = store.read(self.chapter)
        if not state or state.get('status') == 'complete':
            state = dict(id=uuid.uuid4().hex, completed=[], rounds=rounds, sections=task.get('sections'), director=self.kind)
        elif reason := self.belongs(state):
            raise RunBelongsElsewhere(reason)
        elif state.get('rounds', 6) != rounds:
            raise ValueError('Finish the saved Director workflow before switching modes.')
        self.check()
        # Resume always uses the original text snapshot; browser edits must not
        # silently replace the inputs of already completed stages.
        state.update(status='running', job_id=task['job_id'], error=None)
        store.save(self.chapter, state)
        return label, rounds, state

    def score(self, task, add_assets, progress, store):
        """Make the whole video. ``store`` keeps the run's state between tries."""
        target = store.path(self.chapter)
        target.parent.mkdir(parents=True, exist_ok=True)
        with FileLock(str(target) + '.run.lock', timeout=0):
            label, rounds, state = self._begin(store, task)
            run = Run(label, rounds, state, lambda state: store.save(self.chapter, state), progress, task)
            try:
                self._make(run, add_assets)
                state.update(status='complete', phase=None)
                run.save()
            except Exception as error:
                state.update(status='paused', error=str(error))
                run.save()
                raise

    def prepare_prompts(self, run):
        # Director reviews the plans before any still or extension is rendered.
        self.chapter.textoviva.prepare_missing_image_prompts(
            progress=lambda p, m: run.progress(44 + p * .008, m))
        self.chapter.textoviva.generate_missing_animations(
            force=True, prepare_prompts_only=True,
            progress=lambda p, m: run.progress(44.8 + p * .002, m))

    def _make(self, run, add_assets):
        from artifact_editor import presentation
        from artifact_editor.chapter.views import import_chapter_content
        from artifact_editor.chapter.typesetting import enqueue_typesetting
        from artifact_editor.chapter.sound_effects import generate_missing_sounds
        from artifact_editor.chapter.workflow import begin_step, complete_step
        from artifact_editor.chapter.director_media import rebuild_director_media, generate_missing_media
        from artifact_editor.textoviva.jobs import rerender_chapter

        chapter, state, progress, checkpoint, label = self.chapter, run.state, run.progress, run.checkpoint, run.label
        progress(0, f'{label}: importing chapter text')
        checkpoint('import', lambda: import_chapter_content(
            chapter, sections_json=state.get('sections'),
            progress=lambda p, m: progress(4 * p / 100, f'{label}: importing chapter text — {m}')))
        # Import also establishes the workflow prerequisite consumed by
        # chapter_add_all and the downstream render. Restore this marker
        # when recovering a run checkpoint written before a failure.
        complete_step(chapter, 'chapter_import')
        complete_step(chapter, 'chapter_split_phrases')
        if not presentation.fills_frame(chapter):  # Nothing would show the page.
            checkpoint('typeset', lambda: enqueue_typesetting(chapter, wait=True))
        checkpoint('begin_assets', lambda: begin_step(chapter, 'chapter_add_all'))
        # A bulk deletion can invalidate completed stages before Director starts.
        # Recreate the import-time cuts first, then let normal timed placement
        # persist them and regenerate only the missing metadata.
        if ('chapter_place_image_slots' in state['completed'] and not state.get('loop_id')
                and not list(chapter.images())):
            self.restore_pictures()
            run.forget({'chapter_place_image_slots', 'chapter_missing_metadata', 'prepare_prompts'})
            run.save()
        add_assets(chapter, lambda p, m: progress(5 + p * .39, m),
                   checkpoint=checkpoint, include_director=False,
                   include_media=False, complete_all=False)
        checkpoint('prepare_prompts', lambda: self.prepare_prompts(run))
        checkpoint('director_six_passes' if run.task.get('action') != 'textoviva_score' else 'director_score_passes',
                   lambda: self.review(run, run.rounds))
        # Recheck on resume. Each assigned sound persists independently.
        generate_missing_sounds(chapter, lambda message: progress(81, message))
        self.settle(run)
        progress(81, f'{label}: rebuilding Director changes')

        def warn_plural(index, warning):
            state.setdefault('cast_warnings', {})[str(index)] = warning
            run.save()
            progress(81, f'Image {index} · {warning}')

        checkpoint('rebuild', lambda: rebuild_director_media(
            chapter, progress=lambda p, m: progress(81 + p * .06, m), on_plural_warning=warn_plural))
        for offset, media in enumerate(('image', 'animation')):
            action = 'chapter_missing_images' if media == 'image' else 'chapter_missing_animations'

            def generate(media=media, offset=offset, action=action):
                generate_missing_media(
                    chapter, media,
                    progress=lambda p, m: progress(87 + offset * 1.5 + p * .015, m))
                complete_step(chapter, action)
            checkpoint('final_' + media, generate)
        complete_step(chapter, 'chapter_add_all')

        def render():
            begin_step(chapter, 'textoviva_rerender', require_verified_speakers=False)
            rerender_chapter(chapter, progress=lambda p, m: progress(90 + p * .1, m))
            complete_step(chapter, 'textoviva_rerender')
        checkpoint('video', render)
