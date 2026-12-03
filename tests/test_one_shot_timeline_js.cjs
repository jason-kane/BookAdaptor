const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function setup() {
    const handlers = {}, timers = [], requests = [], swaps = [], preserved = [];
    let now = 0;
    const open = {id:'timeline-image-1'};
    const incoming = {outerHTML:'<div id="chapter-phrase-list">new panels</div>',
        querySelector: () => ({setAttribute: (key,value) => preserved.push([key,value])})};
    const list = {isConnected:true, contains: node => !!node?.editing,
        querySelectorAll: selector => selector.startsWith('details') ? [open] : []};
    const viewport = {scrollTop:325, getBoundingClientRect:()=>({top:20})};
    const panel = {getAttribute:()=>'/chapter/timeline',
        querySelector: selector => selector === '#chapter-phrase-list' ? list : viewport};
    const button = {getAttribute:()=>JSON.stringify({job_id:'current'})};
    const status = {dataset:{videoAction:'textoviva_one_shot',videoState:'running'}};
    const document = {hidden:false, activeElement:null,
        addEventListener:(name,fn)=>handlers[name]=fn,
        querySelector:selector=>selector.includes('data-workflow-action') ? button : panel,
        getElementById:id=>id === 'video-progress-current' ? status : null};
    vm.runInNewContext(fs.readFileSync('src/artifact_editor/static/js/one-shot-timeline.js','utf8'), {
        document, window:{htmx:{swap:(...args)=>swaps.push(args)}},
        setTimeout:(fn,delay)=>{timers.push({fn,delay});return timers.length;},
        Date:{now:()=>now}, CSS:{escape:x=>x}, console,
        DOMParser:class {parseFromString(){return {querySelector:()=>incoming};}},
        fetch:async url=>{requests.push(url);return {ok:true,text:async()=>''};},
    });
    return {handlers,timers,requests,swaps,preserved,document,status,viewport,
        tick:async()=>{const task=timers.shift();assert.ok(task);now+=task.delay;await task.fn();}};
}

test('running One Shot fills panels periodically before completion and preserves the viewport and open editor', async()=>{
    const s=setup();
    s.handlers['htmx:wsAfterMessage']();
    await s.tick();
    assert.equal(s.requests.length,1);
    assert.equal(s.swaps.length,1);
    assert.equal(s.swaps[0][1],'<div id="chapter-phrase-list">new panels</div>');
    assert.deepEqual(s.preserved,[['hx-preserve','true']]);
    assert.equal(s.viewport.scrollTop,325);
    assert.equal(s.timers[0].delay,5000);
    for(let i=0;i<20;i++)s.handlers['htmx:wsAfterMessage']();
    assert.equal(s.timers.length,1,'progress bursts must coalesce');
    await s.tick();
    assert.equal(s.requests.length,2);
});

test('other job actions do not start timeline polling',()=>{
    const s=setup();s.status.dataset.videoAction='chapter_director';
    s.handlers['htmx:wsAfterMessage']();
    assert.equal(s.timers.length,0);
});

test('terminal One Shot refreshes once then stops, even when it failed',async()=>{
    const s=setup();s.status.dataset.videoState='failed';
    s.handlers['htmx:wsAfterMessage']();await s.tick();
    assert.equal(s.swaps.length,1);
    assert.equal(s.timers.length,0);
});

test('refresh waits while the reader edits, then catches up',async()=>{
    const s=setup();s.document.activeElement={editing:true,matches:()=>true};
    s.handlers['htmx:wsAfterMessage']();await s.tick();
    assert.equal(s.requests.length,0);
    s.document.activeElement=null;await s.tick();
    assert.equal(s.swaps.length,1);
});

test('background chapter keeps filling its timeline while One Shot runs',async()=>{
    const s=setup();s.document.hidden=true;
    s.handlers.DOMContentLoaded();await s.tick();
    assert.equal(s.swaps.length,1);
    assert.equal(s.timers.length,1);
});
