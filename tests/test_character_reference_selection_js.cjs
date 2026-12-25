const assert = require('node:assert/strict');
const fs = require('node:fs');
const {JSDOM} = require('jsdom');
const card = (name, reference = false) => `<div data-source-image="${name}" class="training-image-card ${reference ? 'is-reference' : ''}">
    <button data-select-training-image aria-pressed="false"><img alt="${name}"></button>
    <div data-training-image-actions hidden><form><input name="reference" value="${name}"><button>Make Reference</button></form></div>
    <button data-delete-training-image></button></div>`;
const dom = new JSDOM(`<form id="training-views-form" action="/" data-size="5" data-live-url="ws://example">
    <div id="training-views-progress"><div class="training-progress-fill"></div></div></form>
    <p id="training-views-status"></p><p id="training-images-error"></p>
    <div id="review-images-grid">${card('a', true)}${card('b')}${card('c')}</div>
    <template id="review-image-template">${card('')}</template>`, {runScripts:'outside-only'});
const {window} = dom;
window.WebSocket = class {close() {}};
window.eval(fs.readFileSync('src/artifact_editor/static/js/character-lora.js', 'utf8'));
const image = name => window.document.querySelector(`[data-source-image="${name}"]`);
const click = name => image(name).querySelector('img').click();
const actions = name => image(name).querySelector('[data-training-image-actions]');
click('b');
assert.ok(image('a').classList.contains('is-reference'));
assert.ok(image('b').classList.contains('is-selected'));
assert.equal(actions('b').hidden, false);
click('c');
assert.equal(image('b').classList.contains('is-selected'), false);
assert.equal(actions('b').hidden, true);
assert.equal(actions('c').hidden, false);
click('a');
assert.equal(actions('c').hidden, true);
assert.equal(actions('a').hidden, true);
assert.ok(image('a').classList.contains('is-reference'));
click('b');
click('b');
assert.equal(actions('b').hidden, true);
assert.equal(image('b').querySelector('[data-select-training-image]').getAttribute('aria-pressed'), 'false');
window.close();
console.log('Character reference selection checks passed');
