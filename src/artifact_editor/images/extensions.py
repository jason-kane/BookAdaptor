"""Phrase-boundary continuations of an image sequence.

Segments remain ordinary image records so audio, frame timing and rendering
use the same timeline. sequence_parent identifies their owning image panel.
"""
from hashlib import sha256
from pathlib import Path
from contextvars import ContextVar
import subprocess
import uuid


EXTENSION_WORKFLOW = 'extend'
SOURCE_FRAMES = ('first', 'displayed_end')


def source_mode(image, value=None):
    mode = value if value is not None else image.get('extension_source_frame', 'displayed_end')
    if mode not in SOURCE_FRAMES:
        raise ValueError('Choose the first frame or final displayed frame.')
    return mode


def sequence_root(image):
    return str(image.get('sequence_parent', image['index']))


def previous_segment(image):
    if not image.has_attr('sequence_parent'):
        raise ValueError('This image is not an extension.')
    previous = image.find_previous(['image', 'scene'])
    if previous is None or previous.name != 'image' or sequence_root(previous) != sequence_root(image):
        raise ValueError('The preceding segment is no longer in this image sequence.')
    return previous


def prior_segments(chapter, image):
    root = sequence_root(image)
    result = []
    for candidate in chapter.get_xml().find_all('image'):
        if str(candidate['index']) == str(image['index']):
            break
        if sequence_root(candidate) == root:
            result.append(candidate)
    return result


def selected_segment(chapter, image, value=None):
    index = value if value is not None else image.get('extension_source_image')
    if index is None or str(index) == '':
        index = previous_segment(image)['index']
    snapshot = _stale_snapshot.get()
    if snapshot is not None and snapshot[0] is chapter:
        _, order, _ = snapshot
        position, _ = order[str(image['index'])]
        source = order.get(str(index))
        if source is not None and source[0] < position and sequence_root(source[1]) == sequence_root(image):
            return source[1]
        raise ValueError('Choose a source from an earlier image in this same sequence.')
    for candidate in prior_segments(chapter, image):
        if str(candidate['index']) == str(index):
            return candidate
    raise ValueError('Choose a source from an earlier image in this same sequence.')


def source_choices(chapter, image):
    selected = str(image.get('extension_source_image') or previous_segment(image)['index'])
    choices = []
    for candidate in prior_segments(chapter, image):
        for mode, label in (('first', 'Base frame'), ('displayed_end', 'Final displayed frame')):
            error = ''
            try:
                source_asset(chapter, image, mode, candidate['index'])
            except (ValueError, OSError) as exception:
                error = str(exception)
            choices.append({'index': str(candidate['index']), 'mode': mode, 'label': label,
                            'selected': str(candidate['index']) == selected and source_mode(image) == mode,
                            'available': not error, 'error': error})
    return choices


def sequence_segments(chapter, image):
    root = sequence_root(image)
    return [candidate for candidate in chapter.get_xml().find_all('image')
            if sequence_root(candidate) == root]


def branch_segments(chapter, image):
    """The image and descendants reached through selected source links."""
    reachable = {str(image['index'])}
    result = []
    for candidate in sequence_segments(chapter, image):
        index = str(candidate['index'])
        if index == str(image['index']):
            result.append(candidate)
        elif candidate.has_attr('sequence_parent'):
            source = str(candidate.get('extension_source_image') or previous_segment(candidate)['index'])
            if source in reachable:
                reachable.add(index)
                result.append(candidate)
    return result


def repair_automatic_sequence_roots(chapter):
    """Keep automatic sequence ownership consistent with saved source choices.

    A source can become a new base while a later, edited automatic slot retains
    its old parent. Preserve the explicit source and fix only the owning root.
    """
    seen, roots, changes = {}, {}, []
    for image in chapter.images():
        index = str(image['index'])
        root = sequence_root(image)
        source_index = str(image.get('extension_source_image') or '')
        if image.has_attr('sequence_parent') and image.get('auto_visual_plan') == '1' and source_index:
            source = seen.get(source_index)
            if source is None:
                raise ValueError(f'Image {index} must use an existing earlier source image ({source_index}).')
            expected_root = roots[source_index]
            if root != expected_root:
                if image.find_previous('scene') is not source.find_previous('scene'):
                    raise ValueError(f'Image {index} cannot use a source across a scene boundary.')
                changes.append((image, expected_root))
                root = expected_root
        seen[index], roots[index] = image, root
    for image, root in changes:
        image['sequence_parent'] = root
        chapter.save_image(image)
    return [str(image['index']) for image, _ in changes]


def detach_extension(chapter, image_index, default_workflow, *, save=True):
    """Make a selected still independent, preserving media and source branches."""
    image = chapter.get_image(int(image_index))
    if image is None or not image.has_attr('sequence_parent'):
        raise ValueError('Choose an extension to make independent.')
    original_root = sequence_root(image)
    root = chapter.get_image(int(original_root))
    if root is None:
        raise ValueError('The image sequence parent is missing.')
    segments = sequence_segments(chapter, image)
    # Resolve implicit links before splitting the sequence. A sibling after the
    # new root must retain its old source rather than following the nearest image.
    sources = {str(segment['index']): str(selected_segment(chapter, segment)['index'])
               for segment in segments if segment.has_attr('sequence_parent')}
    descendants = {str(image['index'])}
    for segment in segments:
        index = str(segment['index'])
        if index != str(image['index']) and sources.get(index) in descendants:
            descendants.add(index)
    for segment in segments:
        index = str(segment['index'])
        if segment is image or not segment.has_attr('sequence_parent'):
            continue
        segment['extension_source_image'] = sources[index]
        if index in descendants:
            segment['sequence_parent'] = str(image['index'])
    for key in list(image.attrs):
        if key in ('sequence_parent', 'auto_visual_plan', 'auto_visual_signature', 'auto_extension_policy') or key.startswith('extension_'):
            image.attrs.pop(key, None)
    if image.get('workflow_image_template') == EXTENSION_WORKFLOW:
        image['workflow_image_template'] = default_workflow
    if len(descendants) > 1:
        image['sequence_seed'] = root.get('sequence_seed') or str(uuid.uuid4().int % 2**32)
    else:
        image.attrs.pop('sequence_seed', None)
    if not any(segment.get('sequence_parent') == original_root for segment in segments):
        root.attrs.pop('sequence_seed', None)
    if save:
        chapter.save_timeline()
    return image


def sequence_outline(chapter, image):
    result = []
    for segment in sequence_segments(chapter, image):
        phrases = []
        for tag in segment.find_all_next(['phrase', 'image']):
            if tag.name == 'image':
                break
            phrases.append(str(tag['index']))
        result.append({'image': segment, 'phrases': phrases})
    return result


def add_extension(chapter, phrase_index, prompt):
    from artifact_editor.chapter.timeline import update_image_frames

    prompt = str(prompt or '').strip()
    soup = chapter.get_xml()
    phrase = soup.find('phrase', index=str(phrase_index))
    if phrase is None:
        raise ValueError('Phrase no longer exists; reload the chapter.')
    previous = phrase.find_previous(['image', 'scene'])
    if previous is None or previous.name != 'image':
        raise ValueError('Add an image in this scene before extending it.')
    following = phrase.find_next(['image', 'phrase', 'scene'])
    if following is None or following.name == 'scene':
        raise ValueError('An extension needs a following phrase before the next image or scene.')
    # Existing chapters commonly place an image exactly at the requested cut.
    # Adopt that slot instead of inserting an empty, zero-duration image.
    adopting = following.name == 'image'
    if adopting:
        next_item = following.find_next(['image', 'phrase', 'scene'])
        if next_item is None or next_item.name != 'phrase':
            raise ValueError('The following image needs a phrase before it can become an extension.')
    root = soup.find('image', index=sequence_root(previous))
    if root is None:
        raise ValueError('The image sequence parent is missing.')
    seed = root.get('sequence_seed') or str(uuid.uuid4().int % 2**32)
    index = int(following['index']) if adopting else max((int(tag['index']) for tag in soup.find_all('image')), default=-1) + 1
    attrs = {key: previous[key] for key in (
        'scene_characters', 'scene_props', 'style', 'workflow_i2v_template',
        'animation_quality', 'render_profile',
    ) if key in previous.attrs}
    attrs.update(index=str(index), sequence_parent=str(root['index']),
                 extension_prompt=prompt, description=prompt,
                 workflow_image_template=EXTENSION_WORKFLOW,
                 extension_seed=(following.get('extension_seed') if adopting else None)
                 or str(int.from_bytes(sha256(f'{seed}:{index}'.encode()).digest()[:4], 'big')))
    if adopting:
        image = following
        # Keep its own characters, style and animation settings where supplied.
        for key, value in attrs.items():
            if key in ('index', 'sequence_parent', 'extension_prompt', 'description',
                       'workflow_image_template', 'extension_seed') or key not in image.attrs:
                image[key] = value
        # The adopted slot may itself own extensions. They now share this root.
        for child in soup.find_all('image', sequence_parent=str(index)):
            child['sequence_parent'] = str(root['index'])
    else:
        image = soup.new_tag('image', attrs=attrs)
        phrase.insert_after(image)
    root['sequence_seed'] = seed
    update_image_frames(soup)
    chapter.save_timeline()
    return image


def source_video(chapter, image, source_index=None):
    from artifact_editor.images.animation_source import animation_filename
    import const

    previous = selected_segment(chapter, image, source_index)
    if previous.has_attr('sequence_parent') and is_stale(chapter, previous):
        raise ValueError(f'Regenerate extension image {previous["index"]} and animate it before continuing.')
    directory = Path(const.LIBRARY_DIR) / chapter.get_paragraph_dir(previous.find_parent('paragraph')['index'])
    filename = animation_filename(previous, directory)
    if not filename:
        raise ValueError(f'Animate image {previous["index"]} before generating this extension.')
    if displayed_frames(chapter, previous) <= 0:
        raise ValueError('The preceding segment has no timed phrases.')
    return previous, directory / filename


def displayed_frames(chapter, image):
    from artifact_editor.chapter.timeline import image_timings

    snapshot = _stale_snapshot.get()
    timings = snapshot[2] if snapshot is not None and snapshot[0] is chapter else image_timings(chapter.get_xml())
    timing = timings.get(str(image['index']))
    return int(timing['frames']) if timing is not None else int(image.get('frames', 0))


def source_signature(chapter, image):
    mode = source_mode(image)
    previous, video = source_asset(chapter, image, mode)
    stat = video.stat()
    return 'branch-v2:' + sha256(repr((str(previous['index']), mode,
                        str(video), stat.st_mtime_ns, stat.st_size,
                        str(displayed_frames(chapter, previous))
                        if mode == 'displayed_end' and previous.get('do_not_animate') != '1' else 'first',
                        previous.get('image_generation_id'), previous.get('src'),
                        image.get('extension_prompt'), image.get('extension_seed'))).encode()).hexdigest()


def legacy_source_signature(chapter, image):
    """Recognize unchanged saved media without forcing a version-upgrade redraw."""
    mode = source_mode(image)
    previous, asset = source_asset(chapter, image, mode)
    stat = asset.stat()
    root = chapter.get_image(int(sequence_root(image)))
    if root is None:
        raise ValueError('The image sequence parent is missing.')
    return sha256(repr((str(asset), stat.st_mtime_ns, stat.st_size,
                        str(displayed_frames(chapter, previous)) if mode == 'displayed_end' else 'first',
                        root.get('image_generation_id'), root.get('src'),
                        image.get('extension_prompt'), image.get('extension_seed'))).encode()).hexdigest()


def source_asset(chapter, image, mode=None, source_index=None):
    if source_mode(image, mode) == 'displayed_end':
        previous = selected_segment(chapter, image, source_index)
        if previous.get('do_not_animate') == '1':
            return source_asset(chapter, image, 'first', source_index)
        return source_video(chapter, image, source_index) if source_index is not None else source_video(chapter, image)
    previous = selected_segment(chapter, image, source_index)
    filename = chapter.get_image_filename(previous)
    if not filename or not Path(filename).is_file():
        raise ValueError(f'Generate image {previous["index"]} before using its first frame.')
    return previous, Path(filename)


def source_frame(chapter, image, mode=None, source_index=None):
    mode = source_mode(image, mode)
    if mode == 'first':
        return source_asset(chapter, image, mode, source_index)[1]
    return final_frame(chapter, image, source_index) if source_index is not None else final_frame(chapter, image)


def use_source_frame(chapter, image):
    """Select an independent copy of the chosen frame, without model inference."""
    import shutil
    import time
    import const
    from PIL import Image
    from artifact_editor.images.completions import publish_image_completion

    source = source_frame(chapter, image)
    signature = source_signature(chapter, image)
    directory = Path(const.LIBRARY_DIR) / chapter.get_paragraph_dir(image.find_parent('paragraph')['index'])
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f'img_{image["index"]}_source_{uuid.uuid4().hex}.png'
    if source.suffix.lower() == '.png':
        shutil.copy2(source, target)
    else:
        with Image.open(source) as original:
            original.save(target, format='PNG')
    image['src'] = target.name
    image['image_generation_id'] = uuid.uuid4().hex
    image['extension_source_signature'] = signature
    image['animation_invalidated_ns'] = str(time.time_ns())
    image.attrs.pop('animated_src', None)
    chapter.save_image(image)
    publish_image_completion(chapter, image)
    return target


_stale_checks = ContextVar('extension_stale_checks', default=None)
_stale_snapshot = ContextVar('extension_stale_snapshot', default=None)


def stale_image_indices(chapter, images, timings):
    """Share source lookup, timing and ancestor checks within one timeline render."""
    order = {str(image['index']): (position, image) for position, image in enumerate(images)}
    snapshot_token = _stale_snapshot.set((chapter, order, timings))
    checks_token = _stale_checks.set({})
    try:
        return {str(image['index']) for image in images if is_stale(chapter, image)}
    finally:
        _stale_checks.reset(checks_token)
        _stale_snapshot.reset(snapshot_token)


def is_stale(chapter, image):
    """Validate each ancestor once per check, without caching across edits."""
    checks = _stale_checks.get()
    token = None
    if checks is None:
        checks = {}
        token = _stale_checks.set(checks)
    try:
        key = (id(chapter), id(image))
        if key not in checks:
            checks[key] = _is_stale(chapter, image)
        return checks[key]
    finally:
        if token is not None:
            _stale_checks.reset(token)


def _is_stale(chapter, image):
    if not image.has_attr('sequence_parent') or not image.get('src'):
        return False
    try:
        # A first-frame branch depends on the selected still, including whether
        # that still itself needs rebuilding, but not on its animation.
        source = selected_segment(chapter, image)
        if source.has_attr('sequence_parent') and is_stale(chapter, source):
            return True
        saved = image.get('extension_source_signature', '')
        if saved.startswith('branch-v2:'):
            return saved != source_signature(chapter, image)
        return saved != legacy_source_signature(chapter, image)
    except (ValueError, OSError):
        return True


def final_frame(chapter, image, source_index=None):
    """Extract the last displayed frame, excluding model padding beyond the cut."""
    previous = selected_segment(chapter, image, source_index)
    if previous.get('do_not_animate') == '1':
        return source_asset(chapter, image, 'first', source_index)[1]
    import const

    previous, video = source_video(chapter, image, source_index) if source_index is not None else source_video(chapter, image)
    stat = video.stat()
    frames = displayed_frames(chapter, previous)
    fingerprint = sha256(f'{video}:{stat.st_mtime_ns}:{stat.st_size}:{frames}:{const.FPS}'.encode()).hexdigest()[:16]
    directory = video.parent / 'animation'
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f'extension_{image["index"]}_{fingerprint}.png'
    if not target.is_file():
        temporary = directory / f'.extension-{uuid.uuid4().hex}.png'
        try:
            subprocess.run([
                'ffmpeg', '-v', 'error', '-nostdin', '-i', str(video),
                '-vf', f'fps={const.FPS},select=eq(n\\,{frames - 1})',
                '-frames:v', '1', '-y', str(temporary),
            ], check=True, capture_output=True, timeout=120)
            if not temporary.is_file():
                raise ValueError(f'Animation for image {previous["index"]} is too short; re-render it first.')
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
    return target


def sequence_needs_redraw(chapter, image):
    """Whether the selected branch has missing or outdated media."""
    from artifact_editor.images.animation_source import animation_filename, animation_frame_count
    import const

    segments = branch_segments(chapter, image)
    if len(segments) < 2:
        return False
    for segment in segments:
        filename = chapter.get_image_filename(segment)
        if not filename or not Path(filename).is_file() or is_stale(chapter, segment):
            return True
        required = displayed_frames(chapter, segment)
        if segment.get('do_not_animate') != '1' and required > 0:
            directory = Path(const.LIBRARY_DIR) / chapter.get_paragraph_dir(segment.find_parent('paragraph')['index'])
            count = animation_frame_count(segment, directory, const.FPS) if animation_filename(segment, directory) else 0
            if count is None or count < required:
                return True
    return False


def redraw_extensions(chapter, image_index, progress=None, *, regenerate_start=False):
    """Repair only descendants of the selected source-frame branch.

    Existing source animations are reused. A missing prerequisite is prepared
    before its consumer, without visiting the prerequisite's sibling branches.
    Explicit redraw can force the selected extension; automatic repair resumes
    completed media. Cast validation may select a new seed on retry.
    """
    import const
    from artifact_editor.images.jobs import generate_timeline_image
    from artifact_editor.images.animation_source import animation_filename, animation_frame_count

    report = progress or (lambda percent, message: None)
    chapter.load_xml(force=True)
    image = chapter.get_image(int(image_index))
    if image is None:
        raise ValueError('Choose an image in an existing extension sequence.')
    planned = branch_segments(chapter, image)
    if not image.has_attr('sequence_parent') and len(planned) < 2:
        raise ValueError('This image has no extensions to redraw.')
    indices = [str(segment['index']) for segment in planned]
    # Snapshot only this branch and its actual source ancestors. Other branches
    # can be edited without changing the scope of this job.
    settings, identities = {}, {}
    tracked = ('sequence_parent', 'extension_source_image', 'extension_source_frame',
               'extension_prompt', 'extension_seed', 'do_not_animate')

    def remember(segment):
        index = str(segment['index'])
        if index in settings:
            return
        settings[index] = {key: segment.get(key) for key in tracked}
        identities[index] = (segment.get('src'), segment.get('image_generation_id'))
        if segment.has_attr('sequence_parent'):
            remember(selected_segment(chapter, segment))

    for segment in planned:
        remember(segment)
    generated, animated = [], []
    still_ready, animation_ready = set(), set()
    total = max(1, 2 * len(indices))
    completed = 0

    def current(index):
        chapter.load_xml(force=True)
        segment = chapter.get_image(int(index))
        if segment is None or {key: segment.get(key) for key in tracked} != settings[index]:
            raise ValueError('The image branch changed during redraw; run Redraw Extensions again.')
        if (segment.get('src'), segment.get('image_generation_id')) != identities[index]:
            raise ValueError('An image in this branch changed during redraw; run Redraw Extensions again.')
        return segment

    def ensure(index, *, animate=False, force_image=False):
        nonlocal completed
        segment = current(index)
        if index not in still_ready:
            filename = chapter.get_image_filename(segment)
            missing = not filename or not Path(filename).is_file()
            if segment.has_attr('sequence_parent'):
                source = selected_segment(chapter, segment)
                # Make the selected input ready first. First-frame consumers
                # need only the still; endpoint consumers also need animation.
                ensure(str(source['index']), animate=(source_mode(segment) == 'displayed_end'
                       and source.get('do_not_animate') != '1'))
                segment = current(index)
                if force_image or missing or is_stale(chapter, segment):
                    report(min(95, 100 * completed / total),
                           f'Image {index} · Reapplying saved image transformation')
                    seed = generate_timeline_image(chapter, int(index), force=True)
                    # Accept only the generator's own retry seed, never a later XML edit.
                    if seed is not None:
                        settings[index]['extension_seed'] = seed
                    generated.append(index)
                    chapter.load_xml(force=True)
                    segment = chapter.get_image(int(index))
                    identities[index] = (segment.get('src'), segment.get('image_generation_id'))
            elif missing:
                raise ValueError(f'Generate image {index} before redrawing its extensions.')
            still_ready.add(index)
            completed += 1
        segment = current(index)
        if animate and index not in animation_ready:
            required = displayed_frames(chapter, segment)
            if segment.get('do_not_animate') != '1' and required > 0:
                directory = Path(const.LIBRARY_DIR) / chapter.get_paragraph_dir(segment.find_parent('paragraph')['index'])
                count = animation_frame_count(segment, directory, const.FPS) if animation_filename(segment, directory) else 0
                if index in generated or count is None or count < required:
                    report(min(95, 100 * completed / total), f'Image {index} · Regenerating animation')
                    chapter.textoviva.generate_missing_animations(
                        regenerate_image_index=int(index), regenerate_insufficient=True,
                        progress=lambda percent, message: report(
                            min(95, 100 * (completed + percent / 100) / total),
                            f'Image {index} · {message}'),
                    )
                    animated.append(index)
            animation_ready.add(index)
            completed += 1

    for index in indices:
        ensure(index, animate=True, force_image=(regenerate_start and index == str(image_index)
                                               and image.has_attr('sequence_parent')))
    for index in indices:
        segment = current(index)
        if is_stale(chapter, segment):
            raise ValueError(f'Image {index} changed during redraw; run Redraw Extensions again.')
    report(100, f'Branch from image {image_index} · Images and animations ready')
    return {'images': generated, 'animations': animated}


def segment_animation_prompt(image, prompt):
    """Carry the segment's exact dialogue into animation without changing audio."""
    import json
    from .script_shots import is_off_screen, voice_note

    note = voice_note(image)
    if not (image.has_attr('sequence_parent') or image.has_attr('sequence_seed')):
        return str(prompt or '') + note if note else prompt
    dialogue = []
    for tag in image.find_all_next(['phrase', 'image']):
        if tag.name == 'image':
            break
        speaker = str(tag.get('speaker', 'Narrator'))
        if speaker.casefold() != 'narrator' and not is_off_screen(tag):
            dialogue.append({'speaker': speaker, 'text': tag.get_text(' ', strip=True)})
    if not dialogue:
        return str(prompt or '') + note if note else prompt
    return (str(prompt or '') + '\n\nDialogue for this segment, in order (source text): '
            + json.dumps(dialogue, ensure_ascii=False)
            + '\nAnimate the visible speaker saying their exact line with natural mouth movement. '
              'Keep listeners silent with their mouths still. If the speaker is offscreen, '
              'show listening reactions without moving a listener\'s lips to the offscreen speech. '
              'Do not read speaker labels or narration aloud. Preserve the supplied framing.' + note)


def extension_edit(image):
    """Resolve placeholder Director edits to the shot's visual description."""
    prompt = image.get('extension_prompt', '').strip()
    if prompt.casefold().rstrip('.!') in {'complete edit', 'empty hold', 'hold'}:
        return image.get('description', '').strip()
    return prompt


def workflow_inputs(chapter, image):
    prompt = extension_edit(image)
    if not prompt:
        raise ValueError('Describe how the image should change.')
    from artifact_editor.chapter.plot_outline import shot_plot_context
    if image.get('auto_visual_plan') == '1':
        prompt += shot_plot_context(chapter, image)
    return {
        'IMAGE_1': str(source_frame(chapter, image)),
        'PROMPT': ('Create one narrative scene, using the requested shot type and composition. Edit <image1>, ' + ('the first frame (base image) of the selected source segment.\n'
                   if source_mode(image) == 'first' else 'the final displayed frame of the selected source animation.\n')
                   + 'Requested change: ' + prompt + '\n'
                   'Compose the requested subjects and their individual actions with clear spatial '
                   'relationships in the stated setting. Render lettering only when explicitly requested, '
                   'spelled exactly as quoted and in its specified position. Otherwise add no lettering. '
                   'Keep the source lighting, palette and visual medium unless the request changes them. '
                   'Make this change clearly visible in the edited image. The requested change '
                   'takes priority over the existing poses, gaze directions, camera framing and '
                   'composition in the reference images. This is an editorial cut: use a decisively '
                   'different shot size, viewpoint, composition '
                   'or major action state to communicate it. Avoid minor pose, gaze or expression '
                   'variations that read as inconsistencies. Preserve progress already achieved in '
                   'the source animation; do not reset the scene to its original group pose. '
                   'Preserve character identities, costumes, '
                   'setting, lighting and visual style wherever they do not conflict with the edit. '
                   'Return one edited scene, without added text or a comparison layout.'),
        'SEED': int(image['extension_seed']),
    }
