"""Genre selections are book-scoped, explicit, validated and free of story identity."""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import sys

import pytest

from artifact_editor.genres import GENRES, load_book_genres, normalize, prompt_guidance


@pytest.mark.parametrize('value', [None, '', 'baseball', {}, 1, ['unknown'], [False], [['baseball']]])
def test_invalid_genres_are_rejected(value):
    with pytest.raises(ValueError, match='supported genre IDs'):
        normalize(value)


def test_selection_is_canonical_and_does_not_mutate_input():
    original = ['poetry', 'baseball', 'poetry']
    assert normalize(original) == ['baseball', 'poetry']
    assert original == ['poetry', 'baseball', 'poetry']
    assert normalize([]) == []


def test_book_genres_are_fresh_shared_and_ignore_chapter_overrides(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path)))
    chapter = SimpleNamespace(bookdir='writer/book', config={'genres': ['horror']})
    other_chapter = SimpleNamespace(bookdir=chapter.bookdir)
    assert load_book_genres(chapter) == []
    path = tmp_path / chapter.bookdir / 'config.json'
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({'genres': ['poetry', 'baseball']}))
    assert load_book_genres(chapter) == load_book_genres(other_chapter) == ['baseball', 'poetry']
    path.write_text(json.dumps({'genres': []}))
    assert load_book_genres(chapter) == []
    assert load_book_genres(SimpleNamespace(bookdir='other/book')) == []


def test_genre_context_is_opt_in_and_contains_no_fixed_story_identity():
    assert prompt_guidance([]) == ''
    assert 'Baseball context' not in prompt_guidance(['poetry', 'fantasy'])
    rules = prompt_guidance(['baseball', 'poetry'])
    assert 'BOOK GENRES: Baseball, Poetry' in rules
    assert 'a batter can take a called' in rules
    assert 'rather than death or injury' in rules
    assert 'not a required composition' in rules
    assert 'not evidence that an event occurred' in rules
    assert all(word not in rules.casefold() for word in ('casey', 'mudville', 'cooney', 'burrows', 'flynn'))
    assert GENRES['litrpg'] == 'LitRPG'
    assert 'LitRPG context' not in rules
    assert 'LitRPG context' in prompt_guidance(['litrpg'])
    assert set(GENRES) >= {'baseball', 'poetry', 'mystery', 'fantasy'}


def load_module(stem):
    path = Path(__file__).parents[1] / 'src/artifact_editor/chapter' / (stem + '.py')
    spec = importlib.util.spec_from_file_location('artifact_editor.chapter.' + stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize('selected', [[], ['poetry'], ['baseball', 'poetry']])
def test_narrative_and_continuity_context_only_use_selected_genres(selected):
    director = load_module('director')
    continuity = load_module('director_continuity')
    plan = dict(genres=selected, scenes=[], shots=[dict(index='1', source_passage='A story.', metadata={})])
    prompts = [director.review_prompt('A story.', {}, plan), continuity.continuity_batches(plan)[0]['prompt']]
    for prompt in prompts:
        assert ('Baseball context' in prompt) == ('baseball' in selected)
        assert 'Casey' not in prompt
        assert 'Mudville' not in prompt


@pytest.mark.parametrize('selected', [[], ['poetry'], ['baseball', 'poetry']])
def test_guardian_analysis_and_depiction_audit_use_selected_genres(selected):
    guardian = load_module('plot_guardian')
    model = SimpleNamespace(json_prompt=Mock(return_value=dict(beats=[], characters=[])))
    guardian.analyze(model, [{'phrase': '1', 'text': 'A story.'}], [], lambda _: True, genres=selected)
    prompt = model.json_prompt.call_args.args[0]
    assert ('Baseball context' in prompt) == ('baseball' in selected)
    model.json_prompt.return_value = {'corrections': []}
    guardian.audit_depictions(model, [{'phrase': '1', 'text': 'A story.'}],
                             [dict(id='e1', phrase='1', event='A story.', visual_focus='A room.', needs_motion=False)],
                             lambda _: True, genres=selected)
    prompt = model.json_prompt.call_args.args[0]
    assert ('Baseball context' in prompt) == ('baseball' in selected)


def test_changing_book_genres_invalidates_outline_and_saved_comparison_identity(tmp_path, monkeypatch):
    from bs4 import BeautifulSoup
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path)))
    outline = load_module('plot_outline')
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.plot_outline', outline)
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director', load_module('director'))
    changes = load_module('director_changes')
    soup = BeautifulSoup('<chapter><phrase index="1">Ada waits.</phrase></chapter>', 'xml')
    chapter = SimpleNamespace(bookdir='book', language='english', get_chapterdir=lambda: 'book/chapter/0001',
                              get_xml=lambda: soup)
    identity = outline._source_identity(chapter, outline.narration(chapter))
    comparison_identity = changes._source(chapter)
    path = outline._path(chapter)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(dict(version=outline.OUTLINE_VERSION, source_sha256=identity,
                                   beats=[dict(event='Ada waits.')], characters=[])))
    assert outline.load_plot_outline(chapter)
    config = tmp_path / 'book/config.json'
    config.write_text(json.dumps({'genres': ['baseball']}))
    assert outline._source_identity(chapter, outline.narration(chapter)) != identity
    assert changes._source(chapter) != comparison_identity
    assert outline.load_plot_outline(chapter) == []
    assert outline.load_plot_analysis(chapter) == {}


def test_shared_director_code_has_no_story_or_baseball_rules():
    folder = Path(__file__).parents[1] / 'src/artifact_editor/chapter'
    for path in [*folder.glob('director*.py'), *folder.glob('plot*.py')]:
        source = path.read_text().casefold()
        assert all(word not in source for word in ('casey', 'mudville', 'baseball', 'batting', 'umpire')), path
