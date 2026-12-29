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
    from artifact_editor.characters import characters
    monkeypatch.setattr(characters, 'get_book_catalog',
                        lambda chapter: {'Alice': {'name': 'Alice', 'alias': ['Al']}})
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
    with pytest.raises(ValueError, match='after 3 attempts'):
        scope['generate_animation_prompt'](chapter, image, prompt_generator=lambda _: result + '\n<Picture 9>')
    assert image['animation_prompt'] == result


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


def test_book_default_enables_reference_prompts_without_overwriting_shot(monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(DEFAULT_I2V_TEMPLATE='i2v.h3turbo'))
    from artifact_editor.textoviva.workflow import default_video_workflow
    reference_book = SimpleNamespace(config={'default_i2v_template': 'i2v.h3ref'})
    other_book = SimpleNamespace(config={})
    image = BeautifulSoup('<image/>', 'xml').image
    assert default_video_workflow(other_book) == 'i2v.h3turbo'
    assert default_video_workflow(reference_book) == 'i2v.h3ref'
    assert h3.needs_prompt(image, reference_book)
    assert not h3.needs_prompt(image, other_book)
    assert not image.has_attr('workflow_i2v_template')
    image['workflow_i2v_template'] = 'i2v.h3turbo'
    assert not h3.needs_prompt(image, reference_book)


def test_reference_plan_reads_book_catalog_without_chapter_character_json(shot, tmp_path, monkeypatch):
    from unittest.mock import Mock
    from artifact_editor.characters import characters
    chapter, image = shot
    assert not (tmp_path / chapter.chapterdir / 'characters.json').exists()
    catalog = Mock(return_value={'Alice': {'name': 'Alice', 'alias': ['Al']}})
    monkeypatch.setattr(characters, 'get_book_catalog', catalog)
    plan = h3.reference_plan(chapter, image)
    catalog.assert_called_once_with(chapter)
    assert [r.get('tag') for r in plan['images']] == [None, 'Alice']


def test_h3_rewriter_receives_available_prop_names_and_descriptions(shot, monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.plot_outline',
                        SimpleNamespace(ensure_plot_outline=lambda _: [], shot_plot_context=lambda *a, **kw: ''))
    chapter, image = shot
    records = {'prop-1': {'name': 'chess board', 'alias': ['board'], 'description': 'Alternating wood squares'}}
    chapter.get_scene = lambda image: {'prop_catalog': records}
    instruction = h3.rewrite_instruction(chapter, image, h3.reference_plan(chapter, image), 'Story', '', '')
    assert all(value in instruction for value in ('prop-1', 'chess board', 'board', 'Alternating wood squares'))
    assert 'does not authorize adding unselected objects' in instruction


def test_prompt_repair_reports_missing_provenance_and_preserves_mapping(shot):
    chapter, image = shot
    plan = h3.reference_plan(chapter, image)
    good = valid_prompt(plan)
    bad = good.replace('<Picture 2>', 'Alice')
    from gpu_tasks import gpu_label, task_label
    requests, labels = [], []

    def generate(request):
        requests.append(request)
        labels.append(gpu_label.get())
        return bad if len(requests) == 1 else good

    with task_label('Image 3/7'):
        assert h3.rewrite_prompt('Original instruction', plan, generate) == good
        assert gpu_label.get() == 'Image 3/7'
    assert labels == ['Image 3/7', 'Image 3/7 · Prompt correction 1/2']
    assert len(requests) == 2
    assert 'Missing: <Picture 2>' in requests[1]
    assert requests[1].startswith('Original instruction')
    assert 'do not add, remove or renumber' in requests[1]


def test_prompt_repair_is_bounded_and_does_not_accept_unknown_assets(shot):
    chapter, image = shot
    plan = h3.reference_plan(chapter, image)
    bad = valid_prompt(plan) + '\n<Picture 9>'
    requests = []

    def generate(request):
        requests.append(request)
        return bad

    with pytest.raises(ValueError, match='Unexpected: <Picture 9>.*after 3 attempts'):
        h3.rewrite_prompt('Original instruction', plan, generate)
    assert len(requests) == len(set(requests)) == 3


def test_complete_sections_with_stale_reference_mapping_require_rewrite(shot):
    chapter, image = shot
    plan = h3.reference_plan(chapter, image)
    image['animation_prompt'] = valid_prompt(plan).replace('<Picture 2>', 'Alice')
    assert h3.needs_prompt(image, chapter)
    image['animation_prompt'] = valid_prompt(plan)
    assert not h3.needs_prompt(image, chapter)


def test_cast_contract_deduplicates_identity_and_separates_narration_from_dialogue(shot):
    chapter, image = shot
    plan = h3.reference_plan(chapter, image)
    contract = h3.manifest(plan)['cast_and_speakers']
    assert contract['maximum_visible_characters'] == 1
    assert contract['visible_cast'] == [{'tag': 'Alice', 'name': 'Alice', 'picture': '<Picture 2>',
                                        'max_visible_instances': 1}]
    voices = contract['speaker_bindings']
    assert voices[0]['speaker_id'] == 'S1' and voices[0]['delivery'] == 'off_screen_voice'
    assert voices[0]['picture'] is None
    assert voices[1]['speaker_id'] == 'S2' and voices[1]['picture'] == '<Picture 2>'
    assert [cue['speaker_id'] for cue in contract['speech_cues']] == ['S1', 'S2']
    assert contract['speech_cues'][1]['start'] == 1.5
    assert contract['speech_cues'][1]['end'] == 2.5


def test_cast_contract_reuses_alias_voice_and_keeps_unselected_speaker_off_screen(shot):
    chapter, image = shot
    plan = h3.reference_plan(chapter, image)
    plan['events'].extend([
        dict(kind='phrase', speaker='Al', start=3, duration=1, text='Again.', phrase='2'),
        dict(kind='phrase', speaker='Bob', start=4, duration=1, text='Outside.', phrase='3')])
    contract = h3.cast_and_speakers(plan)
    assert len(contract['visible_cast']) == 1
    assert len(contract['speaker_bindings']) == 3
    assert contract['speech_cues'][2]['speaker_id'] == 'S2'
    assert contract['speaker_bindings'][2]['delivery'] == 'off_screen_voice'
    assert contract['speaker_bindings'][2]['picture'] is None


def test_cast_contract_without_identity_references_does_not_claim_an_empty_scene(shot):
    chapter, image = shot
    plan = h3.reference_plan(chapter, image)
    plan['images'] = plan['images'][:1]
    contract = h3.cast_and_speakers(plan)
    assert contract['maximum_visible_characters'] is None
    assert contract['cast_policy'] == 'preserve_source_people'
    assert all(v['delivery'] == 'off_screen_voice' for v in contract['speaker_bindings'])


def test_markdown_reference_response_is_normalized_before_retry():
    plan = {'images': [{'label': '<Picture 1>', 'connection': '<Picture 1>'}], 'audio_duration': 2}
    prompt = valid_prompt(plan).replace('summary:\nN/A', 'summary:\n<Subject 1> says <d>[English] Wait.</d>')
    markdown = prompt
    for section in h3.SECTIONS:
        markdown = markdown.replace(section + ':', '## ' + section)
    for token in ('<Picture 1>', '<Audio 1>', '<Subject 1>', '<d>[English] Wait.</d>'):
        markdown = markdown.replace(token, '`' + token + '`')
    responses = iter([markdown])
    result = h3.rewrite_prompt('instruction', plan, lambda _: next(responses))
    assert result == prompt
    assert h3.validate_prompt(result, plan) == result


@pytest.mark.parametrize('bad_heading', ['## summary', '## unknown', ''])
def test_markdown_does_not_bypass_reference_section_validation(bad_heading):
    plan = {'images': [], 'audio_duration': 0}
    response = valid_prompt(plan).replace('retention_analysis:', bad_heading)
    with pytest.raises(ValueError, match='six Ref2VA sections in order.*after 3 attempts'):
        h3.rewrite_prompt('instruction', plan, lambda _: response)


def test_draft_reserves_picture_numbers_without_files_but_export_requires_them(shot, tmp_path):
    chapter, image = shot
    expected = h3.reference_plan(chapter, image)
    (tmp_path / 'chapter/scene.png').unlink()
    (tmp_path / 'chapter/characters/Alice.png').unlink()
    assert h3.manifest(h3.reference_plan(chapter, image, draft=True)) == h3.manifest(expected)
    with pytest.raises(ValueError, match='existing current scene'):
        h3.reference_plan(chapter, image)


def _video(path, rate=24, frames=10):
    import subprocess
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i',
                    f'testsrc=size=64x32:rate={rate}', '-frames:v', str(frames),
                    '-pix_fmt', 'yuv420p', str(path)], check=True)
    return path


def video_prompt(plan):
    pictures = '\n'.join(f"{r['label']} is {r['connection']}." for r in plan['images'])
    audio = '<Audio 1> is the supplied spoken timeline.' if plan['audio_duration'] else ''
    sections = {'subject_definitions': pictures + '\n' + audio + '\n<Video 1> is the source video for the edit.',
                'summary': '[video editing + reference generation] The target video is an edited '
                           'version of <Video 1>. It keeps the motion.'}
    return '\n'.join(f'{section}:\n' + sections.get(section, 'N/A') for section in h3.SECTIONS)


def test_reference_video_is_optional_and_default_graph_is_unchanged(shot, tmp_path):
    chapter, image = shot
    plan = h3.reference_plan(chapter, image)
    assert plan['videos'] == []
    assert 'videos' not in h3.manifest(plan)
    assert h3.video_edit_instruction(plan) == ''
    workflow = json.loads((ROOT / 'templates/ui.i2v.h3ref_MiniMax H3 Reference.json').read_text())
    h3.prepare_workflow(workflow, chapter, image, tmp_path / 'input', valid_prompt(plan))
    types = {n['type'] for n in workflow['nodes']}
    assert not types & {'LoadVideo', 'GetVideoComponents'}
    node = next(n for n in workflow['nodes'] if n['type'] == 'MiniMaxH3ReferenceToVideo')
    assert not any(s['name'].startswith('ref_videos') for s in node['inputs'])
    kept = {n['id'] for n in workflow['nodes']}
    assert all(link[1] in kept and link[3] in kept for link in workflow['links'])


def test_reference_video_is_staged_wired_and_labelled(shot, tmp_path):
    chapter, image = shot
    _video(tmp_path / 'chapter' / 'blocking.mp4')
    image['h3_reference_video'] = 'blocking.mp4'
    plan = h3.reference_plan(chapter, image)
    assert [v['label'] for v in plan['videos']] == ['<Video 1>']
    assert h3.manifest(plan)['videos'][0]['label'] == '<Video 1>'
    assert h3.VIDEO_EDIT_SENTENCE in h3.video_edit_instruction(plan)
    prompt = video_prompt(plan)
    assert h3.validate_prompt(prompt, plan) == prompt
    workflow = json.loads((ROOT / 'templates/ui.i2v.h3ref_MiniMax H3 Reference.json').read_text())
    h3.prepare_workflow(workflow, chapter, image, tmp_path / 'input', prompt)
    nodes = {n.get('title'): n for n in workflow['nodes']}
    staged = nodes['VIDEO_1']['widgets_values'][0]
    assert staged.startswith('h3ref_video_') and staged.endswith('.mp4')
    # A 24 fps source is copied byte for byte, so the reference frames are not re-encoded.
    assert (tmp_path / 'input' / staged).read_bytes() == (tmp_path / 'chapter' / 'blocking.mp4').read_bytes()
    frames, reference = nodes['VIDEO_1_FRAMES'], nodes['MiniMax H3 Reference']
    socket = next(s for s in reference['inputs'] if s['name'] == 'ref_videos.ref_video_1')
    link = next(link for link in workflow['links'] if link[0] == socket['link'])
    assert link[1] == frames['id'] and link[3] == reference['id']
    assert any(edge[1] == nodes['VIDEO_1']['id'] and edge[3] == frames['id'] for edge in workflow['links'])


def test_reference_video_at_another_rate_is_retimed_to_24_fps(tmp_path):
    import subprocess
    source = _video(tmp_path / 'source.mkv', rate=30, frames=30)
    (tmp_path / 'input').mkdir()
    name = h3.stage_reference_video(source, tmp_path / 'input', 124)
    rate = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
                           'stream=r_frame_rate', '-of', 'csv=p=0', str(tmp_path / 'input' / name)],
                          capture_output=True, text=True, check=True).stdout.strip()
    assert rate == '24/1'


def test_video_labels_require_a_connected_video_and_the_editing_task(shot, tmp_path):
    chapter, image = shot
    plain = h3.reference_plan(chapter, image)
    with pytest.raises(ValueError, match='no reference video'):
        h3.validate_prompt(video_prompt(plain), plain)
    _video(tmp_path / 'chapter' / 'blocking.mp4')
    image['h3_reference_video'] = 'blocking.mp4'
    plan = h3.reference_plan(chapter, image)
    prompt = video_prompt(plan)
    for bad, message in ((valid_prompt(plan), 'Video labels'),
                         (prompt.replace('edited version of <Video 1>', 'remake'), 'edited version'),
                         (prompt + '\n<Video 2>', 'Unexpected: <Video 2>'),
                         (prompt.replace('<Video 1> is the source video for the edit.', ''), 'subject_definitions'),
                         (prompt.replace('<Video 1> is the source', '@Video1 is the source'), 'API @ labels')):
        with pytest.raises(ValueError, match=message):
            h3.validate_prompt(bad, plan)
    assert h3._plain_reference_prompt('summary:\n`<Video 1>`') == 'summary:\n<Video 1>'


def test_missing_reference_video_is_explicit(shot):
    chapter, image = shot
    image['h3_reference_video'] = 'absent.mp4'
    with pytest.raises(ValueError, match='video is missing'):
        h3.reference_plan(chapter, image)
