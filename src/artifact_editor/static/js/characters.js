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
// Capture the field directly so generation includes edits still waiting to save.
document.addEventListener('htmx:wsConfigSend', event => {
    if (event.detail.parameters.action !== 'character_image') return;
    const tag = event.detail.parameters.character_tag;
    const description = document.getElementById(`${tag}_description`)?.value || '';
    if (!description.trim()) {
        event.preventDefault();
        document.getElementById(`${tag}_description`)?.focus();
        return;
    }
    const container = (event.detail.elt || event.target)?.closest?.('[data-character-image]');
    if (!container) return;
    // A new click is a new request. Socket retransmissions keep this assigned ID.
    const jobId = crypto.randomUUID().replace(/-/g, '');
    event.detail.parameters.job_id = jobId;
    event.detail.parameters.description = description;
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
            const panel = container.closest('[data-character-panel]');
            if (panel) {
                panel.style.backgroundImage = `linear-gradient(rgba(0,0,0,.38), rgba(0,0,0,.38)), url("${image.src}")`;
                panel.style.backgroundSize = 'cover';
                panel.style.backgroundPosition = 'center 20%';
                panel.style.backgroundRepeat = 'no-repeat';
            }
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

document.addEventListener('htmx:wsError', event => {
    const container = (event.detail?.elt || event.target)?.closest?.('[data-character-image]');
    if (!container) return;
    container.querySelector('wa-button').disabled = false;
    const status = container.querySelector('[id^="video-progress-"]');
    if (status) status.textContent = 'Image service connection failed. Reconnect and try again.';
});
})();
