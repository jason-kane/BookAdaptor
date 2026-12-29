from bs4 import BeautifulSoup
from jinja2 import Environment, FileSystemLoader


def test_missing_caption_badge_only_for_uncaptioned_images():
    env = Environment(loader=FileSystemLoader('src/artifact_editor/characters/templates'), autoescape=True)
    env.globals['url_for'] = lambda *args, **kwargs: '/caption'
    template = env.get_template('character_lora_image.html')
    for filename, captions, missing in [
        ('one.png', {}, True),
        ('one.png', {'one.png': '   '}, True),
        ('one.png', {'one.png': 'A portrait'}, False),
        ('', {}, False),
    ]:
        html = template.render(filename=filename, captions=captions, reference_images=[],
                               generated=[], lora_url='/lora', chapter=type('Chapter', (), {'kwargs': {}})())
        badge = BeautifulSoup(html, 'html.parser').select_one('[data-missing-caption]')
        assert badge.text == 'Missing Caption'
        assert (not badge.has_attr('hidden')) is missing
