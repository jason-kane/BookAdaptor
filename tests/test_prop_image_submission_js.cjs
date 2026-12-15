const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');

test('prop image clicks create distinct tracked jobs and refresh previews through the shared socket', () => {
    const handlers = {};
    const status = {id: 'video-progress-initial', dataset: {videoState: 'complete', imageRefreshed: 'true'}};
    const button = {disabled: false, closest: () => card};
    const field = {value: 'A chess board'};
    let previewCount = 0, serial = 0;
    const preview = {replaceChildren() { previewCount++; }};
    const card = {dataset: {propImage: 'initial', imageSrc: '/props/board/image.png'},
        closest: () => ({querySelector: () => field}),
        querySelector: selector => selector === 'wa-button' ? button : selector === '[data-prop-preview]' ? preview : status};
    vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../src/artifact_editor/static/js/props.js'), 'utf8'), {
        window: {}, crypto: {randomUUID: () => `request-${++serial}`}, Date,
        document: {addEventListener: (event, fn) => {handlers[event] = fn;},
            querySelectorAll: () => [card], getElementById: id => id === status.id ? status : null,
            createElement: () => ({style: {}})},
    });
    function click() {
        const event = {target: button, detail: {elt: button, parameters: {action: 'prop_image'}}, preventDefault() {assert.fail('valid description rejected');}};
        handlers['htmx:configRequest'](event);
        assert.equal(event.detail.parameters.description, field.value);
        assert.equal(button.disabled, true);
        assert.equal(status.id, `video-progress-${event.detail.parameters.job_id}`);
        return event.detail.parameters.job_id;
    }
    const first = click();
    status.dataset.videoState = 'complete';
    handlers['htmx:wsAfterMessage']();
    assert.equal(button.disabled, false);
    assert.equal(previewCount, 1);
    const second = click();
    assert.notEqual(first, second);
    assert.equal(status.dataset.videoState, undefined);
    assert.equal(status.dataset.imageRefreshed, undefined);
    handlers['htmx:wsError']({target: {querySelectorAll: () => [card]}, detail: {}});
    assert.equal(button.disabled, false);
    assert.match(status.textContent, /connection failed/);
});
