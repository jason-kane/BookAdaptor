const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {JSDOM} = require('jsdom');

const script = fs.readFileSync('src/artifact_editor/static/js/sound-mixer.js', 'utf8');
function mixer(length = 60) {
    const {window} = new JSDOM('', {runScripts:'outside-only'});
    window.eval(script);
    const mix = window.document.createElement('sound-mixer');
    const fields = {start:2, stop:2+length, volume:100, end_volume:100, hold:0, fade:0, cue:'together', delay:0};
    mix.innerHTML = Object.entries(fields).map(([name, value]) => '<input name="'+name+'" value="'+value+'">').join('') +
        '<input name="blocking"><input data-in><input data-out><canvas></canvas>' +
        '<div data-unsaved></div><div data-custom></div><div data-delay></div><div data-length></div>' +
        '<div class="sm-loop"></div><div class="sm-ruler"></div>' +
        ['expand','zoom','loop','voice','preset','reset'].map(a => '<button data-action="'+a+'"></button>').join('') +
        '<button data-cue="custom"></button><button data-cue="end"></button>';
    window.ResizeObserver = class { observe() {} };
    window.document.body.append(mix);
    return mix;
}

test('The opening holds, fades over voice, then stays quiet on a trimmed clip', () => {
    const mix = mixer();
    assert.equal(mix.$('[data-unsaved]').hidden,true);
    mix.$('[data-action="preset"]').click();
    assert.equal(mix.$('[data-unsaved]').hidden,false);
    assert.equal(mix.wait,3);
    assert.equal(mix.level(2),1);
    assert.equal(mix.level(8),.6);
    assert.ok(Math.abs(mix.level(22)-.2)<1e-8);
    mix.set('hold',4);
    assert.equal(mix.wait,4);
    mix.$('[data-cue="custom"]').click();
    mix.set('hold',2);
    assert.equal(mix.wait,4);
    mix.$('[data-cue="end"]').click();
    assert.equal(mix.wait,60);
    assert.equal(mix.field('blocking').checked,true);
    mix.$('[data-action="reset"]').click();
    assert.equal(mix.wait,0);
    assert.equal(mix.$('[data-unsaved]').hidden,true);
});

test('The start knob controls a flat clip until the end knob creates a ramp', () => {
    const mix = mixer(5);
    mix.setLevel('volume',55);
    assert.equal(mix.level(4),.55);
    mix.setLevel('end_volume',25);
    assert.equal(mix.value('fade'),5);
    assert.equal(mix.level(2.5),.4);
    mix.$('[data-action="preset"]').click();
    assert.equal(mix.value('hold')+mix.value('fade'),5);
    mix.set('fade',0);
    assert.equal(mix.level(1),1);
    assert.ok(Math.abs(mix.level(1.25)-.2)<1e-8);
});

test('Looping and auditioning narration leave the saved mix unchanged', () => {
    const mix = mixer();
    mix.$('[data-action="loop"]').click();
    mix.$('[data-action="voice"]').click();
    mix.$('[data-in]').value = '4';
    mix.$('[data-out]').value = '11';
    assert.equal(mix.from,4);
    assert.equal(mix.until,11);
    assert.equal(mix.mixSnapshot(),mix.savedMix);
});

test('timeline generation uses the edited request and selects the result only on success', async () => {
    const {window} = new JSDOM(`<div data-timeline-type="sound">
        <details class="sound-request"><textarea name="requested_description"></textarea></details>
        <form><button type="button" data-generate-sound="/generate" data-audio-url="/audio/__filename__"></button>
        <span data-generation-status></span><div data-generated-preview hidden></div>
        <wa-select name="sound_file"></wa-select><input name="freesound_url" value="old">
        <button type="submit"></button></form></div>`, {runScripts:'outside-only'});
    const timeline = fs.readFileSync('src/artifact_editor/static/js/chapter-timeline.js', 'utf8');
    window.eval(timeline);
    const find = selector => window.document.querySelector(selector);
    const generate = find('[data-generate-sound]');
    const select = find('wa-select');
    select.value = 'original.wav';
    generate.click();
    assert.ok(find('details').open);
    find('textarea').value = '  Wind in trees  ';
    window.fetch = async () => ({ok:false, json:async () => ({error:'Busy'})});
    generate.click();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(find('[data-generation-status]').textContent, 'Busy');
    assert.equal(select.value, 'original.wav');
    assert.equal(find('input').value, 'old');
    window.fetch = async (url, options) => {
        assert.equal(url, '/generate');
        assert.deepEqual(JSON.parse(options.body), {prompt:'Wind in trees', duration:6});
        return {ok:true, json:async () => ({filename:'new.wav'})};
    };
    generate.click();
    assert.ok(find('[type=submit]').disabled);
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(select.value, 'new.wav');
    assert.equal(find('audio').getAttribute('src'), '/audio/new.wav');
    assert.equal(find('input').value, '');
    assert.ok(!generate.disabled && !find('[type=submit]').disabled);
    window.close();
});
