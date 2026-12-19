import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { launchChromium } from './_playwright_helper.mjs';

const browser = await launchChromium();
try {
  const page = await browser.newPage({ locale: 'zh-CN' });
  const book = { id: 7, title: '算法导论', extension: 'pdf', readable: true, series: { key: 'k', title: '算法', volume: 1 } };
  const nextBook = { id: 8, title: '算法导论 2', extension: 'pdf', readable: true, series: { key: 'k', title: '算法', volume: 2 } };
  const errors = [], writes = [], marks = [], openedNext = [];
  page.on('pageerror', (e) => errors.push(e.message));
  page.on('console', (m) => { if (m.type() === 'error') console.error(m.text().slice(0, 150)); });
  const file = await readFile(process.env.PDF_SAMPLE || new URL('fixtures/reader.pdf', import.meta.url));
  await page.route('**/*', async (route) => {
    const req = route.request(), path = new URL(req.url()).pathname;
    if (path === '/') {
      return route.fulfill({
        contentType: 'text/html',
        body: `<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/static/space/space-books.css"><body><script type="module">
          import { openReader } from '/static/space/books-reader.js';
          window.__openedNext = [];
          window.reader = await openReader({ book: ${JSON.stringify(book)}, onOpenBook: (b) => window.__openedNext.push(b.id) });
        </script>`,
      });
    }
    if (path.startsWith('/static/')) return route.fulfill({ path: 'hakoniwa' + path });
    if (path.endsWith('/file')) return route.fulfill({ contentType: 'application/pdf', body: file });
    if (path.endsWith('/reading') && req.method() === 'PUT') {
      writes.push(req.postDataJSON());
      return route.fulfill({ json: { ok: true } });
    }
    if (path.endsWith('/lookup') && req.method() === 'POST') {
      return route.fulfill({ json: { ok: true, entry: { target_kind: 'lexicon', target_key: 'test', lang: 'en', surface: 'test', reading: '', l1: '测试词条', l2: '', l3: '', l4: '' } } });
    }
    if (path.endsWith('/bookmarks') && req.method() === 'POST') {
      const bookmark = { id: 1, ...req.postDataJSON() }; marks.push(bookmark);
      return route.fulfill({ json: { bookmark } });
    }
    if (path.includes('/bookmarks/') && req.method() === 'DELETE') {
      marks.length = 0;
      return route.fulfill({ json: { ok: true } });
    }
    return route.fulfill({ json: { book, state: { cfi: 'pdf:2' }, highlights: [], bookmarks: marks, next_volume: nextBook } });
  });

  await page.goto('http://127.0.0.1:44118/');
  try {
    const frame = page.frameLocator('.bk-pdf-frame');
    await frame.locator('.page[data-page-number="2"] canvas').first().waitFor({ timeout: 13000 });
    assert.equal(await frame.locator('#editorModeButtons').isVisible(), false);
    await page.getByText('添加书签', { exact: true }).click({ timeout: 3000 });
    await page.getByText('移除书签', { exact: true }).waitFor({ timeout: 3000 });
    assert.equal(marks[0].cfi, 'pdf:2');
    await page.getByRole('button', { name: '纸色', exact: true }).click();
    await page.getByRole('button', { name: '暖纸', exact: true }).click();
    assert.equal(await page.locator('.bk-pdf').getAttribute('data-theme'), 'sepia');
    await frame.locator('#pageNumber').fill('4');
    await frame.locator('#pageNumber').press('Enter');
    await page.waitForFunction(() => document.querySelector('.bk-pdf [role=status]').textContent.startsWith('4 /'), null, { timeout: 3000 });
    assert.equal(await page.locator('.bk-pdf-scan-pill').isVisible(), false);
    await page.getByRole('button', { name: '回到第 2 页' }).waitFor({ timeout: 3000 });
    await page.getByRole('button', { name: /下一卷 · 第 2 卷/ }).click({ timeout: 3000 });
    const nextIds = await page.evaluate(() => window.__openedNext);
    assert.deepEqual(nextIds, [8]);
    await page.getByRole('button', { name: '回到第 2 页' }).click();
    await page.waitForFunction(() => document.querySelector('.bk-pdf [role=status]').textContent.startsWith('2 /'), null, { timeout: 3000 });
    await frame.locator('#pageNumber').fill('3');
    await frame.locator('#pageNumber').press('Enter');
    await page.waitForFunction(() => document.querySelector('.bk-pdf [role=status]').textContent.startsWith('3 /'), null, { timeout: 3000 });
    if (process.env.PDF_SHOT) await page.screenshot({ path: process.env.PDF_SHOT });
    await page.getByText('‹ 书架', { exact: true }).click();
    await page.waitForFunction(() => !document.querySelector('.bk-pdf-frame'));
    await page.waitForTimeout(200);
    assert.equal(writes.at(-1).cfi, 'pdf:3');
    assert.equal(writes.at(-1).chapter_index, 2);
    assert.deepEqual(errors, []);
    console.log('PDF E2E OK');
  } catch (err) {
    console.error(errors, await page.locator('body').innerText().then((t) => t.slice(0, 130)));
    throw err;
  }
} finally {
  await browser.close();
}
