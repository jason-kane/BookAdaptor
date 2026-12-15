"""Plan cuts on the saved audio clock, without modifying the chapter during review."""
from copy import copy
from dataclasses import dataclass
from hashlib import sha256
import time

from bs4 import BeautifulSoup

from .timeline import MAX_ANIMATION_DURATION_SECONDS, update_image_frames


@dataclass
class Shot:
    image: object
    audio: list

    @property
    def frames(self):
        return sum(int(tag.get('frames', 0)) for tag in self.audio)


def _windows(soup, limit, changed_shots):
    """Include at most one neighbor on each side, staying within scene boundaries."""
    from artifact_editor.images.source import SOURCE_WORKFLOW
    from .readiness import _animation_is_disabled

    groups = [[]]
    current = None
    for tag in soup.find_all(['image', 'scene', 'phrase', 'silence', 'sound']):
        if tag.name in ('image', 'scene'):
            if (tag.name == 'scene' or _animation_is_disabled(tag) or tag.get('source_image')
                    or tag.get('workflow_image_template') == SOURCE_WORKFLOW):
                groups.append([])
                current = None
            else:
                current = Shot(tag, [])
                groups[-1].append(current)
        elif current is not None:
            current.audio.append(tag)
    for group in groups:
        left = right = None
        for i, shot in enumerate(group):
            if shot.frames <= limit or (str(shot.image["index"]) not in changed_shots and not any(t.name == 'sound' and int(t.get('frames', 0)) > 0
                                                for t in shot.audio)):
                continue
            start = i - int(i > 0 and 0 < group[i-1].frames <= limit)
            stop = i + 1 + int(i+1 < len(group) and 0 < group[i+1].frames <= limit)
            if left is not None and start >= right:
                yield group[left:right]
                left = None
            if left is None:
                left = start
            right = stop
        if left is not None:
            yield group[left:right]


def _cuts(shots, fps, limit):
    """Shortest path over whole audio rows. Existing shots keep their order and overlap."""
    audio, boundaries, clock = [], [0], [0]
    for shot in shots:
        for tag in shot.audio:
            frames = int(tag.get('frames', 0))
            if frames > limit:
                remedy = 'Shorten its narration delay' if tag.name == 'sound' else 'Split it on the timeline'
                raise ValueError(f'{tag.name.title()} {tag["index"]} alone exceeds {limit/fps:g}s. '
                                 f'{remedy} before rebalancing.')
            audio.append(tag)
            clock.append(clock[-1] + frames)
        boundaries.append(len(audio))
    # Each state records how many original images have been placed by this cut.
    paths = [dict() for _ in clock]
    paths[0][0] = ((0, 0, 0, 0), [])
    for start, tag in enumerate(audio):
        for used, (cost, path) in paths[start].items():
            for extra in (False, True):
                owner = used - int(extra)
                if not 0 <= owner < len(shots) or start >= boundaries[owner+1]:
                    continue
                original = boundaries[owner]
                moved = not extra and start != original
                if moved and tag.find_parent('paragraph') is not shots[owner].image.find_parent('paragraph'):
                    continue  # Never relocate paragraph-local files.
                for end in range(start+1, len(clock)):
                    frames = clock[end] - clock[start]
                    if frames > limit:
                        break
                    if frames <= 0 or end <= original:
                        continue
                    # Minimize new shots first, avoid flashes, then prefer local,
                    # evenly spaced cuts over changing the rest of the scene.
                    score = (cost[0] + extra, cost[1] + max(0, 2*fps-frames),
                             cost[2] + moved, cost[3] + frames**2)
                    count = used + int(not extra)
                    if count not in paths[end] or score < paths[end][count][0]:
                        paths[end][count] = score, path + [(owner, extra, start, end, frames)]
    if len(shots) not in paths[-1]:
        raise ValueError('No safe cut fits the audio. Check the phrase and sound durations.')
    return audio, boundaries, paths[-1][len(shots)][1]


def _continuation(source, index):
    from .director import IMAGE_FIELDS, CHARACTER_SUFFIXES
    from artifact_editor.images.extensions import EXTENSION_WORKFLOW, sequence_root
    attrs = {k: v for k, v in source.attrs.items()
             if k in IMAGE_FIELDS or k in ('style', 'workflow_animation_template') or k.endswith(CHARACTER_SUFFIXES)}
    # An empty extension prompt selects the actual final displayed frame.
    attrs.update(index=str(index), sequence_parent=sequence_root(source),
                 workflow_image_template=EXTENSION_WORKFLOW, extension_prompt='',
                 extension_source_image=str(source['index']), extension_source_frame='displayed_end')
    return BeautifulSoup('', 'xml').new_tag('image', attrs=attrs)


def plan(chapter, *, changed_shots=()):
    """Return a detached preview and the exact inputs required to commit it."""
    import const
    from artifact_editor.db.chapter_content import clone
    from .director_media import expand_dependencies

    live = chapter.get_xml()
    if not changed_shots and not live.find('sound'):
        return None
    limit = int(MAX_ANIMATION_DURATION_SECONDS * const.FPS)
    draft = copy(chapter)
    draft.soup = soup = clone(live)
    next_id = max((int(i['index']) for i in soup.find_all('image')), default=-1) + 1
    rows, targets, tails = [], {}, {}
    originals = list(soup.find_all('image'))
    for shots in _windows(soup, limit, changed_shots):
        audio, boundaries, path = _cuts(shots, const.FPS, limit)
        for owner, extra, start, end, frames in path:
            shot = shots[owner]
            image = shot.image
            if extra:
                image = _continuation(tails.get(shot.image['index'], shot.image), next_id)
                next_id += 1
                tails[shot.image['index']] = image
            elif (start, end) == (boundaries[owner], boundaries[owner+1]):
                continue
            if extra or start != boundaries[owner]:
                audio[start].insert_before(image.extract())
            index = str(image['index'])
            image.attrs.pop('animation_prompt', None)
            image.attrs.pop('animated_src', None)
            image['animation_invalidated_ns'] = str(time.time_ns())
            targets[index] = dict(image=True, animation=True)
            rows.append(dict(index=index, before=None if extra else shot.frames/const.FPS,
                             after=frames/const.FPS))
    if not targets:
        return None
    for image in originals:
        tail = tails.get(image.get('extension_source_image'))
        if tail and image.get('extension_source_frame', 'displayed_end') == 'displayed_end':
            image['extension_source_image'] = tail['index']
            targets[str(image['index'])] = dict(image=True, animation=True)
    update_image_frames(soup)
    pending = expand_dependencies(draft, targets)
    return dict(soup=soup, rows=rows, pending=pending,
                revision=sha256(str(live).encode()).hexdigest())


def apply(chapter, revision, *, changed_shots=(), split=False):
    """Recheck the preview under the Director lock, then track every replacement for retry."""
    from . import director_media as media
    from .director_progress import lock
    from .media_invalidation import invalidate_chapter_video
    from .sound_effects import missing_sounds

    with lock(chapter), media._lock(chapter):
        chapter.load_xml(force=True)
        preview = split_plan(chapter) if split else plan(chapter, changed_shots=changed_shots)
        if not preview or preview['revision'] != revision:
            raise ValueError('The chapter changed. Refresh Director to review the new cuts.')
        draft = copy(chapter)
        draft.soup = preview['soup']
        pending = preview['pending']
        media.preflight_extension_timing(draft, pending)
        media.preflight_styles(draft, pending)
        for image in draft.images():
            if str(image['index']) in pending and missing_sounds(draft, image):
                raise ValueError(f'Missing sound for image {image["index"]}. Choose the recording first.')
        path = media._path(chapter)
        state = media._read(path)
        for index, flags in pending.items():
            state['pending'][index] = dict(flags, revision=revision)
        chapter.soup = preview['soup']
        chapter.save_timeline()
        media._write(path, state)
        invalidate_chapter_video(chapter)
        return set(pending)


def timing(chapter):
    """Fingerprint the audio clock by shot, ignoring edits to visual prompts."""
    tracks = {}
    track = None
    for tag in chapter.get_xml().find_all(['image', 'phrase', 'silence', 'sound']):
        if tag.name == 'image':
            track = tracks.setdefault(str(tag['index']), [])
        elif track is not None:
            track.append(str(tag) if tag.name == 'sound' else
                         (tag.name, tag.get('index'), tag.get('frames'), tag.get('duration')))
    return {index: sha256(repr(items).encode()).hexdigest() for index, items in tracks.items()}


def split_plan(chapter):
    """Promote existing beats to independent bases, preserving source branches."""
    import const
    from artifact_editor.db.chapter_content import clone
    from artifact_editor.images.extensions import detach_extension, sequence_root
    from artifact_editor.textoviva.workflow import default_image_workflow
    from .director import MAX_DIRECTOR_EXTENSIONS
    from .director_media import expand_dependencies

    live = chapter.get_xml()
    draft = copy(chapter)
    draft.soup = clone(live)
    targets = {}
    size = MAX_DIRECTOR_EXTENSIONS + 1
    while True:
        groups = {}
        for image in draft.images():
            groups.setdefault(sequence_root(image), []).append(image)
        group = next((items for items in groups.values() if len(items) > size), None)
        if not group:
            break
        # Prefer a new composition over an inserted sound-timing hold.
        candidates = group[max(1, size - 2):size + 1]
        cut = next((i for i in reversed(candidates) if i.get('extension_prompt')), candidates[-1])
        index = str(cut['index'])
        detach_extension(draft, index, default_image_workflow(chapter, const.DEFAULT_IMAGE_TEMPLATE),
                         save=False)
        targets[index] = dict(image=True, animation=True)
    if targets:
        return dict(soup=draft.soup, pending=expand_dependencies(draft, targets),
                    revision=sha256(str(live).encode()).hexdigest(), bases=list(targets))


def reconcile_timing(chapter, previous, advance, active):
    """Resolve new recordings and commit affected cuts before the next review."""
    chapter.load_xml(force=True)
    current = timing(chapter)
    if previous is None or previous == current:
        return current
    from .sound_effects import generate_missing_sounds
    advance(99, 'Director · Checking changed sound and dialogue timing')
    generate_missing_sounds(chapter, lambda message: advance(99, message))
    current = timing(chapter)
    changed = {key for key in current if previous.get(key) != current[key]}
    preview = plan(chapter, changed_shots=changed)
    if preview and active():
        advance(99, f"Director · Rebalancing {len(preview['rows'])} cuts")
        apply(chapter, preview['revision'], changed_shots=changed)
        current = timing(chapter)
    return current
