#!/usr/bin/env python3
"""Resume-safe audiobook alignment: ASR segmentation -> MFA -> phrase index.

Run with an isolated MFA environment containing faster-whisper and praatio.
Nothing modifies chapter XML, character settings, or existing generated speech.
"""
import argparse
from difflib import SequenceMatcher
import json
import re
import fcntl
import shutil
import uuid
from pathlib import Path
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from artifact_editor.tts.source_audio import alignment_tokens, fingerprint, index_phrases, normalize_exclamations, tokens, reuse_title_author, reuse_adjacent_headings


def write_json(path, data):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False) + '\n')
    temporary.replace(path)


def run(args):
    print('+', ' '.join(map(str, args)), flush=True)
    subprocess.run(list(map(str, args)), check=True)


def recover_opening(transcript, phrases, audio, transcribe, run, *, title='', author=''):
    """Recover spoken opening metadata missed by VAD using a short unfiltered crop."""
    metadata = {tuple(alignment_tokens(value)) for value in
                (title, author, f'By {author}' if author else '', f'{title} By' if title else '',
                 f'{title} By {author}' if title and author else '') if value}
    headings = []
    for phrase in phrases[:8]:
        text = ' '.join(phrase.itertext())
        key = tuple(alignment_tokens(text))
        if len(key) >= 2 and tokens(text)[:1] == ['chapter']:
            headings.append(key[:2])
        elif key in metadata:
            headings.append(key)
    recovery = transcript.get('opening_recovery', {})
    if not headings or recovery.get('version', 0) >= 4:
        return transcript

    def contains(words, heading):
        return any(tuple(words[i:i + len(heading)]) == heading
                   for i in range(len(words) - len(heading) + 1))

    heard = alignment_tokens(' '.join(s['text'] for s in transcript['segments'] if s['start'] < 60))
    missing = [heading for heading in headings if not contains(heard, heading)]
    if not missing:
        return transcript
    if any(heading[0] != 'chapter' for heading in missing):
        # A short crop keeps an opening title from getting lost in later speech.
        cutoff = min(30, max(18, next((s['start'] for s in transcript['segments']), 0) + 5))
    else:
        cutoff = min(60, max(30, next((s['end'] for s in transcript['segments']), 30)))
    cutoff = min(transcript['duration'], cutoff)
    with tempfile.TemporaryDirectory(prefix='source-opening-') as scratch:
        fragment = Path(scratch) / 'opening.wav'
        run(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-i', audio, '-t', cutoff,
             '-ar', '16000', '-ac', '1', fragment])
        opening = transcribe(fragment, False)
        recovered = alignment_tokens(' '.join(s['text'] for s in opening))
        metadata_missing = [heading for heading in missing if heading[0] != 'chapter']
        if metadata_missing and not any(contains(recovered, heading) for heading in metadata_missing) and cutoff > 12:
            # A later Preface/story segment can dominate recognition of a short
            # title announcement. Retry only the announcement before giving up.
            run(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-i', audio, '-t', 12,
                 '-ar', '16000', '-ac', '1', fragment])
            short = transcribe(fragment, False)
            short_words = alignment_tokens(' '.join(s['text'] for s in short))
            if any(contains(short_words, heading) for heading in metadata_missing):
                tail = [dict(s, words=[dict(w, start=max(12, w['start']))
                                      for w in s['words'] if w['end'] > max(12, w['start'])])
                        for s in opening if s['end'] > 12]
                opening = short + [s for s in tail if s['words']]
                recovered = alignment_tokens(' '.join(' '.join(w['text'] for w in s['words']) for s in opening))
        if not any(contains(recovered, heading) for heading in missing):
            chapter_heading = next((heading for heading in missing if heading[0] == 'chapter'), None)
            if chapter_heading is None:
                return transcript
            # Long prefaces can dominate recognition even without VAD. Probe
            # the numeral's immediate context, including speech lost by VAD.
            candidates = [w for s in transcript['segments'] for w in s['words']
                          if w['start'] < cutoff and
                          tuple(alignment_tokens('chapter ' + w['text'])) == chapter_heading]
            if not candidates:
                return transcript
            broad = opening
            begin = max(0, candidates[0]['start'] - 3)
            focused_end = min(cutoff, candidates[0]['end'] + 5)
            run(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-i', audio, '-ss', begin,
                 '-t', focused_end - begin, '-ar', '16000', '-ac', '1', fragment])
            focused = transcribe(fragment, False)
            recovered = alignment_tokens(' '.join(s['text'] for s in focused))
            if not contains(recovered, chapter_heading):
                return transcript
            opening = [dict(s, words=[dict(w) for w in s['words'] if w['end'] <= begin])
                       for s in transcript['segments'] if s['start'] < begin]
            opening = [s for s in opening if s['words']]
            opening += [dict(s, start=begin + s['start'], end=begin + s['end'],
                             words=[dict(w, start=begin + w['start'], end=begin + w['end'])
                                    for w in s['words']]) for s in focused]
            focused_end = max(candidates[0]['end'],
                              max(w['end'] for s in opening for w in s['words']))
            opening += [dict(s, words=[dict(w, start=max(focused_end, w['start']))
                                       for w in s['words'] if w['end'] > max(focused_end, w['start'])])
                        for s in broad if s['end'] > focused_end]
    # Recognition can stop before the requested crop ends. Keep the original
    # transcript from the last recovered word, rather than deleting that tail.
    cutoff = min(cutoff, max((w['end'] for s in opening for w in s['words']), default=cutoff))
    # Keep word order at the crop boundary, including an original ASR segment
    # that straddles it. Later chapter speech is not retranscribed.
    segments = []
    for segment in opening:
        words = [dict(w, end=min(cutoff, w['end'])) for w in segment['words']
                 if 0 <= w['start'] < min(cutoff, w['end'])]
        if words:
            segments.append(dict(segment, words=words, start=words[0]['start'],
                                 end=words[-1]['end'], text=' '.join(w['text'].strip() for w in words)))
    for segment in transcript['segments']:
        words = [dict(w, start=max(cutoff, w['start'])) for w in segment['words']
                 if w['end'] > max(cutoff, w['start'])]
        if words:
            segments.append(dict(segment, words=words, start=words[0]['start'],
                                 end=words[-1]['end'], text=' '.join(w['text'].strip() for w in words)))
    return dict(transcript, segments=segments, opening_recovery={'version': 4, 'end': cutoff})


def reference_words(transcript, phrases):
    """Use book spellings for short ASR differences surrounded by exact anchors.

    Long missing passages and recording introductions remain separate. Corrections
    are retained in the audit report; MFA, rather than ASR, determines word times.
    """
    heard = []
    for segment in transcript['segments']:
        for word in segment['words']:
            for token in tokens(word['text']):
                heard.append(dict(word, text=token))
    reference = [token for phrase in phrases
                 for token in tokens(normalize_exclamations(' '.join(phrase.itertext())))]
    opcodes = SequenceMatcher(None, [w['text'] for w in heard], reference, autojunk=False).get_opcodes()
    corrected, audit = [], []
    for i, (tag, a, b, c, d) in enumerate(opcodes):
        left = opcodes[i - 1] if i else None
        right = opcodes[i + 1] if i + 1 < len(opcodes) else None
        anchored = (left and right and left[0] == right[0] == 'equal'
                    and left[2] - left[1] >= 3 and right[2] - right[1] >= 3)
        if tag == 'replace' and anchored and 0 < b - a <= 4 and 0 < d - c <= 4:
            replacement = ' '.join(reference[c:d])
            audit.append({'heard': ' '.join(w['text'] for w in heard[a:b]),
                          'reference': replacement, 'start': heard[a]['start'], 'end': heard[b - 1]['end']})
            corrected.append(dict(heard[a], text=replacement, end=heard[b - 1]['end']))
        else:
            corrected.extend(heard[a:b])
    return corrected, audit


def spoken_reference_words(words, heading_number=None):
    """Give MFA spoken words, retaining intervals across chapter/XX tokens."""
    from artifact_editor.tts.focused_alignment import spoken_text
    result, audit, previous = [], [], None
    for word in words:
        original = word['text']
        text = spoken_text(('chapter ' if previous == 'chapter' else '') + original)
        if previous == 'chapter':
            text = text.removeprefix('chapter ')
        elif (heading_number is not None and word['start'] < 60
                and re.fullmatch(r'[ivx]{2,}', original, flags=re.IGNORECASE)
                and alignment_tokens('chapter ' + original) == ['chapter', str(heading_number)]):
            # ASR often emits "XIV" while dropping the preceding "Chapter".
            # MFA needs the spoken number, rather than a pronunciation of XIV.
            text = spoken_text('chapter ' + original).removeprefix('chapter ')
        result.append(dict(word, text=text))
        if text != original:
            audit.append({'heard': original, 'reference': text, 'start': word['start'],
                          'end': word['end'], 'reason': 'spoken_form'})
        values = tokens(original)
        previous = values[-1] if values else previous
    return result, audit



def utterance_intervals(words, duration):
    """Keep zero-duration ASR tokens in bounded utterances for MFA to time."""
    intervals, current, start, end = [], [], None, None
    for word in words:
        if word['end'] < word['start'] or not tokens(word['text']):
            continue
        if current and (word['end'] - start > 20 or word['start'] - end > .8):
            intervals.append((start, end, ' '.join(current)))
            current, start = [], None
        if start is None:
            start = max(0, word['start'] - .08)
            if intervals:
                start = max(start, intervals[-1][1])
        current.append(word['text'].strip())
        end = min(duration, max(end or 0, word['end'] + .08))
    if current and end > start:
        intervals.append((start, end, ' '.join(current)))
    return intervals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('book', type=Path)
    parser.add_argument('--voice', required=True)
    parser.add_argument('--chapters', nargs='+', type=int)
    parser.add_argument('--model', default='small.en')
    parser.add_argument('--device', choices=['cpu', 'cuda'], default='cpu')
    parser.add_argument('--threads', type=int, default=8)
    parser.add_argument('--mfa', default='mfa')
    parser.add_argument('--regenerate', action='store_true')
    parser.add_argument('--retry-gaps', action='store_true', help='Force-align bounded uncertain fragments against book text')
    parser.add_argument('--reindex', action='store_true', help='Rebuild phrase matches from existing MFA output')
    args = parser.parse_args()
    book = args.book.resolve()
    root = book / 'source/audio' / args.voice
    if not root.is_relative_to(book / 'source/audio'):
        parser.error('Voice must be a source/audio subdirectory name')
    output = root / 'alignment'
    output.mkdir(parents=True, exist_ok=True)
    lock = (output / '.alignment.lock').open('w')
    print('Waiting for any current timing work to finish…', flush=True)
    fcntl.flock(lock, fcntl.LOCK_EX)
    batch = output / 'runs' / uuid.uuid4().hex
    corpus = batch / 'corpus'
    corpus.mkdir(parents=True)
    pending, prepared = [], []
    model = None
    def transcribe(audio, vad_filter=True):
        nonlocal model
        if model is None:
            from faster_whisper import WhisperModel
            model = WhisperModel(args.model, device=args.device,
                                 compute_type='int8' if args.device == 'cpu' else 'int8_float16',
                                 cpu_threads=args.threads)
        segments, _ = model.transcribe(str(audio), language='en', beam_size=5,
                                       word_timestamps=True, vad_filter=vad_filter)
        return [{'start': s.start, 'end': s.end, 'text': s.text,
                 'words': [{'text': w.word, 'start': w.start, 'end': w.end,
                            'probability': w.probability} for w in s.words]} for s in segments]
    reports = []
    from artifact_editor.book.source import AUDIO_EXTENSIONS, recording_chapter
    for audio in sorted(p for p in root.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS):
        number = recording_chapter(book, audio)
        if number is None:
            raise ValueError(f'Cannot determine chapter number: {audio.name}')
        if args.chapters and number not in args.chapters:
            continue
        snapshot = output / f'text/{number:04d}.json'
        if snapshot.exists():
            phrases = []
            for value in json.loads(snapshot.read_text())['phrases']:
                if value.get('type') == 'dinkus':
                    continue
                phrase = ET.Element('phrase', {k: str(v) for k, v in value.items() if k != 'text' and v is not None})
                phrase.text = value['text']
                phrases.append(phrase)
        else:
            xml = book / f'chapter/{number:04d}/english/chapter.xml'
            phrases = [p for p in ET.parse(xml).iter('phrase') if p.get('type') != 'dinkus']
        work = output / f'{number:04d}'
        work.mkdir(exist_ok=True)
        asr_path = work / 'transcript.json'
        audio_hash = fingerprint(audio)
        transcript = None
        changed_audio = False
        if asr_path.exists():
            transcript = json.loads(asr_path.read_text())
            if transcript['audio_sha256'] != audio_hash:
                transcript, changed_audio = None, True
        if transcript is None:
            if model is None:
                from faster_whisper import WhisperModel
                model = WhisperModel(args.model, device=args.device,
                                     compute_type='int8' if args.device == 'cpu' else 'int8_float16',
                                     cpu_threads=args.threads)
            print(f'Chapter {number}: transcribing {audio.name}', flush=True)
            segments, info = model.transcribe(str(audio), language='en', beam_size=5,
                                              word_timestamps=True, vad_filter=True)
            transcript = {'audio_sha256': audio_hash, 'duration': info.duration,
                          'model': args.model, 'segments': []}
            for s in segments:
                transcript['segments'].append({'start': s.start, 'end': s.end, 'text': s.text,
                    'words': [{'text': w.word, 'start': w.start, 'end': w.end,
                               'probability': w.probability} for w in s.words]})
                print(f'  {number:04d} {s.end:.1f}/{info.duration:.1f}s: {s.text}', flush=True)
            write_json(asr_path, transcript)
        aligned = work / 'aligned/chapter.json'
        if not args.reindex and (args.regenerate or not aligned.exists()):
            recovered = recover_opening(transcript, phrases, audio, transcribe, run,
                                        title=book.name, author=book.parent.name)
            if recovered is not transcript:
                transcript = recovered
                write_json(asr_path, transcript)
                print(f'Chapter {number}: recovered omitted opening heading without speech filtering', flush=True)
        if args.reindex and not aligned.exists():
            raise ValueError(f'No existing MFA output for chapter {number}')
        prepared.append((audio, number, phrases, work, transcript, audio_hash))
        if args.regenerate or changed_audio or not aligned.exists():
            from praatio import textgrid
            wav = work / 'chapter.wav'
            if not wav.exists() and (work / 'corpus/chapter.wav').exists():
                shutil.copyfile(work / 'corpus/chapter.wav', wav)
            if changed_audio or not wav.exists():
                run(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-i', audio,
                     '-ac', '1', '-ar', '16000', '-c:a', 'pcm_s16le', wav])
            # ASR supplies short utterance boundaries, not the final timings.
            intervals, current, start, end = [], [], None, None
            corrected_words, corrections = reference_words(transcript, phrases)
            corrected_words, spoken_corrections = spoken_reference_words(corrected_words, number)
            corrections.extend(spoken_corrections)
            write_json(work / 'transcript_corrections.json', corrections)
            intervals = utterance_intervals(corrected_words, transcript['duration'])
            grid = textgrid.Textgrid()
            grid.addTier(textgrid.IntervalTier('narrator', intervals, minT=0, maxT=transcript['duration']))
            stem = f'chapter{number:04d}'
            grid.save(str(corpus / f'{stem}.TextGrid'), format='long_textgrid', includeBlankSpaces=True)
            (corpus / f'{stem}.wav').symlink_to(wav.resolve())
            pending.append((number, aligned))
    # Release ASR resources before the CPU alignment pass.
    del model
    if pending:
        from artifact_editor.tts.mfa_alignment import align_corpus
        align_corpus(corpus, batch / 'aligned', run, mfa=args.mfa, threads=args.threads)
        for number, destination in pending:
            result = batch / f'aligned/chapter{number:04d}.json'
            if not result.exists():
                raise ValueError(f'MFA did not export chapter {number}')
            destination.parent.mkdir(exist_ok=True)
            shutil.copyfile(result, destination)
    if not prepared:
        raise ValueError('No matching chapter audio files found')
    local_manifests = {}
    for audio, number, phrases, work, transcript, audio_hash in prepared:
        aligned = work / 'aligned/chapter.json'
        data = json.loads(aligned.read_text())
        words = []
        for name, tier in data['tiers'].items():
            if name == 'words' or name.endswith(' - words'):
                for start, end, label in tier['entries']:
                    if label.strip():
                        words.append({'text': label, 'start': start, 'end': end,
                                      'unknown': label in {'<unk>', 'spn'}})
        words.sort(key=lambda w: w['start'])
        if not words:
            raise ValueError(f'MFA produced no words for {audio.name}')
        for word in words:
            if not 0 <= word['start'] < word['end'] <= transcript['duration'] + 0.05:
                raise ValueError(f'Invalid word timing: {word}')
        indexed = index_phrases(phrases, words, chapter_number=number)
        usable = sum('error' not in value for value in indexed.values())
        stat = audio.stat()
        manifest = {'version': 1, 'voice': args.voice, 'engine': 'Montreal Forced Aligner',
                    'matching_method': 'ordered_sentence_anchors',
                    'audio': str(audio.relative_to(book)), 'audio_sha256': audio_hash,
                    'audio_size': stat.st_size, 'audio_mtime_ns': stat.st_mtime_ns,
                    'duration': transcript['duration'], 'words': words, 'phrases': indexed}
        local_manifests[number] = manifest
    # Rebuild references across all available chapters, including dependents of
    # a single regenerated chapter. Native narration always wins over reuse.
    manifests = {int(path.stem): json.loads(path.read_text())
                 for path in output.glob('[0-9][0-9][0-9][0-9].json')}
    manifests.update(local_manifests)
    reuse_title_author(manifests, book.name, book.parent.name)
    from artifact_editor.tts.focused_alignment import refine_gaps
    refine_gaps(manifests, book, output, {item[1] for item in prepared}, run, write_json,
                mfa=args.mfa, threads=args.threads, retry=args.retry_gaps or not args.reindex)
    # Focused retries can recover a native credit after the initial reuse pass.
    # Publish those recovered donors to dependent chapter headings too.
    reuse_title_author(manifests, book.name, book.parent.name)
    snapshots = {int(path.stem): json.loads(path.read_text())
                 for path in (output / 'text').glob('[0-9][0-9][0-9][0-9].json')}
    reuse_adjacent_headings(manifests, snapshots)
    for number, manifest in sorted(manifests.items()):
        indexed, words = manifest['phrases'], manifest['words']
        work = output / f'{number:04d}'
        work.mkdir(exist_ok=True)
        usable = sum('error' not in value for value in indexed.values())
        write_json(output / f'{number:04d}.json', manifest)
        report = {'chapter': number, 'words': len(words), 'usable_phrases': usable,
                  'estimated_phrases': sum(p.get('match_type') == 'estimated' for p in indexed.values()),
                  'reused_phrases': sum('reuse_from' in p for p in indexed.values()),
                  'focused_phrases': sum(p.get('match_type') == 'focused' for p in indexed.values()),
                  'assigned_gap_phrases': sum(p.get('match_type') == 'gap_audio' for p in indexed.values()),
                  'total_phrases': len(indexed), 'needs_review': {
                      key: value for key, value in indexed.items()
                      if 'error' in value and not value.get('diagnostic')}}
        write_json(work / 'review.json', report)
        reports.append({k: v for k, v in report.items() if k != 'needs_review'})
        print(json.dumps(reports[-1]), flush=True)
    if not reports:
        raise ValueError('No matching chapter MP3s found')
    write_json(output / 'summary.json', reports)


if __name__ == '__main__':
    main()
