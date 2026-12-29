(() => {
    const socketUrl = document.currentScript?.dataset.websocket;
    const workflows = {
        textoviva_one_shot: ['textoviva-one-shot', 'One Shot'],
        textoviva_six_shooter: ['textoviva-six-shooter', 'Six Shooter'],
        textoviva_score: ['textoviva-score', 'Score'],
    };
    const handled = new Set();
    const normalize = id => String(id || '').replaceAll('-', '');

    function sync() {
        for (const [action, [containerId, label]] of Object.entries(workflows)) {
            const container = document.getElementById(containerId);
            const control = container?.querySelector('[data-workflow-action]');
            if (!control) continue;
            const task = JSON.parse(control.getAttribute('hx-vals'));
            const status = Array.from(document.querySelectorAll('[data-video-action][data-video-state]'))
                .find(item => item.dataset.videoAction === action && item.dataset.videoState === 'running'
                    && normalize(item.dataset.videoJob) === normalize(task.job_id));
            let pause = container.querySelector('[data-pause-workflow]');
            if (status && !pause) {
                pause = document.createElement('wa-button');
                pause.setAttribute('appearance', 'outlined');
                pause.dataset.pauseWorkflow = '';
                pause.textContent = 'Pause';
                control.after(pause);
            }
            if (pause) {
                pause.hidden = !status;
                if (status) pause.dataset.jobId = status.dataset.videoJob;
            }
            for (const item of document.querySelectorAll('[data-video-action][data-video-state="paused"]')) {
                if (item.dataset.videoAction !== action || handled.has(item.dataset.videoJob)) continue;
                if (normalize(task.job_id) !== normalize(item.dataset.videoJob)) continue;
                handled.add(item.dataset.videoJob);
                task.job_id = crypto.randomUUID();
                control.setAttribute('hx-vals', JSON.stringify(task));
                control.textContent = 'Resume ' + label;
                control.disabled = false;
                control.dataset.workflowBusy = 'false';
            }
        }
    }

    document.addEventListener('click', event => {
        const button = event.target.closest?.('[data-pause-workflow]');
        if (!button || button.disabled || !socketUrl) return;
        const job = button.dataset.jobId;
        button.disabled = true;
        button.textContent = 'Pausing…';
        const socket = new WebSocket(socketUrl);
        let acknowledged = false;
        const reset = () => {
            if (!acknowledged) {
                button.disabled = false;
                button.textContent = 'Pause';
                button.title = 'Pause request was not acknowledged. Try again.';
            }
        };
        const timeout = window.setTimeout(() => { socket.close(); reset(); }, 10000);
        socket.addEventListener('open', () => socket.send(JSON.stringify({action: 'pause_render_job', job_id: job})));
        socket.addEventListener('message', event => {
            let response;
            try { response = JSON.parse(event.data); } catch (_) { return; }
            if (response.job_id !== job) return;
            acknowledged = response.state === 'pause_requested';
            window.clearTimeout(timeout);
            socket.close();
            if (!acknowledged) reset();
        });
        socket.addEventListener('close', () => { window.clearTimeout(timeout); reset(); });
        socket.addEventListener('error', reset);
    });
    document.addEventListener('DOMContentLoaded', sync);
    document.addEventListener('htmx:wsAfterMessage', sync);
    document.addEventListener('htmx:afterSwap', sync);
})();
