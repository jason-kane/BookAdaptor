(() => {
    const panel = document.getElementById('cpu-job-queue');
    if (!panel) return;
    const toggle = document.getElementById('cpu-queue-toggle');
    let dragging = null;
    let deferredPlan = null;
    function moveTask(item, target, position) {
        if (!target || item === target || item.parentElement !== target.parentElement
                || item.dataset.state !== 'queued' || target.dataset.state !== 'queued') return;
        document.dispatchEvent(new CustomEvent('cpu:reorder-send', {detail: {
            job_id: item.dataset.jobId, target_job_id: target.dataset.jobId, position,
        }}));
    }
    function finishDrag() {
        dragging?.classList.remove('is-task-dragging');
        dragging = null;
        panel.querySelectorAll('.cpu-queue-row').forEach(item => { delete item.dataset.dropPosition; });
        if (deferredPlan) {
            const plan = deferredPlan;
            deferredPlan = null;
            renderPlan(plan);
        }
    }
    function animationThumbnail(task, message = task.message || '') {
        if (!['chapter_missing_animations', 'textoviva_regenerate_animation',
              'textoviva_missing_animation'].includes(task.action)) return '';
        if (task.thumbnail_url) return task.thumbnail_url;
        const index = task.image_index
            ?? message.match(/(?:image|shot)\s+(\d+)/i)?.[1]
            ?? task.thumbnail_image_index;
        if (index === undefined || index === null || !/^\d+$/.test(String(index))) return '';
        const chapter = task.chapter || {};
        const author = task.author || chapter.author;
        const title = task.title || chapter.title;
        const number = task.chapter_number || chapter.chapter_number;
        const language = task.language || chapter.language;
        if (!author || !title || !number || !language) return '';
        return `/library/${encodeURIComponent(author)}/${encodeURIComponent(title)}/${encodeURIComponent(number)}/${encodeURIComponent(language)}/images/128/${index}.png`;
    }
    function taskLabel(task) {
        const label = ['textoviva_one_shot', 'textoviva_six_shooter', 'textoviva_score'].includes(task.action)
            ? `${task.action === 'textoviva_score' ? 'Score' : task.action === 'textoviva_six_shooter' ? 'Six Shooter' : 'One Shot'} · ${task.title} · Chapter ${task.chapter_number}`
            : task.label || [task.title, task.chapter_number && `Chapter ${task.chapter_number}`].filter(Boolean).join(' · ') || 'Chapter render';
        const pid = Number(task.pid);
        return task.state === 'running' && Number.isSafeInteger(pid) && pid > 0
            ? `${label} · PID ${pid} (container)` : label;
    }
    function row(task, state) {
        const item = document.createElement('div');
        item.className = 'cpu-queue-row';
        item.dataset.jobId = task.job_id;
        item.dataset.state = task.state || state;
        item.dataset.retryable = String(Boolean(task.retryable));
        item.dataset.cancellable = String(Boolean(task.cancellable));
        item.draggable = item.dataset.state === 'queued';
        if (item.draggable) {
            item.setAttribute('tabindex', '0');
            item.title = 'Drag to reorder queued tasks. Alt + Up/Down also moves this task.';
            item.addEventListener('dragstart', event => {
                if (event.target.closest?.('wa-button, button, a, input, textarea, select')) {
                    event.preventDefault();
                    return;
                }
                dragging = item;
                item.classList.add('is-task-dragging');
                if (event.dataTransfer) {
                    event.dataTransfer.effectAllowed = 'move';
                    event.dataTransfer.setData('text/plain', item.dataset.jobId);
                }
            });
            item.addEventListener('dragover', event => {
                if (!dragging || dragging === item || dragging.parentElement !== item.parentElement) return;
                event.preventDefault();
                const bounds = item.getBoundingClientRect();
                item.dataset.dropPosition = event.clientY < bounds.top + bounds.height / 2 ? 'before' : 'after';
                if (event.dataTransfer) event.dataTransfer.dropEffect = 'move';
            });
            item.addEventListener('dragleave', () => { delete item.dataset.dropPosition; });
            item.addEventListener('drop', event => {
                if (!dragging || dragging.parentElement !== item.parentElement) return;
                event.preventDefault();
                event.stopPropagation();
                moveTask(dragging, item, item.dataset.dropPosition || 'before');
                finishDrag();
            });
            item.addEventListener('dragend', finishDrag);
            item.addEventListener('keydown', event => {
                if (event.target !== item || !event.altKey || !['ArrowUp', 'ArrowDown'].includes(event.key)) return;
                event.preventDefault();
                moveTask(item, event.key === 'ArrowUp' ? item.previousElementSibling : item.nextElementSibling,
                    event.key === 'ArrowUp' ? 'before' : 'after');
            });
        }
        const thumbnailUrl = animationThumbnail(task);
        if (thumbnailUrl) {
            item.classList.add('has-animation-thumbnail');
            const thumbnail = document.createElement('img');
            thumbnail.className = 'cpu-queue-thumbnail';
            thumbnail.src = thumbnailUrl;
            thumbnail.alt = `Image ${task.image_index ?? task.message?.match(/(?:image|shot)\s+(\d+)/i)?.[1] ?? task.thumbnail_image_index ?? ''}`;
            thumbnail.loading = 'lazy';
            item.append(thumbnail);
        }
        const label = document.createElement('p');
        label.className = 'cpu-queue-label';
        label.textContent = taskLabel(task);
        label.title = label.textContent;
        item.append(label);
        const message = document.createElement('p');
        message.className = 'cpu-queue-message';
        message.textContent = window.TaskTiming?.cleanMessage(task.message) || task.message || (task.worker_id ? `Worker ${task.worker_id}` : state);
        message.title = message.textContent;
        item.append(message);
        if (task.cancellable) {
            const cancel = document.createElement('wa-button');
            cancel.setAttribute('size', 'small');
            cancel.setAttribute('appearance', 'plain');
            cancel.setAttribute('variant', 'danger');
            cancel.className = 'cpu-queue-cancel';
            cancel.dataset.cpuCancel = '';
            cancel.innerHTML = '<wa-icon name="trash" aria-hidden="true"></wa-icon>';
            cancel.setAttribute('aria-label', `Cancel ${label.textContent}`);
            cancel.title = 'Cancel this task';
            cancel.addEventListener('click', () => {
                if (cancel.disabled) return;
                const running = item.dataset.state !== 'queued';
                if (running && !window.confirm(
                    `Cancel running task “${label.textContent}”?\n\nThis stops it immediately and cancels queued child work. Partial output files may remain. A GPU request already running may finish.`
                )) return;
                cancel.disabled = true;
                cancel.title = 'Cancelling task';
                document.dispatchEvent(new CustomEvent('cpu:cancel-send', {
                    detail: {job_id: task.job_id, allow_running: running},
                }));
            });
            item.append(cancel);
        }
        if (item.dataset.state === 'failed') {
            const dismiss = document.createElement('wa-button');
            dismiss.setAttribute('size', 'small');
            dismiss.setAttribute('appearance', 'plain');
            dismiss.setAttribute('variant', 'danger');
            dismiss.className = 'cpu-queue-cancel';
            dismiss.dataset.cpuDismiss = '';
            dismiss.innerHTML = '<wa-icon name="trash" aria-hidden="true"></wa-icon>';
            dismiss.setAttribute('aria-label', `Remove failed task ${label.textContent}`);
            dismiss.title = 'Remove this failed task';
            dismiss.addEventListener('click', () => {
                if (dismiss.disabled) return;
                dismiss.disabled = true;
                document.dispatchEvent(new CustomEvent('cpu:dismiss-send', {
                    detail: {job_id: task.job_id},
                }));
            });
            item.append(dismiss);
            const copy = document.createElement('wa-button');
            copy.setAttribute('size', 'small');
            copy.setAttribute('appearance', 'plain');
            copy.className = 'cpu-queue-copy';
            copy.setAttribute('aria-label', `Copy debug information for ${label.textContent}`);
            copy.title = 'Copy debug information';
            copy.innerHTML = '<wa-icon name="copy" aria-hidden="true"></wa-icon>';
            copy.addEventListener('click', async () => {
                const chapter = task.chapter || {};
                const chapterLabel = [chapter.author, chapter.title,
                    chapter.chapter_number && `Chapter ${chapter.chapter_number}`, chapter.language]
                    .filter(Boolean).join(' / ');
                const details = [
                    ['Task', task.label || label.textContent],
                    ['State', task.state || state],
                    ['Action', task.action],
                    ['Job ID', task.job_id],
                    ['Batch ID', task.batch_id],
                    ['Parent Job ID', task.parent_job_id],
                    ['Worker ID', task.worker_id],
                    ['PID (container)', task.pid],
                    ['Chapter', chapterLabel || undefined],
                    ['Started at', task.started_at ? new Date(Number(task.started_at) * 1000).toISOString() : undefined],
                    ['Duration seconds', task.duration_seconds],
                    ['Timing', task.timing ? JSON.stringify(task.timing) : undefined],
                    ['Timing key', task.timing_key],
                    ['Error', task.message],
                    ['Debug details', task.debug_details],
                ].filter(([, value]) => value !== undefined && value !== null && value !== '');
                const text = `CPU task debug information\n${details.map(([key, value]) => `${key}: ${value}`).join('\n')}`;
                try {
                    if (navigator.clipboard?.writeText) {
                        await navigator.clipboard.writeText(text);
                    } else {
                        const field = document.createElement('textarea');
                        field.value = text;
                        field.setAttribute('readonly', '');
                        field.style.position = 'fixed';
                        field.style.opacity = '0';
                        document.body.append(field);
                        field.select();
                        const copied = document.execCommand('copy');
                        field.remove();
                        if (!copied) throw new Error('Clipboard copy was rejected');
                    }
                    copy.title = 'Debug information copied';
                } catch (_) {
                    copy.title = 'Copy failed';
                }
                setTimeout(() => { copy.title = 'Copy debug information'; }, 1800);
            });
            item.append(copy);
        }
        if (task.retryable && ['failed', 'complete', 'cancelled'].includes(item.dataset.state)) {
            const retry = document.createElement('wa-button');
            retry.setAttribute('size', 'small');
            retry.setAttribute('appearance', 'plain');
            retry.className = 'cpu-queue-retry';
            retry.dataset.cpuRetry = '';
            const retryLabel = item.dataset.state === 'complete' ? 'Run again' : 'Retry';
            retry.setAttribute('aria-label', `${retryLabel} ${label.textContent}`);
            retry.title = 'Run this task again with the same inputs';
            retry.textContent = retryLabel;
            retry.addEventListener('click', () => {
                if (retry.disabled) return;
                retry.disabled = true;
                retry.title = 'Queueing a retry…';
                document.dispatchEvent(new CustomEvent('cpu:retry-request', {
                    detail: {job_id: task.job_id},
                }));
            });
            item.append(retry);
        }
        if (!['failed', 'cancelled', 'cancelling'].includes(item.dataset.state)
                && (task.timing || task.percent !== undefined || task.state === 'running')) {
            const progress = document.createElement('wa-progress-bar');
            progress.setAttribute('aria-label', `${label.textContent} progress`);
            const eta = document.createElement('span');
            eta.className = 'task-timing-label';
            const stats = document.createElement('small');
            stats.className = 'task-timing-stats';
            item.append(progress, eta, stats);
            window.TaskTiming?.bind(progress, task, eta, {statsElement: stats});
        }
        return item;
    }
    function updateRow(existing, task, state) {
        const currentState = task.state || state;
        const retryable = String(Boolean(task.retryable));
        if (existing.dataset.state !== currentState || existing.dataset.retryable !== retryable
                || existing.dataset.cancellable !== String(Boolean(task.cancellable))) {
            return row(task, state);
        }
        const label = taskLabel(task);
        const message = window.TaskTiming?.cleanMessage(task.message)
            || task.message || (task.worker_id ? `Worker ${task.worker_id}` : state);
        const labelElement = existing.querySelector('.cpu-queue-label');
        const messageElement = existing.querySelector('.cpu-queue-message');
        const thumbnailUrl = animationThumbnail(task);
        let thumbnail = existing.querySelector('.cpu-queue-thumbnail');
        if (thumbnailUrl && !thumbnail) {
            thumbnail = document.createElement('img');
            thumbnail.className = 'cpu-queue-thumbnail';
            thumbnail.loading = 'lazy';
            existing.prepend(thumbnail);
        } else if (!thumbnailUrl && thumbnail) {
            thumbnail.remove();
            existing.classList.remove('has-animation-thumbnail');
        }
        if (thumbnailUrl && thumbnail) {
            if (thumbnail.getAttribute('src') !== thumbnailUrl) thumbnail.src = thumbnailUrl;
            thumbnail.alt = `Image ${task.image_index ?? task.message?.match(/(?:image|shot)\s+(\d+)/i)?.[1] ?? task.thumbnail_image_index ?? ''}`;
            existing.classList.add('has-animation-thumbnail');
        }
        if (labelElement) {
            labelElement.textContent = label;
            labelElement.title = label;
        }
        if (messageElement) {
            messageElement.textContent = message;
            messageElement.title = message;
        }
        const progress = existing.querySelector('wa-progress-bar');
        if (progress && window.TaskTiming) {
            window.TaskTiming.bind(progress, task, existing.querySelector('.task-timing-label'), {
                statsElement: existing.querySelector('.task-timing-stats'),
            });
        }
        return existing;
    }
    function updateResources(metrics = {}) {
        const valid = value => Number.isFinite(value) && value >= 0;
        const percent = value => `${Math.round(value)}%`;
        const gib = value => (value / 1024).toFixed(1);
        function meter(name, value, label, description) {
            const row = panel.querySelector(`[data-resource="${name}"]`);
            if (!row) return;
            const available = valid(value);
            const bar = row.querySelector('meter');
            bar.value = available ? Math.min(100, value) : 0;
            row.dataset.available = String(available);
            row.dataset.level = available && value >= 90 ? 'high' : available && value >= 70 ? 'medium' : 'normal';
            row.querySelector('output').textContent = label;
            row.title = description;
            bar.setAttribute('aria-valuetext', available ? label : 'Unavailable');
        }
        const cpu = metrics.cpu_percent;
        meter('cpu', cpu, valid(cpu) ? percent(cpu) : '—',
            'Host CPU busy time across all logical CPUs. I/O wait is shown separately.');
        for (const [name, prefix] of [['memory', 'RAM'], ['swap', 'Swap']]) {
            const used = metrics[`${name}_used_mib`], total = metrics[`${name}_total_mib`];
            const available = valid(used) && valid(total) && total > 0;
            const disabled = name === 'swap' && total === 0;
            meter(name, available ? used / total * 100 : disabled ? 0 : null,
                available ? `${gib(used)} / ${gib(total)} GiB` : disabled ? 'Off' : '—',
                name === 'memory' ? 'Host RAM used, excluding available and reclaimable memory.'
                    : 'Host swap allocation. Allocated swap alone does not indicate active swapping.');
        }
        const cores = Array.isArray(metrics.core_percent) ? metrics.core_percent.filter(valid) : [];
        const map = document.getElementById('cpu-core-map');
        if (map) {
            map.replaceChildren(...cores.map((value, index) => {
                const cell = document.createElement('span');
                cell.className = 'cpu-core-cell';
                cell.dataset.level = value >= 90 ? 'high' : value >= 70 ? 'medium' : value >= 30 ? 'busy' : 'idle';
                cell.title = `Logical CPU ${index}: ${percent(value)}`;
                return cell;
            }));
            map.title = 'One cell per logical CPU: green = headroom, amber = busy, red = near capacity.';
        }
        const status = document.getElementById('cpu-pressure-status');
        if (status) {
            const pressure = metrics.cpu_pressure_percent;
            const waiting = metrics.io_wait_percent;
            const hot = cores.filter(value => value >= 90).length;
            const state = !valid(cpu) ? 'Sampling host CPU…'
                : cpu >= 90 ? 'CPU near capacity'
                : valid(pressure) && pressure >= 10 ? 'CPU contention'
                : valid(waiting) && waiting >= 15 ? 'I/O wait'
                : hot ? `${hot} logical CPU${hot === 1 ? '' : 's'} near capacity`
                : 'CPU headroom';
            const details = [];
            if (valid(pressure)) details.push(`${Math.round(pressure)}% waiting`);
            if (valid(waiting) && waiting >= 5) details.push(`${Math.round(waiting)}% I/O wait`);
            status.textContent = [state, ...details].join(' · ');
            status.dataset.level = cpu >= 90 || (valid(pressure) && pressure >= 10) ? 'high' : 'normal';
            status.title = 'Host metrics, including other applications. Waiting is the share of the last 10 seconds when runnable work was delayed for CPU (Linux pressure). I/O wait is idle CPU time waiting for I/O. Per-core activity can reveal a single-thread bottleneck even with overall headroom.';
        }
    }
    const submitted = new Map();
    let lastPlan = {running_count: 0, queued_count: 0, render_count: 0, renders: []};
    function renderPlan(plan) {
        // A periodic refresh must not detach the DOM node being dragged.
        if (dragging) { deferredPlan = plan; return; }
        lastPlan = plan;
        const observed = new Set(['renders', 'running', 'jobs', 'failed', 'completed']
            .flatMap(key => (plan[key] || []).map(task => task.job_id)));
        for (const id of observed) submitted.delete(id);
        plan = {...plan, renders: [...submitted.values(), ...(plan.renders || [])],
            render_count: (Number(plan.render_count) || 0) + submitted.size};
        updateResources(plan.metrics);
        const hardware = plan.hardware;
        if (hardware?.cpu_name) {
            const model = hardware.cpu_name.replace(/^AMD\s+/, '').replace(/\s+\d+-Core Processor$/, '').trim();
            const title = panel.querySelector('[data-cpu-model]');
            if (title) title.textContent = model;
            const total = hardware.memory_total_mib;
            const capacity = Number.isFinite(total) && total > 0 ? `${Math.round(total / 1024)} GB RAM` : '';
            const memory = panel.querySelector('[data-cpu-capacity]');
            if (memory) {
                memory.textContent = capacity;
                memory.hidden = !capacity;
            }
            panel.setAttribute('aria-label', `${model} ${capacity} queue`.replace(/\s+/g, ' '));
        }
        const renders = Number(plan.render_count) || 0;
        const count = document.getElementById('cpu-queue-count');
        const total = plan.running_count + plan.queued_count + renders;
        count.textContent = total || '';
        count.dataset.queueTotal = total;
        count.title = `${count.textContent || 0} active or queued tasks`;
        const summary = document.getElementById('cpu-queue-summary');
        summary.textContent = plan.workers
            ? `${plan.running_count}/${plan.workers} workers active · ${plan.queued_count} queued${renders ? ` · ${renders} video ${renders === 1 ? 'task' : 'tasks'}` : ''}`
            : 'CPU workers are stopped';
        summary.title = summary.textContent;
        for (const [name, tasks, state] of [
            ['renders', plan.renders, 'Preparing video'], ['running', plan.running, 'running'],
            ['pending', plan.jobs, 'queued'], ['failed', plan.failed, 'failed'],
            ['completed', plan.completed, 'complete'],
        ]) {
            const container = document.getElementById(`cpu-queue-${name}`);
            const previous = new Map([...container.children]
                .filter(child => child.dataset.jobId).map(child => [child.dataset.jobId, child]));
            const incoming = tasks || [];
            const currentIds = new Set(incoming.map(task => task.job_id));
            const rows = incoming.map(task => {
                const existing = previous.get(task.job_id);
                return existing && !existing.classList.contains('cpu-queue-row-fading')
                    ? updateRow(existing, task, state) : row(task, state);
            });
            container.replaceChildren(...rows);
        }
    }
    document.addEventListener('cpu:queue-plan', ({detail: plan}) => renderPlan(plan));
    document.addEventListener('cpu:reorder-result', ({detail: result}) => {
        if (result.state !== 'cpu_reorder_rejected') return;
        const item = [...panel.querySelectorAll('.cpu-queue-row[data-job-id]')]
            .find(row => row.dataset.jobId === result.job_id);
        const message = item?.querySelector('.cpu-queue-message');
        if (message) message.textContent = result.message || 'Queue move failed';
    });
    document.addEventListener('htmx:wsAfterSend', event => {
        const button = event.detail.elt;
        const group = button?.closest('[data-chapter-assets], #textoviva-one-shot');
        if (!group) return;
        let task;
        try { task = JSON.parse(event.detail.message); } catch (_) { return; }
        if (!task?.job_id || !(task.action?.startsWith('chapter_') || ['textoviva_one_shot', 'textoviva_six_shooter', 'textoviva_score'].includes(task.action))) return;
        submitted.set(task.job_id, {...task,
            label: ['textoviva_one_shot', 'textoviva_six_shooter', 'textoviva_score'].includes(task.action) ? `${task.action === 'textoviva_score' ? 'Score' : task.action === 'textoviva_six_shooter' ? 'Six Shooter' : 'One Shot'} · ${task.title} · Chapter ${task.chapter_number}` : task.label,
            state: 'submitting', message: 'Submitting…'});
        renderPlan(lastPlan);
        if (toggle) {
            panel.classList.remove('is-minimized');
            toggle.setAttribute('aria-expanded', 'true');
            toggle.setAttribute('aria-label', 'Minimize CPU queue');
            toggle.title = 'Minimize CPU queue';
        }
    });
    document.addEventListener('htmx:wsAfterMessage', () => {
        let changed = false;
        for (const [id, task] of submitted) {
            const status = document.getElementById(`video-progress-${id}`);
            const state = status?.dataset.videoState;
            if (!state || state === task.state) continue;
            submitted.set(id, {...task, state, message: status.textContent.trim(),
                cancellable: ['queued', 'running'].includes(state)});
            changed = true;
        }
        if (changed) renderPlan(lastPlan);
    });
    document.addEventListener('cpu:retry-result', ({detail: result}) => {
        const row = [...panel.querySelectorAll('.cpu-queue-row[data-job-id]')]
            .find(item => item.dataset.jobId === result.job_id);
        const button = row?.querySelector('[data-cpu-retry]');
        if (!button) return;
        if (result.state === 'cpu_retry_queued') {
            button.textContent = 'Queued';
            button.title = 'Retry queued with the same inputs';
            return;
        }
        button.disabled = false;
        button.title = result.message || 'Retry this task';
    });
    document.addEventListener('cpu:retry-request', ({detail}) => {
        document.dispatchEvent(new CustomEvent('cpu:retry-send', {detail}));
    });
    document.addEventListener('cpu:cancel-result', ({detail: result}) => {
        const item = [...panel.querySelectorAll('.cpu-queue-row[data-job-id]')]
            .find(row => row.dataset.jobId === result.job_id);
        const button = item?.querySelector('[data-cpu-cancel]');
        if (!button) return;
        if (result.state === 'cpu_cancel_rejected') {
            button.disabled = false;
            button.title = result.message || 'Cancellation failed';
            const message = item.querySelector('.cpu-queue-message');
            if (message) message.textContent = button.title;
        } else {
            button.title = result.state === 'cpu_cancelled' ? 'Task cancelled' : 'Cancelling task';
        }
    });
    document.addEventListener('cpu:dismiss-result', ({detail: result}) => {
        const item = [...panel.querySelectorAll('.cpu-queue-row[data-job-id]')]
            .find(row => row.dataset.jobId === result.job_id);
        if (!item) return;
        if (result.state === 'cpu_failure_dismissed') {
            item.remove();
        } else {
            const button = item.querySelector('[data-cpu-dismiss]');
            if (button) {
                button.disabled = false;
                button.title = result.message || 'Removal failed';
            }
        }
    });
})();
