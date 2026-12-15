const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function setup(metadata = null) {
    const fields = {};
    const element = () => ({handlers: {}, dataset: {}, style: {setProperty() {}},
        addEventListener(name, fn) {this.handlers[name] = fn;}, setAttribute() {}});
    for (const name of ['metadata', 'slider', 'number', 'time', 'total', 'source', 'kind', 'image', 'source-title', 'span', 'original', 'original-link']) fields[name] = element();
    fields.slider.parentElement = element();
    const steps = [-1, 1].map(step => Object.assign(element(), {dataset: {frameStep: String(step)}}));
    const inspector = {querySelector: s => fields[s.slice(12, -1)], querySelectorAll: () => steps};
    let time = 1;
    const handlers = {};
    const player = {duration: () => 10, currentTime(value) {if (value !== undefined) time = value; return time;},
        pause() {}, isDisposed: () => false, on: (name, fn) => {handlers[name] = fn;}};
    const source = fs.readFileSync('src/artifact_editor/static/js/textoviva-player.js', 'utf8');
    const block = source.slice(source.indexOf('            const inspector ='), source.indexOf('            let centeredPhrase'));
    const context = {stack: {querySelector: selector => selector === '[data-frame-inspector]' ? inspector : fields[selector.slice(12, -1)]}, player,
        timeline: {fps: 25, images: [{index: '9', start: 0, end: 249}]},
        video: {dataset: {frameMetadataUrl: '/metadata', originalFrameUrl: '/original'}},
        window: {location: {href: 'http://localhost/chapter'}}, URL,
        fetch: async () => ({ok: true, json: async () => ({frame: 25, metadata})})};
    vm.runInNewContext(block, context);
    return {fields, steps, player, handlers, context};
}

test('scrubber and persistent tooltip show the exact frame, with bounded one-frame steps', () => {
    const s = setup();
    vm.runInNewContext('updateFramePosition()', s.context);
    assert.equal(s.fields.slider.value, '25');
    assert.equal(s.fields.slider.max, '249');
    assert.equal(s.fields.number.textContent, 'Frame 25');
    s.steps[1].handlers.click();
    assert.equal(s.player.currentTime(), 26.25 / 25);
    assert.equal(s.fields.number.textContent, 'Frame 26');
    s.fields.slider.value = '249';
    s.fields.slider.handlers.input();
    assert.equal(s.steps[1].disabled, true);
    assert.equal(s.fields.time.textContent, '00:09.960');
});

test('source metadata becomes readable labels and a preview at the selected frame', async () => {
    const s = setup({image_path: '/active/book/animation/image_000009/frame_000025.png',
        image_filename: 'frame_000025.png', phrase_id: '4', first_frame_index: 0, max_frame_index: 249});
    s.handlers.seeked();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(s.fields.kind.textContent, 'Animation');
    assert.equal(s.fields['source-title'].textContent, 'Original frame 25');
    assert.equal(s.fields.image.textContent, 'Image 9');
    assert.equal(s.fields.span.textContent, 'Phrase 4 · Frames 0–249');
    assert.equal(s.fields.original.src, 'http://localhost/original?time=1.01');
    assert.equal(s.fields.source.hidden, false);
    s.fields.original.onerror();
    assert.equal(s.fields.source.hidden, true);
    assert.match(s.fields.metadata.textContent, /no longer on disk/);
});
