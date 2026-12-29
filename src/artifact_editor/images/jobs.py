"""Image generation jobs run outside the HTTP request."""
import os
import uuid
import logging

import comfy
import const


def generate_timeline_image(chapter, image_index, force=True, *, on_plural_warning=None, check=True):
    """Draw one picture. In Video mode both directors see it, unless ``check`` leaves the second look to the caller."""
    from artifact_editor.textoviva.workflow import default_image_workflow
    from artifact_editor.images.selector.htmx import gather_candidate_images

    image = chapter.get_image(int(image_index))
    if image is None:
        raise ValueError(f"Image {image_index} no longer exists")
    from artifact_editor.chapter.plot_outline import ensure_plot_outline
    ensure_plot_outline(chapter)
    if image.has_attr('sequence_parent') and not image.get('extension_prompt', '').strip():
        from artifact_editor.images.extensions import use_source_frame
        use_source_frame(chapter, image)
        return
    template = image.get('workflow_image_template') or default_image_workflow(chapter, const.DEFAULT_IMAGE_TEMPLATE)
    from artifact_editor.images.source import SOURCE_WORKFLOW

    if template == SOURCE_WORKFLOW:
        raise ValueError('Choose a source image from Chapter Source')
    from artifact_editor.textoviva.workflow import image_workflow_name
    needs_prop_references = image.has_attr('sequence_parent') or 'ref2i.' in str(template)
    template = image_workflow_name(template)
    image['workflow_image_template'] = template
    if needs_prop_references and image.get('scene_props', '').strip():
        from artifact_editor.props.props import ensure_prop_references
        ensure_prop_references(chapter, image)
    saved_seed = image.get('seed')
    checked_generation = image.has_attr('sequence_parent') and bool(image.get('scene_characters', '').strip())
    template_environment = {}
    output_token = None
    previous_candidates = set(gather_candidate_images(image, chapter)) if force or checked_generation else set()
    if force or checked_generation:
        import random

        seed = random.SystemRandom().randrange(0, 2**32)
        output_token = uuid.uuid4().hex
        image['seed'] = str(seed)
        template_environment = {
            'SEED': seed,
            'FILENAME_PREFIX': (
                f'{chapter.nice}_img_{int(image_index)}_{template}_{output_token}'
            ),
        }
    if image.has_attr('sequence_parent'):
        from artifact_editor.images.extensions import EXTENSION_WORKFLOW, workflow_inputs, source_signature
        template = EXTENSION_WORKFLOW
        image['workflow_image_template'] = template
        template_environment.update(workflow_inputs(chapter, image))
        image['seed'] = str(template_environment['SEED'])
        extension_signature = source_signature(chapter, image)
    from artifact_editor import presentation
    filmed = presentation.is_video(chapter) and not image.has_attr('sequence_parent')
    if filmed:
        from artifact_editor import directors
        directors.of(chapter).before_drawing([image])
    from artifact_editor.chapter.scenes import ensure_scene_reference
    ensure_scene_reference(chapter, image)
    contract = None
    if image.has_attr('sequence_parent') and image.get('scene_characters', '').strip():
        from artifact_editor.images.cast_quality import expected_cast
        contract = expected_cast(chapter, image)
        if contract and contract.get('excluded_portraits'):
            template_environment['EXCLUDED_PORTRAITS'] = contract['excluded_portraits']
        if contract:
            template_environment['SUPPORTING_PORTRAITS'] = [
                role['name'] for role in contract['characters'].values() if role.get('quantity') == 1
            ]
    from artifact_editor.images.cast_quality import MAX_ATTEMPTS, cast_instruction, review_candidate, repair_instruction, repair_from_review
    original_seed = image.get('extension_seed')
    accepted = False
    feedback = ''
    repair = None
    repair_image = None
    fallback = None
    best_cleanup = None
    try:
        if contract is not None:
            from artifact_editor.images.cast_quality import candidate_allowed
            selected_path = chapter.get_image_filename(image)
            if selected_path and not candidate_allowed(selected_path):
                if image.get('extension_source_signature') == extension_signature:
                    repair = repair_from_review(selected_path, contract, image.get('extension_prompt', ''))
                    repair_image = selected_path if repair else None
                import random
                image['extension_seed'] = str((int(image['extension_seed']) + random.SystemRandom().randrange(1, 2**32)) % 2**32)
                template_environment.update(workflow_inputs(chapter, image))
                image['seed'] = image['extension_seed']
        limit = MAX_ATTEMPTS if contract is not None else 1
        attempt = 0
        while attempt < limit:
            attempt += 1
            if attempt > 1:
                import random
                seed = (int(image['extension_seed']) + random.SystemRandom().randrange(1, 2**32)) % 2**32
                image['extension_seed'] = str(seed)
                template_environment.update(workflow_inputs(chapter, image))
                image['seed'] = str(seed)
                output_token = uuid.uuid4().hex
                template_environment['FILENAME_PREFIX'] = f'{chapter.nice}_img_{int(image_index)}_{template}_{output_token}'
            if contract is not None:
                from comfy import workflow_progress
                report = workflow_progress.get()
                if report:
                    report(0, f'Image {image_index} · Cast check attempt {attempt}/{limit}')
                if attempt == MAX_ATTEMPTS:
                    from artifact_editor.images.cast_quality import empty_scene
                    if report:
                        report(0, f'Image {image_index} · Removing everyone for the final redraw')
                    try:
                        base, review = empty_scene(chapter, image, template, template_environment['IMAGE_1'],
                                                   random.SystemRandom().randrange(2**32), attempt)
                    except Exception as error:
                        if fallback is None:
                            raise
                        feedback = f'Empty-scene redraw unavailable: {error}'
                        break
                    if not review['accepted']:
                        feedback = 'Could not verify an empty scene. ' + review['feedback']
                        break
                    if report:
                        report(0, f'Image {image_index} · Redrawing cast from a new camera position')
                    template_environment.pop('CAST_REPAIR_IMAGE', None)
                    edit = image['extension_prompt'].strip()
                    roles = contract['characters'].values()
                    # The reviewed extension already describes this action. A second
                    # retelling of a crowded scene can introduce more bystanders.
                    compact = len(roles) >= 3 and all(
                        role.get('quantity', 1) == 1 and 'In this shot:' in role.get('description', '')
                        for role in roles)
                    if image.get('auto_visual_plan') == '1' and not compact:
                        from artifact_editor.chapter.plot_outline import shot_plot_context
                        edit += shot_plot_context(chapter, image)
                    template_environment.update(
                        IMAGE_1=base, CAST_REBUILD=True, FINAL_CAST=contract['characters'],
                        PROMPT=(cast_instruction(contract) + 'Use <image1> as the empty setting. '
                                'Move the camera to a different side of the scene, roughly 90 degrees '
                                'around the action. Show a new background angle and clearly changed '
                                'foreground overlaps and perspective. A crop or zoom is insufficient. '
                                'Preserve the setting, lighting, visual style and requested action. '
                                'Requested change: ' + edit + ' Use the new camera position '
                                'even if the request describes the previous viewpoint.'))
                    if compact:
                        template_environment['PROMPT'] = (
                            f'Place exactly {len(roles)} people in the empty setting of <image1>. '
                            'Use one person per portrait below, each only once. The names in the '
                            'shot description refer to those same people. Preserve the lighting and style. '
                            'Move the camera around the group to a different angle. '
                            + edit)
                elif repair:
                    template_environment.pop('CAST_REBUILD', None)
                    template_environment.pop('FINAL_CAST', None)
                    template_environment['CAST_REPAIR_IMAGE'] = repair_image
                    template_environment['PROMPT'] = repair
                else:
                    template_environment.pop('CAST_REPAIR_IMAGE', None)
                    if feedback:
                        template_environment['CAST_REBUILD'] = True
                    template_environment['PROMPT'] = cast_instruction(contract, feedback) + template_environment['PROMPT']
            workflow = chapter.get_workflow(
                image, workflow_name=template, video_index=None,
                template_environment=dict(template_environment),
            )
            comfy.run_workflow_fn(workflow)
            candidates = gather_candidate_images(image, chapter)
            if force or contract is not None:
                fresh_candidates = [candidate for candidate in candidates
                                    if output_token and output_token in os.path.basename(candidate)]
                if not fresh_candidates and not (contract is not None and attempt == MAX_ATTEMPTS):
                    fresh_candidates = [candidate for candidate in candidates if candidate not in previous_candidates]
                candidates = fresh_candidates
            if not candidates:
                raise ValueError('Image generation did not produce a new image')
            candidate = candidates[0]
            if contract is not None:
                result = review_candidate(candidate, contract, seed=int(image['extension_seed']), attempt=attempt)
                if not result['accepted']:
                    from artifact_editor.images.cast_quality import candidate_score
                    score = candidate_score(contract, result['inventory'])
                    if fallback is None or score < fallback[0]:
                        fallback = (score, candidate, result, image['seed'], image['extension_seed'])
                    feedback = result['feedback']
                    from artifact_editor.images.cast_quality import isolated_extras
                    extras = isolated_extras(contract, result['inventory'])
                    if 0 < len(extras) <= 2 and (best_cleanup is None or len(extras) <= best_cleanup[0]):
                        best_cleanup = (len(extras), candidate, result['inventory'])
                    if attempt == MAX_ATTEMPTS and best_cleanup:
                        # A redraw can be worse than an earlier candidate. Only
                        # repair an image with every required identity present.
                        _, repair_image, inventory = best_cleanup
                        repair = repair_instruction(contract, inventory)
                        if repair:
                            limit += 1
                    if attempt == limit:
                        break
                    if attempt < MAX_ATTEMPTS:
                        repair = (repair_instruction(contract, result['inventory'])
                                  if attempt + 1 < MAX_ATTEMPTS else None)
                        repair_image = candidate if repair else None
                    previous_candidates.update(candidates)
                    continue
            accepted = True
            break
        if not accepted and fallback is not None:
            from artifact_editor.images.cast_quality import accept_best_candidate, plural_shortfalls
            _, candidate, review, image['seed'], image['extension_seed'] = fallback
            warning = accept_best_candidate(candidate, review)
            logging.getLogger(__name__).warning('Image %s: %s %s', image_index, feedback, warning)
            if on_plural_warning is not None and plural_shortfalls(contract, review['inventory']):
                on_plural_warning(image_index, warning)
            from comfy import workflow_progress
            report = workflow_progress.get()
            if report:
                report(0, f'Image {image_index} · Keeping best available image. {warning}')
            accepted = True
        if not accepted:
            raise ValueError(f'Character validation failed after {attempt} attempts. Image {image_index}. {feedback} '
                             'The previously selected image and animation were preserved.')
    finally:
        if not accepted and image.has_attr('sequence_parent'):
            if saved_seed is None:
                image.attrs.pop('seed', None)
            else:
                image['seed'] = saved_seed
            if original_seed is None:
                image.attrs.pop('extension_seed', None)
            else:
                image['extension_seed'] = original_seed
    if image.has_attr('sequence_parent'):
        extension_signature = source_signature(chapter, image)
    image['src'] = os.path.basename(candidate)
    image['image_generation_id'] = uuid.uuid4().hex
    if image.has_attr('sequence_parent') or image.has_attr('sequence_seed'):
        import time
        image['animation_invalidated_ns'] = str(time.time_ns())
        image.attrs.pop('animated_src', None)
    if image.has_attr('sequence_parent'):
        image['extension_source_signature'] = extension_signature
    if filmed:
        from artifact_editor.images.still_prompt import final_prompt
        image['final_prompt'] = final_prompt(template_environment.get('FILENAME_PREFIX', ''))
    chapter.save_image(image)
    from artifact_editor.images.completions import publish_image_completion
    publish_image_completion(chapter, image)
    if filmed and check:
        check_stills(chapter, [image_index])
    if image.has_attr('sequence_parent'):
        return image['extension_seed']


# The second director: every still in Video mode is looked at after it is drawn and before its clip is made.

MAX_REDRAWS = 3
SETTLED = ('pass', 'flag', 'unsure', 'held', 'released')


def needs_check(chapter, image, *, drawn=False):
    """Whether the second director still has to look at a picture. ``drawn`` ones have an outdated clip, if any."""
    from pathlib import Path

    from artifact_editor.images.animation_source import animation_filename
    from artifact_editor.images.cast_quality import still_state
    from artifact_editor.images.source import SOURCE_WORKFLOW

    path = chapter.get_image_filename(image)
    if (not path or not os.path.isfile(path) or image.has_attr('sequence_parent') or image.get('source_image')
            or image.get('workflow_image_template') == SOURCE_WORKFLOW or still_state(image) in SETTLED):
        return False
    folder = Path(const.LIBRARY_DIR) / chapter.get_paragraph_dir(image.find_parent('paragraph')['index'])
    return drawn or still_state(image) == 'checking' or not animation_filename(image, folder)


def check_stills(chapter, indices=None, *, progress=None):
    """Look at drawn stills, and draw those with a clear mistake again. Other books have no second director.

    Everything waiting is looked at before anything is drawn again, so the GPU changes hands once each round. What was
    found and drawn is saved on each picture as it happens, so a stopped run goes on where it was.
    """
    from artifact_editor import presentation
    from comfy import workflow_progress

    if not presentation.is_video(chapter):
        return []
    report = progress or workflow_progress.get() or (lambda percent, message: None)
    wanted = None if indices is None else {str(index) for index in indices}
    waiting = [str(image['index']) for image in chapter.images()
               if (wanted is None or str(image['index']) in wanted) and needs_check(chapter, image, drawn=wanted is not None)]
    checked, total, looks = list(waiting), max(1, len(waiting)), 0
    while waiting:
        plans = []
        for number, index in enumerate(waiting, 1):
            report(min(99, 100 * looks / (total * 2)), f'Second director · [{number}/{len(waiting)}] Checking Image {index}')
            looks += 1
            if plan := _look_at(chapter, index):
                plans.append((index, plan))
        for number, (index, plan) in enumerate(plans, 1):
            report(min(99, 100 * looks / (total * 2)), f"Second director · [{number}/{len(plans)}] Image {index} · {plan['says']}")
            _draw_again(chapter, index, plan)
        waiting = [index for index, _ in plans]
    if checked:
        report(100, told(chapter, checked))
    return checked


def told(chapter, indices):
    """What the second director decided about some pictures, in a line."""
    from artifact_editor.images.cast_quality import still_state
    states = [still_state(image) for image in chapter.images() if str(image['index']) in {str(index) for index in indices}]
    counts = [(states.count('pass'), 'fine'), (states.count('flag'), 'to look at'), (states.count('unsure'), 'unsure'),
              (states.count('held'), 'held back')]
    return f'Second director: {len(indices)} checked · ' + ', '.join(f'{count} {word}' for count, word in counts if count)


def _fresh(chapter, index, src=None):
    """The picture as it is saved now, or None if it is gone or somebody chose another still meanwhile."""
    chapter.load_xml(force=True)
    image = chapter.get_image(int(index))
    from artifact_editor.images.cast_quality import still_state
    if image is None or (src is not None and (image.get('src') != src or still_state(image) == 'released')):
        return None
    return image


def _keep(chapter, image, attempts):
    """Save the verdict and let open pages know. A picture deleted meanwhile stays deleted."""
    import json

    from artifact_editor.chapter_errors import RecordDeletedError
    from artifact_editor.images.completions import publish_image_completion

    image['still_attempts'] = json.dumps(attempts, ensure_ascii=False)
    image['still_checked'] = image['src']
    image.attrs.setdefault('image_generation_id', uuid.uuid4().hex)
    try:
        chapter.save_image(image)
    except RecordDeletedError:
        return
    publish_image_completion(chapter, image)


def _look_at(chapter, index):
    """Judge a still, save that, and return how to draw it again, or None if it stays."""
    import json
    from pathlib import Path

    from artifact_editor.images import cast_quality

    image = _fresh(chapter, index)
    if image is None:
        return None
    src, path = image['src'], chapter.get_image_filename(image)
    try:
        review = cast_quality.review_still(chapter, image, path)
    except ValueError as error:  # The model gave no usable answer. That says nothing about the picture.
        review = {'verdict': 'unsure', 'defects': [], 'act_on': [], 'score': [1, 0, 0], 'contract': None, 'inventory': None,
                  'reason': f'The check gave no usable answer. {error}'}
    image = _fresh(chapter, index, src)
    if image is None:
        return None
    attempts = cast_quality.still_attempts(image)
    entry = next((row for row in attempts if row['file'] == src), None)
    if entry is None:
        attempts = [entry := {'file': src, 'seed': image.get('seed', ''), 'how': 'first drawing'}]
    entry.update(verdict=review['verdict'], reason=review['reason'], score=review['score'],
                 kinds=sorted({row['kind'] for row in review['act_on']}), found=review['defects'])
    Path(str(path) + '.still-review.json').write_text(json.dumps(
        {**review, **{key: entry[key] for key in ('file', 'seed', 'how')}, 'final_prompt': image.get('final_prompt', '')},
        ensure_ascii=False, indent=2))
    plan = next_try(review, attempts, image.get('final_prompt', '')) if review['verdict'] == 'fix' else None
    if plan:
        image['still_verdict'], image['still_reason'] = 'checking', review['reason']
        _keep(chapter, image, attempts)
        return {**plan, 'path': str(Path(path).with_name(plan['from'])) if plan.get('from') else path}
    best = min(attempts, key=lambda row: row.get('score', [9]))
    if best['file'] != image['src']:
        image['src'], image['seed'] = best['file'], str(best.get('seed', ''))
        image['image_generation_id'] = uuid.uuid4().hex
    people = set(best['kinds']) & set(cast_quality.PEOPLE)
    image['still_verdict'] = best['verdict'] if best['verdict'] != 'fix' else 'held' if people else 'flag'
    image['still_reason'] = best['reason']
    _keep(chapter, image, attempts)
    return None


def next_try(review, attempts, prompt=''):
    """How to put a still right, or None to give up. ``attempts`` has every version so far, the newest last."""
    from artifact_editor.images.cast_quality import PEOPLE, repair_instruction

    now, before = attempts[-1], attempts[:-1]
    if len(before) >= MAX_REDRAWS:
        return None
    people = set(now['kinds']) & set(PEOPLE)
    if not people and review.get('remedy') and ('wrong_held_object' not in now['kinds'] or before):
        # Unlike the rest of its scene. The drawing itself is changed, always from the last one that wasn't, and the clip isn't held.
        whole = next((row['file'] for row in reversed(attempts) if row.get('how') != 'edit' and not set(row['kinds']) & set(PEOPLE)), now['file'])
        return {'how': 'edit', **review['remedy'], 'from': whole, 'says': 'Matching the other shots of its scene'}
    if not people:  # Clothes, or something in a hand. One more drawing, then somebody decides, and the clip isn't held.
        if now.get('how') == 'edit' or any({'wrong_clothes', 'wrong_held_object'} & set(row.get('kinds', [])) for row in before):
            return None
        return {'how': 'prompt', 'correction': correction(review, people), 'says': (
            'Drawing again with the right hands' if 'wrong_held_object' in now['kinds'] else 'Drawing again with the right clothes')}
    if people <= {'extra_person', 'duplicate_person'} and now.get('how') != 'edit':
        contract = {'characters': {tag: role for tag, role in review['contract']['characters'].items()
                                   if any(row.get('character_tag') == tag for row in review['inventory']['subjects'])}}
        if instruction := repair_instruction(contract, review['inventory']) if contract['characters'] else None:
            return {'how': 'edit', 'instruction': instruction, 'says': 'Taking out who shouldn’t be there'}
    if now.get('how') == 'edit' and review.get('older') and people == {'wrong_identity'} and all(
            row.get('about') == 'age' for row in review['act_on'] if row['kind'] in PEOPLE):
        return {'how': 'edit', **review['older'], 'says': 'Giving the face its age back'}
    again = any(people & set(row.get('kinds', [])) for row in before)
    aged = any(row.get('about') == 'age' for row in review['act_on'])  # Another seed gives the same age. Saying it helps.
    if aged or again or invites_company(prompt, len(review['contract']['characters'])):
        return {'how': 'prompt', 'correction': correction(review, people), 'says': 'Drawing again with a clearer prompt'}
    return {'how': 'seed', 'says': 'Drawing again'}


def invites_company(prompt, cast):
    """Whether the words the image model received ask for more people than the shot has."""
    import re
    return cast < 2 and re.search(r'\b(?:seated|background) (?:characters?|figures?|people|persons?)\b|\b(?:crowd|patrons|onlookers|bystanders|'
                                  r'other people|several people|group of (?:people|men|women))\b', prompt, re.I) is not None


def correction(review, people):
    """What is said to the image model, after everything else has been written."""
    cast = list(review['contract']['characters'].values())
    if not people:
        from artifact_editor.directors.video.people import hands_told
        kinds = {row['kind'] for row in review['act_on']}
        wears = [f"{role['name']} wears {role['clothes'].rstrip('.')}." for role in cast if role['clothes']]
        holds = [hands_told(row) for row in (review.get('facts') or {}).values()]
        return ' '.join(filter(None, (holds if 'wrong_held_object' in kinds else []) + (wears if 'wrong_clothes' in kinds else [])))
    if not cast:
        return 'The place is empty of people.'
    names = ' and '.join(role['name'] for role in cast)
    text = (f'Only {names} {"is" if len(cast) == 1 else "are"} in the picture, exactly {len(cast)} '
            f'{"person" if len(cast) == 1 else "people"} in total, alone in an otherwise unoccupied place.')
    if people & {'wrong_identity', 'missing_person'}:
        text += ''.join(f" {role['name']}: {role['description'].split('. ')[0].rstrip('.')}." for role in cast)
    return text


def _draw_again(chapter, index, plan):
    """Draw another version of a still and select it. The earlier ones stay, and its old clip no longer fits."""
    import random
    import time

    from artifact_editor.images.cast_quality import still_attempts
    from artifact_editor.images.extensions import EXTENSION_WORKFLOW
    from artifact_editor.images.selector.htmx import gather_candidate_images
    from artifact_editor.images.still_prompt import final_prompt
    from artifact_editor.textoviva.workflow import default_image_workflow, image_workflow_name
    from cpu_queue import TaskCancelled

    image = _fresh(chapter, index)
    if image is None:
        return
    src = image['src']
    template = image_workflow_name(image.get('workflow_image_template') or default_image_workflow(chapter, const.DEFAULT_IMAGE_TEMPLATE))

    def draw(plan):
        seed, token = random.SystemRandom().randrange(0, 2**32), uuid.uuid4().hex
        name = f"{chapter.nice}_img_{int(index)}_{template}{'-edit' if plan['how'] == 'edit' else ''}_{token}"
        environment = {'SEED': seed, 'FILENAME_PREFIX': name}
        if plan['how'] == 'edit':
            environment.update(CAST_REPAIR_IMAGE=plan['path'], PROMPT=plan['instruction'])
            if plan.get('also'):
                environment['CAST_REPAIR_ALSO'] = plan['also']
        elif plan.get('correction'):
            environment['STILL_CORRECTION'] = plan['correction']
        comfy.run_workflow_fn(chapter.get_workflow(
            image, workflow_name=EXTENSION_WORKFLOW if plan['how'] == 'edit' else template, video_index=None,
            template_environment=environment))
        made = [path for path in gather_candidate_images(image, chapter) if token in os.path.basename(path)]
        if not made:
            raise RuntimeError(f'Image {index} finished without a saved image')
        return os.path.basename(made[0]), seed, final_prompt(name) or plan.get('instruction', '')

    try:
        file, seed, prompt = draw(plan)
    except TaskCancelled:
        raise
    except Exception as error:
        if plan['how'] != 'edit':
            raise
        logging.getLogger(__name__).warning('Image %s could not be edited, so it is drawn again: %s', index, error)
        plan = {'how': 'seed'}
        file, seed, prompt = draw(plan)
    image = _fresh(chapter, index, src)
    if image is None:
        return
    attempts = still_attempts(image) + [{'file': file, 'seed': str(seed), 'how': plan['how'],
                                         'asked': plan.get('instruction') or plan.get('correction', ''), 'kinds': []}]
    image.attrs.update(src=file, seed=str(seed), final_prompt=prompt, image_generation_id=uuid.uuid4().hex,
                       still_verdict='checking', animation_invalidated_ns=str(time.time_ns()))
    image.attrs.pop('animated_src', None)
    _keep(chapter, image, attempts)


def release_still(image, before=None):
    """Somebody chose this still, so its clip can be made and no check overrules them.

    ``before`` is the still that was selected. A clip made from that one doesn't fit the new one.
    """
    import time

    from artifact_editor.images.cast_quality import still_attempts
    if before and before != image['src'] and still_attempts(image):
        image['animation_invalidated_ns'] = str(time.time_ns())
        image.attrs.pop('animated_src', None)
    image.attrs.update(still_checked=image['src'], still_verdict='released', still_reason='')


def queue_timeline_image(chapter, image_index):
    """Draw one picture in the background, as the Generate button does. Returns the job's id."""
    import redis

    from task_queue import PRIORITY_QUEUE, enqueue_task
    from worker_startup import ensure_worker_services

    ensure_worker_services()
    job_id = uuid.uuid4().hex
    client = redis.Redis(host=os.environ.get('REDIS_HOST', 'redis'), decode_responses=True)
    enqueue_task(client, PRIORITY_QUEUE, {
        'action': 'timeline_image', 'job_id': job_id, 'author': chapter.author.name, 'title': chapter.title,
        'chapter_number': chapter.number, 'language': chapter.language, 'image_index': int(image_index),
        'provider': 'comfyui', 'priority': True})
    return job_id


def generate_timeline_metadata(chapter, image_index, progress):
    from artifact_editor import directors

    image = chapter.get_image(int(image_index))
    if image is None:
        raise ValueError(f"Image {image_index} no longer exists")
    def report_detail(percent, message):
        from gpu_tasks import gpu_label

        detail = f"Image {int(image_index) + 1} · {message}"
        gpu_label.set(detail)
        progress(percent, detail)

    directors.of(chapter).describe(image, report_detail)
    chapter.save_image(image)


def generate_timeline_animation_description(chapter, image_index, progress):
    from artifact_editor import directors
    from artifact_editor.images.h3_reference import selected as h3_reference_selected
    from llama_inference import chat_completion

    image = chapter.get_image(int(image_index))
    if image is None:
        raise ValueError(f"Image {image_index} no longer exists")
    progress(10, f"Image {int(image_index) + 1} · Generating animation description")
    directors.of(chapter).movement(
        image,
        force=True,
        prompt_generator=lambda prompt: chat_completion(
            None,
            prompt,
            system_prompt="You are a helpful assistant.",
            max_tokens=4096 if h3_reference_selected(image, chapter) else 2048,
            thinking_budget_tokens=0,
            label=f"Animation description · Image {int(image_index) + 1}",
        ),
    )
    chapter.save_image(image)
    progress(100, f"Image {int(image_index) + 1} · Animation description ready")
