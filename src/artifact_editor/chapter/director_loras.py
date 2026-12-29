"""Read-only LoRA context shared by all Director reviews of a shot."""
from copy import deepcopy
import json
import glob
import os


PROMPT_GUIDANCE = (
    'Use only the adapters marked available for this shot and workflow. LoRAs are loaded '
    'by the workflow, never by writing filenames or <lora:...> syntax in a prompt. '
    'Preserve exact trigger words and bind each character trigger to that character by name; '
    'keep each subject with its own appearance, placement and action in natural prose. '
    'Character adapters are selected through the assigned scene_characters cast (with [canonical_tag] references used only when no cast has been assigned) '
    'in still prompts. Keep the cast and references consistent when changing a prompt. '
    'Do not use another character’s trigger or invent an adapter. Missing adapters cannot '
    'be repaired with prompt text. For characters without an adapter, include their available physical description; a missing LoRA is fine. For characters with an available adapter, use minimal identity description and preserve the exact trigger, action, placement and scene-specific appearance changes. '
    'Describe every object visibly held in this shot as part of the named holder’s action. '
    'Use the prop’s catalog name and physical description when available, and state the hand, grip and object position when supported. '
    'Use the shot’s action and continuity to decide which objects are still in hand. '
    'Animation and extension prompts describe visible subjects and actions; do not assume '
    'the still-image adapters are loaded by video or image-edit workflows.'
)


def image_context(chapter, image):
    import const
    from artifact_editor.textoviva.workflow import default_image_workflow, image_workflow_name
    from artifact_editor.images.source import SOURCE_WORKFLOW
    from artifact_editor.loras import catalog, image_selection

    template = image.get('workflow_image_template') or default_image_workflow(chapter, const.DEFAULT_IMAGE_TEMPLATE)
    result = dict(workflow=template, available=[], errors=[], prompt_guidance=PROMPT_GUIDANCE)
    if template == SOURCE_WORKFLOW:
        return result
    name = image_workflow_name(template)
    try:
        matches = glob.glob(os.path.join(
            const.COMFY_DIRS['artifactserver']['WORKFLOW_TEMPLATES_DIR'], f'ui.*.{name}*.json'))
        if not matches:
            raise ValueError(f'Image workflow template is unavailable: {name}')
        with open(matches[0]) as stream:
            workflow = json.load(stream)
        settings = workflow.get('extra', {}).get('bookadaptor', {})
        if (settings.get('character_references') or 'krea2' in name.lower()) and image.get('styler_sample') != 'true':
            from artifact_editor.characters.loras import selection
            selected = selection(chapter, image)
            scale = settings.get('character_lora_strength_scale', 1.0)
            result['model'] = 'krea2'
        elif 'zit' in name.lower():
            available = {item['filename']: item for item in catalog()}
            # image_selection snapshots defaults: never mutate the reviewed timeline.
            filenames = image_selection(chapter, deepcopy(image))
            selected = [available[filename] for filename in filenames if filename in available]
            result['errors'] = ['Unknown LoRA: ' + filename for filename in filenames if filename not in available]
            scale = 1.0
            result['model'] = 'z-image-turbo'
        else:
            return result
        for item in selected:
            record = {key: item[key] for key in ('filename', 'name', 'trigger_words',
                      'character_tag', 'character_name') if key in item}
            record['weight'] = item['weight'] * scale
            if item.get('character_tag'):
                record['prompt_reference'] = '[' + item['character_tag'] + ']'
            result['available'].append(record)
    except (ValueError, OSError, json.JSONDecodeError) as error:
        result['errors'].append(str(error))
    return result
