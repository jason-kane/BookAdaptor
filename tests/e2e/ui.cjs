const { expect, test } = require('@playwright/test');

// Interact with the real shadow-DOM input. Never assign component properties,
// call app functions, send requests, inject storage, or stub application traffic.
async function fill(component, value) {
  const input = component.locator('input, textarea');
  await input.fill(value);
  await input.press('Tab');
}

async function choose(component, label) {
  await component.click();
  await component.getByRole('option', { name: label, exact: true }).click();
}

async function saveResponse(page, path, action, bodyIncludes = '') {
  // Observe the request made by the UI; never make one from test code.
  const saved = page.waitForResponse(response => response.url().includes(path)
    && ['POST', 'PUT', 'PATCH', 'DELETE'].includes(response.request().method())
    && ((response.request().postData() || '').includes(bodyIncludes)
      || [...new URLSearchParams(response.request().postData() || '').values()].some(value => value.includes(bodyIncludes))));
  await action();
  expect((await saved).ok(), `UI save failed for ${path}`).toBeTruthy();
}

async function minimizeQueues(page) {
  for (const id of ['styler-queue-toggle', 'cpu-queue-toggle']) {
    const toggle = page.locator(`#${id}[aria-expanded="true"]`);
    if (await toggle.count()) await toggle.click();
  }
}

function button(scope, name) {
  return scope.locator('wa-button, button').filter({ hasText: new RegExp(`^\\s*${name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}\\s*$`) });
}

async function tab(scope, panel) {
  // Wait for deferred component and URL-restoration scripts on a new document.
  await scope.page().waitForLoadState('networkidle');
  await scope.locator(`:scope > wa-tab[panel="${panel}"]`).click();
  const content = scope.locator(`:scope > wa-tab-panel[name="${panel}"]`);
  await expect(content).toBeVisible();
  return content;
}

async function drawer(page, name) {
  await page.getByRole('button', { name: `Open ${name} actions`, exact: true }).click();
  const content = page.locator(`#chapter-${name.toLowerCase()}-actions`);
  // wa-drawer renders its panel in the top layer; its host has no layout box.
  await expect(content.locator('.chapter-actions-content, .chapter-action-groups').first()).toBeVisible();
  return content;
}

async function closeDrawer(page, name) {
  await page.getByRole('button', { name: `Close ${name} actions`, exact: true }).click();
}

const jobTimeout = Number(process.env.BOOKADAPTOR_E2E_JOB_TIMEOUT_MS || 3_600_000);
const progressByPage = new WeakMap();

function watchProgress(page) {
  if (progressByPage.has(page)) return;
  const states = new Map();
  progressByPage.set(page, states);
  // The UI reloads immediately inside its completion-message handler. Observe
  // that same UI traffic so a short-lived completed DOM node cannot be missed.
  // This listener only reads; all commands still originate in clicked controls.
  page.on('websocket', socket => socket.on('framereceived', ({ payload }) => {
    const html = String(payload);
    for (const match of html.matchAll(/id="video-progress-([a-f0-9-]+)"[^>]*data-video-state="([a-z]+)"/g))
      states.set(match[1], { state: match[2], html });
  }));
}

async function job(page, action, { drawerName = 'Timeline' } = {}) {
  if (drawerName) await drawer(page, drawerName);
  const control = page.locator(`[data-workflow-action="${action}"]`);
  await expect(control).toHaveCount(1);
  await expect.poll(() => control.getAttribute('disabled'), {
    message: `${action} unavailable: ${await control.getAttribute('title')}`,
  }).toBeNull();
  // Read the rendered job identity, then observe only its visible status panel.
  const payload = JSON.parse(await control.getAttribute('hx-vals'));
  // chapter-import.js reloads these actions itself on completion.
  const autoReload = await page.locator(
    `[data-chapter-import="${payload.job_id}"], [data-chapter-metadata="${payload.job_id}"], [data-chapter-assets="${payload.job_id}"]`
  ).count();
  const status = page.locator(`#video-progress-${payload.job_id}`);
  const states = progressByPage.get(page);
  const state = async () => states?.get(payload.job_id)?.state
    || (await status.count() ? await status.getAttribute('data-video-state') : null);
  await control.click();
  // A click or "Submitting…" is not acknowledgement from the coordinator.
  try {
    await expect.poll(state, { timeout: 30_000, message: `${action}: no WebSocket acknowledgement; check service/action registration` })
      .toMatch(/^(queued|running|complete|failed|cancelled)$/);
    await expect.poll(state, {
      timeout: jobTimeout, intervals: [1000, 2000, 5000],
      message: `${action}: waiting for terminal UI status`,
    }).toMatch(/^(complete|failed|cancelled)$/);
    expect(await state(), `${action}: ${states?.get(payload.job_id)?.html || await status.innerText()}`).toBe('complete');
  } catch (error) {
    // Clean up only this run's still-queued command, using its visible Cancel
    // button. Running work and all unrelated jobs are left alone.
    try {
      const queued = page.locator(`.cpu-queue-row[data-job-id="${payload.job_id}"][data-state="queued"]`);
      if (await queued.count() && await queued.locator('[data-cpu-cancel]').count()) {
        if (drawerName && await page.locator(`#chapter-${drawerName.toLowerCase()}-actions[open]`).count()) await closeDrawer(page, drawerName);
        const expand = page.locator('#cpu-queue-toggle[aria-expanded="false"]');
        if (await expand.count()) await expand.click();
        await queued.locator('[data-cpu-cancel]').click();
        await expect(queued).toHaveCount(0);
      }
    } catch (cleanupError) {
      await test.info().attach('queued-job-cleanup-unconfirmed', {
        body: `Job ${payload.job_id}: ${cleanupError.message}`, contentType: 'text/plain',
      });
    }
    throw error;
  } finally {
    await test.info().attach(`job-${action}`, {
      body: JSON.stringify({ job: payload.job_id, action, progress: states?.get(payload.job_id) || null }, null, 2),
      contentType: 'application/json',
    });
  }
  if (autoReload) await status.waitFor({ state: 'detached' });
  else await page.reload();
  await expect(page.locator('#chapter-sections .ql-editor').first()).toBeVisible();
}

async function mediaReady(video) {
  await expect(video).toBeVisible();
  // Read-only media observation proves a decodable artifact, not just a URL.
  await expect.poll(() => video.evaluate(el => ({
    ready: el.readyState >= 1,
    duration: Number.isFinite(el.duration) && el.duration > 0,
    width: el.videoWidth > 0,
    error: el.error?.message || null,
  })), { timeout: 120_000 }).toEqual({ ready: true, duration: true, width: true, error: null });
}

async function observe(page, testInfo) {
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  page.on('response', response => {
    if (response.status() >= 400 && new URL(response.url()).origin === new URL(page.url()).origin)
      errors.push(`HTTP ${response.status()} ${response.url()}`);
  });
  return async () => {
    await testInfo.attach('browser-errors', { body: JSON.stringify(errors, null, 2), contentType: 'application/json' });
    await testInfo.attach('visible-ui', { body: await page.locator('body').innerText(), contentType: 'text/plain' });
    const controls = await page.locator('wa-button, button, wa-tab, wa-input, wa-select, wa-checkbox, [contenteditable="true"]').evaluateAll(elements =>
      elements.filter(el => el.checkVisibility()).map(el => ({
        tag: el.localName, id: el.id, name: el.getAttribute('name'),
        label: el.getAttribute('aria-label') || el.getAttribute('label') || el.textContent.trim(),
        action: el.getAttribute('data-workflow-action'), disabled: el.hasAttribute('disabled'),
      })));
    await testInfo.attach('visible-controls', { body: JSON.stringify(controls, null, 2), contentType: 'application/json' });
  };
}

module.exports = { fill, choose, button, tab, drawer, closeDrawer, job, jobTimeout, mediaReady, observe, saveResponse, watchProgress, minimizeQueues };
