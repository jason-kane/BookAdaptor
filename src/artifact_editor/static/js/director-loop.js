(() => {
    function format(seconds) {
        return [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60]
            .map(value => String(value).padStart(2, '0')).join(':');
    }
    function updateTimers() {
        for (const timer of document.querySelectorAll('[data-director-loop-timer]')) {
            const start = Date.parse(timer.dataset.startedAt);
            const finish = timer.dataset.finishedAt ? Date.parse(timer.dataset.finishedAt) : Date.now();
            const seconds = Number.isFinite(start) && Number.isFinite(finish)
                ? Math.max(0, Math.floor((finish - start) / 1000)) : 0;
            timer.textContent = format(seconds);
        }
        for (const eta of document.querySelectorAll('[data-director-step-eta]')) {
            const bar = eta.querySelector('[data-step-eta-bar]');
            const text = eta.querySelector('[data-step-eta-text]');
            if (!eta.dataset.startedAt) continue;
            const start = Number(eta.dataset.startedAt);
            if (!Number.isFinite(start)) continue;
            const elapsed = Math.max(0, Date.now() / 1000 - start);
            const duration = Number(eta.dataset.estimatedSeconds);
            if (eta.dataset.estimatedSeconds && duration > elapsed) {
                bar.value = Math.min(95, elapsed / duration * 100);
                text.textContent = `About ${format(Math.ceil(duration - elapsed))} remaining · ${format(Math.floor(elapsed))} elapsed`;
            } else if (eta.dataset.overrun === 'true' || duration > 0) {
                bar.value = 95;
                text.textContent = `Taking longer than estimated · ${format(Math.floor(elapsed))} elapsed`;
            } else {
                bar.removeAttribute('value');
                text.textContent = `Learning ETA · ${format(Math.floor(elapsed))} elapsed`;
            }
        }
        for (const timer of document.querySelectorAll('[data-duration-seconds]')) {
            timer.textContent = format(Math.max(0, Math.floor(Number(timer.dataset.durationSeconds) || 0)));
        }
        for (const timer of document.querySelectorAll('[data-round-started-at]')) {
            const start = Number(timer.dataset.roundStartedAt);
            if (timer.dataset.roundStartedAt && Number.isFinite(start)) {
                timer.textContent = format(Math.max(0, Math.floor(Date.now() / 1000 - start)));
            }
        }
    }
    updateTimers();
    setInterval(updateTimers, 1000);
    document.addEventListener('htmx:afterSwap', updateTimers);
})();
