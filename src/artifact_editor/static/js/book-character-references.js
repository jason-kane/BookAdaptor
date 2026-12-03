/* Character-reference progress is pushed by the shared job WebSocket. */
(() => {
    if (window.bookCharacterReferencesInstalled) return;
    window.bookCharacterReferencesInstalled = true;
    document.addEventListener('htmx:wsAfterMessage', () => {
        const container = document.querySelector('[data-character-reference-watch]');
        const progress = container?.querySelector('[data-video-state]');
        if (!progress || container.dataset.refreshed === 'true') return;
        if (!['complete', 'failed', 'cancelled'].includes(progress.dataset.videoState)) return;
        container.dataset.refreshed = 'true';
        window.htmx.trigger(document.body, 'character-references-complete');
    });
})();
