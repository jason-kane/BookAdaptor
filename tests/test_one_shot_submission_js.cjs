const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function page(action = 'textoviva_one_shot') {
    const phrases = ['chapter_split_phrases', 'chapter_import'].includes(action);
    const handlers = {}, timers = [], stored = new Map();
    const command = {action, job_id: 'one-shot-job', author: 'Aesop', title: 'Fables', chapter_number: 34, language: 'english'};
    const status = {id: 'video-progress-one-shot-job', dataset: {}, textContent: ''};
    const group = {dataset: {chapterImport: command.job_id}, querySelector: selector => selector === 'wa-button' ? button : status};
    const button = {
        id: phrases ? (action === 'chapter_split_phrases' ? 'split_phrases_btn' : 'import_btn') : '', dataset: {workflowAction: action}, disabled: false,
        getAttribute: name => name === 'hx-vals' ? JSON.stringify(command) : null,
        hasAttribute: name => name === 'data-workflow-action',
        closest: selector => (phrases ? selector.includes('[data-chapter-import]') : selector.includes('#textoviva-one-shot')) || (action === 'chapter_director' && selector.includes('[data-chapter-assets]')) ? group : null,
        after: element => {assert.equal(element, status); status.attached = true;},
    };
    const document = {
        currentScript: {dataset: {}},
        getElementById: id => id === 'chapter-job-progress' ? {append: element => {assert.equal(element,status);status.visibleOutsideDrawer=true;}} : id === 'textoviva-one-shot' && !phrases ? group : id === status.id ? status : null,
        querySelector: selector => selector.includes('[data-workflow-action="textoviva_one_shot"]') ? button : null,
        querySelectorAll: () => [],
        addEventListener: (name, fn) => {(handlers[name] ||= []).push(fn);},
    };
    const context = {
        document, console, sessionStorage: {
            getItem: key => stored.get(key) || null, setItem: (key, value) => stored.set(key, value),
            removeItem: key => stored.delete(key),
        },
        window: {
            setTimeout: fn => {timers.push(fn); return timers.length;}, clearTimeout: () => {},
            addEventListener: () => {}, getChapterSectionsPayload: () => [{section_type: 'chapter_text', delta: []}],
        },
    };
    vm.runInNewContext(fs.readFileSync('src/artifact_editor/static/js/chapter-import.js', 'utf8'), context);
    return {button, status, timers, command, stored,
        emit: (name, event) => {for (const fn of handlers[name] || []) fn(event);},
        click: () => {for (const fn of handlers.click || []) fn({target: {closest: () => button}});},
    };
}

const first = page();
first.click();
assert.equal(first.status.textContent, 'Starting One Shot…');
assert.equal(first.status.dataset.videoState, 'connecting');
assert.equal(first.status.dataset.videoJob, first.command.job_id);
assert.equal(first.status.attached, true);
first.timers.shift()();
assert.match(first.status.textContent, /not been acknowledged/);
const send = {detail: {elt: first.button, parameters: {action: 'wrong-action', job_id: 'wrong-job'}}};
first.emit('htmx:wsConfigSend', send);
const payload = JSON.parse(send.detail.messageBody);
assert.equal(payload.action, 'textoviva_one_shot');
assert.equal(payload.job_id, first.command.job_id);
assert.equal(payload.chapter_number, 34);
assert.equal(JSON.parse(payload.sections)[0].section_type, 'chapter_text');
first.emit('htmx:wsAfterSend', {detail: {elt: first.button}});
assert.equal(first.button.disabled, true);
assert.equal(first.status.textContent, 'Submitting One Shot…');
first.timers.shift()();
assert.match(first.status.textContent, /confirmation is delayed/);

const acknowledged = page();
acknowledged.click();
acknowledged.emit('htmx:wsAfterSend', {detail: {elt: acknowledged.button}});
acknowledged.status.dataset.videoState = 'queued';
acknowledged.status.textContent = 'Queued for One Shot';
for (const timer of acknowledged.timers) timer();
assert.equal(acknowledged.status.textContent, 'Queued for One Shot', 'Delayed timers must not overwrite an acknowledgment');
console.log('One Shot click, submission, payload, and delayed acknowledgment feedback passed');

const director = page('chapter_director');
director.click();
assert.equal(director.status.textContent, 'Starting visual plan preparation and director review…');
assert.equal(director.status.dataset.videoAction, 'chapter_director');
assert.equal(director.status.visibleOutsideDrawer, true);
director.timers.shift()();
assert.match(director.status.textContent, /not been acknowledged/);
const directorSend = {detail:{elt:director.button,parameters:{action:'wrong-action',job_id:'wrong-id'}}};
director.emit('htmx:wsConfigSend',directorSend);
assert.equal(JSON.parse(directorSend.detail.messageBody).action,'chapter_director');
assert.equal(JSON.parse(directorSend.detail.messageBody).job_id,director.command.job_id);
director.emit('htmx:wsAfterSend',{detail:{elt:director.button}});
assert.equal(director.button.disabled,true);
assert.equal(director.status.dataset.videoState,'submitting');
assert.match(director.status.textContent,/Submitting visual plan/);
director.timers.shift()();
assert.match(director.status.textContent,/confirmation is delayed/);
const directorAcknowledged = page('chapter_director');
directorAcknowledged.click();
directorAcknowledged.emit('htmx:wsAfterSend',{detail:{elt:directorAcknowledged.button}});
directorAcknowledged.status.dataset.videoState='running';
directorAcknowledged.status.textContent='Director reviewing full sequence · pass 1';
for(const timer of directorAcknowledged.timers)timer();
assert.equal(directorAcknowledged.status.textContent,'Director reviewing full sequence · pass 1');
console.log('Director click, visible progress, payload, and delayed acknowledgment feedback passed');

for (const action of ['chapter_split_phrases', 'chapter_import']) {
    const stage = page(action);
    stage.click();
    assert.equal(stage.status.dataset.videoState, 'connecting');
    const send = {detail: {elt: stage.button, parameters: {action: 'wrong-action'}}};
    stage.emit('htmx:wsConfigSend', send);
    const task = JSON.parse(send.detail.messageBody);
    assert.equal(task.action, action);
    assert.equal(task.job_id, stage.command.job_id);
    assert.equal(Object.hasOwn(task, 'sections'), action === 'chapter_split_phrases');
    stage.emit('htmx:wsAfterSend', {detail: {elt: stage.button}});
    assert.equal(stage.button.disabled, true);
    assert.equal(stage.status.textContent, action === 'chapter_split_phrases'
        ? 'Submitting phrase splitting…' : 'Submitting phrase import…');
}
console.log('Phrase stages preserve their command and only splitting submits editor text');
