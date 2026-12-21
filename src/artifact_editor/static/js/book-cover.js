(async () => {
    const form = document.getElementById('book-cover');
    if (!form) return;
    await Promise.all(['wa-switch', 'wa-textarea', 'wa-input', 'wa-tab-group'].map(
        tag => customElements.whenDefined(tag)));
    const preview = form.querySelector('[data-single-preview] img');
    const caption = form.querySelector('[data-single-label]');
    const comparison = form.querySelector('wa-comparison');
    const links = form.querySelector('[data-cover-links]');
    const pairHint = form.querySelector('[data-pair-hint]');
    const {originals, latest, saved} = JSON.parse(form.dataset.previews);
    let savedPlain = saved.plain || '';
    const status = form.querySelector('[data-save-status]');
    const style = form.querySelector('#cover-style');
    const file = form.elements.image;
    const save = form.querySelector('[type="submit"]');
    const discard = form.querySelector('[data-discard]');
    let savedUrl = preview.src;
    let savedStyle = style.checked;
    let source = '';
    let objectUrl = '';

    function update() {
        const pending = Boolean(source || objectUrl);
        const changed = pending || savedStyle !== style.checked;
        updateLettering();
        updateChapterControls();
        style.disabled = !pending && !form.dataset.version;
        save.disabled = discard.disabled = !changed;
        status.toggleAttribute('data-error', false);
        status.textContent = changed ? 'Unsaved changes' : '';
    }

    function sourceUrl(name) {
        if (!name) return savedUrl;
        const url = new URL(form.dataset.sourceUrl, location.href);
        url.searchParams.set('file', name);
        return url.href;
    }

    function show(label, plain = '') {
        preview.parentElement.hidden = caption.hidden = Boolean(plain);
        links.hidden = comparison.hidden = !plain;
        pairHint.hidden = !plain || !source;
        if (plain) {
            // Web Awesome reveals the after slot to the left of the divider.
            comparison.querySelector('[slot="after"]').src =
                links.querySelector('[data-plain-link]').href = sourceUrl(plain);
            comparison.querySelector('[slot="before"]').src =
                links.querySelector('[data-lettered-link]').href = sourceUrl(source);
            comparison.position = 50;
        } else {
            preview.src = preview.parentElement.href = objectUrl || sourceUrl(source);
            caption.textContent = label;
        }
        update();
    }

    function reset() {
        if (objectUrl) URL.revokeObjectURL(objectUrl);
        objectUrl = source = file.value = '';
        style.checked = savedStyle;
        show(form.dataset.version ? 'Saved cover' : 'Automatic thumbnail', savedPlain);
    }

    function selectSource(name, label) {
        if (objectUrl) URL.revokeObjectURL(objectUrl);
        objectUrl = file.value = '';
        pendingRender = false;
        // A paired cover always publishes its lettered image and keeps the
        // linked original for style references, independent of slider position.
        source = latest[name] || name;
        style.checked = true;
        show(label, originals[source]);
    }

    form.querySelector('[data-upload]').addEventListener('click', () => file.click());
    file.addEventListener('change', () => {
        const image = file.files[0];
        if (!image) return reset();
        if (image.size > 20 * 1024 * 1024) {
            reset();
            status.toggleAttribute('data-error', true);
            status.textContent = 'Choose an image up to 20 MB.';
            return;
        }
        if (objectUrl) URL.revokeObjectURL(objectUrl);
        pendingRender = false;
        source = '';
        objectUrl = URL.createObjectURL(image);
        style.checked = true;
        show(image.name);
    });
    const tabs = document.getElementById('book-tabs');
    form.querySelector('[data-choose-source]').addEventListener('click', () => {
        tabs.active = 'source';
        const selectImages = () => {
            const group = document.querySelector('#book-source-loader > wa-tab-group');
            if (!group) return;
            document.removeEventListener('htmx:load', selectImages);
            if (tabs.active === 'source') group.active = 'images';
        };
        document.addEventListener('htmx:load', selectImages);
        selectImages();
    });
    document.addEventListener('click', async event => {
        const button = event.target.closest('[data-cover-source]');
        if (!button || form.inert) return;
        const name = button.dataset.coverSource;
        selectSource(name, name.split('/').pop());
        tabs.active = 'cover';
        await tabs.updateComplete;
        form.scrollIntoView({block: 'nearest'});
    });
    const describe = form.querySelector('[data-describe]');
    const render = form.querySelector('[data-render]');
    const description = form.querySelector('[data-description]');
    const letter = form.querySelector('[data-letter]');
    const title = form.querySelector('[data-cover-title]');
    const author = form.querySelector('[data-cover-author]');
    const last = form.querySelector('[data-last-preview]');
    const progress = form.querySelector('[data-generation]');
    const bar = progress.querySelector('wa-progress-bar');
    const message = progress.querySelector('[data-job-message]');
    let revision = '', lastImage = '', busy = false;
    let pendingRender = false;

    const chapterSelect = form.querySelector('[data-cover-chapter]');
    const drawChapters = form.querySelector('[data-draw-chapters]');
    const cards = [...document.querySelectorAll('#chapter_list [data-cover-number]')];
    let vignetteMode;
    function updateChapterControls() {
        const enabled = document.querySelector('#book_metadata [name="vignette_chapters"]')?.hasAttribute('checked');
        if (vignetteMode !== enabled) {
            form.querySelector('[data-numbered]').hidden = Boolean(enabled);
            form.querySelector('[data-vignettes]').hidden = !enabled;
            if (enabled && chapterSelect.children.length === 1) {
                for (const card of cards) {
                    const option = document.createElement('wa-option');
                    option.value = card.dataset.coverNumber;
                    option.textContent = option.value + ' · ' + card.dataset.coverTitle;
                    chapterSelect.append(option);
                }
            }
            vignetteMode = enabled;
        }
        const hint = !form.dataset.version || source || objectUrl ? 'Save the book cover first.'
            : !cards.length ? 'Add a chapter first.' : '';
        form.querySelector('[data-chapter-hint]').textContent = hint;
        chapterSelect.disabled = busy || Boolean(hint);
        drawChapters.disabled = !enabled || chapterSelect.disabled || !chapterSelect.value;
    }
    function refreshChapters(version) {
        for (const card of cards) {
            const url = new URL(card.src);
            url.searchParams.set('v', version);
            card.src = url.href;
        }
    }
    document.addEventListener('htmx:afterSwap', event => {
        if (event.detail.target?.id !== 'book_metadata') return;
        const previous = vignetteMode;
        updateChapterControls();
        if (previous !== vignetteMode) refreshChapters(Date.now());
    });
    chapterSelect.addEventListener('change', updateChapterControls);
    drawChapters.addEventListener('click', () => {
        if (!drawChapters.disabled) generate('vignettes');
    });

    function updateLettering() {
        const hasArt = source || objectUrl || form.dataset.version;
        const hasText = title.value.trim() || author.value.trim();
        letter.disabled = busy || !hasArt || !hasText;
        form.querySelector('[data-letter-hint]').textContent = !hasArt ? 'Generate or select artwork first.'
            : !hasText ? 'Enter a title or author.' : '';
    }

    function setBusy(active) {
        busy = active;
        describe.disabled = description.disabled = title.disabled = author.disabled = busy;
        updateLettering();
        updateChapterControls();
        render.disabled = busy || !description.value.trim();
        bar.hidden = !busy;
    }

    last.addEventListener('click', () => selectSource(lastImage, 'Generated preview'));
    title.addEventListener('input', updateLettering);
    author.addEventListener('input', updateLettering);
    if (saved.lettered) {
        // The clean artwork was saved before the lettering pass finished.
        source = saved.lettered;
        show('Generated preview', originals[source]);
    } else {
        reset();
    }
    description.addEventListener('input', () => setBusy(busy));

    function applyDraft(draft) {
        if (!draft.revision || revision === draft.revision) return;
        if (!revision || draft.operation !== 'letter') {
            description.value = draft.description || '';
        }
        if (!revision || draft.operation === 'letter') {
            title.value = draft.cover_title ?? title.value;
            author.value = draft.cover_author ?? author.value;
        }
        revision = draft.revision;
        form.querySelector('[data-reasoning]').hidden = !draft.why;
        form.querySelector('[data-why]').textContent = draft.why || '';
        form.querySelector('[data-method]').textContent = draft.mode === 'whole' ? 'Whole book'
            : draft.mode === 'chapters' ? draft.count + ' chapter proposals' : '';
        const chapters = form.querySelector('[data-chapters]');
        chapters.replaceChildren();
        for (const item of draft.chapters || []) {
            const heading = document.createElement('strong');
            heading.textContent = 'Chapter ' + item.chapter;
            const text = document.createElement('p');
            text.textContent = item.description;
            const why = document.createElement('p');
            why.textContent = item.why;
            chapters.append(heading, text, why);
        }
        lastImage = draft.image || '';
        const hasPair = lastImage && draft.artwork && draft.artwork !== lastImage;
        if (hasPair) {
            originals[lastImage] = draft.artwork;
            latest[draft.artwork] = lastImage;
        }
        last.hidden = !lastImage;
        if (lastImage && !form.inert && (pendingRender ||
                (hasPair && !objectUrl && !source && !form.dataset.version))) {
            selectSource(lastImage, 'Generated preview');
        }
        pendingRender = false;
    }

    let refreshedJob;
    function applyJob(job) {
        if (job.operation === 'vignettes' && job.job_id !== refreshedJob &&
                ['complete', 'failed', 'cancelled'].includes(job.state)) {
            refreshedJob = job.job_id;
            refreshChapters(job.job_id);
        }
        setBusy(['queued', 'running'].includes(job.state));
        bar.value = Number(job.percent || 0);
        bar.indeterminate = !bar.value;
        progress.toggleAttribute('data-error', job.state === 'failed');
        message.textContent = job.message || '';
        if (['failed', 'cancelled'].includes(job.state)) pendingRender = false;
    }

    async function generate(operation) {
        if (busy) return;
        setBusy(true);
        pendingRender = ['letter', 'render'].includes(operation);
        message.textContent = 'Submitting…';
        const body = new FormData();
        body.set('operation', operation);
        if (operation === 'vignettes') body.set('chapter', chapterSelect.value);
        if (operation === 'render') body.set('description', description.value);
        if (operation === 'letter') {
            body.set('cover_title', title.value);
            body.set('cover_author', author.value);
            if (source) body.set('source', source);
            if (objectUrl) body.set('image', file.files[0]);
        }
        try {
            const response = await fetch(form.dataset.generate, {method: 'POST', body});
            const job = await response.json();
            if (!response.ok) throw new Error(job.error || 'Could not start cover generation.');
            applyJob(job);
            if (socket?.readyState === WebSocket.OPEN) socket.send('snapshot');
            else connect();
        } catch (error) {
            applyJob({state: 'failed', message: error.message});
        }
    }
    describe.addEventListener('click', () => generate('describe'));
    render.addEventListener('click', () => generate('render'));
    letter.addEventListener('click', () => generate('letter'));

    let socket, closed = false, delay = 1000;
    function connect() {
        if (closed || socket || (tabs.active !== 'cover' && !busy)) return;
        socket = new WebSocket(form.dataset.live);
        socket.onopen = () => { delay = 1000; };
        socket.onmessage = event => {
            const data = JSON.parse(event.data);
            applyDraft(data.draft);
            applyJob(data.job);
        };
        socket.onclose = () => {
            socket = null;
            if (closed) return;
            message.textContent = 'Reconnecting to cover updates…';
            window.setTimeout(connect, delay);
            delay = Math.min(10000, delay * 2);
        };
    }
    tabs.addEventListener('wa-tab-show', connect);
    window.addEventListener('pagehide', () => { closed = true; socket?.close(); });
    window.addEventListener('pageshow', () => { closed = false; connect(); });
    connect();

    style.addEventListener('change', update);
    discard.addEventListener('click', reset);
    form.addEventListener('submit', async event => {
        event.preventDefault();
        if (save.disabled || form.inert) return;
        const body = new FormData();
        if (source) body.set('source', source);
        if (objectUrl) body.set('image', file.files[0]);
        body.set('enabled', String(style.checked));
        form.inert = save.loading = true;
        try {
            const response = await fetch(form.action, {method: 'POST', body});
            const result = await response.json();
            if (!response.ok) throw new Error(result.error || 'Could not save cover.');
            const url = new URL(savedUrl);
            url.searchParams.set('v', result.version);
            savedUrl = url.href;
            form.dataset.version = result.version;
            savedStyle = result.enabled;
            if (source || objectUrl) savedPlain = originals[source] || '';
            document.getElementById('book-meta-cover').src = savedUrl;
            refreshChapters(result.version);
            reset();
            status.textContent = 'Cover saved.';
            if (!busy) message.textContent = '';
        } catch (error) {
            status.toggleAttribute('data-error', true);
            status.textContent = error.message;
        } finally {
            form.inert = save.loading = false;
        }
    });
})();
