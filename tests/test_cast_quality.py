"""Cast validation inventories pixels and never selects rejected outputs."""
import ast
from contextvars import ContextVar
import importlib.util
import json
import logging
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock
import uuid

from bs4 import BeautifulSoup
import pytest

ROOT = Path(__file__).parents[1]
spec = importlib.util.spec_from_file_location('cast_quality', ROOT / 'src/artifact_editor/images/cast_quality.py')
quality = importlib.util.module_from_spec(spec)
spec.loader.exec_module(quality)
CONTRACT = {'count': 2, 'characters': {'father': {'name': 'Father'}, 'son': {'name': 'Son'}}}


def inventory(tags):
    return {'count': len(tags), 'certain': True, 'subjects': [
        {'character_tag': tag, 'position': str(i), 'appearance': 'visible figure'} for i, tag in enumerate(tags)],
        'explanation': 'Two older figures and one younger figure' if len(tags) == 3 else 'One father and one son'}


def test_inventory_rejects_extra_and_duplicate_figures_without_count_hint(tmp_path, monkeypatch):
    path = tmp_path / 'candidate.png'
    path.write_bytes(b'image')
    call = Mock(return_value=json.dumps(inventory(['father', 'father', 'son'])))
    monkeypatch.setitem(sys.modules, 'llama_inference', SimpleNamespace(chat_completion=call))
    result = quality.review_candidate(path, CONTRACT, seed=1, attempt=1)
    assert result['accepted'] is False and not quality.candidate_allowed(path)
    assert 'exactly 2' not in call.call_args.args[1]
    call.return_value = json.dumps(inventory(['father', 'son']))
    assert quality.review_candidate(path, CONTRACT, seed=2, attempt=2)['accepted']
    assert quality.candidate_allowed(path)


@pytest.mark.parametrize('result', ['not json', json.dumps({'count': 2}),
    json.dumps({**inventory(['father', 'son']), 'count': True})])
def test_incomplete_review_never_leaves_candidate_selectable(tmp_path, monkeypatch, result):
    path = tmp_path / 'candidate.png'; path.write_bytes(b'image')
    monkeypatch.setitem(sys.modules, 'llama_inference', SimpleNamespace(chat_completion=Mock(return_value=result)))
    with pytest.raises(ValueError):
        quality.review_candidate(path, CONTRACT, seed=1, attempt=1)
    assert not quality.candidate_allowed(path)


def test_offscreen_contract_uses_only_planned_visible_characters(monkeypatch):
    image = BeautifulSoup('<image index="7" scene_characters="father,son" extension_prompt="Close up of father, son offscreen"/>', 'xml').image
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters.characters', SimpleNamespace(
        get_book_catalog=lambda _: CONTRACT['characters'], resolve_character_tag=lambda _, tag: tag))
    monkeypatch.setitem(sys.modules, 'llama_inference', SimpleNamespace(chat_completion=Mock(
        return_value='{"visible_character_tags":["father"],"explanation":"Son offscreen"}')))
    contract = quality.expected_cast(None, image)
    assert contract['count'] == 1 and list(contract['characters']) == ['father']
    assert contract['excluded_portraits'] == ['son']


@pytest.mark.parametrize('scenario', ['repair', 'duplicates', 'crowded', 'occupied', 'empty_error', 'redraw', 'cleanup', 'still_extra', 'plural', 'strict'])
def test_generation_reseeds_and_publishes_only_a_passed_candidate(tmp_path, monkeypatch, scenario):
    image = BeautifulSoup('<chapter><paragraph index="0"><image index="76" sequence_parent="34" '
        'scene_characters="father,son" extension_prompt="Two men" extension_seed="17" seed="17" src="old.png" animated_src="old.mp4"/></paragraph></chapter>', 'xml').image
    old = tmp_path / 'old.png'; old.write_bytes(b'old')
    produced, requests = [], []
    chapter = SimpleNamespace(nice='book', get_image=lambda _: image, get_image_filename=lambda _: str(old), save_image=Mock())
    def workflow(*args, **kwargs):
        environment = dict(kwargs['template_environment']); requests.append(environment)
        return environment
    chapter.get_workflow = workflow
    def run(environment):
        path = tmp_path / (environment['FILENAME_PREFIX'] + '.png')
        path.write_bytes(b'candidate'); produced.append(str(path))
        return [str(path)]
    monkeypatch.setitem(sys.modules, 'artifact_editor.images.selector.htmx', SimpleNamespace(
        gather_candidate_images=lambda *_: [str(old)] + [p for p in produced if quality.candidate_allowed(p)]))
    monkeypatch.setitem(sys.modules, 'artifact_editor.textoviva.workflow', SimpleNamespace(
        image_workflow_name=lambda t: t, default_image_workflow=lambda *args: args[-1]))
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.plot_outline', SimpleNamespace(ensure_plot_outline=lambda _: []))
    monkeypatch.setitem(sys.modules, 'artifact_editor.images.source', SimpleNamespace(SOURCE_WORKFLOW='source'))
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.scenes', SimpleNamespace(ensure_scene_reference=lambda *_: None))
    monkeypatch.setitem(sys.modules, 'artifact_editor.images.extensions', SimpleNamespace(EXTENSION_WORKFLOW='extend',
        workflow_inputs=lambda c, i: {'IMAGE_1': 'source.png', 'SEED': int(i['extension_seed']), 'PROMPT': 'Two men.'},
        source_signature=lambda c, i: 'signature-' + i['extension_seed']))
    contract = CONTRACT
    if scenario in ('plural', 'strict'):
        contract = {'characters': {'Bird': {'name': 'Bird'}, 'Hen': {'name': 'Hen'},
                    'snakes': {'name': 'snakes', 'quantity': 'plural', 'description': 'small snakes'}}}
    monkeypatch.setattr(quality, 'expected_cast', lambda *_: contract)
    monkeypatch.setitem(sys.modules, 'artifact_editor.images.cast_quality', quality)
    if scenario == 'empty_error':
        monkeypatch.setattr(quality, 'empty_scene', Mock(side_effect=RuntimeError('Empty scene unavailable')))
    answers = [json.dumps(inventory(['father', 'father', 'son']))] * 3
    if scenario in ('plural', 'strict'):
        answers[0] = json.dumps(inventory(['Bird', 'Hen', 'snakes']))
        answers[1:] = [json.dumps(inventory(['Bird', 'Bird', 'Hen', 'snakes']))] * 2
    if scenario == 'crowded':
        answers = [json.dumps(inventory(['father', 'son'] + [None] * 5))] * 3
    if scenario in ('redraw', 'cleanup', 'still_extra'):
        pair = inventory(['father', 'son', None, None])
        for i, subject in enumerate(pair['subjects']):
            subject['position'] = ('foreground' if i < 2 else 'background') + str(i)
        extra = json.dumps(inventory(['father', 'son', None]))
        answers = [json.dumps(pair), json.dumps(pair),
                   json.dumps(inventory(['father', 'son'])) if scenario == 'redraw' else extra]
        if scenario == 'cleanup':
            answers[1], answers[2] = answers[2], answers[1]
        if scenario != 'redraw':
            answers.append(extra if scenario == 'still_extra' else json.dumps(inventory(['father', 'son'])))
    if scenario == 'occupied': answers[2] = json.dumps(inventory([None]))
    if scenario != 'occupied':
        answers.insert(2, json.dumps(inventory([])))
    if scenario == 'repair': answers[1] = json.dumps(inventory(['father', 'son']))
    monkeypatch.setitem(sys.modules, 'llama_inference', SimpleNamespace(chat_completion=Mock(side_effect=answers)))
    complete = Mock()
    monkeypatch.setitem(sys.modules, 'artifact_editor.images.completions', SimpleNamespace(publish_image_completion=complete))
    comfy = SimpleNamespace(run_workflow_fn=run, workflow_progress=ContextVar('progress', default=None))
    monkeypatch.setitem(sys.modules, 'comfy', comfy)
    source = ROOT / 'src/artifact_editor/images/jobs.py'
    function = next(n for n in ast.parse(source.read_text()).body if isinstance(n, ast.FunctionDef) and n.name=='generate_timeline_image')
    namespace = {'os': os, 'uuid': uuid, 'logging': logging, '__name__': 'test_jobs',
                 'comfy': comfy, 'const': SimpleNamespace(DEFAULT_IMAGE_TEMPLATE='extend')}
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(source), 'exec'), namespace)
    generate = namespace['generate_timeline_image']
    if scenario in ('redraw', 'cleanup', 'still_extra'):
        if scenario == 'still_extra':
            generate(chapter, 76)
            assert image['src'] == Path(produced[3]).name
            assert quality.candidate_allowed(produced[3])
            assert 'warning' in json.loads(Path(produced[3] + '.cast-review.json').read_text())
        else:
            generate(chapter, 76)
            assert image['src'] == Path(produced[-1]).name
        assert len(produced) == (4 if scenario == 'redraw' else 5)
        if scenario != 'redraw':
            assert requests[4]['CAST_REPAIR_IMAGE'] == produced[1 if scenario == 'cleanup' else 3]
            assert 'CAST_REBUILD' not in requests[4] and 'FINAL_CAST' not in requests[4]
            assert 'precise removal' in requests[4]['PROMPT']
        assert 'Remove both background figures' in requests[1]['PROMPT']
        assert requests[2]['CAST_REPAIR_IMAGE'] == 'source.png'
        assert 'Remove everyone' in requests[2]['PROMPT']
        assert requests[2]['FILENAME_PREFIX'].startswith('empty_scene_')
        assert requests[3]['IMAGE_1'] == produced[2]
        assert '90 degrees' in requests[3]['PROMPT']
        assert 'Father' in requests[3]['PROMPT'] and 'Son' in requests[3]['PROMPT']
        return
    if scenario == 'plural':
        warn = Mock()
        generate(chapter, 76, on_plural_warning=warn)
        assert len(produced) == 4 and image['src'] == Path(produced[0]).name
        assert image['extension_source_signature'] == 'signature-' + str(requests[0]['SEED'])
        assert warn.call_args.args[0] == 76 and 'snakes' in warn.call_args.args[1]
        assert [quality.candidate_allowed(p) for p in produced] == [True, False, True, False]
        return
    if scenario == 'repair':
        generate(chapter, 76)
        assert len(produced) == 2
        assert image['src'] == Path(produced[1]).name and 'animated_src' not in image.attrs
        assert image['extension_seed'] != '17' and image['extension_source_signature'] == 'signature-' + image['extension_seed']
        chapter.save_image.assert_called_once_with(image); complete.assert_called_once()
        assert 'precise removal' in requests[1]['PROMPT']
        assert requests[1]['CAST_REPAIR_IMAGE'] == produced[0]
    else:
        generate(chapter, 76)
        assert len(produced) == (2 if scenario == 'empty_error' else 3 if scenario == "occupied" else 4)
        if scenario in ('crowded', 'duplicates'):
            assert requests[3]['CAST_REBUILD'] is True
            assert requests[3]['FINAL_CAST'] == contract['characters']
            assert 'CAST_REPAIR_IMAGE' not in requests[3]
            assert 'Two men' in requests[3]['PROMPT']
            if scenario == 'crowded':
                assert requests[1]['CAST_REBUILD'] is True
                assert 'CAST_REPAIR_IMAGE' not in requests[1]
            else:
                assert requests[1]['CAST_REPAIR_IMAGE'] == produced[0]
        selected = next(p for p in produced if Path(p).name == image['src'])
        assert quality.candidate_allowed(selected)
        assert 'warning' in json.loads(Path(selected + '.cast-review.json').read_text())
        assert 'animated_src' not in image.attrs
        chapter.save_image.assert_called_once(); complete.assert_called_once()
    assert requests[0]['SEED'] != requests[1]['SEED']


def test_targeted_removal_keeps_one_identity_and_locates_extra():
    text = quality.repair_instruction(CONTRACT, inventory(['father', 'father', 'son']))
    data = json.loads(text[text.index('{'):])
    assert [s['name'] for s in data['keep']] == ['Father', 'Son']
    assert data['remove'][0]['position'] == '1'
    assert quality.repair_instruction(CONTRACT, inventory(['father'])) is None
    assert quality.repair_instruction(CONTRACT, {**inventory(['father', 'father', 'son']), 'certain': False}) is None


def test_existing_repair_requires_matching_pixels_cast_and_requested_edit(tmp_path, monkeypatch):
    from PIL import Image, PngImagePlugin
    path = tmp_path / 'bad.png'
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text('prompt', json.dumps({'1': {'_meta': {'title': 'PROMPT'}, 'inputs': {'value': 'Requested change: Two men.'}}}))
    Image.new('RGB', (8, 8)).save(path, pnginfo=metadata)
    monkeypatch.setitem(sys.modules, 'llama_inference', SimpleNamespace(chat_completion=Mock(
        return_value=json.dumps(inventory(['father','father','son'])))))
    quality.review_candidate(path, CONTRACT, seed=1, attempt=0)
    assert quality.repair_from_review(path, CONTRACT, 'Two men.')
    assert quality.repair_from_review(path, CONTRACT, 'A different shot.') is None
    Image.new('RGB', (8, 8), 'red').save(path)
    assert quality.repair_from_review(path, CONTRACT, 'Two men.') is None


def test_shot_animals_include_supporting_subjects_and_override_conflicting_portrait(tmp_path, monkeypatch):
    image = BeautifulSoup('<image index="4" scene_characters="Bird" '
        'extension_prompt="A swallow hovers near a hen and several snakes."/>', 'xml').image
    catalog = {'Bird': {'name': 'Bird', 'description': 'A humanlike crow in a coat'}}
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters.characters', SimpleNamespace(
        get_book_catalog=lambda _: catalog, resolve_character_tag=lambda _, tag: tag))
    call = Mock(return_value=json.dumps({
        'visible_character_tags': ['Bird'], 'shot_appearances': {'Bird': 'A small swallow'},
        'incompatible_portraits': ['Bird'],
        'supporting_subjects': [{'kind': 'animal', 'name': 'hen', 'description': 'hen', 'quantity': 1},
                                {'kind': 'animal', 'name': 'snakes', 'description': 'small snakes', 'quantity': 'plural'}]}))
    monkeypatch.setitem(sys.modules, 'llama_inference', SimpleNamespace(chat_completion=call))
    contract = quality.expected_cast(None, image)
    assert contract['excluded_portraits'] == ['Bird']
    assert contract['characters']['Bird']['description'] == 'A small swallow'
    assert 'crow' in catalog['Bird']['description']
    assert 'hen' in quality.cast_instruction(contract)
    assert 'snakes (two or more clearly separate individuals' in quality.cast_instruction(contract)
    path = tmp_path / 'candidate.png'
    path.write_bytes(b'image')
    valid = ['Bird', 'hen', 'snakes', 'snakes']
    for tags in (valid, valid[1:], valid[:-1], valid + ['Bird'], valid + [None], ['Bird', 'hen']):
        call.return_value = json.dumps(inventory(tags))
        result = quality.review_candidate(path, contract, seed=1, attempt=1)
        assert result['accepted'] == (tags == valid)
        repair = quality.repair_instruction(contract, result['inventory'])
        if tags == valid[:-1]:
            assert 'Keep every existing subject' in repair and '"subject": "snakes"' in repair
            assert '"add": 1' in repair and '"final_count": 2' in repair
        elif tags in (valid + ['Bird'], valid + [None]):
            assert 'precise removal' in repair
        else:
            assert repair is None
        assert 'crow' not in call.call_args.args[1]


def test_unrelated_catalog_identity_does_not_displace_explicit_shot_animals(monkeypatch):
    image = BeautifulSoup('<image index="4" scene_characters="Bird" extension_prompt="A swallow and a hen"/>', 'xml').image
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters.characters', SimpleNamespace(
        get_book_catalog=lambda _: {'Bird': {'description': 'A humanoid crow'}},
        resolve_character_tag=lambda _, tag: tag))
    plan = {'visible_character_tags': [], 'supporting_subjects': [
        {'kind': 'animal', 'name': name, 'description': name, 'quantity': 1} for name in ('swallow', 'hen')]}
    monkeypatch.setitem(sys.modules, 'llama_inference', SimpleNamespace(chat_completion=Mock(return_value=json.dumps(plan))))
    contract = quality.expected_cast(None, image)
    assert contract['excluded_portraits'] == ['Bird']
    assert set(contract['characters']) == {'swallow', 'hen'}


def test_group_repair_preserves_original_side_and_corrects_mixed_counts():
    contract = {'characters': {'Bird': {'name': 'Bird'}, 'Hen': {'name': 'Hen'},
                              'snakes': {'name': 'snakes', 'description': 'small snakes', 'quantity': 'plural'}}}
    first = inventory(['Hen', 'Bird', 'snakes'])
    first['subjects'][1]['position'] = 'right mid-ground, hovering'
    for count in (1, 2, 7):
        second = inventory(['Bird', 'Bird', 'Hen'] + ['snakes'] * count)
        second['subjects'][0]['position'] = 'left foreground'
        second['subjects'][1]['position'] = 'right foreground'
        prompt = quality.repair_instruction(contract, second, first)
        edits = json.loads(prompt[prompt.index('{'):])
        assert [s['position'] for s in edits['remove']] == ['left foreground']
        assert edits['keep'][0]['position'] == 'right foreground'
        assert edits['keep'][1]['name'] == 'Hen'
        if count == 1:
            assert edits['add'][0]['subject'] == 'snakes' and edits['add'][0]['add'] == 1
        else:
            assert edits['add'] == []


def test_plural_warning_never_relaxes_explicit_or_uncertain_counts():
    contract = {'characters': {'Bird': {}, 'snakes': {'quantity': 'plural'}}}
    assert quality.plural_shortfalls(contract, inventory(['Bird', 'snakes'])) == ['snakes']
    assert quality.plural_shortfalls(contract, inventory(['Bird', 'snakes', 'snakes'])) == []
    for tags in (['Bird'], ['snakes'], ['Bird', 'Bird', 'snakes'], ['Bird', 'snakes', None]):
        assert quality.plural_shortfalls(contract, inventory(tags)) is None
    assert quality.plural_shortfalls(contract, dict(inventory(['Bird', 'snakes']), certain=False)) is None
    contract['characters']['snakes']['quantity'] = 2
    assert quality.plural_shortfalls(contract, inventory(['Bird', 'snakes'])) is None


def test_cast_count_comes_from_subjects_even_when_model_miscounts(tmp_path, monkeypatch):
    path = tmp_path / 'candidate.png'
    path.write_bytes(b'image')
    contract = {'characters': {'Bird': {}, 'Hen': {}, 'Baby snakes': {'quantity': 'plural'}}}
    response = inventory(['Hen', 'Bird', 'Baby snakes', 'Baby snakes', 'Baby snakes'])
    response['count'] = 4
    call = Mock(return_value=json.dumps(response))
    monkeypatch.setitem(sys.modules, 'llama_inference', SimpleNamespace(chat_completion=call))
    review = quality.review_candidate(path, contract, seed=1, attempt=1)
    assert review['accepted'] and review['inventory']['count'] == 5
    assert 'count' not in call.call_args.kwargs['response_format']['schema']['properties']
    assert call.call_count == 1
    response['subjects'].append(response['subjects'][1])
    call.return_value = json.dumps(response)
    assert not quality.review_candidate(path, contract, seed=1, attempt=1)['accepted']


def test_invalid_inventory_retries_same_pixels_without_redrawing(tmp_path, monkeypatch):
    path = tmp_path / 'candidate.png'
    path.write_bytes(b'image')
    response = inventory(['father', 'son'])
    del response['count']
    call = Mock(side_effect=[json.dumps({'certain': True, 'subjects': [{}]}), json.dumps(response)])
    monkeypatch.setitem(sys.modules, 'llama_inference', SimpleNamespace(chat_completion=call))
    review = quality.review_candidate(path, CONTRACT, seed=23, attempt=2)
    assert review['accepted'] and review['seed'] == 23 and review['attempt'] == 2
    assert [c.kwargs['image_path'] for c in call.call_args_list] == [path, path]


@pytest.mark.parametrize('tags, accepted', [
    (['Mrs_White', 'Mr_White', 'Herbert'], True),
    (['Mrs. White', 'Mr. White', 'Herbert'], True),
    (['Mrs_White', 'Mr_White', 'Mr. White', 'Herbert'], False),
    (['Mrs_White', None, 'Herbert'], False),
    (['Mrs_White', 'White', 'Herbert'], False),
])
def test_cast_review_matches_unique_shot_names_without_changing_counts(tmp_path, monkeypatch, tags, accepted):
    contract = {'characters': {'Mrs_White': {'name': 'Mrs. White'},
                               'Mr. White': {'name': 'Mr. White', 'quantity': 1},
                               'Herbert': {'name': 'Herbert'}}}
    path = tmp_path / 'shot.png'
    path.write_bytes(b'candidate')
    call = Mock(return_value=json.dumps(inventory(tags)))
    monkeypatch.setitem(sys.modules, 'llama_inference', SimpleNamespace(chat_completion=call))
    review = quality.review_candidate(path, contract, seed=1, attempt=1)
    assert review['accepted'] is accepted
    assert len(review['inventory']['subjects']) == len(tags)
    if tags[1] == 'Mr_White':
        subject = review['inventory']['subjects'][1]
        assert subject['reported_character_tag'] == 'Mr_White'
        assert subject['character_tag'] == 'Mr. White'


def test_cast_review_keeps_ambiguous_display_name_unmapped(tmp_path, monkeypatch):
    contract = {'characters': {'first': {'name': 'John Smith'}, 'second': {'name': 'John Smith'}}}
    path = tmp_path / 'shot.png'
    path.write_bytes(b'candidate')
    call = Mock(return_value=json.dumps(inventory(['first', 'John_Smith'])))
    monkeypatch.setitem(sys.modules, 'llama_inference', SimpleNamespace(chat_completion=call))
    review = quality.review_candidate(path, contract, seed=1, attempt=1)
    assert not review['accepted']
    assert 'Unmapped figures: 1' in review['feedback']


def test_breakfast_props_cannot_block_extra_figure_repair(monkeypatch):
    image = BeautifulSoup('<image index="3" scene_characters="Mrs_White,Mr_White" '
        'extension_prompt="Two-shot of Mrs. White and Mr. White across a table with breakfast items."/>', 'xml').image
    catalog = {'Mrs_White': {'name': 'Mrs. White'}, 'Mr_White': {'name': 'Mr. White'}}
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters.characters', SimpleNamespace(
        get_book_catalog=lambda _: catalog, resolve_character_tag=lambda _, tag: tag))
    plan = {'visible_character_tags': list(catalog), 'supporting_subjects': [
        {'kind': 'object', 'name': 'breakfast items', 'description': 'On the table', 'quantity': 'plural'}]}
    call = Mock(return_value=json.dumps(plan))
    monkeypatch.setitem(sys.modules, 'llama_inference', SimpleNamespace(chat_completion=call))
    contract = quality.expected_cast(None, image)
    assert list(contract['characters']) == list(catalog)
    assert 'breakfast items' not in quality.cast_instruction(contract)
    extra = inventory(['Mrs_White', 'Mr_White', None])
    assert quality.plural_shortfalls(contract, extra) is None
    assert 'precise removal' in quality.repair_instruction(contract, extra)
    assert quality.plural_shortfalls(contract, inventory(list(catalog))) == []
    role = call.call_args.kwargs['response_format']['schema']['properties']['supporting_subjects']['items']
    assert 'kind' in role['required']
    plan['supporting_subjects'].append(
        {'kind': 'person', 'name': 'waiter', 'description': 'Serving tea', 'quantity': 1})
    image['extension_prompt'] = 'A waiter serves the couple breakfast.'
    call.return_value = json.dumps(plan)
    assert 'waiter' in quality.expected_cast(None, image)['characters']


def test_placeholder_edit_uses_shot_description_and_excludes_detached_paw(monkeypatch):
    image = BeautifulSoup('''<image index="1" scene_characters="Mr_White"
        extension_prompt="complete edit"
        description="A paw on the sideboard, with Mr. White seated behind it."/>''', 'xml').image
    catalog = {'Mr_White': {'name': 'Mr. White'}}
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters.characters', SimpleNamespace(
        get_book_catalog=lambda _: catalog, resolve_character_tag=lambda _, tag: tag))
    call = Mock(return_value=json.dumps({
        'visible_character_tags': ['Mr_White'],
        'supporting_subjects': [
            {'kind': 'animal', 'name': "monkey's paw", 'description': 'Detached paw', 'quantity': 1},
            {'kind': 'animal', 'name': 'cat', 'description': 'A cat', 'quantity': 1}],
    }))
    monkeypatch.setitem(sys.modules, 'llama_inference', SimpleNamespace(chat_completion=call))
    contract = quality.expected_cast(None, image)
    assert set(contract['characters']) == {'Mr_White', 'cat'}
    assert '"requested_edit": "A paw on the sideboard' in call.call_args.args[1]


def test_supporting_name_with_punctuation_is_the_selected_identity(monkeypatch):
    image = BeautifulSoup('<image index="14" scene_characters="Mr_White"/>', 'xml').image
    catalog = {'Mr_White': {'name': 'Mr_White', 'description': 'An older man'}}
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters.characters', SimpleNamespace(
        get_book_catalog=lambda _: catalog, resolve_character_tag=lambda _, tag: tag))
    plan = {'visible_character_tags': ['Mr_White'], 'supporting_subjects': [
        {'kind': 'person', 'name': 'Mr. White', 'description': 'The seated man', 'quantity': 1}]}
    monkeypatch.setitem(sys.modules, 'llama_inference', SimpleNamespace(
        chat_completion=Mock(return_value=json.dumps(plan))))
    assert list(quality.expected_cast(None, image)['characters']) == ['Mr_White']
