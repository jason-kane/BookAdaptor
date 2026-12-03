(() => {
    const actions = new Set(['textoviva_regenerate_animation', 'textoviva_missing_animation',
        'chapter_missing_animations']);
    const observed = new Map();
    let cpuInitialized = false, gpuInitialized = false;
    const storageKey = 'bookadaptor-animation-announcements';

    function announce(key, message = 'Animation complete') {
        // Queue snapshots arrive in every open tab. Let the first tab announce.
        try {
            const now = Date.now();
            const saved = JSON.parse(localStorage.getItem(storageKey) || '{}');
            if (saved[key]) return;
            for (const [id, time] of Object.entries(saved)) {
                if (now - time > 86400000) delete saved[id];
            }
            saved[key] = now;
            localStorage.setItem(storageKey, JSON.stringify(saved));
        } catch (_) { /* Page-local tracking still suppresses repeated snapshots. */ }
        const speak = () => {
            if (!window.speechSynthesis || !window.SpeechSynthesisUtterance) return;
            const speech = new window.SpeechSynthesisUtterance(message);
            speech.lang = 'en-US';
            window.speechSynthesis.speak(speech);
        };
        if (message !== 'Animation complete') return speak();
        const audio = new window.Audio('/static/audio/animation-complete.wav');
        audio.play().catch(speak);
    }

    function observe(task, fallbackState, freshCompletion = false) {
        if (!task.job_id) return;
        const state = task.state || fallbackState;
        let indices = task.completed_image_indices || [];
        if (typeof indices === 'string') {
            try { indices = JSON.parse(indices); } catch (_) { indices = []; }
        }
        const completed = new Set(Array.isArray(indices) ? indices.map(String) : []);
        const previous = observed.get(task.job_id);
        // The first snapshot establishes a baseline, including past completions.
        if (previous && actions.has(task.action)) {
            for (const index of completed) {
                if (!previous.completed.has(index)) announce(`${task.job_id}:image:${index}`);
            }
            if (state === 'complete' && previous.state !== 'complete' && !completed.size) {
                announce(`${task.job_id}:complete`);
            }
        }
        const started = Number(task.started_at || task.queue_started_at || previous?.started || 0);
        const duration = Number(task.duration_seconds ?? task.timing?.elapsed_seconds ??
            (started ? Number(task.completed_at || Date.now() / 1000) - started : 0));
        if (state === 'complete' && (previous ? previous.state !== 'complete' : freshCompletion)) {
            const chapterVideo = ['encode_video', 'video_render', 'textoviva_rerender'].includes(task.action);
            if (chapterVideo || (duration > 300 && !actions.has(task.action))) {
                const key = task.action === 'encode_video' ? task.parent_job_id || task.job_id : task.job_id;
                const label = task.label || task.job_type || String(task.action || 'Task').replaceAll('_', ' ');
                announce(`${key}:complete`, chapterVideo ? 'Chapter video assembled' : `${label} complete`);
            }
        }
        observed.set(task.job_id, {state, completed, started});
    }

    document.addEventListener('cpu:queue-plan', ({detail: plan}) => {
        for (const [group, state] of [['jobs', 'queued'], ['renders', 'running'],
            ['running', 'running'], ['completed', 'complete'], ['failed', 'failed']]) {
            for (const task of plan[group] || []) observe(task, state, cpuInitialized);
        }
        cpuInitialized = true;
    });
    document.addEventListener('task:progress', ({detail}) => observe(detail, undefined, detail.state === 'complete'));
    document.addEventListener('task:queue-plan', ({detail: plan}) => {
        if (plan.running) observe(plan.running, 'running');
        for (const [group, state] of [['jobs', 'queued'], ['completed', 'complete'], ['failed', 'failed']]) {
            for (const task of plan[group] || []) observe(task, state, gpuInitialized);
        }
        gpuInitialized = true;
    });
})();
