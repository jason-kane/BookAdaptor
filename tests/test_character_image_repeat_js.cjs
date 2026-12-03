const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('src/artifact_editor/static/js/characters.js', 'utf8');

function setup() {
    const listeners = {}, fields = {}, containers = [];
    let ids = 0;
    function card(tag) {
        const status = {id: 'video-progress-initial-' + tag, dataset: {videoState: 'complete', imageRefreshed: 'true'}};
        const button = {disabled: false};
        const preview = {replaceChildren(image) {this.image = image;}};
        const panel = {style: {}};
        const container = {dataset: {characterImage: 'initial-' + tag, imageSrc: '/' + tag + '.png'},
            querySelector(selector) {return selector === 'wa-button' ? button : selector === '[data-character-preview]' ? preview : status;},
            closest(selector) {return selector === '[data-character-panel]' ? panel : container;}};
        button.closest = () => container;
        fields[tag + '_description'] = {value: 'First description', focus() {this.focused = true;}};
        Object.assign(container, {status, button, preview});
        containers.push(container);
        return container;
    }
    const context = vm.createContext({window: {}, Date,
        crypto: {randomUUID() {return '00000000-0000-4000-8000-' + String(++ids).padStart(12, '0');}},
        document: {
            addEventListener(name, handler) {(listeners[name] ||= []).push(handler);},
            querySelectorAll() {return containers;},
            getElementById(id) {return fields[id] || containers.find(c => c.status.id === id)?.status;},
            createElement() {return {style: {}};},
        }});
    vm.runInContext(source, context);
    const dispatch = (name, event) => listeners[name].forEach(fn => fn(event));
    return {context, listeners, fields, card, dispatch,
        send(container, tag) {
            const event = {target: container.button, detail: {parameters: {action: 'character_image', character_tag: tag, job_id: 'initial-' + tag}},
                preventDefault() {this.cancelled = true;}};
            dispatch('htmx:wsConfigSend', event);
            if (!event.cancelled) dispatch('htmx:wsAfterSend', {target: container.button, detail: {}});
            return event;
        }};
}

test('regeneration uses a new job ID, edited description, and matching progress target', () => {
    const s = setup(), c = s.card('Jack');
    const first = s.send(c, 'Jack');
    assert.equal(c.button.disabled, true);
    c.status.dataset.videoState = 'complete';
    s.dispatch('htmx:wsAfterMessage', {});
    assert.equal(c.button.disabled, false);
    assert.equal(c.button.textContent, 'Regenerate Image');
    s.fields.Jack_description.value = 'A new outfit, edited since the first generation';
    const second = s.send(c, 'Jack');
    assert.notEqual(first.detail.parameters.job_id, second.detail.parameters.job_id);
    assert.equal(second.detail.parameters.description, s.fields.Jack_description.value);
    assert.equal(c.dataset.characterImage, second.detail.parameters.job_id);
    assert.equal(c.status.id, 'video-progress-' + second.detail.parameters.job_id);
    assert.equal(c.status.dataset.videoState, undefined);
    assert.equal(c.status.dataset.imageRefreshed, undefined);
    assert.equal(c.button.disabled, true);
    c.status.dataset.videoState = 'complete';
    s.dispatch('htmx:wsAfterMessage', {});
    assert.equal(c.button.disabled, false);
    assert.ok(c.preview.image.src.startsWith('/Jack.png?v='));
});

test('blank descriptions cancel without consuming or changing a job ID', () => {
    const s = setup(), c = s.card('Jack');
    s.fields.Jack_description.value = ' ';
    assert.equal(s.send(c, 'Jack').cancelled, true);
    assert.equal(c.dataset.characterImage, 'initial-Jack');
    assert.equal(s.fields.Jack_description.focused, true);
});

test('reloading the script does not add duplicate image handlers', () => {
    const s = setup();
    vm.runInContext(source, s.context);
    assert.equal(s.listeners['htmx:wsConfigSend'].length, 1);
    assert.equal(s.listeners['htmx:wsAfterMessage'].length, 1);
});

test('failed jobs and connection errors allow another intentional attempt', () => {
    const s = setup(), jack = s.card('Jack'), tip = s.card('Tip');
    const first = s.send(jack, 'Jack');
    jack.status.dataset.videoState = 'failed';
    s.dispatch('htmx:wsAfterMessage', {});
    assert.equal(jack.button.disabled, false);
    const retry = s.send(jack, 'Jack');
    assert.notEqual(retry.detail.parameters.job_id, first.detail.parameters.job_id);
    s.dispatch('htmx:wsError', {target: jack.button});
    assert.equal(jack.button.disabled, false);
    assert.equal(tip.dataset.characterImage, 'initial-Tip');
});
