const test = require('node:test');
const assert = require('node:assert/strict');
const load = () => import('../src/artifact_editor/static/js/chapter-sections.mjs');
const response = (revision) => ({ok: true, headers: new Headers({'ETag': revision})});

test('timeline flush with unchanged text never posts a new section layout', async () => {
    const {createSectionSaver} = await load();
    const payload = [{typesetting_method: 'plain', ops: [{insert: 'The story.\n'}]}];
    const saver = createSectionSaver({getPayload: () => payload, request: () => {throw Error('Unchanged Text must not be saved');}});
    saver.initialize(payload, 'version-1');
    assert.equal(await saver.save(), false);
    assert.equal(await saver.save(), false);
});

test('user changes save once with the loaded source revision', async () => {
    const {createSectionSaver} = await load();
    let payload = [{text: 'Original'}];
    const requests = [];
    const saver = createSectionSaver({getPayload: () => payload, request: async (body, revision) => {
        requests.push({body: JSON.parse(body), revision}); return response('version-2');
    }});
    saver.initialize(payload, 'version-1');
    payload = [{text: 'User edit'}];
    assert.equal(await saver.save(), true);
    assert.equal(await saver.save(), false);
    assert.deepEqual(requests, [{body: payload, revision: 'version-1'}]);
});

test('overlapping autosaves serialize and use the newest successful revision', async () => {
    const {createSectionSaver} = await load();
    let payload = ['original'], finish;
    const requests = [];
    const saver = createSectionSaver({getPayload: () => payload, request: async (body, revision) => {
        requests.push([JSON.parse(body), revision]);
        if (requests.length === 1) await new Promise(resolve => {finish = resolve;});
        return response(`version-${requests.length + 1}`);
    }});
    saver.initialize(payload, 'version-1');
    payload = ['first edit'];
    const first = saver.save();
    while (!finish) await new Promise(resolve => setImmediate(resolve));
    payload = ['latest edit'];
    const second = saver.save();
    assert.equal(requests.length, 1);
    finish();
    await Promise.all([first, second]);
    assert.deepEqual(requests, [[['first edit'], 'version-1'], [['latest edit'], 'version-2']]);
});

test('conflicts stay unsaved and block the dependent timeline action', async () => {
    const {createSectionSaver} = await load();
    let payload = ['original'];
    const saver = createSectionSaver({getPayload: () => payload, request: async () => ({
        ok: false, status: 409, text: async () => 'Text sections changed elsewhere. Reload the chapter.'
    })});
    saver.initialize(payload, 'version-1');
    payload = ['stale edit'];
    await assert.rejects(saver.save(), /changed elsewhere/);
    await assert.rejects(saver.save(), /changed elsewhere/);
});

test('an editor still loading cannot replace saved text with a blank section', async () => {
    const {createSectionSaver} = await load();
    const saver = createSectionSaver({getPayload: () => [], request: () => {throw Error('Must not post');}});
    await assert.rejects(saver.save(), /finish loading/);
});
