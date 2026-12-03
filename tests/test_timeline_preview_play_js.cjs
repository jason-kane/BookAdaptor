const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const {JSDOM} = require('jsdom');
const source = fs.readFileSync('src/artifact_editor/static/js/chapter-timeline.js', 'utf8');
const start = source.indexOf('async function playTimelineAnimation(');
const end = source.indexOf('function initializeChapterAnimationPlayers()', start);

for (const loaded of [false, true]) {
 test(`thumbnail play ${loaded ? 'reuses' : 'loads'} the animation editor`, async () => {
  const dom = new JSDOM(`<details class="chapter-timeline-image" data-timeline-index="2"><summary><button data-timeline-play data-editor-url="/editor?tab=animation">Play</button></summary><div class="chapter-mini-image-editor"></div></details>`);
  const document = dom.window.document;
  const editor = document.querySelector('.chapter-mini-image-editor');
  const calls = [];
  let plays = 0;
  const install = () => {
   editor.innerHTML = '<wa-tab-group class="chapter-image-editor-tabs"></wa-tab-group>';
   document.querySelector('summary').insertAdjacentHTML('beforeend','<span class="chapter-timeline-image-preview"><video class="chapter-animation-video" id="player"></video></span>');
   document.querySelector('video').play = async () => { plays++; };
  };
  if (loaded) install();
  vm.runInNewContext(source.slice(start,end), {document, window:dom.window, console,
   initializeChapterAnimationPlayers() {},
   htmx:{ajax:async (method,url,opts)=>{calls.push({method,url,target:opts.target});install();}}});
  let summaryClicks = 0;
  document.querySelector('summary').addEventListener('click',()=>summaryClicks++);
  document.querySelector('button').click();
  await new Promise(r=>setImmediate(r));
  assert.equal(document.querySelector('details').open,true);
  assert.equal(editor.querySelector('wa-tab-group').active,'animation');
  assert.equal(plays,1);
  assert.equal(summaryClicks,0);
  assert.equal(calls.length,loaded?0:1);
  if (!loaded) assert.equal(calls[0].url,'/editor?tab=animation');
 });
}

test('Video.js wrapper still plays without reloading its editor', async () => {
 const dom=new JSDOM('<details class="chapter-timeline-image" data-timeline-index="2"><button data-timeline-play></button><div class="chapter-mini-image-editor"><wa-tab-group class="chapter-image-editor-tabs"></wa-tab-group><div class="chapter-animation-video"><video id="timeline-animation-player-2_html5_api"></video></div></div></details>');
 let plays=0;
 const window=dom.window;
 window.videojs={getPlayer:id=>{assert.equal(id,'timeline-animation-player-2');return {play:async()=>plays++};}};
 vm.runInNewContext(source.slice(start,end),{document:window.document,window,console,initializeChapterAnimationPlayers(){},htmx:{ajax(){throw Error('Must reuse loaded player');}}});
 window.document.querySelector('button').click();
 await new Promise(r=>setImmediate(r));
 assert.equal(plays,1);
});
