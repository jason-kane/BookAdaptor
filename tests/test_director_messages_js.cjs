const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
const source = fs.readFileSync(path.join(__dirname, '../src/artifact_editor/static/js/director-messages.js'), 'utf8');

class Node {
    constructor() { this.children = []; this.style = {}; this.textContent = ''; }
    append(...nodes) { this.children.push(...nodes); }
    replaceChildren(...nodes) { this.children = nodes; }
    setAttribute() {}
}
function panel(message) {
    const nodes = {
        '[data-director-current-message]': { textContent: message },
        '[data-director-history-list]': new Node(),
        '[data-director-history-empty]': {},
        '[data-director-history-scroll]': { scrollTop: 0, scrollHeight: 100, clientHeight: 100 },
    };
    return { dataset: { historyKind: 'preparation' }, open: false, nodes,
        querySelector: selector => nodes[selector], matches: () => true, setAttribute() {}, closest() { return this; } };
}
function run(storage, initial, pathname = '/book/english/director-review') {
    const events = new Map();
    let panels = [initial];
    let now = 100000;
    const drawer = { ...initial, addEventListener() {}, open: false };
    class Clock extends Date { static now() { return now; } }
    vm.runInNewContext(source, {
        Date: Clock, Number, Math, String, Map, Array, JSON,
        location: { pathname }, localStorage: { getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value) },
        window: { addEventListener() {} },
        document: { getElementById: () => drawer, querySelectorAll: () => panels, createElement: () => new Node(), createDocumentFragment: () => new Node(),
            addEventListener: (name, fn) => events.set(name, fn) },
    });
    return { events, drawer, replace: replacement => { panels = [replacement]; }, advance: seconds => { now += seconds * 1000; } };
}

test('message history deduplicates polling, escapes content, and preserves expansion and reload history', () => {
    const storage = new Map();
    const first = panel('Reviewing image 1');
    const app = run(storage, first);
    const key = 'director-message-history:/book/english';
    assert.equal(JSON.parse(storage.get(key)).length, 1);
    app.events.get('htmx:afterSwap')();
    assert.equal(JSON.parse(storage.get(key)).length, 1);
    app.events.get('click')({ target: first });
    app.events.get('htmx:beforeSwap')();
    app.advance(4);
    const next = panel('<script>untrusted()</script>');
    app.replace(next);
    app.events.get('htmx:afterSwap')();
    assert.equal(app.drawer.open, true);
    const rows = JSON.parse(storage.get(key));
    assert.equal(rows.length, 2);
    const items = app.drawer.nodes['[data-director-history-list]'].children[0].children;
    const item = items[0];
    assert.equal(items[1].children[3].textContent, 'Reviewing image 1');
    assert.equal(item.children[3].textContent, '<script>untrusted()</script>');
    assert.match(item.children[2].textContent, /Current.*4s after previous update/);
    const reloaded = panel('<script>untrusted()</script>');
    const refreshed = run(storage, reloaded, '/book/english/director');
    assert.equal(refreshed.drawer.open, true);
    assert.equal(JSON.parse(storage.get(key)).length, 2);
});

test('message history retains the newest 500 messages', () => {
    const storage = new Map();
    const key = 'director-message-history:/book/english';
    storage.set(key, JSON.stringify(Array.from({ length: 499 }, (_, i) => ({
        kind: 'preparation', message: `Step ${i}`, at: i,
    }))));
    const first = panel('Step 499');
    const app = run(storage, first);
    first.nodes['[data-director-current-message]'].textContent = 'Step 500';
    app.advance(1);
    app.events.get('htmx:afterSwap')();
    const rows = JSON.parse(storage.get('director-message-history:/book/english'));
    assert.equal(rows.length, 500);
    assert.equal(rows[0].message, 'Step 1');
    assert.equal(rows[499].message, 'Step 500');
});
