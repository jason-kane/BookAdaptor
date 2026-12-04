"""Character commands shared by the web UI and local automation."""
import uuid


def enqueue_audio_regeneration(client, chapter, record, request_id):
    from task_queue import VIDEO_QUEUE, enqueue_task
    from worker_startup import ensure_worker_services

    nonce = uuid.UUID(request_id).hex
    recorded = (record.get('tts_engine') or '').startswith('source:')
    if recorded:
        from artifact_editor.tts.source_audio import sources
        if record['tts_engine'].removeprefix('source:') not in sources(chapter, record['tag']):
            raise ValueError('This recorded audio source is excluded for this character.')
        if client.get('render_worker:character_audio_ready') != '1':
            ensure_worker_services(render_only=True)
    else:
        ensure_worker_services()
    if client.get('render_worker:character_audio_ready') != '1':
        raise RuntimeError('Waiting for the audio coordinator to become ready. Please try again shortly.')
    task = {'action': 'character_regenerate_audio', 'job_id': nonce,
            'author': chapter.author.name, 'title': chapter.title,
            'chapter_number': chapter.number, 'language': chapter.language,
            'character_tag': record['tag'],
            'label': f'Regenerate audio · {record.get("name", record["tag"])} · whole book',
            'job_type': f'Regenerate audio · {record.get("name", record["tag"])} · whole book'}
    submitted = enqueue_task(client, VIDEO_QUEUE, task, submission_nonce=nonce)
    return {'job_id': nonce, 'state': 'queued' if submitted else 'already_submitted',
            'character_tag': record['tag'], 'scope': 'whole_book'}


def set_voice(chapter, tag, engine):
    from .characters import get_book_character, update_book_character
    from artifact_editor.tts.source_audio import sources

    record = get_book_character(chapter, tag)
    if not record:
        raise ValueError('Character not found.')
    if engine not in {'kokoro', 'elevenlabs'} | {f'source:{name}' for name in sources(chapter, record['tag'])}:
        raise ValueError('Speech provider is unavailable or excluded for this character.')
    previous = record.as_dict() if hasattr(record, 'as_dict') else dict(record)
    proposed = {**previous, 'tts_engine': engine}
    from .audio import invalidate_changed_voice
    character_tag = record['tag']
    invalidate_changed_voice(chapter, character_tag, previous, proposed, book_wide=True)
    return update_book_character(chapter, character_tag, {'tts_engine': engine})
