"""Duration boundaries keep long narration phrases isolated without splitting audio."""
import importlib.util
from pathlib import Path
import unittest
from bs4 import BeautifulSoup

spec = importlib.util.spec_from_file_location('long_phrase_timeline',
    Path(__file__).parents[1] / 'src/artifact_editor/chapter/timeline.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class LongPhraseBoundaryTests(unittest.TestCase):
    def plan(self, before, long='8.64'):
        soup = BeautifulSoup(f'<chapter><paragraph><image index="1"/>'
            f'<phrase index="8" duration="{before}" frames="100"/>'
            f'<phrase index="9" duration="{long}" frames="216"/>'
            '<phrase index="10" duration="1.2" frames="30"/>'
            '<phrase index="11" duration="1.88" frames="47"/>'
            '</paragraph></chapter>', 'xml')
        module.add_import_images(soup)
        return soup

    def test_long_phrase_after_two_seconds_gets_its_own_image(self):
        soup = self.plan('2')
        self.assertEqual([image.find_next('phrase')['index'] for image in soup.find_all('image')], ['8', '9', '10'])
        self.assertEqual(soup.find('phrase', index='9').find_previous('image')['frames'], '216')
        before = str(soup)
        module.add_import_images(soup)
        self.assertEqual(str(soup), before)

    def test_monkeys_paw_boundary_after_phrase_eight(self):
        soup = self.plan('6.28')
        self.assertEqual(soup.find('phrase', index='9').find_previous_sibling().name, 'image')
        self.assertEqual(soup.find('phrase', index='10').find_previous_sibling().name, 'image')

    def test_under_two_seconds_does_not_force_a_leading_boundary(self):
        soup = self.plan('1.99')
        self.assertNotEqual(soup.find('phrase', index='9').find_previous_sibling().name, 'image')

    def test_exactly_eight_seconds_is_not_a_long_phrase(self):
        soup = self.plan('2', '8')
        self.assertNotEqual(soup.find('phrase', index='9').find_previous_sibling().name, 'image')

    def test_sound_after_long_phrase_belongs_to_the_following_image(self):
        soup = BeautifulSoup('<chapter><paragraph><image index="0"/>'
            '<phrase index="0" duration="2" frames="50"/>'
            '<phrase index="1" duration="9" frames="225"/>'
            '<sound index="0" duration="1" frames="25"/>'
            '<phrase index="2" duration="2" frames="50"/>'
            '</paragraph></chapter>', 'xml')
        module.add_import_images(soup)
        self.assertEqual(soup.sound.find_previous_sibling().name, 'image')
        self.assertEqual(soup.find('phrase', index='1').find_previous('image')['frames'], '225')

    def test_long_phrase_only_repair_does_not_add_optional_slots(self):
        soup = BeautifulSoup('<chapter><paragraph><image index="0"/>'
            '<phrase index="0" duration="7" frames="175"/>'
            '<phrase index="1" duration="7" frames="175"/>'
            '</paragraph></chapter>', 'xml')
        module.add_import_images(soup, long_phrases_only=True)
        self.assertEqual(len(soup.find_all('image')), 1)
