"""Director sees only adapters the selected still workflow will actually load."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import sys
from unittest.mock import Mock

from bs4 import BeautifulSoup
import pytest


@pytest.fixture
def context(monkeypatch, tmp_path):
    path = Path(__file__).parents[1] / 'src/artifact_editor/chapter/director_loras.py'
    spec = importlib.util.spec_from_file_location('isolated_director_loras', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for name in ('krea2', 'zit', 'other'):
        (tmp_path / f'ui.t2i.{name}.json').write_text(
            '{"extra": {"bookadaptor": {"character_lora_strength_scale": 0.5}}}')
    selection = Mock(return_value=[dict(filename='ada.safetensors', name='Ada adapter',
        weight=.8, character_tag='Ada', character_name='Ada', trigger_words=['ada_token'])])
    defaults = Mock(side_effect=lambda chapter, image: image.attrs.setdefault('loras', ['style.safetensors']))
    for key, value in {
        'const': SimpleNamespace(DEFAULT_IMAGE_TEMPLATE='krea2', COMFY_DIRS={
            'artifactserver': {'WORKFLOW_TEMPLATES_DIR': str(tmp_path)}}),
        'artifact_editor.textoviva.workflow': SimpleNamespace(
            default_image_workflow=lambda chapter, fallback: chapter.config.get('default_image_template', fallback),
            image_workflow_name=lambda template: template),
        'artifact_editor.images.source': SimpleNamespace(SOURCE_WORKFLOW='source.chapter'),
        'artifact_editor.loras': SimpleNamespace(catalog=lambda: [dict(filename='style.safetensors', name='Ink', weight=1, trigger_words=['ink'])], image_selection=defaults),
        'artifact_editor.characters.loras': SimpleNamespace(selection=selection),
    }.items():
        monkeypatch.setitem(sys.modules, key, value)
    return module, SimpleNamespace(config={}), BeautifulSoup('<image/>', 'xml').image, selection, defaults


def test_character_binding_triggers_and_effective_weight(context):
    module, chapter, image, selection, defaults = context
    result = module.image_context(chapter, image)
    assert result['available'][0] == dict(filename='ada.safetensors', name='Ada adapter',
        character_tag='Ada', character_name='Ada', trigger_words=['ada_token'], weight=.4, prompt_reference='[Ada]')
    guidance = result['prompt_guidance']
    assert 'visibly held in this shot as part of the named holder’s action' in guidance
    assert 'catalog name and physical description' in guidance
    assert 'action and continuity' in guidance
    selection.assert_called_once_with(chapter, image)
    defaults.assert_not_called()


def test_inherited_zit_selection_does_not_mutate_image(context):
    module, chapter, image, selection, _ = context
    chapter.config['default_image_template'] = 'zit'
    result = module.image_context(chapter, image)
    assert result['available'][0]['trigger_words'] == ['ink']
    assert 'loras' not in image.attrs
    selection.assert_not_called()


@pytest.mark.parametrize('template', ['source.chapter', 'other'])
def test_unsupported_and_source_have_no_adapters(context, template):
    module, chapter, image, selection, defaults = context
    image['workflow_image_template'] = template
    assert module.image_context(chapter, image)['available'] == []
    selection.assert_not_called()
    defaults.assert_not_called()


def test_missing_character_adapter_is_reported(context):
    module, chapter, image, selection, _ = context
    selection.side_effect = ValueError('Ada: selected Krea 2 LoRA is missing')
    result = module.image_context(chapter, image)
    assert not result['available']
    assert 'missing' in result['errors'][0]


def test_reference_metadata_selects_character_adapters_for_custom_workflow(context):
    module, chapter, image, selection, _ = context
    root = Path(sys.modules['const'].COMFY_DIRS['artifactserver']['WORKFLOW_TEMPLATES_DIR'])
    (root / 'ui.ref2i.custom.json').write_text('{"extra": {"bookadaptor": {"character_references": true}}}')
    image['workflow_image_template'] = 'custom'
    assert module.image_context(chapter, image)['available'][0]['weight'] == .8
    selection.assert_called_once()


def test_unknown_zit_selection_is_not_advertised_as_available(context):
    module, chapter, image, _, defaults = context
    image['workflow_image_template'] = 'zit'
    defaults.side_effect = None
    defaults.return_value = ['missing.safetensors']
    result = module.image_context(chapter, image)
    assert result['available'] == []
    assert result['errors'] == ['Unknown LoRA: missing.safetensors']
