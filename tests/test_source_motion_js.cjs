const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function element(extra = {}) {
    const events = {};
    return Object.assign({ events, dataset: {}, style: {}, attributes: {},
        addEventListener(name, handler) { events[name] = handler; },
        setAttribute(name, value) { this.attributes[name] = value; },
    }, extra);
}
function canvas() {
    const draws = [];
    const context = { drawImage(...args) { draws.push(args); }, fillRect() {}, strokeRect() {}, clearRect() {}, setLineDash() {}, fillText() {} };
    return element({ width: 800, height: 400, draws,
        getContext() { return context; },
        getBoundingClientRect() { return { left: 0, top: 0, width: 400, height: 200 }; },
        focus() {}, setPointerCapture() {},
    });
}
function picker() {
    const controls = {
        '[data-source-preview]': element({ complete: true, naturalWidth: 800, naturalHeight: 400 }),
        '[data-source-editor]': canvas(),
        'input[name="source_motion"]': element({ value: JSON.stringify({ first: {x:.5,y:.5,zoom:1}, last: {x:.5,y:.5,zoom:1} }) }),
        'input[name="image_source"]': element({ value: 'first.png' }),
        '[data-source-motion-preview]': canvas(),
        '[data-source-play]': element(),
        '[data-source-scrub]': element(),
        '[data-source-caption]': element(),
        '[data-source-chooser-toggle]': element(),
        '[data-source-chooser]': element({hidden: false}),
        '[data-source-crop-start]': element(),
        '[data-source-crop-cancel]': element({hidden: true}),
        '[data-source-crop-save]': element({hidden: true}),
        'input[name="source_crop"]': element({value: ''}),
        '[data-source-crop-help]': element(),
    };
    for (const frame of ['first', 'last']) {
        controls[`[data-source-frame="${frame}"]`] = canvas();
        controls[`[data-source-zoom-percent="${frame}"]`] = element({dataset: {sourceZoomPercent: frame}, value: 100});
        controls[`[data-source-edit="${frame}"]`] = element({ dataset: {sourceEdit: frame} });
    }
    const result = element({ controls, isConnected: true, dataset: {outputWidth: 160, outputHeight: 80, motionDuration: 4},
        querySelector(selector) { assert.ok(controls[selector], selector); return controls[selector]; },
        querySelectorAll(selector) {
            if (selector === '[data-source-zoom-percent]') return ['first','last'].map(f=>controls[`[data-source-zoom-percent="${f}"]`]);
            if (selector === '[data-source-edit]') return ['first','last'].map(f=>controls[`[data-source-edit="${f}"]`]);
            if (selector === 'button[data-source-image]') return result.thumbnails;
            throw new Error(selector);
        },
    });
    result.thumbnails = ['first.png','second.png'].map(name=>element({ dataset: {sourceImage:name,sourceUrl:'/'+name}, closest(){return result;} }));
    return result;
}
function setup() {
    const first = picker(), second = picker(), handlers = {}, ticks = [];
    const context = vm.createContext({
        document: { querySelectorAll(){return [first,second];}, addEventListener(name,handler){handlers[name]=handler;} },
        performance: {now(){return 0;}},
        requestAnimationFrame(callback) { ticks.push(callback); return ticks.length; }, cancelAnimationFrame(){},
    });
    vm.runInContext(fs.readFileSync('src/artifact_editor/static/js/source-images.js','utf8'),context);
    const state = p=>JSON.parse(p.controls['input[name="source_motion"]'].value);
    const zoom = (p,frame,value)=>{const input=p.controls[`[data-source-zoom-percent="${frame}"]`];input.value=value*100;input.events.input();};
    return {first,second,handlers,ticks,state,zoom,context};
}

test('independent zoom and keyboard position changes stay within their picker',()=>{
    const s=setup();
    s.zoom(s.first,'first',2);
    assert.equal(s.state(s.first).first.zoom,2);
    assert.equal(s.state(s.first).last.zoom,1);
    assert.equal(s.state(s.second).first.zoom,1);
    const editor=s.first.controls['[data-source-editor]'];
    editor.events.keydown({key:'ArrowRight',shiftKey:true,preventDefault(){}});
    assert.equal(s.state(s.first).first.x,.55);
    assert.equal(s.state(s.second).first.x,.5);
    editor.events.pointerdown({button:0,clientX:220,clientY:100,pointerId:1,preventDefault(){}});
    editor.events.pointermove({clientX:260,clientY:140});
    editor.events.pointerup();
    assert.ok(Math.abs(s.state(s.first).first.x-.65)<1e-9);
    assert.ok(Math.abs(s.state(s.first).first.y-.7)<1e-9);
});

test('browsing preserves edits per illustration and never saves them to the server',()=>{
    const s=setup();
    s.zoom(s.first,'first',3);
    const click=button=>s.handlers.click({target:{closest(){return button;}}});
    click(s.first.thumbnails[1]);
    assert.equal(s.state(s.first).first.zoom,1);
    s.zoom(s.first,'last',4);
    click(s.first.thumbnails[0]);
    assert.equal(s.state(s.first).first.zoom,3);
    assert.equal(s.state(s.first).last.zoom,1);
    click(s.first.thumbnails[1]);
    assert.equal(s.state(s.first).last.zoom,4);
    assert.equal(s.state(s.second).last.zoom,1);
});

test('motion preview reaches the selected final region and stops',()=>{
    const s=setup();
    s.zoom(s.first,'last',4);
    const p=s.first.controls;
    p['[data-source-play]'].events.click();
    assert.equal(p['[data-source-play]'].textContent,'Stop preview');
    s.ticks.shift()(2000);
    assert.equal(p['[data-source-scrub]'].value,500);
    s.ticks.shift()(4000);
    assert.equal(p['[data-source-scrub]'].value,1000);
    assert.equal(p['[data-source-play]'].textContent,'Preview motion');
    const finalDraw=p['[data-source-motion-preview]'].draws.at(-1);
    assert.deepEqual(finalDraw.slice(1,5),[300,150,200,100]);
});

test('crop geometry stays within the source at every supported output aspect',()=>{
    const s=setup();
    for(const [width,height,aspect] of [[300,900,16/9],[900,300,9/16],[800,400,1]]) {
        s.context.values={width,height,aspect};
        const box=vm.runInContext('sourceCropBox(values.width,values.height,values.aspect,{x:1,y:0,zoom:2})',s.context);
        assert.ok(box.x>=0 && box.y>=0);
        assert.ok(box.x+box.w<=width+1e-9 && box.y+box.h<=height+1e-9);
        assert.ok(Math.abs(box.w/box.h-aspect)<1e-9);
    }
});

test('dragging a frame corner resizes around the opposite corner without changing the other frame',()=>{
    const s=setup();
    s.zoom(s.first,'first',2);
    const editor=s.first.controls['[data-source-editor]'];
    editor.events.pointerdown({button:0,clientX:100,clientY:50,pointerId:1,preventDefault(){}});
    editor.events.pointermove({clientX:150,clientY:75});
    editor.events.pointerup();
    const first=s.state(s.first).first;
    const box=vm.runInContext(`sourceCropBox(800,400,2,${JSON.stringify(first)})`,s.context);
    assert.ok(Math.abs(box.x+box.w-600)<1e-9);
    assert.ok(Math.abs(box.y+box.h-300)<1e-9);
    assert.ok(Math.abs(box.w-300)<1e-9);
    assert.equal(s.state(s.first).last.zoom,1);
    assert.equal(s.state(s.second).first.zoom,1);
    editor.events.pointermove({clientX:0,clientY:0});
    assert.deepEqual(s.state(s.first).first,first,'pointerup ends the resize');
});

test('all frame corners preserve aspect and stay bounded at extreme pointer positions',()=>{
    const s=setup();
    for(const [width,height,aspect] of [[300,900,16/9],[900,300,9/16],[800,400,1]]) {
        for(const corner of ['nw','ne','sw','se']) {
            for(const point of [{x:-10000,y:-10000},{x:10000,y:10000},{x:width/2,y:height/2}]) {
                s.context.values={width,height,aspect,corner,point};
                const result=vm.runInContext(`(()=>{
                    const {width,height,aspect,corner,point}=values;
                    const initial=sourceCropBox(width,height,aspect,{x:.5,y:.5,zoom:2});
                    const region=resizeSourceFrame(initial,corner,point,width,height,aspect);
                    return {region,box:sourceCropBox(width,height,aspect,region)};
                })()`,s.context);
                const {region,box}=result;
                assert.ok(region.zoom>=1 && region.zoom<=8);
                assert.ok(box.x>=-1e-9 && box.y>=-1e-9);
                assert.ok(box.x+box.w<=width+1e-9 && box.y+box.h<=height+1e-9);
                assert.ok(Math.abs(box.w/box.h-aspect)<1e-9);
            }
        }
    }
});
