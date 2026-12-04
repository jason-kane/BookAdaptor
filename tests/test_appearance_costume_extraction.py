"""A costume spread over phrases survives batching and review without losing provenance."""
import ast
from copy import deepcopy
import json
from pathlib import Path
import textwrap
from types import SimpleNamespace
from unittest.mock import Mock
from xml.sax.saxutils import escape

from bs4 import BeautifulSoup
import pytest

ROOT = Path(__file__).parents[1]
PHRASES = json.loads((ROOT / 'tests/fixtures/jack_costume_phrases.json').read_text())
BASELINE = 'Jack Pumpkinhead has a pumpkin head, a bark-cylinder body, and wooden limbs with peg joints.'
COSTUME = BASELINE + ' He wears purple trousers, a red shirt, a pink vest dotted with white spots, knit stockings, and worn shoes.'
EVIDENCE = next(p['text'] for p in PHRASES if p['phrase'] == 130)


def extract(proposal, review, batch_size=15):
    path = ROOT / 'src/artifact_editor/characters/characters.py'
    funcs = [node for node in ast.parse(path.read_text()).body if isinstance(node, ast.FunctionDef)
             and node.name in {'_extract_chapter_description_timeline', 'character_description_at', '_appearance_description'}]
    catalog = {'Jack': dict(tag='Jack', name='Jack Pumpkinhead', alias=['Jack', 'Pumpkinhead'],
                           description=BASELINE, description_timeline=[])}
    model = Mock(side_effect=[proposal, review, [], []])
    saved = []
    namespace = dict(json=json, textwrap=textwrap,
                     get_book_character=lambda _chapter, tag: catalog.get(tag),
                     update_book_character=lambda _chapter, tag, changes: (
                         catalog[tag].update(changes.get('attributes', {})),
                         catalog[tag].update({'attributes': changes.get('attributes', {})}),
                         saved.append(deepcopy(catalog))),
                     _appearance_json_prompt=model)
    exec(compile(ast.Module(body=funcs, type_ignores=[]), str(path), 'exec'), namespace)
    xml = '<chapter>' + ''.join(f'<phrase index="{p["phrase"]}">{escape(p["text"])}</phrase>' for p in PHRASES) + '</chapter>'
    chapter = SimpleNamespace(number=1, get_xml=lambda: BeautifulSoup(xml, 'xml'))
    result = namespace['_extract_chapter_description_timeline'](chapter, catalog['Jack'], batch_size)
    return result, model, saved


def test_later_naming_context_and_cross_phrase_costume_survive_review():
    proposal = [dict(phrase=130, description=COSTUME, evidence=EVIDENCE)]
    result, model, saved = extract(proposal, [dict(phrase=130, description=COSTUME)])
    assert result == [dict(chapter=1, **proposal[0])]
    assert saved[0]['Jack']['description_timeline'] == result
    assert saved[0]['Jack']['description_timeline_scanned'] == [1]
    # Naming follows the 15-phrase batch; both model passes must see that context.
    for call in model.call_args_list[:2]:
        assert '“I will name the fellow ‘Jack Pumpkinhead!’”' in call.args[0]
        assert 'purple trousers' in call.args[0]
        assert 'pink vest' in call.args[0]
    assert COSTUME in model.call_args_list[2].args[0]  # State carries into the next batch.


def test_review_typography_cannot_change_the_source_quote():
    result, _, _ = extract([dict(phrase=130, description=COSTUME, evidence=EVIDENCE)],
                           [dict(phrase=130, description=COSTUME, evidence=EVIDENCE.replace('’', "'"))])
    assert result[0]['evidence'] == EVIDENCE
    assert 'man’s apparel' in result[0]['evidence']


@pytest.mark.parametrize('invalid', [EVIDENCE.replace('’', "'"), 'Jack put on a blue coat.', ''])
def test_invalid_extractor_evidence_remains_rejected(invalid):
    result, _, _ = extract([dict(phrase=130, description=COSTUME, evidence=invalid)],
                           [dict(phrase=130, description=COSTUME)])
    assert result == []


def test_context_events_and_unproposed_changes_cannot_be_saved():
    quote = PHRASES[-1]['text']
    result, _, _ = extract([dict(phrase=137, description='Named Jack.', evidence=quote)],
                           [dict(phrase=137, description='Named Jack.'), dict(phrase=130, description=COSTUME)])
    assert result == []


def test_default_uses_whole_chapter_when_review_fits(monkeypatch):
    import llama_inference

    measure = Mock(return_value={"prompt_tokens": 1800, "context_size": 32000})
    monkeypatch.setattr(llama_inference, "prompt_token_info", measure)
    _, model, _ = extract([], [], batch_size=None)

    measure.assert_called_once()
    assert model.call_count == 2
    for call in model.call_args_list:
        assert PHRASES[0]['text'] in call.args[0]
        assert PHRASES[-1]['text'] in call.args[0]


def test_default_splits_when_output_reserve_would_overflow(monkeypatch):
    import llama_inference

    measure = Mock(side_effect=[
        {"prompt_tokens": 5000, "context_size": 13000},
        {"prompt_tokens": 3000, "context_size": 13000},
        {"prompt_tokens": 3000, "context_size": 13000},
    ])
    monkeypatch.setattr(llama_inference, "prompt_token_info", measure)
    _, model, _ = extract([], [], batch_size=None)

    assert measure.call_count == 3
    assert [call.args[1] for call in model.call_args_list] == [
        "extraction", "review", "extraction", "review",
    ]
    for call, boundary in zip(model.call_args_list[::2], (PHRASES[:len(PHRASES)//2], PHRASES[len(PHRASES)//2:])):
        sequence = call.args[0].split("Current sequence: ", 1)[1].split("\n", 1)[0]
        assert json.loads(sequence) == boundary
