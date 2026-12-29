"""Convert an episode's screenplay into BookAdaptor's editable timeline."""
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re

from bs4 import BeautifulSoup

from . import script

# 1 had no marks on pauses, no script names, and a whole line to a phrase. 2 didn't say which pictures are shots.
LAYOUT = 3
LONGEST, SHORTEST = 16, 3  # Words in a phrase. Sixteen take about 6 seconds, and a picture moves for at most 8.
_BREAKS = (re.compile(r'(?<=[.!?…])[”’"\')]*\s+'), re.compile(r'(?<=[;:—–])[”’"\')]*\s+'), re.compile(r'(?<=,)[”’"\')]*\s+'))
_NOT_AN_END = re.compile(r'(?:\b(?:Mr|Mrs|Ms|Dr|St|Prof|No|vs)|\b[A-Z])\.$')


def phrases_of(text):
    """Split a long line where a speaker would breathe. The words and their order never change."""
    if len(text.split()) <= LONGEST:
        return [text]
    for pattern in _BREAKS:
        cuts = []
        for found in pattern.finditer(text):
            before, after = text[:found.end()].rstrip(), text[found.end():]
            if (_NOT_AN_END.search(before) or len(before.split()) < SHORTEST or len(after.split()) < SHORTEST):
                continue
            cuts.append((abs(len(before.split()) - len(after.split())), before, after))
        if cuts:
            _, before, after = min(cuts, key=lambda cut: cut[0])
            return [*phrases_of(before), *phrases_of(after)]
    return [text]  # There is no natural place, so it stays whole.


def short_names(passages, speakers, shown):
    """Map each character's full name to what this episode calls them.

    ``shown`` has the name each tag goes by in the book. If the full name is anywhere in the episode, it isn't
    a secret there and nothing is mapped.
    """
    everything = '\n'.join(script.readable(draft.script) for _, _, draft in passages).casefold()
    names = {}
    for tag in dict.fromkeys(speakers.values()):
        full, used = shown.get(tag, tag), [name for name, found in speakers.items() if found == tag]
        if full.casefold() in everything or full in used:
            continue
        names[full] = names[tag] = min(used, key=len)
    return names


def timeline(passages, speakers, fps, names=None):
    document = BeautifulSoup('<chapter/>', 'xml')
    indexes = Counter()

    def add(parent, kind, **attrs):
        tag = document.new_tag(kind, attrs={'index': str(indexes[kind]), **attrs})
        indexes[kind] += 1
        parent.append(tag)
        return tag

    def pause(paragraph, seconds):
        # Keep each silence within the timeline editor's supported range.
        for start in range(0, seconds, 5):
            duration = min(5, seconds - start)
            add(paragraph, 'silence', duration=f'{duration:.3f}', frames=str(round(duration * fps)), script_pause='1')

    for passage, _, draft in passages:
        written = draft.script
        heading = written['heading']
        paragraph = add(document.chapter, 'paragraph', section_type='chapter_text', typesetting_method='plain')
        setting = written['set'] or heading['place']
        add(paragraph, 'scene', description=setting, tod=heading['time'], script_scene=passage.key,
            **({'script_names': json.dumps(names, ensure_ascii=False)} if names else {}), script_heading=script.slug(written), script_props=json.dumps(written['props'], ensure_ascii=False),
            **{f'lighting_{name}': value for name, value in written['light'].items()})
        wardrobe = {speakers[row['name']]: row['clothes'] for row in written['wears']}
        rows = written['elements']
        first_media = next((row['kind'] for row in rows if row['kind'] != 'sound'), None)
        if first_media != 'action':
            add(paragraph, 'image', description=setting, camera='establishing_shot', script_see=setting)
        for row in rows:
            kind = row['kind']
            if kind == 'line':
                for wording in phrases_of(row['text']):
                    add(paragraph, 'phrase', **said(row, speakers)).string = wording
            elif kind == 'action':
                cast = {speakers[person['name']]: person for person in row['who']}
                attrs = {'script_see': row['see'], **({'script_gag': '1'} if row['gag'] else {})}
                for tag, person in cast.items():
                    attrs[f'{tag}_action'] = person['doing']
                    attrs[f'{tag}_pose'] = person['pose']
                    if wardrobe.get(tag):
                        attrs[f'{tag}_description'] = wardrobe[tag]
                add(paragraph, 'image', description=row['see'], camera=row['framing'],
                    scene_characters=','.join(cast), **attrs)
                pause(paragraph, row['seconds'])
            elif kind == 'pause':
                pause(paragraph, row['seconds'])
            else:
                add(paragraph, 'sound', script_sound='1', requested_description=row['see'], start='0', stop='0',
                    blocking='0', duration='0', frames='0')
    return document


def said(row, speakers):
    """How a line of the script is marked on its phrases."""
    tag = speakers[row['speaker']]
    return {'speaker': tag, 'speaker_source': 'manual', 'script_speaker': tag, 'script_mode': row['mode'],
            'script_delivery': row['delivery']}


def cast(chapter, passages, *, create=True):
    """Return each script name's character in the book, and the name every one of those goes by there.

    With ``create`` off nothing is saved: a character the book doesn't have yet gets the tag it would be given.
    """
    from artifact_editor.characters import characters

    names = dict.fromkeys(name for _, _, draft in passages for name in names_in(draft.script))
    catalog = dict(characters.get_book_catalog(chapter))
    tags = {}
    for name in names:
        tag = characters.resolve_character_tag(catalog, name)
        if tag is None:
            tag = characters.create_book_character(chapter, name).tag if create else characters.name_to_tag(name)
            catalog[tag] = {'name': name}
        tags[name] = tag
    return tags, {tag: catalog[tag].get('name') or tag for tag in tags.values()}


def names_in(written):
    for row in written['wears']:
        yield row['name']
    for row in written['elements']:
        if row['kind'] == 'line':
            yield row['speaker']
        elif row['kind'] == 'action':
            for person in row['who']:
                yield person['name']


def write(chapter, passages, text):
    import const
    from artifact_editor.author.profile import write_json
    from artifact_editor.book.pages import prepare_sections, sections_path
    from artifact_editor.chapter.import_state import remember_split
    from artifact_editor.chapter.phrase_boundaries import apply_projection
    from artifact_editor.chapter.timeline import update_image_frames
    from artifact_editor.chapter.workflow import complete_step

    # The application registers a new book and chapter when it opens its timeline.
    chapter.get_xml()
    speakers, shown = cast(chapter, passages)
    document = timeline(passages, speakers, const.FPS, short_names(passages, speakers, shown))
    sections = prepare_sections(chapter, sections=[
        {'section_type': 'chapter_text', 'typesetting_method': 'plain', 'ops': [{'insert': text}]},
    ])
    apply_projection(document, sections)
    update_image_frames(document)
    for paragraph in document.find_all('paragraph'):
        folder = Path(const.LIBRARY_DIR) / chapter.get_paragraph_dir(int(paragraph['index']))
        folder.mkdir(parents=True, exist_ok=True)
    chapter.save_txt(text)
    write_json(sections_path(chapter), sections)
    chapter.replace_content(document)
    fingerprint = sha256(json.dumps(sections, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    remember_split(chapter, fingerprint)
    complete_step(chapter, 'chapter_split_phrases')


# Before anything is written

def preview(chapter, passages, rate):
    """What the book would get, scene by scene, with times worked out at ``rate`` words a minute. Saves nothing."""
    from artifact_editor.characters import characters
    from artifact_editor.chapter.timeline import image_stream, image_timings
    import const

    speakers, shown = cast(chapter, passages, create=False)
    known = characters.get_book_catalog(chapter)
    document = timeline(passages, speakers, const.FPS, short_names(passages, speakers, shown))
    for phrase in document.find_all('phrase'):
        seconds = len(phrase.get_text().split()) / rate * 60
        phrase.attrs.update(duration=str(seconds), frames=str(round(seconds * const.FPS)))
    timings, scenes, shot = image_timings(document), [], None
    called = {tag: min((name for name, found in speakers.items() if found == tag), key=len) for tag in speakers.values()}
    for tag in document.find_all('scene'):
        scenes.append({'heading': tag['script_heading'], 'shots': [], 'key': tag['script_scene']})
    where = {scene['key']: scene for scene in scenes}
    for tag in image_stream(document):
        if tag.name == 'image':
            timing = timings.get(tag['index'], {})
            shot = {'see': tag['description'], 'framing': script.words_of(tag['camera']), 'rows': [],
                    'seconds': float(timing.get('duration', 0)), 'long': bool(timing.get('exceeds_animation_duration'))}
            where[tag.find_previous('scene')['script_scene']]['shots'].append(shot)
        elif shot is None:
            continue
        elif tag.name == 'phrase':
            shot['rows'].append({'kind': 'line', 'who': called[tag['speaker']], 'text': tag.get_text(),
                                 'how': '' if tag['script_mode'] == 'on_screen' else script.MODES[tag['script_mode']]})
        elif tag.name == 'silence':
            if shot['rows'] and shot['rows'][-1]['kind'] == 'pause':
                shot['rows'][-1]['seconds'] += float(tag['duration'])
            else:
                shot['rows'].append({'kind': 'pause', 'seconds': float(tag['duration'])})
        else:
            shot['rows'].append({'kind': 'sound', 'text': tag['requested_description']})
    shots = [shot for scene in scenes for shot in scene['shots']]
    return {'scenes': scenes, 'pictures': len(shots), 'phrases': len(document.find_all('phrase')),
            'lines': sum(row['kind'] == 'line' for _, _, draft in passages for row in draft.script['elements']),
            'sounds': len(document.find_all('sound')), 'long': sum(shot['long'] for shot in shots),
            'pauses': sum(float(tag['duration']) for tag in document.find_all('silence')),
            'seconds': sum(shot['seconds'] for shot in shots),
            'voices': [{'name': called[tag], 'book': shown[tag], 'new': tag not in known} for tag in shown]}
