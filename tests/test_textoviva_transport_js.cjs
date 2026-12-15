const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function setup() {
    const buttons = Object.fromEntries(['play', 'mute', 'pip', 'fullscreen'].map(name => [name, {
        dataset: {videoAction: name}, attributes: {}, icon: {},
        setAttribute(k, v) {this.attributes[k] = v;}, querySelector() {return this.icon;},
    }]));
    const events = {};
    const transport = {querySelector: s => buttons[s.match(/="(.*)"/)[1]], addEventListener: (name, fn) => {events[name] = fn;}};
    const status = {};
    const surface = {append() {}, async requestFullscreen() {document.fullscreenElement = surface;}};
    const document = {pictureInPictureEnabled: true, fullscreenEnabled: true,
        createElement: () => surface, addEventListener() {}, removeEventListener() {},
        async exitFullscreen() {this.fullscreenElement = null;},
        async exitPictureInPicture() {this.pictureInPictureElement = null;}};
    const video = {addEventListener() {}, removeEventListener() {}, async requestPictureInPicture() {document.pictureInPictureElement = video;}};
    let paused = true, muted = false, volume = 1;
    const player = {on() {}, paused: () => paused, play: async () => {paused = false;}, pause: () => {paused = true;},
        muted(v) {if (v !== undefined) muted = v; return muted;}, volume(v) {if (v !== undefined) volume = v; return volume;}};
    const source = fs.readFileSync('src/artifact_editor/static/js/textoviva-player.js', 'utf8');
    vm.runInNewContext(source.slice(source.indexOf('            const surface ='), source.indexOf('            const controls =')), {
        document, video, player, playerElement: {before() {}}, stack: {querySelector: s => s === '[data-video-transport]' ? transport : status},
    });
    return {buttons, player, surface, document, video, status, click: name => events.click({target: {closest: () => buttons[name]}})};
}

test('transport toggles playback and restores sound even when volume was zero', async () => {
    const s = setup();
    await s.click('play');
    assert.equal(s.player.paused(), false);
    assert.equal(s.buttons.play.attributes['aria-label'], 'Pause');
    await s.click('play');
    assert.equal(s.player.paused(), true);
    await s.click('mute');
    assert.equal(s.player.muted(), true);
    assert.equal(s.buttons.mute.attributes['aria-label'], 'Unmute');
    s.player.muted(false); s.player.volume(0);
    await s.click('mute');
    assert.equal(s.player.muted(), false);
    assert.equal(s.player.volume(), 1);
});

test('fullscreen includes the custom controls and picture-in-picture uses the actual video', async () => {
    const s = setup();
    await s.click('fullscreen');
    assert.equal(s.document.fullscreenElement, s.surface);
    assert.equal(s.buttons.fullscreen.attributes['aria-label'], 'Exit fullscreen');
    await s.click('fullscreen');
    assert.equal(s.document.fullscreenElement, null);
    await s.click('pip');
    assert.equal(s.document.pictureInPictureElement, s.video);
    await s.click('pip');
    assert.equal(s.document.pictureInPictureElement, null);
    s.video.requestPictureInPicture = async () => {throw new Error('Not allowed');};
    await s.click('pip');
    assert.match(s.status.textContent, /unavailable in this browser/);
});

test('Six Shooter recovers from a missed progress swap once per chapter render', () => {
    const {JSDOM} = require('jsdom');
    const chapter = {author:'A', title:'Book', chapter_number:2, language:'en', aspect:'wide'};
    const {window} = new JSDOM(`<div data-frame-aspect="wide"
        data-chapter-identity='{"author":"A","title":"Book","chapter_number":2,"language":"en"}'></div>`,
        {runScripts:'outside-only'});
    const {document} = window;
    window.eval(fs.readFileSync('src/artifact_editor/static/js/textoviva-player.js', 'utf8'));
    let count = 0;
    document.addEventListener('textoviva:render-complete', () => count++);
    const snapshot = detail => document.dispatchEvent(new window.CustomEvent('cpu:queue-plan', {detail}));
    const encode = {action:'encode_video', state:'complete', parent_job_id:'six', chapter};
    snapshot({completed:[{...encode, parent_job_id:'old'}]});
    const parent = {...chapter, action:'textoviva_six_shooter', state:'running', job_id:'six'};
    snapshot({completed:[encode], renders:[{...parent, action:'textoviva_one_shot'}]});
    snapshot({renders:[parent], completed:[{...encode, chapter:{...chapter, chapter_number:3}},
        {...encode, chapter:{...chapter, aspect:'square'}}]});
    assert.equal(count, 0);
    snapshot({completed:[encode], renders:[parent]});
    assert.equal(count, 1);
    document.body.insertAdjacentHTML('beforeend', '<div data-video-action="textoviva_six_shooter" data-video-state="running" data-video-job="six"></div>');
    document.dispatchEvent(new window.Event('htmx:wsAfterMessage'));
    document.querySelector('[data-video-job]').dataset.videoState = 'complete';
    document.dispatchEvent(new window.Event('htmx:wsAfterMessage'));
    const render = {...parent, state:'complete'};
    snapshot({completed:[encode], renders:[render]});
    assert.equal(count, 1);
    snapshot({renders:[{...render, job_id:'next'}]});
    assert.equal(count, 2);
    window.close();
});
