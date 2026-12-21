"""Description-only jobs preserve media and reject stale edits."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import sys

from bs4 import BeautifulSoup
import pytest

spec = importlib.util.spec_from_file_location('extension_description',
    Path(__file__).parents[1] / 'src/artifact_editor/images/extension_description.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


@pytest.fixture
def case(monkeypatch):
    image = BeautifulSoup('<image index="7" sequence_parent="0" extension_prompt="Old edit" '
        'extension_source_image="5" extension_source_frame="first" extension_seed="123" '
        'src="keep.png" animated_src="keep.mp4"/>', 'xml').image
    chapter = SimpleNamespace(get_image=lambda _: image, load_xml=Mock(), save_image=Mock())
    context = {'current_passage': [{'text': 'His wife glances at their son.'}], 'references': [
        {'image': '<image1>', 'kind': 'continuation'},
        {'image': '<image2>', 'kind': 'characters', 'name': 'Herbert White'}]}
    monkeypatch.setattr(module, 'description_context', lambda *_: context)
    completion = Mock(return_value='Medium shot: show Herbert White from <image2> once beside his mother. Keep the setting of <image1>.')
    monkeypatch.setitem(sys.modules, 'llama_inference', SimpleNamespace(chat_completion=completion))
    return image, chapter, completion


def test_wand_updates_description_only(case):
    image, chapter, completion = case
    result = module.regenerate_description(chapter, 7, module.settings(image), Mock())
    assert image['extension_prompt'] == image['description'] == result
    assert image['src'] == 'keep.png' and image['animated_src'] == 'keep.mp4'
    assert image['extension_seed'] == '123' and image['extension_source_image'] == '5'
    chapter.save_image.assert_called_once_with(image)
    request = completion.call_args.args[1]
    assert 'current_passage' in request and 'not add extra people' in request


def test_description_request_requires_visible_cast_checksum():
    request = module.description_request({'selected_character_count': 4})
    assert 'Cast checksum: exactly N visible characters' in request
    assert 'sum of their quantities' in request
    assert 'Exclude offscreen characters' in request
    assert 'selected_character_count' in request


def test_settings_changed_during_generation_are_not_overwritten(case):
    image, chapter, completion = case
    expected = module.settings(image)
    def edit(**kwargs):
        image['extension_prompt'] = 'New user edit'
    chapter.load_xml.side_effect = edit
    with pytest.raises(ValueError, match='settings changed'):
        module.regenerate_description(chapter, 7, expected, Mock())
    assert image['extension_prompt'] == 'New user edit'
    chapter.save_image.assert_not_called()


@pytest.mark.parametrize('answer', ['', '```bad```', 'Use <image10>'])
def test_invalid_model_output_preserves_existing_description(case, answer):
    image, chapter, completion = case
    completion.return_value = answer
    with pytest.raises(ValueError):
        module.regenerate_description(chapter, 7, module.settings(image), Mock())
    assert image['extension_prompt'] == 'Old edit'
    chapter.save_image.assert_not_called()
