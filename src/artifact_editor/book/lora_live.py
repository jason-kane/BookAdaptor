"""Read-only LoRA snapshots shared by HTTP bootstrap and WebSocket updates."""
import json
import re
import time
from urllib.parse import quote, urlencode
from pathlib import Path


def wizard_snapshot(book, draft_id):
    from . import lora_wizard, lora_training
    draft = lora_wizard.load(book, draft_id)
    return {'kind': 'lora_draft', 'id': draft['id'], 'status': draft['status'],
            'name': draft['name'], 'error': draft.get('error'),
            'caption_state': draft.get('caption_state'), 'caption_error': draft.get('caption_error'),
            'caption_job_id': draft.get('caption_job_id'),
            'progress': lora_training.training_progress(lora_wizard.directory(book, draft_id)),
            'images': [{'id': item['id'], 'caption': item.get('caption', ''),
                        'ready': bool(item.get('caption_generated'))} for item in draft['images']]}


def training_output(chapter, tag):
    """Return the latest submitted training log for this character."""
    import const
    root = Path(const.LIBRARY_DIR) / chapter.bookdir / 'lora_training'
    drafts = []
    for path in root.glob('*/draft.json'):
        try:
            draft = json.loads(path.read_text())
            if draft.get('character_tag') == tag and draft.get('queued_at'):
                drafts.append((draft['queued_at'], path.parent, draft))
        except (OSError, ValueError, TypeError):
            continue
    if not drafts:
        return {'state': 'idle', 'output': ''}
    _, folder, draft = max(drafts, key=lambda item: item[0])
    try:
        with (folder / 'training.log').open('rb') as log:
            log.seek(0, 2)
            log.seek(max(0, log.tell() - 65536))
            output = log.read().decode('utf-8', errors='replace')
    except OSError:
        output = ''
    output = re.sub(r'\x1b\[[0-9;?]*[ -/]*[@-~]', '', output).replace('\r', '\n')
    return {'id': draft['id'], 'state': draft['status'], 'output': output,
            'error': draft.get('error')}


def character_snapshot(chapter, tag):
    from artifact_editor.characters import characters, lora_dataset, reference_sheets
    character = characters.get_book_character(chapter, tag)
    if character is None:
        raise ValueError('Unknown character.')
    book_url = '/library/' + quote(chapter.author.name, safe='') + '/' + quote(chapter.title, safe='')
    base = f'{book_url}/{chapter.number}/{quote(chapter.language, safe="")}/characters/{quote(tag, safe="")}'
    status = lora_dataset.job(chapter, tag) if lora_dataset.configured(character) else {'state': 'idle'}
    from artifact_editor.cache import r
    caption_lock = f'character-lora-caption-missing:{chapter.bookdir}/{tag}'
    status['caption_all_running'] = bool(r.exists(caption_lock))
    status.update(kind='character_lora', size=lora_dataset.size(character), configured=lora_dataset.configured(character))
    captions = lora_dataset.captions(chapter, tag, character)
    status['images'] = [{'filename': filename, 'url': book_url + '/loras/source?' + urlencode({'file': filename}),
                         'delete_url': base + '/lora/images/' + quote(filename, safe='/'),
                         'caption': captions.get(filename, '')}
                        for filename in lora_dataset.images(chapter, tag, character)]
    status['sheet_status'] = reference_sheets.current_status(chapter, character)
    def version(field):
        # A regenerated sheet keeps its path and adapter, so the file time busts caches.
        import const
        try:
            return (Path(const.LIBRARY_DIR) / chapter.bookdir / character[field]).stat().st_mtime_ns
        except OSError:
            return character.get('minimax_reference_sheet_lora', '')
    if character.get('minimax_reference_sheet'):
        status['sheet_url'] = base + '/minimax-reference.png?' + urlencode({'v': version('minimax_reference_sheet')})
    if character.get('minimax_portrait_sheet'):
        status['portrait_url'] = base + '/minimax-reference.png?' + urlencode({'portrait': 1, 'v': version('minimax_portrait_sheet')})
    return status


def stream(ws, client, author, title, snapshot, *, refresh_interval=None):
    """Push initially, then only after matching durable-state/worker events."""
    from simple_websocket import ConnectionClosed
    pubsub = client.pubsub()
    previous = None
    def send(force=False):
        nonlocal previous
        current = json.dumps(snapshot(), sort_keys=True)
        if force or current != previous:
            ws.send(current)
            previous = current
    try:
        pubsub.subscribe('lora_training_events', 'styler_sample_events', 'video_render_events', 'character_lora_events')
        send()
        next_refresh = time.monotonic() + (refresh_interval or 0)
        while True:
            request = ws.receive(timeout=0.1)
            if request:
                send(force=True)
            if refresh_interval and time.monotonic() >= next_refresh:
                send()
                next_refresh = time.monotonic() + refresh_interval
            event = pubsub.get_message(ignore_subscribe_messages=True, timeout=0.1)
            if not event or event.get('type') != 'message':
                continue
            try:
                data = json.loads(event['data'])
            except (ValueError, TypeError):
                continue
            if (data.get('state') in ('worker_ready', 'queue_changed')
                    or (data.get('author') == author and data.get('title') == title)
                    or str(data.get('bookdir', '')).strip('/') == f'{author}/{title}'):
                send()
    except ConnectionClosed:
        pass
    finally:
        pubsub.close()
        client.close()
