import importlib.util
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('reference_images', Path(__file__).parents[1] / 'src/artifact_editor/reference_images.py')
reference = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reference)


class ReferenceTests(unittest.TestCase):
    def test_export_uses_generation_template_and_substitutes_current_description(self):
        def template(*args):
            return SimpleNamespace(serialize=lambda: {
                'latent': {'class_type': 'EmptySD3LatentImage', 'inputs': {}},
                'sample': {'class_type': 'KSampler', 'inputs': {}},
                'text': {'class_type': 'Text', 'inputs': {'text': '{{PROMPT}}'}},
                'save': {'class_type': 'SaveImage', 'inputs': {'filename_prefix': '{{FILENAME_PREFIX}}'}},
            })
        with TemporaryDirectory() as root, patch.dict(sys.modules, {
            'comfy': SimpleNamespace(load_workflow_template=template),
            'const': SimpleNamespace(COMFY_DIRS={'artifactserver': {'WORKFLOWS_DIR': root}}, COMFYUI_UI_URL='http://localhost:8188/'),
        }):
            for kind, size in [('props', (1024,1024)), ('characters', (768,1152)), ('scenes', (1536,1024))]:
                description = 'Current edited description'
                if kind == 'characters':
                    description += ' of a traveler in a red coat holding a lantern.'
                url = reference.open_reference_workflow(kind, description)
                filename = url.split('workflow=')[1]
                data = json.loads((Path(root) / filename).read_text())
                prompt = data['text']['inputs']['text']
                self.assertIn(description, prompt)
                if kind == 'characters':
                    self.assertIn(reference.EMPTY_HANDS, prompt)
                    self.assertLess(prompt.index('Leave out any handheld objects'), prompt.index(description))
                    self.assertIn('worn accessories only', prompt)
                else:
                    self.assertNotIn(reference.EMPTY_HANDS, prompt)
                if kind != 'scenes':
                    self.assertIn('strong contrast', data['text']['inputs']['text'])
                for word in ('signboard', 'goblet', 'pigeon'):
                    self.assertNotIn(word, data['text']['inputs']['text'].lower())
                self.assertEqual(data['latent']['inputs'], dict(width=size[0], height=size[1]))
                self.assertTrue(data['save']['inputs']['filename_prefix'].startswith(kind + '/'))
            with self.assertRaises(ValueError):
                reference.open_reference_workflow('props', ' ')


if __name__ == '__main__':
    unittest.main()


def test_character_prompt_uses_book_style_without_changing_identity(monkeypatch):
    from artifact_editor import config
    from artifact_editor.images import style_selection
    chapter = SimpleNamespace(bookdir='Author/Book', config={'default_style': 'chapter_override'})
    settings = {}
    monkeypatch.setattr(config, 'get_config', lambda directory: {'Author/Book': settings}[directory])
    monkeypatch.setattr(style_selection, 'catalog_style', lambda key: {'ink': 'ink_style'}.get(key))
    styles = SimpleNamespace(Style=lambda key: {'ink_style': SimpleNamespace(prompt='Ink drawing of {prompt}')}[key])
    monkeypatch.setitem(sys.modules, 'styler.styles', styles)
    identity = 'A traveler in a blue coat'
    assert reference.character_prompt(chapter, identity) == identity
    settings['default_style'] = 'ink'
    assert reference.character_prompt(chapter, identity) == 'Ink drawing of ' + identity
    styles.Style = lambda key: SimpleNamespace(name='Ink', prompt='{prompt} Ink ')
    assert reference.character_prompt(chapter, identity) == 'Render the character in Ink. ' + identity
    styles.Style = lambda key: SimpleNamespace(name='Ink', prompt='Etching of {prompt} with fine lines')
    assert reference.character_prompt(chapter, identity) == 'Etching of ' + identity + ' with fine lines'
    settings['default_style'] = 'missing'
    assert reference.character_prompt(chapter, identity) == identity
