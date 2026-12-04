"""Speaker lookup resolves canonical book identities without scope flags."""
import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock


def test_book_speaker_keeps_voice_and_metadata():
    path = Path('src/artifact_editor/characters/characters.py')
    node = next(n for n in ast.parse(path.read_text()).body
                if isinstance(n, ast.FunctionDef) and n.name == 'get_character')
    canonical = {'tag': 'Mombi', 'voices': [{'id': 'af_heart', 'strength': 100}],
                 'description': 'Witch'}
    scope = dict(Chapter=object, Character=object, log=Mock(), inspect=SimpleNamespace(stack=lambda: [None, SimpleNamespace(function='test')]),
                 get_book_character=lambda chapter, name: canonical if name == 'Mombi' else None)
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), 'exec'), scope)
    record = scope['get_character'](object(), 'Mombi')
    assert record['voices'] == canonical['voices']
    assert record['description'] == 'Witch'
    assert record['tag'] == 'Mombi'
