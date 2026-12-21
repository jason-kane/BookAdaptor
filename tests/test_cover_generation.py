"""Cover synthesis reads all story text and never publishes an unapproved render."""
from pathlib import Path
import json
from types import SimpleNamespace
from unittest.mock import Mock

from PIL import Image
import pytest

from artifact_editor.book import cover_generation as covers


@pytest.fixture
def book(tmp_path, monkeypatch):
    book = SimpleNamespace(author=SimpleNamespace(name='Writer', pretty_name='Writer'),
                           title='Book', bookdir=str(tmp_path), config={'pretty_title': 'The Book'})
    chapters = [SimpleNamespace(number=number, text=text)
                for number, text in [(1, 'First scene.'), (3, 'Last scene.')]]
    monkeypatch.setattr(covers.textoviva, 'chapters', lambda b: chapters)
    monkeypatch.setattr(covers.pages, 'load_sections', lambda chapter: [
        dict(section_type='book_page', ops=[{'insert': 'Template text'}]),
        dict(section_type='chapter_text', ops=[{'insert': chapter.text}])])
    return book


def test_whole_book_shortcut_reserves_response_and_uses_same_model(monkeypatch, book):
    import llama_inference
    measure = Mock(return_value={'prompt_tokens': 3000, 'context_size': 3000 + covers.OUTPUT_TOKENS})
    complete = Mock(return_value='{"description":"A lantern.","why":"A recurring motif."}')
    monkeypatch.setattr(llama_inference, 'prompt_token_info', measure)
    monkeypatch.setattr(llama_inference, 'chat_completion', complete)
    draft = covers.describe(book, Mock())
    assert draft['mode'] == 'whole' and draft['count'] == 2 and draft['chapters'] == []
    assert complete.call_count == measure.call_count == 1
    prompt = complete.call_args.args[1]
    assert prompt == measure.call_args.args[0]
    assert 'First scene.' in prompt and 'Last scene.' in prompt and 'Template text' not in prompt
    assert complete.call_args.kwargs['service'] == measure.call_args.kwargs['service'] == 'llama_context'
    measure.return_value['context_size'] -= 1
    assert not covers.fits(prompt)


def test_long_book_combines_every_chapter_and_rationale(monkeypatch, book):
    monkeypatch.setattr(covers, 'fits', lambda prompt: 'Based on the entire book' not in prompt)
    proposals = [dict(description='A key', why='First reason'), dict(description='A lock', why='Last reason')]
    final = dict(description='Key in a lock', why='Both reasons')
    generate = Mock(side_effect=[*proposals, final])
    monkeypatch.setattr(covers, 'complete', generate)
    result = covers.describe(book, Mock())
    assert result['description'] == final['description'] and result['why'] == final['why']
    assert [item['chapter'] for item in result['chapters']] == [1, 3]
    first, second, aggregate = [call.args[0] for call in generate.call_args_list]
    assert 'Last scene.' not in first and 'First scene.' not in second
    assert 'Based on these 2 book chapter descriptions' in aggregate
    assert all(value in aggregate for item in proposals for value in item.values())


def test_oversize_chapter_is_reduced_without_truncation(monkeypatch, book):
    def fits(prompt):
        return 'entire book' not in prompt and 'First scene.' not in prompt
    monkeypatch.setattr(covers, 'fits', fits)
    complete = Mock(return_value=dict(description='A', why='B'))
    monkeypatch.setattr(covers, 'complete', complete)
    result = covers.describe(book, Mock())
    assert len(result['chapters']) == 2
    assert complete.call_count == 5
    assert 'First' in complete.call_args_list[0].args[0]
    assert 'scene.' in complete.call_args_list[1].args[0]


def test_failed_analysis_keeps_previous_draft_and_cover(book, monkeypatch, tmp_path):
    previous = {'description': 'Existing'}
    (tmp_path / 'cover-draft.json').write_text(json.dumps(previous))
    (tmp_path / 'cover.png').write_bytes(b'old cover')
    monkeypatch.setattr(covers, 'fits', lambda prompt: True)
    monkeypatch.setattr(covers, 'complete', Mock(side_effect=ValueError('Bad proposal')))
    with pytest.raises(ValueError, match='Bad proposal'):
        covers.run(book, dict(operation='describe', job_id='new'), Mock())
    assert covers.draft(book) == previous
    assert (tmp_path / 'cover.png').read_bytes() == b'old cover'


def test_render_uses_edited_art_only_and_saves_source_candidate(book, monkeypatch, tmp_path):
    import sys
    graph = json.loads((Path(__file__).resolve().parents[1] /
                        'templates/api.t2i.krea2_character_reference.json').read_text())
    output = tmp_path / 'generated.png'
    Image.new('RGB', (30, 30)).save(output)
    run = Mock(return_value=[str(output)])
    monkeypatch.setitem(sys.modules, 'comfy', SimpleNamespace(run_workflow=run,
        load_workflow_template=lambda *args: SimpleNamespace(serialize=lambda: graph)))
    monkeypatch.setattr(covers, 'describe', Mock(return_value=dict(
        description='Original', why='The rationale', mode='whole', count=2, chapters=[])))
    covers.run(book, dict(operation='describe', job_id='a'), Mock())
    covers.run(book, dict(operation='render', description='Edited design', lettering=True, job_id='b'), Mock())
    prompt = run.call_args.kwargs['template_environment']['PROMPT']
    assert 'Edited design' in prompt and 'The rationale' not in prompt
    assert 'without lettering' in prompt and 'The Book' not in prompt and 'Writer' not in prompt
    assert graph['6']['inputs']['width'] == graph['6']['inputs']['height'] == 1024
    assert not any(node['class_type'] == 'LoadImage' for node in graph.values())
    draft = covers.draft(book)
    assert draft['description'] == 'Edited design' and draft['why'] == 'The rationale'
    assert (tmp_path / 'source' / draft['image']).read_bytes() == output.read_bytes()
    assert not (tmp_path / 'cover.png').exists()
    covers.describe.assert_called_once()


@pytest.mark.parametrize('title,author', [('Nuit d’été', 'L. West'), ('Nuit d’été', ''), ('', 'L. West')])
def test_lettering_edits_original_and_publishes_only_on_save(book, monkeypatch, tmp_path, title, author):
    import const
    import sys
    from artifact_editor.book import cover, cover_style

    monkeypatch.setattr(const, 'LIBRARY_DIR', str(tmp_path.parent))
    monkeypatch.setattr(const, 'COMFY_DIRS', {'artifactserver': {'INPUT_DIR': str(tmp_path / 'input')}})
    book.save_config = Mock()
    templates = Path(__file__).resolve().parents[1] / 'templates'
    def load(interface, mode, name):
        path = templates / f'{interface}.{mode}.{name}.json'
        return SimpleNamespace(serialize=lambda: json.loads(path.read_text()))
    output = tmp_path / 'generated.png'
    Image.new('RGB', (32, 48), 'red').save(output)
    run = Mock(return_value=[str(output)])
    monkeypatch.setitem(sys.modules, 'comfy', SimpleNamespace(run_workflow=run, load_workflow_template=load))
    saved = tmp_path / 'cover.png'
    Image.new('RGB', (32, 48), 'blue').save(saved)
    art = cover.lettering_input(book, None, '')
    original = saved.read_bytes()
    task = dict(operation='letter', job_id='new', artwork=art, cover_title=title, cover_author=author)
    covers.run(book, task, Mock())
    assert saved.read_bytes() == original
    draft = covers.draft(book)
    assert draft['artwork'] == art and draft['image'] != art
    assert draft['cover_title'] == title and draft['cover_author'] == author
    graph = run.call_args.args[0]
    env = run.call_args.kwargs['template_environment']
    assert ('"Nuit d’été"' in env['PROMPT']) == bool(title)
    assert ('"L. West"' in env['PROMPT']) == bool(author)
    assert '""' not in env['PROMPT']
    assert (tmp_path / 'input' / env['ARTWORK']).read_bytes() == original
    sampler = next(n['inputs'] for n in graph.values() if n['class_type'] == 'KSampler')
    encoder_id = sampler['positive'][0]
    assert sampler['latent_image'] == [encoder_id, 2]
    encoder = graph[encoder_id]
    assert encoder['class_type'] == 'TextEncodeQwenImage21'
    image = graph[encoder['inputs']['images.image_1'][0]]
    assert image['class_type'] == 'LoadImage' and image['inputs']['image'] == '{{ARTWORK}}'
    assert cover.lettering_input(book, None, draft['image']) == art
    cover.save(book, None, draft['image'], True)
    assert saved.read_bytes() == output.read_bytes()
    assert cover.lettering_input(book, None, '') == art
    from artifact_editor import config
    monkeypatch.setattr(config, 'get_config', lambda _: book.config)
    graph = load('api', 't2i', 'krea2_character_reference').serialize()
    cover_style.apply_cover_style(SimpleNamespace(bookdir=tmp_path.name), graph)
    staged = next(n['inputs']['image'] for n in graph.values() if n['class_type'] == 'LoadImage')
    assert (tmp_path / 'input' / staged).read_bytes() == original
    run.return_value = []
    with pytest.raises(ValueError, match='no cover image'):
        covers.run(book, task, Mock())
    assert covers.draft(book) == draft
    cover.save(book, None, art, True)
    assert cover.ARTWORK_KEY not in book.config


def test_vignette_queue_and_render_use_only_selected_story_and_plain_style(book, monkeypatch, tmp_path):
    import sys
    import const
    import fakeredis
    import task_queue
    import worker_startup
    from artifact_editor.library import storage
    from artifact_editor.book import cover, cover_style

    monkeypatch.setattr(storage, 'assert_active', Mock())
    from contextlib import nullcontext
    monkeypatch.setattr(storage, 'book_lock', lambda *args: nullcontext())
    monkeypatch.setattr(worker_startup, 'ensure_worker_services', Mock())
    for number in (1, 3):
        (tmp_path / 'chapter' / f'{number:04d}').mkdir(parents=True)
    client = fakeredis.FakeRedis(decode_responses=True)
    options = dict(operation='vignettes', chapter='3')
    with pytest.raises(ValueError, match='Vignette Chapters'):
        covers.enqueue(client, book, options)
    book.config.update(vignette_chapters=True, krea2_cover_style=False)
    with pytest.raises(ValueError, match='Save a book cover'):
        covers.enqueue(client, book, options)
    Image.new('RGB', (240, 240), 'blue').save(tmp_path / 'cover.png')
    book.config[cover.ARTWORK_KEY] = 'cover-' + 'b' * 32 + '.png'
    art = cover.saved_artwork(tmp_path, book.config)
    art.parent.mkdir(parents=True)
    Image.new('RGB', (240, 240), 'red').save(art)
    with pytest.raises(ValueError, match='Choose a chapter'):
        covers.enqueue(client, book, dict(options, chapter='2'))
    job = covers.enqueue(client, book, options)
    assert job['state'] == 'queued' and job['operation'] == 'vignettes'
    assert covers.enqueue(client, book, options) == job
    assert client.llen(task_queue.RENDER_QUEUE) == 1
    task = json.loads(client.rpop(task_queue.RENDER_QUEUE))
    assert task['chapters'] == [3] and task['chapter_number'] == 3
    assert task['action'] == 'book_cover' and task['job_id'] == job['job_id']
    chapter = covers.textoviva.chapters(book)[1]
    chapter.chapter_title = 'The Red Fox'
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.chapter', SimpleNamespace(Chapter=Mock(return_value=chapter)))
    monkeypatch.setattr(const, 'COMFY_DIRS', {'artifactserver': {'INPUT_DIR': str(tmp_path / 'input')}})
    monkeypatch.setattr(covers, 'fits', lambda _: True)
    analyze = Mock(return_value={'description': 'A fox at dusk.', 'why': 'Explanation'})
    monkeypatch.setattr(covers, 'complete', analyze)
    graph = json.loads((Path(__file__).resolve().parents[1] /
                        'templates/api.t2i.krea2_character_reference.json').read_text())
    run = Mock(return_value=[str(art)])
    monkeypatch.setitem(sys.modules, 'comfy', SimpleNamespace(run_workflow=run,
        load_workflow_template=lambda *args: SimpleNamespace(serialize=lambda: graph)))
    covers.run(book, task, Mock())
    review = analyze.call_args.args[0]
    assert 'The Red Fox' in review and 'Last scene.' in review and 'First scene.' not in review
    prompt = run.call_args.kwargs['template_environment']['PROMPT']
    assert 'Picture 1' in prompt and 'A fox at dusk.' in prompt and 'Explanation' not in prompt
    assert graph['4']['class_type'] == cover_style.ENCODER
    image = graph[graph['4']['inputs']['image1'][0]]['inputs']['image']
    assert (tmp_path / 'input' / image).read_bytes() == art.read_bytes()
    assert (tmp_path / 'chapter/0003/vignette.png').is_file()
    assert covers._vignette_targets(book, [1, 3], 'missing') == [1]
    assert not (tmp_path / 'chapter/0001/vignette.png').exists()
    assert not covers.draft(book)
