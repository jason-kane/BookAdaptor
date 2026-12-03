const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function setup() {
    const handlers = {}, requests = [];
    const forms = [0, 1].map(() => {
        const form = {isConnected: true, submit: {disabled: false}, phrase: {disabled: false, value: 'old'}};
        const container = {
            setAttribute() {}, removeAttribute() {},
            querySelector() { return form.phrase; },
            set innerHTML(value) { this.markup = value; form.phrase = {disabled: false, value: ''}; },
            set textContent(value) { this.error = value; form.phrase = null; },
        };
        form.querySelector = selector => selector === '[type="submit"]' ? form.submit
            : selector === '[data-appearance-phrases]' ? container : form.phrase;
        form.container = container;
        form.chapter = {value: '1', dataset: {phrasesUrl: '/timeline/location'}, closest(selector) {
            return selector === 'form' ? form : this;
        }};
        return form;
    });
    const context = vm.createContext({
        document: {querySelectorAll: () => forms, addEventListener: (name, handler) => handlers[name] = handler},
        window: {location: {href: 'http://localhost/book'}}, URL, AbortController,
        fetch(url, options) {return new Promise(resolve => requests.push({url, options, resolve}));},
    });
    vm.runInContext(fs.readFileSync('src/artifact_editor/static/js/appearance-location.js', 'utf8'), context);
    return {forms, requests, handlers, change(form, number) {
        form.chapter.value = number;
        return handlers.change({target: form.chapter});
    }};
}
const response = text => ({ok: true, text: async () => text});

test('changing chapter disables submission, resets phrase, and stays within its form', async () => {
    const s = setup(), [first, second] = s.forms;
    const pending = s.change(first, '2');
    assert.equal(first.submit.disabled, true);
    assert.equal(first.phrase.disabled, true);
    s.handlers['htmx:load']();
    assert.equal(first.submit.disabled, true, 'unrelated HTMX loads cannot unlock a pending form');
    assert.equal(second.submit.disabled, false);
    assert.equal(s.requests[0].url.searchParams.get('event_chapter'), '2');
    s.requests[0].resolve(response('chapter two phrases'));
    await pending;
    assert.equal(first.container.markup, 'chapter two phrases');
    assert.equal(first.phrase.value, '');
    assert.equal(first.submit.disabled, false);
    assert.equal(second.phrase.value, 'old');
});

test('a slower response from a previously selected chapter cannot replace the latest phrases', async () => {
    const s = setup(), form = s.forms[0];
    const earlier = s.change(form, '2');
    const latest = s.change(form, '3');
    assert.equal(s.requests[0].options.signal.aborted, true);
    s.requests[1].resolve(response('chapter three phrases'));
    await latest;
    s.requests[0].resolve(response('stale chapter two phrases'));
    await earlier;
    assert.equal(form.container.markup, 'chapter three phrases');
});

test('load failures leave no stale phrase available for submission', async () => {
    const s = setup(), form = s.forms[0];
    const pending = s.change(form, '2');
    s.requests[0].resolve({ok: false});
    await pending;
    assert.equal(form.submit.disabled, true);
    assert.equal(form.phrase, null);
    assert.match(form.container.error, /Unable to load phrases/);
});
