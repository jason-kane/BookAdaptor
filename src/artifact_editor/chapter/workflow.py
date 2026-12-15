"""Persist chapter preparation milestones independently of optional assets."""
import json
import os
from pathlib import Path
import uuid

from filelock import FileLock

STEPS = (
    ('chapter_split_phrases', 'split into phrases'),
    ('chapter_import', 'import phrases'),
    ('chapter_missing_characters', 'add missing characters'),
    ('chapter_assign_characters', 'assign characters'),
    ('chapter_character_appearances', 'process appearance changes for all characters'),
    ('chapter_missing_audio', 'add missing audio'),
    ('chapter_place_image_slots', 'place image slots'),
    ('chapter_missing_props', 'add missing props'),
    ('chapter_missing_metadata', 'add missing metadata'),
    ('chapter_missing_images', 'add missing images'),
    ('chapter_missing_animations', 'add missing animation'),
    ('textoviva_rerender', 'generate video'),
)
ACTIONS = [action for action, _ in STEPS]


def _path(chapter):
    import const
    chapter_dir = getattr(chapter, 'chapterdir', None) or chapter.get_chapterdir()
    return Path(const.LIBRARY_DIR) / chapter_dir / chapter.language / 'workflow.json'


def completed_steps(chapter):
    path = _path(chapter)
    if path.exists():
        done = set(json.loads(path.read_text()).get('completed', []))
        from artifact_editor.chapter.import_state import split_fingerprint
        if split_fingerprint(chapter):
            done.add('chapter_split_phrases')
        if 'chapter_import' in done:
            done.add('chapter_split_phrases')
        return done
    # Legacy chapters have no milestones. Parsed phrases establish import,
    # but an empty character/prop catalog cannot establish extraction success.
    return {'chapter_split_phrases', 'chapter_import'} if chapter.get_xml().find('phrase') else set()


def prerequisite_message(chapter, action, *, completed=None, require_verified_speakers=True):
    if action == 'textoviva_rerender':
        from .readiness import video_prerequisite
        return video_prerequisite(chapter, require_verified_speakers=require_verified_speakers)
    if action == 'chapter_missing_animations':
        from .sound_effects import missing_sounds
        if missing_sounds(chapter):
            return 'Missing sound'
        from .readiness import has_missing_images
        return 'Must finish generating missing images first' if has_missing_images(chapter) else None
    if action == 'chapter_missing_images':
        from .readiness import has_missing_images
        if not has_missing_images(chapter):
            return 'No missing images'
    if action == 'chapter_split_phrases':
        from artifact_editor.chapter.import_state import split_fingerprint
        if split_fingerprint(chapter):
            return 'Phrases are already split. Use Remove all Phrases to split again.'
        return None
    if action == 'chapter_import':
        from artifact_editor.chapter.import_state import split_fingerprint
        if not split_fingerprint(chapter):
            return 'Must split into phrases first'
    if action == 'chapter_missing_audio':
        from .readiness import has_missing_audio
        if chapter.get_xml().find('phrase') and not has_missing_audio(chapter):
            return 'No missing audio'
    if action == 'chapter_add_all':
        required = 'chapter_import'
    elif action == 'chapter_missing_audio':
        required = 'chapter_assign_characters'
    elif action == 'textoviva_time_align':
        required = 'chapter_missing_audio'
    elif action in ACTIONS:
        required = ACTIONS[ACTIONS.index(action) - 1]
    else:
        return None
    done = completed_steps(chapter) if completed is None else completed
    # Explain the earliest missing step, including when an earlier rerun
    # invalidated several downstream milestones.
    for candidate, label in STEPS[:ACTIONS.index(required) + 1]:
        # Slot placement is optional, including for downstream preparation.
        if candidate == 'chapter_place_image_slots':
            continue
        # Appearance processing prepares visuals; audio alignment only needs
        # assigned speakers and their generated narration.
        if candidate == 'chapter_character_appearances' and action == 'textoviva_time_align':
            continue
        # A workflow can be imported with narration audio already attached,
        # which correctly disables "Add Missing Audio". Treat that no-op as
        # satisfied so it cannot block image generation indefinitely.
        if candidate == 'chapter_missing_audio':
            if action in {'chapter_missing_props', 'chapter_missing_images'}:
                continue
            from .readiness import has_missing_audio
            if not has_missing_audio(chapter):
                continue
        if candidate not in done:
            return f'Must {label} first'
    return None


def _save(path, completed):
    temporary = path.with_name(f'{path.name}.{uuid.uuid4().hex}.tmp')
    try:
        temporary.write_text(json.dumps({'version': 1, 'completed': [a for a in ACTIONS if a in completed]}))
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def begin_step(chapter, action, *, force=False, require_verified_speakers=True):
    if action not in ACTIONS and action != 'chapter_add_all':
        return
    # Import determines whether source sections changed before it should
    # invalidate work based on the previous phrases. Its early begin_step call
    # must therefore be a no-op; import_chapter_content forces this only after
    # it has ruled out an unchanged import.
    if action in ('chapter_import', 'chapter_split_phrases') and not force:
        return
    path = _path(chapter)
    path.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(path) + '.lock'):
        reason = prerequisite_message(chapter, action, require_verified_speakers=require_verified_speakers)
        if reason:
            raise ValueError(reason)
        done = completed_steps(chapter)
        index = ACTIONS.index(action) if action in ACTIONS else ACTIONS.index('chapter_missing_characters')
        done.difference_update(ACTIONS[index:])
        _save(path, done)


def complete_step(chapter, action):
    if action not in ACTIONS:
        return
    path = _path(chapter)
    path.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(path) + '.lock'):
        done = completed_steps(chapter)
        done.add(action)
        _save(path, done)
