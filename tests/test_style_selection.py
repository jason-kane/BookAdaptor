"""Invalid descriptive styles inherit real catalog selections without editing books."""
import ast
from copy import deepcopy
import importlib.util
from pathlib import Path
import re
import sys
from types import SimpleNamespace
from unittest.mock import Mock

from bs4 import BeautifulSoup
import pytest

ROOT = Path(__file__).parents[1]
spec = importlib.util.spec_from_file_location('isolated_style_selection', ROOT / 'src/artifact_editor/images/style_selection.py')
selection = importlib.util.module_from_spec(spec)
spec.loader.exec_module(selection)


@pytest.fixture
def styles(monkeypatch):
    tree = ast.parse((ROOT / 'src/styler/styles.py').read_text())
    functions = [node for node in tree.body if isinstance(node, ast.FunctionDef)
                 and node.name in {'as_id', 'resolve_style_key'}]
    scope = {'re': re}
    exec(compile(ast.Module(body=functions, type_ignores=[]), '<catalog style helpers>', 'exec'), scope)
    records = {'wizardofoz': {'name': 'Wizard of Oz'}, 'ink': {'name': 'Ink'},
               'none': {'name': 'None'}, 'old-ink': {'name': 'Old Ink', 'merged_into': 'ink'}}
    client = SimpleNamespace(type=lambda key: 'hash' if key in records else 'none',
                             hget=lambda key, field: records[key].get(field))
    registry = SimpleNamespace(r=client, resolve_style_key=scope['resolve_style_key'], check_upgrade=Mock())
    config = SimpleNamespace(get_config=Mock(return_value={'default_style': 'wizardofoz'}))
    monkeypatch.setitem(sys.modules, 'styler', SimpleNamespace(styles=registry))
    monkeypatch.setitem(sys.modules, 'artifact_editor', SimpleNamespace(config=config))
    chapter = SimpleNamespace(bookdir='book', get_chapter_style=lambda: None,
                              save_image=Mock(), save_timeline=Mock())
    image = BeautifulSoup('<image index="14" style="realistic, storybook" src="saved.png"/>', 'xml').image
    return SimpleNamespace(registry=registry, config=config, chapter=chapter, image=image, records=records)


def test_prose_override_inherits_existing_book_style_without_writing(styles):
    before = deepcopy(styles.image.attrs)
    assert selection.resolve_image_style(styles.chapter, styles.image) == 'wizardofoz'
    assert styles.image.attrs == before
    styles.chapter.save_image.assert_not_called()
    styles.chapter.save_timeline.assert_not_called()
    styles.registry.check_upgrade.assert_not_called()


@pytest.mark.parametrize('tag,canonical', [('ink', 'ink'), ('old-ink', 'ink'), ('None', 'none')])
def test_existing_overrides_and_merge_aliases_are_preserved(styles, tag, canonical):
    styles.image['style'] = tag
    assert selection.resolve_image_style(styles.chapter, styles.image) == canonical
    styles.config.get_config.assert_not_called()


def test_registered_chapter_style_takes_precedence_over_book(styles):
    styles.chapter.get_chapter_style = lambda: 'ink'
    assert selection.resolve_image_style(styles.chapter, styles.image) == 'ink'
    styles.config.get_config.assert_not_called()


def test_unavailable_chapter_style_falls_back_to_book(styles):
    styles.chapter.get_chapter_style = lambda: 'invented style'
    assert selection.resolve_image_style(styles.chapter, styles.image) == 'wizardofoz'


def test_missing_configured_styles_use_registered_none(styles):
    styles.config.get_config.return_value = {'default_style': 'deleted-style'}
    assert selection.resolve_image_style(styles.chapter, styles.image) == 'none'


def test_first_use_bootstrap_rechecks_choices_once(styles):
    styles.records.clear()
    styles.registry.check_upgrade.side_effect = lambda: styles.records.update(wizardofoz={'name': 'Wizard of Oz'})
    assert selection.resolve_image_style(styles.chapter, styles.image) == 'wizardofoz'
    styles.registry.check_upgrade.assert_called_once()


def test_absent_catalog_fails_with_an_actionable_error(styles):
    styles.records.clear()
    with pytest.raises(ValueError, match='select a catalog style before rebuilding'):
        selection.resolve_image_style(styles.chapter, styles.image)
    styles.registry.check_upgrade.assert_called_once()


def test_redis_failures_are_not_mistaken_for_missing_styles(styles):
    styles.registry.r.type = Mock(side_effect=ConnectionError('Redis unavailable'))
    with pytest.raises(ConnectionError, match='Redis unavailable'):
        selection.resolve_image_style(styles.chapter, styles.image)
    styles.config.get_config.assert_not_called()
    styles.registry.check_upgrade.assert_not_called()
