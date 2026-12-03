"""Use centered, silence-padded gap audio when text alignment cannot resolve it."""
from array import array
import math
from pathlib import Path
import sys
import wave

RATE = 24000


def center_audio(fragment, destination, duration):
    """Trim only edge silence; preserve internal pauses and the exact gap length."""
    with wave.open(str(fragment), 'rb') as audio:
        if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (1, 2, RATE):
            raise ValueError('Gap audio must be 24 kHz mono PCM.')
        samples = array('h', audio.readframes(audio.getnframes()))
    if sys.byteorder != 'little':
        samples.byteswap()
    step = RATE // 100
    levels = []
    for offset in range(0, len(samples), step):
        block = samples[offset:offset + step]
        levels.append((offset, math.sqrt(sum(value * value for value in block) / len(block)) if block else 0))
    # Lower the threshold for quietly mastered fragments rather than discarding
    # all of their speech as silence.
    threshold = min(32768 * 10 ** (-45 / 20), max((level for _, level in levels), default=0) * .1)
    active = [offset for offset, level in levels if level > threshold]
    target = round(duration * RATE)
    guard = round(.05 * RATE)
    first = max(0, active[0] - guard) if active else 0
    last = min(len(samples), active[-1] + step + guard) if active else 0
    content = samples[first:last][:target]
    last = first + len(content)
    before = (target - len(content)) // 2
    after = target - len(content) - before
    if sys.byteorder != 'little':
        content.byteswap()
    with wave.open(str(destination), 'wb') as output:
        output.setparams((1, 2, RATE, 0, 'NONE', 'not compressed'))
        output.writeframes(b'\0\0' * before + content.tobytes() + b'\0\0' * after)
    return {'duration': target / RATE, 'trim_start': first / RATE, 'trim_end': last / RATE,
            'silence_before': before / RATE, 'silence_after': after / RATE,
            'content_duration': len(content) / RATE}


def create_fallback(book, data, plan, cache, run):
    import tempfile
    from .source_audio import fingerprint
    destination = cache / (plan['cache_key'] + '-centered.wav')
    with tempfile.TemporaryDirectory(dir=cache) as scratch:
        fragment = Path(scratch) / 'fragment.wav'
        centered = Path(scratch) / 'centered.wav'
        run(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-i', book / data['audio'],
             '-ss', plan['start'], '-t', plan['end'] - plan['start'],
             '-ac', '1', '-ar', RATE, '-c:a', 'pcm_s16le', fragment])
        metadata = center_audio(fragment, centered, plan['end'] - plan['start'])
        centered.replace(destination)
    return dict(metadata, path=str(destination.relative_to(book)), sha256=fingerprint(destination))


def apply_fallback(data, plan, metadata, book):
    from .source_audio import fingerprint
    source = (book / metadata['path']).resolve()
    allowed = (book / 'source/audio' / data['voice'] / 'alignment/focused-retries').resolve()
    if (not source.is_relative_to(allowed) or not source.is_file()
            or fingerprint(source) != metadata['sha256']):
        return False
    total = round(metadata['duration'] * RATE)
    if total <= 0:
        return False
    weights = [max(1, sum(map(len, data['phrases'][key]['tokens']))) for key in plan['keys']]
    offset, weight_total = 0, sum(weights)
    content = round(metadata['content_duration'] * RATE)
    leading = round(metadata['silence_before'] * RATE)
    edges = [0]
    for weight in weights[:-1]:
        offset += weight
        edges.append(leading + round(content * offset / weight_total) if content else round(total * offset / weight_total))
    edges.append(total)
    for position, (key, weight) in enumerate(zip(plan['keys'], weights)):
        begin, stop = edges[position:position + 2]
        old = data['phrases'][key]
        data['phrases'][key] = {
            'tokens': old['tokens'], 'speaker': old.get('speaker', 'Narrator'),
            'start': plan['start'] + begin / RATE,
            'end': min(plan['end'], plan['start'] + stop / RATE),
            'match_type': 'gap_audio', 'alignment_status': 'assigned',
            'fallback_audio': dict(metadata, start=begin / RATE, end=stop / RATE),
            'focused_retry': {'cache_key': plan['cache_key'], 'window_start': plan['start'],
                              'window_end': plan['end'], 'fallback': 'centered_gap_audio'},
        }
    return True
