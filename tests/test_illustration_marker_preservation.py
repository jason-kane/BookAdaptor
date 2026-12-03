import ast
import json
import os
from pathlib import Path
from types import SimpleNamespace
from bs4 import BeautifulSoup

from artifact_editor.images.illustration_markers import restore_illustration_markers, MARKER


def text(sections):
    return '\n'.join(''.join(op['insert'] for op in s['ops']) for s in sections)


def section(value, role='chapter_text'):
    return dict(section_type=role, typesetting_method='plain',
                ops=[{'insert':value, 'attributes':{'font':'Cardo','italic':True}}])


def test_restores_title_body_and_successive_closing_cues_in_order():
    original = '''[Illustration: image025]

The Powder of Life

Some original words.

[Illustration: image029]

“A reply,” said the child.

[Illustration: image038]

[Illustration: image039]
'''
    current = [section('The Book\nby Author\n', 'book_page'),
               section('Chapter 2\nThe Powder of Life\n\n','chapter_page'),
               section('Some edited words.\n\n“A reply,” said the child.\n\n')]
    restored = restore_illustration_markers(original, current)
    assert [m[1] for m in MARKER.finditer(text(restored))] == ['image025','image029','image038','image039']
    assert restored[1]['ops'][0]['insert'].startswith('[Illustration: image025]')
    assert '[Illustration: image029]\n\n“A reply,”' in text(restored)
    assert 'Some edited words.' in text(restored)
    assert current[1]['ops'][0]['insert'].startswith('Chapter 2')
    assert all(op.get('attributes') == {'font':'Cardo','italic':True}
               for s in restored for op in s['ops'] if '[Illustration:' not in op['insert'])
    assert restore_illustration_markers(original, restored) == restored


def test_template_refresh_keeps_chapter_specific_source_cue(monkeypatch):
    from artifact_editor.book import pages
    author=SimpleNamespace(name='Author',pretty_name='Author')
    book=SimpleNamespace(title='Book',author=author,config={})
    chapter=SimpleNamespace(author=author,title='Book',number=2,chapter_title='The Powder of Life')
    monkeypatch.setattr(pages,'book_for',lambda _:book)
    sections=[dict(section('[Illustration: image025]\n\nChapter 2\nThe Powder of Life\n','chapter_page'),template='chapter_page'),section('Story.\n')]
    prepared=pages.prepare_sections(chapter,sections=sections)
    assert '[Illustration: image025]' in text(prepared)
    assert text(prepared).index('[Illustration: image025]') < text(prepared).index('Chapter 2')
    assert [m[1] for m in MARKER.finditer(text(prepared))] == ['image025']


def test_retired_timeline_rich_text_save_cannot_drop_section_markers(tmp_path):
    path=Path('src/artifact_editor/chapter/views.py')
    node=next(n for n in ast.parse(path.read_text()).body if isinstance(n,ast.FunctionDef) and n.name=='save_phrase_delta')
    node.decorator_list=[]
    scope={}
    exec(compile(ast.Module(body=[node],type_ignores=[]),str(path),'exec'),scope)
    saved=[section('Before.\n\n[Illustration: image029]\n\nAfter.\n')]
    file=tmp_path/'chapter.sections.json';file.write_text(json.dumps(saved))
    before=file.read_bytes()
    assert scope['save_phrase_delta'](0)[1]==410
    assert file.read_bytes()==before
