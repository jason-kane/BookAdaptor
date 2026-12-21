"""Image generation jobs run outside the HTTP request."""
import os
import uuid
import logging

import comfy
import const


def generate_timeline_image(chapter, image_index, force=True, *, on_plural_warning=None):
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
    chapter.save_image(image)
    from artifact_editor.images.completions import publish_image_completion
    publish_image_completion(chapter, image)
    if image.has_attr('sequence_parent'):
        return image['extension_seed']


def generate_timeline_metadata(chapter, image_index, progress):
    from artifact_editor.images import images

    image = chapter.get_image(int(image_index))
    if image is None:
        raise ValueError(f"Image {image_index} no longer exists")
    def report_detail(percent, message):
        from gpu_tasks import gpu_label

        detail = f"Image {int(image_index) + 1} · {message}"
        gpu_label.set(detail)
        progress(percent, detail)

    images.generate_metadata_from_text(
        chapter, image, force_all=True, progress=report_detail
    )
    report_detail(90, 'Writing illustration description')
    images.generate_image_description(image, force=True, chapter=chapter)
    chapter.save_image(image)


def generate_timeline_animation_description(chapter, image_index, progress):
    from artifact_editor.images import images
    from artifact_editor.images.h3_reference import selected as h3_reference_selected
    from llama_inference import chat_completion

    image = chapter.get_image(int(image_index))
    if image is None:
        raise ValueError(f"Image {image_index} no longer exists")
    progress(10, f"Image {int(image_index) + 1} · Generating animation description")
    images.generate_animation_prompt(
        chapter,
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
