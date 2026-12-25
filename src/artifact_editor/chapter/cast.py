"""Prepare book-owned character adapters and reference sheets before One Shot media."""
import json
from pathlib import Path
from time import monotonic


def targets(chapter):
    from artifact_editor.characters.appearance_counts import appearance_counts, character_is_visible
    from artifact_editor.characters.characters import get_book_catalog

    counts = appearance_counts(chapter)
    return [(tag, character.get('name', tag)) for tag, character in get_book_catalog(chapter).items()
            if counts.get(tag, {}).get('visual') and
            character_is_visible(chapter, character, counts=counts)]


def _wait(snapshot, report):
    """Wake on worker events and recover lost notifications from durable state."""
    from artifact_editor.cache import r
    from task_queue import VIDEO_EVENTS

    previous = None
    changed = monotonic()
    with r.pubsub(ignore_subscribe_messages=True) as events:
        events.subscribe(VIDEO_EVENTS, 'lora_training_events')
        while True:
            status = snapshot()
            state = status.get('state')
            if state in ('complete', 'completed'):
                return
            message = status.get('message') or state
            if state not in ('queued', 'preparing', 'clearing_vram', 'waiting_for_gpu', 'running', 'training'):
                raise RuntimeError(message or 'Worker job is missing. Resume One Shot to retry.')
            current = (float(status.get('percent') or 0), message)
            if previous != current:
                previous = current
                changed = monotonic()
                report(*current)
            elif monotonic() - changed > 7200:
                raise RuntimeError(f'No Cast progress for two hours during {message}. Check the GPU queue.')
            events.get_message(timeout=5)


def _train(chapter, tag, report):
    from artifact_editor.characters import characters, lora_dataset, references, character_training
    from artifact_editor.characters.text_description import reference_description

    report(1, 'Preparing identity reference')
    references.ensure_character_reference(chapter, tag)
    character = characters.get_book_character(chapter, tag)
    if not reference_description(character) and not character.get('visual_design'):
        characters.generate_description(chapter, tag, only_missing=True)
        character = characters.get_book_character(chapter, tag)
    if not reference_description(character):
        raise ValueError('Enter a description or enable the visual design on the Characters tab.')
    if not lora_dataset.configured(character):
        character = characters.update_book_character(chapter, tag, {
            'attributes': {'krea2_lora_size': lora_dataset.size(character)}})
    fill = lora_dataset.ensure(chapter, tag, retry=True)
    if fill.get('state') != 'complete':
        _wait(lambda: lora_dataset.job(chapter, tag), lambda p, m: report(4 + .36 * p, m))
    images = lora_dataset.images(chapter, tag, character)
    for index, filename in enumerate(images):
        character = characters.get_book_character(chapter, tag)
        if not lora_dataset.captions(chapter, tag, character).get(filename):
            report(40 + 15 * index / len(images), f'Captioning image {index + 1}/{len(images)}')
            character_training.generate_caption(chapter, tag, character, filename)
            lora_dataset.notify(chapter, tag)
    report(55, 'Submitting LoRA training')
    return character_training.train_character(chapter, tag, characters.get_book_character(chapter, tag))


def _prepare(chapter, tag, report):
    import const
    from artifact_editor.book import lora_training, lora_wizard
    from artifact_editor.cache import r
    from artifact_editor.characters import characters, character_training, reference_sheets

    root = Path(const.LIBRARY_DIR) / chapter.bookdir
    character = characters.get_book_character(chapter, tag)
    adapter = character.get('krea2_lora')
    drafts = []
    for path in (root / 'lora_training').glob('*/draft.json'):
        try:
            draft = json.loads(path.read_text())
        except (FileNotFoundError, ValueError):
            continue
        if draft.get('character_tag') == tag and draft.get('model') == 'krea2':
            drafts.append(draft)
    active = next((d for d in drafts if d['status'] in lora_training.ACTIVE), None)
    if not adapter and not active:
        from artifact_editor.characters.adapters import owned
        available = {item['filename'] for item in owned(chapter, tag)}
        completed = [d for d in drafts if d.get('filename') in available and d['status'] == 'complete']
        if completed:
            adapter = max(completed, key=lambda d: d.get('completed_at', 0))['filename']
            characters.update_book_character(chapter, tag, {'attributes': {'krea2_lora': adapter}})
    if adapter:
        draft = next((d for d in drafts if d.get('filename') == adapter), None)
        if not draft or not (Path(const.LORA_DIR) / adapter).is_file():
            raise ValueError('Selected LoRA or its training draft is missing. Check Choose LoRA.')
    else:
        if active:
            draft = (active if active['status'] == 'training' else
                     character_training.submit_training(chapter, active['id']))
        else:
            draft = _train(chapter, tag, report)

        def training_status():
            current = lora_wizard.load(chapter, draft['id'])
            status = current['status']
            if status == 'training':
                return dict(lora_training.training_progress(lora_wizard.directory(chapter, draft['id'])),
                            state=status)
            return dict(state=status, message=current.get('error') or f'LoRA training · {status}')

        _wait(training_status, lambda p, m: report(56 + .34 * p, m))

    # The trainer queues the sheet while holding this lock. Adopt that job on
    # resume and only request a new one for a missing or failed sheet.
    report(90, 'Preparing character sheet')
    with lora_training.locked(chapter, draft['id']):
        draft = lora_wizard.load(chapter, draft['id'])
        job_id = reference_sheets.queue_sheet(chapter, draft)
        lora_wizard.save(chapter, draft)
    if draft.get('minimax_sheet_state') != 'complete':
        _wait(lambda: r.hgetall(f'video_job:{job_id}'), lambda p, m: report(91 + .08 * p, m))
        draft = lora_wizard.load(chapter, draft['id'])
    current = characters.get_book_character(chapter, tag)
    sheet = Path(draft.get('minimax_sheet_path') or '')
    if current.get('krea2_lora') != draft['filename'] or not (root / sheet).is_file():
        raise ValueError('Character sheet does not match the selected LoRA. Check Choose LoRA.')
    # Selecting an older adapter may leave the previous adapter's sheet attached.
    if (current.get('minimax_reference_sheet_lora') != draft['filename'] or
            current.get('minimax_reference_sheet') != str(sheet)):
        portrait = sheet.with_name('portrait.png')
        characters.update_book_character(chapter, tag, {'attributes': {
            'minimax_reference_sheet_lora': draft['filename'], 'minimax_reference_sheet': str(sheet),
            'minimax_portrait_sheet': str(portrait) if (root / portrait).is_file() else ''}})


def prepare(chapter, progress):
    cast = targets(chapter)
    for index, (tag, name) in enumerate(cast):
        def report(percent, message):
            progress((index * 100 + percent) / len(cast), f'{name} ({index + 1}/{len(cast)}) · {message}')

        try:
            _prepare(chapter, tag, report)
        except Exception as exc:
            raise RuntimeError(f'Cast · {name} · {exc}') from exc
        report(100, 'LoRA and character sheet ready')
    if not cast:
        progress(100, 'No visible characters in the scene list')
