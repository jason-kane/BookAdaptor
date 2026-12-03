"""Chapter-scoped, persistent query evidence; never applies model suggestions."""
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from types import SimpleNamespace
import uuid

_active = ContextVar('director_query_capture', default=None)
SYSTEM = 'Return only the JSON object or JSON array requested by the user. Do not include explanations or markdown.'


def folder(chapter):
    import const
    return Path(const.LIBRARY_DIR) / chapter.chapterdir / chapter.language / 'query-sandbox'


def path(chapter, identity):
    return folder(chapter) / (uuid.UUID(identity).hex + '.json')


def save(chapter, record):
    target = path(chapter, record['id'])
    target.parent.mkdir(parents=True, exist_ok=True)
    record['updated_at'] = datetime.now(timezone.utc).isoformat()
    temporary = target.with_name(target.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        temporary.write_text(json.dumps(record, ensure_ascii=False, indent=2))
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return record


def read(chapter, identity):
    return json.loads(path(chapter, identity).read_text())


def records(chapter):
    return sorted((json.loads(p.read_text()) for p in folder(chapter).glob('*.json')),
                  key=lambda r: r['created_at'], reverse=True)


@contextmanager
def capture(chapter, job_id):
    session = {'chapter': chapter, 'job_id': job_id, 'last': None, 'results': {}}
    token = _active.set(session)
    try:
        yield
    except Exception as error:
        if session['last']:
            record = read(chapter, session['last'])
            record.update(status='failed', error=str(error))
            save(chapter, record)
        raise
    finally:
        _active.reset(token)


def begin(prompt, *, label=None, max_tokens=2048, schema=None):
    session = _active.get()
    if session is None:
        return None
    chapter = session['chapter']
    import const
    # Read catalog keys directly: the normal character getter refreshes and
    # saves appearance counts, which a query sandbox must not do.
    tags = set()
    chapter_path = Path(const.LIBRARY_DIR) / chapter.chapterdir
    for catalog_path in (chapter_path / 'characters.json', chapter_path.parent.parent / 'characters.json'):
        try:
            catalog = json.loads(catalog_path.read_text())
        except FileNotFoundError:
            continue
        if isinstance(catalog, dict):
            tags.update(catalog)

    record = {'id': uuid.uuid4().hex, 'job_id': session['job_id'],
              'created_at': datetime.now(timezone.utc).isoformat(),
              'label': label or 'Director query', 'status': 'running', 'response': '', 'error': '',
              'request': {'model': os.environ.get('LLAMA_CONTEXT_MODEL_NAME', 'Qwen3.5-9B'),
                          'messages': [{'role': 'system', 'content': SYSTEM}, {'role': 'user', 'content': prompt}],
                          'temperature': 0, 'top_p': 1, 'max_tokens': max_tokens,
                          'reasoning_effort': 'none', 'reasoning_format': 'deepseek',
                          'chat_template_kwargs': {'enable_thinking': False},
                          'response_format': {'type': 'json_object', 'schema': schema if schema is not None else
                                              {'anyOf': [{'type': 'object'}, {'type': 'array'}]}}},
              'validation_context': {'xml': str(chapter.get_xml()), 'character_tags': sorted(tags)}}
    session['last'] = record['id']
    save(chapter, record)
    return record


def response(record, raw, *, result=None, error=None, cached=False):
    if record is None:
        return
    session = _active.get()
    record.update(response=raw, status='failed' if error else 'passed', error=str(error or ''), cached=cached)
    if result is not None:
        # Retain the object so Python cannot recycle its id during this run.
        session['results'][id(result)] = (result, record['id'])
    save(session['chapter'], record)


def validate_result(result):
    session = _active.get()
    if session is None or id(result) not in session['results']:
        return
    record = read(session['chapter'], session['results'][id(result)][1])
    failures = [i.get('validation_error') or i.get('reason') or 'Manual timeline change required'
                for i in result.get('issues', []) if i.get('manual_change_required')
                or i.get('validation_status') in {'unsupported_source_quote', 'unrevealed_source_quote'}
                or i.get('application_status') == 'skipped_invalid_structure']
    record.update(status='failed' if failures else 'passed', error='\n'.join(failures))
    save(session['chapter'], record)


def prepare_rerun(chapter, identity, prompt):
    original = read(chapter, identity)
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError('Enter a query to rerun.')
    record = deepcopy(original)
    record.update(id=uuid.uuid4().hex, parent_id=original['id'], job_id=None,
                  created_at=datetime.now(timezone.utc).isoformat(), status='queued', response='', error='', cached=False)
    record['request']['messages'][-1]['content'] = prompt
    # Use the currently configured context model and show it explicitly.
    record['request']['model'] = os.environ.get('LLAMA_CONTEXT_MODEL_NAME', 'Qwen3.5-9B')
    return save(chapter, record)


def rerun(chapter, identity, client):
    from llama_inference import chat_completion
    from bs4 import BeautifulSoup
    record = read(chapter, identity)
    if record['status'] != 'queued':
        return record
    record.update(status='running')
    record['request']['model'] = os.environ.get('LLAMA_CONTEXT_MODEL_NAME', 'Qwen3.5-9B')
    save(chapter, record)
    try:
        request = record['request']
        record['response'] = chat_completion(client, request['messages'][-1]['content'],
            system_prompt=request['messages'][0]['content'], max_tokens=request['max_tokens'],
            response_format=request['response_format'], thinking_budget_tokens=0,
            service='llama_context', label='Query sandbox · ' + record['label'])
        parsed = json.loads(record['response'])
        if isinstance(parsed, dict) and 'issues' in parsed:
            from artifact_editor.chapter.director import validate_review
            xml = BeautifulSoup(record['validation_context']['xml'], 'xml')
            snapshot = SimpleNamespace(get_xml=lambda: xml)
            source = '\n\n'.join(p.get_text(' ', strip=True) for p in xml.find_all('phrase'))
            validate_review(parsed, snapshot, source, record['validation_context']['character_tags'])
            failures = [i.get('validation_error') or i.get('reason') for i in parsed['issues']
                        if i.get('manual_change_required') or i.get('validation_status') != 'source_verified']
            if failures:
                raise ValueError('\n'.join(failures))
        record.update(status='passed', error='')
    except Exception as error:
        record.update(status='failed', error=str(error))
    save(chapter, record)
    return record
