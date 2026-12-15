from types import SimpleNamespace
from unittest.mock import Mock

from bs4 import BeautifulSoup

from artifact_editor.chapter.timeline import remove_timeline_markers


def test_bulk_marker_removal_preserves_other_entries_and_updates_timing():
    soup = BeautifulSoup("""<chapter>
        <paragraph><image index="4" frames="36"/><scene/><silence frames="12"/>
        <phrase frames="24">Words</phrase></paragraph>
        <paragraph><scene/><silence frames="6"/><sound frames="3"/></paragraph>
        </chapter>""", "xml")
    chapter = SimpleNamespace(get_xml=lambda: soup, save_timeline=Mock())
    remove_timeline_markers(chapter, "scene")
    assert not soup.find_all("scene")
    assert len(soup.find_all("silence")) == 2
    assert soup.image["frames"] == "36"
    remove_timeline_markers(chapter, "silence")
    assert not soup.find_all("silence")
    assert soup.image["frames"] == "27"
    assert soup.image["index"] == "4"
    assert soup.phrase.text == "Words"
    assert soup.sound["frames"] == "3"
    assert chapter.save_timeline.call_count == 2
