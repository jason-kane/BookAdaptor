const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function setup() {
    const handlers = {};
    const calls = [];
    const progress = {dataset: {videoState: 'running'}};
    const container = {dataset: {}, querySelector: () => progress};
    const context = {
        window: {htmx: {trigger: (...args) => calls.push(args)}},
        document: {body: {}, querySelector: () => container,
            addEventListener: (event, fn) => handlers[event] = fn},
    };
    vm.runInNewContext(fs.readFileSync('src/artifact_editor/static/js/book-character-references.js', 'utf8'), context);
    return {context, calls, progress, container, message: () => handlers['htmx:wsAfterMessage']()};
}

test('refreshes cards once after a pushed terminal state', () => {
    for (const state of ['complete', 'failed', 'cancelled']) {
        const s = setup();
        s.message();
        assert.equal(s.calls.length, 0);
        s.progress.dataset.videoState = state;
        s.message();
        s.message();
        assert.equal(s.calls.length, 1);
        assert.equal(s.calls[0][1], 'character-references-complete');
    }
});

test('ignores unrelated socket messages after the completed panel replaces the watcher', () => {
    const s = setup();
    s.context.document.querySelector = () => null;
    s.message();
    assert.equal(s.calls.length, 0);
});
