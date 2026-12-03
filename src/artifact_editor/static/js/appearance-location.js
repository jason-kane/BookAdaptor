// Each add form owns its chapter, phrases, and pending request.
const appearancePhraseRequests = new WeakMap();
function updateAppearanceAddForms() {
    document.querySelectorAll('form[data-appearance-add]').forEach(form => {
        if (appearancePhraseRequests.has(form)) return;
        const phrase = form.querySelector('[name="phrase"]');
        form.querySelector('[type="submit"]').disabled = !phrase || phrase.disabled;
    });
}
document.addEventListener('htmx:load', updateAppearanceAddForms);
updateAppearanceAddForms();
document.addEventListener('change', async event => {
    const chapter = event.target.closest?.('[data-appearance-chapter]');
    if (!chapter) return;
    const form = chapter.closest('form');
    const container = form.querySelector('[data-appearance-phrases]');
    const submit = form.querySelector('[type="submit"]');
    appearancePhraseRequests.get(form)?.abort();
    const request = new AbortController();
    appearancePhraseRequests.set(form, request);
    submit.disabled = true;
    const phrase = container.querySelector('[name="phrase"]');
    if (phrase) phrase.disabled = true;
    container.setAttribute('aria-busy', 'true');
    try {
        const url = new URL(chapter.dataset.phrasesUrl, window.location.href);
        url.searchParams.set('event_chapter', chapter.value);
        url.searchParams.set('phrases_only', '1');
        const response = await fetch(url, {signal: request.signal});
        if (!response.ok) throw new Error('Unable to load phrases');
        const markup = await response.text();
        if (!form.isConnected || appearancePhraseRequests.get(form) !== request) return;
        container.innerHTML = markup;
        const selected = container.querySelector('[name="phrase"]');
        submit.disabled = !selected || selected.disabled;
    } catch (error) {
        if (error.name === 'AbortError' || appearancePhraseRequests.get(form) !== request) return;
        container.textContent = 'Unable to load phrases. Select the chapter again to retry.';
        submit.disabled = true;
    } finally {
        if (appearancePhraseRequests.get(form) === request) {
            container.removeAttribute('aria-busy');
            appearancePhraseRequests.delete(form);
        }
    }
});
