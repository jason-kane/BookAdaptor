(() => {
    const root = document.getElementById('lora-wizard');
    if (!root?.dataset.liveUrl) return;
    let socket, stopped = false, delay = 1000;
    function update(data) {
        window.loraLatestDraft = data;
        root.dataset.liveState = 'connected';
        root.dataset.liveStep = String(data.progress.current_step);
        const area = document.getElementById('lora-live-training');
        if (area) {
            const message = document.createElement('wa-callout');
            message.textContent = data.status === 'training' ? data.progress.message
                : data.status === 'complete' ? `Training complete. ${data.name} is available and selected.`
                : data.status === 'failed' ? `Training failed: ${data.error}. Your dataset is saved; you can retry.`
                : data.status === 'waiting_for_gpu' ? 'Waiting for the GPU.'
                : data.status === 'queued' ? 'Queued for the local AI Toolkit worker.' : 'Ready to train.';
            message.setAttribute('variant', data.status === 'failed' ? 'danger' : data.status === 'complete' ? 'success' : 'neutral');
            area.replaceChildren(message);
            if (data.status === 'training') {
                const progress = document.createElement('wa-progress-bar');
                progress.setAttribute('value', String(data.progress.percent));
                progress.setAttribute('label', 'LoRA training progress');
                area.append(progress);
            }
        }
        const captionStatus = document.getElementById('lora-live-caption-status');
        if (captionStatus && data.caption_state) {
            const saved = data.images.filter(image => image.ready).length;
            captionStatus.textContent = data.caption_state === 'failed' ? data.caption_error
                : `${data.caption_state === 'complete' ? 'Captions saved' : data.caption_state === 'queued' ? 'Queued for local captioning' : 'Generating captions'} · ${saved}/${data.images.length}`;
        }
        const locked = ['queued', 'waiting_for_gpu', 'training', 'complete'].includes(data.status);
        const captioning = ['queued','running'].includes(data.caption_state);
        for (const control of root.querySelectorAll('[data-lora-image] wa-textarea, [data-lora-image] wa-select, .caption-wand')) {
            control.disabled = locked || captioning;
        }
        for (const button of root.querySelectorAll('button[type="submit"], wa-button[type="submit"]')) {
            if (button.closest('#lora-add-character-form')) continue;
            if (area) { button.disabled = locked; button.textContent = data.status === 'failed' ? 'Retry training' : 'Train LoRA'; }
            else if (root.dataset.captionState && root.dataset.captionState !== data.caption_state) button.disabled = locked || captioning;
        }
        if (root.dataset.captionState !== data.caption_state && data.caption_state === 'complete') {
            for (const image of data.images) {
                for (const card of root.querySelectorAll('[data-lora-image]')) {
                    if (card.dataset.loraImage === image.id && image.ready) card.querySelector('wa-textarea').value = image.caption;
                }
            }
        }
        root.dataset.status = data.status;
        root.dataset.captionState = data.caption_state || '';
        document.dispatchEvent(new CustomEvent('lora:draft-update', {detail:data}));
    }
    function connect() {
        socket = new WebSocket(root.dataset.liveUrl);
        socket.onopen = () => {delay=1000;root.dataset.liveState='connected';};
        socket.onmessage = event => update(JSON.parse(event.data));
        socket.onclose = () => {root.dataset.liveState='disconnected';if(!stopped) setTimeout(connect, delay); delay=Math.min(30000,delay*2);};
    }
    window.addEventListener('pagehide', () => {stopped=true;socket?.close();});
    connect();
})();
