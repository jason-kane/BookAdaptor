(() => {
    const home = document.getElementById('book-character-queues-home');
    const queues = document.getElementById('book-character-queues');
    if (!home || !queues) return;
    const status = queues.querySelector('[data-training-output-status]');
    const output = queues.querySelector('[data-training-output]');
    let pending = false, endpoint = '', socket, reconnect, delay = 1000, closed = false;
    function connect() {
        if (!endpoint || closed) return;
        socket = new WebSocket(endpoint);
        const current = socket;
        current.addEventListener('open', () => { delay = 1000; });
        current.addEventListener('message', event => {
            if (current !== socket) return;
            const data = JSON.parse(event.data);
            const follow = output.scrollHeight - output.scrollTop - output.clientHeight < 24;
            status.textContent = data.state === 'idle' ? 'No training run yet.'
                : 'Training · ' + data.state + (data.error ? ' · ' + data.error : '');
            output.hidden = !data.output;
            if (output.textContent !== data.output) {
                output.textContent = data.output || '';
                if (follow) output.scrollTop = output.scrollHeight;
            }
        });
        current.addEventListener('close', () => {
            if (current !== socket || !endpoint || closed) return;
            status.textContent = 'Reconnecting to training output…';
            reconnect = window.setTimeout(connect, delay);
            delay = Math.min(10000, delay * 2);
        });
    }
    function setEndpoint(url) {
        if (endpoint === url) return;
        endpoint = url;
        window.clearTimeout(reconnect);
        const previous = socket;
        socket = null;
        previous?.close();
        delay = 1000;
        status.textContent = url ? 'Connecting to training output…' : 'No training run yet.';
        output.textContent = '';
        output.hidden = true;
        connect();
    }
    function place() {
        pending = false;
        const slot = [...document.querySelectorAll('[data-character-queue-slot]')]
            .find(element => element.getBoundingClientRect().width > 0);
        const target = slot || home;
        if (queues.parentElement !== target) target.append(queues);
        setEndpoint(slot?.dataset.trainingOutputUrl || '');
    }
    function schedule() {
        if (pending) return;
        pending = true;
        window.requestAnimationFrame(place);
    }
    document.addEventListener('htmx:afterSwap', schedule);
    document.addEventListener('htmx:load', schedule);
    document.addEventListener('wa-tab-show', schedule);
    window.addEventListener('resize', schedule);
    window.addEventListener('pagehide', () => {
        closed = true;
        window.clearTimeout(reconnect);
        socket?.close();
    });
    window.addEventListener('pageshow', event => {
        if (event.persisted) { closed = false; connect(); }
    });
    schedule();
})();
