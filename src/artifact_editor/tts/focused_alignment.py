"""Retry bounded gaps with known book text, without transcribing full chapters."""
import hashlib
import json
import math
import subprocess
from pathlib import Path
import uuid
import xml.etree.ElementTree as ET

from .source_audio import alignment_tokens, index_phrases, tokens

BOUNDARY_ERROR = 'Passage boundary is outside the nearby matched narration.'
DRIFT_ERROR = 'Recording drifts too far from the nearby sentence anchors.'
LOW_COVERAGE_ERROR = 'Too few matching words to locate this sentence confidently.'


def spoken_record(record):
    return ' '.join(record.get('spoken_tokens', record['tokens']))


def apply_ending(data, words):
    """Allow the final heading's omitted article, without including credits."""
    from artifact_editor.book.source import chapter_number
    items = list(data['phrases'].items())
    if len(items) < 2:
        return False
    key, record = items[-1]
    previous = items[-2][1]
    if (record.get('tokens') != ['the', 'end'] or not record.get('error')
            or previous.get('error') or previous.get('reuse_from') or 'end' not in previous):
        return False
    # Only the first spoken word after the story can supply the ending. Never
    # search through credits for a later occurrence of "end".
    spoken = [w for w in words if tokens(w['text'])]
    if not spoken or tokens(spoken[0]['text']) != ['end']:
        return False
    word = spoken[0]
    number = chapter_number(Path(data.get('audio', '')).name)
    closing_context = (number is not None and len(spoken) >= 4
                       and tokens(spoken[1]['text']) == ['of']
                       and tokens(spoken[2]['text']) == ['chapter']
                       and alignment_tokens('chapter ' + spoken[3]['text']) == ['chapter', str(number)]
                       and all(w.get('probability', 0) >= .6 for w in spoken[1:4]))
    start, end = word['start'], word['end']
    if ((word.get('probability', 0) < .7 and not closing_context)
            or not all(math.isfinite(t) for t in (start, end))
            or not previous['end'] <= start < end <= min(data['duration'], previous['end'] + 10)
            or end - start > 3 or (len(spoken) > 1 and end > spoken[1]['start'])):
        return False
    data['phrases'][key] = {
        'tokens': record['tokens'], 'speaker': record.get('speaker', 'Narrator'),
        'start': start, 'end': end, 'match_type': 'estimated',
        'recorded_text': 'End', 'omitted_tokens': ['the'],
        'anchor_coverage': .5, 'sentence_anchor_coverage': .5,
        'minimum_sentence_anchor_coverage': .5,
        'ending_retry': {'method': 'focused_tail_asr', 'excludes_trailing_material': True,
                         'confidence_evidence': 'matching_chapter_announcement' if closing_context else 'word_probability'},
    }
    return True


def retry_ending(data, book, cache, run, write_json, retry, threads):
    """Recover a short ending missed by the full-file speech detector."""
    items = list(data['phrases'].values())
    if (len(items) < 2 or items[-1].get('tokens') != ['the', 'end']
            or not items[-1].get('error') or items[-2].get('error')
            or items[-2].get('reuse_from') or 'end' not in items[-2]):
        return
    begin = items[-2]['end']
    if not 0 < data['duration'] - begin <= 30:
        return
    identity = hashlib.sha256(json.dumps([data['audio_sha256'], begin, 'ending-v2']).encode()).hexdigest()
    path = cache / (identity + '-ending.json')
    if path.exists():
        words = json.loads(path.read_text())['words']
    elif retry:
        from faster_whisper import WhisperModel
        fragment = cache / (identity + '-ending.wav')
        run(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-i', book / data['audio'],
             '-ss', begin, '-ac', '1', '-ar', '16000', fragment])
        model = WhisperModel('small.en', device='cpu', compute_type='int8', cpu_threads=threads)
        segments, _ = model.transcribe(str(fragment), language='en', beam_size=5,
                                        word_timestamps=True, vad_filter=False)
        words = [{'text': w.word, 'start': begin + w.start, 'end': begin + w.end,
                  'probability': w.probability} for s in segments for w in s.words]
        if ending_boundary_fragment(words, begin):
            # MFA can end a fraction before the final word's actual release.
            # Avoid asking ASR to decode that clipped syllable as the ending.
            offset = words[0]['end'] + .05
            run(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-i', book / data['audio'],
                 '-ss', offset, '-t', min(10, data['duration'] - offset),
                 '-ac', '1', '-ar', '16000', fragment])
            segments, _ = model.transcribe(str(fragment), language='en', beam_size=5,
                                            word_timestamps=True, vad_filter=False)
            words = [{'text': w.word, 'start': offset + w.start, 'end': offset + w.end,
                      'probability': w.probability} for s in segments for w in s.words]
        write_json(path, {'words': words})
    else:
        return
    apply_ending(data, words)


def ending_boundary_fragment(words, begin):
    if not words:
        return False
    first = words[0]
    return (tokens(first['text']) != ['end'] and first.get('probability', 0) < .5
            and begin <= first['start'] <= begin + .1 and begin < first['end'] <= begin + .4)


def retry_windows(data, title, author, minimum_gap=2, maximum_gap=30, transcript_words=None,
                  probe_unmatched=False):
    """Plan same-recording gaps; borrowed headings cannot supply timestamps."""
    headings = {tuple(tokens(t)) for t in (title, author, 'By ' + author,
                title + ' By', title + ' By ' + author, 'By')}
    plans, pending, previous = [], [], None
    def finish(next_record):
        from difflib import SequenceMatcher
        short_unmatched = (len(pending) == 1 and previous is not None
                           and pending[0][1].get('error') == LOW_COVERAGE_ERROR
                           and 1 <= len(alignment_tokens(spoken_record(pending[0][1]))) <= 4)
        if not pending:
            return
        drift = any(p.get('error') == DRIFT_ERROR for _, p in pending)
        right_key, right = next_record
        if previous:
            begin = previous[1]['end']
        else:
            # Prefix gaps may follow unrecorded/borrowed book headings. Locate
            # the opening token in this file's own coarse words, not the donor.
            first = alignment_tokens(spoken_record(pending[0][1]))
            candidates = [w['start'] for w in data['words'] if w['start'] < right['start']
                          and first and alignment_tokens(w['text'])[:1] == first[:1]]
            if not candidates and first[:1] == ['chapter'] and len(first) >= 2:
                candidates = [w['start'] for w in data['words'] if w['start'] < right['start']
                              and alignment_tokens(w['text']) == first[1:2]]
            begin = max(0, (min(candidates) if candidates else data['words'][0]['start']) - .75)
        end = right['start']
        expected = alignment_tokens(' '.join(spoken_record(p) for _, p in pending))
        heard = alignment_tokens(' '.join(w['text'] for w in (transcript_words or [])
                                          if w['start'] >= begin and w['end'] <= end))
        matched = sum(b.size for b in SequenceMatcher(None, expected, heard, autojunk=False).get_matching_blocks())
        supported = (previous is not None and bool(expected) and matched / len(expected) >= .5
                     and end - begin >= len(expected) * .06)
        probe = (probe_unmatched and previous is not None and bool(expected)
                 and all(p.get('error') == LOW_COVERAGE_ERROR for _, p in pending)
                 and end - begin >= max(.2, len(expected) * .1))
        if not (short_unmatched or supported or probe or any(
                p.get('error') in {BOUNDARY_ERROR, DRIFT_ERROR} for _, p in pending)):
            return
        if not (math.isfinite(begin) and math.isfinite(end)
                and 0 <= begin < end <= data['duration']
                and (.05 if drift or short_unmatched or (not previous and expected[:1] == ['chapter']) else minimum_gap) <= end - begin
                <= (min(6, maximum_gap) if short_unmatched and not supported else maximum_gap)):
            return
        text = ' '.join(spoken_record(p) for _, p in pending)
        # A changed spoken-form interpretation must not reuse an old rejected
        # retry (e.g. Saw-Horse now matches ASR's single word "sawhorse").
        key_data = [data['audio_sha256'], begin, end,
                    [(k, alignment_tokens(spoken_record(p))) for k, p in pending]]
        cache_key = hashlib.sha256(json.dumps(key_data, sort_keys=True).encode()).hexdigest()
        plans.append({'start': begin, 'end': end, 'keys': [k for k, _ in pending],
                      'text': text, 'cache_key': cache_key,
                      'requires_speech_evidence': probe and not supported and not short_unmatched,
                      'fallback_direct': drift,
                      'left_anchor': previous[0] if previous else None, 'right_anchor': right_key})
    for key, record in data['phrases'].items():
        if record.get('reuse_from'):
            continue
        if record.get('error'):
            if record['tokens'] and tuple(record['tokens']) not in headings:
                pending.append((key, record))
        elif 'start' in record and 'end' in record:
            finish((key, record))
            pending = []
            previous = key, record
    # No retry extends into unknown trailing credits without a right anchor.
    # Credits require exact, bounded transcript evidence, independently of
    # story-gap plans. An absent credit must never consume an introduction.
    heard_tokens, evidence = [], []
    for word in transcript_words or []:
        for token in alignment_tokens(word['text']):
            heard_tokens.append(token)
            evidence.append(word)
    for key, record in list(data['phrases'].items())[:8]:
        if not record.get('error') or tuple(record.get('tokens', [])) not in headings:
            continue
        wanted = alignment_tokens(spoken_record(record))
        candidates = [(evidence[i]['start'], evidence[i + len(wanted) - 1]['end'])
                      for i in range(len(heard_tokens) - len(wanted) + 1)
                      if wanted and heard_tokens[i:i + len(wanted)] == wanted
                      and 0 <= evidence[i]['start'] < evidence[i + len(wanted) - 1]['end'] <= 60]
        if len(candidates) != 1:
            continue
        begin, end = candidates[0]
        if end - begin > 8 or end > data['duration']:
            continue
        begin, end = max(0, begin - .15), min(data['duration'], end + .15)
        text = spoken_record(record)
        identity = [data['audio_sha256'], 'spoken-metadata-v1', key, begin, end, wanted]
        plans.append({'start': begin, 'end': end, 'keys': [key], 'text': text,
                      'cache_key': hashlib.sha256(json.dumps(identity).encode()).hexdigest(),
                      'requires_speech_evidence': False, 'fallback_direct': False,
                      'metadata_credit': True, 'left_anchor': None, 'right_anchor': None})
    return plans


def speech_supports_plan(plan, words):
    """A fresh transcript must independently support a wholly unmatched gap."""
    from difflib import SequenceMatcher
    expected = alignment_tokens(plan['text'])
    heard = alignment_tokens(' '.join(w['text'] for w in words
                                      if w.get('probability', 0) >= .5))
    matched = sum(b.size for b in SequenceMatcher(None, expected, heard, autojunk=False).get_matching_blocks())
    return bool(expected) and matched >= min(3, len(expected)) and matched / len(expected) >= .5


def speech_interval(plan, words):
    from difflib import SequenceMatcher
    heard, references = [], []
    for word in words:
        if word.get('probability', 0) >= .5:
            values = alignment_tokens(word['text'])
            heard.extend(values)
            references.extend([word] * len(values))
    selected = [references[b.b + i] for b in SequenceMatcher(
        None, alignment_tokens(plan['text']), heard, autojunk=False).get_matching_blocks()
        for i in range(b.size)]
    return [min(w['start'] for w in selected), max(w['end'] for w in selected)] if selected else None


def spoken_text(text):
    names = ('zero one two three four five six seven eight nine ten eleven twelve thirteen '
             'fourteen fifteen sixteen seventeen eighteen nineteen twenty').split()
    names += ['twenty one', 'twenty two', 'twenty three', 'twenty four']
    return ' '.join(names[int(t)] if t.isdigit() and int(t) < len(names) else t
                    for t in alignment_tokens(text))


def read_retry_words(result, plan):
    data = json.loads(Path(result).read_text())
    words = []
    length = plan['end'] - plan['start']
    for name, tier in data['tiers'].items():
        if name != 'words' and not name.endswith(' - words'):
            continue
        for begin, end, label in tier['entries']:
            if not label.strip():
                continue
            if (label in {'<unk>', 'spn'} or not all(math.isfinite(t) for t in (begin, end))
                    or not 0 <= begin < end <= length + .02 or end - begin > 3):
                raise ValueError('Focused retry produced uncertain or invalid word timings.')
            words.append({'text': label, 'start': plan['start'] + begin,
                          'end': min(plan['end'], plan['start'] + end), 'unknown': False})
    words.sort(key=lambda w: w['start'])
    heard = alignment_tokens(' '.join(w['text'] for w in words))
    if (heard != alignment_tokens(spoken_text(plan['text'])) or not words
            or sum(w['end'] - w['start'] for w in words) < length * .08
            or any(a['end'] > b['start'] + .001 for a, b in zip(words, words[1:]))):
        raise ValueError('Focused retry did not align the expected interval text reliably.')
    return words


def apply_retry(data, plan, words):
    bounds = plan.get('speech_bounds')
    if bounds and (not words or min(w['start'] for w in words) > bounds[0] + .5
                   or max(w['end'] for w in words) < bounds[1] - .5):
        return False
    phrases = []
    for key in plan['keys']:
        phrase = ET.Element('phrase', id=key, speaker=data['phrases'][key].get('speaker', 'Narrator'))
        phrase.text = spoken_text(spoken_record(data['phrases'][key]))
        phrases.append(phrase)
    indexed = index_phrases(phrases, words)
    if any('error' in p or not plan['start'] <= p['start'] < p['end'] <= plan['end']
           for p in indexed.values()):
        return False
    # Preserve all other passage records, including the two boundary anchors.
    for key, record in indexed.items():
        record['tokens'] = data['phrases'][key]['tokens']
        record.update(match_type='focused', focused_retry={
            'cache_key': plan['cache_key'], 'window_start': plan['start'], 'window_end': plan['end']})
        data['phrases'][key] = record
    retained = []
    for word in data['words']:
        if word['end'] <= plan['start'] or word['start'] >= plan['end']:
            retained.append(word)
        else:
            if word['start'] < plan['start']:
                retained.append(dict(word, end=plan['start']))
            if word['end'] > plan['end']:
                retained.append(dict(word, start=plan['end']))
    data['words'] = sorted(retained + words, key=lambda w: w['start'])
    return True


def refine_gaps(manifests, book, output, selected, run, write_json, mfa='mfa', threads=4, retry=False):
    from .gap_audio import apply_fallback, create_fallback
    cache = output / 'focused-retries'
    cache.mkdir(exist_ok=True)
    def fallback(data, plan, path, reason):
        if plan.get('metadata_credit'):
            write_json(path, {'status': 'rejected', 'reason': reason})
            return
        metadata = create_fallback(book, data, plan, cache, run)
        if not apply_fallback(data, plan, metadata, book):
            raise ValueError('Could not validate the centered gap audio.')
        write_json(path, {'status': 'fallback', 'plan': plan, 'audio': metadata, 'retry_error': reason})
    pending = []
    for number in sorted(selected):
        data = manifests[number]
        retry_ending(data, book, cache, run, write_json, retry, threads)
        transcript = output / f'{number:04d}' / 'transcript.json'
        transcript_words = [w for s in json.loads(transcript.read_text())['segments'] for w in s['words']] if transcript.exists() else []
        for plan in retry_windows(data, book.name, book.parent.name, transcript_words=transcript_words,
                                  probe_unmatched=True):
            if plan.get('requires_speech_evidence'):
                evidence = cache / (plan['cache_key'] + '-speech.json')
                if evidence.exists():
                    speech = json.loads(evidence.read_text())['words']
                elif retry:
                    from faster_whisper import WhisperModel
                    fragment = cache / (plan['cache_key'] + '-speech.wav')
                    run(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-i', book / data['audio'],
                         '-ss', plan['start'], '-t', plan['end'] - plan['start'],
                         '-ac', '1', '-ar', '16000', fragment])
                    model = WhisperModel('small.en', device='cpu', compute_type='int8', cpu_threads=threads)
                    segments, _ = model.transcribe(str(fragment), language='en', beam_size=5,
                                                    word_timestamps=True, vad_filter=False)
                    speech = [{'text': w.word, 'probability': w.probability,
                               'start': plan['start'] + w.start, 'end': plan['start'] + w.end}
                              for s in segments for w in s.words]
                    write_json(evidence, {'words': speech})
                    del model
                else:
                    continue
                if not speech_supports_plan(plan, speech):
                    continue
                plan['speech_bounds'] = speech_interval(plan, speech)
            path = cache / (plan['cache_key'] + '.json')
            if path.exists():
                cached = json.loads(path.read_text())
                if cached.get('status') == 'accepted' and apply_retry(data, plan, cached['words']):
                    continue
                if cached.get('status') == 'fallback':
                    if not apply_fallback(data, plan, cached['audio'], book):
                        fallback(data, plan, path, cached.get('retry_error', 'Focused retry failed.'))
                    continue
                if cached.get('status') in {'rejected', 'accepted'}:
                    fallback(data, plan, path, cached.get('reason', 'Focused retry could not place the passage.'))
                    continue
            if plan.get('fallback_direct'):
                fallback(data, plan, path, DRIFT_ERROR)
            elif retry:
                pending.append((number, data, plan, path))
    if not pending:
        return
    work = output / 'runs' / ('focused-' + uuid.uuid4().hex)
    corpus = work / 'corpus'
    corpus.mkdir(parents=True)
    print(f'Retrying {len(pending)} bounded audio gaps against their expected text…', flush=True)
    for index, (number, data, plan, _) in enumerate(pending):
        stem = f'{number:04d}_{index:03d}'
        plan['result_stem'] = stem
        run(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-i', book / data['audio'],
             '-ss', plan['start'], '-t', plan['end'] - plan['start'],
             '-ac', '1', '-ar', '16000', '-c:a', 'pcm_s16le', corpus / (stem + '.wav')])
        (corpus / (stem + '.lab')).write_text(spoken_text(plan['text']))
    write_json(work / 'windows.json', [dict(chapter=n, **p) for n, _, p, _ in pending])
    failure = None
    try:
        from .mfa_alignment import align_corpus
        align_corpus(corpus, work / 'aligned', run, mfa=mfa, threads=threads)
    except (subprocess.CalledProcessError, OSError) as error:
        failure = str(error)
    for number, data, plan, path in pending:
        reason = 'Focused word timings could not place the passage.'
        try:
            words = read_retry_words(work / 'aligned' / (plan['result_stem'] + '.json'), plan)
            accepted = apply_retry(data, plan, words)
        except (OSError, ValueError, KeyError) as error:
            accepted, reason = False, failure or str(error)
        if accepted:
            write_json(path, {'status': 'accepted', 'plan': plan, 'words': words})
        else:
            fallback(data, plan, path, reason)
        print(f'Focused retry chapter {number}: {"accepted" if accepted else "assigned centered gap audio"} ({plan["keys"]})', flush=True)
