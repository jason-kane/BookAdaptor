"""Standard and Turbo H3 use the same first-frame contract through export."""
import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from bs4 import BeautifulSoup, Tag
import pytest

from artifact_editor.images import h3_prompt as h3
from artifact_editor.textoviva.workflow import default_video_workflow

ROOT = Path(__file__).parents[1]
VALID = (h3.ANCHOR + '\n\nintegrated_multimodal_description: [Shot 1] The bird lifts its head once and holds.\n\n'
         'overall_soundscape: Quiet wind.\n\nnon_diegetic_music: N/A')


@pytest.mark.parametrize('workflow', ['i2v.h3turbo', 'i2v.minimax', 'i2v.minimax_h3',
    '/templates/ui.i2v.minimax_h3-MiniMax H3.json', '/templates/ui.i2v.h3turbo_MiniMax H3 Turbo.json'])
def test_standard_turbo_and_legacy_names(workflow):
    assert h3.is_base_workflow(workflow)


@pytest.mark.parametrize('workflow', ['i2v.h3ref', 'i2v.wan'])
def test_other_engines_and_reference_are_not_base(workflow):
    assert not h3.is_base_workflow(workflow)


@pytest.mark.parametrize('selection', ['explicit', 'legacy', 'book'])
@pytest.mark.parametrize('engine', ['i2v.h3turbo', 'i2v.minimax_h3'])
def test_generation_routes_all_selection_sources_and_saves_only_valid_output(monkeypatch, selection, engine):
    from artifact_editor.images import h3_reference
    monkeypatch.setattr(h3_reference, 'selected', lambda *args: False)
    monkeypatch.setitem(__import__('sys').modules, 'artifact_editor.chapter.plot_outline',
                        SimpleNamespace(ensure_plot_outline=lambda _: [], shot_plot_context=lambda *a, **k: 'Plot evidence.'))
    image = BeautifulSoup('<chapter><image index="0" frames="125" sequence_parent="1"/><phrase speaker="Alice">Wake up.</phrase></chapter>', 'xml').image
    if selection != 'book':
        image['workflow_i2v_template' if selection == 'explicit' else 'workflow_animation_template_00'] = engine
    chapter = SimpleNamespace(config={'default_i2v_template': engine})
    node = next(n for n in ast.parse((ROOT / 'src/artifact_editor/images/images.py').read_text()).body
                if isinstance(n, ast.FunctionDef) and n.name == 'generate_animation_prompt')
    scope = dict(get_text_to_next=lambda **k: 'The bird wakes.', get_image_narration_context=lambda _: 'Earlier story.',
                 const=SimpleNamespace(FPS=25), Tag=Tag, default_video_workflow=default_video_workflow)
    exec(compile(ast.Module(body=[node], type_ignores=[]), 'images.py', 'exec'), scope)
    generate = Mock(side_effect=['A legacy unstructured paragraph.', VALID])
    assert scope['generate_animation_prompt'](chapter, image, prompt_generator=generate) == VALID
    assert image['animation_prompt'] == VALID
    request = generate.call_args_list[0].args[0]
    assert '5.00 seconds' in request
    assert 'CAST CONTINUITY' in request and 'GOAL STATE AND ACTION LIMIT' in request
    assert 'SOURCE-GROUNDED POSITION AND FINAL-STATE RULE' in request
    assert 'refuses to go' in request
    assert 'reach' in request
    assert 'Plot evidence.' in request
    assert 'EXACT SEGMENT DIALOGUE' in request
    assert 'Alice' in request and 'Wake up.' in request
    with pytest.raises(ValueError, match='3 attempts'):
        scope['generate_animation_prompt'](chapter, image, prompt_generator=lambda _: 'invalid')
    assert image['animation_prompt'] == VALID
    assert 'PROMPT VALIDATION FEEDBACK' in generate.call_args.args[0]


def test_bad_output_cannot_replace_saved_prompt():
    generate = Mock(return_value='A paragraph without the contract.')
    with pytest.raises(ValueError, match='3 attempts'):
        h3.rewrite_prompt('instruction', generate)
    assert generate.call_count == 3


@pytest.mark.parametrize('bad', [VALID.replace('overall_soundscape:', 'wrong_field:'),
    VALID.replace('N/A', 'Orchestral music'), VALID.replace('Quiet wind.', '<Audio 1>'),
    VALID.replace('Quiet wind.', '<Picture 2>'), VALID.replace('Quiet wind.', ''),
    VALID.replace('[Shot 1] The bird', 'The bird')])
def test_invalid_structure_or_unconnected_references_rejected(bad):
    with pytest.raises(ValueError):
        h3.validate_prompt(bad)


def test_structured_export_is_lossless(tmp_path, monkeypatch):
    import json, os, sys
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.plot_outline',
                        SimpleNamespace(shot_plot_context=lambda *a, **k: '\nUNWANTED APPENDIX'))
    method = next(n for n in ast.walk(ast.parse((ROOT / 'src/artifact_editor/chapter/chapter.py').read_text()))
                  if isinstance(n, ast.FunctionDef) and n.name == 'get_workflow_by_filename')
    scope = dict(json=json, os=os, Tag=Tag, as_int=int, log=Mock(),
                 const=SimpleNamespace(FPS=25, COMFY_DIRS={'artifactserver': {'WORKFLOWS_DIR': str(tmp_path)}}))
    exec(compile(ast.Module(body=[method], type_ignores=[]), 'chapter.py', 'exec'), scope)
    template = tmp_path / 'ui.i2v.h3turbo_MiniMax H3 Turbo.json'
    template.write_text(json.dumps({'nodes': [{'type': 'PrimitiveStringMultiline', 'title': 'ANIMATION_PROMPT'}]}))
    image = BeautifulSoup('<image index="0"/>', 'xml').image
    image['animation_prompt'] = VALID
    chapter = SimpleNamespace(nice='test', get_image_filename=lambda _: None,
                              get_image=lambda _: None, get_image_frames=lambda _: 125)
    filename = scope['get_workflow_by_filename'](chapter, image, str(template))
    exported = json.loads((tmp_path / filename).read_text())['nodes'][0]
    assert exported['widgets_values'] == [VALID]
    assert exported['widgets_values_named']['value'] == VALID
