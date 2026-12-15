const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');

test('loop timer updates each second, survives replacement, and freezes when finished', () => {
    const start = '2026-12-04T23:00:00Z';
    let now = Date.parse(start) + 3661000;
    let timers = [{ dataset: { startedAt: start, finishedAt: '' } }];
    let tick, swapped;
    class Clock extends Date { static now() { return now; } }
    vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../src/artifact_editor/static/js/director-loop.js'), 'utf8'), {
        Date: Clock, Number, Math, String,
        document: { querySelectorAll: selector => selector === '[data-director-loop-timer]' ? timers : [], addEventListener: (event, callback) => { swapped = callback; } },
        setInterval: (callback, delay) => { assert.equal(delay, 1000); tick = callback; },
    });
    assert.equal(timers[0].textContent, '01:01:01');
    now += 1000; tick();
    assert.equal(timers[0].textContent, '01:01:02');
    timers = [{ dataset: { startedAt: start, finishedAt: '2026-12-04T23:02:03Z' } }];
    swapped();
    assert.equal(timers[0].textContent, '00:02:03');
    now += 9000; tick();
    assert.equal(timers[0].textContent, '00:02:03');
    timers = [{ dataset: { startedAt: '', finishedAt: '' } }];
    tick(); assert.equal(timers[0].textContent, '00:00:00');
});

test('step ETA counts down without claiming completion and round durations use seconds', () => {
    let now = 50000;
    const bar = { removeAttribute(name) { delete this.value; } };
    const text = {};
    const eta = { dataset: { startedAt: '30', estimatedSeconds: '60', overrun: 'false' },
        querySelector: selector => selector === '[data-step-eta-bar]' ? bar : text };
    const past = { dataset: { durationSeconds: '70.2' } };
    const current = { dataset: { roundStartedAt: '45' } };
    let tick;
    class Clock extends Date { static now() { return now; } }
    const nodes = { '[data-director-step-eta]': [eta], '[data-duration-seconds]': [past], '[data-round-started-at]': [current] };
    vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../src/artifact_editor/static/js/director-loop.js'), 'utf8'), {
        Date: Clock, Number, Math, String,
        document: { querySelectorAll: selector => nodes[selector] || [], addEventListener() {} },
        setInterval: callback => { tick = callback; },
    });
    assert.match(text.textContent, /00:00:40 remaining/);
    assert.equal(past.textContent, '00:01:10');
    assert.equal(current.textContent, '00:00:05');
    now = 100000; tick();
    assert.equal(bar.value, 95);
    assert.match(text.textContent, /Taking longer than estimated/);
    eta.dataset.estimatedSeconds = ''; tick();
    assert.equal(bar.value, undefined);
    assert.match(text.textContent, /Learning ETA/);
});
