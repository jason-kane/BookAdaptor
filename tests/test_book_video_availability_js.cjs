const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {JSDOM} = require('jsdom');

test('Textoviva keeps long missing lists expandable and clears them as chapters finish', () => {
    const {window} = new JSDOM(`<div id="book-video-availability" data-limit="5">
        <p data-short></p><details><summary></summary><div data-remaining></div></details></div>`,
        {runScripts: 'outside-only'});
    const script = fs.readFileSync('src/artifact_editor/static/js/book-pages.js', 'utf8');
    window.Quill = {import: () => ({}), register() {}};
    window.eval(script.replace(/^import Quill .*;/, ''));
    const notice = window.document.getElementById('book-video-availability');
    const details = notice.querySelector('details');
    const short = notice.querySelector('[data-short]');
    const missing = Array.from({length: 569}, (_, i) => i + 1);
    window.showVideoAvailability({enabled: false, missing});
    assert.equal(details.open, false);
    assert.equal(short.hidden, true);
    assert.match(details.querySelector('summary').textContent, /Missing: 1, 2, 3, 4, 5… \(564 more\)$/);
    assert.equal(details.querySelector('[data-remaining]').textContent, missing.slice(5).join(', '));
    details.open = true;
    window.showVideoAvailability({enabled: false, missing: [2, 7, 22, 99, 105, 212]});
    assert.equal(details.open, true);
    assert.equal(details.querySelector('[data-remaining]').textContent, '212');
    window.showVideoAvailability({enabled: false, missing: [2, 7, 22, 99, 105]});
    assert.equal(details.hidden, true);
    assert.equal(short.hidden, false);
    assert.match(short.textContent, /Missing: 2, 7, 22, 99, 105\.$/);
    window.showVideoAvailability({enabled: true, missing: []});
    assert.equal(notice.hidden, true);
});
