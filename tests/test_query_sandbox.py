"""Query evidence survives failures; replay cannot mutate the chapter plan."""
import json
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

from bs4 import BeautifulSoup
import pytest
import query_trace as trace


@pytest.fixture
def chapter(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path)))
    monkeypatch.setitem(sys.modules, 'artifact_editor.characters.characters',
                        SimpleNamespace(get_all_characters=Mock(side_effect=AssertionError('Sandbox must not invoke catalog writers'))))
    spec = importlib.util.spec_from_file_location('artifact_editor.chapter.director',
        Path(__file__).parents[1] / 'src/artifact_editor/chapter/director.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setitem(sys.modules, 'artifact_editor.chapter.director', module)
    xml = BeautifulSoup('<chapter><paragraph><image index="63"/><phrase index="1">Casey misses the ball.</phrase></paragraph></chapter>', 'xml')
    return SimpleNamespace(chapterdir='Author/Book/chapter/0001', language='english',
                           get_xml=lambda: xml, save_timeline=Mock(), save_image=Mock())


def test_complete_large_prompt_raw_reply_and_failure_are_retained(chapter):
    prompt = 'whole query <script>text</script>\n' * 10000
    raw = '{"summary":"miss","issues":[]}'
    with pytest.raises(ValueError, match='coverage blocked'):
        with trace.capture(chapter, 'job'):
            record = trace.begin(prompt, label='Image 63', max_tokens=8192)
            result = json.loads(raw)
            trace.response(record, raw, result=result)
            raise ValueError('coverage blocked')
    saved = trace.read(chapter, record['id'])
    assert saved['request']['messages'][-1]['content'] == prompt
    assert saved['response'] == raw
    assert saved['status'] == 'failed'
    assert saved['error'] == 'coverage blocked'
    assert trace.begin('outside capture') is None


def test_edit_and_rerun_create_independent_attempts_without_book_writes(chapter, monkeypatch):
    with trace.capture(chapter, 'job'):
        original = trace.begin('original')
        trace.response(original, 'invalid JSON', error='parse failure')
    replay = trace.prepare_rerun(chapter, original['id'], 'edited query')
    completion = Mock(return_value='{"summary":"OK","issues":[]}')
    monkeypatch.setitem(sys.modules, 'llama_inference', SimpleNamespace(chat_completion=completion))
    before = str(chapter.get_xml())
    completed = trace.rerun(chapter, replay['id'], None)
    assert completed['status'] == 'passed', completed['error']
    assert completed['parent_id'] == original['id']
    assert completion.call_args.args[1] == 'edited query'
    assert completion.call_args.kwargs['service'] == 'llama_context'
    assert trace.read(chapter, original['id'])['response'] == 'invalid JSON'
    assert str(chapter.get_xml()) == before
    chapter.save_timeline.assert_not_called()
    chapter.save_image.assert_not_called()
    trace.rerun(chapter, replay['id'], None)
    assert completion.call_count == 1


def test_invalid_reply_preserves_full_response_and_marks_failure(chapter, monkeypatch):
    with trace.capture(chapter, 'job'):
        original = trace.begin('original')
    replay = trace.prepare_rerun(chapter, original['id'], 'edited')
    monkeypatch.setitem(sys.modules, 'llama_inference', SimpleNamespace(chat_completion=lambda *a, **k: '{unfinished'))
    completed = trace.rerun(chapter, replay['id'], None)
    assert completed['status'] == 'failed'
    assert completed['response'] == '{unfinished'
    assert completed['error']


def test_director_rejections_turn_query_red_without_overwriting_raw_reply(chapter):
    with trace.capture(chapter, 'job'):
        record = trace.begin('query')
        result = {'issues': [{'manual_change_required': True, 'reason': 'Cannot show swing'}]}
        raw = json.dumps(result)
        trace.response(record, raw, result=result)
        trace.validate_result(result)
    saved = trace.read(chapter, record['id'])
    assert saved['status'] == 'failed'
    assert saved['error'] == 'Cannot show swing'
    assert saved['response'] == raw


def test_record_ids_cannot_escape_chapter_and_empty_edits_are_rejected(chapter):
    for value in ['../../elsewhere', '/tmp/file', 'bad']:
        with pytest.raises(ValueError):
            trace.read(chapter, value)
    with trace.capture(chapter, 'job'):
        record = trace.begin('query')
    with pytest.raises(ValueError, match='Enter a query'):
        trace.prepare_rerun(chapter, record['id'], '   ')
    other = SimpleNamespace(chapterdir='Other/Book/chapter/0001', language='english')
    with pytest.raises(FileNotFoundError):
        trace.read(other, record['id'])


def test_model_text_is_escaped_and_complete_content_is_rendered(chapter):
    from jinja2 import Environment, FileSystemLoader, select_autoescape
    env = Environment(loader=FileSystemLoader(Path(__file__).parents[1] / 'src/artifact_editor/chapter/templates'),
                      autoescape=select_autoescape())
    env.globals['url_for'] = lambda endpoint, **kw: '/query/' + kw.get('query_id', '')
    with trace.capture(chapter, 'job'):
        record = trace.begin('</textarea><script>alert(1)</script>')
        trace.response(record, '<script>response</script>', error='Rejected')
    html = env.get_template('query_sandbox_card.html').render(query=record)
    assert '<script>alert' not in html
    assert '&lt;/textarea&gt;' in html
    assert '&lt;script&gt;response&lt;/script&gt;' in html
    assert 'data-status="failed"' in html
    assert 'Re-run query' in html


def test_automatic_capture_keeps_each_invalid_json_retry(chapter, monkeypatch):
    from test_json_prompt_budget import prompt_function
    run, inference, _ = prompt_function(monkeypatch, ['{unfinished', '{"summary":"OK","issues":[]}'])
    with trace.capture(chapter, 'director-job'):
        assert run('Review the plan', max_output_tokens=128)['issues'] == []
    saved = trace.records(chapter)
    assert len(saved) == 2
    first = next(r for r in saved if r['request']['max_tokens'] == 128)
    retry = next(r for r in saved if r['request']['max_tokens'] == 256)
    assert first['status'] == 'failed'
    assert first['response'] == '{unfinished'
    assert retry['status'] == 'passed'
    assert 'previous response was incomplete' in retry['request']['messages'][-1]['content']
    assert inference.call_count == 2
