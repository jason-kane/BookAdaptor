const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {JSDOM} = require('jsdom');

test('cover snapshots restore proposals and preview a render without publishing it', async () => {
    const html = fs.readFileSync('src/artifact_editor/book/templates/book_cover.html', 'utf8');
    const {window} = new JSDOM('<div id="book-tabs"></div><img id="book-meta-cover">' + html, {
        url: 'http://localhost/book/', runScripts: 'outside-only'
    });
    const find = selector => window.document.querySelector(selector);
    window.document.body.insertAdjacentHTML('beforeend',
        '<div id="book_metadata"><wa-checkbox name="vignette_chapters"></wa-checkbox></div>' +
        '<div id="chapter_list"><img data-cover-number="12" data-cover-title="Dawn" src="/12/cover.png"></div>');
    const form = find('#book-cover');
    form.dataset.sourceUrl = '/source/file';
    form.dataset.version = '';
    form.dataset.previews = JSON.stringify({saved: {}, originals: {}, latest: {}});
    find('[data-cover-title]').value = 'Book';
    find('[data-cover-author]').value = 'Writer';
    find('#book-tabs').active = 'cover';
    find('#book-cover img').src = '/cover.png';
    for (const name of ['wa-textarea', 'wa-switch', 'wa-input', 'wa-tab-group']) {
        window.customElements.define(name, class extends window.HTMLElement {});
    }
    let socket;
    window.WebSocket = class {
        constructor() { socket = this; }
        send() {}
        close() {}
    };
    const requests = [];
    window.fetch = async (url, {body}) => {
        requests.push(Object.fromEntries(body));
        return {ok: true, json: async () => ({state: 'queued'})};
    };
    await window.eval(fs.readFileSync('src/artifact_editor/static/js/book-cover.js', 'utf8'));
    const draft = {revision: 'a', description: 'A lantern.', why: 'A recurring motif.',
        mode: 'chapters', count: 2, chapters: [{chapter: 1, description: '<em>Night</em>', why: 'Dusk'}]};
    const notify = (state, result) => socket.onmessage({data: JSON.stringify({job: {state}, draft: result})});
    notify('complete', draft);
    assert.equal(find('[data-letter]').disabled, true);
    assert.equal(find('[data-why]').textContent, draft.why);
    assert.equal(find('[data-chapters] em'), null);
    assert.equal(find('[data-description]').value, draft.description);
    find('[data-description]').value = 'A blue lantern.';
    find('[data-render]').click();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(requests[0].description, 'A blue lantern.');
    notify('running', draft);
    assert.equal(find('[data-description]').value, 'A blue lantern.');
    assert.equal(find('[data-render]').disabled, true);
    notify('complete', {...draft, revision: 'b', image: 'images/new.png', description: 'A blue lantern.'});
    assert.equal(new URL(find('#book-cover img').src).searchParams.get('file'), 'images/new.png');
    assert.equal(find('[data-save-status]').textContent, 'Unsaved changes');
    assert.equal(find('#cover-style').checked, true);
    assert.equal(find('[data-letter]').disabled, false);
    assert.deepEqual(requests[0], {operation: 'render', description: 'A blue lantern.'});
    find('[data-description]').value = 'Unsaved changes to the artwork prompt';
    find('[data-cover-title]').value = 'Nightfall';
    find('[data-cover-author]').value = '';
    find('[data-letter]').click();
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(requests[1], {operation: 'letter', source: 'images/new.png',
        cover_title: 'Nightfall', cover_author: ''});
    assert.equal(find('[data-letter]').disabled, true);
    notify('complete', {...draft, revision: 'c', operation: 'letter', image: 'images/lettered.png',
        artwork: 'images/new.png', cover_title: 'Nightfall', cover_author: ''});
    const compare = find('#book-cover wa-comparison');
    assert.equal(compare.hidden, false);
    assert.equal(find('[data-single-preview]').hidden, true);
    assert.equal(new URL(find('[slot="after"]').src).searchParams.get('file'), 'images/new.png');
    assert.equal(new URL(find('[slot="before"]').src).searchParams.get('file'), 'images/lettered.png');
    assert.equal(find('[data-description]').value, 'Unsaved changes to the artwork prompt');
    compare.position = 18;
    compare.dispatchEvent(new window.Event('change', {bubbles: true}));
    assert.equal(find('[type="radio"]'), null);
    assert.equal(new URL(find('[data-plain-link]').href).searchParams.get('file'), 'images/new.png');
    assert.equal(new URL(find('[data-lettered-link]').href).searchParams.get('file'), 'images/lettered.png');
    assert.equal(compare.position, 18);
    assert.equal(compare.hidden, false);
    find('[data-cover-title]').value = '';
    find('[data-cover-title]').dispatchEvent(new window.Event('input'));
    assert.equal(find('[data-letter]').disabled, true);
    find('[data-discard]').click();
    assert.equal(find('#book-cover img').src, 'http://localhost/cover.png');
    assert.equal(compare.hidden, true);
    assert.equal(find('[data-single-preview]').hidden, false);
    find('[data-last-preview]').click();
    assert.equal(compare.hidden, false);
    compare.position = 100;
    window.fetch = async (url, {body}) => {
        requests.push(Object.fromEntries(body));
        return {ok: true, json: async () => ({version: '2', enabled: true})};
    };
    form.dispatchEvent(new window.Event('submit', {cancelable: true}));
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(requests[2].source, 'images/lettered.png');
    assert.equal(compare.hidden, false);
    assert.equal(find('[type="submit"]').disabled, true);
    assert.equal(new URL(find('[data-plain-link]').href).searchParams.get('file'), 'images/new.png');
    assert.equal(find('[data-lettered-link]').href, 'http://localhost/cover.png?v=2');
    assert.equal(find('[data-pair-hint]').hidden, true);
    assert.equal(find('#book-meta-cover').src, 'http://localhost/cover.png?v=2');
    assert.equal(find('[data-vignettes]').hidden, true);
    const card = find('[data-cover-number]');
    assert.equal(new URL(card.src).searchParams.get('v'), '2');
    find('[name="vignette_chapters"]').setAttribute('checked', '');
    window.document.dispatchEvent(new window.CustomEvent('htmx:afterSwap',
        {detail: {target: find('#book_metadata')}}));
    assert.equal(find('[data-vignettes]').hidden, false);
    const select = find('[data-cover-chapter]');
    assert.equal(select.lastElementChild.textContent, '12 · Dawn');
    select.value = '12';
    select.dispatchEvent(new window.Event('change'));
    assert.equal(find('[data-draw-chapters]').disabled, false);
    window.fetch = async (url, {body}) => {
        requests.push(Object.fromEntries(body));
        return {ok: true, json: async () => ({state: 'queued', operation: 'vignettes'})};
    };
    find('[data-draw-chapters]').click();
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(requests.at(-1), {operation: 'vignettes', chapter: '12'});
    assert.equal(find('[data-draw-chapters]').disabled, true);
    socket.onmessage({data: JSON.stringify({job: {state: 'complete', operation: 'vignettes',
        job_id: 'chapter-job'}, draft: {}})});
    assert.equal(new URL(card.src).searchParams.get('v'), 'chapter-job');
    assert.equal(find('[data-draw-chapters]').disabled, false);
    assert.equal(find('[data-description]').value, 'Unsaved changes to the artwork prompt');
    window.close();
});
