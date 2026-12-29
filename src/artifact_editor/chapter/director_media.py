"""Persist and rebuild only media invalidated by committed director decisions."""
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import uuid

from filelock import FileLock


def _path(chapter, name='director-media.json'):
    import const
    return Path(const.LIBRARY_DIR) / chapter.chapterdir / chapter.language / name


def _read(path):
    return json.loads(path.read_text()) if path.is_file() else {'pending': {}}


def _write(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f'{path.name}.{uuid.uuid4().hex}.tmp')
    try:
        temporary.write_text(json.dumps(state, ensure_ascii=False, indent=2))
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _lock(chapter):
    path = _path(chapter, 'director-media.lock')
    path.parent.mkdir(parents=True, exist_ok=True)
    return FileLock(path)


def changed_media(before, after):
    """Diff committed plans, including inherited scene settings and adopted slots."""
    previous = {shot['index']: shot for shot in before['shots']}
    old_scenes = {scene['index']: scene for scene in before['scenes']}
    scenes = {scene['index']: scene for scene in after['scenes']}
    pending = {}
    for shot in after['shots']:
        old = previous.get(shot['index'])
        if old is None:
            continue
        def still_metadata(item):
            return {key: value for key, value in item['metadata'].items() if key != 'animation_prompt'}
        still = (still_metadata(old) != still_metadata(shot)
                 or any(old.get(key) != shot.get(key) for key in (
                     'sequence_parent', 'extension_source_image', 'extension_source_frame', 'workflow_image_template'))
                 or old.get('scene_index') != shot.get('scene_index')
                 or old_scenes.get(old.get('scene_index')) != scenes.get(shot.get('scene_index')))
        # Original illustrations remain selected; only their motion can change.
        still = still and not shot.get('source_image')
        animation = not shot.get('do_not_animate') and (still or
            old['metadata'].get('animation_prompt') != shot['metadata'].get('animation_prompt'))
        if still or animation:
            pending[shot['index']] = {'image': bool(still), 'animation': bool(animation)}
    # Newly established conversation bases now receive segment dialogue in
    # their animation directions, even when their still composition is unchanged.
    prior_roots = {shot.get('sequence_parent') for shot in before['shots']}
    new_roots = {shot.get('sequence_parent') for shot in after['shots']} - prior_roots - {None}
    for shot in after['shots']:
        if shot['index'] in new_roots and not shot.get('do_not_animate'):
            pending.setdefault(shot['index'], {'image': False})['animation'] = True
    return pending


def sync_report(chapter, report):
    """Accumulate committed changes; rerendering or a new review cannot lose them."""
    if report.get('preparation_only'):
        return
    if 'before' not in report or 'after' not in report:
        return
    signature = sha256(json.dumps([report.get('review_id'), report['before'], report['after']],
                                 sort_keys=True).encode()).hexdigest()
    with _lock(chapter):
        path = _path(chapter)
        state = _read(path)
        seen = state.setdefault('seen_report_signatures', [])
        previous_signature = state.get('report_signature')
        if previous_signature and previous_signature not in seen:
            seen.append(previous_signature)
        if signature in seen:
            return
        seen.append(signature)
        pending = state.setdefault('pending', {})
        for index, flags in changed_media(report['before'], report['after']).items():
            prior = pending.get(index, {})
            pending[index] = {key: prior.get(key, False) or value for key, value in flags.items()}
            pending[index]['revision'] = uuid.uuid4().hex
        old_scenes = {scene['index']: scene for scene in report['before']['scenes']}
        for scene in report['after']['scenes']:
            live = chapter.get_xml().find('scene', index=str(scene['index']))
            if old_scenes.get(scene['index']) != scene and live is not None and live.get('src'):
                state.setdefault('scenes', {})[str(scene['index'])] = uuid.uuid4().hex
        state['report_signature'] = signature
        _write(path, state)


def sync_saved_report(chapter):
    path = _path(chapter, 'director-review.json')
    if path.is_file():
        sync_report(chapter, json.loads(path.read_text()))


def expand_dependencies(chapter, pending):
    """Follow selected frames, and the identity reference used by edited extensions."""
    from artifact_editor.images.extensions import selected_segment, sequence_root, source_mode
    from artifact_editor.images.source import SOURCE_WORKFLOW
    result = deepcopy(pending)
    missing = set(result) - {str(image['index']) for image in chapter.images()}
    if missing:
        indices = ', '.join(sorted(missing, key=lambda value: (len(value), value)))
        raise ValueError(
            f'Director media targets no longer exist: images {indices} are absent from the current timeline. '
            'The saved rebuild list contains stale image IDs and must be reconciled before rebuilding.')
    for image in chapter.images():
        index = str(image['index'])
        flags = result.setdefault(index, {})
        # Older reports did not record the source_image attribute. Never let
        # their pending still flags replace an original illustration.
        protected = image.get('source_image') or image.get('workflow_image_template') == SOURCE_WORKFLOW
        if image.has_attr('sequence_parent') and not protected:
            source = selected_segment(chapter, image)
            upstream = result.get(str(source['index']), {})
            root = result.get(sequence_root(image), {})
            dependent = (upstream.get('image') or
                         (upstream.get('animation') and source_mode(image) == 'displayed_end'
                          and source.get('do_not_animate') != '1') or
                         (root.get('image') and image.get('extension_prompt', '').strip()))
            if dependent:
                flags['image'] = True
        if protected:
            flags['image'] = False
        if flags.get('image') and image.get('do_not_animate') != '1':
            flags['animation'] = True
        if image.get('do_not_animate') == '1':
            flags['animation'] = False
    return {index: flags for index, flags in result.items() if flags.get('image') or flags.get('animation')}


def pending_summary(chapter):
    sync_saved_report(chapter)
    pending = expand_dependencies(chapter, _read(_path(chapter)).get('pending', {}))
    return {'images': sum(bool(p.get('image')) for p in pending.values()),
            'animations': sum(bool(p.get('animation')) for p in pending.values())}


def pending_object_count(chapter):
    """Count distinct timeline objects with prompt changes still awaiting redraw."""
    sync_saved_report(chapter)
    pending = expand_dependencies(chapter, _read(_path(chapter)).get('pending', {}))
    return sum(bool(flags.get('image') or flags.get('animation')) for flags in pending.values())


def annotate_merged_proposals(chapter, record):
    """Expose rebuild acknowledgments without changing approval decisions."""
    state = _read(_path(chapter))
    pending = state.get('pending', {})
    for proposal in record.get('proposals', []):
        proposal['merged'] = False
        intent = proposal.get('apply_intent')
        if proposal.get('status') != 'approved' or not intent:
            continue
        affected = changed_media(intent['before'], intent['after'])
        old_scenes = {scene['index']: scene for scene in intent['before']['scenes']}
        scenes = {str(scene['index']) for scene in intent['after']['scenes']
                  if old_scenes.get(scene['index']) != scene}
        proposal['merged'] = (not any(pending.get(str(index), {}).get(kind)
                                      for index, flags in affected.items()
                                      for kind, needed in flags.items() if needed)
                              and not scenes.intersection(state.get('scenes', {})))


def preflight_styles(chapter, pending):
    """Validate styles for all affected segments and prerequisites before GPU work."""
    from artifact_editor.images.extensions import selected_segment
    checked = {}
    def check(image):
        index = str(image['index'])
        if index in checked:
            return
        checked[index] = chapter.get_image_style(image)
        if image.has_attr('sequence_parent'):
            check(selected_segment(chapter, image))
    for image in chapter.images():
        if str(image['index']) in pending:
            check(image)
    return checked


def preflight_extension_timing(chapter, pending):
    """Reject untimed final-frame prerequisites before generating any media."""
    from artifact_editor.images.extensions import selected_segment, source_mode, displayed_frames

    checked = set()
    def check(image):
        index = str(image['index'])
        if index in checked:
            return
        checked.add(index)
        if not image.has_attr('sequence_parent'):
            return
        source = selected_segment(chapter, image)
        if (source_mode(image) == 'displayed_end' and source.get('do_not_animate') != '1'
                and displayed_frames(chapter, source) <= 0):
            raise ValueError(
                f'Image {source["index"]} has no timed frames, but extension image {index} '
                'needs its final animated frame. Run Add Missing Audio to establish narration '
                'timing before rebuilding director changes. If this segment is intentionally '
                'untimed, choose its first frame as the extension source.')
        check(source)
    for image in chapter.images():
        if str(image['index']) in pending:
            check(image)


def reconcile_obsolete_targets(chapter, state):
    """Archive only removed slots superseded by a review of the current timeline."""
    live = {str(image['index']) for image in chapter.images()}
    pending = state.get('pending', {})
    missing = set(pending) - live
    if not missing:
        return []
    report = _read(_path(chapter, 'director-review.json'))
    reviewed = {str(shot['index']) for shot in report.get('after', {}).get('shots', [])}
    references = {str(image.get(field)) for image in chapter.images()
                  for field in ('sequence_parent', 'extension_source_image') if image.get(field) is not None}
    # Never guess a replacement for an image, discard an unresolved dependency,
    # or treat an older review as authority for a newly edited timeline.
    if reviewed != live or missing & references:
        return []
    retired = sorted(missing, key=lambda value: (len(value), value))
    for index in retired:
        state.setdefault('retired_targets', []).append({
            'image_index': index, 'pending': pending.pop(index),
            'retired_at': datetime.now(timezone.utc).isoformat(),
            'review_id': report.get('review_id'),
            'reason': 'Image no longer exists in the current timeline or its latest reviewed plan',
        })
    return retired


def rebuild_director_media(chapter, progress=None, *, media_kind=None, balance_revision=None, on_plural_warning=None):
    """Rebuild what the directors changed. In Video mode every still is checked before any clip is made from one."""
    from artifact_editor import presentation
    if media_kind is not None or balance_revision is not None or not presentation.is_video(chapter):
        return _rebuild(chapter, progress, media_kind=media_kind, balance_revision=balance_revision,
                        on_plural_warning=on_plural_warning)
    report = progress or (lambda percent, message: None)
    made = {'images': [], 'animations': []}
    for offset, kind in ((0, 'image'), (50, 'animation')):
        done = _rebuild(chapter, lambda percent, message: report(offset + percent / 2, message),
                        media_kind=kind, on_plural_warning=on_plural_warning)
        for key, indices in done.items():
            made[key] += indices
    return made


def _rebuild(chapter, progress=None, *, media_kind=None, balance_revision=None, on_plural_warning=None):
    """Rebuild in dependency order, checkpointing each successful media operation."""
    if media_kind not in (None, 'image', 'animation'):
        raise ValueError('Choose image or animation media.')
    import const
    from artifact_editor.chapter.director import IMAGE_FIELDS, STRUCTURE_FIELDS, SCENE_FIELDS
    from artifact_editor.images.jobs import generate_timeline_image
    from artifact_editor.images.extensions import selected_segment, source_mode, is_stale, displayed_frames
    from artifact_editor.images.animation_source import animation_filename, animation_frame_count

    report = progress or (lambda percent, message: None)
    selected_targets = None
    if balance_revision is not None:
        from .director_balance import apply
        report(0, 'Checking the saved sound cues and rebalancing image cuts')
        selected_targets = apply(chapter, balance_revision)
    chapter.load_xml(force=True)
    sync_saved_report(chapter)
    path = _path(chapter)
    with _lock(chapter):
        state = _read(path)
        retired = reconcile_obsolete_targets(chapter, state)
        pending = expand_dependencies(chapter, state.get('pending', {}))
        # Persist downstream invalidations before changing any of their inputs.
        for flags in pending.values():
            flags.setdefault('revision', uuid.uuid4().hex)
        state['pending'] = pending
        _write(path, state)
    if retired:
        report(0, f'Archived {len(retired)} obsolete image targets from an earlier timeline revision')
    if selected_targets is not None:
        pending = {index: flags for index, flags in pending.items() if index in selected_targets}
    pending_scenes = {} if selected_targets is not None else dict(state.get('scenes', {}))
    if not pending and not pending_scenes:
        report(100, 'No director changes need rebuilding')
        return {'images': [], 'animations': []}
    report(0, 'Checking extension timing and selected styles before rebuilding media')
    preflight_extension_timing(chapter, pending)
    selected_styles = preflight_styles(chapter, pending)
    from artifact_editor import presentation
    from artifact_editor.images.cast_quality import clip_held
    filmed = presentation.is_video(chapter)
    images, animations = [], []
    ready_stills, ready_animations = set(), set()
    expected = {}

    def fingerprint(image):
        scene = image.find_previous('scene')
        attrs = {key: image.get(key) for key in IMAGE_FIELDS | STRUCTURE_FIELDS | {
            'style', 'do_not_animate', 'src', 'image_generation_id', 'animated_src'}}
        phrases = []
        for tag in image.find_all_next(['image', 'phrase', 'silence', 'sound']):
            if tag.name == 'image':
                break
            phrases.append((tag.name, dict(tag.attrs), tag.get_text()))
        return json.dumps([attrs, chapter.get_image_style(image), {key: scene.get(key) for key in SCENE_FIELDS | {'index', 'src', 'image_version'}}
                           if scene is not None else None, phrases], sort_keys=True)

    # Existing shared backdrop art is also an input to image generation.
    # New scene panels without selected art continue using their descriptions.
    for scene_index, revision in pending_scenes.items():
        from artifact_editor.chapter.scenes import generate_image
        scene = chapter.get_xml().find('scene', index=scene_index)
        if scene is None:
            raise ValueError('A director scene no longer exists; review the updated timeline')
        report(0, f'Scene {scene_index} · Rebuilding shared backdrop')
        generate_image(chapter, scene, scene.get('description', ''))
        chapter.load_xml(force=True)
        with _lock(chapter):
            state = _read(path)
            if state.get('scenes', {}).get(scene_index) != revision:
                raise ValueError('Director scene changed during rebuild; retry the updated plan')
            del state['scenes'][scene_index]
            _write(path, state)

    # A still job may lazily create its shared scene backdrop. Prepare those
    # inputs before snapshotting dependent images, otherwise our own scene src/
    # version update looks like a concurrent edit in the next extension.
    from artifact_editor.chapter.scenes import ensure_scene_reference
    prepared_scenes = set()
    for image in list(chapter.images()):
        index = str(image['index'])
        if index not in selected_styles:
            continue
        scene = image.find_previous('scene')
        if scene is None or scene.get('index') in prepared_scenes:
            continue
        filename = chapter.get_image_filename(image)
        if (pending.get(index, {}).get('image') or not filename
                or not Path(filename).is_file() or is_stale(chapter, image)):
            report(0, f'Scene {scene["index"]} · Preparing shared backdrop')
            ensure_scene_reference(chapter, image)
            prepared_scenes.add(scene['index'])
    chapter.load_xml(force=True)
    for image in chapter.images():
        if str(image['index']) in selected_styles:
            expected[str(image['index'])] = fingerprint(image)

    def current(index):
        chapter.load_xml(force=True)
        image = chapter.get_image(int(index))
        if image is None or fingerprint(image) != expected[index]:
            raise ValueError(f'Image {index} changed during rebuild; retry using the updated plan')
        return image

    def acknowledge(index, kind):
        image = chapter.get_image(int(index))
        if chapter.get_image_style(image) != selected_styles[index]:
            raise ValueError(f'Image {index} style changed during rebuild; retry the updated plan')
        with _lock(chapter):
            state = _read(path)
            flags = state.get('pending', {}).get(index)
            if flags is not None:
                if flags['revision'] != pending[index]['revision']:
                    raise ValueError('Director decisions changed during rebuild; retry the updated plan')
                flags[kind] = False
                if not flags.get('image') and not flags.get('animation'):
                    del state['pending'][index]
                _write(path, state)
        image = chapter.get_image(int(index))
        expected[index] = fingerprint(image)

    def ensure(index, animate=False):
        image = current(index)
        flags = pending.get(index, {})
        if index not in ready_stills:
            if image.has_attr('sequence_parent'):
                source = selected_segment(chapter, image)
                ensure(str(source['index']), animate=(source_mode(image) == 'displayed_end'
                       and source.get('do_not_animate') != '1'))
                image = current(index)
            filename = chapter.get_image_filename(image)
            if flags.get('image') or not filename or not Path(filename).is_file() or is_stale(chapter, image):
                report(min(95, 95 * (len(images) + len(animations)) / total), f'Image {index} · Rebuilding director changes')
                options = {'on_plural_warning': on_plural_warning} if on_plural_warning is not None else {}
                if media_kind == 'image' and filmed:
                    options['check'] = False  # All of them are looked at together, below.
                generate_timeline_image(chapter, int(index), force=True, **options)
                chapter.load_xml(force=True)
                images.append(index)
                acknowledge(index, 'image')
            ready_stills.add(index)
        image = current(index)
        if animate and index not in ready_animations and clip_held(image):
            ready_animations.add(index)  # It stays on the list until somebody chooses a still.
        if animate and index not in ready_animations:
            required = displayed_frames(chapter, image)
            if image.get('do_not_animate') != '1' and required > 0:
                directory = Path(const.LIBRARY_DIR) / chapter.get_paragraph_dir(image.find_parent('paragraph')['index'])
                count = animation_frame_count(image, directory, const.FPS) if animation_filename(image, directory) else 0
                if flags.get('animation') or index in images or count is None or count < required:
                    chapter.textoviva.generate_missing_animations(
                        regenerate_image_index=int(index), regenerate_insufficient=True,
                        progress=lambda percent, message: report(
                            min(95, 95 * (len(images) + len(animations) + percent / 100) / total),
                            f'Image {index} · {message}'))
                    chapter.load_xml(force=True)
                    completed = chapter.get_image(int(index))
                    video = animation_filename(completed, directory)
                    count = animation_frame_count(completed, directory, const.FPS) if video else 0
                    if not video or count is None or count < required:
                        raise ValueError(f'Animation for image {index} is not ready: '
                                         f'needs {required} frames before generating dependent extensions.')
                    animations.append(index)
                    acknowledge(index, 'animation')
            else:
                # No animation is needed for a still-only or untimed segment.
                acknowledge(index, 'animation')
            ready_animations.add(index)

    total = max(1, sum(bool(flags.get(kind)) for flags in pending.values() for kind in ('image', 'animation')))
    for image in list(chapter.images()):
        index = str(image['index'])
        if index in pending and (media_kind is None or pending[index].get(media_kind)):
            ensure(index, animate=media_kind != 'image' and bool(pending[index].get('animation')))
    if media_kind == 'image' and filmed and images:
        from artifact_editor.images.jobs import check_stills
        check_stills(chapter, images, progress=lambda percent, message: report(95, message))
    report(100, f'Director rebuild complete · {len(images)} images, {len(animations)} animations')
    return {'images': images, 'animations': animations}


def generate_missing_media(chapter, media_kind, progress=None):
    """Missing includes existing assets invalidated by committed Director changes."""
    if media_kind not in {'image', 'animation'}:
        raise ValueError('Choose image or animation media.')
    report = progress or (lambda percent, message: None)
    from artifact_editor import presentation
    filmed = presentation.is_video(chapter)
    if filmed and media_kind == 'animation':
        from artifact_editor.images.jobs import check_stills
        check_stills(chapter, progress=lambda p, m: report(0, m))
    rebuilt = rebuild_director_media(chapter, media_kind=media_kind,
                                    progress=lambda p, m: report(p / 2, m))
    method = (chapter.textoviva.generate_missing_images if media_kind == 'image'
              else chapter.textoviva.generate_missing_animations)
    method(progress=lambda p, m: report(50 + p / 2, m),
           **({'regenerate_insufficient': True} if media_kind == 'animation' else {}))
    if filmed and media_kind == 'image':
        from artifact_editor.images.jobs import check_stills
        check_stills(chapter, progress=lambda p, m: report(99, m))
    return rebuilt
