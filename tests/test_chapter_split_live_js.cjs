const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function setup() {
    const handlers = {}, requests = [], swaps = [], preserved = [], timers = [];
    let now = 100000, server;
    const open = {id: 'timeline-image-1'};
    const row = {id: 'phrase_1', top: 30, getBoundingClientRect() { return {top: this.top, bottom: this.top + 50}; }};
    const list = {isConnected: true, dataset: {timelineRevision: 'a'}, contains: node => !!node?.editing,
        querySelectorAll: selector => selector.startsWith('details') ? [open] : [row]};
    const viewport = {scrollTop: 325, getBoundingClientRect: () => ({top: 20})};
    const panel = {querySelector: selector => selector === '#chapter-phrase-list' ? list : viewport,
        getAttribute: () => '/timeline'};
    const document = {activeElement: null, querySelector: () => panel, getElementById: () => row,
        addEventListener: (name, handler) => handlers[name] = handler};
    const s = {handlers, requests, swaps, preserved, timers, document, list, viewport, row, fail: false};
    vm.runInNewContext(fs.readFileSync('src/artifact_editor/static/js/chapter-split-live.js', 'utf8'), {
        document, window: {htmx: {swap: (...args) => {
            swaps.push(args);
            list.dataset.timelineRevision = server;
            row.top += s.shift || 0;
            handlers['htmx:afterSwap']();
        }}},
        fetch: async url => { requests.push(url); return {ok: !s.fail, status: 500, text: async () => ''}; },
        DOMParser: class {parseFromString() {return {querySelector: () => ({outerHTML: '<div>phrases</div>',
            querySelector: () => ({setAttribute: (...args) => preserved.push(args)})})};}},
        CSS: {escape: x => x}, console: {warn() {}}, Date: {now: () => now},
        setTimeout: (fn, delay) => { if (!delay) return fn(); timers.push({fn, delay}); return timers.length; },
    });
    s.update = (value, rendered = value) => {
        server = rendered;
        handlers['chapter:timeline-revision']({detail: {revision: value}});
        return settle();
    };
    s.tick = () => { const timer = timers.shift(); now += timer.delay; timer.fn(); return settle(); };
    return s;
}
const settle = () => new Promise(resolve => setImmediate(resolve));

test('a changed revision updates once, and repeated snapshots do not refetch', async () => {
    const s = setup();
    await s.update('a');
    assert.equal(s.requests.length, 0, 'the page already shows this revision');
    await s.update('b');
    assert.equal(s.swaps.length, 1);
    assert.deepEqual(s.preserved, [['hx-preserve', 'true']]);
    await s.update('b');
    assert.equal(s.requests.length, 1);
    assert.equal(s.timers.length, 0, 'nothing is scheduled while nothing changes');
});

test('a burst of changes becomes one later refresh', async () => {
    const s = setup();
    await s.update('b');
    for (const value of ['c', 'd', 'e']) await s.update(value);
    assert.equal(s.requests.length, 1);
    assert.equal(s.timers.length, 1);
    await s.tick();
    assert.equal(s.requests.length, 2);
    assert.equal(s.list.dataset.timelineRevision, 'e');
    assert.equal(s.timers.length, 0);
});

test('a page newer than the socket does not refetch in a loop', async () => {
    const s = setup();
    await s.update('b', 'newer');
    s.handlers['htmx:afterSwap'](); await settle();
    assert.equal(s.requests.length, 1);
    assert.equal(s.timers.length, 0);
});

test('panels added above the reader do not move the view', async () => {
    const s = setup();
    s.shift = 200;
    await s.update('b');
    assert.equal(s.viewport.scrollTop, 525);
});

test('an active editor is preserved until focus leaves', async () => {
    const s = setup();
    s.document.activeElement = {editing: true, matches: () => true};
    await s.update('b');
    assert.equal(s.requests.length, 0);
    s.document.activeElement = null;
    s.handlers.focusout(); await settle();
    assert.equal(s.swaps.length, 1);
});

test('a failed refresh is retried on the next socket message', async () => {
    const s = setup();
    s.fail = true;
    await s.update('b');
    assert.equal(s.swaps.length, 0);
    s.fail = false;
    await s.update('b');
    await s.tick();
    assert.equal(s.swaps.length, 1);
});
