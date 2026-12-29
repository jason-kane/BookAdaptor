from types import SimpleNamespace
from unittest.mock import Mock

from PIL import Image
import pytest

from artifact_editor.chapter import cast


def test_cast_uses_only_visible_chapter_characters(monkeypatch):
    from artifact_editor.characters import appearance_counts, characters, narrator

    records = {tag: dict(tag=tag) for tag in ('Alice', 'Hidden', 'Voice', 'Narrator', 'Other')}
    records['Hidden']['is_visible'] = False
    monkeypatch.setattr(characters, 'get_book_catalog', lambda chapter: records)
    monkeypatch.setattr(narrator, 'narrator_is_character', lambda chapter: False)
    monkeypatch.setattr(appearance_counts, 'appearance_counts', lambda chapter: {
        'Alice': {'visual': 2}, 'Voice': {'audio': 1}, 'Hidden': {'visual': 1}, 'Narrator': {'visual': 1}})
    assert cast.targets(object()) == [('Alice', 'Alice')]


def test_cast_fills_missing_captions_and_submits_configured_dataset(monkeypatch, tmp_path):
    import const
    from artifact_editor.characters import characters, character_training, lora_dataset, loras, references
    from artifact_editor.book import lora_wizard

    monkeypatch.setattr(const, 'LIBRARY_DIR', str(tmp_path))
    chapter = SimpleNamespace(bookdir='Writer/Book')
    folder = tmp_path / chapter.bookdir / 'source' / loras.candidate_prefix('Alice')
    folder.mkdir(parents=True)
    for i in range(5):
        Image.new('RGB', (8, 8)).save(folder / f'{i}.png')
    record = dict(tag='Alice', name='Alice', description='Brown hair', krea2_lora_size=5)
    images = lora_dataset.images(chapter, 'Alice', record)
    saved = record['krea2_lora_captions'] = {images[0]: 'Existing caption'}
    monkeypatch.setattr(characters, 'get_book_character', lambda *args: record)
    monkeypatch.setattr(characters, 'get_book_catalog', lambda *args: {'Alice': record})
    monkeypatch.setattr(references, 'ensure_character_reference', Mock())
    monkeypatch.setattr(lora_dataset, 'ensure', Mock(return_value={'state': 'complete'}))
    monkeypatch.setattr(lora_dataset, 'notify', Mock())
    monkeypatch.setattr(character_training, 'generate_caption',
                        lambda c, t, r, filename: saved.update({filename: 'New caption'}))
    monkeypatch.setattr(character_training, 'submit_training', lora_wizard.load)
    draft = cast._train(chapter, 'Alice', Mock())
    assert draft['step'] == 4 and draft['caption_state'] == 'complete'
    assert [image['caption'] for image in draft['images']] == [
        draft['trigger'] + ', ' + caption for caption in ['Existing caption'] + ['New caption'] * 4]


def test_cast_resumes_completed_sheet_without_gpu_jobs(monkeypatch, tmp_path):
    import const
    from artifact_editor.characters import characters, reference_sheets
    from artifact_editor.book import lora_wizard

    monkeypatch.setattr(const, 'LIBRARY_DIR', str(tmp_path))
    monkeypatch.setattr(const, 'LORA_DIR', str(tmp_path))
    chapter = SimpleNamespace(bookdir='Writer/Book')
    record = dict(krea2_lora='a.safetensors', minimax_reference_sheet='sheet.png',
                  minimax_reference_sheet_lora='a.safetensors')
    monkeypatch.setattr(characters, 'get_book_character', lambda *args: record)
    draft = lora_wizard.create(chapter, dict(character_tag='Alice', name='Alice', concept='Alice', trigger='abc'))
    draft.update(status='complete', filename='a.safetensors', minimax_sheet_state='complete',
                 minimax_sheet_path='sheet.png', minimax_sheet_source=reference_sheets.SHEET_SOURCE)
    lora_wizard.save(chapter, draft)
    (tmp_path / 'a.safetensors').write_bytes(b'adapter')
    (tmp_path / chapter.bookdir / 'sheet.png').touch()
    monkeypatch.setattr(cast, '_train', Mock(side_effect=AssertionError))
    monkeypatch.setattr(cast, '_wait', Mock(side_effect=AssertionError))
    cast._prepare(chapter, 'Alice', Mock())


def test_worker_failure_stops_cast_and_names_character(monkeypatch):
    from artifact_editor import cache
    from unittest.mock import MagicMock
    monkeypatch.setattr(cache, 'r', MagicMock())
    monkeypatch.setattr(cast, 'targets', lambda chapter: [('Alice', 'Alice'), ('Bob', 'Bob')])
    def prepare(chapter, tag, report):
        cast._wait(lambda: dict(state='failed', message='Training failed'), report)
    operation = Mock(side_effect=prepare)
    monkeypatch.setattr(cast, '_prepare', operation)
    with pytest.raises(RuntimeError, match='Alice.*Training failed'):
        cast.prepare(object(), Mock())
    assert operation.call_count == 1


def test_empty_cast_checkpoint_retries_only_character_work_once(monkeypatch):
    from bs4 import BeautifulSoup
    from artifact_editor.characters import characters
    from artifact_editor.chapter.one_shot import retry_empty_cast

    xml = BeautifulSoup('<chapter><phrase speaker_source="llm_unresolved"/></chapter>', 'xml')
    chapter = SimpleNamespace(get_xml=lambda: xml)
    monkeypatch.setattr(characters, 'get_book_catalog', lambda c: {'Narrator': {}})
    state = dict(phase='chapter_missing_audio', completed=['import', 'typeset', 'chapter_missing_characters',
                 'chapter_assign_characters', 'chapter_character_appearances'])
    retry_empty_cast(chapter, state)
    assert state['completed'] == ['import', 'typeset']
    state['completed'].append('chapter_missing_characters')
    retry_empty_cast(chapter, state)
    assert 'chapter_missing_characters' in state['completed']


@pytest.mark.parametrize('empty_first', [True, False])
def test_empty_extraction_pass_requires_confirmation_and_evidence(monkeypatch, empty_first):
    from bs4 import BeautifulSoup
    from artifact_editor.characters import characters

    xml = BeautifulSoup('<chapter><paragraph><phrase>Alice waved.</phrase></paragraph></chapter>', 'xml')
    chapter = SimpleNamespace(get_xml=lambda: xml)
    candidates = [dict(name=name, description='', evidence=evidence) for name, evidence in
                  [('Alice', 'Alice waved.'), ('Bob', 'Bob spoke.'), ('Ghost', 'Alice waved.')]]
    scans = [[], candidates] if empty_first else [candidates, []]
    monkeypatch.setattr(characters.llm, 'json_prompt', Mock(side_effect=[*scans, candidates[:2]]))
    monkeypatch.setattr(characters, 'get_book_catalog', lambda c: {})
    monkeypatch.setattr(characters, 'get_book_character', lambda c, tag: {'tag': tag})
    create = Mock()
    monkeypatch.setattr(characters, 'create_book_character', create)
    assert characters.extract_characters(chapter) == 1
    assert create.call_args.args[1] == 'Alice'
