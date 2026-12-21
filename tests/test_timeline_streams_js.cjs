const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const {JSDOM} = require('jsdom');
const source = fs.readFileSync('src/artifact_editor/static/js/chapter-timeline.js', 'utf8');

test('cause and effect spans use identical grid lines across overlaps and zoom changes', () => {
    const {document} = new JSDOM('<div id="list"></div>').window;
    const list = document.querySelector('#list');
    const add = (type, id, start, duration) => {
        const panel = document.createElement('div');
        panel.id = id;
        panel.dataset.timelineType = type;
        panel.innerHTML = '<div class="chapter-timeline-timing" data-start="' + start +
            '" data-duration="' + duration + '"></div>';
        list.append(panel);
        return panel;
    };
    const image = add('image','image',0,2.25);
    const a = add('sound','a',0.5,1.5);
    const b = add('sound','b',1,1);
    const phrase = add('phrase','phrase_1',0,2);
    phrase.insertAdjacentHTML('beforeend','<span data-word-cut="2">sound</span>');
    Object.assign(a.firstChild.dataset, {anchorPhrase:'1',anchorWord:'1'});
    const silence = add('silence','silence',2,.25);
    const {layoutTimelineStreams} = vm.runInNewContext(source.slice(source.indexOf('function layoutTimelineStreams'),
        source.indexOf('function initializeTimelineStreams')) + '({layoutTimelineStreams})',
        {document, CSS:{escape: String}, timelineHideComplete:false});
    layoutTimelineStreams(list, 120);
    assert.equal(list.style.gridTemplateRows,'60px 60px 120px 30px');
    assert.equal(image.style.gridRow,'1 / 5');
    assert.equal(phrase.style.gridRow,'1 / 4');
    assert.equal(silence.style.gridRow,'4 / 5');
    assert.equal(a.style.gridRow,'2 / 4');
    assert.equal(b.style.gridRow,'3 / 4');
    assert.equal(a.style.gridColumn,'2');
    assert.equal(phrase.style.gridColumn,'1');
    assert.notEqual(a.style.marginInlineStart,b.style.marginInlineStart);
    assert.equal(phrase.querySelector('[data-sound-anchor]').textContent,'sound');
    phrase.classList.add('selected');
    layoutTimelineStreams(list, 60);
    assert.equal(phrase.style.gridColumn,'1 / -1');
    phrase.classList.remove('selected');
    layoutTimelineStreams(list, 60);
    assert.equal(list.style.gridTemplateRows,'30px 30px 60px 15px');
});
