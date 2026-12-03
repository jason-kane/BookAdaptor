(() => {
    const sockets = new Map();
    const delays = new Map();
    let closed = false;

    function updatePanelTone(chapterNode) {
        const panel = chapterNode.closest('.source-audio-file');
        if (!panel) return;
        panel.dataset.needsReview = String(Number(chapterNode.dataset.reviewCount || 0) > 0);
    }

    function applyMessage(root, message) {
        if (message.type === 'snapshot') {
            const content = root.querySelector('[id^="source-timing-content-"]');
            if (!content) return;
            const template = document.createElement('template');
            template.innerHTML = message.html;
            const shared = [];
            for (const node of [...template.content.children]) {
                const id = node.id || '';
                if (!id.startsWith(`source-timing-chapter-${root.id}-`)) {
                    shared.push(node);
                    continue;
                }
                const placeholder = document.getElementById(id);
                if (!placeholder || placeholder.closest('.source-audio-file')?.dataset.sourceVoiceId !== root.id) continue;
                placeholder.replaceWith(node);
                updatePanelTone(node);
                window.htmx?.process(node);
            }
            content.replaceChildren(...shared);
            window.htmx?.process(content);
            return;
        }
        if (message.type !== 'patches') return;
        for (const item of message.items || []) {
            const current = document.getElementById(item.id);
            if (!current) continue;
            const chapterPatch = item.id.startsWith(`source-timing-chapter-${root.id}-`);
            const belongsToRoot = current.closest('section[data-source-timings-websocket]') === root;
            const belongsToVoice = current.closest('.source-audio-file')?.dataset.sourceVoiceId === root.id;
            if (chapterPatch ? !belongsToVoice : !belongsToRoot) continue;
            const replacement = document.createElement(item.tag);
            for (const [name, value] of Object.entries(item.attributes || {})) {
                replacement.setAttribute(name, value);
            }
            replacement.innerHTML = item.html || '';
            current.replaceWith(replacement);
            if (chapterPatch) updatePanelTone(replacement);
            window.htmx?.process(replacement);
        }
    }

    function connect(root) {
        const url = root.dataset.sourceTimingsWebsocket;
        if (closed || !url || sockets.has(root)) return;
        const socket = new WebSocket(url);
        sockets.set(root, socket);
        socket.addEventListener('open', () => delays.set(root, 1000));
        socket.addEventListener('message', event => {
            try { applyMessage(root, JSON.parse(event.data)); }
            catch (error) { console.error('Invalid source timing update', error); }
        });
        socket.addEventListener('close', () => {
            sockets.delete(root);
            if (closed || !root.isConnected) return;
            const delay = delays.get(root) || 1000;
            window.setTimeout(() => connect(root), delay);
            delays.set(root, Math.min(10000, delay * 2));
        });
    }

    function connectWithin(scope) {
        if (scope.matches?.('[data-source-timings-websocket]')) connect(scope);
        scope.querySelectorAll?.('[data-source-timings-websocket]').forEach(connect);
    }

    document.addEventListener('DOMContentLoaded', () => connectWithin(document));
    document.addEventListener('htmx:load', event => connectWithin(event.detail.elt));
    document.addEventListener('htmx:beforeSwap', event => {
        const target = event.detail.target;
        if (!target?.matches?.('[data-source-timings-websocket]')) return;
        const socket = sockets.get(target);
        if (socket) {
            sockets.delete(target);
            socket.close();
        }
    });
    window.addEventListener('pagehide', () => {
        closed = true;
        for (const socket of sockets.values()) socket.close();
        sockets.clear();
    });
    window.addEventListener('pageshow', event => {
        if (!event.persisted) return;
        closed = false;
        connectWithin(document);
    });
})();
