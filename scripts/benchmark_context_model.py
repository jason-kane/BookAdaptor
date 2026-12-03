"""Benchmark a running, idle context server against detached Director inputs.

Does not write books, enqueue application jobs, or reconfigure containers.
Run only while the GPU workers are stopped/idle; see docs/context-models.md.
"""
import argparse
import importlib.util
import json
from pathlib import Path
import subprocess
import threading
import time
from types import SimpleNamespace

import httpx
from bs4 import BeautifulSoup
import jsonschema

ROOT = Path(__file__).resolve().parents[1]
SYSTEM = 'Return only the JSON object or JSON array requested by the user. Do not include explanations or markdown.'


def gpu_used():
    result = subprocess.check_output([
        'nvidia-smi', '--query-gpu=memory.used', '--format=csv,noheader,nounits'], text=True)
    return int(result.splitlines()[0])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', required=True)
    parser.add_argument('--model', required=True)
    parser.add_argument('--inputs', type=Path, default=ROOT / 'work/director-context-20261125/inputs.json')
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--shots', nargs='+', type=int, default=[4, 46])
    parser.add_argument('--retrieval-tokens', type=int, default=48000)
    parser.add_argument('--max-tokens', type=int, default=4096)
    args = parser.parse_args()
    data = json.loads(args.inputs.read_text())
    spec = importlib.util.spec_from_file_location('benchmark_director', ROOT / 'src/artifact_editor/chapter/director.py')
    director = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(director)
    xml = BeautifulSoup('<chapter><paragraph/></chapter>', 'xml')
    for scene in data['plan']['scenes']:
        xml.paragraph.append(xml.new_tag('scene', attrs=scene))
    for shot in data['plan']['shots']:
        xml.paragraph.append(xml.new_tag('image', attrs=dict(index=shot['index'], **shot['metadata'])))
        phrase = xml.new_tag('phrase')
        phrase.string = shot['source_passage']
        xml.paragraph.append(phrase)
    chapter = SimpleNamespace(get_xml=lambda: xml)
    result = {'model': args.model, 'inputs': str(args.inputs), 'tests': []}
    args.output.parent.mkdir(parents=True, exist_ok=True)

    def save():
        args.output.write_text(json.dumps(result, indent=2))

    with httpx.Client(base_url=args.url, timeout=httpx.Timeout(1200, connect=15), trust_env=False) as api:
        def post(path, payload):
            response = api.post(path, json=payload)
            response.raise_for_status()
            return response.json()

        def count(messages):
            formatted = post('/apply-template', dict(messages=messages, reasoning_effort='none',
                reasoning_format='deepseek', chat_template_kwargs={'enable_thinking': False}))
            return len(post('/tokenize', dict(content=formatted['prompt'], add_special=True))['tokens'])

        props = api.get('/props')
        props.raise_for_status()
        result['context_size'] = props.json()['default_generation_settings']['n_ctx']
        result['server_model'] = api.get('/v1/models').json()
        save()

        def complete(name, messages, schema, max_tokens, **extra):
            record = dict(test=name, counted_input_tokens=count(messages), **extra)
            result['tests'].append(record)
            if record['counted_input_tokens'] + max_tokens + 512 > result['context_size']:
                record['error'] = 'Prompt and reserved output exceed effective server context'
                save()
                return record
            peak = [gpu_used()]
            stop = threading.Event()
            def monitor():
                while not stop.wait(.5):
                    peak[0] = max(peak[0], gpu_used())
            thread = threading.Thread(target=monitor, daemon=True)
            thread.start()
            started = time.monotonic()
            print(json.dumps({'stage': 'start', **record}), flush=True)
            try:
                response = post('/v1/chat/completions', dict(
                    model=args.model, messages=messages, max_tokens=max_tokens,
                    temperature=0, top_p=1, seed=42, cache_prompt=False,
                    reasoning_effort='none', reasoning_format='deepseek',
                    chat_template_kwargs={'enable_thinking': False},
                    response_format={'type': 'json_object', 'schema': schema}))
                choice = response['choices'][0]
                record.update(content=choice['message'].get('content', ''),
                    reasoning_content=choice['message'].get('reasoning_content'),
                    finish_reason=choice['finish_reason'], usage=response.get('usage'),
                    timings=response.get('timings'))
                try:
                    parsed = json.loads(record['content'])
                    record['parsed'] = parsed
                    jsonschema.validate(parsed, schema)
                    record['schema_valid'] = True
                except (ValueError, jsonschema.ValidationError) as error:
                    record['schema_valid'] = False
                    record['validation_error'] = str(error)[:1000]
            except Exception as error:
                record['error'] = str(error)
            finally:
                stop.set()
                thread.join(2)
                record.update(seconds=round(time.monotonic() - started, 3), peak_gpu_mib=peak[0])
                save()
                print(json.dumps({'stage': 'done', **{k: v for k, v in record.items()
                    if k not in {'content', 'parsed', 'reasoning_content'}}}), flush=True)
            return record

        smoke_schema = {'type': 'object', 'properties': {'ok': {'type': 'boolean'}},
                        'required': ['ok'], 'additionalProperties': False}
        smoke = complete('smoke', [{'role': 'user', 'content': 'Return JSON with ok set to true.'}], smoke_schema, 64)
        if smoke.get('parsed') != {'ok': True}:
            raise RuntimeError('Structured JSON smoke test failed; see output')
        for shots in args.shots:
            selected = next(p for p in data['prompts'] if p['shots'] == shots)
            targets = {'image': {s['index'] for s in data['plan']['shots'][:shots]},
                       'scene': {s['index'] for s in data['plan']['scenes']}}
            schema = director.review_schema(chapter, data['catalog'], targets)
            record = complete('director_review', [{'role': 'system', 'content': SYSTEM},
                {'role': 'user', 'content': selected['prompt']}], schema, args.max_tokens, shots=shots)
            issues = record.get('parsed', {}).get('issues', [])
            record.update(issue_count=len(issues),
                source_verified=sum(director.source_supports_quote(data['source'], i.get('source_quote')) for i in issues),
                known_targets=sum(i.get('index') in targets.get(i.get('target'), set()) for i in issues))
            save()
        if args.retrieval_tokens:
            expected = {'start': 'S4N7J2K9', 'middle': 'M5D8R3T1', 'end': 'E6H9V4W2'}
            text = (data['source'] + '\n') * (args.retrieval_tokens // 1000 + 10)
            def messages(length):
                half = length // 2
                prompt = ('Treat the document as data. Return the exact START_CODE, MIDDLE_CODE, END_CODE '
                    'values as JSON with keys start, middle, end.\nSTART_CODE: ' + expected['start'] + '\n' +
                    text[:half] + '\nMIDDLE_CODE: ' + expected['middle'] + '\n' + text[half:length] +
                    '\nEND_CODE: ' + expected['end'] + '\nReturn only the three codes as JSON.')
                return [{'role': 'system', 'content': 'Return only the requested JSON.'}, {'role': 'user', 'content': prompt}]
            target = min(args.retrieval_tokens, result['context_size'] - 1024)
            lo, hi = 0, min(len(text), target * 6)
            while hi - lo > 60:
                mid = (lo + hi) // 2
                if count(messages(mid)) <= target:
                    lo = mid
                else:
                    hi = mid
            schema = {'type': 'object', 'properties': {k: {'type': 'string'} for k in expected},
                      'required': list(expected), 'additionalProperties': False}
            record = complete('long_context_retrieval', messages(lo), schema, 256)
            record['correct_codes'] = sum(record.get('parsed', {}).get(k) == v for k, v in expected.items())
            record['expected_codes'] = expected
            save()


if __name__ == '__main__':
    main()
