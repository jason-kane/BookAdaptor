const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const {JSDOM} = require('jsdom');

test('augmentation shows loading and server errors without changing the description', () => {
    const dom = new JSDOM(`<wa-textarea id="Tin_description"></wa-textarea>
        <div class="character-image-description-picker">
          <wa-button data-character-image-augment>Augment from Image</wa-button>
          <small data-image-description-status role="status"></small>
        </div>`);
    const {document} = dom.window;
    const field = document.querySelector('wa-textarea');
    field.value = 'Current edited text.';
    const button = document.querySelector('wa-button');
    const status = document.querySelector('[role="status"]');
    vm.runInNewContext(fs.readFileSync('src/artifact_editor/static/js/characters.js', 'utf8'),
        {window:dom.window, document, Date});
    button.dispatchEvent(new dom.window.CustomEvent('htmx:beforeRequest', {bubbles:true,detail:{elt:button}}));
    assert.match(status.textContent, /Inspecting/);
    button.dispatchEvent(new dom.window.CustomEvent('htmx:responseError', {bubbles:true,
        detail:{elt:button,xhr:{responseText:'Choose a source image'}}}));
    assert.equal(status.textContent, 'Choose a source image');
    assert.equal(field.value, 'Current edited text.');
});
