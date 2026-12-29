const assert = require('node:assert/strict');
const fs = require('node:fs');
const {chromium} = require('playwright');

(async () => {
    const browser = await chromium.launch({executablePath:'/usr/bin/google-chrome', headless:true, args:['--no-sandbox']});
    try {
        const page = await browser.newPage({viewport:{width:1280, height:900}});
        const read = path => fs.readFileSync(path, 'utf8');
        const css = read('src/artifact_editor/static/styles/gpu-queue.css').replace(/^@import[^;]+;/, '');
        const detailsCss = read('src/artifact_editor/static/styles/gpu-queue-details.css');
        const queue = read('src/styler/templates/job-queue.html').replace(/^<link[^>]+>\n/, '');
        await page.setContent(`<style>html {font-size:16px} body {background:#222;color:#eee} wa-icon {display:block;width:1em;height:1em} ${css}\n${detailsCss}</style>${queue}`);
        await page.evaluate(() => {
            class Socket extends EventTarget {
                static OPEN = 1;
                constructor() {super(); this.readyState = 1; this.messages = []; window.socket = this;}
                send(data) {this.messages.push(JSON.parse(data));}
                close() {}
            }
            window.WebSocket = Socket;
        });
        await page.addScriptTag({content:read('src/artifact_editor/static/js/styler-samples.js')});
        await page.evaluate(() => {
            window.socket.dispatchEvent(new MessageEvent('message', {data:JSON.stringify({
                state:'queue_plan', running:{job_id:'run', label:'Assign Characters', action:'gpu_llama', provider:'llama_context'},
                jobs:[{job_id:'pending', label:'Generate image', action:'gpu_workflow', provider:'comfyui',
                    chapter_number:2, image_index:4, filename:'<image>.png'}], queue_count:2, overflow_count:0
            })}));
        });
        const running = page.locator('[data-job-id="run"]');
        const checkIconSpacing = async () => {
            const {gap, alignment, labelGap} = await running.evaluate(row => {
                const badge = row.querySelector('[data-provider="llama_context"]').getBoundingClientRect();
                const icon = row.querySelector('.styler-queue-task-type > wa-icon').getBoundingClientRect();
                const label = row.querySelector('.styler-queue-task-label').getBoundingClientRect();
                return {gap:icon.left - badge.right, alignment:Math.abs(icon.top + icon.height / 2 - badge.top - badge.height / 2),
                    labelGap:label.left - icon.right};
            });
            assert.ok(gap >= 0 && gap <= 4, `Provider and task icons are separated by ${gap}px`);
            assert.ok(alignment <= 1, 'Provider and task icons share a vertical center');
            assert.ok(labelGap >= 0 && labelGap <= 6, 'The task label sits beside its icons');
        };
        await checkIconSpacing();
        await page.setViewportSize({width:390, height:650});
        await running.locator('[data-queue-expand]').click();
        await checkIconSpacing();
        const row = page.locator('[data-job-id="pending"]');
        const toggle = row.locator('[data-queue-expand]');
        await toggle.focus();
        await page.keyboard.press('Enter');
        assert.equal(await toggle.getAttribute('aria-expanded'), 'true');
        const details = row.locator('.styler-queue-task-details');
        assert.equal(await details.isVisible(), true);
        assert.match(await details.textContent(), /<image>\.png/);
        assert.equal(await details.locator('image').count(), 0);
        assert.equal(await page.evaluate(() => window.socket.messages.filter(m => m.action === 'queue_promote').length), 0);
        await details.locator('[data-queue-priority]').click();
        assert.deepEqual(await page.evaluate(() => window.socket.messages.filter(m => m.action === 'queue_promote').at(-1)),
            {action:'queue_promote', job_id:'pending', priority:true});
        await toggle.focus();
        await page.keyboard.press('Space');
        assert.equal(await toggle.getAttribute('aria-expanded'), 'false');
        console.log('GPU queue details browser checks passed');
    } finally {await browser.close();}
})().catch(error => {console.error(error); process.exit(1);});
