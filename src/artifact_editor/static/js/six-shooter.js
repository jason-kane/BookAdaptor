(() => {
    const labels = {textoviva_six_shooter: 'Six Shooter', textoviva_score: 'Score'};
    const selector = Object.keys(labels).map(key => `[data-workflow-action="${key}"]`).join(',');
    const button = key => document.querySelector(`[data-workflow-action="${key}"]`);
    function disableBoth(disabled) {
        for (const key of Object.keys(labels)) {
            const peer = button(key);
            if (peer) peer.disabled = disabled;
        }
    }
    const terminal = new Set();
    function prepare(control, message) {
        const task = JSON.parse(control.getAttribute('hx-vals'));
        let status = document.getElementById(`video-progress-${task.job_id}`);
        if (!status) {
            status = document.createElement('div');
            status.id = `video-progress-${task.job_id}`;
            status.setAttribute('role', 'status');
            status.setAttribute('aria-live', 'polite');
            control.after(status);
        }
        Object.assign(status.dataset, {videoJob: task.job_id, videoAction: task.action, videoState: 'submitting'});
        status.textContent = message;
    }
    document.addEventListener('click', event => {
        const control = event.target.closest?.(selector);
        if (control && !control.disabled) prepare(control, `Starting ${labels[control.dataset.workflowAction]}…`);
    }, true);
    document.addEventListener('htmx:wsAfterSend', event => {
        const control = event.detail.elt;
        const action = control?.dataset.workflowAction;
        if (!Object.hasOwn(labels, action)) return;
        disableBoth(true);
        prepare(control, `Submitting ${labels[action]}…`);
        control.disabled = true;
        control.dataset.workflowBusy = 'true';
        const id = JSON.parse(control.getAttribute('hx-vals')).job_id;
        window.setTimeout(() => {
            const status = document.getElementById(`video-progress-${id}`);
            if (status?.dataset.videoState === 'submitting') {
                status.textContent = `${labels[action]} was sent, but confirmation is delayed. Check the task queue before retrying.`;
            }
        }, 5000);
    });
    document.addEventListener('htmx:wsAfterMessage', () => {
        document.querySelectorAll('[data-video-action][data-video-state]').forEach(status => {
            const action = status.dataset.videoAction;
            if (!Object.hasOwn(labels, action)) return;
            const control = button(action);
            if (!control) return;
            const state = status.dataset.videoState;
            if (!['complete', 'failed', 'cancelled', 'paused'].includes(state) || terminal.has(status.dataset.videoJob)) return;
            const normalize = id => String(id).replaceAll('-', '');
            if (normalize(JSON.parse(control.getAttribute('hx-vals')).job_id) !== normalize(status.dataset.videoJob)) return;
            if (state === 'complete') disableBoth(false);
            terminal.add(status.dataset.videoJob);
            control.disabled = false;
            control.dataset.workflowBusy = 'false';
            control.textContent = state === 'complete' ? labels[action] : `Resume ${labels[action]}`;
            const task = JSON.parse(control.getAttribute('hx-vals'));
            task.job_id = crypto.randomUUID();
            control.setAttribute('hx-vals', JSON.stringify(task));
        });
    });
})();
