"""Align the actual narration clips, keeping book spelling and punctuation for display."""
import json
from hashlib import sha256
import logging
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import uuid

from .focused_alignment import read_retry_words, spoken_text
from .source_audio import tokens

log = logging.getLogger(__name__)


def clip_key(text, path):
    digest = sha256(text.encode() + b'\0')
    with Path(path).open('rb') as source:
        for chunk in iter(lambda: source.read(65536), b''):
            digest.update(chunk)
    return digest.hexdigest()


def word_intervals(text, aligned):
    """Map spoken tokens back to display words only when the entire mapping agrees."""
    intervals = []
    cursor = 0
    for word in text.split():
        expected = tokens(spoken_text(word))
        if not expected:
            intervals.append(None)
            continue
        match = aligned[cursor:cursor + len(expected)]
        if [token for item in match for token in tokens(item['text'])] != expected:
            return None
        intervals.append((match[0]['start'], match[-1]['end']))
        cursor += len(match)
    if cursor != len(aligned):
        return None
    return intervals


def align_clips(root, clips):
    """Run one local MFA pass for all uncached phrases in a chapter."""
    import sys
    from .mfa_alignment import align_corpus
    from .mfa_models import ensure_models

    ensure_models(sys.stderr)
    with tempfile.TemporaryDirectory(prefix='caption-') as tmp:
        corpus = Path(tmp) / 'clips'
        corpus.mkdir()
        output = Path(tmp) / 'aligned'
        for index, clip in enumerate(clips):
            name = clip['filename']
            if Path(name).name != name or Path(name).suffix.lower() != '.wav':
                raise ValueError('Invalid narration clip name.')
            path = root / 'paragraphs' / f"{int(clip['paragraph']):06d}" / name
            if not path.resolve().is_relative_to(root.resolve()):
                raise ValueError('Narration clip is outside this chapter.')
            copy = corpus / f'clip{index}.wav'
            shutil.copyfile(path, copy)
            if clip_key(clip['text'], copy) != clip['key']:
                raise ValueError('Narration changed while waiting for caption alignment.')
            (corpus / f'clip{index}.lab').write_text(spoken_text(clip['text']), encoding='utf-8')

        def run(command):
            subprocess.run(command, check=True, timeout=1200)

        align_corpus(corpus, output, run)
        results = {}
        for index, clip in enumerate(clips):
            try:
                words = read_retry_words(output / f'clip{index}.json',
                                         dict(start=0, end=clip['duration'], text=clip['text']))
                intervals = word_intervals(clip['text'], words)
                results[clip['key']] = intervals
            except (OSError, ValueError, KeyError):
                # An uncertain match keeps the exact whole-clip cue.
                results[clip['key']] = None
        return results


def handle_request(client, job):
    request = job['caption_request']
    if not client.exists(request):
        return
    try:
        for part in (job['author'], job['title']):
            if not part or part in ('.', '..') or Path(part).name != part:
                raise ValueError('Invalid caption book.')
        root = Path('/active') / job['author'] / job['title'] / 'chapter' / f"{int(job['number']):04d}"
        results = align_clips(root, job['clips'])
    except Exception:
        log.exception('Could not align narration words for action captions')
        results = {}
    with client.pipeline() as pipe:
        pipe.lpush(request + ':result', json.dumps(results))
        pipe.expire(request + ':result', 300)
        pipe.execute()


def request_alignment(chapter, clips):
    """Use the existing audio worker, falling back to phrase cues when offline."""
    from artifact_editor.book.source import QUEUE
    from cpu_queue import connection

    request = 'action_captions:' + uuid.uuid4().hex
    with connection() as client:
        if not client.exists('source_audio:worker'):
            from worker_startup import ensure_worker_services
            try:
                ensure_worker_services(aligner_only=True)
            except RuntimeError:
                log.warning('Timing worker unavailable. Using phrase captions.')
                return {}
        job = dict(caption_request=request, author=chapter.author.name, title=chapter.title,
                   number=chapter.number, clips=clips)
        client.set(request, 'waiting', ex=1500)
        try:
            client.lpush(QUEUE, json.dumps(job))
            deadline = time.monotonic() + 1500
            while time.monotonic() < deadline:
                reply = client.brpop(request + ':result', timeout=5)
                if reply:
                    return json.loads(reply[1])
                if not client.exists('source_audio:worker'):
                    break
            return {}
        finally:
            client.delete(request)
