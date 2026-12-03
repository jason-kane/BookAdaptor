/* Source panels are lazy loaded and replaced by HTMX. */
(() => {
    function sync(form) {
        const audio = form.querySelector('[name="kind"]').value === 'audio';
        const url = form.querySelector('[data-librivox-url]');
        url.hidden = !audio;
        url.disabled = !audio;
        const importing = audio && Boolean(url.value.trim());
        const files = form.querySelector('[name="files"]');
        files.required = !importing;
        files.accept = audio ? 'audio/*' : 'image/*';
        form.querySelector('[data-source-submit]').textContent = importing ? 'Import LibriVox audio' : 'Upload files';
        const chapter = form.querySelector('[name="chapter"]');
        chapter.disabled = importing || !audio;
        form.querySelector('[name="voice"]').disabled = !audio;
    }
    function initialize() {
        document.querySelectorAll('[data-source-upload]').forEach(sync);
    }
    ['change', 'input'].forEach(type => document.addEventListener(type, event => {
        const form = event.target.closest('[data-source-upload]');
        if (form) sync(form);
    }));
    document.addEventListener('htmx:load', initialize);
    initialize();
})();
