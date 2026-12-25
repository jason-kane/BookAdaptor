function character_has_voice(character_name) {
    // this character has a voice, it may or may not have had one before.
    // this may change the enabled/disabled state of the 'Randomize Voice Weights' 
    // button
    let button = document.getElementById(character_name + "_randomize_voices");
    // remove the 'disabled' attribute if it exists
    button.removeAttribute("disabled");
}

function voice_weights_have_changed(character_name) {
    // are any of this character's voices strength > 0?
    
    let has_positive_voice_weights = false;
    let mixers = document.querySelectorAll("#" + character_name + "_voice_selection_panel .wa-slider");
    for (let i = 0; i < mixers.length; i++) {
        let mixer = mixers[i];
        if (mixer.value > 0) {
            has_positive_voice_weights = true;
            break;
        }
    }

    if (has_positive_voice_weights) {
        let remove_button = document.getElementById(character_name + "_remove_voices");
        remove_button.removeAttribute("disabled");
    } else {
        let remove_button = document.getElementById(character_name + "_remove_voices");
        remove_button.setAttribute("disabled", "true");
    }
}
// HTMX can load this script again when swapping character cards.
(() => {
if (window.characterImageHandlersInstalled) return;
window.characterImageHandlersInstalled = true;
document.addEventListener('change', event => {
    const toggle = event.target.closest?.('[data-character-lora-toggle]');
    if (toggle) toggle.textContent = toggle.checked ? 'LoRA Enabled' : 'LoRA Disabled';
});
// Capture the field directly so generation includes edits still waiting to save.
document.addEventListener('htmx:wsConfigSend', event => {
    if (event.detail.parameters.action !== 'character_image') return;
    const tag = event.detail.parameters.character_tag;
    const container = (event.detail.elt || event.target)?.closest?.('[data-character-image]');
    const descriptionField = document.getElementById(`${tag}_description`);
    let description;
    if (descriptionField) {
        const rawFacts = descriptionField.value || '';
        const facts = /^no (description found|baseline description yet)[.! ]*$/i.test(rawFacts.trim()) ? '' : rawFacts;
        const design = document.getElementById(`${tag}_visual_design`)?.value || '';
        const useDesign = document.getElementById(`${tag}_visual_design_enabled`)?.checked === true;
        description = [facts.trim(), useDesign && design.trim() ? `Reference design: ${design.trim()}` : ''].filter(Boolean).join('\n\n');
    } else {
        // The Design sub-tab has not been opened; use the saved description sent with the button.
        description = event.detail.parameters.description || '';
    }
    if (!description.trim()) {
        event.preventDefault();
        if (descriptionField) descriptionField.focus();
        else {
            const status = container?.querySelector('[id^="video-progress-"]');
            if (status) status.textContent = 'Add a description on the Design tab first.';
        }
        return;
    }
    if (!container) return;
    // A new click is a new request. Socket retransmissions keep this assigned ID.
    const jobId = crypto.randomUUID().replace(/-/g, '');
    event.detail.parameters.job_id = jobId;
    event.detail.parameters.description = description;
    event.detail.parameters.lora_enabled = container.querySelector('[data-character-lora-toggle]')?.checked !== false;
    container.dataset.characterImage = jobId;
    const status = container.querySelector('[id^="video-progress-"]');
    if (status) {
        status.id = `video-progress-${jobId}`;
        status.dataset.videoJob = jobId;
        delete status.dataset.videoState;
        delete status.dataset.imageRefreshed;
    }
});
document.addEventListener('htmx:wsAfterSend', event => {
    const container = (event.detail?.elt || event.target)?.closest?.('[data-character-image]');
    if (!container) return;
    container.querySelector('wa-button').disabled = true;
    const status = container.querySelector('[id^="video-progress-"]');
    if (status) {
        delete status.dataset.videoState;
        delete status.dataset.imageRefreshed;
        status.textContent = 'Waiting for image service to accept the request…';
    }
});
document.addEventListener('htmx:wsAfterMessage', () => {
    document.querySelectorAll('[data-character-image]').forEach(container => {
        const status = document.getElementById(`video-progress-${container.dataset.characterImage}`);
        const state = status?.dataset.videoState;
        if (state !== 'complete' && state !== 'failed') return;
        const button = container.querySelector('wa-button');
        button.disabled = false;
        if (state === 'complete' && !status.dataset.imageRefreshed) {
            const image = document.createElement('img');
            image.src = `${container.dataset.imageSrc}?v=${Date.now()}`;
            image.alt = 'Full-body character image';
            image.style.cssText = 'display:block;width:100%;max-height:600px;object-fit:contain;object-position:left top';
            container.querySelector('[data-character-preview]').replaceChildren(image);
            button.textContent = 'Regenerate Image';
            status.dataset.imageRefreshed = 'true';
        }
    });
});

document.addEventListener('htmx:beforeRequest', event => {
    const button = event.detail?.elt;
    if (!button?.matches?.('[data-character-image-augment]')) return;
    const status = button.closest('.character-image-description-picker')?.querySelector('[data-image-description-status]');
    if (status) status.textContent = 'Inspecting the selected image…';
});
document.addEventListener('htmx:responseError', event => {
    const button = event.detail?.elt;
    if (!button?.matches?.('[data-character-image-augment]')) return;
    const status = button.closest('.character-image-description-picker')?.querySelector('[data-image-description-status]');
    if (status) status.textContent = event.detail.xhr?.responseText || 'Unable to inspect this image. Please try again.';
});

// Surface extraction failures while preserving the current editable fields.
for (const name of ['htmx:beforeRequest', 'htmx:afterRequest', 'htmx:responseError', 'htmx:sendError']) {
    document.addEventListener(name, event => {
        const tag = event.detail?.elt?.dataset?.characterDescription;
        if (!tag) return;
        const status = document.getElementById(`${tag}_description_status`);
        if (!status) return;
        if (name === 'htmx:beforeRequest') status.textContent = 'Reading book passages and preparing the description…';
        else if (name === 'htmx:responseError') status.textContent = event.detail.xhr?.responseText || 'Extraction failed. Existing notes were kept.';
        else if (name === 'htmx:sendError') status.textContent = 'Connection failed. Existing notes were kept; try again.';
        else if (event.detail.successful) status.textContent = 'Description and visual design updated.';
    });
}

document.addEventListener('htmx:wsError', event => {
    const container = (event.detail?.elt || event.target)?.closest?.('[data-character-image]');
    if (!container) return;
    container.querySelector('wa-button').disabled = false;
    const status = container.querySelector('[id^="video-progress-"]');
    if (status) status.textContent = 'Image service connection failed. Reconnect and try again.';
});
})();
