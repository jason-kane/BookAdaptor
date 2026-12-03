const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function setup() {
    const handlers = new Map();
    const requests = [];
    const panel = {
        dataset: {imageEditorUrl: '/timeline/image/2?tab=animation', imageEditorTarget: '#timeline-image-editor-2'},
        closest() { return null; },
    };
    const status = {
        dataset: {videoJob: 'animation-job', videoState: 'running'},
        closest(selector) {
            return selector === '[data-image-editor-url]' ? panel : null;
        },
    };
    const players = {};
    const videos = [{id: 'timeline-animation-player-2', closest: () => null}];
    let disposed = 0;
    function videojs(video) {
        const element = {classList: {contains: name => name === 'chapter-animation-video'},
            contains: candidate => candidate === video};
        const player = {el: () => element, isDisposed: () => false,
            dispose() { disposed++; delete players[video.id]; }};
        players[video.id] = player;
        return player;
    }
    videojs.getPlayers = () => players;
    videojs.getPlayer = id => players[id];
    const document = {
        addEventListener(name, handler) {
            if (!handlers.has(name)) handlers.set(name, []);
            handlers.get(name).push(handler);
        },
        querySelectorAll(selector) {
            if (selector === 'video.chapter-animation-video') return videos;
            if (selector === '[data-image-editor-url] [data-video-job]') return [status];
            return [];
        },
        getElementById() { return null; },
    };
    const htmx = {ajax(method, url, options) {
        requests.push({method, url, ...options});
        return Promise.resolve();
    }};
    vm.runInNewContext(fs.readFileSync('src/artifact_editor/static/js/chapter-timeline.js', 'utf8'), {
        document, window: {videojs}, videojs, htmx, console,
    });
    const dispatch = (name, event = {}) => handlers.get(name)?.forEach(handler => handler({type: name, detail: {}, ...event}));
    return {status, requests, players, videos, dispatch, disposed: () => disposed};
}

test('animation completion refreshes its editor once with the animation tab selected', () => {
    const s = setup();
    s.dispatch('htmx:wsAfterMessage');
    assert.equal(s.requests.length, 0);
    s.status.dataset.videoState = 'complete';
    s.dispatch('htmx:wsAfterMessage');
    s.dispatch('htmx:wsAfterMessage');
    assert.equal(s.requests.length, 1);
    assert.equal(s.requests[0].url, '/timeline/image/2?tab=animation');
    assert.equal(s.requests[0].target, '#timeline-image-editor-2');
    assert.equal(s.requests[0].swap, 'innerHTML');
    s.status.dataset.videoState = 'running';
    s.dispatch('htmx:wsAfterMessage');
    s.status.dataset.videoState = 'complete';
    s.dispatch('htmx:wsAfterMessage');
    assert.equal(s.requests.length, 2);
});

test('editor swap disposes the old video player and initializes the replacement', () => {
    const s = setup();
    s.dispatch('htmx:afterSettle');
    const previous = s.players[s.videos[0].id];
    assert.ok(previous);
    s.dispatch('htmx:beforeCleanupElement', {detail: {elt: {contains: () => true}}});
    assert.equal(s.disposed(), 1);
    s.dispatch('htmx:afterSettle');
    assert.ok(s.players[s.videos[0].id]);
    assert.notEqual(s.players[s.videos[0].id], previous);
});

test('failed animation does not reload its player', () => {
    const s = setup();
    s.status.dataset.videoState = 'failed';
    s.dispatch('htmx:wsAfterMessage');
    assert.equal(s.requests.length, 0);
});

test('replacing a preview outside HTMX releases the old player id before initializing the new video', () => {
    const s = setup();
    s.dispatch('htmx:afterSettle');
    const previous = s.players[s.videos[0].id];
    s.videos[0] = {id: 'timeline-animation-player-2', closest: () => null};
    s.dispatch('htmx:afterSettle');
    assert.equal(s.disposed(), 1);
    assert.notEqual(s.players[s.videos[0].id], previous);
    const replacement = s.players[s.videos[0].id];
    s.dispatch('htmx:afterSettle');
    assert.equal(s.disposed(), 1);
    assert.equal(s.players[s.videos[0].id], replacement);
});
