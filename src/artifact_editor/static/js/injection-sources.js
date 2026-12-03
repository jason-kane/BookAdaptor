document.addEventListener('click', event => {
    const button = event.target.closest('[data-injection-source-choice]');
    if (!button || button.disabled) return;
    const form = button.closest('form');
    if (!form) return;
    form.querySelector('[name="extension_source_image"]').value = button.dataset.sourceImage;
    form.querySelector('[name="extension_source_frame"]').value = button.dataset.sourceFrame;
    form.querySelectorAll('[data-injection-source-choice]').forEach(choice => {
        choice.setAttribute('aria-pressed', String(choice === button));
    });
    const preview = document.getElementById(`injection-source-${button.dataset.imageIndex}`);
    const link = document.getElementById(`injection-source-link-${button.dataset.imageIndex}`);
    if (preview) preview.src = button.dataset.previewUrl;
    if (link) {
        link.href = button.dataset.previewUrl;
        link.textContent = button.dataset.sourceLabel;
    }
});
