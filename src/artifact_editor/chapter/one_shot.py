"""Checkpoint One Shot stages so a paused run can resume."""
import json
from pathlib import Path
import uuid

from filelock import FileLock


def path(chapter):
    import const
    return Path(const.LIBRARY_DIR) / chapter.chapterdir / chapter.language / 'one-shot.json'


def read(chapter):
    try:
        return json.loads(path(chapter).read_text())
    except FileNotFoundError:
        return {}


def save(chapter, state):
    target = path(chapter)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f'.{target.name}.{uuid.uuid4().hex}.tmp')
    try:
        temporary.write_text(json.dumps(state, ensure_ascii=False))
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def retry_empty_cast(chapter, state):
    """Recover a pre-fix audio checkpoint with no cast for unresolved dialogue."""
    if state.get('phase') != 'chapter_missing_audio' or state.get('retried_empty_cast'):
        return
    from artifact_editor.characters.characters import get_book_catalog
    if set(get_book_catalog(chapter)) - {'Narrator'}:
        return
    if chapter.get_xml().find('phrase', speaker_source='llm_unresolved') is None:
        return
    stale = {'chapter_missing_characters', 'chapter_assign_characters', 'chapter_character_appearances'}
    state['completed'] = [step for step in state['completed'] if step not in stale]
    state['retried_empty_cast'] = True


def run(chapter, task, add_assets, progress):
    from .views import import_chapter_content
    from .typesetting import enqueue_typesetting
    from .workflow import begin_step, complete_step
    from artifact_editor import presentation
    from artifact_editor.textoviva.jobs import rerender_chapter

    target = path(chapter)
    target.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(target) + '.run.lock', timeout=0):
        state = read(chapter)
        if not state or state.get('status') == 'complete':
            state = dict(completed=[], sections=task.get('sections'))
        retry_empty_cast(chapter, state)
        state.update(status='running', job_id=task['job_id'])
        save(chapter, state)

        def checkpoint(name, operation):
            if name in state['completed']:
                return
            state['phase'] = name
            save(chapter, state)
            operation()
            state['completed'].append(name)
            save(chapter, state)

        def import_text():
            begin_step(chapter, 'chapter_import')
            import_chapter_content(chapter, sections_json=state.get('sections'),
                                   progress=lambda p, m: progress(p * .08, f'Importing chapter text · {m}'))
            complete_step(chapter, 'chapter_import')

        def typeset():
            progress(1, 'Typesetting chapter LaTeX')
            enqueue_typesetting(chapter, wait=True)

        def sounds():
            from .sound_effects import generate_missing_sounds
            progress(7, 'Preparing missing sound effects')
            generate_missing_sounds(chapter, lambda message: progress(7, message))

        def assets():
            begin_step(chapter, 'chapter_add_all')
            add_assets(chapter, lambda p, m: progress(8 + .72 * p, m), checkpoint=checkpoint,
                       step_offset=1, total_steps=13, include_cast=True)

        def video():
            begin_step(chapter, 'textoviva_rerender', require_verified_speakers=False)
            progress(80, 'Generating chapter video')
            rerender_chapter(chapter, progress=lambda p, m: progress(80 + .2 * p, m))
            complete_step(chapter, 'textoviva_rerender')

        try:
            checkpoint('import', import_text)
            if not presentation.fills_frame(chapter):
                checkpoint('typeset', typeset)
            checkpoint('sound_effects', sounds)
            checkpoint('assets', assets)
            checkpoint('video', video)
            state.update(status='complete', phase=None)
            save(chapter, state)
        except Exception:
            state.update(status='paused')
            save(chapter, state)
            raise
