const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {JSDOM} = require('jsdom');

const dom = new JSDOM('<!doctype html><html><body></body></html>', {runScripts: 'outside-only', pretendToBeVisual: true});
for (const key of ['window', 'document', 'Node', 'Element', 'Text', 'HTMLElement', 'MutationObserver', 'DOMParser', 'getComputedStyle']) {
    global[key] = key === 'getComputedStyle' ? dom.window.getComputedStyle.bind(dom.window) : dom.window[key];
}
dom.window.Range.prototype.getBoundingClientRect = () => ({top: 0, left: 0, width: 0, height: 0});
dom.window.Range.prototype.getClientRects = () => [];
global.navigator = dom.window.navigator;
dom.window.eval(fs.readFileSync('src/artifact_editor/static/js/quill.min.js', 'utf8'));
const Quill = dom.window.Quill;

const load = () => import('../src/artifact_editor/static/js/chapter-dinkus.mjs');
async function editor(ops) {
    const module = await load();
    module.registerDinkus(Quill);
    const container = document.createElement('div');
    document.body.append(container);
    const quill = new Quill(container);
    quill.setContents({ops: module.editorDinkuses(ops)});
    quill.history.clear();
    return {quill, ...module};
}

test('all styles are atomic block embeds and survive a storage reload', async () => {
    const {dinkusStyles} = await load();
    const source = [{insert: 'Before.\n'}, ...dinkusStyles.map(dinkus => ({insert: '\n', attributes: {dinkus}})), {insert: 'After.\n'}];
    const {quill, storedDinkuses, editorDinkuses} = await editor(source);
    assert.equal(quill.root.querySelectorAll('.ql-dinkus').length, 7);
    assert.deepEqual(JSON.parse(JSON.stringify(storedDinkuses(Array.from(quill.getContents().ops)))), source);
    assert.equal(quill.getText(), 'Before.\nAfter.\n');
    quill.setContents({ops: editorDinkuses(source)});
    assert.deepEqual(JSON.parse(JSON.stringify(storedDinkuses(Array.from(quill.getContents().ops)))), source);
});

test('insertion splits a prose line, preserves words and formatting, and undoes once', async () => {
    const {quill, insertDinkus, storedDinkuses} = await editor([{insert: 'BeforeAfter', attributes: {bold: true}}, {insert: '\n'}]);
    const before = JSON.stringify(quill.getContents());
    quill.setSelection(6, 0, 'silent');
    insertDinkus(quill, 'fleuron');
    assert.equal(quill.root.querySelectorAll('.ql-dinkus').length, 1);
    assert.equal(quill.getText(), 'Before\nAfter\n');
    assert.equal(storedDinkuses(Array.from(quill.getContents().ops)).filter(op => op.attributes?.dinkus).length, 1);
    quill.history.undo();
    assert.equal(JSON.stringify(quill.getContents()), before);
    quill.history.redo();
    assert.equal(quill.root.querySelectorAll('.ql-dinkus').length, 1);
});

test('backspace deletes one ornament and undo restores its style', async () => {
    const {quill} = await editor([{insert: 'Before\n'}, {insert: '\n', attributes: {dinkus: 'closing'}}, {insert: 'After\n'}]);
    quill.deleteText(7, 1, 'user');
    assert.equal(quill.root.querySelectorAll('.ql-dinkus').length, 0);
    assert.equal(quill.getText(), 'Before\nAfter\n');
    quill.history.undo();
    assert.equal(quill.root.querySelector('.ql-dinkus').dataset.dinkus, 'closing');
});

test('timeline source position resolves to the ornament embed for style replacement', async () => {
    const {quill, storedDinkuses} = await editor([{insert: 'Before.\n'}, {insert: '\n', attributes: {dinkus: 'closing'}}, {insert: 'After.\n'}]);
    const [leaf] = quill.getLeaf(8);
    assert.equal(leaf.statics.blotName, 'dinkus');
    const Delta = Quill.import('delta');
    quill.updateContents(new Delta().retain(8).delete(1).insert({dinkus: 'fleuron'}), 'user');
    assert.equal(quill.root.querySelector('.ql-dinkus').dataset.dinkus, 'fleuron');
    assert.equal(storedDinkuses(Array.from(quill.getContents().ops))[1].attributes.dinkus, 'fleuron');
});
