"""Video mode's look at each still: what counts as a mistake, how it is put right, and when a clip has to wait."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

from bs4 import BeautifulSoup
import pytest

from artifact_editor.images import cast_quality as quality
from artifact_editor.images import jobs, still_prompt

NOAH = {'characters': {'Noah': {'name': 'Noah', 'description': 'A thin young man. Dark hair.', 'clothes': 'A black jacket.',
                                'must_be_seen': True}}}


def count(*tags, certain=True):
    return {'certain': certain, 'subjects': [{'character_tag': tag, 'position': 'left', 'appearance': 'a figure'} for tag in tags]}


def seen(*kinds, verdict='fix'):
    return {'verdict': verdict, 'defects': [{'kind': kind, 'location': 'left', 'evidence': f'{kind} seen', 'fix': 'x'} for kind in kinds]}


@pytest.mark.parametrize('inventory, comparison, verdict', [
    (count('Noah'), seen(verdict='pass'), 'pass'),
    (count('Noah', 'stranger'), seen('extra_person'), 'fix'),
    (count('Noah', 'Noah'), seen('duplicate_person'), 'fix'),
    (count(), seen('missing_person'), 'fix'),
    (count('stranger'), seen('wrong_identity'), 'fix'),
    (count('Noah'), seen('extra_person'), 'unsure'),  # Only one of the two sees a stranger.
    (count('Noah', 'stranger'), seen(verdict='pass'), 'unsure'),
    (count('Noah', 'stranger', certain=False), seen('extra_person'), 'unsure'),
    (count('Noah'), seen('wrong_clothes'), 'fix'),
    (count('Noah'), seen('wrong_clothes', verdict='unsure'), 'flag'),
    (count('Noah'), seen('wrong_held_object', 'wrong_action', 'wrong_framing', 'wrong_place', 'drawing_error'), 'flag'),
])
def test_only_what_both_looks_agree_on_or_plainly_wrong_clothes_is_drawn_again(inventory, comparison, verdict):
    assert quality.still_verdict(NOAH, inventory, comparison)['verdict'] == verdict


def test_somebody_who_may_be_out_of_view_is_not_missing():
    away = {'characters': {'Noah': {**NOAH['characters']['Noah'], 'must_be_seen': False}}}
    assert quality.still_verdict(away, count(), seen(verdict='pass'))['verdict'] == 'pass'


def review(inventory, comparison):
    return {**quality.still_verdict(NOAH, inventory, comparison), 'contract': NOAH, 'inventory': inventory}


def tries(*rows):
    return [{'file': str(number), 'how': how, 'kinds': list(kinds)} for number, (how, *kinds) in enumerate(rows)]


def test_each_mistake_gets_its_own_remedy_and_there_are_three_redraws():
    stranger = review(count('Noah', 'stranger'), seen('extra_person'))
    plan = jobs.next_try(stranger, tries(('first drawing', 'extra_person')))
    assert plan['how'] == 'edit' and plan['instruction']
    after = jobs.next_try(stranger, tries(('first drawing', 'extra_person'), ('edit', 'extra_person')))
    assert after['how'] == 'prompt' and 'Only Noah is in the picture, exactly 1 person' in after['correction']
    assert jobs.next_try(stranger, tries(*[('seed', 'extra_person')] * 4)) is None

    other = review(count('stranger'), seen('wrong_identity'))
    assert jobs.next_try(other, tries(('first drawing', 'wrong_identity')))['how'] == 'seed'
    assert 'thin young man' in jobs.next_try(other, tries(('first drawing', 'wrong_identity'), ('seed', 'wrong_identity')))['correction']

    clothes = review(count('Noah'), seen('wrong_clothes'))
    assert jobs.next_try(clothes, tries(('first drawing', 'wrong_clothes')))['correction'] == 'Noah wears A black jacket.'
    assert jobs.next_try(clothes, tries(('first drawing', 'wrong_clothes'), ('prompt', 'wrong_clothes'))) is None


def test_a_prompt_that_asks_for_company_is_put_right_at_once():
    other = review(count('stranger'), seen('wrong_identity'))
    first = tries(('first drawing', 'wrong_identity'))
    assert jobs.next_try(other, first, 'Noah stands, with seated background characters remaining visible')['how'] == 'prompt'
    assert jobs.next_try(other, first, 'Noah stands alone in the kitchen')['how'] == 'seed'
    assert not jobs.invites_company('A crowd fills the hall', 3)


class Chapter:
    chapterdir, language, title, number, nice = 'x', 'english', 'Book', 1, 'nice'
    author = SimpleNamespace(name='Somebody')

    def __init__(self, folder, video=True):
        self.folder, self.config, self.saves = folder, {'story_script': video}, 0
        self.tree = BeautifulSoup('<chapter><paragraph index="0">' + ''.join(
            f'<image index="{index}" src="{index}.png" seed="1" script_see="Noah waits." scene_characters="Noah"/>' for index in (4, 7))
            + '</paragraph></chapter>', 'xml')
        for image in self.images():
            (folder / image['src']).write_bytes(b'still')

    def images(self): return self.tree.find_all('image')
    def get_image(self, index): return self.tree.find('image', index=str(index))
    def load_xml(self, force=False): pass
    def get_paragraph_dir(self, index): return 'none'
    def get_image_filename(self, image): return str(self.folder / image['src']) if image.get('src') else None
    def save_image(self, image): self.saves += 1


@pytest.fixture
def studio(tmp_path, monkeypatch):
    """A chapter with two stills, whose looks come from ``answers`` and whose redraws are only names."""
    chapter, answers, order = Chapter(tmp_path), {}, []

    def look(chapter, image, path):
        order.append(('look', image['index']))
        verdicts = answers.get(image['index'], [])
        inventory, comparison = verdicts.pop(0) if verdicts else (count('Noah'), seen(verdict='pass'))
        return review(inventory, comparison)

    def draw(name):
        order.append(('draw', name['index']))
        file = f"{name['index']}-{len(order)}-{name['token']}.png"
        (tmp_path / file).write_bytes(b'again')
    monkeypatch.setattr(quality, 'review_still', look)
    monkeypatch.setattr(jobs.comfy, 'run_workflow_fn', draw)
    monkeypatch.setattr('artifact_editor.images.completions.publish_image_completion', Mock())
    monkeypatch.setattr(still_prompt, 'final_prompt', lambda name: 'Noah waits.')
    monkeypatch.setattr('artifact_editor.images.selector.htmx.gather_candidate_images',
                        lambda image, chapter: [str(path) for path in tmp_path.glob(f"{image['index']}-*.png")])
    chapter.get_workflow = lambda image, workflow_name, video_index, template_environment: {
        'index': image['index'], 'token': template_environment['FILENAME_PREFIX'].rsplit('_', 1)[1]}
    return SimpleNamespace(chapter=chapter, answers=answers, order=order)


STRANGER = (count('Noah', 'stranger'), seen('extra_person'))


def test_everything_is_looked_at_before_anything_is_drawn_again(studio):
    studio.answers.update({'4': [STRANGER], '7': [STRANGER]})
    shot = studio.chapter.get_image(4)
    shot['animated_src'] = 'old.mp4'
    assert jobs.check_stills(studio.chapter, [4, 7]) == ['4', '7']
    assert [what for what, _ in studio.order] == ['look', 'look', 'draw', 'draw', 'look', 'look']
    assert quality.still_state(shot) == 'pass' and shot['src'] != '4.png' and not quality.clip_held(shot)
    assert 'animated_src' not in shot.attrs and shot['animation_invalidated_ns']
    attempts = quality.still_attempts(shot)
    assert [row['how'] for row in attempts] == ['first drawing', 'edit'] and attempts[0]['seed'] == '1' and attempts[1]['seed'] == shot['seed']
    assert json.loads(Path(studio.chapter.folder / '4.png.still-review.json').read_text())['verdict'] == 'fix'
    assert jobs.check_stills(studio.chapter) == []  # Nothing is looked at twice.


def test_a_still_nobody_can_mend_is_held_with_every_attempt_and_the_best_one_selected(studio):
    worse = (count('Noah', 'stranger', 'another'), seen('extra_person'))
    studio.answers['4'] = [worse, worse, STRANGER, worse]
    jobs.check_stills(studio.chapter, [4])
    shot = studio.chapter.get_image(4)
    attempts = quality.still_attempts(shot)
    assert len(attempts) == 4 and shot['src'] == attempts[2]['file'] and shot['seed'] == attempts[2]['seed']
    assert quality.still_state(shot) == 'held' and quality.clip_held(shot)
    assert quality.still_note(shot)['reason'] == 'extra_person seen'
    assert all((studio.chapter.folder / row['file']).is_file() for row in attempts)

    before, shot['src'] = shot['src'], attempts[0]['file']
    assert quality.still_state(shot) == '' and quality.still_attempts(shot)
    jobs.release_still(shot, before)
    assert not quality.clip_held(shot) and quality.still_note(shot) is None
    assert not jobs.needs_check(studio.chapter, shot, drawn=True)  # A person's choice stands.


def test_a_choice_made_during_a_check_wins(studio, monkeypatch):
    shot = studio.chapter.get_image(4)

    def look(chapter, image, path):
        jobs.release_still(shot)
        return review(*STRANGER)
    monkeypatch.setattr(quality, 'review_still', look)
    jobs.check_stills(studio.chapter, [4])
    assert quality.still_state(shot) == 'released' and shot['src'] == '4.png'


def test_an_unusable_answer_holds_nothing_up(studio, monkeypatch):
    monkeypatch.setattr(quality, 'review_still', Mock(side_effect=ValueError('no JSON')))
    jobs.check_stills(studio.chapter, [4])
    assert quality.still_state(studio.chapter.get_image(4)) == 'unsure' and not quality.clip_held(studio.chapter.get_image(4))


def test_other_books_have_no_second_director(tmp_path):
    chapter = Chapter(tmp_path, video=False)
    chapter.load_xml = Mock(side_effect=AssertionError)
    assert jobs.check_stills(chapter) == [] and chapter.saves == 0


def test_a_held_clip_does_not_block_the_film(studio):
    from artifact_editor.chapter.readiness import animation_is_complete
    shot = studio.chapter.get_image(4)
    assert not animation_is_complete(shot, None, 48)
    shot.attrs.update(still_checked=shot['src'], still_verdict='held')
    assert animation_is_complete(shot, None, 48)


# The words

def template(name):
    return json.loads(next((Path(__file__).parents[1] / 'templates').glob(name)).read_text())


def test_a_film_is_not_asked_for_seated_company_and_its_last_words_are_saved(monkeypatch):
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(COMFY_DIRS={'comfyui': {'OUTPUT_DIR': '/out/'}}))
    workflow = template('ui.t2i.krea2-references_*.json')
    assert all(words in json.dumps(workflow, ensure_ascii=False) for words in still_prompt.SEATED)
    still_prompt.for_video(workflow, correction='Only Noah.', name='shot')
    assert 'seated' not in json.dumps(workflow)
    graph = next(g for g in workflow['definitions']['subgraphs'] if any(n['type'] == 'CLIPTextEncode' for n in g['nodes']))
    encoder = next(node for node in graph['nodes'] if node['type'] == 'CLIPTextEncode')
    saver = next(node for node in graph['nodes'] if node.get('title', '').startswith('Final prompt'))
    source = {link['target_id']: link['origin_id'] for link in graph['links'] if link['target_id'] in (encoder['id'], saver['id'])}
    assert source[encoder['id']] == source[saver['id']]
    assert next(n for n in graph['nodes'] if n['id'] == source[saver['id']])['widgets_values'][0] == 'Only Noah.'
    assert saver['widgets_values_named']['file_name'] == 'shot.final-prompt'


def test_the_comparison_sends_the_cast_after_the_still(tmp_path, monkeypatch):
    import llama_inference
    from PIL import Image
    for name, size in (('still', (1920, 1080)), ('noah', (2048, 2048))):
        Image.new('RGB', size).save(tmp_path / f'{name}.png')
    sent = Mock(return_value='{}')
    monkeypatch.setattr(llama_inference, '_request', sent)
    llama_inference.chat_completion(None, 'Look', image_path=tmp_path / 'still.png', reference_image_paths=[tmp_path / 'noah.png'])
    request = sent.call_args.args[0]
    assert request['reference_image_paths'] == [tmp_path / 'noah.png']
    import base64, io
    small = Image.open(io.BytesIO(base64.b64decode(llama_inference._reference_data_url(tmp_path / 'noah.png').split(',')[1])))
    assert small.size == (640, 640)


def test_the_page_shows_why_and_every_attempt():
    from jinja2 import Environment, FileSystemLoader
    env = Environment(loader=FileSystemLoader(Path(jobs.__file__).parents[1] / 'chapter/templates'), autoescape=True)
    env.globals.update(still_note=quality.still_note, still_attempts=quality.still_attempts,
                       url_for=lambda name, **kwargs: kwargs.get('filename', name))
    image = BeautifulSoup('<image index="4" src="b.png" still_checked="b.png" still_verdict="held" still_reason="A man &lt;b&gt; by the sink"/>', 'xml').image
    image['still_attempts'] = json.dumps([{'file': 'a.png', 'how': 'first drawing', 'verdict': 'fix', 'reason': 'Two men', 'seed': '1'},
                                          {'file': 'b.png', 'how': 'edit', 'verdict': 'fix', 'reason': 'One man', 'seed': '2'}])
    show = lambda name: env.get_template(name).render(image=image, chapter=SimpleNamespace(kwargs={}), editor_url='/editor')
    page = show('chapter_timeline_still_review.html')
    assert page.count('Use this one') == 2 and 'Try again' in page and 'Two men' in page and 'A man &lt;b&gt;' in page
    assert 'Clip held' in show('chapter_timeline_image_label.html')
    image['still_verdict'] = 'pass'
    assert 'wa-badge' not in show('chapter_timeline_image_label.html')
    del image['still_attempts']
    assert show('chapter_timeline_still_review.html').strip() == ''
