const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const settle = () => new Promise(resolve => setImmediate(resolve));
function tab(panel, label, tag) {
    return {panel, textContent: label, dataset: {characterTag: tag}, hasAttribute: () => false};
}
function group(tabs, active) {
    return {active, isConnected: true, updateComplete: Promise.resolve(), handlers: {},
        querySelectorAll: selector => selector.includes('[data-character-tag]')
            ? tabs.filter(tab => tab.dataset.characterTag) : tabs,
        addEventListener(name, handler) { this.handlers[name] = handler; },
        show(target = this) { this.handlers['wa-tab-show']?.({target: {closest: () => target}}); }};
}
async function setup(startTab = 'Characters') {
    const book = group([tab('chapters', 'Chapters'), tab('characters', 'Characters')], 'chapters');
    const characters = () => group([
        tab('character-0', 'Tip', 'Tip'), tab('character-1', 'Jack', 'Jack Pumpkinhead & Co.'),
        tab('extra', 'New Character'),
    ], 'character-0');
    const state = {book, characterGroup: characters(), characters, documentEvents: {}, windowEvents: {}, loads: []};
    const loader = {dispatchEvent(event) { state.loads.push(event.type); }};
    const window = {
        location: new URL('http://localhost/book/?q=keep#tab=Characters&character=Jack+Pumpkinhead+%26+Co.&other=keep'),
        history: {state: {keep: true}, replaceState(historyState, _, url) {
            assert.equal(historyState.keep, true);
            window.location = new URL(url);
        }},
        addEventListener: (name, handler) => state.windowEvents[name] = handler,
    };
    window.location.hash = window.location.hash.replace('tab=Characters', 'tab=' + startTab);
    state.window = window;
    await vm.runInNewContext(fs.readFileSync('src/artifact_editor/static/js/book-tabs.js', 'utf8'), {
        window, URL, URLSearchParams, Event, customElements: {whenDefined: () => Promise.resolve()},
        document: {getElementById: id => id === 'book-tabs' ? book : loader, querySelector: () => state.characterGroup,
            addEventListener: (name, handler) => state.documentEvents[name] = handler},
    });
    return state;
}

test('the whole-book character panel loads only on selection or a direct link', async () => {
    const s = await setup('Chapters');
    assert.deepEqual(s.loads, []);
    s.book.active = 'characters';
    s.book.show();
    assert.deepEqual(s.loads, ['book-characters:load']);
    assert.deepEqual((await setup()).loads, ['book-characters:load']);
});

test('restores a character by stable tag after initial load and an HTMX replacement', async () => {
    const s = await setup();
    assert.equal(s.book.active, 'characters');
    assert.equal(s.characterGroup.active, 'character-1');
    s.characterGroup = s.characters();
    s.characterGroup.querySelectorAll(':scope > wa-tab')[1].panel = 'character-9';
    await s.documentEvents['htmx:load']();
    assert.equal(s.characterGroup.active, 'character-9');
});

test('records character selection without losing section, query, or unrelated hash values', async () => {
    const s = await setup();
    s.characterGroup.active = 'character-0';
    s.characterGroup.show();
    const hash = new URLSearchParams(s.window.location.hash.slice(1));
    assert.equal(hash.get('character'), 'Tip');
    assert.equal(hash.get('tab'), 'Characters');
    assert.equal(hash.get('other'), 'keep');
    assert.equal(s.window.location.search, '?q=keep');
    s.book.show(s.characterGroup);
    assert.equal(new URLSearchParams(s.window.location.hash.slice(1)).get('tab'), 'Characters');
    s.characterGroup.active = 'extra';
    s.characterGroup.show();
    assert.equal(new URLSearchParams(s.window.location.hash.slice(1)).has('character'), false);
});

test('restores hash navigation and safely ignores characters that no longer exist', async () => {
    const s = await setup();
    s.window.location.hash = '#tab=Characters&character=Tip';
    s.windowEvents.hashchange();
    await settle();
    assert.equal(s.characterGroup.active, 'character-0');
    s.window.location.hash = '#tab=Characters&character=Deleted';
    s.windowEvents.hashchange();
    await settle();
    assert.equal(s.characterGroup.active, 'character-0');
});
