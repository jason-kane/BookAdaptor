"""Completed Krea 2 character adapters: samples and removal of obsolete ones."""
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
import shutil


def _book_root(chapter):
    import const
    return Path(const.LIBRARY_DIR) / chapter.bookdir


def sheet_folder(chapter, tag, filename):
    """The MiniMax sheet folder rendered with this adapter (see reference_sheets.generate)."""
    return (_book_root(chapter) / 'characters' / 'minimax'
            / hashlib.sha256(tag.encode()).hexdigest()[:24]
            / hashlib.sha256(filename.encode()).hexdigest()[:24])


def _drafts(chapter, tag, filename=None):
    for path in (_book_root(chapter) / 'lora_training').glob('*/draft.json'):
        try:
            draft = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if draft.get('character_tag') != tag or not draft.get('filename'):
            continue
        if filename is None or draft['filename'] == filename:
            yield path.parent, draft


def owned(chapter, tag):
    from artifact_editor.loras import catalog
    return [item for item in catalog('krea2')
            if item.get('bookdir') == str(chapter.bookdir) and item.get('character_tag') == tag]


def require(chapter, tag, filename):
    item = next((item for item in owned(chapter, tag) if item['filename'] == filename), None)
    if item is None:
        raise ValueError('Choose a completed adapter for this character.')
    return item


def sample_path(chapter, tag, filename, *, sheet=False):
    """Front full-body view rendered with the adapter, or the whole sheet."""
    folder = sheet_folder(chapter, tag, filename)
    path = folder / ('sheet.png' if sheet else 'panel-01.png')
    return path if path.is_file() else None


def entries(chapter, tag, character):
    """Adapters newest first, with training date and sample state for the page."""
    drafts = {draft['filename']: draft for _folder, draft in _drafts(chapter, tag)}
    active = character.get('krea2_lora')
    result = []
    for item in owned(chapter, tag):
        filename = item['filename']
        draft = drafts.get(filename, {})
        sample = sample_path(chapter, tag, filename)
        completed = draft.get('completed_at')
        result.append({**item, 'active': filename == active, 'completed_at': completed or 0,
                       'trained': datetime.fromtimestamp(completed, timezone.utc).strftime('%Y-%m-%d %H:%M UTC')
                       if completed else None,
                       'sample_version': sample.stat().st_mtime_ns if sample else None,
                       'has_sheet': sample_path(chapter, tag, filename, sheet=True) is not None,
                       'sample_state': draft.get('minimax_sheet_state'),
                       'sample_error': draft.get('minimax_sheet_error'),
                       'draft_id': draft.get('id')})
    return sorted(result, key=lambda entry: (not entry['active'], -entry['completed_at'], entry['name'].lower()))


def queue_sample(chapter, tag, filename):
    from artifact_editor.book import lora_training, lora_wizard
    from .reference_sheets import queue_sheet
    require(chapter, tag, filename)
    folder = next((folder for folder, _draft in _drafts(chapter, tag, filename)), None)
    if folder is None:
        raise ValueError('The training record for this adapter is missing, so no sample can be generated.')
    with lora_training.locked(chapter, folder.name):
        draft = lora_wizard.load(chapter, folder.name)
        queue_sheet(chapter, draft)
        lora_wizard.save(chapter, draft)


def delete(chapter, tag, filename):
    """Remove an unused adapter, its training run and its sample sheet."""
    import const
    from artifact_editor.book import lora_training
    from .characters import get_book_character, update_book_character
    require(chapter, tag, filename)
    character = get_book_character(chapter, tag) or {}
    if character.get('krea2_lora') == filename:
        raise ValueError('This adapter is in use. Choose another adapter or None before deleting it.')
    runs = list(_drafts(chapter, tag, filename))
    if any(draft.get('status') in lora_training.ACTIVE for _folder, draft in runs):
        raise ValueError('This adapter is still training.')
    from artifact_editor.cache import r
    for _folder, draft in runs:
        job = draft.get('minimax_sheet_job_id')
        if job and r.hgetall(f'video_job:{job}').get('state') in {'queued', 'running', 'preparing', 'clearing_vram'}:
            raise ValueError('A sample sheet is still being generated for this adapter. Try again when it finishes.')

    lora_dir = Path(const.LORA_DIR)
    for path in (lora_dir / filename, lora_dir / (filename + '.json')):
        if path.resolve().parent == lora_dir.resolve():
            path.unlink(missing_ok=True)
    _delete_catalog_row(filename)

    root = _book_root(chapter).resolve()
    for folder, _draft in runs:
        folder = folder.resolve()
        if folder.parent == root / 'lora_training':
            shutil.rmtree(folder, ignore_errors=True)
    sheets = sheet_folder(chapter, tag, filename).resolve()
    if sheets.is_relative_to(root / 'characters' / 'minimax') and sheets.is_dir():
        shutil.rmtree(sheets, ignore_errors=True)
    if character.get('minimax_reference_sheet_lora') == filename:
        update_book_character(chapter, tag, {'attributes': {
            'minimax_reference_sheet': '', 'minimax_reference_sheet_lora': '', 'minimax_portrait_sheet': ''}})


def _delete_catalog_row(filename):
    import os
    if os.environ.get('CHAPTER_STORAGE', 'xml') != 'postgres':
        return
    from sqlalchemy import delete as sql_delete, exists, select
    from artifact_editor.db import session_scope
    from artifact_editor.db.models import ImageLora, Lora
    with session_scope() as session:
        lora = session.scalar(select(Lora).where(Lora.filename == filename))
        # Image provenance keeps its row; the catalog already hides Krea 2 rows without a file.
        if lora is not None and not session.scalar(select(exists().where(ImageLora.lora_id == lora.id))):
            session.execute(sql_delete(Lora).where(Lora.id == lora.id))
