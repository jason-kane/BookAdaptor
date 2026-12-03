const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const {JSDOM} = require('jsdom');

test('choosing an older frame updates submission fields and exact source preview', () => {
    const dom = new JSDOM(`<img id="injection-source-85" src="/old.png">
        <a id="injection-source-link-85" href="/old.png">Old source</a>
        <form><input name="extension_source_image" value="84">
            <input name="extension_source_frame" value="displayed_end">
            <button type="button" id="older" data-injection-source-choice data-image-index="85"
                data-source-image="80" data-source-frame="first" data-preview-url="/source.png?source_image=80&frame=first"
                data-source-label="Image 80 · Base frame" aria-pressed="false"><img></button>
            <button id="previous" data-injection-source-choice aria-pressed="true"></button>
            <button id="missing" data-injection-source-choice disabled></button>
        </form>`, {url: 'http://localhost/'});
    const {document} = dom.window;
    vm.runInNewContext(fs.readFileSync('src/artifact_editor/static/js/injection-sources.js', 'utf8'), {document});
    document.querySelector('#older img').click();
    assert.equal(document.querySelector('[name="extension_source_image"]').value, '80');
    assert.equal(document.querySelector('[name="extension_source_frame"]').value, 'first');
    assert.equal(document.getElementById('older').getAttribute('aria-pressed'), 'true');
    assert.equal(document.getElementById('previous').getAttribute('aria-pressed'), 'false');
    assert.equal(document.getElementById('injection-source-85').getAttribute('src'), '/source.png?source_image=80&frame=first');
    assert.equal(document.getElementById('injection-source-link-85').textContent, 'Image 80 · Base frame');
    document.getElementById('missing').click();
    assert.equal(document.querySelector('[name="extension_source_image"]').value, '80');
});
