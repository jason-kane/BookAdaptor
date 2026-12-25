const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
let now = 100000;
const context = {window: {setInterval() {}}, document: {readyState: 'loading', addEventListener() {}},
    Date: {now: () => now}};
vm.runInNewContext(fs.readFileSync('src/artifact_editor/static/js/task-timing.js', 'utf8'), context);
const timing = context.window.TaskTiming;
const job = {job_id: 'a', state: 'running', percent: 99, timing: {as_of: 100,
    count: 3, min_seconds: 10, avg_seconds: 20, max_seconds: 30,
    samples_seconds: [10, 20, 30], elapsed_seconds: 5, unit: 'task'}};
assert.equal(timing.describe(job).label, '~15s left');
assert.equal(timing.describe({...job, percent: 1}).label, '~15s left');
assert.equal(timing.describe(job, 20).label, '~5s left', 'Use surviving longer observations');
assert.equal(timing.describe(job, 26).label, 'Longer than observed · 31s elapsed');
assert.notEqual(timing.describe(job, 26).value, 100, 'Never claim completion before an outcome');
assert.match(timing.describe(job).title, /Min 10s · Avg 20s · Max 30s · 3 runs/);
assert.equal(timing.describe({state: 'running', timing: {elapsed_seconds: 5}}).label, 'Learning duration · 5s elapsed');
assert.equal(timing.describe({state: 'queued', timing: {eta_seconds: 45}}, 5).label, 'Queued · ~40s to finish');
assert.equal(timing.describe({...job, state: 'complete', duration_seconds: 12}).label, 'Done · 12s');
assert.equal(timing.describe({...job, state: 'cancelled', duration_seconds: 8}, 99).label, 'Cancelled · 8s');
assert.equal(timing.describe({...job, state: 'cancelled', duration_seconds: 8}).value, null);
assert.equal(timing.duration(0.003), '3ms');
assert.equal(timing.cleanMessage('Rendering (99%) — frames'), 'Rendering frames');
timing.remember({...job, parent_job_id: 'render'});
assert.equal(timing.describe({job_id: 'render', state: 'running'}).label, 'GPU · ~15s left');
now += 5000;
timing.enrich({job_id: 'a', state: 'running', percent: 100});
assert.equal(timing.describe({job_id: 'render', state: 'running'}).label, 'GPU · ~10s left', 'Progress messages must not restart the timing clock');
console.log('Historical ETA, queue wait, overrun, uncertainty, and clock behavior passed');

const transfer = {...job, action: 'move_book', bytes_done: '2500000000', bytes_total: '10000000000'};
assert.equal(timing.describe(transfer).value, 25);
assert.equal(timing.describe(transfer, 86400).value, 25, 'Elapsed time cannot advance a byte-based bar');
assert.match(timing.describe(transfer).label, /2.50 GB \/ 10.00 GB · 25%/);
assert.equal(timing.describe({...transfer, bytes_done: '7000000000'}).value, 70);
assert.equal(timing.describe({...transfer, bytes_total: 0}).value, null);
assert.equal(timing.describe({...transfer, state: 'complete'}).value, 100);
assert.equal(timing.describe(transfer).stats, '');
console.log('Storage transfer progress uses bytes independently of elapsed time');

const imageBatch = {...job, action: 'chapter_missing_images', percent: 3,
    message: 'Generated 17 of 62 images · Image 66 complete'};
assert.equal(timing.describe(imageBatch, 9000).value, 17 / 62 * 100);
assert.equal(timing.describe(imageBatch).label, '[17/62] Images complete');
assert.equal(timing.describe({...imageBatch, action: 'textoviva_one_shot', percent: 69}).value, 69);
for (const message of ['[17/62] Generating images · Image 66 complete',
    '[9/12] Generating missing images — [17/62] Generating images · Image 66 complete']) {
    assert.equal(timing.describe({...imageBatch, message}).label, '[17/62] Images complete');
}
console.log('Image progress counts completions and preserves overall One Shot progress');

for (const message of ['Rendering frames (225/900)', '[225/900] Rendering frames', '[8/9] [225/900] Rendering frames']) {
    assert.equal(timing.describe({...job, state: 'running', message}).value, 25, message);
}
for (const message of ['Generating audio: phrase 10 of 40', '[10/40] Generating audio', '[10/40] Generated audio']) {
    assert.equal(timing.describe({...job, state: 'running', percent: null, message}).value, 25, message);
}
console.log('Progress bars read both the [step/max] and older wording');

const training = {...job, action: 'lora_training', percent: 0, current_step: 83, total_steps: 1200,
    message: '[83/1,200] Training LoRA · estimated remaining 4:06:48'};
assert.equal(timing.describe(training, 9000).value, 83 / 1200 * 100);
assert.equal(timing.describe(training).label, training.message);
assert.equal(timing.describe(training, 0, true).compactLabel, '83/1,200 steps');
assert.equal(timing.describe({...training, current_step: 1200, message: '[1,200/1,200] Finishing training'}).value, 99);
assert.equal(timing.describe({...training, message: 'Starting AI Toolkit'}).value, null);
assert.equal(timing.describe({...training, state: 'complete'}).value, 100);
console.log('LoRA training progress follows actual steps');
