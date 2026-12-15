"""Character adapters must stay book/character scoped through rendering and training."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace

from bs4 import BeautifulSoup
import pytest

from artifact_editor import loras as adapters
from artifact_editor.characters import loras
from artifact_editor.book import lora_training as training, lora_wizard as wizard

ROOT = Path(__file__).resolve().parents[1]


def catalog_fixture(monkeypatch):
    from artifact_editor.characters import characters
    records = {'Alice': {'name': 'Alice', 'krea2_lora': 'alice.safetensors'},
               'Bob': {'name': 'Bob', 'krea2_lora': 'bob.safetensors'}}
    monkeypatch.setattr(characters, 'get_book_catalog', lambda chapter: records)
    monkeypatch.setattr(characters, 'resolve_character_tag', lambda records, name: 'Alice' if name == 'Ally' else name if name in records else None)
    items = [{'filename': name.lower() + '.safetensors', 'name': name, 'weight': .8,
              'model': 'krea2', 'character_tag': name, 'bookdir': 'Writer/Book',
              'training_draft': name, 'trigger_words': ['identity_' + name]} for name in records]
    monkeypatch.setattr(adapters, 'catalog', lambda model='z-image-turbo': items if model == 'krea2' else [])
    return records, items


def test_selection_uses_cast_and_bracket_names_without_duplicate_or_unrelated_adapters(monkeypatch):
    catalog_fixture(monkeypatch)
    chapter = SimpleNamespace(bookdir='Writer/Book')
    image = BeautifulSoup('<image scene_characters="Ally" prompt="[Alice] by a door"/>', 'xml').image
    assert [item['character_tag'] for item in loras.selection(chapter, image)] == ['Alice']
    image['scene_characters'] = 'Bob,Ally'
    assert [item['character_tag'] for item in loras.selection(chapter, image)] == ['Bob', 'Alice']
    image.attrs = {'prompt': 'An empty landscape'}
    assert loras.selection(chapter, image) == []


def test_assigned_cast_overrides_stray_prompt_references(monkeypatch):
    catalog_fixture(monkeypatch)
    chapter = SimpleNamespace(bookdir='Writer/Book')
    image = BeautifulSoup('<image scene_characters="Alice" prompt="[Bob]"/>', 'xml').image
    assert [item['character_tag'] for item in loras.selection(chapter, image)] == ['Alice']
    assert [item['character_tag'] for item in loras.template_references(chapter, image)] == ['Alice']
    image['scene_characters'] = ''
    assert loras.selection(chapter, image) == []
    assert loras.template_references(chapter, image) == []


def test_foreign_or_missing_adapter_fails_instead_of_silently_changing_identity(monkeypatch):
    records, items = catalog_fixture(monkeypatch)
    image = BeautifulSoup('<image scene_characters="Alice"/>', 'xml').image
    chapter = SimpleNamespace(bookdir='Other/Book')
    with pytest.raises(ValueError, match='another character'):
        loras.selection(chapter, image)
    chapter.bookdir = 'Writer/Book'
    records['Alice']['krea2_lora'] = 'deleted.safetensors'
    with pytest.raises(ValueError, match='missing'):
        loras.selection(chapter, image)


def test_template_references_are_structured_and_resolve_aliases(monkeypatch):
    catalog_fixture(monkeypatch)
    image = BeautifulSoup('<image scene_characters="Bob,Ally,Alice"/>', 'xml').image
    references = loras.template_references(SimpleNamespace(bookdir='Writer/Book'), image)
    assert [item['character_tag'] for item in references] == ['Bob', 'Alice']
    assert references[0]['lora'] == 'bob.safetensors'
    assert references[0]['trigger_words'] == ['identity_Bob']
    assert json.loads(json.dumps(references)) == references


def test_references_describe_unadapted_characters_and_keep_adapted_identity_minimal(monkeypatch):
    records, _ = catalog_fixture(monkeypatch)
    records['Alice']['description'] = 'Long silver hair and a green coat.'
    records['Bob'].pop('krea2_lora')
    records['Bob']['description'] = 'A short man with curly hair.'
    image = BeautifulSoup('<image scene_characters="Ally,Bob" prompt="[Bob] meets [Alice]"/>', 'xml').image
    references = loras.template_references(SimpleNamespace(bookdir='Writer/Book'), image)
    assert len(references) == 2
    alice, bob = references
    assert alice['description'] == ''
    assert alice['trigger_words'] == ['identity_Alice']
    assert bob['description'] == records['Bob']['description']
    assert bob['lora'] is None and bob['trigger_words'] == []


def test_reference_template_connects_character_data_to_prompt_and_loads_adapters(monkeypatch):
    catalog_fixture(monkeypatch)
    workflow = json.loads((ROOT / 'templates/ui.t2i.krea2-references_Krea 2 Character References.json').read_text())
    assert workflow['extra']['bookadaptor']['character_references'] is True
    nodes = {n['id']: n for n in workflow['nodes']}
    references = next(n for n in nodes.values() if n.get('title') == 'CHARACTER_REFERENCES')
    framing = next(n for n in nodes.values() if n.get('type') == 'StringConcatenate')
    assert 'headroom' in framing['widgets_values_named']['string_a']
    # Framing reaches the image encoder after rewriting and styling, so the
    # language model cannot silently drop the composition requirement.
    framing_input = next(l for l in workflow['links'] if l[3:5] == [framing['id'], 1])
    assert nodes[framing_input[1]]['type'] == 'CustomStyler'
    framing_output = next(l for l in workflow['links'] if l[1] == framing['id'])
    assert nodes[framing_output[3]]['title'] == 'Krea 2 Turbo Image'
    link = next(l for l in workflow['links'] if l[1] == references['id'])
    assert nodes[link[3]]['type'] == 'BetterString'
    image = BeautifulSoup('<image scene_characters="Alice,Bob"/>', 'xml').image
    loras.apply_character_loras(SimpleNamespace(bookdir='Writer/Book'), image, workflow)
    assert len([n for n in workflow['definitions']['subgraphs'][0]['nodes']
                if n['type'] == 'LoraLoaderModelOnly']) == 2
    loaders = [n for n in workflow['definitions']['subgraphs'][0]['nodes']
               if n['type'] == 'LoraLoaderModelOnly']
    assert [n['widgets_values_named']['strength_model'] for n in loaders] == [.48, .48]
    assert [item['weight'] for item in json.loads(image['character_loras'])] == [.48, .48]
    for graph in [workflow, *workflow['definitions']['subgraphs']]:
        graph_nodes = {n['id']: n for n in graph['nodes']}
        for raw in graph['links']:
            identity, source, output, target, port = ((raw[k] for k in
                ('id', 'origin_id', 'origin_slot', 'target_id', 'target_slot'))
                if isinstance(raw, dict) else raw[:5])
            if source >= 0:
                assert identity in graph_nodes[source]['outputs'][output]['links']
            if target >= 0:
                assert graph_nodes[target]['inputs'][port]['link'] == identity


def test_real_krea_graph_inserts_model_stack_and_triggers_after_rewriter(monkeypatch):
    catalog_fixture(monkeypatch)
    workflow = json.loads((ROOT / 'templates/ui.t2i.krea2-paragraph_Krea 2 Paragraph Image.json').read_text())
    image = BeautifulSoup('<image scene_characters="Alice,Bob"/>', 'xml').image
    loras.apply_character_loras(SimpleNamespace(bookdir='Writer/Book'), image, workflow)
    graph = workflow['definitions']['subgraphs'][0]
    loaders = [node for node in graph['nodes'] if node['type'] == 'LoraLoaderModelOnly']
    assert [node['widgets_values'] for node in loaders] == [['alice.safetensors', .8], ['bob.safetensors', .8]]
    encoder = next(node for node in graph['nodes'] if node['type'] == 'CLIPTextEncode')
    concat = next(node for node in graph['nodes'] if node['type'] == 'StringConcatenate')
    assert 'Alice is identity_Alice.' in concat['widgets_values'][0]
    assert 'Bob is identity_Bob.' in concat['widgets_values'][0]
    assert next(port for port in encoder['inputs'] if port['name'] == 'text')['link'] == concat['outputs'][0]['links'][0]
    for link in graph['links']:
        if link['target_id'] >= 0:
            target = next(node for node in graph['nodes'] if node['id'] == link['target_id'])
            assert target['inputs'][link['target_slot']]['link'] == link['id']
    assert [item['character_tag'] for item in json.loads(image['character_loras'])] == ['Alice', 'Bob']


def test_krea_raw_training_config_has_no_zimage_assistant(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path)))
    draft = {'id': 'c4860910-8754-4f22-bda5-b283b0b560e5', 'images': [{}] * 30,
             'trigger': 'identity_alice', 'concept': 'Alice', 'model': 'krea2', 'character_tag': 'Alice'}
    process = training.training_config(SimpleNamespace(bookdir='Writer/Book'), draft)['config']['process'][0]
    assert process['model']['arch'] == 'krea2'
    assert process['model']['name_or_path'] == 'krea/Krea-2-Raw'
    assert 'assistant_lora_path' not in process['model']
    assert process['train']['lr'] == .0001
    assert process['train']['timestep_type'] == 'linear'


def test_character_registration_does_not_set_book_or_style_defaults(tmp_path, monkeypatch):
    from artifact_editor.characters import characters, reference_sheets
    sheets = []
    monkeypatch.setattr(reference_sheets, 'queue_sheet', lambda book, draft: sheets.append((draft['character_tag'], draft['filename'])))
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path), LORA_DIR=str(tmp_path / 'loras')))
    monkeypatch.setattr(adapters, 'catalog', lambda model='z-image-turbo': [])
    saved = []
    monkeypatch.setattr(characters, 'get_book_character', lambda book, tag: {'name': tag})
    monkeypatch.setattr(training, 'attach_character_lora', lambda bookdir, tag, filename: saved.append((tag, {'attributes': {'krea2_lora': filename}})))
    book = SimpleNamespace(bookdir='Writer/Book')
    draft = wizard.create(book, {'name': 'Alice', 'concept': 'Alice', 'trigger': 'identity_alice', 'character_tag': 'Alice'})
    folder = wizard.directory(book, draft['id'])
    job = training.training_config(book, draft)['config']['name']
    output = folder / 'output' / job
    output.mkdir(parents=True)
    (output / (job + '.safetensors')).write_bytes(b'adapter')
    training.register(book, draft)
    assert saved == [('Alice', {'attributes': {'krea2_lora': job + '.safetensors'}})]
    info = json.loads((tmp_path / 'loras' / (job + '.safetensors.json')).read_text())
    assert info['model'] == 'krea2' and info['character_tag'] == 'Alice'
    assert sheets == [('Alice', job + '.safetensors')]
    assert not (tmp_path / 'Writer/Book/.lora-defaults.lock').exists()


def test_api_reference_workflow_loads_the_same_character_adapter(monkeypatch):
    catalog_fixture(monkeypatch)
    workflow = json.loads((ROOT / 'templates/api.t2i.krea2_character_reference.json').read_text())
    loras.apply_reference_lora(SimpleNamespace(bookdir='Writer/Book'), 'Alice', workflow)
    loader = next((key, node) for key, node in workflow.items() if node.get('class_type') == 'LoraLoaderModelOnly')
    sampler = next(node for node in workflow.values() if node.get('class_type') == 'KSampler')
    assert sampler['inputs']['model'] == [loader[0], 0]
    encoder = next(node for node in workflow.values() if node.get('class_type') == 'CLIPTextEncode')
    assert encoder['inputs']['text'].startswith('Alice is identity_Alice.')
    assert '{{PROMPT}}' in encoder['inputs']['text']


def test_training_views_preserve_reference_and_completed_candidates_on_failure(tmp_path, monkeypatch):
    from artifact_editor.characters import characters, references
    from artifact_editor import reference_images
    catalog_fixture(monkeypatch)
    monkeypatch.setattr(characters, 'get_book_character', lambda chapter, tag: {'name': tag})
    reference = tmp_path / 'approved.png'
    reference.write_bytes(b'approved identity')
    monkeypatch.setattr(references, 'reference_image_file', lambda directory, tag: reference)
    input_dir, output_dir = tmp_path / 'input', tmp_path / 'output'
    output_dir.mkdir()
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path),
                        COMFY_DIRS={'artifactserver': {'INPUT_DIR': str(input_dir), 'OUTPUT_DIR': str(output_dir)}}))
    template = json.loads((ROOT / 'templates/api.t2i.krea2_character_reference.json').read_text())
    monkeypatch.setattr(reference_images, 'reference_workflow', lambda kind, description: (
        json.loads(json.dumps(template)), {'PROMPT': description, 'FILENAME_PREFIX': 'views/view'}))
    captured = []
    def render(workflow, template_environment):
        captured.append(workflow)
        encoder = next(node for node in workflow.values() if node.get('class_type') == 'TextEncodeQwenImageEditPlus')
        assert 'vae' not in encoder['inputs']
        assert 'Alice is identity_Alice.' in encoder['inputs']['prompt']
        assert 'Picture 1' in template_environment['PROMPT']
        assert list(input_dir.glob('*.png'))[0].read_bytes() == b'approved identity'
        if len(captured) == 2:
            raise RuntimeError('GPU stopped')
        (output_dir / 'views').mkdir(exist_ok=True)
        (output_dir / 'views/view_0001.png').write_bytes(b'candidate')
    monkeypatch.setitem(sys.modules, 'comfy', SimpleNamespace(run_workflow=render))
    chapter = SimpleNamespace(bookdir='Writer/Book', chapterdir='Writer/Book/chapter/0001')
    with pytest.raises(RuntimeError, match='GPU stopped'):
        loras.generate_training_views(chapter, 'Alice', 'A traveler', 3, lambda *args: None)
    assert reference.read_bytes() == b'approved identity'
    assert len(loras.candidates(chapter, 'Alice')) == 1
    assert list(input_dir.glob('*.png')) == []


def test_character_candidates_and_wizard_exclude_other_characters_and_book_sources(monkeypatch):
    from artifact_editor.images import source
    chapter = SimpleNamespace(bookdir='Writer/Book')
    alice = loras.candidate_prefix('Alice') + 'a.png'
    bob = loras.candidate_prefix('Bob') + 'b.png'
    monkeypatch.setattr(source, 'source_images', lambda book: [alice, bob, 'illustration.png'])
    assert loras.candidates(chapter, 'Alice') == [alice]
    assert wizard.available_sources(chapter, {'character_tag': 'Alice'}) == [alice]
    assert wizard.available_sources(chapter, {}) == [alice, bob, 'illustration.png']
    from werkzeug.datastructures import MultiDict
    with pytest.raises(ValueError, match='Invalid source image selection'):
        wizard.save_source_selection(chapter, {'character_tag': 'Alice'}, MultiDict([('source_images', bob)]))


@pytest.mark.parametrize('action', ['view', 'choose', 'train'])
def test_character_page_filters_display_and_rejects_foreign_image_posts(tmp_path, monkeypatch, action):
    import ast
    from flask import Flask, request
    from artifact_editor.images import source
    from unittest.mock import Mock
    alice = loras.candidate_prefix('Alice') + 'a.png'
    foreign = [loras.candidate_prefix('Bob') + f'{index}.png' for index in range(30)]
    monkeypatch.setattr(source, 'source_images', lambda book: [alice, *foreign, 'illustration.png'])
    monkeypatch.setattr(source, 'source_image_path', Mock(side_effect=AssertionError('Foreign images must not be opened')))
    monkeypatch.setattr(adapters, 'catalog', lambda model='z-image-turbo': [])
    path = ROOT / 'src/artifact_editor/characters/views.py'
    node = next(n for n in ast.parse(path.read_text()).body if isinstance(n, ast.FunctionDef) and n.name == 'character_lora')
    node.decorator_list = []
    chapter = SimpleNamespace(bookdir='Writer/Book', author=SimpleNamespace(name='Writer'), title='Book')
    namespace = dict(__package__='artifact_editor.characters', request=request, json=json,
                     characters=SimpleNamespace(get_book_character=lambda chapter, tag: {'name': tag}),
                     g=SimpleNamespace(chapter=chapter), const=SimpleNamespace(LIBRARY_DIR=str(tmp_path)),
                     render_template=lambda template, **context: context)
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), 'exec'), namespace)
    app = Flask(__name__)
    data = {'action': action, 'reference': foreign[0], 'source_images': foreign}
    with app.test_request_context('/', method='GET' if action == 'view' else 'POST', data=data):
        result = namespace['character_lora']('Alice')
    assert result['images'] == [alice]
    if action != 'view':
        assert result['error']


def test_training_prompt_set_varies_context_without_repeating_or_drifting_identity():
    prompts = [loras.training_view_prompt('A traveler', index) for index in range(50)]
    assert len(set(prompts)) == 50
    assert all('entire head in frame' in prompt for prompt in prompts)
    first_batch = prompts[:30]
    assert sum('a face close-up' in prompt for prompt in first_batch) == 10
    assert sum('a waist-up' in prompt or 'a half-body' in prompt for prompt in first_batch) == 10
    assert sum('a full-body' in prompt for prompt in first_batch) == 10
    for phrase in ('neutral expression', 'natural smile', 'surprised expression',
                   'overcast daylight', 'indoor window light', 'directional light',
                   'studio backdrop', 'quiet garden', 'open courtyard', 'spare interior',
                   'reference outfit', 'alternate everyday outfit', 'different practical outer layer'):
        assert any(phrase in prompt for prompt in first_batch)
    for prompt in prompts:
        assert prompt.startswith('Depict exactly one individual, appearing exactly once in one continuous scene.')
        assert 'same target individual from Picture 1' in prompt
        assert 'The target is described as: A traveler.' in prompt
        assert 'Preserve facial structure, age, body proportions' in prompt
        assert 'permanent or essential' in prompt
        assert 'do not add clothing to an unclothed animal or creature' in prompt
        assert 'one camera and one uninterrupted frame' in prompt
        assert 'Show only this one depiction of the target' in prompt
        assert 'mirror or window reflections of the target' in prompt
        assert 'Do not reproduce the reference image inside the scene' in prompt


@pytest.mark.parametrize('owned', [True, False])
def test_delete_training_candidate_is_character_scoped(tmp_path, monkeypatch, owned):
    from artifact_editor.characters import lora_dataset
    monkeypatch.setattr(lora_dataset, 'notify', lambda *args: None)
    import ast
    from flask import Flask, request
    from artifact_editor.images import source
    alice = loras.candidate_prefix('Alice') + 'a.png'
    bob = loras.candidate_prefix('Bob') + 'b.png'
    selected = alice if owned else bob
    image = tmp_path / 'candidate.png'
    image.write_bytes(b'completed image')
    approved_reference = tmp_path / 'approved.png'
    approved_reference.write_bytes(b'approved identity')
    monkeypatch.setattr(source, 'source_images', lambda book: [alice, bob])
    opened = []
    def image_path(chapter, filename):
        opened.append(filename)
        return image
    monkeypatch.setattr(source, 'source_image_path', image_path)
    path = ROOT / 'src/artifact_editor/characters/views.py'
    node = next(n for n in ast.parse(path.read_text()).body
                if isinstance(n, ast.FunctionDef) and n.name == 'delete_character_lora_image')
    node.decorator_list = []
    namespace = dict(__package__='artifact_editor.characters', request=request, json=json,
                     characters=SimpleNamespace(get_book_character=lambda chapter, tag: {'name': tag}),
                     g=SimpleNamespace(chapter=SimpleNamespace(bookdir='Writer/Book')))
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), 'exec'), namespace)
    with Flask(__name__).test_request_context('/', method='DELETE'):
        result = namespace['delete_character_lora_image']('Alice', selected)
    assert approved_reference.read_bytes() == b'approved identity'
    if owned:
        assert result['deleted'] == alice
        assert result['generation']['state'] == 'idle'
        assert opened == [alice]
        assert not image.exists()
    else:
        assert result[1] == 404
        assert opened == []
        assert image.exists()


def test_training_reference_description_cannot_add_extra_framing_or_paragraphs():
    prompt = loras.training_view_prompt('A traveler.\n\nReference design: A full-body reference.', 0)
    assert '\n' not in prompt
    assert 'the single camera view specified next controls this image' in prompt
    assert 'one camera and one uninterrupted frame showing a face close-up' in prompt
    assert 'character sheets, turnarounds, split screens' in prompt
