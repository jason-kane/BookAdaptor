const { test, expect } = require('@playwright/test');
const { readFileSync } = require('node:fs');
const path = require('node:path');
const { fill, choose, button, tab, drawer, closeDrawer, job, jobTimeout, mediaReady, observe, saveResponse, watchProgress, minimizeQueues } = require('./ui.cjs');

const story = readFileSync(path.join(__dirname, 'fixtures/story.txt'), 'utf8').trim();
const resume = process.env.BOOKADAPTOR_E2E_RESUME === '1';
const rebuild = process.env.BOOKADAPTOR_E2E_REBUILD === '1';
const editing = process.env.BOOKADAPTOR_E2E_PROFILE === 'editing';
const authorName = 'Test Author';
const bookName = 'Test Book';
let context, page, bookURL, chapterURL, finishObservation;
let fixtureChanged = false;

// A resumed Director review can leave requested sounds without recordings.
async function completeSoundRequests() {
  await expect(page.locator('[data-timeline-type="phrase"]').first()).toBeVisible();
  const missing = page.locator('[data-timeline-type="sound"][data-sound-ready="false"]');
  for (let remaining = await missing.count(); remaining > 0; remaining--) {
    const row = missing.first();
    const generate = row.locator('[data-generate-sound]');
    if (!(await generate.isVisible())) await row.getByRole('link', { name: 'Edit sound' }).click();
    await generate.click();
    await expect(row.locator('[data-generation-status]')).not.toContainText('Generating', { timeout: jobTimeout });
    await expect(row.locator('[data-generated-preview] audio')).toBeVisible();
    await button(row, 'Save sound effect').click();
    await expect(missing).toHaveCount(remaining - 1);
  }
}

test.describe('Test Author / Test Book / Test Chapter — real UI journey', () => {
  test.describe.configure({ mode: 'serial' });
  test.beforeAll(async ({ browser, baseURL, viewport, ignoreHTTPSErrors }) => {
    context = await browser.newContext({ baseURL, viewport, ignoreHTTPSErrors });
    page = await context.newPage();
    watchProgress(page);
  });
  test.afterAll(async () => { await context?.close(); });
  test.beforeEach(async ({}, testInfo) => {
    if (/^(generation|video)\./.test(testInfo.title)) testInfo.setTimeout(jobTimeout + 120_000);
    finishObservation = await observe(page, testInfo);
    await minimizeQueues(page);
  });
  test.afterEach(async ({}, testInfo) => {
    if (testInfo.status !== testInfo.expectedStatus)
      await testInfo.attach('failure', { body: await page.screenshot({ fullPage: true }), contentType: 'image/png' });
    await finishObservation?.();
    page.removeAllListeners('pageerror');
    page.removeAllListeners('response');
  });

  test('library.create-author — create a visible author and persist biography', async () => {
    await page.goto('/library/');
    await expect(page.locator('#author_name input')).toBeVisible();
    await page.locator('#show-unprocessed-books').check();
    const author = page.locator('.library-author[data-author="Test Author"]');
    const exists = await author.count();
    expect(!exists || resume, 'Test Author already exists. Use BOOKADAPTOR_E2E_RESUME=1 to reuse it; fresh creation is not being tested in resume mode.').toBeTruthy();
    if (!exists) {
      await fill(page.locator('#author_name'), authorName);
      await page.locator('#add_author').click();
      await expect(page.locator('h1')).toHaveText(authorName);
    } else {
      test.info().annotations.push({ type: 'fixture-reused', description: 'Existing author reopened; fresh author creation was not exercised.' });
      await author.getByRole('link', { name: authorName, exact: true }).click();
    }
    const biography = page.getByRole('textbox', { name: 'Biography', exact: true });
    const baseBiography = 'Fictional author maintained by the BookAdaptor browser integration suite.';
    await biography.fill(await biography.inputValue() === baseBiography ? `${baseBiography} UI verified.` : baseBiography);
    await page.getByRole('textbox', { name: 'Biography', exact: true }).press('Tab');
    await expect(page.locator('#author-profile .autosave-status')).toHaveText('All changes saved.');
    await page.reload();
    await expect(page.getByRole('textbox', { name: 'Biography', exact: true })).toHaveValue(/browser integration suite/);
  });

  test('library.create-book — create Test Book through bibliography', async () => {
    const card = page.locator('.author-book[data-title="Test Book"]');
    const exists = await card.count();
    expect(!exists || resume, 'Test Book already exists; use explicit resume mode.').toBeTruthy();
    if (exists) test.info().annotations.push({ type: 'fixture-reused', description: 'Existing book reopened; fresh book creation was not exercised.' });
    if (!exists) {
      await page.getByText('Add a bibliographic entry', { exact: true }).click();
      const form = page.locator('form').filter({ has: page.locator('input[name="create"]') });
      await form.getByLabel('Book title', { exact: true }).fill(bookName);
      await form.getByLabel('Copyright status and jurisdiction').fill('Original synthetic integration-test fiction.');
      await button(form, 'Add book').click();
      await expect(card).toHaveCount(1);
    }
    const series = card.locator('xpath=ancestor::details[contains(@class,"bibliography-series")]');
    if (!(await series.getAttribute('open') !== null)) await series.locator(':scope > summary').click();
    await card.getByRole('link').filter({ has: page.locator('h4') }).click();
    bookURL = page.url();
    await expect(page.locator('#book-tabs')).toBeVisible();
  });

  test('book.metadata — save subtitle and aspect; verify persisted values', async () => {
    const panel = await tab(page.locator('#book-tabs'), 'meta');
    const subtitle = panel.locator('wa-input[name="subtitle"]');
    const baseSubtitle = 'A living UI integration fixture';
    const subtitleValue = await subtitle.locator('input').inputValue() === baseSubtitle ? `${baseSubtitle} (verified)` : baseSubtitle;
    await saveResponse(page, new URL(bookURL).pathname, () => fill(subtitle, subtitleValue));
    const aspect = panel.locator('wa-select[name="aspect_ratio"]');
    if (await aspect.evaluate(el => el.value) !== 'landscape')
      await saveResponse(page, new URL(bookURL).pathname, () => choose(aspect, 'Landscape'), 'aspect_ratio');
    await page.reload();
    const saved = await tab(page.locator('#book-tabs'), 'meta');
    await expect(saved.locator('wa-input[name="subtitle"] input')).toHaveValue(subtitleValue);
    await expect(saved.locator('wa-select[name="aspect_ratio"]')).toHaveAttribute('value', 'landscape');
  });

  test('book.genres — save multiple genres, reload, remove one and clear', async () => {
    await tab(page.locator('#book-tabs'), 'meta');
    const genres = page.locator('wa-select[label="Genres"]');
    const pathname = new URL(bookURL).pathname;
    if ((await genres.evaluate(el => el.value || [])).length)
      await saveResponse(page, pathname, () => genres.getByRole('button', { name: 'Clear entry' }).click(), 'genres');
    await saveResponse(page, pathname, () => choose(genres, 'Fantasy'), 'genres');
    await expect(genres).toHaveJSProperty('value', ['fantasy']);
    await saveResponse(page, pathname, () => choose(genres, 'Mystery'), 'genres');
    await expect(genres).toHaveJSProperty('value', ['fantasy', 'mystery']);
    await page.reload();
    await tab(page.locator('#book-tabs'), 'meta');
    await expect(genres).toHaveJSProperty('value', ['fantasy', 'mystery']);
    await expect(genres.locator('wa-tag')).toHaveCount(2);
    await saveResponse(page, pathname, () => genres.getByRole('button', { name: 'Remove', exact: true }).first().click(), 'genres');
    await expect(genres).toHaveJSProperty('value', ['mystery']);
    await saveResponse(page, pathname, () => genres.getByRole('button', { name: 'Clear entry' }).click(), 'genres');
    await page.reload();
    await tab(page.locator('#book-tabs'), 'meta');
    await expect.poll(() => genres.evaluate(el => el.value || [])).toEqual([]);
    await expect(genres.locator('wa-tag')).toHaveCount(0);
  });

  for (const [panel, label, text] of [
    ['title-page', 'Title Page', 'Test Book\nby Test Author'],
    ['chapter-page', 'Chapter Page', '<CHAPTER TITLE>\nChapter <CHAPTER NUMBER>'],
  ]) test(`book.${panel} — edit and save rich text template`, async () => {
    const content = await tab(page.locator('#book-tabs'), panel);
    await content.locator('.ql-editor').fill(text);
    await button(content, `Save ${label}`).click();
    await expect(content.locator('.page-save-status')).toHaveText(/saved/i);
    await page.reload();
    const saved = await tab(page.locator('#book-tabs'), panel);
    await expect(saved.locator('.ql-editor')).toContainText(text.split('\n')[0]);
  });

  test('book.source — upload an illustration and persist its citation', async () => {
    let panel = await tab(page.locator('#book-tabs'), 'source');
    const figure = panel.locator('figure').filter({ has: page.locator('figcaption', { hasText: 'test-illustration.png' }) });
    if (!(await figure.count())) {
      await panel.getByText('Upload source files', { exact: true }).click();
      await panel.locator('input[type="file"]').setInputFiles(path.join(__dirname, 'fixtures/test-illustration.png'));
      await button(panel, 'Upload files').click();
    } else test.info().annotations.push({ type: 'fixture-reused', description: 'Existing illustration reused; citation editing is tested, fresh upload is not.' });
    await expect(figure).toHaveCount(1);
    await figure.getByText('Citation', { exact: true }).click();
    await fill(figure.locator('wa-input[name="artist"]'), 'Test Author');
    await fill(figure.locator('wa-input[name="title"]'), 'Test Illustration');
    await button(figure, 'Save citation').click();
    await expect(figure.locator('[role="status"]')).toContainText(/saved/i);
    await page.reload();
    panel = await tab(page.locator('#book-tabs'), 'source');
    const citation = panel.locator('figure').filter({ has: page.locator('figcaption', { hasText: 'test-illustration.png' }) });
    await citation.getByText('Citation', { exact: true }).click();
    await expect(citation.locator('wa-input[name="artist"] input')).toHaveValue('Test Author');
  });

  test('book.characters — create a shared character, edit aliases and delete it', async () => {
    const panel = await tab(page.locator('#book-tabs'), 'characters');
    await panel.locator('wa-tab[panel="extra"]').click();
    const form = panel.locator('wa-tab-panel[name="extra"] form');
    const characterTab = panel.locator('wa-tab').filter({ hasText: /^\s*Temporary Test Character\s*$/ });
    if (!(await characterTab.count())) {
      await fill(form.locator('wa-input[name="name"]'), 'Temporary Test Character');
      await fill(form.locator('wa-textarea[name="description"]'), 'A harbor keeper wearing a brown coat.');
      await button(form, 'Add character').click();
    }
    await characterTab.click();
    const character = panel.locator('[data-character-panel]').filter({ has: page.locator('wa-input[name="name"][value="Temporary Test Character"]') });
    await expect(character).toBeVisible();
    await character.locator('wa-tab[panel="character-aliases"]').click();
    await fill(character.locator('wa-textarea[name="aliases"]'), 'The Test Keeper');
    await expect(character.locator('[data-alias-status]')).toContainText(/saved/i);
    await character.locator('[aria-label="Delete character"]').click();
    await expect(character).toHaveCount(0);
  });

  test('book.breakdown — split supplied story into exactly one chapter', async () => {
    const chapters = await tab(page.locator('#book-tabs'), 'chapters');
    const raw = chapters.locator('wa-textarea[name="raw"]');
    if (await raw.count()) {
      await fill(raw, story);
      await chapters.locator('wa-radio[value="single_chapter"]').click();
      await button(chapters, 'Breakdown Chapters').click();
    } else {
      expect(resume, 'Fresh book must show the chapter breakdown form').toBeTruthy();
      test.info().annotations.push({ type: 'fixture-reused', description: 'Existing chapter reopened; fresh book breakdown was not exercised.' });
    }
    const links = page.locator('#chapter_list a').filter({ has: page.locator('.chapter-container') });
    await expect(links).toHaveCount(1);
    await links.click();
    chapterURL = page.url();
    await expect(page.locator('#chapter-sections .ql-editor').first()).toBeVisible();
    const meta = await tab(page.locator('#chapter-text-content wa-tab-group'), 'meta');
    if (await meta.locator('#chapter_title input').inputValue() !== 'Test Chapter') {
      await fill(meta.locator('#chapter_title'), 'Test Chapter');
      await saveResponse(page, '/update_title', () => button(meta, 'Save name').click());
      await expect(meta.getByRole('status')).toHaveText('Chapter name saved.');
    }
    const chapterMenu = page.locator('#navbar-chapters');
    const chapterMenuTrigger = page.locator('#navbar-chapters-trigger');
    await expect(chapterMenuTrigger).toContainText('Test Chapter');
    await chapterMenuTrigger.click();
    const chapterLink = chapterMenu.locator('a[aria-current="page"]');
    await expect(chapterLink).toBeVisible();
    await expect(chapterLink).toHaveAttribute('href', new URL(chapterURL).pathname);
    await page.reload();
    await expect(chapterMenuTrigger).toContainText('Test Chapter');
    await expect(page.locator('#chapter-sections')).toContainText('Mara Vale');
    // Restore the editable fixture through Text, including after an interrupted
    // section test. Adjacent sections of the same kind/style merge on reload.
    const body = page.locator('.chapter-section').filter({ has: page.locator('.ql-editor', { hasText: 'Mara Vale' }) });
    if ((await body.locator('.ql-editor').innerText()).replace(/\s+/g, ' ').trim() !== story.replace(/\s+/g, ' ').trim()) {
      fixtureChanged = true;
      await saveResponse(page, '/sections', () => body.locator('.ql-editor').fill(story));
    }
    if (await body.locator('.typesetting-method').evaluate(el => el.value) !== 'plain')
      await saveResponse(page, '/sections', () => choose(body.locator('.typesetting-method'), 'Plain'), '"typesetting_method":"plain","section_type":"chapter_text"');
    await page.reload();
    await expect(page.locator('#chapter-sections .ql-editor').last()).toHaveText(story, { useInnerText: true });
  });

  test('chapter.sections — add, edit, persist and delete a verse section', async () => {
    const sections = page.locator('.chapter-section');
    const initialCount = await sections.count();
    await sections.last().locator('.add-section-after').click();
    await expect(sections).toHaveCount(initialCount + 1);
    const verse = sections.last();
    await verse.locator('.ql-editor').fill('A silver compass, bright and true,\nPoints past the harbor, into blue.');
    await saveResponse(page, '/sections', () => choose(verse.locator('.typesetting-method'), 'Verse'), '"typesetting_method":"verse"');
    // Blur saves through the editor's normal change handling.
    await verse.locator('.ql-editor').press('Tab');
    await page.reload();
    await expect(sections).toHaveCount(initialCount + 1);
    await expect(sections.last().locator('.ql-editor')).toContainText('A silver compass');
    page.once('dialog', dialog => dialog.accept());
    await saveResponse(page, '/sections', () => sections.last().locator('.delete-section').click());
    await expect(sections).toHaveCount(initialCount);
  });

  test('chapter.columns — collapse and expand each workspace column', async () => {
    for (const name of ['Text', 'Timeline', 'Preview', 'Video']) {
      const collapse = page.locator(`.chapter-column-toggle[data-column-label="${name}"]`);
      await collapse.press('Enter');
      await expect(collapse).toHaveAttribute('aria-label', `Expand ${name} column`);
      await collapse.press('Enter');
      await expect(collapse).toHaveAttribute('aria-expanded', 'true');
    }
  });

  test('chapter.analysis — edit mood and theme and verify persistence', async () => {
    for (const [kind, value] of [['mood', 'Quiet suspense giving way to hope.'], ['theme', 'Trust and courage carry friends through uncertainty.']]) {
      const panel = await tab(page.locator('#chapter-text-content > wa-tab-group'), kind);
      const field = panel.locator(`wa-textarea[name="${kind}"]`);
      if (await field.locator('textarea').inputValue() !== value)
        await saveResponse(page, `/set_${kind}`, () => fill(field, value));
      await page.reload();
      const saved = await tab(page.locator('#chapter-text-content > wa-tab-group'), kind);
      await expect(saved.locator('textarea')).toHaveValue(value);
    }
    await tab(page.locator('#chapter-text-content > wa-tab-group'), 'text');
  });

  test('chapter.publish-panels — open YouTube, TikTok and GitHub controls', async () => {
    const panel = await tab(page.locator('#chapter-output-content .chapter-output-tabs > wa-tab-group'), 'publish');
    const group = panel.locator('wa-tab-group').first();
    for (const [name, text] of [['youtube', /[Cc]onnect to YouTube/], ['tiktok', 'TikTok'], ['github', 'GitHub Repository']]) {
      const provider = await tab(group, `publish-${name}`);
      await expect(provider).toContainText(text);
      if (name === 'youtube') {
        await fill(provider.locator('wa-input[name="title"]'), 'Test Chapter · Test Book by Test Author');
        await fill(provider.locator('wa-textarea[name="description"]'), 'Synthetic browser integration fixture.');
        await choose(provider.locator('wa-select[name="privacy_status"]'), 'Private');
        await choose(provider.locator('wa-select[name="license"]'), 'YouTube');
        await expect(provider.locator('wa-input[name="title"] input')).toHaveValue('Test Chapter · Test Book by Test Author');
        await expect.poll(() => provider.locator('wa-select[name="privacy_status"]').evaluate(el => el.value)).toBe('private');
      }
    }
    await tab(page.locator('#chapter-output-content .chapter-output-tabs > wa-tab-group'), 'textoviva');
  });

  test('chapter.thumbnail — frame, label, save and download a thumbnail', async () => {
    const panel = await tab(page.locator('#chapter-output-content .chapter-output-tabs > wa-tab-group'), 'thumbnail');
    await panel.locator('[data-thumbnail-image]').setInputFiles(path.join(__dirname, 'fixtures/test-illustration.png'));
    await expect(panel.locator('[data-thumbnail-canvas]')).toBeVisible();
    await fill(panel.locator('[data-thumbnail-title]'), 'Toward the Sea');
    await choose(panel.locator('[data-thumbnail-position]'), 'Top');
    await panel.locator('[data-thumbnail-guides]').uncheck();
    await panel.locator('[data-thumbnail-save]').click();
    await expect(panel.locator('[data-thumbnail-status]')).toContainText('Chapter thumbnail saved.');
    const downloading = page.waitForEvent('download');
    await panel.locator('[data-thumbnail-download]').click();
    const download = await downloading;
    expect(await download.failure()).toBeNull();
    expect(download.suggestedFilename()).toMatch(/\.png$/);
    await tab(page.locator('#chapter-output-content .chapter-output-tabs > wa-tab-group'), 'textoviva');
  });

  test('chapter.pronunciation — add, edit and delete a pronunciation', async () => {
    const panel = await tab(page.locator('#chapter-timeline-content > wa-tab-group'), 'pronunciation');
    await fill(panel.locator('wa-input[name="add_word"]'), 'E2Ecompass');
    await fill(panel.locator('wa-input[name="add_pron"]'), 'kˈʌmpəs');
    await button(panel, 'Add').click();
    const row = panel.locator('tr').filter({ has: page.locator('td[name="word"]', { hasText: 'E2Ecompass' }) });
    await expect(row).toContainText('kˈʌmpəs');
    await row.locator('td[name="word"]').click();
    await fill(row.locator('wa-input[name="pronunciation"]'), 'kˈʌmpəs');
    await button(row, 'Delete').click();
    await expect(row).toHaveCount(0);
    await tab(page.locator('#chapter-timeline-content > wa-tab-group'), 'timeline');
  });

  test('chapter.props — add, update and delete a temporary prop', async () => {
    let panel = await tab(page.locator('#chapter-timeline-content > wa-tab-group'), 'props');
    await panel.locator('wa-tab[panel="new"]').click();
    let form = panel.locator('wa-tab-panel[name="new"] form');
    await fill(form.locator('wa-input[name="name"]'), 'Temporary Test Prop');
    await fill(form.locator('wa-textarea[name="description"]'), 'A temporary brass key for testing prop controls.');
    await button(form, 'Add Prop').click();
    const propPanel = panel.locator('wa-tab-panel[active]').filter({ has: page.locator('[data-prop-autosave]') });
    await expect(propPanel).toBeVisible();
    await fill(propPanel.locator('wa-textarea[name="description"]'), 'A small brass key with a blue ribbon.');
    await expect(propPanel.locator('[data-save-status]')).toHaveText(/saved/i);
    await page.reload();
    panel = await tab(page.locator('#chapter-timeline-content > wa-tab-group'), 'props');
    await panel.locator('wa-tab').filter({ hasText: 'Temporary Test Prop' }).click();
    await expect(panel.locator('wa-tab-panel[active] wa-textarea[name="description"] textarea')).toHaveValue('A small brass key with a blue ribbon.');
    await panel.locator('wa-tab-panel[active] [aria-label="Delete prop"]').click();
    await expect(panel.locator('wa-tab').filter({ hasText: 'Temporary Test Prop' })).toHaveCount(0);
    await tab(page.locator('#chapter-timeline-content > wa-tab-group'), 'timeline');
  });

  const stages = [
    ['chapter_split_phrases', 'Text'],
    ['chapter_import', 'Text'],
    ['chapter_missing_characters', 'Timeline'],
    ['chapter_assign_characters', 'Timeline'],
    ['chapter_character_appearances', 'Timeline'],
    ['chapter_missing_audio', 'Timeline'],
    ['textoviva_time_align', 'Timeline'],
    ['chapter_place_image_slots', 'Timeline'],
    ['chapter_missing_props', 'Timeline'],
    ['chapter_missing_metadata', 'Timeline'],
    ['chapter_missing_images', 'Timeline'],
    ['chapter_missing_animations', 'Timeline'],
  ];
  for (const [action, drawerName] of stages) test(`generation.${action} — complete the real queued operation`, async () => {
    test.skip(editing, 'Editing profile explicitly excludes model and rendering jobs.');
    const existingReason = await page.locator(`[data-workflow-action="${action}"]`).getAttribute('title');
    test.skip(resume && /^No missing (audio|images)$/.test(existingReason || ''),
      `${existingReason}; resume is reusing assets, not testing their creation.`);
    // Resume never blindly replays a completed split (the UI disables it).
    if (resume && action === 'chapter_split_phrases') {
      await drawer(page, 'Text');
      const split = page.locator('[data-workflow-action="chapter_split_phrases"]');
      if (await split.getAttribute('disabled') !== null) {
        if (fixtureChanged || rebuild) {
          const reloading = page.waitForEvent('framenavigated', frame => frame === page.mainFrame());
          await saveResponse(page, '/timeline/remove-all-phrases', () => button(page.locator('#chapter-text-actions'), 'Remove all Phrases').click());
          await reloading;
          await expect(page.locator('#chapter-sections .ql-editor').first()).toBeVisible();
        } else {
          await closeDrawer(page, 'Text');
          test.skip(true, 'Existing chapter is already split; creation coverage requires a fresh fixture.');
        }
      } else await closeDrawer(page, 'Text');
    }
    if (action === 'textoviva_time_align') {
      // Rowan has no physical description in the story. Supply a fixture design
      // before the first operation that can render character references.
      await page.goto(bookURL);
      const panel = await tab(page.locator('#book-tabs'), 'characters');
      await panel.locator('wa-tab').filter({ hasText: /Rowan Finch/ }).click();
      const character = panel.locator('[data-character-panel]:visible');
      const design = character.locator('wa-textarea[name="visual_design"]');
      const value = 'An adult man with short brown hair and a dark wool coat.';
      if (await design.locator('textarea').inputValue() !== value) {
        await saveResponse(page, '/actions/update_visual_design', () => fill(design, value));
        await expect(design).toHaveAttribute('value', value);
        await expect(character.locator('[id$="_visual_design_panel"]')).not.toHaveClass(/htmx-settling|htmx-added/);
      }
      const enabled = character.locator('wa-checkbox[name="visual_design_enabled"]');
      if (await enabled.getAttribute('checked') === null)
        await saveResponse(page, '/actions/update_visual_design', () => enabled.click());
      await expect(enabled).toHaveAttribute('checked', '');
      await page.goto(chapterURL);
      await minimizeQueues(page);
      await completeSoundRequests();
    }
    await job(page, action, { drawerName });
    if (action === 'chapter_import') await expect(page.locator('[data-timeline-type="phrase"]').first()).toBeVisible();
    if (action === 'chapter_assign_characters') {
      for (const [words, speaker] of [['The compass points toward the sea', /Mara/], ['Then we leave at dawn', /Rowan/], ['Remember me', /Mara/]]) {
        const phrase = page.locator('[data-timeline-type="phrase"]').filter({ has: page.locator('.chapter-phrase-words', { hasText: words }) });
        await expect(phrase).toHaveCount(1);
        await expect(phrase.locator('wa-avatar')).toHaveAttribute('title', speaker);
      }
    }
    if (action === 'chapter_missing_audio') await expect(page.locator('[data-timeline-type="phrase"]')).not.toHaveCount(0);
    if (action === 'chapter_missing_images') await expect(page.locator('[data-timeline-type="image"]')).not.toHaveCount(0);
  });

  test('generation.chapter_add_all — the combined asset action completes', async () => {
    test.skip(editing, 'Editing profile excludes model jobs.');
    try {
      await job(page, 'chapter_add_all');
    } catch (error) {
      if (!error.message.includes('Director changes await approval')) throw error;
      // Keep the fixture's existing plan when Director asks for a manual decision.
      const review = await page.locator('[href$="/director-review"]').first().getAttribute('href');
      await page.goto(review);
      await tab(page.locator('#director-tabs'), 'process');
      await button(page, 'Loop Once').click();
      const deny = page.locator('wa-button[name="decision"][value="deny"]');
      await expect(deny).toBeVisible();
      const pending = page.locator('#director-change-links a').filter({ hasText: /Pending/ });
      const count = await pending.count();
      expect(count).toBeGreaterThan(0);
      for (let remaining = count; remaining > 0; remaining--) {
        await deny.click();
        await expect(pending).toHaveCount(remaining - 1);
      }
      await expect(page.getByText('All comparisons processed', { exact: true })).toBeVisible();
      await page.goto(chapterURL);
      await minimizeQueues(page);
      await completeSoundRequests();
      await job(page, 'chapter_add_all');
    }
  });

  test('video.generate — verify attributions, render and decode chapter video', async () => {
    test.skip(editing, 'Editing profile excludes rendering.');
    await page.locator('#chapter-character-attributions-verified input').check();
    await job(page, 'textoviva_rerender', { drawerName: null });
    await mediaReady(page.locator('video').first());
    const downloadPromise = page.waitForEvent('download');
    await button(page, 'Download MP4 for VLC').click();
    const download = await downloadPromise;
    expect(await download.failure()).toBeNull();
    expect(download.suggestedFilename()).toMatch(/\.mp4$/i);
  });

  test('video.one-shot — the full orchestration reuses the existing chapter and completes', async () => {
    test.skip(editing, 'Editing profile excludes rendering.');
    await job(page, 'textoviva_one_shot', { drawerName: null });
    await mediaReady(page.locator('video').first());
  });

  test('video.book — assemble full book, play and download companion manifests', async () => {
    test.skip(editing, 'Editing profile excludes rendering.');
    await page.goto(bookURL);
    const panel = await tab(page.locator('#book-tabs'), 'textoviva');
    await page.locator('#create-book-video').click();
    await expect(page.locator('#book-textoviva-status')).toHaveText(/complete|ready/i, { timeout: jobTimeout });
    await mediaReady(page.locator('#book-video'));
    for (const label of ['Download book video', 'Download chapter frame/time manifest', 'Download chapter table of contents']) {
      const downloadPromise = page.waitForEvent('download');
      await panel.getByRole('link', { name: label, exact: true }).click();
      expect(await (await downloadPromise).failure()).toBeNull();
    }
  });

  test('library.persistence — fixture remains visible with a single named chapter', async () => {
    await page.goto('/library/');
    await page.locator('#show-unprocessed-books').check();
    const book = page.locator('.library-book[data-author="Test Author"][data-title="Test Book"]');
    const details = book.locator('xpath=ancestor::details');
    if (await details.getAttribute('open') === null) await details.locator(':scope > summary').click();
    await expect(book).toBeVisible();
    await book.getByRole('link').click();
    await expect(page.locator('.chapter-container')).toHaveCount(1);
    await expect(page.locator('.chapter-container')).toContainText('Test Chapter');
    await page.goto(chapterURL);
    const meta = await tab(page.locator('#chapter-text-content wa-tab-group'), 'meta');
    await expect(meta.locator('#chapter_title input')).toHaveValue('Test Chapter');
  });
});
