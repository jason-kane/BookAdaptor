"""Guard causal semantics, prompt propagation and guidance cache freshness."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import sys
from copy import deepcopy
from unittest.mock import Mock

from bs4 import BeautifulSoup
import pytest

ROOT = Path(__file__).parents[1] / 'src/artifact_editor/chapter'


def load(stem):
    spec = importlib.util.spec_from_file_location('artifact_editor.chapter.' + stem, ROOT / f'{stem}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def story():
    # The cause is disclosed after its consequence, like a flashback.
    rows = [{'phrase': '1', 'text': 'Ada escapes with the key.'},
            {'phrase': '2', 'text': 'Earlier, Ben had unlocked her door.'}]
    def event(key, phrase, causes):
        return dict(id=key, phrase=phrase, event=rows[int(phrase)-1]['text'],
                    depiction='physical_action', priority='critical', why='Enables escape',
                    visual_focus='Show the door opening', tension=80, causes=causes, characters=['Ada'])
    result = dict(beats=[event('e1', '1', [{'event_id': 'e2', 'reason': 'The unlocked door enables escape'}]),
                         event('e2', '2', [])],
                  characters=[dict(name='Ada', description='Not established in this chapter', arc='Escapes confinement',
                                   evidence_phrases=['1'], inventory=[dict(item='key', state='carried', phrase='1')])])
    return rows, result


def test_graph_uses_causes_while_tension_keeps_narration_order(story):
    guardian = load('plot_guardian')
    rows, result = story
    guardian.validate(result, rows)
    view = guardian.presentation(result['beats'])
    nodes = {node['id']: node for node in view['nodes']}
    assert nodes['e2']['x'] < nodes['e1']['x']
    assert [point['id'] for point in view['points']] == ['e1', 'e2']
    assert view['edges'][0]['reason'] == 'The unlocked door enables escape'


@pytest.mark.parametrize('fault', ['cycle', 'dangling', 'duplicate', 'anchor', 'tension', 'character', 'inventory'])
def test_guardian_rejects_invalid_analysis(story, fault):
    guardian = load('plot_guardian')
    rows, result = deepcopy(story)
    if fault == 'cycle':
        result['beats'][1]['causes'] = [{'event_id': 'e1', 'reason': 'Cyclic'}]
    elif fault == 'dangling':
        result['beats'][0]['causes'][0]['event_id'] = 'missing'
    elif fault == 'duplicate':
        result['beats'][1]['id'] = 'e1'
    elif fault == 'anchor':
        result['beats'][0]['phrase'] = '99'
    elif fault == 'tension':
        result['beats'][0]['tension'] = 101
    elif fault == 'character':
        result['beats'][0]['characters'] = ['Invented']
    else:
        result['characters'][0]['inventory'][0]['phrase'] = '99'
    with pytest.raises(ValueError):
        guardian.validate(result, rows)


def test_guidance_invalidates_outline_and_reaches_generation(monkeypatch, tmp_path, story):
    monkeypatch.setitem(sys.modules, "artifact_editor.characters.characters",
                        SimpleNamespace(get_book_catalog=lambda chapter: {"Ada": {}}))
    outline = load('plot_outline')
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path)))
    chapter = SimpleNamespace(bookdir='book', language='english', get_chapterdir=lambda: 'book/chapter/0001',
                              get_xml=lambda: BeautifulSoup('<chapter><image index="1"/><phrase index="1">Ada escapes with the key.</phrase></chapter>', 'xml'))
    import json
    path = outline._path(chapter)
    path.parent.mkdir(parents=True)
    beat = dict(story[1]['beats'][0], needs_motion=True, source_quote='Ada escapes with the key.')
    path.write_text(json.dumps(dict(version=outline.OUTLINE_VERSION,
                                   source_sha256=outline._source_identity(chapter, outline.narration(chapter)),
                                   beats=[beat], characters=story[1]['characters'])))
    assert outline.load_plot_outline(chapter) == [beat]
    context = outline.shot_plot_context(chapter, chapter.get_xml().image)
    assert '[CRITICAL]' in context and 'Show the door opening' in context
    assert outline.load_plot_analysis(chapter)['characters']
    outline.save_director_guidance(chapter, 'Show the decisive action clearly.')
    assert outline.load_director_guidance(chapter) == 'Show the decisive action clearly.'
    assert outline.load_plot_outline(chapter) == []
    assert outline.load_plot_analysis(chapter) == {}
    with pytest.raises(ValueError):
        outline.save_director_guidance(chapter, 'x' * 12001)


def test_complete_script_pass_is_independent_of_incomplete_draft(story):
    guardian = load('plot_guardian')
    rows, result = story
    model = SimpleNamespace(json_prompt=Mock(return_value=result))
    assert guardian.analyze(model, rows, [], lambda _: True, 'Prioritize the action') == result
    prompt = model.json_prompt.call_args.args[0]
    assert 'ALL' in prompt and 'TOP PRIORITY' in prompt
    assert all(row['text'] in prompt for row in rows)
    assert 'Prioritize the action' in prompt


def test_forty_phrases_fit_one_guardian_request(story):
    guardian = load('plot_guardian')
    _, result = story
    rows = [dict(phrase=str(n), text=f'Event {n}') for n in range(1, 41)]
    model = SimpleNamespace(json_prompt=Mock(return_value=result))
    guardian.analyze(model, rows, [], lambda _: True)
    model.json_prompt.assert_called_once()
    assert model.json_prompt.call_args.kwargs['label'] == 'Plot guardian checking the complete script'


def test_queue_labels_follow_source_sections_through_repair_and_linking(story):
    guardian = load('plot_guardian')
    _, template = story
    rows = [dict(phrase=str(n), text=f'Event {n}') for n in range(3, 44)]
    first = dict(template['beats'][0], causes=[], phrase='3')
    last = dict(first, phrase='43', characters=[])
    profile = dict(template['characters'][0], evidence_phrases=['3'], inventory=[])
    del profile['name']
    model = SimpleNamespace(json_prompt=Mock(side_effect=[
        dict(beats=[dict(first, phrase='missing')], characters=[]),
        dict(beats=[first], characters=[]),
        {'Ada': profile},
        dict(beats=[last], characters=[]),
        {'links': []}, {'links': []}, {'Ada': profile},
    ]))
    guardian.analyze(model, rows, [], lambda _: True)
    assert [call.kwargs['label'] for call in model.json_prompt.call_args_list] == [
        '[1/2] Plot guardian checking script · Phrases 3–42',
        '[1/2] Plot guardian repairing analysis · Phrases 3–42',
        '[1/2] Plot guardian completing character references · Phrases 3–42',
        '[2/2] Plot guardian checking script · Phrase 43',
        '[1/2] Plot guardian linking events · Phrases 3–42',
        '[2/2] Plot guardian linking events · Phrase 43',
        'Plot guardian completing character references',
    ]


def test_long_scripts_use_bounded_spans_and_keep_cross_span_links(monkeypatch, story):
    guardian = load('plot_guardian')
    _, template = story
    rows = [dict(phrase=str(i), text=f'Event {i}') for i in range(1, 44)]
    calls = []

    def analyze_span(llm, span, draft, fits, guidance, **kwargs):
        calls.append((span, kwargs['context']))
        return {'beats': [dict(template['beats'][0], id=f'e{i}', phrase=row['phrase'],
                               causes=[], characters=[])
                          for i, row in enumerate(span, 1)]}

    monkeypatch.setattr(guardian, '_analyze_span', analyze_span)
    def link(prompt, **kwargs):
        if '"target_ids": ["e1",' in prompt:
            return {'links': [{'target': 'e1', 'cause': 'e41', 'reason': 'Later reveal'},
                              {'target': 'e2', 'cause': 'e1', 'reason': 'Redundant'},
                              {'target': 'e3', 'cause': 'unknown', 'reason': 'Unknown'}]}
        return {'links': [{'target': 'e41', 'cause': 'e1', 'reason': 'Would form a cycle'}]}

    result = guardian.analyze(SimpleNamespace(json_prompt=link), rows, [], lambda _: True)
    assert [len(span) for span, _ in calls] == [40, 3]
    assert all(context == rows for _, context in calls)
    assert result['beats'][0]['causes'] == [{'event_id': 'e41', 'reason': 'Later reveal'}]
    assert result['beats'][1]['causes'] == []
    assert result['beats'][40]['causes'] == []
    guardian.validate(result, rows)


def test_analysis_removes_cycle_closing_links_without_losing_events(story):
    guardian = load('plot_guardian')
    rows, result = deepcopy(story)
    result['beats'][1]['causes'] = [{'event_id': 'e1', 'reason': 'Conflicting link'},
                                  {'event_id': 'e2', 'reason': 'Self link'}]
    model = SimpleNamespace(json_prompt=Mock(return_value=result))
    analyzed = guardian.analyze(model, rows, [], lambda _: True)
    guardian.validate(analyzed, rows)
    assert [b['id'] for b in analyzed['beats']] == ['e1', 'e2']
    assert sum(len(b['causes']) for b in analyzed['beats']) == 1


def test_director_view_renders_graph_evidence_and_escapes_text(story):
    from jinja2 import Environment, FileSystemLoader, select_autoescape
    guardian = load('plot_guardian')
    _, result = deepcopy(story)
    result['beats'][0]['event'] = '<script>escape()</script>'
    for beat in result['beats']:
        beat['needs_motion'] = True
        beat['source_quote'] = 'Exact source evidence'
    env = Environment(loader=FileSystemLoader(ROOT / 'templates'), autoescape=select_autoescape())
    html = env.get_template('chapter_director_review.html').render(
        report=dict(status='reviewed', plot_outline=result['beats'], passes=[]),
        analysis=result, plot_graph=guardian.presentation(result['beats']), guidance='Keep <script> safe')
    assert 'Causal plot graph' in html
    assert 'Story tension over narration time' in html
    assert 'href="#event-e2"' in html
    assert 'The unlocked door enables escape' in html
    assert 'Exact source evidence' in html
    assert 'Escapes confinement' in html
    assert '<script>escape()' not in html
    assert '&lt;script&gt;escape()&lt;/script&gt;' in html
    assert 'guidance-text' not in html
    assert 'Improve the Director' not in html


@pytest.mark.parametrize('label', ['state', 'physical_action'])
def test_depiction_label_cannot_replace_event_description(story, label):
    guardian = load('plot_guardian')
    rows, result = deepcopy(story)
    result['beats'][0]['event'] = label
    with pytest.raises(ValueError, match=r'e1.event:.*concrete plot description'):
        guardian.validate(result, rows)


def test_saved_failure_shape_repairs_groups_and_event_descriptions(story):
    guardian = load('plot_guardian')
    rows, good = deepcopy(story)
    bad = deepcopy(good)
    bad['beats'][0].update(event='state', characters=['Departing spectators'])
    model = SimpleNamespace(json_prompt=Mock(side_effect=[bad, good]))
    assert guardian.analyze(model, rows, [], lambda _: True) == good
    initial, repair = model.json_prompt.call_args_list
    assert 'including collective actors' in initial.args[0]
    assert 'e1.event: provide a concrete plot description' in repair.args[0]
    assert all(row['text'] in repair.args[0] for row in rows)
    assert 'COMPLETE' in repair.args[0]
    assert repair.kwargs['label'].startswith('Plot guardian repairing')


def test_repair_is_bounded_and_still_blocks_invalid_output(story):
    guardian = load('plot_guardian')
    rows, bad = deepcopy(story)
    bad['beats'][0]['event'] = 'state'
    model = SimpleNamespace(json_prompt=Mock(return_value=bad))
    with pytest.raises(ValueError, match='concrete plot description'):
        guardian.analyze(model, rows, [], lambda _: True)
    assert model.json_prompt.call_count == 2


def test_repair_respects_context_budget(story):
    guardian = load('plot_guardian')
    rows, bad = deepcopy(story)
    bad['beats'][0]['event'] = 'state'
    model = SimpleNamespace(json_prompt=Mock(return_value=bad))
    with pytest.raises(ValueError, match='repair exceeds the context budget'):
        guardian.analyze(model, rows, [], Mock(side_effect=[True, False]))
    assert model.json_prompt.call_count == 1



def test_missing_actor_profiles_use_required_exact_names(story):
    guardian = load('plot_guardian')
    rows, result = deepcopy(story)
    result['beats'][0]['characters'].append('Departing spectators')
    profile = dict(description='Not established in this chapter', arc='Not established in this chapter',
                   evidence_phrases=['1'], inventory=[])
    model = SimpleNamespace(json_prompt=Mock(side_effect=[result, {'Departing spectators': profile}]))
    analyzed = guardian.analyze(model, rows, [], lambda _: True)
    assert analyzed['characters'][-1]['name'] == 'Departing spectators'
    completion = model.json_prompt.call_args
    assert completion.kwargs['label'] == 'Plot guardian completing character references'
    assert completion.kwargs['response_schema']['required'] == ['Departing spectators']
    guardian.validate(analyzed, rows)


def test_character_completion_cannot_omit_or_invent_profile_keys(story):
    guardian = load('plot_guardian')
    rows, result = deepcopy(story)
    result['beats'][0]['characters'].append('Departing spectators')
    model = SimpleNamespace(json_prompt=Mock(side_effect=[result, {}]))
    with pytest.raises(ValueError, match='omitted required character records'):
        guardian.analyze(model, rows, [], lambda _: True)
    assert model.json_prompt.call_count == 2


def test_depiction_audit_separates_required_motion_from_optional_staging():
    guardian = load('plot_guardian')
    rows = [{'phrase': '15', 'text': 'But Flynn preceded Casey,'},
            {'phrase': '16', 'text': 'and so likewise did Blake,'},
            {'phrase': '77', 'text': "And now the air is shattered by the force of Casey's blow."},
            {'phrase': '87', 'text': 'Mighty Casey has struck out.'}]
    beats = [dict(id='e1', phrase='15', event='Flynn walks to the plate before Casey.',
                  needs_motion=True, visual_focus='Flynn walking to the plate.', priority='supporting'),
             dict(id='e2', phrase='77', event='Casey swings and misses.', needs_motion=True,
                  visual_focus='The bat misses the ball.', priority='critical')]
    before = deepcopy(beats)
    model = SimpleNamespace(json_prompt=Mock(return_value={'corrections': [dict(
        id='e1', event='Flynn bats before Casey.', depiction='state',
        visual_focus='Establish the batting order; optionally show Flynn approaching the plate.')] }))
    audited = guardian.audit_depictions(model, rows, beats, lambda _: True)
    assert not audited[0]['needs_motion']
    assert 'optionally' in audited[0]['visual_focus']
    assert audited[1]['needs_motion']
    assert audited[1]['priority'] == 'critical'
    assert beats == before
    prompt = model.json_prompt.call_args.args[0]
    assert 'Having an earlier turn does not require walking to a particular place' in prompt
    assert 'no more important plot action' in prompt
    assert 'Do not ban an existing appropriate movement' in prompt


@pytest.mark.parametrize('fault', ['missing', 'duplicate', 'empty', 'depiction'])
def test_depiction_audit_rejects_invalid_corrections(story, fault):
    guardian = load('plot_guardian')
    rows, result = story
    correction = dict(id='e1', event='Ada escapes.', depiction='physical_action', visual_focus='Ada exits.')
    if fault == 'missing': correction['id'] = 'missing'
    if fault == 'empty': correction['event'] = ''
    if fault == 'depiction': correction['depiction'] = 'optional'
    corrections = [correction, correction] if fault == 'duplicate' else [correction]
    model = SimpleNamespace(json_prompt=Mock(return_value={'corrections': corrections}))
    with pytest.raises(ValueError, match='invalid depiction corrections'):
        guardian.audit_depictions(model, rows, result['beats'], lambda _: True)


@pytest.mark.parametrize('version', [5, 6])
def test_old_outline_is_regenerated_with_generic_and_selected_genre_rules(monkeypatch, tmp_path, version):
    import json
    outline = load('plot_outline')
    guardian = load('plot_guardian')
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path)))
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.plot_guardian', guardian)
    soup = BeautifulSoup('<chapter><phrase index="15">Ada waits for her turn.</phrase></chapter>', 'xml')
    chapter = SimpleNamespace(bookdir='book', title='Book', language='english',
                              get_chapterdir=lambda: 'book/chapter/0001', get_xml=lambda: soup)
    beat = dict(id='e1', phrase='15', event='Ada waits for her turn.', depiction='state',
                priority='supporting', visual_focus='Ada waiting.', characters=[], causes=[], why='Her turn is later.', tension=10)
    path = outline._path(chapter)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(dict(version=version, source_sha256=outline._source_identity(chapter, outline.narration(chapter)),
                                   beats=[dict(beat, event='Stale story-specific analysis.')], characters=[], director_guidance='')))
    def model(prompt, *, label, **kwargs):
        if label == 'Plot guardian verifying narrated movement':
            return {'corrections': []}
        return {'beats': [dict(beat)], 'characters': []}
    llm = SimpleNamespace(json_prompt=Mock(side_effect=model))
    audited = outline.ensure_plot_outline(chapter, llm=llm, fits=lambda _: True)
    assert audited[0]['event'] == beat['event']
    assert not audited[0]['needs_motion']
    assert json.loads(path.read_text())['version'] == outline.OUTLINE_VERSION
    assert llm.json_prompt.call_count == 4
    assert outline.ensure_plot_outline(chapter, llm=Mock(), fits=lambda _: False) == audited
