"""Shared character training operations for the character editor and One Shot."""
from uuid import uuid4


def generate_caption(chapter, character_tag, character, filename):
    """Caption one training candidate with the vision model and save it."""
    from . import characters
    import os
    from artifact_editor.book.lora_captioning import caption_prompt, CAPTION_SYSTEM_PROMPT
    from artifact_editor.images.source import source_image_path
    from .text_description import reference_description
    arguments = {
        'prompt': caption_prompt(reference_description(character) or character.get('name', character_tag)),
        'system_prompt': CAPTION_SYSTEM_PROMPT,
        'image_path': str(source_image_path(chapter, filename)),
        'max_tokens': 256, 'thinking_budget_tokens': 0,
    }
    label = f'LoRA caption · {character_tag} · {os.path.basename(filename)}'
    if os.environ.get('VIDEO_WORKER_PROCESS') == '1':
        from llama_inference import chat_completion
        caption = chat_completion(None, **arguments, label=label)
    else:
        from gpu_tasks import submit
        caption = submit('gpu_llama', arguments, provider='llama', label=label)
    caption = str(caption or '').strip()
    if not caption:
        raise RuntimeError('The vision model returned an empty caption.')
    characters.update_book_character(chapter, character_tag, {
        'attributes': {'krea2_lora_captions': {filename: caption}}})
    return caption


def train_character(chapter, character_tag, character):
    from . import characters, lora_dataset
    from .text_description import reference_description
    from artifact_editor.book import lora_wizard
    # Train straight from the captioned images; no caption wizard.
    from werkzeug.datastructures import MultiDict
    from artifact_editor.book import lora_training
    selected = lora_dataset.images(chapter, character_tag, character)
    if len(selected) < lora_dataset.size(character):
        raise ValueError('Fill every training image slot before training.')
    saved = lora_dataset.captions(chapter, character_tag, character)
    if any(not saved.get(filename) for filename in selected):
        raise ValueError('Caption every training image before training.')
    trigger = 'ba_char_' + uuid4().hex[:16]
    draft = lora_wizard.create(chapter, {
        'name': character.get('name', character_tag) + ' · Krea 2',
        'concept': reference_description(character) or character.get('name', character_tag),
        'trigger': trigger, 'character_tag': character_tag})
    draft['selected_source_images'] = selected
    form = MultiDict([('source_images', filename) for filename in selected]
                     + [('characters_' + filename, character_tag) for filename in selected])
    lora_wizard.update(chapter, draft, 2, form, characters.get_book_catalog(chapter))
    with lora_training.locked(chapter, draft['id']):
        current = lora_wizard.load(chapter, draft['id'])
        for item in current['images']:
            caption = saved[item['source_path']].strip()
            if current['trigger'].casefold() not in caption.casefold():
                caption = current['trigger'] + ', ' + caption
            item.update(caption=caption, caption_generated=True, caption_edited=True)
        current.update(step=4, caption_state='complete', caption_error=None)
        lora_wizard.save(chapter, current)
    return submit_training(chapter, draft['id'])


def submit_training(chapter, draft_id):
    from artifact_editor.book import lora_training
    from artifact_editor.cache import r
    from gpu_service import queue_manual_switch

    draft = lora_training.enqueue(chapter, draft_id)
    lora_training.publish_training_event(r, chapter)
    if draft['status'] in ('queued', 'waiting_for_gpu') and r.get('gpu:active-service') != 'training':
        queue_manual_switch(r, 'training')
    return draft
