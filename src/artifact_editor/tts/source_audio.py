"""Recorded speech provider. Alignment is offline; playback never invokes ASR."""
import hashlib
from functools import lru_cache
import json
import math
from pathlib import Path
import re
import subprocess
import tempfile


def tokens(text):
    text = re.sub(r'\[([^\]]+)\]\([^)]*\)', r'\1', text)
    # Some English audiobook ASR returns legacy quote glyphs as Latin letters.
    # Treat those as punctuation rather than inventing words such as ìiím.
    text = text.translate(str.maketrans({'ì': '"', 'î': '"', 'í': "'"}))
    text = re.sub(r'(?<=\w)\ufffd(?=\w)', "'", text).replace('\ufffd', '"')
    return re.findall(r"[^\W_]+(?:['’][^\W_]+)*", text.casefold().replace('’', "'"))


def fingerprint(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def phrase_key(phrase):
    return str(phrase.get('id') or phrase.get('index', ''))


def normalize_exclamations(text):
    """Hyphenated, stretched O--h/O-o-o sounds are one spoken interjection."""
    return re.sub(r'\bo(?:-+o)*-+h\b|\bo(?:-+o)+\b', 'oh', text, flags=re.IGNORECASE)


def alignment_tokens(text):
    """Equivalent spoken forms, without changing the saved book text."""
    text = normalize_exclamations(text)
    text = re.sub(r'\bchapter\s+twenty[\s-]+(one|two|three|four)\b',
                  lambda m: 'chapter ' + str(21 + ['one', 'two', 'three', 'four'].index(m[1].lower())),
                  text, flags=re.IGNORECASE)
    # The book uses both Saw-Horse and Saw Horse; ASR uses sawhorse.
    text = re.sub(r'\bsaw[\s-]+horse\b', 'sawhorse', text, flags=re.IGNORECASE)
    text = re.sub(r'\bwoggle[\s-]+bug\b', 'wogglebug', text, flags=re.IGNORECASE)
    text = re.sub(r'\bGen\.', 'general', text, flags=re.IGNORECASE)
    expanded = []
    forms = {"i'm": 'i am', "you're": 'you are', "we're": 'we are',
             "they're": 'they are', "it's": 'it is', "that's": 'that is',
             "there's": 'there is', "what's": 'what is', "who's": 'who is',
             "let's": 'let us', "can't": 'can not', 'cannot': 'can not',
             "won't": 'will not', "shan't": 'shall not'}
    numbers = dict(zip(('one two three four five six seven eight nine ten eleven twelve '
                        'thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty').split(),
                       map(str, range(1, 21))))
    romans = dict(zip('i ii iii iv v vi vii viii ix x xi xii xiii xiv xv xvi xvii xviii xix xx xxi xxii xxiii xxiv'.split(),
                      map(str, range(1, 25))))
    for token in tokens(text):
        if expanded and expanded[-1] == 'chapter':
            token = romans.get(token, token)
        if token in forms:
            expanded.extend(forms[token].split())
        elif token.endswith("n't"):
            expanded.extend((token[:-3], 'not'))
        elif token.endswith("'ll"):
            expanded.extend((token[:-3], 'will'))
        elif token.endswith("'ve"):
            expanded.extend((token[:-3], 'have'))
        else:
            expanded.append(numbers.get(token, token))
    return expanded


MINIMUM_SENTENCE_ANCHOR_COVERAGE = .5


def alignment_words(words, *, normalize_oh=False, possessives=()):
    """Keep the same interval for compound forms split into two MFA words."""
    index = 0
    while index < len(words):
        word = words[index]
        if (index + 1 < len(words) and tokens(words[index + 1]['text']) == ['s']
                and word['text'].lower() + "'s" in possessives
                and 0 <= words[index + 1]['start'] - word['end'] <= .15):
            following = words[index + 1]
            yield dict(word, text=word['text'] + "'s", end=following['end'],
                       unknown=word.get('unknown', False) or following.get('unknown', False))
            index += 2
            continue
        # Older MFA runs may have been supplied the literal letters O-o-h by
        # reference correction. Join their intervals only when "oh" is wanted.
        if normalize_oh and tokens(word['text']) == ['o']:
            last = index + 1
            while last < len(words) and tokens(words[last]['text']) == ['o']:
                last += 1
            if last > index + 1 and last < len(words) and tokens(words[last]['text']) == ['h']:
                yield dict(word, text='oh', end=words[last]['end'],
                           unknown=any(w.get('unknown', False) for w in words[index:last + 1]))
                index = last + 1
                continue
        if index and tokens(words[index - 1]['text']) == ['chapter']:
            if (tokens(word['text']) == ['twenty'] and index + 1 < len(words)
                    and tokens(words[index + 1]['text']) in [['one'], ['two'], ['three'], ['four']]):
                following = words[index + 1]
                number = alignment_tokens('chapter ' + word['text'] + ' ' + following['text'])[1]
                yield dict(word, text=number, end=following['end'],
                           unknown=word.get('unknown', False) or following.get('unknown', False))
                index += 2
                continue
            chapter_number = alignment_tokens('chapter ' + word['text'])[1:]
            if len(chapter_number) == 1 and chapter_number[0].isdigit():
                word = dict(word, text=chapter_number[0])
        if (index + 1 < len(words) and
                (tokens(word['text']), tokens(words[index + 1]['text'])) in
                [(['saw'], ['horse']), (['woggle'], ['bug'])]):
            following = words[index + 1]
            yield dict(word, text=word['text'] + following['text'], end=following['end'],
                       unknown=word.get('unknown', False) or following.get('unknown', False))
            index += 2
        else:
            yield word
            index += 1


def index_phrases(phrases, words, *, minimum_sentence_coverage=None, chapter_number=None):
    """Locate sentences monotonically, estimating small gaps between anchors.

    MFA words are anchors, not an exact transcript requirement. Introductions
    outside those anchors are ignored. An unanchored sentence or a large drift
    remains unavailable rather than stretching a clip across unrelated speech.
    """
    from difflib import SequenceMatcher
    if minimum_sentence_coverage is None:
        minimum_sentence_coverage = MINIMUM_SENTENCE_ANCHOR_COVERAGE
    if not 0 < minimum_sentence_coverage <= 1:
        raise ValueError('Sentence anchor coverage must be greater than zero and at most one.')
    expected, spans, sentences = [], [], []
    sentence = 0
    chapter_heading_seen = False
    numbered_headings = {}
    for phrase_index, phrase in enumerate(phrases):
        start = len(expected)
        text = ' '.join(phrase.itertext())
        heading = alignment_tokens('chapter ' + text)
        standalone_heading = (
            phrase_index < 8
            and (phrase.get('type') == 'chapter_title'
                 or tokens(text)[:1] in (['chapter'], ['section']))
            and chapter_number is not None
            and (len(tokens(text)) == 1 and heading == ['chapter', str(chapter_number)]
                 or alignment_tokens(text) in (
                     ['chapter', str(chapter_number)], ['section', str(chapter_number)])))
        if standalone_heading:
            sentence += 1
            numbered_headings[start] = str(chapter_number)
        # Punctuation inside a quoted word is not a sentence boundary when
        # lowercase text continues the same construction: “Whoa!” means ...
        # Preserve it through splitting, then restore it before tokenizing.
        quote_continuations = {'.': '\ue001', '!': '\ue002', '?': '\ue003'}
        text = re.sub(r'([.!?])(["”’\']+)\s+(?=[a-z])',
                      lambda m: quote_continuations[m[1]] + m[2] + ' ', text)
        # Honor titles and initials as part of a sentence, not isolated
        # one-word sentences whose individual coverage might be zero.
        protected = re.sub(r'\b(?:Mr|Mrs|Ms|Dr|Prof|Sr|Jr|St|Gen)\.',
                           lambda m: m[0][:-1] + '\ue000', text, flags=re.IGNORECASE)
        protected = re.sub(r'\b[A-Z]\.', lambda m: m[0][:-1] + '\ue000', protected)
        # A title/heading ends at a blank line even without a full stop. Do
        # not include absent book headings in the first story sentence's score.
        for paragraph in re.split(r'(\n\s*\n)', protected):
            if re.fullmatch(r'\n\s*\n', paragraph):
                sentence += 1
                continue
            for part in re.split(r'''(?<=[.!?])["”’']*\s+''', paragraph.strip()):
                for punctuation, placeholder in quote_continuations.items():
                    part = part.replace(placeholder, punctuation)
                values = ([str(chapter_number)] if standalone_heading else
                          alignment_tokens(part.replace('\ue000', '.')))
                # Separate the first spoken chapter heading from preceding
                # book-title/author metadata, even when the source text only
                # has single line breaks between those title-page phrases.
                if (not chapter_heading_seen and phrase_index < 8
                        and values[:1] == ['chapter']):
                    if expected:
                        sentence += 1
                    chapter_heading_seen = True
                expected.extend(values)
                sentences.extend([sentence] * len(values))
                if re.search(r'''[.!?]["”’')]*$''', part.strip()):
                    sentence += 1
        if len(expected) > start:
            spans.append((phrase, start, len(expected), tokens(text)))
        if standalone_heading:
            sentence += 1
    actual, positions, times, unknown = [], [], [], []
    for index, word in enumerate(alignment_words(words, normalize_oh='oh' in expected,
                                                possessives={t for t in expected if t.endswith("'s")})):
        values = alignment_tokens(word['text'])
        weight = sum(len(value) for value in values)
        offset = 0
        for token in values:
            actual.append(token)
            unknown.append(word.get('unknown', False))
            positions.append(index)
            duration = word['end'] - word['start']
            times.append((word['start'] + duration * offset / weight,
                          word['start'] + duration * (offset + len(token)) / weight))
            offset += len(token)
    matches = {}
    sections = [(0, len(expected), 0, len(actual))]
    # A spoken chapter heading separates book metadata from this chapter's
    # narration. Otherwise an omitted book title can steal repeated heading
    # words ("The Marvelous ...") during the global sequence match.
    for phrase, begin, end, original in spans[:8]:
        if len(original) < 2 or original[0] != 'chapter':
            continue
        heading = expected[begin:begin + 2]
        candidates = [i for i in range(len(actual) - 1)
                      if actual[i:i + 2] == heading
                      and not (i and actual[i - 1] == 'end')
                      and not (i >= 2 and actual[i - 2:i] == ['end', 'of'])]
        if len(candidates) == 1:
            boundary = candidates[0]
            sections = [(0, begin, 0, boundary),
                        (begin, len(expected), boundary, len(actual))]
        break
    match_expected = [f'__heading_{i}__' if i in numbered_headings else token
                      for i, token in enumerate(expected)]
    for start, end, first, last in sections:
        for block in SequenceMatcher(None, match_expected[start:end], actual[first:last],
                                     autojunk=False).get_matching_blocks():
            for offset in range(block.size):
                matches[start + block.a + offset] = first + block.b + offset
    heading_matches = set()
    for position, number in numbered_headings.items():
        # Locate a heading beside the first independently matched story passage,
        # never by finding an arbitrary occurrence of "two" in the whole book.
        following = next(((begin, end) for _, begin, end, _ in spans
                          if begin > position and end - begin >= 3
                          and all(i in matches for i in range(begin, end))), None)
        if following is None:
            continue
        begin, end = following
        anchor = matches[begin]
        if any(matches[i + 1] != matches[i] + 1 for i in range(begin, min(end - 1, begin + 2))):
            continue
        candidates = []
        for i in range(anchor):
            if actual[i] != number or not 0 < times[i][1] - times[i][0] <= 2.5:
                continue
            if not .15 <= times[anchor][0] - times[i][1] <= 8:
                continue
            prefix = i > 0 and actual[i - 1] in {'chapter', 'section'}
            left = i - 1 if prefix else i
            if left and times[left][0] - times[left - 1][1] < .25:
                continue
            if i + 1 < len(times) and times[i + 1][0] - times[i][1] < .25:
                continue
            if unknown[i]:
                continue
            candidates.append(i)
        if len(candidates) == 1:
            matches[position] = candidates[0]
            heading_matches.add(position)
    variants = {}
    # Resolve spelling differences only at the single ordered word between
    # exact anchors. Never search elsewhere in the recording for a similar name.
    for i in range(1, len(expected) - 1):
        if i in matches or i - 1 not in matches or i + 1 not in matches:
            continue
        candidate = matches[i - 1] + 1
        if (candidate + 1 == matches[i + 1] and len(expected[i]) >= 3
                and len(actual[candidate]) >= 3
                and 0 <= times[candidate][0] - times[candidate - 1][1] <= 1
                and 0 <= times[candidate + 1][0] - times[candidate][1] <= 1
                and SequenceMatcher(None, expected[i], actual[candidate]).ratio() >= .8):
            matches[i] = candidate
            variants[i] = actual[candidate]
    # A small spelling error on the final spoken word has no following book
    # anchor for interpolation. Use its existing word interval only when the
    # preceding word matches and the immediately following sound is similar.
    final = len(expected) - 1
    # Printed "The End" may be absent. The story's last word still has a
    # trustworthy preceding anchor and must stop before closing announcements.
    if expected[-2:] == ['the', 'end']:
        final -= 2
    if final > 0 and final not in matches and final - 1 in matches:
        candidate = matches[final - 1] + 1
        if candidate < len(actual):
            gap = times[candidate][0] - times[candidate - 1][1]
            candidates = [(candidate, actual[candidate])]
            if (actual[candidate] in {'a', 'to'} and candidate + 1 < len(actual)
                    and 0 <= times[candidate + 1][0] - times[candidate][1] <= .2):
                candidates.append((candidate + 1, actual[candidate] + actual[candidate + 1]))
            last, heard = max(candidates, key=lambda item: SequenceMatcher(None, expected[final], item[1]).ratio())
            if (len(expected[final]) >= 4 and len(heard) >= 4
                    and actual[candidate] not in {'chapter', 'credits', 'recording', 'end'}
                    and 0 <= gap <= 1 and times[last][1] - times[candidate][0] <= 2.5
                    and SequenceMatcher(None, expected[final], heard).ratio() >= .7):
                matches[final] = candidate
                variants[final] = ' '.join(actual[candidate:last + 1])
                times[candidate] = times[candidate][0], times[last][1]
    located = [times[matches[i]] if i in matches else None for i in range(len(expected))]
    # A wholly missing sentence is not inferred merely because its neighbors match.
    sentence_counts = {}
    for i, group in enumerate(sentences):
        total, matched = sentence_counts.get(group, (0, 0))
        sentence_counts[group] = total + 1, matched + (i in matches)
    confident = {group for group, (total, matched) in sentence_counts.items()
                 if matched / total >= minimum_sentence_coverage}
    # A short missing interjection inside an otherwise anchored phrase must
    # not invalidate all its recorded sentences. Separate missing phrases
    # (for example an omitted narrator attribution) remain unavailable.
    for _, start, end, _ in spans:
        if sum(i in matches for i in range(start, end)) / (end - start) < minimum_sentence_coverage:
            continue
        for group in set(sentences[start:end]):
            total, matched = sentence_counts[group]
            if (matched == total or
                    (total <= 2 and all(start <= i < end for i, value in enumerate(sentences) if value == group)
                     and all(expected[i] in {'oh', 'ah', 'heh', 'ouch'}
                             for i in range(start, end) if sentences[i] == group))):
                confident.add(group)
    independent = {i for _, start, end, _ in spans
                   if all(j in matches for j in range(start, end)) for i in range(start, end)}
    # Interpolate only between nearby, ordered anchors, never into a preface or
    # beyond the last matched word. This also supplies shared phrase boundaries.
    anchors = sorted(matches)
    for left, right in zip(anchors, anchors[1:]):
        missing = right - left - 1
        if not missing or missing > 24:
            continue
        start, end = located[left][1], located[right][0]
        if any(sentences[i] not in confident for i in range(left + 1, right)):
            continue
        # ASR sometimes folds an unrecognized word into its neighbor's interval,
        # leaving no silence to interpolate. Share a bounded portion of those
        # adjacent intervals, keeping the resulting boundaries in order.
        if missing <= 3 and 0 <= end - start < missing * .04:
            start -= min(missing * .1, (located[left][1] - located[left][0]) * .35)
            end += min(missing * .1, (located[right][1] - located[right][0]) * .35)
        if not max(.025, missing * .025) <= end - start <= min(20, missing * 2.5):
            continue
        located[left] = located[left][0], start
        located[right] = end, located[right][1]
        weights = [max(1, len(expected[i])) for i in range(left + 1, right)]
        total, offset = sum(weights), 0
        for i, weight in zip(range(left + 1, right), weights):
            located[i] = (start + (end - start) * offset / total,
                          start + (end - start) * (offset + weight) / total)
            offset += weight
    result = {}
    for phrase, start, end, original in spans:
        mapped = [matches.get(i) for i in range(start, end)]
        record = {'tokens': original, 'spoken_tokens': expected[start:end],
                  'speaker': phrase.get('speaker', 'Narrator'),
                  'anchor_coverage': round(sum(i is not None for i in mapped) / len(mapped), 3),
                  'sentence_anchor_coverage': round(min(sentence_counts[sentences[i]][1] /
                      sentence_counts[sentences[i]][0] for i in range(start, end)), 3),
                  'minimum_sentence_anchor_coverage': minimum_sentence_coverage}
        boundaries = located[start:end]
        if not boundaries:
            continue
        elif any(sentences[i] not in confident and i not in independent for i in range(start, end)):
            record['error'] = 'Too few matching words to locate this sentence confidently.'
        elif None in boundaries:
            record['error'] = 'Passage boundary is outside the nearby matched narration.'
        else:
            begin, finish = boundaries[0][0], boundaries[-1][1]
            selected = [w for w in words if w['end'] > begin and w['start'] < finish]
            if (any(w.get('unknown') or w['end'] <= w['start'] for w in selected)
                    or not selected or len(selected) > max(8, len(mapped) * 2)
                    or not .025 * len(mapped) <= finish - begin <= max(5, len(mapped) * 2.5)):
                record['error'] = 'Recording drifts too far from the nearby sentence anchors.'
            else:
                exact = (not any(i in variants for i in range(start, end))
                         and None not in mapped and mapped == list(range(mapped[0], mapped[0] + len(mapped)))
                         and all(located[i] == times[matches[i]] for i in range(start, end)))
                record.update(start=begin, end=finish, match_type='exact' if exact else 'estimated',
                              anchor_coverage=round(sum(i is not None for i in mapped) / len(mapped), 3),
                              sentence_anchor_coverage=round(min(sentence_counts[sentences[i]][1] /
                                  sentence_counts[sentences[i]][0] for i in range(start, end)), 3),
                              recorded_text=' '.join(w['text'] for w in selected))
                if any(i in variants for i in range(start, end)):
                    record['matched_variants'] = [
                        {'expected': expected[i], 'recorded': variants[i]}
                        for i in range(start, end) if i in variants]
        if start in heading_matches and 'error' not in record:
            record['heading_match'] = {
                'method': 'chapter_number_before_story_anchor',
                'chapter': chapter_number,
                'window_seconds': 8,
            }
        result[phrase_key(phrase)] = record
    return result


def sources(chapter, character_tag=None):
    import const
    from artifact_editor.book.source import AUDIO_EXTENSIONS, excluded_characters
    root = Path(const.LIBRARY_DIR) / chapter.bookdir / 'source/audio'
    return sorted(p.name for p in root.iterdir() if p.is_dir()
                  and (character_tag is None or character_tag not in excluded_characters(p)) and any(
        f.is_file() and f.suffix.lower() in AUDIO_EXTENSIONS for f in p.iterdir())) if root.is_dir() else []


def reuse_title_author(manifests, title, author):
    """Fill missing book headings from the nearest earlier native recording.

    Keep the local result so regeneration can rebuild all dependencies without
    creating chains of borrowed clips or retaining a stale donor.
    """
    allowed = {tuple(tokens(value)) for value in (
        title, author, 'By ' + author, title + ' By', title + ' By ' + author, 'By')}
    available = {}
    for number, data in sorted(manifests.items()):
        for key, record in list(data['phrases'].items()):
            if 'reuse_from' in record:
                data['phrases'][key] = record.get('local_match', {
                    'tokens': record['tokens'], 'speaker': record.get('speaker', 'Narrator'),
                    'error': 'Earlier heading recording needs to be matched again.'})
        headings = []
        for key, record in list(data['phrases'].items())[:8]:
            text = tuple(record['tokens'])
            if text and text[0] == 'chapter':
                break
            if text in allowed:
                headings.append((key, record))
        # Borrow only from earlier native headings, not from another borrower.
        for key, record in headings:
            identity = data['voice'], tuple(record['tokens'])
            if record.get('error') and identity in available:
                donor, reference, source = available[identity]
                local = dict(record)
                data['phrases'][key] = {
                    'tokens': record['tokens'], 'speaker': record.get('speaker', 'Narrator'),
                    'start': source['start'], 'end': source['end'], 'match_type': 'reused',
                    'reuse_from': {'chapter': donor, **reference}, 'local_match': local,
                    'recorded_text': source.get('recorded_text', ' '.join(source['tokens'])),
                }
            elif record.get('error'):
                # Opening title/author text is book metadata. If this edition
                # never speaks it and no earlier native clip exists, retain
                # the extraction error for callers but keep it out of review.
                data['phrases'][key]['diagnostic'] = True
        native = [(key, record) for key, record in headings if 'error' not in record
                  and 'start' in record and 'end' in record]
        data['heading_clips'] = {}
        # Derive alternate phrase boundaries from the same opening narration.
        # For example, "Title" / "By Author" can supply "Title By" / "Author".
        if native and data.get('words'):
            begin, finish = native[0][1]['start'], native[-1][1]['end']
            ordered = all(a['end'] <= b['start'] + .001
                          for (_, a), (_, b) in zip(native, native[1:]))
            if ordered and 0 < finish - begin <= 25:
                import xml.etree.ElementTree as ET
                pool = [token for _, record in native for token in record['tokens']]
                window = [dict(w, start=max(begin, w['start']), end=min(finish, w['end']))
                          for w in data['words'] if w['end'] > begin and w['start'] < finish]
                for wanted in sorted(allowed):
                    offset = next((i for i in range(len(pool) - len(wanted) + 1)
                                   if tuple(pool[i:i + len(wanted)]) == wanted), None)
                    if offset is None or not wanted:
                        continue
                    phrases = []
                    for label, part in (('before', pool[:offset]), ('target', list(wanted)),
                                        ('after', pool[offset + len(wanted):])):
                        phrase = ET.Element('phrase', id=label)
                        phrase.text = ' '.join(part)
                        phrases.append(phrase)
                    clip = index_phrases(phrases, window)['target']
                    if 'error' not in clip:
                        clip_key = ' '.join(wanted)
                        data['heading_clips'][clip_key] = clip
                        available[data['voice'], wanted] = number, {'heading': clip_key}, clip
        # Prefer the original native clip over a derived equivalent.
        for key, record in native:
            available[data['voice'], tuple(record['tokens'])] = number, {'phrase': key}, record
    return manifests


def reuse_adjacent_headings(manifests, snapshots):
    """Recover a trailing display heading spoken in the next file's opening."""
    for number, data in sorted(manifests.items()):
        donor = manifests.get(number + 1)
        phrases = snapshots.get(number, {}).get('phrases', [])
        if not donor or donor.get('voice') != data.get('voice') or not phrases:
            continue
        heading = phrases[-1]
        text = heading.get('text', '')
        key = str(heading.get('id') or heading.get('index'))
        record = data['phrases'].get(key)
        wanted = tokens(text)
        # Restrict cross-file recovery to an explicit short display heading at
        # the text boundary. Never borrow a story sentence or search later files.
        if (not text.strip().isupper() or not text.endswith('\n\n') or not 2 <= len(wanted) <= 12
                or not record or not record.get('error') or record.get('tokens') != wanted
                or key != next(reversed(data['phrases']))):
            continue
        previous = list(data['phrases'].values())[-2:-1]
        if (not previous or previous[0].get('error') or previous[0].get('reuse_from')
                or not 0 <= data['duration'] - previous[0].get('end', -100) <= 30):
            continue
        # The adjacent file's opening must contain one exact, ordered occurrence.
        # Bound the window at the first story phrase after its chapter heading.
        opening_end = 60
        chapter_seen = False
        for native in list(donor['phrases'].values())[:8]:
            if native.get('tokens', [])[:1] == ['chapter']:
                chapter_seen = True
            elif chapter_seen and len(native.get('tokens', [])) >= 2 and native.get('start') is not None:
                opening_end = min(opening_end, native['start'])
                break
        words = [w for w in donor.get('words', []) if 0 <= w['start'] < w['end'] <= opening_end]
        matches = [words[i:i + len(wanted)] for i in range(len(words) - len(wanted) + 1)
                   if [tokens(w['text']) for w in words[i:i + len(wanted)]] == [[t] for t in wanted]]
        if len(matches) != 1:
            continue
        selected = matches[0]
        if (any(w.get('unknown') for w in selected) or selected[-1]['end'] - selected[0]['start'] > 10
                or any(a['end'] > b['start'] + .001 or b['start'] - a['end'] > 1.5
                       for a, b in zip(selected, selected[1:]))):
            continue
        clip_key = f'boundary:{number}:{key}'
        clip = dict(tokens=wanted, start=selected[0]['start'], end=selected[-1]['end'],
                    match_type='exact', recorded_text=' '.join(wanted), boundary_for=number,
                    anchor_coverage=1.0, sentence_anchor_coverage=1.0,
                    minimum_sentence_anchor_coverage=.5)
        donor.setdefault('heading_clips', {})[clip_key] = clip
        data['phrases'][key] = dict(clip, speaker=record.get('speaker', 'Narrator'), match_type='reused',
                                   local_match=dict(record),
                                   reuse_from=dict(chapter=number + 1, heading=clip_key, adjacent_heading=True))
    return manifests


def is_unspoken_book_heading(record, title, author):
    """Recognize title-page metadata that has no local or borrowed recording."""
    if record.get('reuse_from') or not record.get('error'):
        return False
    allowed = {tuple(tokens(value)) for value in (
        title, author, 'By ' + author, title + ' By', title + ' By ' + author, 'By')}
    return tuple(record.get('tokens', ())) in allowed


@lru_cache(maxsize=32)
def _load_manifest(path, modified, size):
    return json.loads(Path(path).read_text())


@lru_cache(maxsize=8)
def _retimed_phrases(path, modified, size, number, rows):
    """Adapt changed phrase boundaries without altering the reviewed manifest."""
    from xml.etree.ElementTree import Element

    data = _load_manifest(path, modified, size)
    saved = data['phrases']
    current = {key: tokens(text) for key, text, _ in rows}
    if len(current) != len(rows) or any(not words for words in current.values()):
        return None
    if list(current.items()) == [(key, rec['tokens']) for key, rec in saved.items()]:
        return None
    if any(rec.get('error') or rec.get('reuse_from') or rec.get('fallback_audio')
           for rec in saved.values()):
        return None
    if ([word for words in current.values() for word in words] !=
            [word for rec in saved.values() for word in rec['tokens']]):
        return None
    phrases = []
    for key, text, kind in rows:
        phrase = Element('phrase', id=key, type=kind)
        phrase.text = text
        phrases.append(phrase)
    return index_phrases(phrases, data['words'], chapter_number=number)


def matches_numbered_heading(chapter, phrase, record):
    """Reuse the reviewed number-only clip after removing a heading prefix."""
    number = str(chapter.number)
    return (
        phrase.get('section_type') == 'chapter_page'
        and tokens(phrase.get_text(' ')) == [number]
        and record.get('tokens') in (['chapter', number], ['section', number])
        and record.get('heading_match', {}).get('chapter') == chapter.number
        and not any(record.get(key) for key in ('error', 'reuse_from', 'fallback_audio'))
        and alignment_tokens(record.get('recorded_text', '')) == [number]
    )


def locate(chapter, phrase, voice):
    import const
    book = Path(const.LIBRARY_DIR) / chapter.bookdir
    if voice not in sources(chapter, phrase.get('speaker') or 'Narrator'):
        raise ValueError('Recorded voice source is unavailable or excluded for this character.')
    manifest = book / 'source/audio' / voice / 'alignment' / f'{int(chapter.number):04d}.json'
    if not manifest.exists():
        raise ValueError('Source recording has not been aligned for this chapter.')
    metadata = manifest.stat()
    data = _load_manifest(str(manifest), metadata.st_mtime_ns, metadata.st_size)
    records = data['phrases']
    if data.get('words') and hasattr(chapter, 'get_xml'):
        rows = tuple((phrase_key(p), p.get_text(' '), p.get('type', ''))
                     for p in chapter.get_xml().find_all('phrase'))
        records = _retimed_phrases(str(manifest), metadata.st_mtime_ns, metadata.st_size,
                                   int(chapter.number), rows) or records
    record = records.get(phrase_key(phrase))
    if record is None or (record.get('tokens') != tokens(phrase.get_text(' '))
                          and not matches_numbered_heading(chapter, phrase, record)):
        raise ValueError(f'Chapter {chapter.number}, phrase {phrase_key(phrase)}: '
                         'This phrase has changed or is absent from the source recording. Re-align the chapter.')
    if record.get('error'):
        raise ValueError(f"Chapter {chapter.number}, phrase {phrase_key(phrase)} "
                         f"({' '.join(record.get('tokens', []))}): {record['error']}")
    if 'reuse_from' in record:
        reference = record['reuse_from']
        number = int(reference['chapter'])
        adjacent = (reference.get('adjacent_heading') is True and number == int(chapter.number) + 1
                    and phrase_key(phrase) == next(reversed(data['phrases']))
                    and reference.get('heading') == f'boundary:{int(chapter.number)}:{phrase_key(phrase)}')
        if not (1 <= number < int(chapter.number) or adjacent):
            raise ValueError('Invalid chapter recording reference.')
        donor = manifest.parent / f'{number:04d}.json'
        if not donor.exists():
            raise ValueError('Earlier chapter recording alignment is unavailable.')
        metadata = donor.stat()
        previous = _load_manifest(str(donor), metadata.st_mtime_ns, metadata.st_size)
        borrowed = (previous.get('heading_clips', {}).get(reference['heading']) if 'heading' in reference
                    else previous['phrases'].get(str(reference['phrase'])))
        if (previous.get('voice') != voice or not borrowed or borrowed.get('error')
                or adjacent and borrowed.get('boundary_for') != int(chapter.number)
                or borrowed.get('reuse_from') or borrowed.get('tokens') != record['tokens']):
            raise ValueError('Earlier chapter heading has changed. Re-align the recordings.')
        data, record = previous, borrowed
    source = (book / data['audio']).resolve()
    if not source.is_relative_to((book / 'source/audio' / voice).resolve()):
        raise ValueError('Invalid source recording path.')
    stat = source.stat()
    if stat.st_size != data['audio_size'] or stat.st_mtime_ns != data['audio_mtime_ns']:
        if fingerprint(source) != data['audio_sha256']:
            raise ValueError('Source recording has changed. Re-align the chapter.')
    start, end = float(record['start']), float(record['end'])
    if not (math.isfinite(start) and math.isfinite(end) and 0 <= start < end <= data['duration']):
        raise ValueError('Invalid source recording timing.')
    if record.get('fallback_audio'):
        import wave
        assigned = record['fallback_audio']
        artifact = (book / assigned['path']).resolve()
        allowed = (book / 'source/audio' / voice / 'alignment/focused-retries').resolve()
        if not artifact.is_relative_to(allowed) or not artifact.is_file() or fingerprint(artifact) != assigned['sha256']:
            raise ValueError('Assigned gap audio is missing or changed. Retry the chapter gaps.')
        with wave.open(str(artifact), 'rb') as clip:
            duration = clip.getnframes() / clip.getframerate()
            if (clip.getnchannels(), clip.getsampwidth(), clip.getframerate()) != (1, 2, 24000):
                raise ValueError('Invalid assigned gap audio format.')
        start, end = float(assigned['start']), float(assigned['end'])
        if not (math.isfinite(start) and math.isfinite(end) and 0 <= start < end <= duration):
            raise ValueError('Invalid assigned gap audio timing.')
        return artifact, start, end
    return source, start, end


def word_offset(chapter, phrase, voice, word):
    """Return seconds into a recorded phrase, or None for an ambiguous match."""
    import const
    try:
        source, start, end = locate(chapter, phrase, voice)
        book = Path(const.LIBRARY_DIR) / chapter.bookdir
        path = book / 'source/audio' / voice / 'alignment' / f'{int(chapter.number):04d}.json'
        stat = path.stat()
        data = _load_manifest(str(path), stat.st_mtime_ns, stat.st_size)
        if source != (book / data['audio']).resolve():
            return None
        matched = [w for w in data.get('words', []) if w['end'] > start and w['start'] < end]
        words = phrase.get_text().split()
        if (len(matched) == len(words) and all(tokens(w['text']) == tokens(text)
                for w, text in zip(matched, words))):
            return matched[word]['start'] - start
    except (OSError, KeyError, ValueError):
        pass
    return None


def extract(chapter, phrase, wavfile, voice):
    source, start, end = locate(chapter, phrase, voice)
    destination = Path(wavfile)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as temporary:
        clip = Path(temporary) / 'clip.wav'
        subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-i', str(source),
                        '-ss', str(start), '-t', str(end - start), '-ar', '24000',
                        '-ac', '1', '-c:a', 'pcm_s16le', str(clip)], check=True)
        clip.replace(destination)
    destination.with_suffix('.pronunciation.txt').unlink(missing_ok=True)
    return str(destination)
