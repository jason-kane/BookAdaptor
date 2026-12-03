const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('src/artifact_editor/static/js/animation-notifications.js', 'utf8');

function setup(storage = new Map()) {
    const handlers = {};
    const spoken = [];
    const localStorage = {getItem: key => storage.get(key) || null,
        setItem: (key, value) => storage.set(key, value)};
    const window = {Audio: function(url) {
        assert.equal(url, '/static/audio/animation-complete.wav');
        this.play = () => { spoken.push('Animation complete'); return Promise.resolve(); };
    }, speechSynthesis: {speak: speech => spoken.push(speech.text)},
        SpeechSynthesisUtterance: function(text) { this.text = text; }};
    vm.runInNewContext(source, {window, localStorage, Date,
        document: {addEventListener: (name, handler) => { handlers[name] = handler; }}});
    return {spoken, plan: detail => handlers['cpu:queue-plan']({detail}),
        gpuPlan: detail => handlers['task:queue-plan']({detail}),
        progress: detail => handlers['task:progress']({detail})};
}
const task = (state, fields = {}) => ({job_id: 'one', action: 'textoviva_regenerate_animation', state, ...fields});

test('speaks once for a new animation completion, not historical or failed jobs', () => {
    const s = setup();
    s.plan({completed: [task('complete', {job_id: 'old'})], running: [task('running')]});
    assert.deepEqual(s.spoken, []);
    const done = {completed: [task('complete')]};
    s.plan(done); s.plan(done);
    s.plan({failed: [task('failed', {job_id: 'failed'})]});
    assert.deepEqual(s.spoken, ['Animation complete']);
});

test('announces each newly completed bulk image without repeating at job completion', () => {
    const s = setup();
    const bulk = (state, indices) => task(state, {action: 'chapter_missing_animations',
        completed_image_indices: JSON.stringify(indices)});
    s.plan({running: [bulk('running', [1])]});
    s.plan({running: [bulk('running', [1, 2])]});
    s.plan({running: [bulk('running', [1, 2])]});
    s.plan({completed: [bulk('complete', [1, 2, 3])]});
    assert.deepEqual(s.spoken, ['Animation complete', 'Animation complete']);
});

test('does not announce image generation or duplicate across tabs', () => {
    const storage = new Map();
    const a = setup(storage), b = setup(storage);
    for (const s of [a, b]) s.plan({running: [task('running'), task('running', {job_id: 'still', action: 'timeline_image'})]});
    for (const s of [a, b]) s.plan({completed: [task('complete'), task('complete', {job_id: 'still', action: 'timeline_image'})]});
    assert.deepEqual(a.spoken, ['Animation complete']);
    assert.deepEqual(b.spoken, []);
});

test('announces chapter encoding even below five minutes and suppresses parent duplicate', () => {
    const s = setup();
    s.plan({running: [task('running', {action: 'encode_video', parent_job_id: 'render'})],
        renders: [task('running', {job_id: 'render', action: 'textoviva_rerender'})]});
    s.plan({completed: [task('complete', {action: 'encode_video', parent_job_id: 'render', duration_seconds: 10})]});
    s.plan({renders: [task('complete', {job_id: 'render', action: 'textoviva_rerender', duration_seconds: 600})]});
    assert.deepEqual(s.spoken, ['Chapter video assembled']);
});

test('announces tasks over five minutes using CPU duration or GPU start and finish times', () => {
    const s = setup();
    s.plan({running: [task('running', {action: 'typeset_latex', label: 'Typesetting'})]});
    s.plan({completed: [task('complete', {action: 'typeset_latex', label: 'Typesetting', duration_seconds: 301})]});
    s.gpuPlan({running: task('running', {job_id: 'gpu', action: 'timeline_image', queue_started_at: 100})});
    s.gpuPlan({completed: [task('complete', {job_id: 'gpu', action: 'timeline_image', queue_started_at: 100, completed_at: 500})]});
    assert.deepEqual(s.spoken, ['Typesetting complete', 'timeline image complete']);
});

test('exactly five minutes, failures, cancellation and historical completions stay silent', () => {
    const s = setup();
    s.plan({completed: [task('complete', {action: 'encode_video'})]});
    for (const [id, state] of [['short', 'complete'], ['failed', 'failed'], ['cancel', 'cancelled']]) {
        s.progress(task('running', {job_id: id, action: 'timeline_image'}));
        s.progress(task(state, {job_id: id, action: 'timeline_image', duration_seconds: state === 'complete' ? 300 : 900}));
    }
    assert.deepEqual(s.spoken, []);
});

test('catches a quick encode between snapshots and announces it only once across tabs', () => {
    const storage = new Map(), a = setup(storage), b = setup(storage);
    for (const s of [a, b]) {
        s.plan({});
        s.plan({completed: [task('complete', {action: 'encode_video'})]});
        s.plan({completed: [task('complete', {action: 'encode_video'})]});
    }
    assert.deepEqual(a.spoken, ['Chapter video assembled']);
    assert.deepEqual(b.spoken, []);
});

test('live completion events announce long source-alignment jobs even without a running snapshot', () => {
    const s = setup();
    const complete = task('complete', {action: 'source_audio_align', label: 'Word timing generation', duration_seconds: 900});
    s.progress(complete); s.progress(complete);
    assert.deepEqual(s.spoken, ['Word timing generation complete']);
});
