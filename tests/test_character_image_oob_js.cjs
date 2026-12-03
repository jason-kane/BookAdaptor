const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const {JSDOM} = require('jsdom');

test('second generation tracks progress after server replaces the first progress element', () => {
    const dom = new JSDOM(`
        <section data-character-panel>
          <wa-textarea id="Saw_Horse_description"></wa-textarea>
          <div data-character-image="initial" data-image-src="/headshot.png">
            <div data-character-preview><img src="/old.png"></div>
            <wa-button>Regenerate Image</wa-button>
            <div id="video-progress-initial" role="status"></div>
          </div>
        </section>`, {url: 'http://localhost:8082'});
    const {document} = dom.window;
    const field = document.getElementById('Saw_Horse_description');
    const container = document.querySelector('[data-character-image]');
    const button = container.querySelector('wa-button');
    let count = 0;
    const context = vm.createContext({window: dom.window, document, Date,
        crypto: {randomUUID() {return '00000000-0000-4000-8000-' + String(++count).padStart(12, '0');}}});
    vm.runInContext(fs.readFileSync('src/artifact_editor/static/js/characters.js', 'utf8'), context);
    function send(description) {
        field.value = description;
        const parameters = {action: 'character_image', character_tag: 'Saw_Horse', job_id: 'initial'};
        button.dispatchEvent(new dom.window.CustomEvent('htmx:wsConfigSend', {bubbles: true, cancelable: true, detail: {parameters}}));
        button.dispatchEvent(new dom.window.CustomEvent('htmx:wsAfterSend', {bubbles: true, detail: {}}));
        return parameters;
    }
    function complete(id) {
        // This is the server's outerHTML swap: it deliberately has no role="status".
        document.getElementById('video-progress-' + id).outerHTML =
            `<div id="video-progress-${id}" data-task-progress data-video-job="${id}" data-video-state="complete">Character image complete</div>`;
        container.dispatchEvent(new dom.window.CustomEvent('htmx:wsAfterMessage', {bubbles: true}));
    }
    const first = send('A wooden saw-horse.');
    complete(first.job_id);
    assert.equal(button.disabled, false);
    assert.ok(container.querySelector('img').src.includes('/headshot.png?v='));
    const second = send('A wooden saw-horse with a branch tail and green spectacles.');
    assert.notEqual(second.job_id, first.job_id);
    assert.equal(second.description, field.value);
    assert.equal(document.getElementById('video-progress-' + first.job_id), null);
    const progress = document.getElementById('video-progress-' + second.job_id);
    assert.ok(progress, 'the real replacement element must be reassigned to the new job');
    assert.equal(progress.dataset.videoJob, second.job_id);
    assert.equal(progress.dataset.videoState, undefined);
    assert.match(progress.textContent, /Waiting for image service/);
    assert.equal(button.disabled, true);
    const preview = container.querySelector('img');
    // Unrelated socket traffic must not reload the old completed image.
    container.dispatchEvent(new dom.window.CustomEvent('htmx:wsAfterMessage', {bubbles: true}));
    assert.equal(container.querySelector('img'), preview);
    assert.equal(button.disabled, true);
    complete(second.job_id);
    assert.equal(button.disabled, false);
    assert.notEqual(container.querySelector('img'), preview);
});
