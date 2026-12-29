from types import SimpleNamespace
from unittest.mock import Mock
import shutil
import subprocess

import pytest
from bs4 import BeautifulSoup

from artifact_editor.images.h3_repair import connect_last_frame, next_extension_image


def test_next_uses_timeline_order_and_stops_at_sequence_and_scene():
    soup = BeautifulSoup('''<chapter><scene/><image index="0"/>
        <image index="59" sequence_parent="0"/><image index="2" sequence_parent="0"/>
        <scene/><image index="3" sequence_parent="0"/><image index="4"/></chapter>''', 'xml')
    images = soup.find_all('image')
    assert next_extension_image(images[0]) is images[1]
    assert next_extension_image(images[1]) is images[2]
    assert next_extension_image(images[2]) is None
    assert next_extension_image(images[3]) is None
    assert next_extension_image(images[4]) is None


def test_connect_last_frame_wires_h3_subgraph(tmp_path):
    frame = tmp_path / 'next.png'
    frame.write_bytes(b'frame')
    graph = {
        'last_node_id': 3, 'last_link_id': 4,
        'definitions': {'subgraphs': [{'nodes': [{'type': 'MiniMaxH3ImageToVideo'}]}]},
        'nodes': [
            {'id': 1, 'type': 'LoadImage', 'title': 'INPUT_IMAGE', 'pos': [0, 0],
             'outputs': [{'links': [4]}]},
            {'id': 3, 'type': 'subgraph', 'inputs': [
                {'name': 'first_frame', 'type': 'IMAGE', 'link': 4},
                {'name': 'last_frame', 'type': 'IMAGE', 'link': None}]},
        ],
        'links': [[4, 1, 0, 3, 0, 'IMAGE']],
    }
    copied = connect_last_frame(graph, frame, tmp_path / 'input')
    assert copied.read_bytes() == b'frame'
    assert graph['nodes'][1]['inputs'][1]['link'] == 5
    assert graph['links'][-1] == [4 + 1, 4, 0, 3, 1, 'IMAGE']
    assert graph['nodes'][-1]['widgets_values'][0] == copied.name
    with pytest.raises(ValueError, match='unconnected'):
        connect_last_frame(graph, frame, tmp_path / 'input')


def test_bridge_prompt_requires_two_frame_alignment():
    from artifact_editor.images import h3_prompt
    instruction = ('Begin with this exact line, then one blank line:\n'
                   'Picture 1 at 0, Picture 2 at 2.00.\nOther instructions')
    good = ('Picture 1 at 0, Picture 2 at 2.00.\n\n'
            'integrated_multimodal_description: [Shot 1] The subject turns to Picture 2.\n\n'
            'overall_soundscape: Quiet room tone.\n\nnon_diegetic_music: N/A')
    generate = Mock(side_effect=['invalid', good])
    assert h3_prompt.rewrite_bridge_prompt(instruction, generate) == good
    assert generate.call_count == 2
    with pytest.raises(ValueError, match='three attempts'):
        h3_prompt.rewrite_bridge_prompt(instruction, lambda _: good.replace('Picture 2.', '<Picture 10>'))


def test_repair_preserves_next_still_and_reanchors_only_its_source(tmp_path, monkeypatch):
    import const
    import comfy
    from artifact_editor import llm
    from artifact_editor.images import extensions, animation_quality, h3_repair
    from artifact_editor.chapter import sound_effects

    soup = BeautifulSoup('''<chapter><paragraph index="0"><scene/>
        <image index="0" src="a.png" frames="50"/>
        <phrase frames="50">A turns.</phrase>
        <image index="9" src="b.png" sequence_parent="0" extension_source_image="0"
          extension_source_frame="displayed_end" extension_source_signature="old"/>
        <phrase frames="50">B waits.</phrase></paragraph></chapter>''', 'xml')
    for name in ('a.png', 'b.png', 'generated.mp4'):
        (tmp_path / name).write_bytes(name.encode())
    monkeypatch.setattr(const, 'LIBRARY_DIR', str(tmp_path))
    monkeypatch.setattr(const, 'COMFY_DIRS', {'artifactserver': {'WORKFLOWS_DIR': str(tmp_path),
                                                                'INPUT_DIR': str(tmp_path)}})
    monkeypatch.setattr(sound_effects, 'missing_sounds', lambda *_: [])
    monkeypatch.setattr(extensions, 'is_stale', lambda *_: False)
    monkeypatch.setattr(extensions, 'displayed_frames', lambda *_: 50)
    monkeypatch.setattr(extensions, 'source_signature', lambda *_: 'new')
    monkeypatch.setattr(animation_quality, 'animation_output_size', lambda *_: (640, 360))
    monkeypatch.setattr(h3_repair, 'fit_bridge_animation',
                        lambda source, output, *_: shutil.copyfile(source, output))
    monkeypatch.setattr(comfy, 'run_workflow_fn', lambda *a, **k: [str(tmp_path / 'generated.mp4')])
    def generate(instruction, **kwargs):
        anchor = instruction.split('Begin with this exact line, then one blank line:\n')[1].splitlines()[0]
        return (anchor + '\n\nintegrated_multimodal_description: [Shot 1] The subject turns.\n\n'
                'overall_soundscape: Quiet.\n\nnon_diegetic_music: N/A')
    monkeypatch.setattr(llm, 'str_prompt', generate)
    chapter = SimpleNamespace(
        load_xml=Mock(), get_image=lambda i: soup.find('image', index=str(i)),
        get_image_filename=lambda i: str(tmp_path / i['src']),
        get_paragraph_dir=lambda _: '', save_image=Mock(),
        get_workflow=Mock(return_value='repair.json'),
        config={},
    )
    h3_repair.repair_animation(chapter, 0, 'Turn slowly')
    assert (tmp_path / 'b.png').read_bytes() == b'b.png'
    assert soup.find('image', index='9')['extension_source_signature'] == 'new'
    assert soup.find('image', index='0')['animated_src'].endswith('.mp4')
    assert chapter.get_workflow.call_args.kwargs['template_environment']['H3_LAST_FRAME_PATH'] == str(tmp_path / 'b.png')
    assert chapter.save_image.call_count == 2


@pytest.mark.skipif(not shutil.which('ffmpeg') or not shutil.which('ffprobe'), reason='Needs FFmpeg')
def test_fit_bridge_pins_displayed_endpoints(tmp_path):
    from PIL import Image
    from artifact_editor.images.h3_repair import fit_bridge_animation

    first, last = tmp_path / 'first.png', tmp_path / 'last.png'
    Image.new('RGB', (64, 48), 'red').save(first)
    Image.new('RGB', (64, 48), 'blue').save(last)
    source, output = tmp_path / 'source.mp4', tmp_path / 'output.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i',
                    'color=c=green:s=64x48:r=24:d=1.3', '-c:v', 'libx264',
                    '-pix_fmt', 'yuv420p', str(source)], check=True)
    fit_bridge_animation(source, output, first, last, (64, 48), 20, 25)
    for index, channel in ((0, 0), (19, 2)):
        frame = tmp_path / f'{index}.png'
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', str(output),
                        '-vf', f"select='eq(n,{index})'", '-frames:v', '1', str(frame)], check=True)
        with Image.open(frame) as image:
            pixel = image.convert('RGB').getpixel((32, 24))
            assert pixel[channel] > 200
