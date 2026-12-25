"""Dedicated audiobook worker; recover queued work after a container restart."""
import json
import os
from pathlib import Path
import subprocess
import time
import threading
import re
import urllib.parse
import urllib.request

import redis

from artifact_editor.book.source import QUEUE, job_key, recording_chapter, AUDIO_EXTENSIONS

PROCESSING = QUEUE + ':processing'


def wait_for_redis(client):
    """Keep the aligner alive while Redis starts or restores its dataset."""
    waiting = False
    while True:
        try:
            client.ping()
            if waiting:
                print('Redis is ready; source audio worker resuming', flush=True)
            return
        except redis.exceptions.AuthenticationError:
            raise
        except (redis.exceptions.BusyLoadingError, redis.ConnectionError, redis.TimeoutError):
            if not waiting:
                print('Source audio worker waiting for Redis to become ready', flush=True)
                waiting = True
            time.sleep(2)


def main():
    client = redis.Redis(host=os.environ.get('REDIS_HOST', 'redis'), decode_responses=True)
    wait_for_redis(client)
    def heartbeat():
        while True:
            client.set('source_audio:worker', str(time.time()), ex=30)
            time.sleep(10)
    threading.Thread(target=heartbeat, daemon=True).start()
    while client.rpoplpush(PROCESSING, QUEUE):
        pass
    while True:
        client.set('source_audio:worker', str(time.time()), ex=30)
        payload = client.brpoplpush(QUEUE, PROCESSING, timeout=5)
        if not payload:
            continue
        job = json.loads(payload)
        if 'caption_request' in job:
            from artifact_editor.tts.caption_alignment import handle_request
            try:
                handle_request(client, job)
            finally:
                client.lrem(PROCESSING, 1, payload)
            continue
        started_at = time.time()
        key = job_key(job['author'], job['title'], job['voice'])
        def update(state, message):
            now = time.time()
            job.update(state=state, message=message, updated_at=now, started_at=started_at)
            if state in {'complete', 'failed'}:
                job.update(completed_at=now, duration_seconds=now - started_at)
            client.set(key, json.dumps(job))
            client.set('source_audio:worker', str(time.time()), ex=120)
            from task_queue import VIDEO_EVENTS
            client.publish(VIDEO_EVENTS, json.dumps({
                'job_id': job['id'], 'action': 'source_audio_align',
                'label': 'Word timing generation', 'state': state, 'message': message,
                'percent': 100 if state == 'complete' else 0,
                'started_at': started_at, 'duration_seconds': now - started_at,
            }))
        try:
            # Validate identity before resolving user-controlled names as paths.
            base = Path('/active').resolve()
            book = (base / job['author'] / job['title']).resolve()
            # Shelved/storage books may be symlinks, so validate the components too.
            for name in (job['author'], job['title'], job['voice']):
                if name in {'', '.', '..'} or '/' in name or '\\' in name:
                    raise ValueError('Invalid book or narrator name.')
            update('running', 'Preparing word timing generation…')
            voice_root = book / 'source/audio' / job['voice']
            text_root = voice_root / 'alignment/text'
            text_root.mkdir(parents=True, exist_ok=True)
            for audio in voice_root.iterdir():
                if audio.suffix.lower() not in AUDIO_EXTENSIONS:
                    continue
                number = recording_chapter(book, audio)
                if job.get('chapters') and number not in job['chapters']:
                    continue
                url = 'http://artifactserver:8080/library/' + '/'.join(
                    urllib.parse.quote(name, safe='') for name in (job['author'], job['title']))
                with urllib.request.urlopen(url + f'/source/text/{number}', timeout=120) as response:
                    temporary = text_root / f'{number:04d}.tmp'
                    temporary.write_bytes(response.read())
                    temporary.replace(text_root / f'{number:04d}.json')
                update('running', f'Loaded chapter {number} text.')
            log = book / 'source/audio' / job['voice'] / 'alignment/worker.log'
            log.parent.mkdir(parents=True, exist_ok=True)
            with log.open('w') as output:
                from artifact_editor.tts.mfa_models import ensure_models
                update('running', 'Checking installed alignment models…')
                ensure_models(output)
                command = ['python', '/scripts/align_source_audio.py', str(book),
                           '--voice', job['voice'], '--threads', '4']
                command += ['--reindex', '--retry-gaps'] if job.get('mode') == 'retry_gaps' else ['--regenerate']
                if job.get('chapters'):
                    command += ['--chapters', *map(str, job['chapters'])]
                process = subprocess.Popen(command,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                for line in process.stdout:
                    output.write(line)
                    output.flush()
                    progress = re.match(r'\s+(\d+) ([\d.]+)/([\d.]+)s:', line)
                    if progress:
                        number, elapsed, duration = progress.groups()
                        percent = round(100 * float(elapsed) / float(duration)) if float(duration) else 0
                        job.update(progress_chapter=int(number), progress_percent=min(95, percent))
                        update('running', f'Processing chapter {int(number)} ({percent}%)…')
                    elif line.startswith('Chapter '):
                        chapter_match = re.match(r'Chapter (\d+):', line)
                        if chapter_match:
                            job.update(progress_chapter=int(chapter_match.group(1)), progress_percent=None)
                        update('running', line.split(':')[0] + ': processing recording…')
                    elif line.startswith('Waiting for'):
                        update('running', 'Waiting for the current timing pass to finish…')
                    elif line.startswith('+ mfa '):
                        job['progress_percent'] = None
                        update('running', 'Aligning word boundaries across the recordings…')
                    elif line.startswith('Retrying '):
                        update('running', line.strip())
                    elif line.startswith('{"chapter"'):
                        result = json.loads(line)
                        update('running', f'Chapter {result["chapter"]}: {result["words"]} words timed.')
                if process.wait():
                    raise RuntimeError('Timing generation failed. See the processing log for details.')
            update('complete', 'Word timings generated. Review any unmatched passages below.')
        except Exception as error:
            update('failed', str(error))
        finally:
            client.delete(key + ':pending')
            client.lrem(PROCESSING, 1, payload)


if __name__ == '__main__':
    main()
