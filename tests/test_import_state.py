import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace

from bs4 import BeautifulSoup

spec = importlib.util.spec_from_file_location('prepared_import', Path(__file__).parents[1] / 'src/artifact_editor/chapter/import_state.py')
state = importlib.util.module_from_spec(spec)
spec.loader.exec_module(state)


def test_resume_requires_unchanged_sections_and_timeline(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path)))
    soup = BeautifulSoup('<chapter><paragraph index="0"><phrase index="0">Hello</phrase></paragraph></chapter>', 'xml')
    chapter = SimpleNamespace(language='english', get_chapterdir=lambda: 'Author/Book/chapter/0002', get_xml=lambda: soup)
    assert not state.can_resume_import(chapter, 'source')
    state.remember_prepared_import(chapter, 'source')
    assert state.can_resume_import(chapter, 'source')
    assert not state.can_resume_import(chapter, 'changed-source')
    soup.phrase.string = 'A manual edit'
    assert not state.can_resume_import(chapter, 'source')
    state.clear_prepared_import(chapter)
    assert not state.can_resume_import(chapter, 'source')


def test_cannot_resume_timeline_prepared_by_old_title_splitter(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path)))
    chapter = SimpleNamespace(language='english', get_chapterdir=lambda: 'chapter',
                              get_xml=lambda: BeautifulSoup('<chapter/>', 'xml'))
    state.remember_prepared_import(chapter, 'source')
    path = state._path(chapter)
    data = json.loads(path.read_text())
    data['version'] = 1
    path.write_text(json.dumps(data))
    assert not state.can_resume_import(chapter, 'source')
