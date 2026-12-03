const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const {JSDOM} = require('jsdom');

const source = fs.readFileSync('src/artifact_editor/static/js/chapter-timeline.js', 'utf8');
const start = source.indexOf('function updateTimelineSegmentOwnership(');
const end = source.indexOf("document.addEventListener('DOMContentLoaded', initializeChapterTimeline)", start);

function setup(responses = []) {
    const dom = new JSDOM(`<div id="chapter-timeline-status" hidden></div>
        <div id="chapter-timeline-scroll"><div id="chapter-phrase-list"
            data-move-url="/move" data-assign-phrase-url="/assign">
            <details data-timeline-type="image" data-timeline-index="42"></details>
            <fieldset data-timeline-type="phrase" data-timeline-index="135">
                <button data-phrase-drag-handle draggable="true">⠿</button><span>She asks.</span>
            </fieldset>
            <details data-timeline-type="image" data-timeline-index="43"></details>
            <fieldset data-timeline-type="phrase" data-timeline-index="136">Question.</fieldset>
        </div></div>`);
    const {document} = dom.window;
    const list = document.getElementById('chapter-phrase-list');
    const calls = [], swaps = [], selections = [];
    const context = {
        document, window: dom.window, URLSearchParams,
        initializeTimelineCompletionFilter() {}, initializeTimelineImageNavigation() {},
        initializeTimelineImageBackgrounds() {},
        scrollToTimelineImage: index => selections.push(index),
        fetch: async (url, options) => {
            calls.push({url, body: Object.fromEntries(options.body)});
            return responses[calls.length - 1] || {ok: true, text: async () => list.innerHTML};
        },
        htmx: {swap: (target, html, options) => {
            swaps.push(options.swapStyle);
            if (options.swapStyle === 'innerHTML') target.innerHTML = html;
        }},
    };
    vm.runInNewContext(source.slice(start, end) + '\ninitializeChapterTimeline();', context);
    function drag(type, element, dataTransfer = {setData() {}}) {
        const event = new dom.window.Event(type, {bubbles: true, cancelable: true});
        Object.assign(event, {dataTransfer, clientY: 0});
        element.dispatchEvent(event);
        return event;
    }
    return {document, list, calls, swaps, selections, drag};
}

test('phrase grip drops into an extension through the boundary-assignment route', async () => {
    const h = setup();
    const grip = h.document.querySelector('[data-phrase-drag-handle]');
    const extension = h.document.querySelector('[data-timeline-index="43"]');
    const originalOrder = [...h.document.querySelectorAll('[data-timeline-type="phrase"]')]
        .map(el => el.dataset.timelineIndex);
    assert.equal(h.drag('dragstart', grip).defaultPrevented, false);
    assert.equal(h.drag('dragover', extension).defaultPrevented, true);
    assert.equal(extension.classList.contains('drop-inside'), true);
    h.drag('drop', extension);
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(h.calls, [{url: '/assign', body: {phrase_index: '135', image_index: '43'}}]);
    assert.deepEqual(h.swaps, ['innerHTML']);
    assert.deepEqual(h.selections, [43]);
    assert.deepEqual([...h.document.querySelectorAll('[data-timeline-type="phrase"]')]
        .map(el => el.dataset.timelineIndex), originalOrder);
    assert.match(h.document.getElementById('chapter-timeline-status').textContent, /Spoken order is unchanged/);
});

test('dragging selected phrase text cannot reorder the source', () => {
    const h = setup();
    const text = h.document.querySelector('[data-timeline-type="phrase"] span');
    assert.equal(h.drag('dragstart', text).defaultPrevented, true);
    h.drag('drop', h.document.querySelector('[data-timeline-index="43"]'));
    assert.deepEqual(h.calls, []);
});

test('phrases cannot be dropped onto other phrases', () => {
    const h = setup();
    h.drag('dragstart', h.document.querySelector('[data-phrase-drag-handle]'));
    const otherPhrase = h.document.querySelector('[data-timeline-index="136"]');
    assert.equal(h.drag('dragover', otherPhrase).defaultPrevented, false);
    h.drag('drop', otherPhrase);
    assert.deepEqual(h.calls, []);
});

test('silence and phrase indentation follow their current image segment', () => {
    const h = setup();
    const extension = h.document.querySelector('[data-timeline-index="43"]');
    extension.setAttribute('data-sequence-extension', '');
    extension.dataset.sequenceRoot = '42';
    const silence = h.document.createElement('div');
    silence.dataset.timelineType = 'silence';
    extension.after(silence);
    const ownershipEnd = source.indexOf('function initializeChapterTimeline()');
    vm.runInNewContext(source.slice(start, ownershipEnd) + '\nupdateTimelineSegmentOwnership(list);', {list: h.list});
    assert.equal(silence.hasAttribute('data-sequence-extension'), true);
    assert.equal(silence.dataset.imageSegment, '43');
    assert.equal(h.document.querySelector('[data-timeline-index="136"]').hasAttribute('data-sequence-extension'), true);
    const base = h.document.querySelector('[data-timeline-index="42"]');
    base.after(silence);
    vm.runInNewContext(source.slice(start, ownershipEnd) + '\nupdateTimelineSegmentOwnership(list);', {list: h.list});
    assert.equal(silence.hasAttribute('data-sequence-extension'), false);
    assert.equal(silence.dataset.imageSegment, '42');
});


test('silence summary expands on click and reflects duration edits when collapsed', () => {
    const h = setup();
    const panel = h.document.createElement('div');
    panel.dataset.timelineType = 'silence';
    panel.innerHTML = '<button class="chapter-silence-summary">0.500 Seconds of Silence</button><input name="duration" type="number" min="0" max="5" step="0.001" value="0.500">';
    h.list.append(panel);
    const summary = panel.querySelector('button');
    summary.dispatchEvent(new h.document.defaultView.FocusEvent('focusin', {bubbles:true}));
    assert.equal(panel.classList.contains('selected'),false);
    summary.click();
    assert.equal(panel.classList.contains('selected'),true);
    const input=panel.querySelector('input');
    input.value='1.25';
    input.dispatchEvent(new h.document.defaultView.Event('input',{bubbles:true}));
    assert.equal(summary.textContent,'1.250 Seconds of Silence');
    input.value='8';
    input.dispatchEvent(new h.document.defaultView.Event('input',{bubbles:true}));
    assert.equal(summary.textContent,'1.250 Seconds of Silence');
    panel.classList.remove('selected');
    summary.click();
    assert.equal(panel.classList.contains('selected'),true);
});

test('multiple panel moves and a rejected move leave dragging available', async () => {
    const h = setup([null, {ok: false, text: async () => 'Invalid destination'}]);
    const first = h.document.querySelector('[data-timeline-index="42"]');
    const second = h.document.querySelector('[data-timeline-index="43"]');
    const phrase = h.document.querySelector('[data-timeline-index="136"]');
    for (const item of [first, second, first]) {
        assert.equal(h.drag('dragstart', item).defaultPrevented, false);
        h.drag('drop', phrase);
        h.drag('dragend', item);
        await new Promise(resolve => setImmediate(resolve));
        assert.equal(h.document.getElementById('chapter-timeline-status').hidden, false);
        if (h.calls.length === 2) assert.match(h.document.getElementById('chapter-timeline-status').textContent, /Invalid destination/);
    }
    assert.equal(h.calls.length, 3);
    assert.deepEqual(h.calls.map(call => call.body.image_index), ['42', '43', '42']);
    assert.deepEqual(h.swaps, ['none', 'none']);
    assert.equal(h.document.getElementById('chapter-timeline-status').textContent, 'Panel position saved.');
});
