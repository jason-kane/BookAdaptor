"""Repair one extension animation between two existing still images."""
from copy import deepcopy
from pathlib import Path
import json
import shutil
import subprocess
import uuid


def next_extension_image(image):
    """Use timeline order, including inserted image indices."""
    if image is None:
        return None
    following = image.find_next('image')
    root = str(image.get('sequence_parent', image['index']))
    if (following is None or str(following.get('sequence_parent', following['index'])) != root
            or following.find_previous('scene') is not image.find_previous('scene')):
        return None
    return following


def connect_last_frame(workflow, path, input_directory):
    """Connect a second LoadImage to the H3 subgraph's optional last_frame."""
    path = Path(path)
    if not path.is_file():
        raise ValueError('The next extension image has no image file.')
    subgraphs = workflow.get('definitions', {}).get('subgraphs', [])
    if not any(n.get('type') == 'MiniMaxH3ImageToVideo'
               for graph in subgraphs for n in graph.get('nodes', [])):
        raise ValueError('Repair requires a MiniMax H3 image-to-video workflow.')
    nodes = workflow['nodes']
    candidates = [(node, i, item) for node in nodes
                  for i, item in enumerate(node.get('inputs', []))
                  if item.get('name') == 'last_frame' and item.get('type') == 'IMAGE']
    if len(candidates) != 1 or candidates[0][2].get('link') is not None:
        raise ValueError('The H3 workflow must expose one unconnected last_frame input.')
    target, slot, target_input = candidates[0]
    source = next((n for n in nodes if n.get('type') == 'LoadImage'
                   and n.get('title') == 'INPUT_IMAGE'), None)
    if source is None:
        raise ValueError('The H3 workflow has no first-frame image loader.')
    node_id = max(int(workflow.get('last_node_id', 0)), *(int(n['id']) for n in nodes)) + 1
    link_id = max(int(workflow.get('last_link_id', 0)),
                  *(int(link[0]) for link in workflow['links'])) + 1
    filename = f'h3-repair-{uuid.uuid4().hex}{path.suffix.lower()}'
    destination = Path(input_directory) / filename
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, destination)
    loader = deepcopy(source)
    loader.update(id=node_id, title='LAST_FRAME',
                  pos=[source['pos'][0], source['pos'][1] + 380],
                  order=max(int(n.get('order', 0)) for n in nodes) + 1,
                  widgets_values=[filename, 'image'],
                  widgets_values_named={'image': filename, 'upload': 'image'})
    loader['outputs'][0]['links'] = [link_id]
    for output in loader['outputs'][1:]:
        output['links'] = None
    target_input['link'] = link_id
    nodes.append(loader)
    workflow['links'].append([link_id, node_id, 0, target['id'], slot, 'IMAGE'])
    workflow.update(last_node_id=node_id, last_link_id=link_id)
    return destination


def fit_bridge_animation(source, output, first, last, size, frames, fps):
    """Fit H3's padded output to the displayed slot and pin both cut frames."""
    if frames < 2:
        raise ValueError('A first/last-frame repair needs at least two displayed frames.')
    width, height = (int(n) for n in size)
    width -= width % 2
    height -= height % 2
    if min(width, height) < 2:
        raise ValueError('Animation dimensions must be at least 2×2.')
    probe = subprocess.run([
        'ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
        'stream=duration', '-of', 'json', str(source),
    ], check=True, capture_output=True, text=True)
    duration = float(json.loads(probe.stdout)['streams'][0]['duration'])
    if duration <= 0:
        raise ValueError('The H3 repair video has no duration.')
    ratio = (frames / fps) / duration
    filters = (
        f'[0:v]setpts=(PTS-STARTPTS)*{ratio:.12f},fps={fps},'
        f'tpad=stop_mode=clone:stop_duration=1,scale={width}:{height}:flags=lanczos,setsar=1[base];'
        f'[1:v]scale={width}:{height}:flags=lanczos,setsar=1[first];'
        f'[2:v]scale={width}:{height}:flags=lanczos,setsar=1[last];'
        f"[base][first]overlay=enable='eq(n,0)'[start];"
        f"[start][last]overlay=enable='eq(n,{frames - 1})'[video]"
    )
    subprocess.run([
        'ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error', '-y',
        '-i', str(source), '-i', str(first), '-i', str(last),
        '-filter_complex_threads', '1', '-filter_complex', filters,
        '-map', '[video]', '-frames:v', str(frames), '-an', '-c:v', 'libx264',
        '-preset', 'veryfast', '-crf', '18', '-pix_fmt', 'yuv420p',
        '-movflags', '+faststart', str(output),
    ], check=True, capture_output=True, text=True, timeout=1800)


def repair_animation(chapter, image_index, direction, progress=None):
    """Generate a new clip without deleting or redrawing downstream stills."""
    import const
    import comfy
    from artifact_editor import llm
    from artifact_editor.images import extensions, h3_prompt
    from artifact_editor.images.animation_quality import (
        animation_output_size, dimensions_for_quality,
    )
    from artifact_editor.textoviva.workflow import animation_workflow_name, default_video_workflow
    from artifact_editor.chapter.sound_effects import missing_sounds

    report = progress or (lambda percent, message: None)
    chapter.load_xml(force=True)
    image = chapter.get_image(int(image_index))
    following = next_extension_image(image)
    if following is None:
        raise ValueError('Repair requires a following image in the same extension.')
    for frame in (image, following):
        filename = chapter.get_image_filename(frame)
        if not filename or not Path(filename).is_file():
            raise ValueError(f'Generate image {frame["index"]} before repairing the animation.')
    if missing_sounds(chapter, image):
        raise ValueError('Resolve missing sounds before repairing this animation.')

    def identity(frame):
        filename = Path(chapter.get_image_filename(frame))
        stat = filename.stat()
        return (str(frame['index']), frame.get('src'), frame.get('image_generation_id'),
                stat.st_mtime_ns, stat.st_size)

    start_id, end_id = identity(image), identity(following)
    # Only the next still can be re-anchored. Other branches retain normal
    # stale-source detection when their source animation changes.
    reanchor = (str(following.get('extension_source_image')) == str(image['index'])
                and following.get('extension_source_frame', 'displayed_end') == 'displayed_end'
                and bool(following.get('src')) and not extensions.is_stale(chapter, following))
    old_signature = following.get('extension_source_signature')
    frames = extensions.displayed_frames(chapter, image)
    if frames < 2:
        raise ValueError('A first/last-frame repair needs at least two displayed frames.')
    workflow = animation_workflow_name(image.get('workflow_i2v_template') or default_video_workflow(chapter))
    if not h3_prompt.is_base_workflow(workflow):
        workflow = 'h3turbo'
    report(5, f'Image {image_index} · Preparing first and last frames')
    instruction = h3_prompt.bridge_instruction(chapter, image, following, frames / const.FPS, direction)
    prompt = h3_prompt.rewrite_bridge_prompt(instruction, lambda text: llm.str_prompt(
        text, force=True, max_output_tokens=4096))
    end_path = chapter.get_image_filename(following)
    target_size = animation_output_size(chapter, image)
    env = {'H3_LAST_FRAME_PATH': end_path, 'ANIMATION_PROMPT': prompt}
    if workflow == 'h3turbo':
        width, height = dimensions_for_quality(image.get('animation_quality', 'low'), *target_size)
        env.update(WIDTH=width, HEIGHT=height)
    original_frames = image.get('frames')
    image['frames'] = str(frames)
    workflow_name = f'h3-repair-{uuid.uuid4().hex}.json'
    try:
        workflow_fn = chapter.get_workflow(image, workflow_name=workflow, video_index=0,
                                           template_environment=env, use_image_source=True,
                                           force_name=workflow_name)
    finally:
        if original_frames is None:
            image.attrs.pop('frames', None)
        else:
            image['frames'] = original_frames
    if not workflow_fn:
        raise ValueError('Could not prepare the H3 repair workflow.')
    report(15, f'Image {image_index} · Rendering first/last-frame repair')
    try:
        outputs = comfy.run_workflow_fn(workflow_fn, duration_seconds=frames / const.FPS,
                                        prepare_vram=workflow == 'h3turbo')
    finally:
        import json
        graph_path = Path(const.COMFY_DIRS['artifactserver']['WORKFLOWS_DIR']) / workflow_name
        if graph_path.is_file():
            graph = json.loads(graph_path.read_text())
            for node in graph.get('nodes', []):
                if node.get('type') == 'LoadImage' and node.get('title') == 'LAST_FRAME':
                    filename = Path(node['widgets_values'][0]).name
                    if filename.startswith('h3-repair-'):
                        (Path(const.COMFY_DIRS['artifactserver']['INPUT_DIR']) / filename).unlink(missing_ok=True)
            graph_path.unlink(missing_ok=True)
    candidates = [Path(p) for p in outputs or () if isinstance(p, str)
                  and p.lower().endswith('.mp4') and Path(p).is_file()]
    if not candidates:
        raise RuntimeError('H3 repair returned no video.')
    candidate = max(candidates, key=lambda p: p.stat().st_mtime_ns)
    directory = Path(const.LIBRARY_DIR) / chapter.get_paragraph_dir(image.find_parent('paragraph')['index'])
    output = directory / f'img_{image_index}_repair_{uuid.uuid4().hex}.mp4'
    try:
        fit_bridge_animation(candidate, output, chapter.get_image_filename(image), end_path,
                             target_size, frames, const.FPS)
        chapter.load_xml(force=True)
        current = chapter.get_image(int(image_index))
        next_image = next_extension_image(current)
        if (current is None or next_image is None or identity(current) != start_id
                or identity(next_image) != end_id):
            raise ValueError('The repair frames changed while rendering. Retry the repair.')
        current['animated_src'] = output.name
        current['animation_prompt'] = prompt
        chapter.save_image(current)
        if (reanchor and next_image.get('extension_source_signature') == old_signature
                and str(next_image.get('extension_source_image')) == str(image_index)):
            next_image['extension_source_signature'] = extensions.source_signature(chapter, next_image)
            chapter.save_image(next_image)
    except Exception:
        # Retain the output if it has already been published in chapter metadata.
        chapter.load_xml(force=True)
        saved = chapter.get_image(int(image_index))
        if saved is None or saved.get('animated_src') != output.name:
            output.unlink(missing_ok=True)
        raise
    report(100, f'Image {image_index} · Animation repair complete')
