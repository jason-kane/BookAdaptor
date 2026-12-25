"""Durable Director checkpoints, separate from the user-facing review report."""
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace
import uuid

from artifact_editor.db.models import Character

from bs4 import BeautifulSoup
from filelock import FileLock

from artifact_editor.genres import load_book_genres

VERSION = 2


class DirectorInputsChanged(ValueError):
    """Character or prop inputs changed while a Director step was in flight."""


def path(chapter):
    import const
    return Path(const.LIBRARY_DIR) / chapter.chapterdir / chapter.language / 'director-progress.json'


def lock(chapter):
    target = path(chapter).with_suffix('.lock')
    target.parent.mkdir(parents=True, exist_ok=True)
    return FileLock(target)


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def xml_identity(xml):
    tree = BeautifulSoup(str(xml), 'xml')
    return digest([(tag.name, sorted(tag.attrs.items()),
                    ' '.join(tag.get_text().split()) if tag.name in {'phrase', 'section'} else '')
                   for tag in tree.find_all(True)])


def script_identity(xml):
    tree = BeautifulSoup(str(xml), 'xml')
    return digest([(tag.name, {'index': str(tag.get('index', ''))} if tag.name == 'image' else dict(tag.attrs),
                    ' '.join(tag.get_text().split()) if tag.name in {'phrase', 'section'} else '')
                   for tag in tree.find_all(True) if tag.name != 'scene'])


def inputs(chapter, production=True):
    """
    Gather all relevant inputs for the Director's analysis of the chapter.

    Args:
        chapter: The chapter object to gather inputs for.
        production: If True, load the production-ready guidance and analysis.

    Returns:
        A json serializable dictionary containing guidance, plot analysis, characters, and props.
    """
    from artifact_editor.characters.characters import get_book_catalog
    from artifact_editor.props.props import get_all_props
    guidance = ''
    analysis = {}
    if production:
        from .plot_outline import load_director_guidance, load_plot_analysis
        guidance = load_director_guidance(chapter)
        analysis = load_plot_analysis(chapter)

    characters = {}
    all_characters = get_book_catalog(chapter)
    for tag, c in all_characters.items():
        characters[tag] = dict(c)

    return dict(
        genres=load_book_genres(chapter),
        guidance=guidance,
        plot_analysis=analysis,
        characters=characters,
        props=get_all_props(chapter)
    )


def read(chapter):
    try:
        value = json.loads(path(chapter).read_text(encoding='utf-8'))
        return value if isinstance(value, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def _write_record(chapter, record):
    target = path(chapter)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        temporary.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def legacy_checkpoint(chapter, config):
    """Adopt only an older report whose committed plan and source still match."""
    from .director import plan_snapshot, plot_beat_requires_motion
    from .plot_outline import load_plot_analysis, load_director_guidance
    from artifact_editor.characters.characters import get_book_catalog
    target = path(chapter).with_name('director-review.json')
    try:
        report = json.loads(target.read_text(encoding='utf-8'))
    except (FileNotFoundError, ValueError):
        return {}
    analysis = load_plot_analysis(chapter)
    if not analysis or report.get('status') not in {'blocked', 'approved', 'reviewed'}:
        return {}
    from .director_action import visual_supports_quote
    catalog = get_book_catalog(chapter)
    plan = plan_snapshot(chapter, catalog)
    def normalized(value):
        if isinstance(value, str):
            return ' '.join(value.split())
        if isinstance(value, dict):
            return {key: normalized(item) for key, item in value.items()}
        if isinstance(value, list):
            return [normalized(item) for item in value]
        return value
    source = '\n\n'.join(p.get_text(' ', strip=True) for p in chapter.get_xml().find_all('phrase'))
    if (normalized(report.get('after')) != normalized(plan)
            or report.get('genres') != load_book_genres(chapter)
            or report.get('source_text') != source
            or report.get('director_guidance', '') != load_director_guidance(chapter)
            or report.get('plot_outline') != analysis['beats']):
        return {}
    reviews = report.get('passes', [])
    continuity = [r for r in reviews if r.get('review_kind') == 'continuity']
    narrative = [r for r in reviews if r.get('review_kind') not in {'continuity', 'decisive_action'}]
    coverage = [r for r in reviews if r.get('review_kind') == 'decisive_action']
    finished = report['status'] in {'approved', 'reviewed'}
    # Reaching coverage proves the narrative loop finished. Do not guess a
    # cursor from reports that failed during general review or application.
    if (not continuity or not narrative or (not coverage and not finished)
            or len(narrative) > config['max_passes']):
        return {}
    if any(i.get('application_status') in {'selected', 'requires_manual_change'}
           for r in continuity + narrative for i in r['issues']):
        return {}
    steps, done, results = [], {}, {}
    def complete(key, label, result=None):
        done[key] = True
        steps.append(dict(key=key, label=label, status='complete'))
        if result is not None:
            results[key] = deepcopy(result)
    complete('outline', 'Analyze the plot and characters', analysis['beats'])
    complete('metadata', 'Prepare missing visual metadata')
    complete('prompts', 'Complete still and animation directions')
    complete('continuity', 'Review scene and conversation continuity')
    for index, review in enumerate(narrative):
        complete(f'narrative:{index + 1}', f'Review narrative · Pass {index + 1}',
                 dict(terminal=index == len(narrative) - 1, has_patches=bool(review['issues'])))
    by_index = {shot['index']: shot for shot in plan['shots']}
    positions = {shot['index']: number for number, shot in enumerate(plan['shots'], 1)}
    retained = continuity + narrative
    uncommitted = {str(finding.get('index')) for review in coverage for finding in review['issues']
                   if finding.get('application_status') == 'selected'}
    for review in coverage:
        if len(review.get('issues', [])) != 1:
            continue
        finding = review['issues'][0]
        index = str(finding.get('index'))
        shot = by_index.get(index)
        beats = review.get('beats', [])
        if (index in uncommitted or not shot or not beats or finding.get('manual_change_required') or finding.get('changes')
                or finding.get('application_status') not in {'no_change_proposed', 'coverage_verified'}):
            continue
        motion = any(plot_beat_requires_motion(beat) for beat in beats)
        fields = ['animation_prompt'] if motion else ['description', 'prompt', 'extension_prompt']
        if (not motion and all(beat.get('priority') == 'supporting' for beat in beats)
                and not shot['do_not_animate'] and not shot['source_image']):
            fields.append('animation_prompt')
        if motion and (shot['do_not_animate'] or finding.get('motion_scope') != 'single_action'):
            continue
        if visual_supports_quote(' '.join(shot['metadata'].get(field, '') for field in fields),
                                 finding.get('existing_motion_quote')):
            complete(f'coverage:{index}', f'[{positions[index]}/{len(plan["shots"])}] Plot coverage · Image ID {index}')
            finding['application_status'] = 'coverage_verified'
            retained.append(review)
    if finished:
        complete('complete', 'Director review complete')
    else:
        report['passes'] = retained
        for review in coverage:
            for finding in review.get('issues', []):
                if finding.get('application_status') in {'requires_manual_change', 'selected'}:
                    key = f'coverage:{finding["index"]}'
                    if not done.get(key) and not any(step['key'] == key for step in steps):
                        steps.append(dict(key=key, label=f'[{positions.get(str(finding["index"]), "?")}/{len(plan["shots"])}] Plot coverage · Image ID {finding["index"]}', status='failed'))
    report['steps'] = steps
    return dict(version=VERSION, config=config, inputs=digest(inputs(chapter)),
                live_identity=xml_identity(chapter.get_xml()), original=str(chapter.get_xml()),
                draft_xml=str(chapter.get_xml()), report=report, done=done, steps=steps,
                results=results, adopted_legacy=True)


def summary(chapter):
    record = read(chapter)
    if record.get('reset'):
        return None
    if not record:
        record = legacy_checkpoint(chapter, dict(max_passes=3, production=True, continuity=True))
    if not record:
        return None
    current = (record.get('version') == VERSION
               and record.get('live_identity') == xml_identity(chapter.get_xml())
               and record.get('inputs') == digest(inputs(chapter)))
    steps = deepcopy(record.get('steps', []))
    images = list(chapter.images())
    total_images = len(images)
    positions = {str(image['index']): number for number, image in enumerate(images, 1)}
    for step in steps:
        parts = step.get('key', '').split(':')
        if len(parts) >= 2 and parts[0] == 'coverage':
            title = 'Correct plot coverage' if 'correction' in parts else 'Plot coverage'
            step['label'] = f'[{positions.get(parts[1], "?")}/{total_images}] {title} · Image ID {parts[1]}'
    return dict(current=current, steps=steps,
                complete=bool(record.get('done', {}).get('complete')),
                resumed=record.get('resumed', False))


class DirectorProgress:
    def __init__(self, chapter, config, *, resume=True, save_report=None):
        self.chapter = chapter
        self.config = config
        self.save_report = save_report
        self.expected_inputs = inputs(chapter, config['production'])
        self.script = script_identity(chapter.get_xml())
        saved = read(chapter) if resume else {}
        if resume and not saved and config['production']:
            saved = legacy_checkpoint(chapter, config)
        self.resumed = bool(saved and saved.get('version') == VERSION
                            and saved.get('config') == config
                            and saved.get('live_identity') == xml_identity(chapter.get_xml())
                            and saved.get('inputs') == digest(self.expected_inputs))
        self.record = saved if self.resumed else dict(
            version=VERSION, config=config, done={}, steps=[], results={})
        self.record['resumed'] = self.resumed
        self.retry_keys = {step['key'] for step in self.record['steps']
                           if step['status'] in {'failed', 'running'}} if self.resumed else set()
        self.active = None

    def done(self, key):
        return self.record['done'].get(key, False)

    def result(self, key):
        return deepcopy(self.record['results'][key])

    def llm_for(self, llm, key):
        if not getattr(self.chapter, '_director_fresh_review', False) and key not in self.retry_keys and not (key == 'outline' and any(
                retry.startswith('outline:') for retry in self.retry_keys)):
            return llm
        # Failed model responses may live in the general prompt cache. A retry
        # must get a new assessment for the failed unit, not that cached failure.
        def prompt(text, **kwargs):
            return llm.json_prompt(text, **dict(kwargs, force=True))
        def text_prompt(text, **kwargs):
            return llm.str_prompt(text, **dict(kwargs, force=True))
        return SimpleNamespace(json_prompt=prompt, str_prompt=text_prompt)

    def _write(self):
        _write_record(self.chapter, self.record)

    def _step(self, key, label, status):
        steps = self.record['steps']
        row = next((row for row in steps if row['key'] == key), None)
        if row is None:
            row = dict(key=key, label=label)
            steps.append(row)
        now = datetime.now(timezone.utc)
        if status == 'running':
            row['started_at'] = now.isoformat()
            row.pop('finished_at', None)
            row.pop('duration_seconds', None)
        elif status in {'complete', 'failed'}:
            start = row.get('started_at')
            try:
                began = datetime.fromisoformat(start).timestamp()
            except (ValueError, TypeError):
                began = now.timestamp()
                row['started_at'] = now.isoformat()
            row['finished_at'] = now.isoformat()
            row['duration_seconds'] = max(0, now.timestamp() - began)
        row['status'] = status

    def start(self, key, label, report):
        self.active = (key, label)
        self._step(key, label, 'running')
        self.publish(report)
        self._write()

    def publish(self, report):
        report['steps'] = deepcopy(self.record['steps'])
        self.save_report(self.chapter, report)

    def save(self, report, draft, original, *, allow_updates=()):
        """
        Save the current state of the chapter review.

        Parameters:
        - report: The report to save.
        - draft: The draft XML of the chapter.
        - original: The original XML of the chapter.
        - allow_updates: A tuple of keys that are allowed to be updated without raising an error.
        """
        self.chapter.load_xml(force=True)
        if xml_identity(self.chapter.get_xml()) != xml_identity(original):
            raise ValueError('Chapter plan changed during director review; run the updated plan again')
        current = inputs(self.chapter, self.config['production'])
        if script_identity(self.chapter.get_xml()) != self.script:
            raise ValueError('Chapter script changed during director review; run the updated script again')

        for key in current:
            if key not in allow_updates and current[key] != self.expected_inputs[key]:
                if key in ('characters', 'props'):
                    raise DirectorInputsChanged(
                        f'Director character/prop data changed during preparation ({key}); review the updated inputs again')
                raise ValueError(f'{key} data changed during preparation; run the review again')

        self.expected_inputs = current
        self.record.update(inputs=digest(current), live_identity=xml_identity(original),
                           original=original, draft_xml=str(draft.get_xml()), report=deepcopy(report))
        self._write()

    def finish(self, key, label, report, draft, original, result=None):
        self.record['done'][key] = True
        if result is not None:
            self.record['results'][key] = deepcopy(result)
        self._step(key, label, 'complete')
        allowed = ('plot_analysis',) if key == 'outline' else (
            ('characters', 'local_characters') if key == 'character_descriptions' or key.startswith('character_description:') else
            ('characters', 'local_characters', 'props') if key == 'metadata' else ())
        try:
            self.publish(report)
            self.save(report, draft, original, allow_updates=allowed)
        except Exception:
            self.record['done'].pop(key, None)
            self.record['results'].pop(key, None)
            self.active = (key, label)
            raise
        self.active = None

    def fail(self, report):
        if self.active:
            self._step(*self.active, 'failed')
        # Keep the last successful draft/report as the resume point. The report
        # on disk still exposes the failed review and its full traceback.
        self.publish(report)
        self._write()


def reset(chapter):
    with lock(chapter).acquire(timeout=0):
        # A tombstone also prevents the older blocked report being adopted as
        # progress again immediately after an explicit reset.
        _write_record(chapter, dict(version=VERSION, reset=True))
