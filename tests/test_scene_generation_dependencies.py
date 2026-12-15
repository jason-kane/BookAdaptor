"""A scene must be described on creation and prepared before drawing a shot."""
from types import SimpleNamespace
from unittest.mock import Mock

from bs4 import BeautifulSoup
import pytest

from artifact_editor.chapter import scenes


def test_creation_describes_before_persisting_and_rolls_back_on_failure(monkeypatch):
    soup = BeautifulSoup('<chapter><paragraph><image index="0"/><phrase index="0">A stone hall.</phrase></paragraph></chapter>', 'xml')
    ch = SimpleNamespace(get_xml=lambda: soup, save_timeline=Mock(), save_scene=Mock())
    from artifact_editor import llm
    monkeypatch.setattr(llm, 'str_prompt', Mock(return_value='A stone hall.'))
    def save():
        assert soup.scene.get('description') == 'A stone hall.'
    ch.save_timeline.side_effect = save
    scene = scenes.add_scene(ch, 0)
    assert scene['description'] == 'A stone hall.'
    ch.save_timeline.assert_called_once()
    ch.save_scene.assert_not_called()
    scene.extract()
    monkeypatch.setattr(llm, 'str_prompt', Mock(side_effect=RuntimeError('Unavailable')))
    with pytest.raises(RuntimeError):
        scenes.add_scene(ch, 0)
    assert not soup.find_all('scene')


def test_scene_reference_prepares_once_and_stops_on_failure(tmp_path, monkeypatch):
    import const
    monkeypatch.setattr(const, 'LIBRARY_DIR', str(tmp_path))
    soup = BeautifulSoup('<chapter><scene index="1"/><image index="0"/></chapter>', 'xml')
    chapter = SimpleNamespace(chapterdir='book/chapter/0001')
    events = []
    def describe(ch, scene):
        events.append('describe')
        scene['description'] = 'A stone hall.'
    def draw(ch, scene, description):
        events.append('draw')
        path = scenes.scene_image_path(ch, scene, str(tmp_path))
        path.write_bytes(b'image')
        scene['src'] = path.name
    monkeypatch.setattr(scenes, 'generate_description', describe)
    monkeypatch.setattr(scenes, 'generate_image', draw)
    scenes.ensure_scene_reference(chapter, soup.image)
    scenes.ensure_scene_reference(chapter, soup.image)
    assert events == ['describe', 'draw']
    soup.scene['src'] = ''
    monkeypatch.setattr(scenes, 'generate_image', Mock(side_effect=RuntimeError('Scene failed')))
    with pytest.raises(RuntimeError, match='Scene failed'):
        scenes.ensure_scene_reference(chapter, soup.image)
