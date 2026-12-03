"""Retired timeline formatting endpoints cannot modify source or speech."""
import ast
from pathlib import Path
import pytest

@pytest.mark.parametrize('name,args', [('set_phrase_typography',()), ('save_phrase_delta',(2,)), ('update_phrase_typesetting',(2,))])
def test_timeline_formatting_endpoint_is_retired(name,args):
    path=Path('src/artifact_editor/chapter/views.py')
    node=next(n for n in ast.parse(path.read_text()).body if isinstance(n,ast.FunctionDef) and n.name==name)
    node.decorator_list=[]
    scope={}
    exec(compile(ast.Module(body=[node],type_ignores=[]),str(path),'exec'),scope)
    message,status=scope[name](*args)
    assert status==410
    assert 'Text sections' in message
