const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('src/artifact_editor/static/js/animation-notifications.js', 'utf8');

function setup(storage = new Map()) {
    const handlers = {};
    const spoken = [];
    const indexedDB = {open() {
        const request = {result: {transaction() {
            const transaction = {objectStore: () => ({
                get(key) {
                    const read = {};
                    queueMicrotask(() => {
                        read.result = structuredClone(storage.get(key));
                        read.onsuccess();
                        transaction.oncomplete();
                    });
                    return read;
                },
                put(value, key) { storage.set(key, structuredClone(value)); },
            })};
            return transaction;
        }}};
        queueMicrotask(() => request.onsuccess());
        return request;
    }};
    const window = {indexedDB, Audio: function(url) {
        assert.equal(url, '/static/audio/animation-complete.wav');
        this.play = () => { spoken.push('Animation complete'); return Promise.resolve(); };
    }, speechSynthesis: {speak: speech => spoken.push(speech.text)},
        SpeechSynthesisUtterance: function(text) { this.text = text; }};
    vm.runInNewContext(source, {window, Date,
        document: {addEventListener: (name, handler) => { handlers[name] = handler; }}});
    return {spoken, plan: detail => handlers['cpu:queue-plan']({detail}),
        gpuPlan: detail => handlers['task:queue-plan']({detail}),
        progress: detail => handlers['task:progress']({detail})};
}
const announcementsSettled = () => new Promise(resolve => setImmediate(resolve));
const task = (state, fields = {}) => ({job_id: 'one', action: 'textoviva_regenerate_animation', state, ...fields});

test('speaks once for a new animation completion, not historical jobs', async () => {
    const s = setup();
    s.plan({completed: [task('complete', {job_id: 'old'})], running: [task('running')]});
    assert.deepEqual(s.spoken, []);
    const done = {completed: [task('complete')]};
    s.plan(done); s.plan(done);
    await announcementsSettled();
    assert.deepEqual(s.spoken, ['Animation complete']);
});

test('announces each newly completed bulk image without repeating at job completion', async () => {
    const s = setup();
    const bulk = (state, indices) => task(state, {action: 'chapter_missing_animations',
        completed_image_indices: JSON.stringify(indices)});
    s.plan({running: [bulk('running', [1])]});
    s.plan({running: [bulk('running', [1, 2])]});
    s.plan({running: [bulk('running', [1, 2])]});
    s.plan({completed: [bulk('complete', [1, 2, 3])]});
    await announcementsSettled();
    assert.deepEqual(s.spoken, ['Animation complete', 'Animation complete']);
});

test('does not announce image generation or duplicate across tabs', async () => {
    const storage = new Map();
    const a = setup(storage), b = setup(storage);
    for (const s of [a, b]) s.plan({running: [task('running'), task('running', {job_id: 'still', action: 'timeline_image'})]});
    for (const s of [a, b]) s.plan({completed: [task('complete'), task('complete', {job_id: 'still', action: 'timeline_image'})]});
    await announcementsSettled();
    assert.deepEqual(a.spoken, ['Animation complete']);
    assert.deepEqual(b.spoken, []);
});

test('announces chapter encoding even below five minutes and suppresses parent duplicate', async () => {
    const s = setup();
    s.plan({running: [task('running', {action: 'encode_video', parent_job_id: 'render'})],
        renders: [task('running', {job_id: 'render', action: 'textoviva_rerender'})]});
    s.plan({completed: [task('complete', {action: 'encode_video', parent_job_id: 'render', duration_seconds: 10})]});
    s.plan({renders: [task('complete', {job_id: 'render', action: 'textoviva_rerender', duration_seconds: 600})]});
    await announcementsSettled();
    assert.deepEqual(s.spoken, ['Chapter video assembled']);
});

test('announces tasks over five minutes using CPU duration or GPU start and finish times', async () => {
    const s = setup();
    s.plan({running: [task('running', {action: 'typeset_latex', label: 'Typesetting'})]});
    s.plan({completed: [task('complete', {action: 'typeset_latex', label: 'Typesetting', duration_seconds: 301})]});
    s.gpuPlan({running: task('running', {job_id: 'gpu', action: 'timeline_image', queue_started_at: 100})});
    s.gpuPlan({completed: [task('complete', {job_id: 'gpu', action: 'timeline_image', queue_started_at: 100, completed_at: 500})]});
    await announcementsSettled();
    assert.deepEqual(s.spoken, ['Typesetting complete', 'timeline image complete']);
});

test('exactly five minutes, cancellation and historical completions stay silent', async () => {
    const s = setup();
    s.plan({completed: [task('complete', {action: 'encode_video'})]});
    for (const [id, state] of [['short', 'complete'], ['cancel', 'cancelled']]) {
        s.progress(task('running', {job_id: id, action: 'timeline_image'}));
        s.progress(task(state, {job_id: id, action: 'timeline_image', duration_seconds: state === 'complete' ? 300 : 900}));
    }
    await announcementsSettled();
    assert.deepEqual(s.spoken, []);
});

test('catches a quick encode between snapshots and announces it only once across tabs', async () => {
    const storage = new Map(), a = setup(storage), b = setup(storage);
    for (const s of [a, b]) {
        s.plan({});
        s.plan({completed: [task('complete', {action: 'encode_video'})]});
        s.plan({completed: [task('complete', {action: 'encode_video'})]});
    }
    await announcementsSettled();
    assert.deepEqual(a.spoken, ['Chapter video assembled']);
    assert.deepEqual(b.spoken, []);
});

test('live completion events announce long source-alignment jobs even without a running snapshot', async () => {
    const s = setup();
    const complete = task('complete', {action: 'source_audio_align', label: 'Word timing generation', duration_seconds: 900});
    s.progress(complete); s.progress(complete);
    await announcementsSettled();
    assert.deepEqual(s.spoken, ['Word timing generation complete']);
});

test('speaks new failures once across live events, snapshots and tabs without reading debug data', async () => {
    const storage = new Map();
    const a = setup(storage), b = setup(storage);
    const failed = task('failed', {message: 'Six Shooter failed: Character validation failed after 3 attempts. Required subjects: {"Bird":1}', debug_details:'Traceback'});
    for (const s of [a, b]) {
        s.plan({failed:[task('failed', {job_id:'old'})], renders:[task('running', {label:'Six Shooter · Fables · Chapter 38'})]});
        s.progress(failed);
        s.plan({failed:[failed]});
        s.gpuPlan({failed:[failed]});
    }
    await announcementsSettled();
    assert.deepEqual(a.spoken, ['Six Shooter · Fables · Chapter 38 failed. Character validation failed after 3 attempts.']);
    assert.deepEqual(b.spoken, []);
});

test('short CPU and GPU failures speak even between snapshots, history stays silent', async () => {
    const s = setup();
    s.gpuPlan({failed:[task('failed', {job_id:'past'})]});
    s.plan({});
    s.plan({failed:[task('failed', {label:'Typesetting', message:'Missing font\nTraceback'})]});
    s.gpuPlan({failed:[task('failed', {job_id:'gpu', job_type:'Image generation', duration_seconds:2})]});
    s.progress(task('failed', {job_id:'quick', action:'source_audio_align', error:'No audio'}));
    await announcementsSettled();
    assert.deepEqual(s.spoken, ['Typesetting failed. Missing font', 'Image generation failed', 'source audio align failed. No audio']);
});

test('a dispatched GPU workflow delegates completion to its chapter job', async () => {
    const s = setup();
    const chapter = task('running', {job_id: 'chapter', action: 'chapter_missing_animations'});
    s.progress(chapter);
    s.progress(task('complete', {job_id: 'gpu-child', action: 'gpu_workflow',
        parent_job_id: 'chapter', duration_seconds: 350}));
    s.progress({...chapter, completed_image_indices: '[30]'});
    s.progress({...chapter, state: 'complete', completed_image_indices: '[30]'});
    s.progress(task('complete', {job_id: 'standalone', action: 'gpu_workflow',
        duration_seconds: 350}));
    await announcementsSettled();
    assert.deepEqual(s.spoken, ['Animation complete', 'gpu workflow complete']);
});
