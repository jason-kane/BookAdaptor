"""Six or twenty Director passes followed by a complete video, with durable stage checkpoints."""
import json
from pathlib import Path
import uuid

from filelock import FileLock


def path(chapter):
    import const
    return Path(const.LIBRARY_DIR) / chapter.get_chapterdir() / chapter.language / 'six-shooter.json'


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
        temporary.write_text(json.dumps(state, ensure_ascii=False, indent=2))
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def run(chapter, task, add_assets, progress):
    from . import director_loop
    from .views import import_chapter_content
    from .typesetting import enqueue_typesetting
    from .sound_effects import generate_missing_sounds
    from .workflow import begin_step, complete_step
    from .director_media import rebuild_director_media, generate_missing_media
    from artifact_editor.textoviva.jobs import rerender_chapter

    score = task.get('action') == 'textoviva_score'
    rounds, label = (20, 'Score') if score else (6, 'Six Shooter')
    target = path(chapter)
    target.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(target) + '.run.lock', timeout=0):
        state = read(chapter)
        if not state or state.get('status') == 'complete':
            state = dict(id=uuid.uuid4().hex, completed=[], rounds=rounds, sections=task.get('sections'))
        elif state.get('rounds', 6) != rounds:
            raise ValueError('Finish the saved Director workflow before switching modes.')
        # Resume always uses the original text snapshot; browser edits must not
        # silently replace the inputs of already completed stages.
        state.update(status='running', job_id=task['job_id'], error=None)
        save(chapter, state)

        def checkpoint(name, operation):
            if name in state['completed']:
                return
            state['phase'] = name
            save(chapter, state)
            operation()
            state['completed'].append(name)
            save(chapter, state)

        def director(rounds=rounds):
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
                save(chapter, state)
            result = director_loop.run(chapter, record['id'], progress=lambda p, m: progress(
                45 + (min(rounds - 1, max(0, director_loop.read(chapter).get('round', 1) - 1)) + p / 100) * 36 / rounds, m))
            if result['status'] != 'complete' or result.get('round') != rounds:
                raise ValueError(f'{label} paused before completing {rounds} Director passes. Resume to continue.')

        def prepare_prompts():
            # Director reviews the plans before any still or extension is rendered.
            chapter.textoviva.prepare_missing_image_prompts(
                progress=lambda p, m: progress(44 + p * .008, m))
            chapter.textoviva.generate_missing_animations(
                force=True, prepare_prompts_only=True,
                progress=lambda p, m: progress(44.8 + p * .002, m))

        try:
            progress(0, f'{label}: importing chapter text')
            checkpoint('import', lambda: import_chapter_content(
                chapter, sections_json=state.get('sections'),
                progress=lambda p, m: progress(4 * p / 100, f'{label}: importing chapter text — {m}')))
            # Import also establishes the workflow prerequisite consumed by
            # chapter_add_all and the downstream render. Restore this marker
            # when recovering a run checkpoint written before a failure.
            complete_step(chapter, 'chapter_import')
            complete_step(chapter, 'chapter_split_phrases')
            checkpoint('typeset', lambda: enqueue_typesetting(chapter, wait=True))
            checkpoint('begin_assets', lambda: begin_step(chapter, 'chapter_add_all'))
            # A bulk deletion can invalidate completed stages before Director starts.
            # Recreate the import-time cuts first, then let normal timed placement
            # persist them and regenerate only the missing metadata.
            if ('chapter_place_image_slots' in state['completed'] and not state.get('loop_id')
                    and not list(chapter.images())):
                from artifact_editor.images.import_sequences import (
                    add_visual_beats, configure_sequences, pace_visual_beats,
                )
                soup = chapter.get_xml()
                add_visual_beats(soup)
                pace_visual_beats(soup, use_timing=False)
                configure_sequences(soup)
                invalid = {'chapter_place_image_slots', 'chapter_missing_metadata', 'prepare_prompts'}
                state['completed'] = [step for step in state['completed'] if step not in invalid]
                save(chapter, state)
            add_assets(chapter, lambda p, m: progress(5 + p * .39, m),
                       checkpoint=checkpoint, include_director=False,
                       include_media=False, complete_all=False)
            checkpoint('prepare_prompts', prepare_prompts)
            checkpoint('director_score_passes' if score else 'director_six_passes', director)
            # Recheck on resume. Each assigned sound persists independently.
            generate_missing_sounds(chapter, lambda message: progress(81, message))
            # Sound delays are only final after the recordings have been resolved.
            # Apply the same revision-checked preview as the Director UI, then
            # rebuild the full pending set (including unrelated Director edits).
            from .director_balance import plan as plan_balance, apply as apply_balance
            progress(81, f'{label}: checking sound timing')
            preview = plan_balance(chapter)
            if preview:
                progress(81, f'{label}: rebalancing {len(preview["rows"])} sound-timing cuts')
                apply_balance(chapter, preview['revision'])
                state['completed'] = [step for step in state['completed']
                                      if step not in {'rebuild', 'final_image', 'final_animation', 'video'}]
                save(chapter, state)
            from .director_balance import split_plan
            split = split_plan(chapter)
            if split or state.get('extra_review'):
                if not state.get('extra_review'):
                    state['extra_review'] = True
                    state['completed'] = [step for step in state['completed']
                                          if step not in {'rebuild', 'final_image', 'final_animation', 'video'}]
                    save(chapter, state)
                if split:
                    progress(81, f"{label}: splitting long sequences at images {', '.join(split['bases'])}")
                    apply_balance(chapter, split['revision'], split=True)
                checkpoint('review_short_sequences', lambda: director(rounds + 1))
                # A final timing correction can introduce a new hold.
                split = split_plan(chapter)
                if split:
                    apply_balance(chapter, split['revision'], split=True)
            progress(81, f'{label}: rebuilding Director changes')
            def warn_plural(index, warning):
                state.setdefault('cast_warnings', {})[str(index)] = warning
                save(chapter, state)
                progress(81, f'Image {index} · {warning}')

            checkpoint('rebuild', lambda: rebuild_director_media(
                chapter, progress=lambda p, m: progress(81 + p * .06, m), on_plural_warning=warn_plural))
            for offset, kind in enumerate(('image', 'animation')):
                action = 'chapter_missing_images' if kind == 'image' else 'chapter_missing_animations'
                def generate(kind=kind, offset=offset, action=action):
                    generate_missing_media(
                        chapter, kind,
                        progress=lambda p, m: progress(87 + offset * 1.5 + p * .015, m))
                    complete_step(chapter, action)
                checkpoint('final_' + kind, generate)
            complete_step(chapter, 'chapter_add_all')
            def render():
                begin_step(chapter, 'textoviva_rerender', require_verified_speakers=False)
                rerender_chapter(chapter, progress=lambda p, m: progress(90 + p * .1, m))
                complete_step(chapter, 'textoviva_rerender')
            checkpoint('video', render)
            state.update(status='complete', phase=None)
            save(chapter, state)
        except Exception as error:
            state.update(status='paused', error=str(error))
            save(chapter, state)
            raise
