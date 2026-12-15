const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {JSDOM} = require('jsdom');

test('Publish updates only generated sound credits after timeline changes', async () => {
    const {window} = new JSDOM(`<form id="youtube-upload-form" data-credits-url="/credits" data-credits='{"book":"","cast":"","sounds":""}' >
        <textarea name="description">My edits</textarea><p data-credits-warning hidden></p>
        </form>`, {runScripts: 'outside-only'});
    const field = window.document.querySelector('textarea');
    let latest = 'Rain by Jamie';
    window.fetch = async () => ({ok: true, json: async () => ({book: '', cast: '', sounds: latest})});
    window.eval(fs.readFileSync('src/artifact_editor/static/js/youtube.js', 'utf8'));
    async function dispatch(type, detail) {
        window.document.dispatchEvent(new window.CustomEvent(type, {detail}));
        await new Promise(resolve => setImmediate(resolve));
    }
    await dispatch('wa-tab-show', {name: 'publish'});
    assert.equal(field.value, 'My edits\n\nSound effects:\nRain by Jamie');
    field.value = 'Custom text\n' + field.value;
    latest = 'Clock by Pat';
    await dispatch('htmx:afterRequest', {successful: true, requestConfig: {path: '/timeline/sound/1'}});
    await dispatch('wa-tab-show', {name: 'publish-youtube'});
    assert.equal(field.value, 'Custom text\nMy edits\n\nSound effects:\nClock by Pat');
    latest = '';
    await dispatch('htmx:afterRequest', {successful: true, requestConfig: {path: '/timeline/delete/sound/1'}});
    assert.equal(field.value, 'Custom text\nMy edits');
});

test('Publish refreshes LibriVox attribution in order and protects manual edits', async () => {
    const {window} = new JSDOM(`<form id="youtube-upload-form" data-credits-url="/credits">
        <textarea name="description"></textarea><p data-credits-warning hidden></p>
        </form>`, {runScripts: 'outside-only'});
    const field = window.document.querySelector('textarea');
    const warning = window.document.querySelector('p');
    const book = 'Book credits:\nAuthor: Burns';
    const sounds = 'Flute by Jamie';
    const latest = {book, cast: '', sounds};
    field.form.dataset.credits = JSON.stringify(latest);
    field.value = `My notes\n\n${book}\n\nSound effects:\n${sounds}`;
    window.fetch = async () => ({ok: true, json: async () => latest});
    window.eval(fs.readFileSync('src/artifact_editor/static/js/youtube.js', 'utf8'));
    async function showPublish() {
        window.document.dispatchEvent(new window.CustomEvent('wa-tab-show', {detail: {name: 'publish'}}));
        await new Promise(resolve => setImmediate(resolve));
    }
    latest.cast = 'Cast:\nNarrator: First reader';
    await showPublish();
    latest.cast = 'Cast:\nNarrator: Mariquita — LibriVox reader: https://librivox.org/reader/4370';
    await showPublish();
    assert.equal(field.value, `My notes\n\n${book}\n\n${latest.cast}\n\nSound effects:\n${sounds}`);
    assert.equal(warning.hidden, true);
    const edited = field.value.replace('Mariquita', 'My edit');
    field.value = edited;
    latest.cast = '';
    await showPublish();
    assert.equal(field.value, edited);
    assert.equal(warning.hidden, false);
});
