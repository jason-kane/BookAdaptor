"""Bulk panel removal preserves narration and other timeline records."""
from types import SimpleNamespace
from unittest.mock import Mock

from bs4 import BeautifulSoup

from artifact_editor.chapter.timeline import remove_all_image_panels


def test_remove_all_image_panels_including_extensions_preserves_other_entries(tmp_path):
    soup = BeautifulSoup('''<chapter><paragraph index="0">
        <image index="4" src="generated.png"/>
        <phrase index="0" frames="24" src="narration.wav">Keep these words.</phrase>
        <image index="7" sequence_parent="4" source_image="original.png"/>
        <silence index="1" frames="12"/><sound index="2" src="bell.wav"/>
        <scene index="3" description="Keep the scene"/>
        </paragraph></chapter>''', 'xml')
    before = [str(tag) for tag in soup.find_all(['phrase', 'silence', 'sound', 'scene'])]
    asset = tmp_path / 'original.png'
    asset.write_bytes(b'original illustration')
    chapter = SimpleNamespace(get_xml=lambda: soup, save_timeline=Mock())

    remove_all_image_panels(chapter)

    assert not soup.find_all('image')
    assert [str(tag) for tag in soup.find_all(['phrase', 'silence', 'sound', 'scene'])] == before
    assert asset.read_bytes() == b'original illustration'
    chapter.save_timeline.assert_called_once()
    remove_all_image_panels(chapter)
    assert not soup.find_all('image')
    assert chapter.save_timeline.call_count == 2
