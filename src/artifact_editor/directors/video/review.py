"""Reviews against the script. They can put mistakes right, and can't take anything of the script's away.

A review never writes a direction itself. It says what is wrong, ``refusal`` decides whether that is something a review
may change, and the same writers that made the text make it again with the correction. The new text is kept only if it
has at least as much of the script's action as the old one.
"""
import re

from artifact_editor.images.script_shots import plain

from . import movement, notes, people, pictures, scene, script

NOTE_KINDS = ('contradiction',)  # Only in Video mode, where a review reads each person's note too.
KINDS = ('wrong_clothes', 'wrong_place', 'wrong_person', 'stray_thing', 'missing_action', 'out_of_order')
TOGETHER = 8  # Pictures to one question.
_CALMER = re.compile(r'\b(?:(?:be|is|are|stays?|remains?|keeps?|stands?|sits?|lies?|it|them|him|her|completely|perfectly) still(?! \w+ing)|'
                     r'still (?:shot|frame|image|camera|picture)|static|stationary|motionless|calm(?:er|ly)?|subtle|ambient|minimal|hold(?:s|ing)? (?:still|the shot|that|its|on)|freeze|unchanged|'
                     r'less (?:movement|motion|action)|no (?:movement|motion|camera)|instead of (?:moving|falling|performing))\b', re.I)


def _text(image, where):
    if where == 'note':
        return ' '.join(notes.of(image).values())
    return script.staged(image.get('animation_prompt', '')) if where == 'movement' else image.get('description', '')


def _flat(text):
    return ' '.join(re.findall(r'\w+', text.casefold()))


def refusal(image, fix):
    """Why a review may not make this change, or nothing if it may."""
    own = script.action(script.shot_of(image) or image)
    if fix['where'] == 'still' and script.is_shot(image):
        return 'The script says what this shot shows.'
    if fix['where'] == 'note':
        words = '' if fix['fix'].strip(' .').casefold() == 'nothing' else fix['fix']
        if notes.find(image, fix['wrong']) is None:
            return 'What it calls wrong isn’t in a note.'
        if script.kept(fix['wrong'], own)[0] >= .75:
            return 'What it calls wrong is the script’s own action.'
        if odd := script.strays(image, words) + script.absent(image, words):
            return f"It would add {', '.join(odd)}."
        return ''
    if not script.stillness(image) and (_CALMER.search(fix['fix']) or script.freezes(fix['fix'])):
        return 'It would hold back a shot the script has moving.'
    if fix['kind'] == 'missing_action':
        said = _text(image, 'movement')
        there = not script.kept(own, said)[1] and (script.stillness(image) or not script.freezes(said))
        return 'All of the action is there.' if there else ''
    if not _flat(fix['wrong']) or _flat(fix['wrong']) not in _flat(_text(image, fix['where'])):
        return 'What it calls wrong isn’t in the text.'
    if script.kept(fix['wrong'], own)[0] >= .75:
        return 'What it calls wrong is the script’s own action.'
    return ''


def _schema(numbers, noted=False):
    text = {'type': 'string', 'minLength': 1, 'maxLength': 300}
    return {'type': 'object', 'additionalProperties': False, 'required': ['mistakes'], 'properties': {
        'mistakes': {'type': 'array', 'maxItems': 2 * len(numbers), 'items': {
            'type': 'object', 'additionalProperties': False, 'required': ['picture', 'where', 'kind', 'wrong', 'fix'], 'properties': {
                'picture': {'type': 'string', 'enum': numbers}, 'where': {'type': 'string', 'enum': ['still', 'movement', *(['note'] if noted else [])]},
                'kind': {'type': 'string', 'enum': [*KINDS, *(NOTE_KINDS if noted else ())]}, 'wrong': text, 'fix': text}}}}}


def question(batch, noted=False):
    """What one review is asked about up to eight pictures of a scene."""
    scene, shots = script.scene_text(batch[0]), []
    for image in batch:
        shots.append('\n'.join([
            f"PICTURE {image['index']}" + (' (A VISUAL JOKE)' if image.get('script_gag') else ''),
            'SCRIPT:\n' + script.passage(image),
            *(['STILL: ' + image.get('description', '')] if script.continues(image) else []),
            *(_noted(image) if noted else []),
            'MOVEMENT: ' + ' '.join(_text(image, 'movement').split())]))
    return plain(batch[0], f"{pictures.wording('review')}{chr(10) * 2 + pictures.wording('review_notes') if noted else ''}\n\nTHE SCENE'S SCRIPT:\n{scene}\n\nSHOTS TO CHECK:\n\n" + '\n\n'.join(shots))


def _noted(image):
    seen = [f'{words}: {problem}' for _, words, problem, _ in notes.problems(image)]
    return [*notes.told(image), *(['STILL PROMPT: ' + ' '.join(image['prompt'].split())] if image.get('prompt') else []),
            *(['ALREADY NOTICED IN THE NOTES: ' + ' '.join(seen)] if seen else [])]


def _ask(prompt, schema):
    from artifact_editor import llm
    return llm.json_prompt(prompt, label='Video Director', max_output_tokens=4096, response_schema=schema)


def _batches(images):
    batch, scene = [], None
    for image in images:
        here = image.find_previous('scene')
        if batch and (here is not scene or len(batch) == TOGETHER):
            yield batch
            batch = []
        scene = here
        batch.append(image)
    if batch:
        yield batch


def find(batch, ask=None, noted=False):
    """Ask for the mistakes in some pictures. Returns each with why it was refused, or ''."""
    known = {image['index']: image for image in batch}
    answer = (ask or _ask)(question(batch, noted), _schema(list(known), noted))
    found = []
    for row in answer.get('mistakes', []) if isinstance(answer, dict) else []:
        if (isinstance(row, dict) and str(row.get('picture')) in known and row.get('where') in ('still', 'movement', *(['note'] if noted else []))
                and row.get('kind') in KINDS + NOTE_KINDS and all(isinstance(row.get(key), str) for key in ('wrong', 'fix'))):
            image = known[str(row['picture'])]
            if row['where'] == 'still' and (script.is_shot(image) or _flat(row['wrong']) not in _flat(_text(image, 'still'))
                                            and _flat(row['wrong']) in _flat(_text(image, 'movement'))):
                row = {**row, 'where': 'movement'}  # A right correction, filed under the wrong text.
            found.append({**row, 'refused': refusal(image, row)})
    seen = {(row['picture'], row['kind']) for row in found}
    for image in batch:  # What the code can see for itself doesn't wait for the model to notice.
        if (problem := script.lost(image, image.get('animation_prompt', ''))) and (image['index'], 'missing_action') not in seen:
            found.append({'picture': image['index'], 'where': 'movement', 'kind': 'missing_action', 'wrong': problem,
                          'fix': f'The clip performs all of this: {script.action(image)}', 'refused': ''})
        for tag, words, problem, instead in notes.problems(image) if noted else ():
            mine = [row for row in found if str(row['picture']) == image['index'] and row['where'] == 'note' and not row['refused']]
            if instead is not None:  # Code knows the answer, whatever the model suggested about the same words.
                found = [row for row in found if row not in mine or _flat(words) not in _flat(row['wrong']) and _flat(row['wrong']) not in _flat(words)]
            elif mine:
                continue
            found.append({'picture': image['index'], 'where': 'note', 'kind': 'contradiction', 'wrong': words, 'fix': instead or 'nothing',
                          'refused': '', 'why': problem})
    return found


def _notes_right(image, fixes):
    """Put the notes right, and drop a still prompt that names somebody who isn't there. Returns whether anything changed."""
    changed = False
    for row in fixes:
        if row['where'] == 'note':
            changed |= notes.change(image, row['wrong'], '' if row['fix'].strip(' .').casefold() == 'nothing' else row['fix'])
    if notes.strangers(image):
        image.attrs.pop('prompt', None)
        changed = True
    return changed


def before_drawing(chapter, images, progress=None, *, ask=None, write=None):
    """The look over what is about to be drawn, for pictures nobody has reviewed as they are now."""
    waiting = [image for image in images if script.scripted(image) and not image.get('source_image')]
    scene.settle(chapter, waiting, progress, ask=ask)
    for image in waiting:
        if not image.get('prompt'):
            _prompt(chapter, image)
    waiting = [image for image in waiting if image.get('still_reviewed') != notes.signature(image)]
    batches = list(_batches(waiting))
    for number, batch in enumerate(batches):
        if progress:
            progress(100 * number / len(batches), f"First director · checking the notes of Image {', '.join(image['index'] for image in batch)}")
        found = find(batch, ask, noted=True)
        for image in batch:
            fixes = [row for row in found if str(row['picture']) == image['index'] and row['where'] == 'note' and not row['refused']]
            if _notes_right(image, fixes):
                if fixes and image.get('animation_prompt'):
                    _movement_again(chapter, image, fixes, write)
                _prompt(chapter, image)
            image['still_reviewed'] = notes.signature(image)
            chapter.save_image(image)
    unknown = [image for image in images if script.scripted(image) and script.cast(image) and not image.get('source_image')
               and people.hands(image) is None]
    for batch in _batches(unknown):  # After the notes were put right, because hands are read from them.
        if progress:
            progress(99, f"First director · what is held in Image {', '.join(image['index'] for image in batch)}")
        people.ask_hands(batch, ask or _ask)
        for image in batch:
            chapter.save_image(image)


def _movement_again(chapter, image, fixes, write):
    """The clip's direction was written from the old note. Keep the new one unless it loses some of the script."""
    before = image['animation_prompt']
    image['script_correction'] = _said(fixes)
    (write or movement.write)(chapter, image, draft=True)
    if movement.worth(image, image['animation_prompt']) < movement.worth(image, before):
        image['animation_prompt'] = before


def _said(fixes):
    return ' '.join(f"{row.get('why') or row['fix']} (Now it has: {row['wrong']})" for row in fixes)


def correct(chapter, image, fixes, *, write=None, complete=None):
    """Write a picture again with its corrections, and keep it only if nothing of the script is lost."""
    _notes_right(image, fixes)  # These stay, even if the rewriting below is turned down.
    before = dict(image.attrs)
    fix = _said(fixes)
    if any(row['where'] == 'still' for row in fixes):
        (complete or pictures.complete)(chapter, image, again=True, fix=fix)
    image['script_correction'] = fix
    (write or movement.write)(chapter, image, draft=True)
    old, new = (movement.worth(image, attrs.get('animation_prompt', '')) for attrs in (before, image.attrs))
    if new < old:
        image.attrs.clear()
        image.attrs.update(before)
        return any(row['where'] == 'note' for row in fixes)
    return True


def _redraw(chapter, image, before):
    """A picture or clip that was already made no longer fits. The rebuild that follows makes it again."""
    if not before.get('src'):
        return
    import uuid
    from artifact_editor.chapter import director_media
    with director_media._lock(chapter):
        path = director_media._path(chapter)
        state = director_media._read(path)
        old = state.setdefault('pending', {}).get(str(image['index']), {})
        state['pending'][str(image['index'])] = {
            'image': bool(old.get('image')) or any(before.get(key) != image.get(key) for key in (
                'description', *(f'{tag}_action' for tag in script.cast(image)))),
            'animation': image.get('do_not_animate') != '1', 'revision': uuid.uuid4().hex}
        director_media._write(path, state)


def run(chapter, state, save, rounds, progress, *, ask=None, write=None, complete=None):
    """Review every picture, then only what changed, until a round finds nothing to change. ``state`` survives a pause."""
    from artifact_editor import presentation
    noted = presentation.is_video(chapter)
    state.setdefault('round', 1)
    state.setdefault('done', [])
    state.setdefault('found', [])
    state.setdefault('changed', [])
    while state['round'] <= rounds:
        images = [image for image in chapter.images() if script.scripted(image)
                  and (state['round'] == 1 or image['index'] in state['check'])]
        batches = list(_batches(images))
        for number, batch in enumerate(batches):
            name = batch[0]['index']
            if name in state['done']:
                continue
            progress(100 * (state['round'] - 1 + number / len(batches)) / rounds,
                     f"Video Director · review {state['round']} · pictures {name}–{batch[-1]['index']}")
            found = find(batch, ask, noted)
            for image in batch:
                fixes = [row for row in found if str(row['picture']) == image['index'] and not row['refused']]
                if not fixes:
                    continue
                before = dict(image.attrs)
                if correct(chapter, image, fixes, write=write, complete=complete):
                    _redraw(chapter, image, before)
                    if 'prompt' not in image.attrs:
                        _prompt(chapter, image)
                    chapter.save_image(image)
                    state['changed'].append(image['index'])
                else:
                    for row in fixes:
                        row['refused'] = 'Written again, it had less of the script’s action, so it stayed as it was.'
            for image in batch if noted else ():
                if notes.strangers(image) or not image.get('prompt'):
                    _prompt(chapter, image)
                image['still_reviewed'] = notes.signature(image)
                chapter.save_image(image)
            state['found'] += [{**row, 'round': state['round']} for row in found]
            state['done'].append(name)
            save()
        if not state['changed']:
            break
        state.update(round=state['round'] + 1, done=[], check=state['changed'], changed=[])
        save()
    state['finished'] = True
    save()
    progress(100, told(state))
    return state


def _prompt(chapter, image):
    from artifact_editor.characters import characters
    from artifact_editor.images.images import build_replacement_prompt
    from artifact_editor.props.props import get_all_props
    build_replacement_prompt(characters.get_book_catalog(chapter), image, all_props=get_all_props(chapter))


def told(state):
    """What a review did, in a line."""
    fixed = len({(row['round'], row['picture']) for row in state['found'] if not row['refused']})
    left = sum(bool(row['refused']) for row in state['found'])
    return (f"Video Director: {fixed or 'no'} picture{'' if fixed == 1 else 's'} put right"
            + (f", {left} suggestion{'' if left == 1 else 's'} turned down to keep the script" if left else '') + '.')
