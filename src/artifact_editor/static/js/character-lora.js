(() => {
    const form = document.getElementById('training-views-form');
    const button = document.getElementById('training-views-submit');
    const grid = document.getElementById('review-images-grid');
    const template = document.getElementById('review-image-template');
    if (!form || !button || !grid || !template) return;
    const endpoint = form.getAttribute('action');
    const status = document.getElementById('training-views-status');
    const error = document.getElementById('training-images-error');
    const active = new Set(['queued', 'running', 'preparing', 'clearing_vram', 'waiting_for_gpu']);
    const failed = new Set(['failed', 'cancelled', 'canceled']);
    const deleted = new Set();
    let size = Number(form.dataset.size) || 30;
    let configured = form.dataset.configured === 'true';
    let saving = false, epoch = 0, autoFillBlocked = false, running = false;

    function showError(message) {
        error.textContent = message || '';
        error.hidden = !message;
    }
    function busy(value) {
        running = value;
        button.toggleAttribute('loading', value);
        button.toggleAttribute('disabled', value);
        form.setAttribute('aria-busy', String(value));
    }
    function placeholders() {
        for (const slot of grid.querySelectorAll('[data-empty-slot]')) slot.remove();
        const cards = [...grid.querySelectorAll('[data-source-image]')];
        for (const card of cards.slice(size)) card.remove();
        for (let index = Math.min(cards.length, size); index < size; index++) {
            const slot = document.createElement('div');
            slot.setAttribute('data-empty-slot', '');
            slot.style.cssText = 'min-height:310px;display:grid;place-content:center;border:1px dashed #888;padding:.75rem';
            slot.textContent = `Image ${index + 1} · ${running ? 'Generating' : 'Waiting'}`;
            grid.append(slot);
        }
    }
    function reconcile(images) {
        const visible = (images || []).filter(image => !deleted.has(image.filename)).slice(0, size);
        const wanted = new Set(visible.map(image => image.filename));
        for (const card of grid.querySelectorAll('[data-source-image]')) {
            if (!wanted.has(card.dataset.sourceImage)) card.remove();
        }
        const existing = new Map([...grid.querySelectorAll('[data-source-image]')].map(card => [card.dataset.sourceImage, card]));
        for (const image of visible) {
            let card = existing.get(image.filename);
            if (!card) {
                card = template.content.firstElementChild.cloneNode(true);
                card.dataset.sourceImage = image.filename;
                const trash = card.querySelector('[data-delete-training-image]');
                trash.dataset.deleteUrl = image.delete_url;
                trash.setAttribute('aria-label', `Delete ${image.filename}`);
                const preview = card.querySelector('img');
                preview.src = image.url;
                preview.alt = image.filename;
                for (const input of card.querySelectorAll('input')) input.value = image.filename;
            }
            grid.append(card);
        }
        placeholders();
    }
    function apply(data) {
        const sheetStatus = document.getElementById('minimax-sheet-live-status');
        if (sheetStatus && data.sheet_status?.state) sheetStatus.textContent = `MiniMax sheet · ${data.sheet_status.message || data.sheet_status.state}`;
        const sheetPreview = document.getElementById('minimax-sheet-preview');
        if (sheetPreview && data.sheet_url && sheetPreview.dataset.url !== data.sheet_url) {
            sheetPreview.dataset.url = data.sheet_url;
            const link = document.createElement('a');
            link.href = data.sheet_url; link.target = '_blank'; link.rel = 'noopener';
            const preview = document.createElement('img');
            preview.src = data.sheet_url; preview.alt = 'MiniMax full-body and detail reference sheet';
            preview.style.cssText = 'width:100%;max-height:600px;object-fit:contain';
            link.append(preview);
            sheetPreview.replaceChildren(link);
            if (data.portrait_url) {
                const portrait = document.createElement('a');
                portrait.href = data.portrait_url; portrait.target = '_blank'; portrait.rel = 'noopener';
                portrait.textContent = 'Open portrait reference sheet';
                sheetPreview.append(portrait);
            }
        }
        if (data.size && !saving) {
            size = Number(data.size);
            for (const radio of form.querySelectorAll('input[name="size"]')) radio.checked = Number(radio.value) === size;
        }
        if (typeof data.configured === 'boolean') configured = data.configured;
        busy(active.has(data.state));
        if (data.message) status.textContent = data.message;
        if (failed.has(data.state)) autoFillBlocked = true;
        if (data.images) reconcile(data.images);
        else placeholders();
    }
    async function request(action) {
        const response = await fetch(endpoint, {method: 'POST', body: new URLSearchParams({action, size: String(size)})});
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || 'Could not fill image slots.');
        apply(data);
        return data;
    }
    let socket, stopped = false, reconnectDelay = 1000;
    async function refresh() {
        if (socket?.readyState === 1) socket.send('refresh');
    }
    async function receive(data) {
        if (saving) return;
        apply(data);
        if (configured && !running && !autoFillBlocked && !failed.has(data.state) && data.images.length < size) {
            // Mark pending before awaiting so bursts of socket events cannot submit twice.
            running = true;
            try { await request('fill_missing'); }
            catch (failure) { autoFillBlocked = true; busy(false); showError(failure.message); }
        }
    }
    function connect() {
        socket = new WebSocket(form.dataset.liveUrl);
        socket.onopen = () => { reconnectDelay = 1000; form.dataset.liveState = 'connected'; };
        socket.onmessage = event => { receive(JSON.parse(event.data)); };
        socket.onclose = () => {
            if (!stopped) window.setTimeout(connect, reconnectDelay);
            reconnectDelay = Math.min(30000, reconnectDelay * 2);
        };
    }
    window.addEventListener('pagehide', () => { stopped = true; socket?.close(); });
    async function save(retry) {
        if (saving) return;
        saving = true;
        epoch++;
        autoFillBlocked = false;
        showError('');
        for (const radio of form.querySelectorAll('input[name="size"]')) radio.disabled = true;
        busy(true);
        placeholders();
        try {
            await request(retry ? 'generate' : 'set_size');
            configured = true;
        } catch (failure) {
            autoFillBlocked = true;
            busy(false);
            showError(failure.message);
        } finally {
            saving = false;
            for (const radio of form.querySelectorAll('input[name="size"]')) radio.disabled = false;
        }
        await refresh().catch(failure => showError(failure.message));
    }
    form.addEventListener('click', event => {
        if (event.target.name === 'size' && !configured && Number(event.target.value) === size) save(false);
    });
    form.addEventListener('change', event => {
        if (event.target.name !== 'size') return;
        size = Number(event.target.value);
        save(false);
    });
    form.addEventListener('submit', event => { event.preventDefault(); save(true); });
    grid.addEventListener('click', async event => {
        const control = event.target.closest('[data-delete-training-image]');
        if (!control) return;
        event.preventDefault();
        event.stopPropagation();
        const card = control.closest('[data-source-image]');
        const filename = card.dataset.sourceImage;
        epoch++;
        control.setAttribute('loading', '');
        control.setAttribute('disabled', '');
        try {
            const response = await fetch(control.dataset.deleteUrl, {method: 'DELETE'});
            const data = await response.json();
            if (!response.ok || data.deleted !== filename) throw new Error(data.error || 'Could not delete image.');
            deleted.add(filename);
            card.remove();
            autoFillBlocked = false;
            showError('');
            if (data.generation) apply(data.generation);
            placeholders();
            await refresh();
        } catch (failure) {
            showError(failure.message);
        } finally {
            control.removeAttribute('loading');
            control.removeAttribute('disabled');
        }
    });
    document.getElementById('training-images-include-all')?.addEventListener('click', () => {
        for (const checkbox of grid.querySelectorAll('input[name="source_images"]')) checkbox.checked = true;
    });
    placeholders();
    connect();
})();
