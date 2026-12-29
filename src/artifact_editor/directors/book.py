"""The Book Director: pictures that go with narration, at the pace of someone reading.

Its source is the narration and a plot outline made from it. Its prompts, review criteria and rules for what a review
may change are where they have always been, in ``chapter/director*.py``, ``chapter/plot_*.py``, ``images/images.py``
and ``images/h3_*.py``. This names them as one director's steps.
"""
from .base import RENDERED, Director


class BookDirector(Director):
    kind = 'book'
    label = 'Book Director'
    about = 'Illustrates the narration, at the pace of the reading.'
    runs = {'textoviva_six_shooter': ('Six Shooter', 6), 'textoviva_score': ('Score', 20)}
    passes = '{rounds} Director passes, then a complete video. Resume from saved checkpoints after a failure.'

    def place_pictures(self, progress=None):
        from artifact_editor.chapter.timeline import place_image_slots
        place_image_slots(self.chapter)

    def describe_pictures(self, progress=None):
        from artifact_editor.images.images import generate_missing_metadata
        generate_missing_metadata(self.chapter, progress=progress)

    def complete(self, image, again=False, progress=None):
        from artifact_editor.images import images
        images.generate_metadata_from_text(self.chapter, image, force_all=again, progress=progress)

    def rewrite_description(self, image):
        from artifact_editor.images import images
        images.generate_image_description(image, force=True, chapter=self.chapter)

    def movement(self, image, **options):
        from artifact_editor.images import images
        return images.generate_animation_prompt(chapter=self.chapter, image_xml=image, **options)

    def restore_pictures(self):
        from artifact_editor.images.import_sequences import (
            add_visual_beats, configure_sequences, pace_visual_beats,
        )
        soup = self.chapter.get_xml()
        add_visual_beats(soup)
        pace_visual_beats(soup, use_timing=False)
        configure_sequences(soup)

    def review(self, run, rounds):
        from artifact_editor.chapter import director_loop
        chapter, state, label = self.chapter, run.state, run.label
        identity = state.get('loop_id')
        record = director_loop.read(chapter)
        if identity:
            if record.get('id') != identity:
                raise ValueError(f'{label} Director checkpoints were replaced by another loop.')
            if record['status'] == 'complete':
                if record['round'] == rounds:
                    return
                record = director_loop.extend_completed(chapter, identity, rounds)
            else:
                # The parent coordinator owns this loop, including recovery
                # after its process was interrupted before it could pause.
                director_loop._update(chapter, identity, status='paused', enabled=False,
                                      resume_preparation=record.get('phase') == 'prepare')
                record, _ = director_loop.start(chapter, resume=True)
        else:
            if record.get('status') in director_loop.ACTIVE:
                raise ValueError('Another Director loop is active. Finish or stop it first.')
            record, _ = director_loop.start(chapter, rounds=rounds)
            state['loop_id'] = record['id']
            run.save()
        result = director_loop.run(chapter, record['id'], progress=lambda p, m: run.progress(
            45 + (min(rounds - 1, max(0, director_loop.read(chapter).get('round', 1) - 1)) + p / 100) * 36 / rounds, m))
        if result['status'] != 'complete' or result.get('round') != rounds:
            raise ValueError(f'{label} paused before completing {rounds} Director passes. Resume to continue.')

    def settle(self, run):
        # Sound delays are only final after the recordings have been resolved.
        # Apply the same revision-checked preview as the Director UI, then
        # rebuild the full pending set (including unrelated Director edits).
        from artifact_editor.chapter.director_balance import plan as plan_balance, apply as apply_balance, split_plan
        chapter, state, progress, label = self.chapter, run.state, run.progress, run.label
        progress(81, f'{label}: checking sound timing')
        preview = plan_balance(chapter)
        if preview:
            progress(81, f'{label}: rebalancing {len(preview["rows"])} sound-timing cuts')
            apply_balance(chapter, preview['revision'])
            run.forget(RENDERED)
            run.save()
        split = split_plan(chapter)
        if split or state.get('extra_review'):
            if not state.get('extra_review'):
                state['extra_review'] = True
                run.forget(RENDERED)
                run.save()
            if split:
                progress(81, f"{label}: splitting long sequences at images {', '.join(split['bases'])}")
                apply_balance(chapter, split['revision'], split=True)
            run.checkpoint('review_short_sequences', lambda: self.review(run, run.rounds + 1))
            # A final timing correction can introduce a new hold.
            split = split_plan(chapter)
            if split:
                apply_balance(chapter, split['revision'], split=True)

    def analyse(self, progress=None):
        from artifact_editor.chapter.director import direct_chapter
        direct_chapter(self.chapter, prepare_only=True, progress=progress)
        return 'Director analysis ready. Use Process Changes to apply prepared proposals.'

    def review_all(self, progress=None):
        from artifact_editor.chapter.director_changes import prepare_and_process
        prepare_and_process(self.chapter, progress=progress)
