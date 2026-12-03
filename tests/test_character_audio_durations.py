import ast
from collections import defaultdict
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

from bs4 import BeautifulSoup
import pytest


def test_book_audio_durations_sum_seconds_across_chapters(tmp_path, monkeypatch):
    path = Path(__file__).parents[1] / 'src/artifact_editor/characters/characters.py'
    node = next(n for n in ast.parse(path.read_text()).body
                if isinstance(n, ast.FunctionDef) and n.name == 'book_audio_durations')
    scope = dict(os=os, defaultdict=defaultdict, const=SimpleNamespace(LIBRARY_DIR=str(tmp_path)))
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), 'exec'), scope)
    root = tmp_path / 'Author/Book/chapter'
    for number in ('0001', '0002'):
        (root / number).mkdir(parents=True)
    (root / 'notes').mkdir()
    chapter = SimpleNamespace(bookdir='Author/Book', number=1, author='Author', title='Book',
        language='english', get_xml=Mock(return_value=BeautifulSoup('''<chapter>
        <phrase speaker="Tip" duration="1.25"/>
        <phrase speaker="Tip" duration="2.5"/>
        <phrase duration="3600.5"/>
        <phrase speaker="Jack"/><phrase speaker="Jack" duration="bad"/>
        <phrase speaker="Jack" duration="-1"/><phrase speaker="Jack" duration="NaN"/>
        <phrase speaker="Jack" duration="Infinity"/>
        </chapter>''', 'xml')))
    other = SimpleNamespace(get_xml=Mock(return_value=BeautifulSoup('''<chapter>
        <phrase speaker="Tip" duration="0.75"/><phrase speaker="Jack" duration="120"/>
        </chapter>''', 'xml')))
    factory = Mock(return_value=other)
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.chapter', SimpleNamespace(Chapter=factory))
    calculate = scope['book_audio_durations']
    assert calculate(chapter) == pytest.approx({'Tip': 4.5, 'Jack': 120, 'Narrator': 3600.5})
    factory.assert_called_once_with('Author', 'Book', 2, language='english')
    calculate(chapter)
    chapter.get_xml.assert_called_once()
    other.get_xml.assert_called_once()
