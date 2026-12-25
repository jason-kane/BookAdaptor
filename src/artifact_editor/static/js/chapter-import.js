(() => {
    const oneShotJobKey = 'textoviva-one-shot-job';

    function restoreOneShotProgressTarget() {
        const container = document.getElementById('textoviva-one-shot');
        if (!container) return;
        const activeStatus = document.querySelector(
            '#textoviva-one-shot [data-video-job][data-video-action="textoviva_one_shot"][data-video-state="running"], ' +
            '#textoviva-one-shot [data-video-job][data-video-action="textoviva_one_shot"][data-video-state="queued"], ' +
            '#chapter-job-progress [data-video-job][data-video-action="textoviva_one_shot"][data-video-state="running"], ' +
            '#chapter-job-progress [data-video-job][data-video-action="textoviva_one_shot"][data-video-state="queued"]'
        );
        if (activeStatus) {
            sessionStorage.setItem(oneShotJobKey, activeStatus.dataset.videoJob);
            container.querySelector('wa-button')?.after(activeStatus);
            return;
        }
        const jobId = sessionStorage.getItem(oneShotJobKey);
        if (!jobId || document.getElementById(`video-progress-${jobId}`)) return;
        const target = document.createElement('div');
        target.id = `video-progress-${jobId}`;
        target.setAttribute('role', 'status');
        target.setAttribute('aria-live', 'polite');
        container.querySelector('wa-button')?.after(target);
    }

    restoreOneShotProgressTarget();
    document.addEventListener('DOMContentLoaded', restoreOneShotProgressTarget);
    document.addEventListener('htmx:afterSwap', restoreOneShotProgressTarget);

    const workflowSocketUrl = document.currentScript?.dataset.workflowWebsocket;
    const workflowStatusUrl = document.currentScript?.dataset.workflowStatus;
    let workflowSocket;
    let workflowReconnect;
    let workflowReconnectDelay = 1000;
    let workflowSocketClosed = false;

    function applyPrerequisites(prerequisites) {
        document.querySelectorAll('[data-workflow-action]').forEach(button => {
            const action = button.dataset.workflowAction;
            if (!Object.hasOwn(prerequisites, action)) return;
            const reason = prerequisites[action];
            const control = button.closest('[data-workflow-control]');
            // The timeline loads separately. Keep server-rendered links until it arrives.
            const list = document.getElementById('chapter-phrase-list');
            if (reason !== 'Missing sound' || list) {
                control?.querySelectorAll?.('[data-missing-sound-link]').forEach(link => link.remove());
            }
            if (reason === 'Missing sound' && control && list) {
                for (const sound of list.querySelectorAll('[data-sound-ready="false"]')) {
                    const link = document.createElement('a');
                    link.dataset.missingSoundLink = '';
                    link.href = `#${sound.id}`;
                    link.title = sound.querySelector('.sound-clip-label').textContent;
                    const label = link.title.length > 80 ? link.title.slice(0, 79) + '…' : link.title;
                    link.textContent = `Missing sound #${sound.dataset.timelineIndex}` + (label ? ' · ' + label : '');
                    control.append(link);
                }
            }
            button.disabled = Boolean(reason) || button.dataset.workflowBusy === 'true';
            for (const target of [button, button.closest('[data-workflow-control]')]) {
                if (!target) continue;
                if (reason) target.setAttribute('title', reason);
                else target.removeAttribute('title');
            }
        });
    }

    async function refreshPrerequisites() {
        if (!workflowStatusUrl) return;
        try {
            const response = await fetch(workflowStatusUrl, {
                cache: 'no-store',
                headers: { Accept: 'application/json' },
            });
            if (!response.ok) throw new Error(`Prerequisite refresh failed (${response.status})`);
            const data = await response.json();
            applyPrerequisites(data.prerequisites || {});
        } catch (error) {
            console.error('Unable to refresh chapter workflow prerequisites', error);
        }
    }
    document.addEventListener('htmx:afterRequest', event => {
        if (event.detail.successful && event.detail.requestConfig?.verb?.toLowerCase() !== 'get') {
            refreshPrerequisites();
        }
    });
    window.addEventListener('focus', refreshPrerequisites);

    function connectWorkflowSocket() {
        if (workflowSocketClosed || !workflowSocketUrl) return;
        workflowSocket = new WebSocket(workflowSocketUrl);
        workflowSocket.addEventListener('open', () => { workflowReconnectDelay = 1000; });
        workflowSocket.addEventListener('message', event => {
            try {
                const message = JSON.parse(event.data);
                if (message.type === 'workflow_prerequisites') {
                    applyPrerequisites(message.prerequisites || {});
                    if (Object.hasOwn(message, 'timeline_revision')) {
                        document.dispatchEvent(new CustomEvent('chapter:timeline-revision', {
                            detail: {revision: message.timeline_revision},
                        }));
                    }
                }
            } catch (error) { console.error('Invalid workflow prerequisite update', error); }
        });
        workflowSocket.addEventListener('close', () => {
            if (workflowSocketClosed) return;
            workflowReconnect = window.setTimeout(connectWorkflowSocket, workflowReconnectDelay);
            workflowReconnectDelay = Math.min(10000, workflowReconnectDelay * 2);
        });
    }
    connectWorkflowSocket();
    window.addEventListener('pagehide', () => {
        workflowSocketClosed = true;
        window.clearTimeout(workflowReconnect);
        workflowSocket?.close();
    });
    window.addEventListener('pageshow', event => {
        if (event.persisted) { workflowSocketClosed = false; connectWorkflowSocket(); }
    });

    // Report the click even when HTMX is waiting for a disconnected socket.
    document.addEventListener('click', event => {
        const button = event.target.closest?.('#import_btn, #split_phrases_btn, #textoviva-one-shot [data-workflow-action="textoviva_one_shot"], [data-workflow-action="chapter_director"]');
        if (!button || button.disabled) return;
        const oneShot = button.dataset.workflowAction === 'textoviva_one_shot';
        const director = button.dataset.workflowAction === 'chapter_director';
        const container = button.closest(oneShot ? '#textoviva-one-shot' : '[data-chapter-import]');
        let jobId;
        if (oneShot || director) {
            try { jobId = JSON.parse(button.getAttribute('hx-vals')).job_id; } catch (_) { return; }
        } else jobId = container?.dataset.chapterImport;
        const status = document.getElementById(`video-progress-${jobId}`);
        if (!status) return;
        if (oneShot) {
            sessionStorage.setItem(oneShotJobKey, jobId);
            status.dataset.videoJob = jobId;
            status.dataset.videoAction = 'textoviva_one_shot';
            button.after(status);
        }
        if (director) {
            status.dataset.videoJob = jobId;
            status.dataset.videoAction = 'chapter_director';
            document.getElementById('chapter-job-progress')?.append(status);
        }
        status.dataset.videoState = 'connecting';
        status.textContent = director ? 'Starting visual plan preparation and director review…'
            : oneShot ? 'Starting One Shot…' : 'Connecting to import service…';
        window.setTimeout(() => {
            const current = document.getElementById(status.id);
            if (current?.dataset.videoState === 'connecting') {
                current.textContent = director
                    ? 'Waiting to connect for director review. Your request has not been acknowledged yet.'
                    : oneShot
                    ? 'Waiting to connect for One Shot. Your request has not been acknowledged yet.'
                    : 'Import service is unavailable. Waiting to reconnect; your request has not been acknowledged.';
            }
        }, 5000);
    }, true);

    document.addEventListener('htmx:wsConfigSend', event => {
        const button = event.detail.elt;
        const group = button?.closest('[data-chapter-assets]');
        if (group) {
            // Use this button's command, including its status target's job ID.
            // Form-associated custom elements can contribute unrelated values.
            let task;
            try { task = JSON.parse(button.getAttribute('hx-vals')); } catch (_) { return; }
            event.detail.parameters = task;
            event.detail.messageBody = JSON.stringify(task);
            return;
        }
        if (button?.closest?.('#textoviva-one-shot, #textoviva-six-shooter, #textoviva-score, [data-chapter-import]')) {
            // The clicked control owns the command; unrelated form fields
            // must not replace its action, chapter identity, or job ID.
            let task;
            try { task = JSON.parse(button.getAttribute('hx-vals')); } catch (_) { return; }
            event.detail.parameters = task;
            event.detail.messageBody = JSON.stringify(task);
        }
        if (!['chapter_split_phrases', 'textoviva_one_shot', 'textoviva_six_shooter', 'textoviva_score'].includes(event.detail.parameters.action)) return;
        if (typeof window.getChapterSectionsPayload === 'function') {
            event.detail.parameters.sections = JSON.stringify(window.getChapterSectionsPayload());
            event.detail.messageBody = JSON.stringify(event.detail.parameters);
        }
        if (event.detail.parameters.action === 'textoviva_one_shot') {
            const jobId = event.detail.parameters.job_id;
            const progress = document.getElementById(`video-progress-${jobId}`);
            if (jobId) sessionStorage.setItem(oneShotJobKey, jobId);
            const button = document.querySelector('#textoviva-one-shot [data-workflow-action="textoviva_one_shot"]');
            if (progress && button) button.after(progress);
        }
    });

    document.addEventListener('htmx:wsAfterSend', event => {
        if (event.detail.elt?.id !== 'import_btn' &&
            !event.detail.elt?.hasAttribute('data-metadata-button') &&
            !event.detail.elt?.hasAttribute('data-workflow-action')) return;
        event.detail.elt.disabled = true;
        if (event.detail.elt.dataset) event.detail.elt.dataset.workflowBusy = 'true';
        const group = event.detail.elt.closest?.('[data-chapter-assets], #video-generation-notice, #textoviva-one-shot');
        const previousStatus = group?.querySelector?.('[data-video-state]');
        if (previousStatus) previousStatus.dataset.videoState = 'submitting';
        if (event.detail.elt.dataset?.workflowAction === 'textoviva_one_shot') {
            const jobId = JSON.parse(event.detail.elt.getAttribute('hx-vals')).job_id;
            const status = document.getElementById(`video-progress-${jobId}`);
            if (!status) return;
            status.dataset.videoState = 'submitting';
            status.textContent = 'Submitting One Shot…';
            window.setTimeout(() => {
                const current = document.getElementById(status.id);
                if (current?.dataset.videoState === 'submitting') {
                    current.textContent = 'One Shot was sent, but confirmation is delayed. Check the task queue before retrying.';
                }
            }, 5000);
        }
        if (event.detail.elt.dataset?.workflowAction === 'chapter_director') {
            const jobId = JSON.parse(event.detail.elt.getAttribute('hx-vals')).job_id;
            const status = document.getElementById(`video-progress-${jobId}`);
            if (!status) return;
            document.getElementById('chapter-job-progress')?.append(status);
            status.dataset.videoJob = jobId;
            status.dataset.videoAction = 'chapter_director';
            status.dataset.videoState = 'submitting';
            status.textContent = 'Submitting visual plan preparation and director review…';
            window.setTimeout(() => {
                const current = document.getElementById(status.id);
                if (current?.dataset.videoState === 'submitting') {
                    current.textContent = 'Director review was sent, but confirmation is delayed. Check the task queue before retrying.';
                }
            }, 5000);
        }
        if (['import_btn', 'split_phrases_btn'].includes(event.detail.elt.id)) {
            const container = event.detail.elt.closest('[data-chapter-import]');
            const status = document.getElementById(`video-progress-${container.dataset.chapterImport}`);
            status.dataset.videoState = 'submitting';
            status.textContent = event.detail.elt.id === 'split_phrases_btn'
                ? 'Submitting phrase splitting…' : 'Submitting phrase import…';
            window.setTimeout(() => {
                const current = document.getElementById(status.id);
                if (current?.dataset.videoState === 'submitting') {
                    current.textContent = 'Import sent, but confirmation is delayed. Check the job queue before retrying.';
                }
            }, 5000);
        }
    });

    document.addEventListener('htmx:wsAfterMessage', () => {
        document.querySelectorAll('#textoviva-one-shot [data-video-job][data-video-action="textoviva_one_shot"]')
            .forEach(status => {
                if (['complete', 'failed', 'cancelled'].includes(status.dataset.videoState) &&
                    sessionStorage.getItem(oneShotJobKey) === status.dataset.videoJob) {
                    sessionStorage.removeItem(oneShotJobKey);
                }
            });
        document.querySelectorAll('#video-generation-notice [data-video-state]').forEach(status => {
            if (!['complete', 'failed', 'cancelled'].includes(status.dataset.videoState)) return;
            const button = status.closest('#video-generation-notice')
                .querySelector(`[data-workflow-action="${CSS.escape(status.dataset.videoAction || '')}"]`);
            if (button) {
                button.dataset.workflowBusy = 'false';
                if (status.dataset.videoAction === 'textoviva_one_shot') button.disabled = false;
            }
        });
        document.querySelectorAll('[data-chapter-import], [data-chapter-metadata], [data-chapter-assets]').forEach(container => {
            const job = container.dataset.chapterImport || container.dataset.chapterMetadata || container.dataset.chapterAssets;
            const status = document.getElementById(`video-progress-${job}`);
            const state = status?.dataset.videoState;
            if (container.hasAttribute('data-chapter-assets')) {
                const completedImage = status?.textContent.match(/Image\s+(\d+):\s+Animation complete\b/);
                if (completedImage) {
                    const imageIndex = completedImage[1];
                    const refreshed = new Set((container.dataset.refreshedAnimationImages || '').split(',').filter(Boolean));
                    if (!refreshed.has(imageIndex)) {
                        const summary = document.querySelector(`#timeline-image-${imageIndex} > summary`);
                        const editor = document.getElementById(`timeline-image-editor-${imageIndex}`);
                        const url = summary?.getAttribute('hx-get');
                        if (url && editor && window.htmx) {
                            refreshed.add(imageIndex);
                            container.dataset.refreshedAnimationImages = [...refreshed].join(',');
                            window.htmx.ajax('GET', url, {target: editor, swap: 'innerHTML'});
                        }
                    }
                }
            }
            if (state === 'complete') {
                if (!container.dataset.timelineUpdated) {
                    container.dataset.timelineUpdated = 'true';
                    document.dispatchEvent(new Event('chapter:timeline-update'));
                }
            } else if (state === 'failed' || state === 'cancelled') {
                const button = container.querySelector('wa-button');
                button.dataset.workflowBusy = 'false';
                if (!button.hasAttribute('data-workflow-action')) button.disabled = false;
            }
        });
    });
})();
