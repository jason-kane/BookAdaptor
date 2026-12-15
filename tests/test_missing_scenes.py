from types import SimpleNamespace
from unittest.mock import Mock

from bs4 import BeautifulSoup
import pytest

from artifact_editor.chapter.missing_scenes import add_missing_scenes


def test_adds_boundaries_and_fills_only_missing_descriptions(monkeypatch):
    from artifact_editor import llm
    from artifact_editor.chapter import scenes
    soup = BeautifulSoup('<chapter><paragraph><image index="0"/><phrase index="0">The cottage.</phrase>'
        '<image index="1"/><phrase index="1">Outside, rain falls.</phrase>'
        '<scene index="2" description=""/><image index="2"/><phrase index="2">A room.</phrase>'
        '</paragraph></chapter>', 'xml')
    chapter = SimpleNamespace(get_xml=lambda: soup, save_timeline=Mock(), save_scene=Mock())
    monkeypatch.setattr(llm, 'json_prompt', Mock(return_value={'scenes': [
        {'image': '0', 'description': 'A cottage interior.'},
        {'image': '1', 'description': 'A rainy exterior.'},
        {'image': '2', 'description': 'A duplicate.'}]}))
    def describe(ch, scene):
        scene['description'] = 'An existing room.'
        ch.save_scene(scene)
    monkeypatch.setattr(scenes, 'generate_description', describe)
    result = add_missing_scenes(chapter)
    assert result == {'added': 2, 'described': 1}
    assert len(soup.find_all('scene')) == 3
    assert soup.find('scene', index='2')['description'] == 'An existing room.'
    assert scenes.active_scene(soup.find('image', index='0'))['description'] == 'A cottage interior.'
    chapter.save_timeline.assert_called_once()
    assert add_missing_scenes(chapter) == {'added': 0, 'described': 0}
    assert len(soup.find_all('scene')) == 3


def test_invalid_model_output_does_not_create_scenes(monkeypatch):
    from artifact_editor import llm
    soup = BeautifulSoup('<chapter><image index="0"/><phrase index="0">Inside.</phrase></chapter>', 'xml')
    chapter = SimpleNamespace(get_xml=lambda: soup, save_timeline=Mock())
    monkeypatch.setattr(llm, 'json_prompt', Mock(return_value={'scenes': [{'image': 'unknown', 'description': 'Room'}]}))
    with pytest.raises(ValueError, match='invalid image'):
        add_missing_scenes(chapter)
    assert soup.scene is None
    chapter.save_timeline.assert_not_called()
