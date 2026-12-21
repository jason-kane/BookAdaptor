"""Add the book's optional Krea 2 style reference to still-image workflows."""
import hashlib
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from .cover import STYLE_KEY, saved_artwork

ADAPTER = 'krea2_style_reference.safetensors'
ENCODER = 'TextEncodeQwenImageEditPlus'
METHOD = 'FluxKontextMultiReferenceLatentMethod'
MODE = 'index_timestep_zero'


def stage(path, directory):
    """Keep an immutable input for queued renders and exported workflows."""
    data = path.read_bytes()
    name = 'book-cover-' + hashlib.sha256(data).hexdigest() + '.png'
    target = directory / name
    if not target.is_file():
        directory.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=directory, delete=False) as tmp:
            try:
                tmp.write(data)
                tmp.flush()
                os.fchmod(tmp.fileno(), 0o644)
                os.replace(tmp.name, target)
            finally:
                Path(tmp.name).unlink(missing_ok=True)
    return name


def apply_cover_style(chapter, workflow):
    import const
    from artifact_editor import config

    bookdir = getattr(chapter, 'bookdir', None)
    if not isinstance(bookdir, str) or not bookdir:
        return
    directory = Path(const.LIBRARY_DIR) / bookdir
    cover = directory / 'cover.png'
    if cover.is_symlink() or not cover.is_file():
        return
    settings = config.get_config(bookdir)
    path = saved_artwork(directory, settings)
    if settings.get(STYLE_KEY) is not True or path.is_symlink() or not path.is_file():
        return
    apply_reference(workflow, stage(path, Path(const.COMFY_DIRS['artifactserver']['INPUT_DIR'])))


def apply_reference(workflow, name):
    """Apply the same immutable ComfyUI input to each image in a batch."""
    from artifact_editor import loras
    if 'nodes' in workflow:
        # All three bundled Krea UI templates keep diffusion inside a subgraph.
        graph = next(g for g in workflow['definitions']['subgraphs']
                     if any(n['type'] == 'CLIPTextEncode' for n in g['nodes']))
        _style_subgraph(graph, name)
    else:
        _style_character(workflow, name)
    loras.insert_model_loras(workflow, {ADAPTER: 1.0})


def _style_character(workflow, name):
    """The character template is already an API graph."""
    def find(kind):
        return next(key for key, node in workflow.items() if node['class_type'] == kind)

    encoder = find('CLIPTextEncode')
    inputs = workflow[encoder]['inputs']
    image = str(max(map(int, workflow)) + 1)
    method = str(int(image) + 1)
    for node in workflow.values():
        for key, value in node['inputs'].items():
            if value == [encoder, 0]:
                node['inputs'][key] = [method, 0]
    workflow[image] = dict(class_type='LoadImage', inputs=dict(image=name))
    workflow[encoder].update(class_type=ENCODER, inputs=dict(
        clip=inputs['clip'], prompt=inputs['text'], vae=[find('VAELoader'), 0], image1=[image, 0]))
    workflow[method] = dict(class_type=METHOD, inputs=dict(
        conditioning=[encoder, 0], reference_latents_method=MODE))


def _style_subgraph(graph, name):
    nodes, links = graph['nodes'], graph['links']
    encoder = next(n for n in nodes if n['type'] == 'CLIPTextEncode')
    vae = next(n for n in nodes if n['type'] == 'VAELoader')
    image = max(n['id'] for n in nodes) + 1
    method = image + 1
    x, y = encoder['pos']

    def connect(origin, target, slot, kind):
        identity = max(link['id'] for link in links) + 1
        links.append(dict(id=identity, origin_id=origin, origin_slot=0,
                          target_id=target, target_slot=slot, type=kind))
        return identity

    # Retain the upstream styled prompt, including any character trigger phrases.
    clip, text = encoder['inputs']
    prompt_link = next(link for link in links if link['id'] == text['link'])
    prompt_link['target_slot'] = 5
    text.update(name='prompt', localized_name='prompt', widget={'name': 'prompt'})
    vae_link = connect(vae['id'], encoder['id'], 1, 'VAE')
    vae['outputs'][0]['links'].append(vae_link)
    image_link = connect(image, encoder['id'], 2, 'IMAGE')
    encoder.update(type=ENCODER, inputs=[
        clip, dict(name='vae', type='VAE', link=vae_link),
        dict(name='image1', type='IMAGE', link=image_link),
        dict(name='image2', type='IMAGE', link=None),
        dict(name='image3', type='IMAGE', link=None), text],
        widgets_values_named={'prompt': encoder['widgets_values'][0]})
    encoder['properties']['Node name for S&R'] = ENCODER

    # Both positive conditioning and ConditioningZeroOut follow the reference method.
    outgoing = encoder['outputs'][0]['links']
    for link in links:
        if link['id'] in outgoing:
            link['origin_id'] = method
    conditioning = connect(encoder['id'], method, 0, 'CONDITIONING')
    encoder['outputs'][0]['links'] = [conditioning]
    nodes.extend([
        dict(id=image, type='LoadImage', title='Book cover', pos=[x - 350, y - 500],
             size=[315, 400], flags={}, mode=0, order=0,
             inputs=[dict(name='image', type='COMBO', widget={'name': 'image'}, link=None)],
             outputs=[dict(name='IMAGE', type='IMAGE', links=[image_link]),
                      dict(name='MASK', type='MASK', links=[])],
             properties={'Node name for S&R': 'LoadImage'},
             widgets_values=[name, 'image'], widgets_values_named={'image': name}),
        dict(id=method, type=METHOD, pos=[x + 450, y - 170], size=[335, 85],
             flags={}, mode=0, order=encoder['order'] + 1,
             inputs=[dict(name='conditioning', type='CONDITIONING', link=conditioning)],
             outputs=[dict(name='CONDITIONING', type='CONDITIONING', links=outgoing)],
             properties={'Node name for S&R': METHOD},
             widgets_values=[MODE], widgets_values_named={'reference_latents_method': MODE}),
    ])
