(() => {
    const interval = 5000;
    const panelSelector = '#chapter-timeline-content wa-tab-panel[name="timeline"]';
    let active = false;
    let pending = false;
    let fetching = false;
    let timer = null;
    let lastRefresh = -Infinity;
    let dragging = false;

    function editing(list) {
        const focused = document.activeElement;
        return dragging || (focused && list.contains(focused) &&
            (focused.matches('input, textarea, select, [contenteditable="true"], wa-input, wa-textarea, wa-select') ||
             focused.closest('[contenteditable="true"]')));
    }

    function schedule() {
        if (timer !== null || fetching || (!active && !pending)) return;
        timer = setTimeout(refresh, Math.max(0, interval - (Date.now() - lastRefresh)));
    }

    async function refresh() {
        timer = null;
        const panel = document.querySelector(panelSelector);
        const list = panel?.querySelector('#chapter-phrase-list');
        if (!panel || !list || editing(list) || !window.htmx) {
            lastRefresh = Date.now();
            schedule();
            return;
        }
        fetching = true;
        pending = false;
        lastRefresh = Date.now();
        try {
            const response = await fetch(panel.getAttribute('hx-get'), {
                headers: {'HX-Request': 'true'}, cache: 'no-store',
            });
            if (!response.ok) throw new Error(`Timeline refresh: ${response.status}`);
            const html = new DOMParser().parseFromString(await response.text(), 'text/html');
            const incoming = html.querySelector('#chapter-phrase-list');
            if (!incoming) throw new Error('Timeline refresh returned no panels');
            if (!list.isConnected || editing(list)) {
                pending = true;
                return;
            }
            // Keep open editors (including unsaved fields and lazy-loaded content) alive.
            list.querySelectorAll('details[open][id]').forEach(open => {
                const replacement = incoming.querySelector(`#${CSS.escape(open.id)}`);
                if (replacement) replacement.setAttribute('hx-preserve', 'true');
            });
            const viewport = panel.querySelector('#chapter-timeline-scroll');
            const scrollTop = viewport?.scrollTop;
            const top = viewport?.getBoundingClientRect().top;
            const anchor = viewport && Array.from(list.querySelectorAll('[data-timeline-type][id]'))
                .find(row => row.getBoundingClientRect().bottom > top);
            const offset = anchor ? anchor.getBoundingClientRect().top - top : 0;
            window.htmx.swap(list, incoming.outerHTML, {swapStyle: 'outerHTML', settleDelay: 0});
            // Timeline initialization may select the URL's image; preserve the reader's position.
            if (viewport) {
                const nextAnchor = anchor && document.getElementById(anchor.id);
                viewport.scrollTop = nextAnchor
                    ? viewport.scrollTop + nextAnchor.getBoundingClientRect().top - viewport.getBoundingClientRect().top - offset
                    : scrollTop;
            }
        } catch (error) {
            pending = true;
            console.warn('Could not refresh One Shot timeline', error);
        } finally {
            fetching = false;
            schedule();
        }
    }

    function inspectProgress() {
        const button = document.querySelector('#textoviva-one-shot [data-workflow-action="textoviva_one_shot"]');
        if (!button) return;
        let job;
        try { job = JSON.parse(button.getAttribute('hx-vals')).job_id; }
        catch (_) { return; }
        const status = document.getElementById(`video-progress-${job}`);
        if (!status || status.dataset.videoAction !== 'textoviva_one_shot' || !status.dataset.videoState) return;
        active = !['complete', 'failed', 'cancelled'].includes(status.dataset.videoState);
        pending = true;
        schedule();
    }

    // Capture before the player clears a completed job's progress element.
    document.addEventListener('htmx:wsAfterMessage', inspectProgress, true);
    document.addEventListener('DOMContentLoaded', inspectProgress);
    document.addEventListener('dragstart', event => {
        if (event.target.closest('#chapter-phrase-list')) dragging = true;
    });
    document.addEventListener('dragend', () => { dragging = false; schedule(); });
})();
