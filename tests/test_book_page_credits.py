"""Book-page credits never swallow the title or author speech boundaries."""
from itertools import groupby
import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location('credit_speech', Path('src/artifact_editor/chapter/speech.py'))
speech = importlib.util.module_from_spec(spec)
spec.loader.exec_module(speech)


def test_translator_credit_remains_separate_from_title_and_author():
    text = 'Æsop’s Fables\nby Aesop\nTranslated by\nJ. H. Stickney\n'
    ops = [{'insert': text, 'attributes': {'_section_type': 'book_page', '_section_index': 0}}]
    runs = list(speech.speech_runs(ops, author_names=('Aesop',)))
    parts = [''.join(op['insert'] for op in group) for _, group in groupby(runs, lambda op: op['speech_run'])]
    assert parts == ['Æsop’s Fables\n', 'by Aesop\n', 'Translated by\nJ. H. Stickney\n']
    assert ''.join(parts) == text


def test_existing_title_byline_split_keeps_formatting_and_complete_author():
    attrs = {'_section_type': 'book_page', '_section_index': 0}
    ops = [{'insert': 'The Marvelous Land of Oz\n', 'attributes': dict(attrs, bold=True)},
           {'insert': 'by\nL. Frank Baum\n\n', 'attributes': attrs}]
    runs = list(speech.speech_runs(ops, author_names=('L. Frank Baum',)))
    parts = [''.join(op['insert'] for op in group) for _, group in groupby(runs, lambda op: op['speech_run'])]
    assert parts == ['The Marvelous Land of Oz\n', 'by\nL. Frank Baum\n\n']
    assert runs[0]['attributes']['bold'] is True
