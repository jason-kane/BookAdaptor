(() => {
    // The content appears on the LoRA page and in each character's Image sub-tab.
    const initialized = new WeakSet();
    function initAll() {
        for (const root of document.querySelectorAll('[data-character-lora]')) {
            if (initialized.has(root)) continue;
            initialized.add(root);
            init(root);
        }
    }
    function init(root) {
        // The bottom drawer bar spans only this content's column (e.g. the Train tab).
        if (root.querySelector('.lora-actions-trigger')) {
            const align = () => {
                const rect = root.getBoundingClientRect();
                if (!rect.width) return;  // Hidden tab: keep the last measurement.
                root.style.setProperty('--lora-left', `${rect.left}px`);
                root.style.setProperty('--lora-width', `${rect.width}px`);
            };
            align();
            window.addEventListener('resize', align);
            if ('ResizeObserver' in window) new ResizeObserver(align).observe(root);
        }
        const form = root.querySelector('[data-training-views-form]');
        const progress = root.querySelector('[data-training-views-progress]');
        const fill = progress?.querySelector('.training-progress-fill');
        const grid = root.querySelector('[data-review-images-grid]');
        const template = root.querySelector('[data-review-image-template]');
        if (!form || !progress || !fill || !grid || !template) return;
        const endpoint = form.getAttribute('action');
        const status = root.querySelector('[data-training-views-status]');
        const error = root.querySelector('[data-training-images-error]');
        const active = new Set(['queued', 'running', 'preparing', 'clearing_vram', 'waiting_for_gpu']);
        const failed = new Set(['failed', 'cancelled', 'canceled']);
        const deleted = new Set();
        let size = Number(form.dataset.size) || 30;
        let configured = form.dataset.configured === 'true';
        let saving = false, epoch = 0, autoFillBlocked = false, running = false;
        let completionKey = '', fadeTimer, resetTimer;

        function setProgress(count) {
            const percent = Math.min(100, Math.max(0, Math.round(count / size * 100)));
            const key = `${count}/${size}`;
            if (key === completionKey) return;
            window.clearTimeout(fadeTimer);
            window.clearTimeout(resetTimer);
            completionKey = percent === 100 ? key : '';
            progress.classList.toggle('is-idle', percent === 0);
            progress.setAttribute('aria-valuenow', String(percent));
            progress.setAttribute('aria-valuetext', `${Math.min(count, size)} of ${size} images`);
            fill.style.width = `${percent}%`;
            if (percent === 100) {
                fadeTimer = window.setTimeout(() => progress.classList.add('is-idle'), 1500);
                resetTimer = window.setTimeout(() => {
                    fill.style.width = '0%';
                    progress.setAttribute('aria-valuenow', '0');
                    progress.setAttribute('aria-valuetext', 'Idle');
                }, 2400);
            }
        }

        function showError(message) {
            error.textContent = message || '';
            error.hidden = !message;
        }
        function busy(value) {
            running = value;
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
                    card.querySelector('[data-select-training-image]').setAttribute('aria-label', `Select ${image.filename}`);
                    for (const input of card.querySelectorAll('input[name="reference"], input[name="filename"]')) input.value = image.filename;
                    for (const field of card.querySelectorAll('wa-textarea[name="caption"]')) field.value = '';
                    window.htmx?.process(card);
                }
                // Captions saved elsewhere (wand, Caption all missing) arrive with snapshots.
                const badge = card.querySelector('[data-missing-caption]');
                if (badge) badge.hidden = Boolean((image.caption || '').trim());
                const caption = card.querySelector('wa-textarea[name="caption"]');
                if (caption && typeof image.caption === 'string' && caption.value !== image.caption
                        && !caption.matches(':focus-within')) caption.value = image.caption;
                grid.append(card);
            }
            // Train needs every slot filled and captioned.
            const train = root.querySelector('[data-lora-train]');
            if (train && !train.matches('.htmx-request, [aria-busy="true"]')) {
                train.disabled = visible.length < size || !visible.every(image => (image.caption || '').trim());
            }
            placeholders();
        }
        function apply(data) {
            const captionAll = root.querySelector('[data-caption-all-missing]');
            if (captionAll && !captionAll.matches('.htmx-request, [aria-busy="true"]')) {
                captionAll.disabled = Boolean(data.caption_all_running);
            }
            // In a character card the sheet lives on its own Reference Sheet sub-tab.
            const scope = root.closest('[data-character-panel]') || root;
            const sheetStatus = scope.querySelector('[data-minimax-sheet-live-status]');
            if (sheetStatus && data.sheet_status?.state) sheetStatus.textContent = `MiniMax sheet · ${data.sheet_status.message || data.sheet_status.state}`;
            const sheetPreview = scope.querySelector('[data-minimax-sheet-preview]');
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
            if (data.images) {
                reconcile(data.images);
                setProgress(data.images.filter(image => !deleted.has(image.filename)).length);
            }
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
            socket.onmessage = event => {
                // Embedded content can be swapped out by HTMX; stop its socket then.
                if (!root.isConnected) { stopped = true; socket.close(); return; }
                receive(JSON.parse(event.data));
            };
            socket.onclose = () => {
                if (!stopped && root.isConnected) window.setTimeout(connect, reconnectDelay);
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
        form.addEventListener('submit', event => { event.preventDefault(); save(false); });
        // Selecting a candidate opens its actions and clears the previous selection.
        grid.addEventListener('click', event => {
            const control = event.target.closest('[data-select-training-image]');
            if (!control) return;
            const card = control.closest('[data-source-image]');
            // The gold reference card stays selected and glistens again on every click.
            const gold = card.classList.contains('is-reference');
            const select = gold || !card.classList.contains('is-selected');
            if (gold) {
                card.classList.remove('is-glisten');
                void card.offsetWidth;  // Restart the one-shot animation.
                card.classList.add('is-glisten');
            }
            for (const item of grid.querySelectorAll('[data-source-image]')) {
                const selected = item === card && select;
                item.classList.toggle('is-selected', selected);
                item.querySelector('[data-select-training-image]').setAttribute('aria-pressed', String(selected));
                item.querySelector('[data-training-image-actions]').hidden = !selected;
            }
        });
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
        placeholders();
        connect();
    }
    initAll();
    document.addEventListener('htmx:load', initAll);
})();
