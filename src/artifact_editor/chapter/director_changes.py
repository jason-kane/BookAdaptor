"""Chapter-scoped editorial proposals and explicit human decisions."""
from copy import copy, deepcopy
from datetime import datetime, timezone
from hashlib import sha256
from difflib import SequenceMatcher
import json
from pathlib import Path
import re
import uuid
import traceback

from bs4 import BeautifulSoup
from filelock import FileLock

from .director import (editable_image_field, plan_snapshot,
                       validate_review, _apply_patches, _commit_draft,
                       APPLY_CONFIDENCE_PERCENT, APPROVAL_CONFIDENCE_PERCENT, ensure_importance)
from .plot_outline import load_plot_analysis, load_director_guidance, narration

TERMINAL_REVIEWS = {'approved', 'reviewed', 'applied', 'blocked'}
DECISIONS = {'approve', 'modify', 'deny'}


def _folder(chapter):
    import const
    return Path(const.LIBRARY_DIR) / chapter.get_chapterdir() / chapter.language


def _path(chapter, identity):
    return _folder(chapter) / 'director-changes' / (uuid.UUID(identity).hex + '.json')


def _lock(chapter):
    path = _folder(chapter) / 'director-changes.lock'
    path.parent.mkdir(parents=True, exist_ok=True)
    return FileLock(str(path))


def _save(chapter, record):
    path = _path(chapter, record['id'])
    path.parent.mkdir(parents=True, exist_ok=True)
    record['updated_at'] = datetime.now(timezone.utc).isoformat()
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        temporary.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return record


def read(chapter, identity):
    record = json.loads(_path(chapter, identity).read_text(encoding='utf-8'))
    for proposal in record.get('proposals', []):
        ensure_importance(proposal['issue'])
    return record


def _hash(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _source(chapter):
    from artifact_editor.genres import load_book_genres
    from .director_reset import generation
    identity = {'narration': narration(chapter), 'guidance': load_director_guidance(chapter),
                'genres': load_book_genres(chapter)}
    current_generation = generation(chapter)
    if current_generation is not None:
        identity['generation'] = current_generation
    return _hash(identity)


def _plan_identity(chapter):
    # Include selected media, styles, structure, scene attributes and all prose;
    # typed PostgreSQL values and XML whitespace normalize through serialization.
    tree = BeautifulSoup(str(chapter.get_xml()), 'xml')
    return _hash([(tag.name, sorted((key, str(value)) for key, value in tag.attrs.items()),
                   ' '.join(tag.get_text().split()) if tag.name in {'phrase', 'section'} else '')
                  for tag in tree.find_all(True)])


def prepared_review(chapter):
    """A finished preparation, including a blocked review, may be processed."""
    path = _folder(chapter) / 'director-review.json'
    if not path.is_file() or not load_plot_analysis(chapter):
        return None
    from artifact_editor.genres import load_book_genres
    report = json.loads(path.read_text(encoding='utf-8'))
    source = '\n\n'.join(p.get_text(' ', strip=True) for p in chapter.get_xml().find_all('phrase'))
    if (report.get('status') not in TERMINAL_REVIEWS or not report.get('before')
            or report.get('genres') != load_book_genres(chapter)
            or report.get('source_text') != source
            or report.get('director_guidance', '') != load_director_guidance(chapter)):
        return None
    return report


def batch_importance(chapter, report):
    """Use the current decision queue, or prepared findings before processing."""
    from .director import importance_summary
    pointer = _folder(chapter) / 'director-changes-latest.json'
    if pointer.is_file():
        record = read(chapter, json.loads(pointer.read_text())['id'])
        if record.get('review_id') == report.get('review_id') and record.get('status') == 'ready':
            try:
                _current(chapter, record)
            except ValueError:
                pass
            else:
                return importance_summary(p['issue'] for p in record['proposals'] if p['status'] == 'pending')
    seen, issues = set(), []
    for result in report.get('passes', []):
        for issue in result.get('issues', []):
            if (issue.get('application_status') not in {'prepared', 'pending_approval', 'selected'}
                    or not (issue.get('changes') or issue.get('structure'))
                    or issue.get('confidence_percent', 0) < APPROVAL_CONFIDENCE_PERCENT):
                continue
            identity = _hash({key: issue.get(key) for key in ('target', 'index', 'changes', 'structure')})
            if identity not in seen:
                issues.append(issue)
                seen.add(identity)
    return importance_summary(issues)


def _catalog(chapter):
    from artifact_editor.characters.characters import get_book_catalog
    catalog = get_book_catalog(chapter)
    if getattr(chapter, 'config', {}).get('vignette_chapters') is True:
        from .director import review_characters
        return review_characters(chapter, catalog, (load_plot_analysis(chapter) or {}).get('beats', ()))
    return catalog


def start(chapter, *, fresh=False):
    """Reserve one durable session; replayed clicks reopen its wizard."""
    with _lock(chapter):
        chapter.load_xml(force=True)
        review = prepared_review(chapter)
        if review is None:
            raise ValueError('Run Prepare and Review for the current script and guidance first.')
        pointer = _folder(chapter) / 'director-changes-latest.json'
        if pointer.is_file():
            current = read(chapter, json.loads(pointer.read_text())['id'])
            if (current['review_id'] == review.get('review_id') and current['source_identity'] == _source(chapter)
                    and current['plan_identity'] == _plan_identity(chapter)
                    and current['status'] in {'queued', 'running', 'ready'}):
                return current, False
        identity = uuid.uuid4().hex
        record = dict(id=identity, job_id=identity, review_id=review.get('review_id'), status='queued',
                      source_identity=_source(chapter), plan_identity=_plan_identity(chapter),
                      created_at=datetime.now(timezone.utc).isoformat(), proposals=[], error='',
                      progress=0, message='Queued for Director comparisons')
        _save(chapter, record)
        temporary = pointer.with_name(pointer.name + '.' + uuid.uuid4().hex + '.tmp')
        try:
            temporary.write_text(json.dumps({'id': identity}))
            temporary.replace(pointer)
        finally:
            temporary.unlink(missing_ok=True)
        return record, True


def _current(chapter, record):
    if record['source_identity'] != _source(chapter):
        raise ValueError('The script, book genres or Director guidance changed. Prepare and Review again before processing changes.')
    if record['plan_identity'] != _plan_identity(chapter):
        raise ValueError('The chapter plan changed since these comparisons were prepared. Start Process Changes again.')


def _complete_candidate(chapter, issue):
    """Materialize the model's complete still description for both renderer paths."""
    image = chapter.get_xml().find('image', index=str(issue.get('index', '')))
    if image is None or issue.get('target') != 'image':
        return
    changes = issue.get('changes')
    if not isinstance(changes, dict):
        return
    protected = image.get('source_image') or image.get('workflow_image_template') == 'source.chapter'
    still = changes.get('description') or changes.get('prompt')
    if (not still and image.has_attr('sequence_parent')
            and set(changes) - {'animation_prompt', 'extension_prompt'}):
        # A previous approved proposal can turn this shot into an extension
        # after the batch was prepared. Reuse its current composition as the
        # starting prompt, then carry the newly changed shot details into the
        # transformation instead of retrying an incomplete saved proposal.
        still = image.get('description') or image.get('prompt')
    if not protected and isinstance(still, str) and still.strip():
        # No extra staging is inferred here. The same proposed starting
        # composition must reach the still renderer and extension renderer.
        changes.setdefault('prompt', still)
        if image.has_attr('sequence_parent') and not changes.get('extension_prompt', '').strip():
            transformation = 'Recompose the inherited frame into this starting composition: ' + still
            detail_fields = ('setting', 'tod', 'camera', 'focus_character', 'scene_characters', 'scene_props')
            details = [f'{field.replace("_", " ")}: {changes[field]}' for field in detail_fields
                       if changes.get(field) and str(changes[field]) not in still]
            if details:
                transformation += ' Also reflect these updated shot details: ' + '; '.join(details) + '.'
            changes['extension_prompt'] = transformation


def _validate_candidate(chapter, issue, catalog, *, prepared=False):
    if not prepared and (issue.get('structure') is not None or issue.get('target') != 'image'):
        raise ValueError('These comparisons support existing whole shots only.')
    if issue.get('manual_change_required'):
        raise ValueError('A comparison must offer an editable change, not an unsupported timeline operation.')
    if not issue.get('changes') and not (prepared and issue.get('structure')):
        raise ValueError('A comparison must contain a proposed change.')
    result = {'summary': issue.get('title', 'Director proposal'), 'issues': [issue]}
    patches = validate_review(result, chapter, '\n\n'.join(
        p.get_text(' ', strip=True) for p in chapter.get_xml().find_all('phrase')), catalog)
    if issue.get('validation_status') != 'source_verified':
        raise ValueError(issue.get('validation_error', 'The proposal has no source evidence.'))
    image = patches[0][0]
    if image.name == 'scene':
        return patches
    if image.get('source_image') or image.get('workflow_image_template') == 'source.chapter':
        if set(issue['changes']) - {'animation_prompt'}:
            raise ValueError('Original illustrations may only receive animation proposals.')
    if image.get('do_not_animate') == '1' and issue['changes'].get('animation_prompt', '').strip():
        raise ValueError('This shot is opted out of animation; preserve that choice.')
    if (image.has_attr('sequence_parent')
            and set(issue['changes']) - {'animation_prompt'}
            and not issue['changes'].get('extension_prompt', '').strip()):
        raise ValueError('A changed extension needs a complete transformation prompt.')
    return patches


def _proposal_snapshot(chapter, issue, catalog):
    plan = plan_snapshot(chapter, catalog)
    if issue['target'] == 'image':
        return next(shot for shot in plan['shots'] if shot['index'] == str(issue['index']))
    scene = chapter.get_xml().find('scene', index=str(issue['index']))
    return dict(index=str(issue['index']), metadata=dict(scene.attrs))


def prompt_diffs(proposal):
    """Build aligned, escaped-at-render-time token diffs for this latest proposal."""
    if not proposal or proposal.get('issue', {}).get('target') != 'image':
        return []
    before_metadata = proposal.get('before', {}).get('metadata', {})
    changes = proposal.get('issue', {}).get('changes', {})
    result = []
    for field, after_value in changes.items():
        if field != 'prompt' and not field.endswith('_prompt'):
            continue
        before = before_metadata.get(field) or ''
        after = after_value or ''
        if before == after:
            continue
        old_tokens = re.findall(r'\s+|[\w]+|[^\w\s]', before, flags=re.UNICODE)
        new_tokens = re.findall(r'\s+|[\w]+|[^\w\s]', after, flags=re.UNICODE)
        old_parts, new_parts = [], []
        old_focused = new_focused = False
        for operation, old_start, old_end, new_start, new_end in SequenceMatcher(
                None, old_tokens, new_tokens, autojunk=False).get_opcodes():
            if operation == 'equal':
                old_parts.extend(dict(text=token, changed=False, focus=False)
                                 for token in old_tokens[old_start:old_end])
                new_parts.extend(dict(text=token, changed=False, focus=False)
                                 for token in new_tokens[new_start:new_end])
                continue
            old_chunk = old_tokens[old_start:old_end]
            new_chunk = new_tokens[new_start:new_end]
            if old_chunk:
                old_focus = not old_focused
                old_parts.extend(dict(text=token, changed=True,
                                      focus=old_focus and position == 0)
                                 for position, token in enumerate(old_chunk))
                old_focused = True
            elif not old_focused:
                old_parts.append(dict(text='', changed=False, focus=True, anchor=True))
                old_focused = True
            if new_chunk:
                new_focus = not new_focused
                new_parts.extend(dict(text=token, changed=True,
                                      focus=new_focus and position == 0)
                                 for position, token in enumerate(new_chunk))
                new_focused = True
            elif not new_focused:
                new_parts.append(dict(text='', changed=False, focus=True, anchor=True))
                new_focused = True
        result.append(dict(field=field, before=old_parts, after=new_parts))
    return result


def generate(chapter, identity, progress=None, *, catalog=None):
    """Process saved preparation findings; production makes no new model calls."""
    from .director import _select_patches
    from artifact_editor.props.props import get_all_props
    advance = progress or (lambda percent, message: None)
    with _lock(chapter):
        record = read(chapter, identity)
        if record['status'] != 'queued':
            return record
        chapter.load_xml(force=True)
        _current(chapter, record)
        review = prepared_review(chapter)
        if review is None or review.get('review_id') != record['review_id']:
            raise ValueError('Prepare and Review again before processing changes.')
        record.update(status='running', progress=10, message='Loading prepared Director changes')
        _save(chapter, record)
    try:
        catalog = catalog if catalog is not None else _catalog(chapter)
        if (review.get('process_baseline') is not None
                and plan_snapshot(chapter, catalog) != review['process_baseline']):
            raise ValueError('The chapter plan changed after preparation. Run Prepare and Review again.')
        props = get_all_props(chapter)
        draft = copy(chapter)
        draft.soup = BeautifulSoup(str(chapter.get_xml()), 'xml')
        draft.save_image = lambda image: None
        proposals, rejected, seen = [], [], set()
        passes = list(review.get('passes', []))
        if review.get('preparation_only'):
            baseline = {shot['index']: shot for shot in review.get('process_baseline', {}).get('shots', [])}
            completions = []
            for shot in review['before']['shots']:
                if shot['index'] not in baseline:
                    continue
                live = baseline[shot['index']]['metadata']
                changes = {key: shot['metadata'][key] for key in ('prompt', 'animation_prompt')
                           if not live.get(key) and shot['metadata'].get(key)}
                if changes:
                    completions.append(dict(target='image', index=shot['index'],
                        reason='Complete the still and animation directions prepared during analysis.',
                        source_quote=shot['source_passage'], confidence_percent=100,
                        manual_change_required=False, changes=changes))
            passes.insert(0, dict(summary='Prepared missing directions', issues=completions))
        for result in passes:
            for finding in result.get('issues', []):
                if finding.get('application_status') in {
                        'applied', 'coverage_verified', 'no_change_proposed', 'skipped_duplicate'}:
                    continue
                issue = deepcopy(finding)
                ensure_importance(issue)
                issue.setdefault('title', issue['reason'][:120])
                issue.setdefault('problem', issue['reason'])
                issue.setdefault('expected_result', issue['reason'])
                identity_key = _hash({key: issue.get(key) for key in ('target', 'index', 'changes', 'structure')})
                if identity_key in seen:
                    continue
                seen.add(identity_key)
                if (issue.get('confidence_percent', 0) < APPROVAL_CONFIDENCE_PERCENT
                        or issue.get('application_status', '').startswith('skipped_')):
                    rejected.append(dict(index=issue['index'], title=issue['title'],
                                         reason=issue.get('validation_error') or 'Confidence below 50%.'))
                    continue
                if issue['target'] == 'image' and not issue.get('structure'):
                    _complete_candidate(draft, issue)
                before = _proposal_snapshot(draft, issue, catalog)
                check = dict(summary=result['summary'], review_kind=result.get('review_kind'), issues=[issue])
                try:
                    patches = _validate_candidate(draft, issue, catalog, prepared=True)
                    patches = _select_patches(check, patches, chapter=draft, approved=True)
                    if not patches:
                        raise ValueError(issue.get('validation_error') or 'No applicable change.')
                    _apply_patches(draft, patches, catalog, props)
                except ValueError as error:
                    rejected.append(dict(index=issue['index'], title=issue['title'], reason=str(error)))
                    continue
                after = _proposal_snapshot(draft, issue, catalog)
                fields = {key: after['metadata'].get(key, '')
                          for key in before['metadata'].keys() | after['metadata'].keys()
                          if before['metadata'].get(key) != after['metadata'].get(key)
                          and (editable_image_field(key, catalog) if issue['target'] == 'image'
                               else key in {'description', 'tod', 'lighting_direction', 'lighting_source', 'lighting_quality'})}
                if not fields and not issue.get('structure'):
                    continue
                issue['changes'] = fields
                created_scene = (draft.get_xml().find('image', index=issue['index']).find_previous('scene')
                                 if (issue.get('structure') or {}).get('operation') == 'add_scene' else None)
                proposals.append(dict(id=uuid.uuid4().hex, status='pending', revision=0, prepared=True,
                                      created_scene_index=str(created_scene['index']) if created_scene is not None else None,
                                      issue=issue, original_issue=deepcopy(issue), before=before, after=after,
                                      modified=False, note=''))
        with _lock(chapter):
            chapter.load_xml(force=True)
            _current(chapter, record)
            record.update(status='ready', proposals=proposals, rejected_proposals=rejected,
                          catalog_tags=list(catalog), summary='Prepared Director findings. No new analysis was run.')
            _save(chapter, record)
        record = _apply_automatic(chapter, record)
        advance(100, record['message'])
        return record
    except Exception as error:
        with _lock(chapter):
            record = read(chapter, identity)
            if record.get('status') == 'cleared':
                return record
            recoverable = any(p.get('apply_intent') for p in record.get('proposals', []))
            record.update(status='ready' if recoverable else 'failed', error=str(error), traceback=traceback.format_exc())
            _save(chapter, record)
        raise


def retry_failed(chapter, identity):
    """Requeue one failed comparison only while its prepared inputs still match."""
    with _lock(chapter):
        record = read(chapter, identity)
        if record.get('status') not in {'failed', 'running'}:
            return record
        chapter.load_xml(force=True)
        _current(chapter, record)
        review = prepared_review(chapter)
        if review is None or review.get('review_id') != record.get('review_id'):
            raise ValueError('Prepare and Review again before retrying these changes.')
        record.update(status='queued', error='', traceback=None, progress=0,
                      message='Retrying the failed Director comparison task')
        _save(chapter, record)
        return record


def _apply_automatic(chapter, record):
    """Resume unprocessed high-confidence proposals through the durable decision path."""
    for proposal in record['proposals']:
        if proposal['status'] == 'pending' and proposal['issue']['confidence_percent'] > APPLY_CONFIDENCE_PERCENT:
            try:
                record = decide(chapter, record['id'], proposal['id'], 'approve', proposal['revision'], automatic=True)
            except ValueError as error:
                # A structural dependency may need a lower-confidence proposal first.
                with _lock(chapter):
                    record = read(chapter, record['id'])
                    saved = next(p for p in record['proposals'] if p['id'] == proposal['id'])
                    saved['note'] = str(error)
                    _save(chapter, record)
    applied = sum(p.get('automatic', False) and p['status'] == 'approved' for p in record['proposals'])
    pending = sum(p['status'] == 'pending' for p in record['proposals'])
    record.update(progress=100, message=f'{applied} changes auto-applied · {pending} awaiting approval')
    with _lock(chapter):
        _save(chapter, record)
    return record


def decide(chapter, identity, proposal_id, decision, revision, *, changes=None, note='', expected_result=None, automatic=False):
    """Apply only an explicitly approved, validated proposal; Modify previews first."""
    if decision not in DECISIONS or not isinstance(note, str) or len(note) > 4000:
        raise ValueError('Invalid Director decision.')
    from .director_media import sync_report
    with _lock(chapter):
        record = read(chapter, identity)
        if record['status'] != 'ready':
            raise ValueError('Comparisons are not ready for decisions.')
        proposal = next((p for p in record['proposals'] if p['id'] == proposal_id), None)
        if proposal is None:
            raise ValueError('Unknown comparison.')
        if automatic and (decision != 'approve' or proposal['issue']['confidence_percent'] <= APPLY_CONFIDENCE_PERCENT):
            raise ValueError('Automatic application requires confidence above 80%.')
        if proposal['status'] in {'approved', 'denied'}:
            return record  # Replayed submission; never apply twice.
        if type(revision) is not int or revision != proposal['revision']:
            raise ValueError('This comparison was modified in another tab. Reload before deciding.')
        chapter.load_xml(force=True)
        if proposal.get('apply_intent') and _plan_identity(chapter) == proposal.get('intent_plan_identity'):
            sync_report(chapter, proposal['apply_intent'])
            proposal.update(status='approved', decided_at=datetime.now(timezone.utc).isoformat())
            record['plan_identity'] = _plan_identity(chapter)
            return _save(chapter, record)
        _current(chapter, record)
        if decision == 'deny':
            proposal.update(status='denied', note=note, decided_at=datetime.now(timezone.utc).isoformat())
        else:
            catalog = _catalog(chapter)
            issue = deepcopy(proposal['issue'])
            if decision == 'modify':
                if not isinstance(changes, dict) or not changes or set(changes) != set(issue['changes']):
                    raise ValueError('Edit the proposed fields; do not add protected or unrelated fields.')
                if any(not isinstance(value, str) or len(value) > 5000 for value in changes.values()):
                    raise ValueError('Each proposed field must be text of at most 5,000 characters.')
                issue['changes'] = changes
                if expected_result is not None:
                    if not isinstance(expected_result, str) or not expected_result.strip() or len(expected_result) > 600:
                        raise ValueError('Describe the expected result in at most 600 characters.')
                    issue['expected_result'] = expected_result.strip()
            if proposal.get('prepared'):
                _complete_candidate(chapter, issue)
            patches = _validate_candidate(chapter, issue, catalog, prepared=proposal.get('prepared', False))
            baseline = str(chapter.get_xml())
            draft = copy(chapter)
            draft.soup = BeautifulSoup(baseline, 'xml')
            from artifact_editor.genres import load_book_genres
            draft._director_genres_snapshot = load_book_genres(chapter)
            draft._director_guidance_snapshot = load_director_guidance(chapter)
            target = draft.get_xml().find(issue['target'], index=issue['index'])
            # The preview already contains all effective fields, including a complete
            # prompt. Human decisions do not invoke inference or silently rebuild it.
            if proposal.get('prepared'):
                patches = _validate_candidate(draft, issue, catalog, prepared=True)
                from artifact_editor.props.props import get_all_props
                _apply_patches(draft, patches, catalog, get_all_props(chapter))
                if proposal.get('created_scene_index') is not None:
                    scene = draft.get_xml().find('image', index=issue['index']).find_previous('scene')
                    desired = proposal['created_scene_index']
                    if str(scene['index']) != desired:
                        if draft.get_xml().find('scene', index=desired) is not None:
                            raise ValueError('The prepared scene identity is already in use. Prepare and Review again.')
                        scene['index'] = desired
            else:
                target.attrs.update(issue['changes'])
            before = plan_snapshot(chapter, catalog)
            after = plan_snapshot(draft, catalog)
            if proposal.get('prepared') and issue.get('changes') != proposal['issue'].get('changes'):
                # Save any prompt completed for a shot that became an extension
                # after an earlier proposal was approved. Resume can then retry
                # this exact durable decision without rebuilding the batch.
                proposal['issue'] = issue
                proposal['after'] = _proposal_snapshot(draft, issue, catalog)
                proposal['prompt_completed_for_current_plan'] = True
            if decision == 'modify':
                proposal.update(issue=issue, after=_proposal_snapshot(draft, issue, catalog),
                                modified=True, note=note, revision=proposal['revision'] + 1)
            else:
                # Durable intent lets an interrupted approval finish tracking media
                # on retry without overwriting an unrelated edit.
                intent = dict(review_id=proposal['id'], before=before, after=after)
                proposal['note'] = note
                proposal['automatic'] = automatic
                proposal['apply_intent'] = intent
                proposal['intent_plan_identity'] = _plan_identity(draft)
                _save(chapter, record)
                _commit_draft(chapter, draft, baseline, catalog)
                sync_report(chapter, intent)
                proposal.update(status='approved', note=note, decided_at=datetime.now(timezone.utc).isoformat())
                record['plan_identity'] = _plan_identity(chapter)
        return _save(chapter, record)



def previous_feedback(chapter):
    feedback = []
    paths = sorted((_folder(chapter) / 'director-changes').glob('*.json'),
                   key=lambda path: path.stat().st_mtime, reverse=True)
    for path in paths[:10]:
        record = json.loads(path.read_text())
        for proposal in record.get('proposals', []):
            if proposal.get('status') in {'approved', 'denied'} and not proposal.get('automatic'):
                feedback.append({'decision': proposal['status'], 'title': proposal['issue']['title'],
                                 'modified': proposal['modified'], 'note': proposal.get('note', '')})
                if len(feedback) == 20:
                    return feedback
    return feedback


def prepare_and_process(chapter, progress=None):
    """Use the same two sections when a bulk workflow reaches the Director."""
    from .director import direct_chapter
    pointer = _folder(chapter) / 'director-changes-latest.json'
    record = None
    if pointer.is_file():
        current = read(chapter, json.loads(pointer.read_text())['id'])
        review = prepared_review(chapter)
        if (review and review.get('status') != 'blocked'
                and current['review_id'] == review.get('review_id') and current['status'] == 'ready'):
            try:
                _current(chapter, current)
            except ValueError:
                pass
            else:
                record = current
    if record is not None:
        record = _apply_automatic(chapter, record)
    if record is None:
        direct_chapter(chapter, progress=progress, prepare_only=True)
        record, _ = start(chapter)
        record = generate(chapter, record['id'], progress=progress)
    # Bulk workflows may apply only proposals that pass the automatic
    # confidence threshold. Leave the rest pending for the human Process
    # Changes workflow, but do not make those optional proposals a gate for
    # generating the chapter with its current plan.
    return record


def submit(chapter, *, fresh=False):
    """Shared durable submission for the Process Changes entry point."""
    from cpu_queue import connection
    from task_queue import enqueue_task, VIDEO_QUEUE
    from worker_startup import ensure_worker_services
    record, created = start(chapter, fresh=fresh)
    queued = not created
    if record['status'] != 'queued':
        return _apply_automatic(chapter, record) if record['status'] == 'ready' else record
    task = dict(action='chapter_director_changes', job_id=record['id'], changes_id=record['id'],
                author=chapter.author.name, title=chapter.title, chapter_number=chapter.number,
                language=chapter.language, job_type='Director comparisons')
    try:
        # Retry the same atomic submission even after a web process stopped
        # between reserving the session and enqueuing it. The nonce prevents a
        # repeated click from duplicating a durable job or resetting its status.
        # The HTTP wizard polls its record; a queued OOB event would arrive
        # before the redirect has a matching progress element.
        status = dict(task, state='queued', percent=0, message='Queued for Director comparisons')
        with connection() as client:
            enqueue_task(client, VIDEO_QUEUE, task, status_key=f"video_job:{record['id']}",
                         status=status, submission_nonce=record['id'])
        queued = True
        ensure_worker_services()
    except Exception as error:
        with _lock(chapter):
            record = read(chapter, record['id'])
            if record['status'] == 'queued':
                record.update(status='queued' if queued else 'failed', error=str(error), traceback=traceback.format_exc())
                _save(chapter, record)
    return record
