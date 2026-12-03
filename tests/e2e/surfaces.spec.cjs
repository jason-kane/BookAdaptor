const { test, expect } = require('@playwright/test');
const { fill, choose, button, minimizeQueues, observe } = require('./ui.cjs');
let finish;

test.beforeEach(async ({ page }, testInfo) => { finish = await observe(page, testInfo); });
test.afterEach(async () => { await finish?.(); });

test('surfaces.styler — browse topics and use keyboard search', async ({ page }) => {
  await page.goto('/styles/');
  await minimizeQueues(page);
  await expect(page.locator('[data-topic-tabs] > wa-tab').first()).toBeVisible();
  const search = page.locator('#styler-search-input');
  await search.fill('Art Styles');
  const options = page.locator('#styler-search-results [role="option"]');
  await expect(options.first()).toBeVisible();
  await search.press('ArrowDown');
  await expect(options.first()).toHaveAttribute('aria-selected', 'true');
  await search.press('Escape');
  await expect(page.locator('#styler-search-results')).toBeHidden();
  await search.fill('Art Styles ');
  await expect(options.first()).toBeVisible();
  await options.first().click();
  await expect(search).toHaveAttribute('aria-expanded', 'false');
  await expect(page).toHaveURL(/#.+/);
});

test('surfaces.theater — validate the story form and select a director', async ({ page }) => {
  await page.goto('/theater/');
  await expect(page.getByRole('heading', { name: 'Theater', exact: true })).toBeVisible();
  await button(page, 'Meet the director').click();
  await expect(page).toHaveURL(/\/theater\/$/);
  await fill(page.locator('wa-textarea[name="raw_story"]'), 'Mara held a brass lantern at the harbor.');
  const director = page.locator('wa-select[name="director_profile"]');
  const label = (await director.locator('wa-option').allTextContents()).map(value => value.trim()).find(value => value !== 'Choose a director');
  expect(label).toBeTruthy();
  await choose(director, label);
  const selected = await director.locator('wa-option').filter({ hasText: label }).getAttribute('value');
  await expect.poll(() => director.evaluate(el => el.value)).toBe(selected);
});

test('surfaces.workflow-templates — every visible mode exposes editor and creation controls', async ({ page }) => {
  await page.goto('/workflow_templates');
  await expect(page.getByRole('heading', { name: 'Comfy Workflow Templates' })).toBeVisible();
  const modes = page.locator('fieldset');
  expect(await modes.count()).toBeGreaterThan(0);
  for (const mode of await modes.all()) {
    const name = (await mode.locator('legend').innerText()).trim();
    await expect(mode.locator(`wa-input[name="new_${name}"] input`)).toBeVisible();
    await expect(button(mode, `Create New ${name} Workflow`)).toBeVisible();
    await expect(button(mode, `Edit ${name} Prime`)).toBeVisible();
    for (const link of await mode.locator('wa-button[href^="/workflow_templates/edit/"]').all())
      expect(await link.getAttribute('href')).toContain(`/edit/${name}/`);
  }
});
