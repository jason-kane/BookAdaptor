import ast
import json
import re
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from bs4 import BeautifulSoup


class ExtractionTests(unittest.TestCase):
    def test_only_supported_new_characters_are_added(self):
        path = Path(__file__).parents[1] / 'characters.py'
        tree = ast.parse(path.read_text())
        nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef)
                 and n.name in {'extract_characters', 'extract_storyteller', 'name_to_tag',
                                'resolve_character_tag', 'character_names'}]
        original = {'name': 'Alice', 'tag': 'Alice', 'description': 'Custom', 'voices': [{'id': 'voice'}]}
        catalog = {'Alice': original}
        model = Mock(side_effect=[
            [{'name': 'alice', 'description': 'Replacement', 'evidence': 'Alice'},
             {'name': 'Fox', 'description': 'A red fox', 'evidence': 'a red fox'}],
            [{'name': 'fox', 'description': '', 'evidence': 'a red fox'},
             {'name': 'Dragon', 'description': '', 'evidence': 'invented dragon'},
             {'name': 'Narrator', 'description': '', 'evidence': 'Alice'}, None],
        ])
        create = Mock(side_effect=lambda _chapter, name, record: catalog.update({record['tag']: record}))
        namespace = {'json': json, 're': re, 'llm': SimpleNamespace(json_prompt=model),
                     '__package__': 'artifact_editor.characters',
                     'get_book_catalog': lambda chapter: dict(catalog),
                     'get_book_character': lambda chapter, tag: catalog.get(tag),
                     'create_book_character': create}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), 'exec'), namespace)
        story = BeautifulSoup('<chapter><paragraph><phrase>Alice saw a red fox.</phrase>'
                              '<image description="invented dragon"/></paragraph></chapter>', 'xml')
        chapter = SimpleNamespace(get_xml=lambda: story)
        self.assertEqual(namespace['extract_characters'](chapter), 1)
        records = dict(catalog)
        self.assertEqual(records['Alice'], original)
        self.assertEqual(records['Fox']['description'], 'A red fox')
        self.assertEqual(records['Fox']['voices'], [])
        self.assertEqual(model.call_count, 2)
        self.assertTrue(all(call.kwargs['max_output_tokens'] == 4096
                            for call in model.call_args_list))
        self.assertIn('complete first-pass inventory', model.call_args_list[0].args[0])
        self.assertIn('Independently audit', model.call_args_list[1].args[0])
        self.assertNotIn('invented dragon', model.call_args_list[0].args[0])
        model.side_effect = [[{'name': 'Fox', 'description': 'A fox', 'evidence': 'a red fox'}], [],
                             # A single empty scan is checked against the source once more.
                             [{'name': 'Fox'}]]
        self.assertEqual(namespace['extract_characters'](chapter), 0)
        story.find('phrase').decompose()
        model.reset_mock()
        self.assertEqual(namespace['extract_characters'](chapter), 0)
        model.assert_not_called()

    def storyteller(self, answer, catalog=None, title='The Elegy of Ian N. Gerry'):
        path = Path(__file__).parents[1] / 'characters.py'
        tree = ast.parse(path.read_text())
        nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef)
                 and n.name in {'extract_characters', 'extract_storyteller', 'name_to_tag',
                                'resolve_character_tag', 'character_names'}]
        catalog = {'Narrator': {'name': 'Narrator', 'tag': 'Narrator'}, **(catalog or {})}
        # Both inventory scans overlook the protagonist, as they did in production.
        model = Mock(side_effect=[answer, [], []])
        namespace = {'json': json, 're': re, 'llm': SimpleNamespace(json_prompt=model),
                     '__package__': 'artifact_editor.characters',
                     'get_book_catalog': lambda chapter: dict(catalog),
                     'get_book_character': lambda chapter, tag: catalog.get(tag),
                     'create_book_character': lambda _c, name, record: catalog.update({record['tag']: record})}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), 'exec'), namespace)
        story = BeautifulSoup('<chapter><paragraph><phrase>I was asleep. I heard my door. </phrase>'
                              '<phrase>Uncle Gerry was out.</phrase></paragraph></chapter>', 'xml')
        chapter = SimpleNamespace(get_xml=lambda: story, title=title)
        return namespace['extract_characters'](chapter), catalog

    def test_first_person_storyteller_named_only_in_the_title_is_created(self):
        answer = {'reasoning': '', 'narrator': 'participant', 'name': 'Ian N. Gerry',
                  'evidence': ['I was asleep.']}
        count, catalog = self.storyteller(answer)
        self.assertEqual(count, 1)
        self.assertEqual(catalog['Ian_N_Gerry']['name'], 'Ian N. Gerry')

    def test_unsupported_or_known_storytellers_are_not_created(self):
        good = {'reasoning': '', 'narrator': 'participant', 'name': 'Ian N. Gerry',
                'evidence': ['I was asleep.']}
        known = {'Ian_Noah_Gerry': {'name': 'Ian Noah Gerry', 'tag': 'Ian_Noah_Gerry'}}
        for change, existing in [
            ({'narrator': 'outside'}, None), ({'name': ''}, None), ({'name': 'Narrator'}, None),
            ({'name': 'Bob'}, None), ({'evidence': ['I invented this.']}, None),
            ({'name': 'Ian Noah Gerry'}, known),
        ]:
            with self.subTest(change=change):
                count, catalog = self.storyteller({**good, **change}, existing)
                self.assertEqual(count, 0)
                self.assertEqual(set(catalog), {'Narrator', *(existing or {})})
