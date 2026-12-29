"""The words an image model receives for a still in Video mode, and a copy of them for both directors."""
import os

# Written for pages of a book, where a crowd often sits behind the focus. In a film they put strangers in the shot.
SEATED = (
    ', with seated background characters remaining visible',
    ' When the focus character is standing beside seated characters, use a medium-wide composition with the camera far enough'
    ' back to keep the standing character\'s whole head inside the frame while retaining the seated characters.',
)
SUFFIX = '.final-prompt'


# Both rewriting models read the whole chapter's dialogue. Without this they put things from other scenes in people's hands and make up ages.
FACTS = ('\n\nFACTS ABOUT THIS PICTURE. They decide over the source passage, the other scenes and everything written above. {facts} '
         'Give each person this age and no other. Nobody holds, carries or wields anything the facts or the action of the shot '
         'do not put in their hands. Where a text gives somebody another object or another age, leave that out. '
         'Add no object and no person that the shot does not name. What is only talked about is not in the picture.\n\n')
WRITERS = ('Master Prompt', 'Krea 2 Prompt Instructions')


def for_video(workflow, *, correction='', name='', people=None, place='', wears=''):
    """Fit a still's workflow to a film: no seated company, the cast's ages and hands, the scene's room and clothes, a correction the rewriting can't lose,
    and a saved prompt."""
    from artifact_editor.characters.loras import prefix_conditioning

    _leave_out_seated(workflow)
    if people or place:
        from artifact_editor.directors.video import people as cast
        _tell_writers(workflow, ' '.join(filter(None, (cast.told(people or {}), place))))
        if known := ' '.join(filter(None, (cast.ages(people or {}), wears))):
            prefix_conditioning(workflow, known)
    if correction:
        prefix_conditioning(workflow, correction)
    if name:
        _record(workflow, name)


def _tell_writers(workflow, facts):
    if not facts:
        return
    for node in workflow.get('nodes', []):
        if node.get('type') == 'BetterString' and node.get('title') in WRITERS and node.get('widgets_values'):
            node['widgets_values'][0] += FACTS.format(facts=facts)
            node['widgets_values_named'] = {**(node.get('widgets_values_named') or {}), 'string': node['widgets_values'][0]}


def _leave_out_seated(workflow):
    def without(value):
        if isinstance(value, str):
            for words in SEATED:
                value = value.replace(words, '')
        return value
    for node in workflow.get('nodes', []):
        if node.get('type') not in ('BetterString', 'StringConcatenate'):
            continue
        if isinstance(node.get('widgets_values'), list):
            node['widgets_values'] = [without(value) for value in node['widgets_values']]
        if isinstance(node.get('widgets_values_named'), dict):
            node['widgets_values_named'] = {key: without(value) for key, value in node['widgets_values_named'].items()}


def _record(workflow, name):
    """Save the text that goes into the encoder, as it is after every rewrite, style and trigger."""
    import const

    folder = const.COMFY_DIRS['comfyui']['OUTPUT_DIR']
    for graph in [workflow, *workflow.get('definitions', {}).get('subgraphs', [])]:
        nodes, links = graph.get('nodes', []), graph.get('links', [])
        for encoder in list(nodes):
            text = next((item for item in encoder.get('inputs', []) if item['name'] in ('text', 'prompt')), None)
            if not encoder.get('type', '').startswith(('CLIPTextEncode', 'TextEncodeQwenImage')) or text is None:
                continue
            source = next((link for link in links if (link['id'] if isinstance(link, dict) else link[0]) == text.get('link')), None)
            if source is None:
                continue
            origin, slot = ((source['origin_id'], source['origin_slot']) if isinstance(source, dict) else (source[1], source[2]))
            node_id = max(int(node['id']) for node in nodes) + 1
            link_id = max(int(link['id'] if isinstance(link, dict) else link[0]) for link in links) + 1
            links.append(dict(id=link_id, origin_id=origin, origin_slot=slot, target_id=node_id, target_slot=0, type='STRING')
                         if isinstance(source, dict) else [link_id, origin, slot, node_id, 0, 'STRING'])
            for node in nodes:
                if node['id'] == origin:
                    output = node['outputs'][slot]
                    output['links'] = [*(output.get('links') or []), link_id]
            for socket in graph.get('inputs', []) if origin == -10 else ():
                if socket is graph['inputs'][slot]:
                    socket['linkIds'] = [*socket.get('linkIds', []), link_id]
            values = {'output_file_path': folder, 'file_name': name + SUFFIX, 'file_extension': 'txt', 'overwrite': True}
            kinds = {'file_extension': 'COMBO', 'overwrite': 'BOOLEAN'}
            nodes.append({
                'id': node_id, 'type': 'easy saveText', 'title': 'Final prompt, for the directors', 'pos': [0, 0], 'size': [300, 250],
                'flags': {}, 'mode': 0, 'order': encoder.get('order', 0),
                'inputs': [{'name': 'text', 'type': 'STRING', 'link': link_id}, {'name': 'image', 'type': 'IMAGE', 'link': None},
                           *({'name': key, 'type': kinds.get(key, 'STRING'), 'widget': {'name': key}, 'link': None} for key in values)],
                'outputs': [{'name': 'text', 'type': 'STRING', 'links': None}, {'name': 'image', 'type': 'IMAGE', 'links': None}],
                'properties': {'Node name for S&R': 'easy saveText'},
                'widgets_values': list(values.values()), 'widgets_values_named': values})
            graph.update(last_node_id=node_id, last_link_id=link_id)
            if 'state' in graph:
                graph['state'].update(lastNodeId=node_id, lastLinkId=link_id)
            return


def final_prompt(name):
    """The words a drawing named ``name`` was made from, or '' if they weren't saved."""
    import const

    path = os.path.join(const.COMFY_DIRS['artifactserver']['OUTPUT_DIR'], f'{name}{SUFFIX}.txt')
    try:
        with open(path) as saved:
            return saved.read().strip()
    except OSError:
        return ''
