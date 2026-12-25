// Refresh the timeline when the chapter socket reports a different revision.
(() => {
    // A job can save several panels a second; gather those into one refresh.
    const spacing = 5000;
    let revision;
    let handled;
    let fetching = false;
    let dragging = false;
    let forced = false;
    let timer = null;
    let scrollTimer = null;
    let lastRefresh = -Infinity;

    function editing(list) {
        const focused = document.activeElement;
        return dragging || (focused && list.contains(focused) &&
            (focused.matches('input, textarea, select, [contenteditable="true"], wa-input, wa-textarea, wa-select') ||
             focused.closest('[contenteditable="true"]')));
    }

    // Keep the current grid mounted while scrolling, including touch momentum.
    document.addEventListener('scroll', event => {
        if (event.target.id !== 'chapter-timeline-scroll') return;
        clearTimeout(scrollTimer);
        scrollTimer = setTimeout(() => {
            scrollTimer = null;
            sync();
        }, 200);
    }, {capture: true, passive: true});

    function swap(panel, list, incoming) {
        // Keep open editors (including unsaved fields and lazy-loaded content) alive.
        list.querySelectorAll('details[open][id]').forEach(open => {
            incoming.querySelector(`#${CSS.escape(open.id)}`)?.setAttribute('hx-preserve', 'true');
        });
        const viewport = panel.querySelector('#chapter-timeline-scroll');
        const scrollTop = viewport?.scrollTop;
        const top = viewport?.getBoundingClientRect().top;
        const anchor = viewport && Array.from(list.querySelectorAll('[data-timeline-type][id]'))
            .find(row => row.getBoundingClientRect().bottom > top);
        const offset = anchor ? anchor.getBoundingClientRect().top - top : 0;
        window.htmx.swap(list, incoming.outerHTML, {swapStyle: 'outerHTML', settleDelay: 0});
        if (!viewport) return;
        // Panels added above the reader must not move what they are looking at.
        const nextAnchor = anchor && document.getElementById(anchor.id);
        viewport.scrollTop = nextAnchor
            ? viewport.scrollTop + nextAnchor.getBoundingClientRect().top - viewport.getBoundingClientRect().top - offset
            : scrollTop;
    }

    async function sync() {
        const panel = document.querySelector('#chapter-timeline-content wa-tab-panel[name="timeline"]');
        const list = panel?.querySelector('#chapter-phrase-list');
        if (!list || fetching || scrollTimer !== null || editing(list) || !window.htmx) return;
        if (!forced) {
            if (revision === undefined || revision === handled ||
                (list.dataset.timelineRevision || null) === revision) return;
            const wait = spacing - (Date.now() - lastRefresh);
            if (wait > 0) {
                if (timer === null) timer = setTimeout(() => { timer = null; sync(); }, wait);
                return;
            }
        }
        const wasForced = forced;
        fetching = true;
        forced = false;
        lastRefresh = Date.now();
        const requested = revision;
        let succeeded = false;
        try {
            const response = await fetch(panel.getAttribute('hx-get'), {
                headers: {'HX-Request': 'true'}, cache: 'no-store',
            });
            if (!response.ok) throw new Error(`Timeline update failed (${response.status})`);
            const html = new DOMParser().parseFromString(await response.text(), 'text/html');
            const incoming = html.querySelector('#chapter-phrase-list');
            if (!incoming) throw new Error('Timeline update returned no panels');
            if (!list.isConnected || scrollTimer !== null || editing(list)) {
                forced ||= wasForced;
                return;
            }
            swap(panel, list, incoming);
            // The response may already be newer than the revision that asked for it.
            handled = requested;
            succeeded = true;
        } catch (error) {
            console.warn('Could not update chapter timeline', error);
        } finally {
            fetching = false;
            if (forced || (succeeded && revision !== requested)) sync();
        }
    }

    document.addEventListener('chapter:timeline-revision', event => {
        revision = event.detail.revision;
        sync();
    });
    document.addEventListener('chapter:timeline-update', () => { forced = true; sync(); });
    document.addEventListener('htmx:afterSwap', sync);
    document.addEventListener('focusout', () => setTimeout(sync, 0));
    document.addEventListener('dragstart', event => {
        if (event.target.closest('#chapter-phrase-list')) dragging = true;
    });
    document.addEventListener('dragend', () => { dragging = false; sync(); });
})();
