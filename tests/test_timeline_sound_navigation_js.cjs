const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const {JSDOM} = require('jsdom');

test('missing cue picker, workflow links and deep links open the correct sound after timeline load', () => {
    const {window} = new JSDOM(`
        <wa-drawer open><a data-missing-sound-link href="#timeline-sound-15">Missing sound #15</a></wa-drawer>
        <div id="chapter-timeline-scroll">
            <select id="timeline-sound-picker"></select>
            <div id="chapter-phrase-list">
                <div id="timeline-image-15" data-timeline-type="image"></div>
                <div id="timeline-sound-0" data-timeline-type="sound" data-timeline-index="0" data-sound-ready="true" hidden>
                    <div class="chapter-sound-heading"><strong tabindex="-1">Sound #0</strong></div>
                    <span class="sound-clip-label">Wind</span><div class="chapter-timeline-timing" data-start="4"></div>
                </div>
                <div id="timeline-sound-15" data-timeline-type="sound" data-timeline-index="15" data-sound-ready="false">
                    <div class="chapter-sound-heading"><strong tabindex="-1">Sound #15</strong></div>
                    <span class="sound-clip-label">Soft cough</span>
                    <div class="chapter-timeline-timing" data-start="108.1"><span class="timeline-anchor">At “coughed”</span></div>
                </div>
            </div>
        </div>`, {url:'https://example.org/chapter/#timeline-sound-15'});
    const {document, location, Option, Event} = window;
    const viewport = document.getElementById('chapter-timeline-scroll');
    const header = document.createElement('div');
    header.className = 'timeline-headings';
    Object.defineProperty(header, 'offsetHeight', {value: 65});
    viewport.prepend(header);
    const cough = document.getElementById('timeline-sound-15');
    cough.getBoundingClientRect = () => ({top: 320 - viewport.scrollTop});
    const script = fs.readFileSync('src/artifact_editor/static/js/chapter-timeline.js', 'utf8');
    vm.runInNewContext(script.slice(script.indexOf('function refreshTimelineSoundPicker'),
        script.indexOf('function refreshExtensionRedrawControls')), {
        document, window, location, Option, URLSearchParams, requestAnimationFrame: f => f(),
    });
    document.dispatchEvent(new Event('htmx:afterSettle'));
    assert.equal(viewport.scrollTop, 255);
    const picker = document.querySelector('select');
    assert.equal(picker.options[0].text, 'Sounds · 1 missing');
    assert.equal(picker.options[2].text, '#15 · Missing · 1:48 · Soft cough · At “coughed”');
    picker.value = 'timeline-sound-0';
    picker.dispatchEvent(new Event('change', {bubbles:true}));
    assert.equal(document.querySelector('.selected').id, 'timeline-sound-0');
    assert.equal(document.querySelector('.selected').hidden, false);
    document.querySelector('a').click();
    assert.equal(viewport.scrollTop, 255);
    assert.equal(document.querySelectorAll('.selected').length, 1);
    assert.equal(document.activeElement.textContent, 'Sound #15');
    cough.dataset.soundReady = 'true';
    document.dispatchEvent(new Event('htmx:afterSettle'));
    assert.equal(picker.options[0].text, 'Sounds (2)');
});
