(() => {
    const chapter = location.pathname.replace(/\/director(?:-review)?(?:\/.*)?$/, '');
    const key = `director-message-history:${chapter}`;
    const drawer = document.getElementById('director-message-drawer');
    if (!drawer) return;
    let view = { kind: 'preparation', open: false, top: 0 };
    try { view = { ...view, ...JSON.parse(localStorage.getItem(`${key}:drawer`) || '{}') }; } catch { /* Use defaults. */ }
    let fallback = [];
    function read() {
        try {
            const rows = JSON.parse(localStorage.getItem(key) || '[]');
            return Array.isArray(rows) ? rows.filter(row => row && typeof row.message === 'string'
                && ['preparation', 'loop'].includes(row.kind) && Number.isFinite(row.at)).slice(-500) : [];
        } catch { return fallback; }
    }
    function rememberView() {
        view.open = drawer.open;
        view.top = drawer.querySelector('[data-director-history-scroll]').scrollTop;
        try { localStorage.setItem(`${key}:drawer`, JSON.stringify(view)); } catch { /* Keep in memory. */ }
    }
    function render(rows) {
        drawer.label = view.kind === 'loop' ? 'Loop message history' : 'Preparation message history';
        const scroll = drawer.querySelector('[data-director-history-scroll]');
        const top = scroll.scrollTop;
        const height = scroll.scrollHeight;
        const list = drawer.querySelector('[data-director-history-list]');
        const fragment = document.createDocumentFragment();
        const timeline = rows.filter(row => row.kind === view.kind).slice().reverse();
        timeline.forEach((row, index) => {
            const item = document.createElement('li');
            item.style.cssText = 'position:relative;padding:.5rem .5rem 1rem;overflow-wrap:anywhere';
            if (index === 0) {
                item.setAttribute('data-current-message-entry', '');
                item.style.background = '#eeecf8';
                item.style.borderRadius = '.4rem';
            }
            const dot = document.createElement('span');
            dot.textContent = '●';
            dot.setAttribute('aria-hidden', 'true');
            dot.style.cssText = 'position:absolute;left:-1.7rem;color:#5c56aa;background:white';
            const stamp = document.createElement('time');
            const date = new Date(row.at);
            stamp.dateTime = date.toISOString();
            stamp.title = date.toLocaleString();
            stamp.textContent = date.toLocaleTimeString(undefined, { hour12: false, hour: '2-digit', minute: '2-digit', second: '2-digit' });
            stamp.style.cssText = 'font-variant-numeric:tabular-nums;font-weight:600';
            const gap = document.createElement('small');
            const older = timeline[index + 1];
            const seconds = older ? Math.max(0, Math.floor((row.at - older.at) / 1000)) : 0;
            gap.textContent = `${index === 0 ? ' · Current' : ''}${older ? ` · ${seconds}s after previous update` : ''}`;
            const message = document.createElement('div');
            message.textContent = row.message;
            item.append(dot, stamp, gap, message);
            fragment.append(item);
        });
        list.replaceChildren(fragment);
        drawer.querySelector('[data-director-history-empty]').hidden = timeline.length > 0;
        scroll.scrollTop = top < 32 ? 0 : Math.max(0, top + scroll.scrollHeight - height);
        for (const button of document.querySelectorAll('[data-director-message-history]')) {
            button.setAttribute('aria-expanded', String(drawer.open && button.dataset.historyKind === view.kind));
        }
    }
    function sync() {
        const panels = [...document.querySelectorAll('[data-director-message-history]')];
        const rows = read();
        for (const panel of panels) {
            const kind = panel.dataset.historyKind;
            const message = panel.querySelector('[data-director-current-message]').textContent.replace(/\s+/g, ' ').trim();
            const previous = rows.slice().reverse().find(row => row.kind === kind);
            if (message && (!previous || previous.message !== message)) rows.push({ kind, message, at: Date.now() });
        }
        rows.splice(0, Math.max(0, rows.length - 500));
        fallback = rows;
        try { localStorage.setItem(key, JSON.stringify(rows)); } catch { /* In-memory history still works. */ }
        render(rows);
    }
    document.addEventListener('click', event => {
        const button = event.target.closest('[data-director-message-history]');
        if (!button) return;
        view.kind = button.dataset.historyKind;
        drawer.open = true;
        drawer.querySelector('[data-director-history-scroll]').scrollTop = 0;
        sync();
        rememberView();
    });
    drawer.addEventListener('wa-after-hide', () => { rememberView(); render(read()); });
    document.addEventListener('htmx:beforeSwap', rememberView);
    document.addEventListener('htmx:afterSwap', sync);
    window.addEventListener('storage', event => { if (event.key === key) sync(); });
    drawer.open = view.open;
    drawer.querySelector('[data-director-history-scroll]').scrollTop = view.top;
    sync();
})();
