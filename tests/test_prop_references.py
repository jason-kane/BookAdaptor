import importlib.util
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from bs4 import BeautifulSoup

spec = importlib.util.spec_from_file_location('prop_records', Path(__file__).parents[1] / 'src/artifact_editor/props/props.py')
props = importlib.util.module_from_spec(spec)
with patch.dict(sys.modules, {'const': SimpleNamespace(LIBRARY_DIR='/unused'),
                              'logger': SimpleNamespace(log=lambda *args: Mock())}):
    spec.loader.exec_module(props)


class PropReferenceTests(unittest.TestCase):
    def test_selected_references_generated_once_and_unused_props_skipped(self):
        with TemporaryDirectory() as root, patch.object(props.const, 'LIBRARY_DIR', root):
            chapter = SimpleNamespace(chapterdir='a/b/1')
            props.save_props(chapter, {'rose': {'name': 'Rose', 'description': 'A red rose'},
                                       'rock': {'name': 'Rock', 'description': 'A rock'}})
            image = BeautifulSoup('<image scene_props="Rose,rose"/>', 'xml').image
            def draw(chapter, tag):
                (props.directory(chapter) / f'{tag}.png').write_bytes(b'reference')
            with patch.object(props, 'draw_prop', side_effect=draw) as generate:
                props.ensure_prop_references(chapter, image)
                props.ensure_prop_references(chapter, image)
                generate.assert_called_once_with(chapter, 'rose')
            self.assertFalse((props.directory(chapter) / 'rock.png').exists())

    def test_reference_generation_must_save_an_image(self):
        with TemporaryDirectory() as root, patch.object(props.const, 'LIBRARY_DIR', root):
            chapter = SimpleNamespace(chapterdir='a/b/1')
            props.save_props(chapter, {'rose': {'name': 'Rose', 'description': 'A red rose'}})
            image = BeautifulSoup('<image scene_props="rose"/>', 'xml').image
            with patch.object(props, 'draw_prop'), self.assertRaisesRegex(ValueError, 'not saved'):
                props.ensure_prop_references(chapter, image)

