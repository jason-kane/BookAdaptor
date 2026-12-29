"""Shared reference workflows for generation and opening in ComfyUI."""
import json
import random
import uuid
from pathlib import Path
from urllib.parse import urlencode


HEADROOM = (
    'Keep the entire head in frame from chin to crown, including all hair, ears and any headwear. '
    'Leave a clear band of background about 10% of the image height above the highest point of the head or headwear. '
)

EMPTY_HANDS = (
    'Wherever visible, the character’s hands are empty and relaxed at their sides. '
    'Leave out any handheld objects from the description or a reference image. '
)


def character_prompt(chapter, prompt):
    """Apply the book's catalog style to the final prompt, never to saved identity text."""
    bookdir = getattr(chapter, 'bookdir', None)
    if not isinstance(bookdir, str) or not bookdir:
        return prompt
    from artifact_editor import config
    return styled_prompt(config.get_config(bookdir).get('default_style'), prompt, 'character')


def styled_prompt(style_key, prompt, subject):
    from artifact_editor.images.style_selection import catalog_style
    key = catalog_style(style_key)
    if not key or key == 'none':
        return prompt
    from styler.styles import Style
    style = Style(key)
    template = style.prompt.strip()
    # A bare style name after a long identity description is easy to overlook.
    # Keep authored prefix/suffix instructions intact for richer templates.
    prefix, marker, suffix = template.partition('{prompt}')
    if marker and not prefix.strip() and suffix.strip() and suffix.strip() == style.name:
        return f'Render the {subject} in {suffix.strip()}. {prompt}'
    if '{prompt}' in template:
        return template.replace('{prompt}', prompt)
    return f'{prompt} {template}'.strip()


def reference_workflow(kind, description, *, chapter=None):
    import comfy
    description = description.strip()
    if not description:
        raise ValueError('Enter a description before opening the workflow.')
    if kind == 'characters':
        identity = ' '.join(description.split())
        if not identity.endswith(('.', '!', '?')):
            identity += '.'
        prompt = (
            'Show one character alone, entire body visible from head to feet, '
            'centered in a relaxed front or three-quarter view with natural anatomy and space below the feet. '
            f'{EMPTY_HANDS}{HEADROOM}'
            f'Use the following description for physical appearance, clothing and worn accessories only. {identity} '
            'Keep the face, markings, clothing and worn accessories clearly readable. '
            'Plain, solid-color background with strong contrast against the character. '
            'One view only, no scenery, collage, lettering or watermark.'
        )
        prompt = character_prompt(chapter, prompt)
        width, height = 768, 1152
    elif kind == 'props':
        prompt = ('A single prop, fully visible and centered on a plain, solid-color background '
                  'with strong contrast against the prop so its outline and details are clearly visible. '
                  'No people, no scenery, no text. Prop: ' + description)
        width, height = 1024, 1024
    elif kind == 'scenes':
        prompt = ('An establishing view of the empty environment: architecture, terrain, permanent structural features, atmosphere, and lighting only. Props will be added separately; keep this backdrop empty of story objects and characters. No text. Setting: ' + description)
        width, height = 1536, 1024
    else:
        raise ValueError('Unknown reference kind')
    workflow = comfy.load_workflow_template(
        'api', 't2i', 'krea2_character_reference' if kind == 'characters' else 'zit_style_sample'
    ).serialize()
    for node in workflow.values():
        if node.get('class_type') in ('EmptySD3LatentImage', 'EmptyLatentImage'):
            node['inputs'].update(width=width, height=height)
        elif node.get('class_type') == 'KSampler':
            node['inputs']['seed'] = random.randrange(2**32)
    if kind == 'characters' and chapter is not None:
        from artifact_editor.book.cover_style import apply_cover_style
        apply_cover_style(chapter, workflow)
    return workflow, {'PROMPT': prompt, 'FILENAME_PREFIX': kind + '/' + uuid.uuid4().hex}


def open_reference_workflow(kind, description, *, chapter=None, character_tag=None):
    import const
    workflow, environment = reference_workflow(kind, description, chapter=chapter)
    if kind == 'characters' and character_tag:
        from artifact_editor.characters.loras import apply_reference_lora
        apply_reference_lora(chapter, character_tag, workflow)
    def render(value):
        if isinstance(value, str):
            for key, replacement in environment.items():
                value = value.replace('{{' + key + '}}', replacement)
            return value
        if isinstance(value, list):
            return [render(item) for item in value]
        if isinstance(value, dict):
            return {key: render(item) for key, item in value.items()}
        return value
    filename = 'reference-' + uuid.uuid4().hex + '.json'
    directory = Path(const.COMFY_DIRS['artifactserver']['WORKFLOWS_DIR'])
    directory.mkdir(parents=True, exist_ok=True)
    (directory / filename).write_text(json.dumps(render(workflow), indent=2))
    return const.COMFYUI_UI_URL + '?' + urlencode({'workflow': filename})
