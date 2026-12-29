"""The Video Director: a paced comedy film, shot from its script.

``script`` reads the script back from the timeline, ``pictures`` places and describes, ``movement`` writes what happens
in each clip, and ``review`` looks for mistakes. What the models are told is in ``prompts``.
"""
from ..base import Director


class VideoDirector(Director):
    kind = 'video'
    label = 'Video Director'
    about = 'Performs the script’s action, with cuts, camera movement and gags.'
    runs = {'textoviva_score': ('Score', 3)}
    passes = 'Up to {rounds} reviews against the script, then a complete video. Resume from saved checkpoints after a failure.'
    outlines = False  # The script says what happens.
    restart = ('Don’t resume it. Open the episode’s script in StoryBuilder, choose “See what putting it right changes”, and '
               'press “Put it right”. That closes this run and keeps the recordings. Then press Score.')

    @staticmethod
    def made_for(config):
        return bool(config.get('story_script'))

    def check(self):
        from . import script
        if not script.is_script(self.chapter.get_xml()):
            if self.made_for(self.chapter.config):
                raise ValueError('This episode went into the book before the Video Director could read its script there. Open the '
                                 'script in StoryBuilder, choose “See what putting it right changes”, and press “Put it right”.')
            raise ValueError('The Video Director works from a film script, and this chapter didn’t come from one.')

    def place_pictures(self, progress=None):
        from . import pictures
        from artifact_editor.chapter.timeline import update_image_frames
        tree = self.chapter.get_xml()
        if any('duration' not in phrase.attrs or 'frames' not in phrase.attrs for phrase in tree.find_all('phrase')):
            raise ValueError('Add missing audio before placing image slots')
        pictures.place(tree)
        update_image_frames(tree)
        self.chapter.save_timeline()

    def describe_pictures(self, progress=None):
        from . import pictures
        self.check()
        images = list(self.chapter.images())
        for number, image in enumerate(images):
            if progress:
                progress(100 * number / len(images), f'[{number + 1}/{len(images)}] Picture from the script')
            pictures.complete(self.chapter, image)
            self.chapter.save_image(image)

    def complete(self, image, again=False, progress=None):
        from . import pictures
        if progress:
            progress(5, 'Reading the script')
        pictures.complete(self.chapter, image, again=again)

    def rewrite_description(self, image):
        from . import pictures
        pictures.complete(self.chapter, image, again=True)

    def describe(self, image, progress=None):
        self.complete(image, again=True, progress=progress)

    def movement(self, image, **options):
        from . import movement
        return movement.write(self.chapter, image, **options)

    def scene_notes(self, image):
        from . import pictures
        return pictures.notes(image)

    def before_drawing(self, images, progress=None):
        from artifact_editor import presentation
        from . import review, script
        if presentation.is_video(self.chapter) and script.is_script(self.chapter.get_xml()):
            review.before_drawing(self.chapter, images, progress)

    def restore_pictures(self):
        raise ValueError('The script’s pictures were all deleted. ' + self.restart)

    def review(self, run, rounds):
        from . import review
        review.run(self.chapter, run.state.setdefault('review', {}), run.save, rounds,
                   lambda percent, message: run.progress(45 + percent * .36, message))

    def analyse(self, progress=None):
        from . import review
        self.check()
        return review.told(review.run(self.chapter, {}, lambda: None, 1, progress or (lambda percent, message: None)))

    def review_all(self, progress=None):
        self.analyse(progress)

    def check_loop(self):
        raise ValueError('This episode has the Video Director, which reviews as part of Score. Press Score.')
