const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('src/artifact_editor/static/js/character-lora.js', 'utf8');
const image = n => ({filename: `${n}.png`, url: `/${n}.png`, delete_url: `/images/${n}.png`});
const snapshot = (state, count = 5, size = 5, configured = true) => ({state, size, configured, images: Array.from({length:count}, (_, n) => image(n))});

function setup(replies, configured = true) {
    const listeners = {}, timers = [], requests = [], cards = [], slots = [], attrs = new Set();
    const radios = Array.from({length:10}, (_, n) => ({value: String((n + 1) * 5), checked: n === 0}));
    const button = {toggleAttribute(name, value) {value ? attrs.add(name) : attrs.delete(name);}};
    const status = {}, error = {};
    const form = {dataset: {size: '5', configured: String(configured)}, action: '[object HTMLInputElement]',
        getAttribute() {return '/lora';}, setAttribute() {}, querySelectorAll() {return radios;},
        addEventListener(name, fn) {listeners[name] = fn;}};
    const grid = {
        querySelectorAll(selector) {return selector === '[data-empty-slot]' ? [...slots]
            : selector === '[data-source-image]' ? [...cards] : cards.map(card => card.inputs[0]);},
        addEventListener(name, fn) {listeners.gridClick = fn;},
        append(node) {const list = node.inputs ? cards : slots; const prior = list.indexOf(node); if (prior >= 0) list.splice(prior, 1); list.push(node);},
    };
    const makeCard = () => {
        const preview = {}, trash = {dataset: {}, setAttribute() {}, removeAttribute() {}};
        const card = {dataset: {}, inputs:[{checked:false},{checked:false}], trash,
            querySelector(selector) {return selector === 'img' ? preview : trash;},
            querySelectorAll() {return this.inputs;}, remove() {cards.splice(cards.indexOf(card), 1);}};
        trash.closest = () => card;
        return card;
    };
    let socket;
    const template = {content: {firstElementChild: {cloneNode: makeCard}}};
    const includeAll = {addEventListener(name, fn) {listeners.includeAll = fn;}};
    vm.runInNewContext(source, {URL, URLSearchParams,
        document: {
            getElementById(id) {return {'training-views-form':form, 'training-views-submit':button,
                'review-images-grid':grid, 'review-image-template':template, 'training-views-status':status,
                'training-images-error':error, 'training-images-include-all':includeAll}[id];},
            createElement() {const slot = {style:{}, setAttribute(){}, remove(){const index=slots.indexOf(slot); if(index>=0) slots.splice(index,1);}}; return slot;},
        },
        window: {location:{href:'http://localhost/lora'}, addEventListener() {}, setTimeout(fn) {timers.push(fn);}},
        WebSocket: class {
            constructor() {socket=this; this.readyState=1; setImmediate(()=>this.push());}
            push() {requests.push({method:'WS'}); this.onmessage({data:JSON.stringify(replies.shift())});}
            send() {setImmediate(()=>this.push());}
            close() {}
        },
        async fetch(url, options = {}) {
            requests.push({url:String(url), method:options.method || 'GET', body: options.body});
            const reply = replies.shift();
            if (!reply) throw new Error('Missing mock reply');
            if (reply instanceof Error) throw reply;
            return {ok:!reply.error, json:async()=>reply};
        },
    });
    return {listeners, timers, requests, cards, slots, attrs, radios, error, status,
        async settle() {for(let n=0;n<5;n++) await new Promise(resolve=>setImmediate(resolve));},
        async poll() {socket.push(); await this.settle();}};
}

test('configured size renders exact slots and queues missing images once', async () => {
    const state = setup([snapshot('idle', 2), {state:'queued'}, snapshot('queued', 3)]);
    await state.settle();
    assert.equal(state.cards.length, 2);
    assert.equal(state.slots.length, 3);
    assert.equal(state.requests[1].method, 'POST');
    assert.equal(state.requests[1].url, '/lora');
    assert.equal(state.requests[1].body.get('action'), 'fill_missing');
    assert.ok(state.attrs.has('loading'));
    await state.poll();
    assert.equal(state.cards.length + state.slots.length, 5);
    assert.equal(state.requests.filter(r=>r.method==='POST').length, 1);
});

test('new images retain review selections and Include All checks only loaded images', async () => {
    const state = setup([snapshot('running', 2), snapshot('complete')]);
    await state.settle();
    const original = state.cards[0]; original.inputs[1].checked = true;
    await state.poll();
    assert.equal(state.cards[0], original);
    assert.ok(original.inputs[1].checked);
    state.listeners.includeAll();
    assert.ok(state.cards.every(card=>card.inputs[0].checked));
    assert.equal(state.slots.length, 0);
    assert.equal(state.attrs.has('loading'), false);
});

test('size selection saves immediately and redraws capacity without native submit', async () => {
    const state = setup([snapshot('idle', 2, 5, false), {state:'queued'}, snapshot('queued',2,10)] ,false);
    await state.settle();
    state.listeners.change({target:{name:'size', value:'10'}});
    await state.settle();
    assert.equal(state.requests[1].body.get('action'), 'set_size');
    assert.equal(state.requests[1].body.get('size'), '10');
    assert.equal(state.cards.length + state.slots.length, 10);
    assert.ok(state.radios.find(r=>r.value==='10').checked);
});

test('DELETE removes the image, leaves a replacement slot, and tracks queued replacement', async () => {
    const state = setup([snapshot('complete'), {deleted:'0.png', generation:{state:'queued'}},
        {...snapshot('queued',4), images:[1,2,3,4].map(image)}]);
    await state.settle();
    const control=state.cards[0].trash;
    await state.listeners.gridClick({target:{closest(){return control;}},preventDefault(){},stopPropagation(){}});
    assert.equal(state.requests[1].method,'DELETE');
    assert.equal(state.requests[1].url,'/images/0.png');
    assert.equal(state.cards.length,4);
    assert.equal(state.slots.length,1);
    assert.ok(state.attrs.has('loading'));
});

test('failure does not create an automatic retry loop', async () => {
    const state = setup([snapshot('failed',2), snapshot('failed',2)]);
    await state.settle(); await state.poll();
    assert.equal(state.requests.length,2);
    assert.ok(state.requests.every(r=>r.method==='WS'));
    assert.equal(state.attrs.has('loading'),false);
});

test('a saved smaller size hides excess cards without sending deletion requests', async () => {
    const state = setup([snapshot('complete'), snapshot('complete',5,5)]);
    await state.settle(); await state.poll();
    assert.equal(state.cards.length,5);
    assert.ok(state.requests.every(r=>r.method==='WS'));
});
