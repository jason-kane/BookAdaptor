"""H3 reference labels and staged media must describe the same ordered timeline."""
import json
from pathlib import Path
from types import SimpleNamespace
import wave

from bs4 import BeautifulSoup
from PIL import Image
import pytest

from artifact_editor.images import h3_reference as h3

ROOT = Path(__file__).parents[1]


@pytest.fixture
def shot(tmp_path, monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path), FPS=25))
    directory = tmp_path / 'chapter'
    directory.mkdir()
    (directory / 'characters').mkdir()
    (directory / 'characters.json').write_text(json.dumps({'Alice': {'name': 'Alice', 'alias': ['Al']}}))
    Image.new('RGB', (400, 300), 'blue').save(directory / 'scene.png')
    Image.new('RGB', (80, 400), 'red').save(directory / 'characters/Alice.png')
    for filename in ('one.wav', 'two.wav'):
        with wave.open(str(directory / filename), 'wb') as audio:
            audio.setparams((1, 2, 24000, 0, 'NONE', 'not compressed'))
            audio.writeframes(b'\x01\x00' * 24000)
    xml = BeautifulSoup('''<chapter><paragraph index="0">
      <image index="0" frames="100" workflow_i2v_template="i2v.h3ref" scene_characters="Alice,Al"/>
      <phrase index="0" src="one.wav" speaker="Narrator" duration="1">Alice waited.</phrase>
      <silence duration="0.5"/>
      <phrase index="1" src="two.wav" speaker="Alice" duration="1">Hello!</phrase>
      <image index="1"/><phrase index="2" src="missing.wav">Not in this shot.</phrase>
      </paragraph></chapter>''', 'xml')
    chapter = SimpleNamespace(chapterdir='chapter', number=1,
                              get_image_filename=lambda image: str(directory / 'scene.png'),
                              get_image_frames=lambda image: int(image.get('frames', 0)),
                              get_paragraph_dir=lambda index: 'chapter', get_scene=lambda image: {})
    return chapter, xml.image


def valid_prompt(plan):
    pictures = '\n'.join(f"{r['label']} is {r['connection']}." for r in plan['images'])
    audio = '<Audio 1> is the supplied spoken timeline.' if plan['audio_duration'] else ''
    return '\n'.join(f'{section}:\n' + (pictures + '\n' + audio if i == 0 else 'N/A')
                     for i, section in enumerate(h3.SECTIONS))


def test_plan_preserves_order_alias_deduplication_and_timing(shot):
    chapter, image = shot
    before = str(image.parent)
    plan = h3.reference_plan(chapter, image)
    assert [(r['label'], r['connection']) for r in plan['images']] == [('<Picture 1>', '<Picture 1>'), ('<Picture 2>', '<Picture 2>')]
    assert [event['start'] for event in plan['events']] == [0, 1, 1.5]
    assert [event.get('speaker') for event in plan['events']] == ['Narrator', None, 'Alice']
    assert plan['audio_duration'] == 2.5
    assert plan['frames'] == 124
    assert plan['duration'] == 124 / 24
    assert str(image.parent) == before


def test_export_stages_speech_with_pause_and_prunes_unused_connections(shot, tmp_path):
    chapter, image = shot
    workflow = json.loads((ROOT / 'templates/ui.i2v.h3ref_MiniMax H3 Reference.json').read_text())
    plan = h3.reference_plan(chapter, image)
    h3.prepare_workflow(workflow, chapter, image, tmp_path / 'input', valid_prompt(plan))
    nodes = {n.get('title'): n for n in workflow['nodes']}
    assert {title for title in nodes if title.startswith('IMAGE_')} == {'IMAGE_1', 'IMAGE_2'}
    node = nodes['MiniMax H3 Reference']
    assert {s['name'] for s in node['inputs']} == {'prompt', 'ref_images.ref_image_1', 'ref_images.ref_image_2', 'ref_audios.ref_audio_1', 'clip', 'vae', 'audio_vae'}
    assert node['widgets_values_named']['length'] == 124
    assert node['widgets_values'][3] == 124
    with wave.open(str(tmp_path / 'input' / nodes['AUDIO_1']['widgets_values'][0]), 'rb') as audio:
        assert audio.getnframes() == 60000
        data = audio.readframes(60000)
        assert data[:48000] == b'\x01\x00' * 24000
        assert data[48000:72000] == b'\0' * 24000
        assert data[72000:] == b'\x01\x00' * 24000
    with Image.open(tmp_path / 'input' / nodes['IMAGE_2']['widgets_values'][0]) as portrait:
        assert portrait.size == (80, 400)


@pytest.mark.parametrize('frames', [4000, 5000])
def test_overlong_shot_is_rejected_without_truncating(shot, frames):
    chapter, image = shot
    image['frames'] = str(frames)
    with pytest.raises(ValueError, match='split this image slot'):
        h3.reference_plan(chapter, image)


def test_local_node_can_cover_more_than_fifteen_seconds(shot):
    chapter, image = shot
    image['frames'] = '500'
    plan = h3.reference_plan(chapter, image)
    assert plan['duration'] >= 20
    assert plan['frames'] % 17 == 5
    assert plan['audio_duration'] == 2.5


def test_template_uses_local_ref2va_and_latent_reference_encoders():
    workflow = json.loads((ROOT / 'templates/ui.i2v.h3ref_MiniMax H3 Reference.json').read_text())
    types = {n['type'] for n in workflow['nodes']}
    assert 'MiniMaxH3ReferenceToVideo' in types
    assert 'MinimaxHailuo03ReferenceNode' not in types
    assert 'MiniMaxH3TurboLoRA' not in types
    model = next(n for n in workflow['nodes'] if n['type'] == 'UNETLoader')
    assert model['widgets_values'][0] == 'minimax_h3_ref2va_pruned_int8_convrot.safetensors'
    reference = next(n for n in workflow['nodes'] if n['type'] == 'MiniMaxH3ReferenceToVideo')
    assert {'vae', 'audio_vae'} <= {s['name'] for s in reference['inputs']}


def test_stale_duration_cannot_cut_off_speech_and_missing_audio_is_explicit(shot):
    chapter, image = shot
    phrase = image.find_next('phrase')
    phrase['duration'] = '0.1'
    assert h3.reference_plan(chapter, image)['events'][0]['duration'] == 1
    del phrase['src']
    with pytest.raises(ValueError, match='generate audio first'):
        h3.reference_plan(chapter, image)
    assert 'src' not in phrase.attrs


def test_silent_shot_disconnects_audio_and_short_speech_is_padded(shot, tmp_path):
    chapter, image = shot
    image.find_next('phrase').decompose()
    image.find_next('phrase').decompose()
    plan = h3.reference_plan(chapter, image)
    assert plan['audio_duration'] == 0
    workflow = json.loads((ROOT / 'templates/ui.i2v.h3ref_MiniMax H3 Reference.json').read_text())
    h3.prepare_workflow(workflow, chapter, image, tmp_path / 'input', valid_prompt(plan))
    assert not any(n['type'] == 'LoadAudio' for n in workflow['nodes'])
    assert not any('ref_audios' in s['name'] for n in workflow['nodes'] for s in n.get('inputs', []))


def test_prompt_contract_and_workflow_switch(shot):
    chapter, image = shot
    plan = h3.reference_plan(chapter, image)
    prompt = valid_prompt(plan)
    assert h3.validate_prompt(prompt, plan) == prompt
    for bad in (prompt.replace('<Picture 2>', '<Picture 3>'), prompt.replace('<Picture 2', '@Image3'),
                prompt.replace('summary:', 'other:'), prompt + '\n<Video 1>'):
        with pytest.raises(ValueError):
            h3.validate_prompt(bad, plan)
    image['animation_prompt'] = 'A slow pan.'
    assert h3.needs_prompt(image)
    image['animation_prompt'] = prompt
    assert not h3.needs_prompt(image)
    image['workflow_i2v_template'] = 'i2v.minimax'
    assert not h3.selected(image)


def test_rewrite_uses_six_section_guides_and_exact_spoken_data(shot, monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.plot_outline',
                        SimpleNamespace(ensure_plot_outline=lambda _: [], shot_plot_context=lambda *a, **kw: ''))
    chapter, image = shot
    instruction = h3.rewrite_instruction(chapter, image, h3.reference_plan(chapter, image),
                                         'Current action.', 'Future context.', 'A blue room.')
    assert all(section in instruction for section in h3.SECTIONS)
    assert 'Alice waited.' in instruction and 'Hello!' in instruction
    assert '"start": 1.5' in instruction
    assert 'Keep narration off-screen' in instruction
    assert 'not a guaranteed first-frame' in instruction


def test_animation_prompt_entrypoint_routes_to_ref2va(shot, monkeypatch):
    import ast
    import sys
    monkeypatch.setitem(sys.modules, 'artifact_editor.images.source',
                        SimpleNamespace(describe_animation_source=lambda *a: 'A blue room.'))
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.plot_outline',
                        SimpleNamespace(ensure_plot_outline=lambda _: [], shot_plot_context=lambda *a, **kw: ''))
    chapter, image = shot
    plan = h3.reference_plan(chapter, image)
    path = ROOT / 'src/artifact_editor/images/images.py'
    definition = next(n for n in ast.parse(path.read_text()).body
                      if isinstance(n, ast.FunctionDef) and n.name == 'generate_animation_prompt')
    scope = dict(get_text_to_next=lambda **kw: 'Current action.',
                 get_image_narration_context=lambda _: 'Surrounding story.')
    exec(compile(ast.Module(body=[definition], type_ignores=[]), str(path), 'exec'), scope)
    captured = []
    def generate(instruction):
        captured.append(instruction)
        return valid_prompt(plan)
    result = scope['generate_animation_prompt'](chapter, image, prompt_generator=generate)
    assert result == image['animation_prompt'] == valid_prompt(plan)
    assert 'APPLICATION REQUIREMENTS' in captured[0]
    assert 'Output only the six Ref2VA sections' in captured[0]


def test_chapter_export_keeps_structured_prompt_and_local_seed(shot, tmp_path, monkeypatch):
    import ast
    import os
    import sys
    from unittest.mock import Mock
    chapter, image = shot
    chapter.nice = 'h3_test'
    chapter.get_image = lambda _: None
    image['animation_prompt'] = valid_prompt(h3.reference_plan(chapter, image)) + '\n[Shot 1] Alice waits.'
    monkeypatch.setitem(sys.modules, 'artifact_editor.images.animation_quality',
                        SimpleNamespace(prepare_animation_source=lambda *a: (400, 300),
                                        dimensions_for_quality=lambda *a: (400, 300)))
    constants = sys.modules['const']
    constants.COMFY_DIRS = {'artifactserver': {'INPUT_DIR': str(tmp_path / 'input'),
                                               'WORKFLOWS_DIR': str(tmp_path)}}
    path = ROOT / 'src/artifact_editor/chapter/chapter.py'
    definition = next(n for n in ast.walk(ast.parse(path.read_text()))
                      if isinstance(n, ast.FunctionDef) and n.name == 'get_workflow_by_filename')
    scope = dict(json=json, os=os, as_int=int, const=constants, log=Mock(), Tag=object)
    exec(compile(ast.Module(body=[definition], type_ignores=[]), str(path), 'exec'), scope)
    filename = scope['get_workflow_by_filename'](
        chapter, image, str(ROOT / 'templates/ui.i2v.h3ref_MiniMax H3 Reference.json'),
        video_index=0, use_image_source=True, template_environment={'SEED': 2**63 - 1})
    workflow = json.loads((tmp_path / filename).read_text())
    prompt = next(n for n in workflow['nodes'] if n.get('title') == 'ANIMATION_PROMPT')
    assert prompt['widgets_values'] == [image['animation_prompt']]
    node = next(n for n in workflow['nodes'] if n['type'] == 'RandomNoise')
    assert node['widgets_values_named']['noise_seed'] == 2**63 - 1
    assert node['widgets_values'][0] == 2**63 - 1


