import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import path from 'node:path';
import { createRequire } from 'node:module';

const { chromium, webkit } = createRequire(import.meta.url)('playwright-core');
const name = process.env.WEBKIT_PATH ? 'webkit' : 'chromium';
const browser = name === 'webkit'
  ? await webkit.launch({ executablePath: process.env.WEBKIT_PATH })
  : await chromium.launch({ executablePath: process.env.CHROME_PATH, args: ['--no-sandbox', '--disable-dev-shm-usage'] });
const origin = 'https://art-rewind-library.fixture.test';
const root = path.resolve(process.env.FIXTURE_ROOT || '.', 'hakoniwa/static');
const old = process.env.REPRO_OLD === '1';
const song = { song_id: 'synthetic', image_id: 301, title: '合成收藏曲', width: 100, height: 100 };
const svg = '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100"><rect width="100" height="100" fill="teal"/></svg>';

try {
  for (const width of [390, 1280]) {
    const page = await browser.newPage({ viewport: { width, height: 800 }, serviceWorkers: 'block' });
    const errors = [], unexpected = [], pending = [];
    let imageReads = 0;
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', async route => {
      const { pathname, origin: requestOrigin } = new URL(route.request().url());
      if (requestOrigin !== origin || route.request().method() !== 'GET') {
        unexpected.push(route.request().url()); return route.abort();
      }
      if (pathname === '/api/music/song-art/gallery') {
        const gate = Promise.withResolvers(); pending.push(gate);
        const status = await gate.promise;
        try {
          await route.fulfill({ status, json: { items: [song] } });
        } catch { /* Playwright may see a canceled route. */ }
        return;
      }
      if (pathname === '/api/atelier/images/301/image') {
        imageReads++;
        return route.fulfill({ contentType: 'image/svg+xml', body: svg });
      }
      if (!pathname.startsWith('/static/')) { unexpected.push(pathname); return route.abort(); }
      const file = pathname.endsWith('/') ? pathname + 'index.html' : pathname;
      const type = file.endsWith('.js') ? 'text/javascript' : file.endsWith('.css') ? 'text/css' : 'text/html';
      try {
        await route.fulfill({ contentType: type, body: await readFile(path.join(root, file.slice(8))) });
      } catch { unexpected.push(pathname); await route.abort(); }
    });
    await page.goto(origin + '/static/lab/art-rewind/');
    const library = page.locator('#library');
    const mode = page.locator('#mode');
    const prompt = page.locator('#prompt');
    const status = page.locator('#status');
    const focus = locator => locator.evaluate(el => el === document.activeElement);
    const waitStatus = str => page.waitForFunction(substr => document.querySelector('#status').textContent.includes(substr), str);
    const start = async (keyboard = false) => {
      const previous = pending.length;
      if (keyboard) {
        await library.focus();
        await page.keyboard.press('Enter');
      } else await library.click();
      await page.waitForFunction(() => document.querySelector('#status').textContent.includes('正在读取'));
      for (let i = 0; pending.length === previous && i < 100; i++)
        await new Promise(resolve => setTimeout(resolve, 10));
      assert.equal(pending.length, previous + 1);
      return pending.at(-1);
    };
    const first = await start(true);
    const choice = page.locator('#options button').first();
    await choice.click();
    const originalAnswer = await prompt.innerText();
    assert.equal(await focus(prompt), true);
    if (old) {
      first.resolve(200);
      await page.waitForFunction(() => document.querySelector('#mode').textContent.startsWith('我的近期'));
      assert.notEqual(await prompt.innerText(), originalAnswer);
      assert.match(await prompt.innerText(), /哪首歌/);
      console.log(name, width, 'REPRODUCED_LATE_PRIVATE_DECK_ERASES_REVEAL');
    } else {
      assert.equal(await library.getAttribute('aria-disabled'), 'true');
      await library.focus();
      await page.keyboard.press('Enter');
      assert.equal(await focus(library), true);
      assert.equal(pending.length, 1);
      await page.locator('#another').click();
      assert.match(await page.locator('#another').innerText(), /2\/2/);
      first.resolve(200);
      await waitStatus('曲绘已读好');
      assert.equal(await prompt.innerText(), originalAnswer);
      assert.match(await mode.innerText(), /演示/);
      assert.equal(imageReads, 0);
      assert.equal(await library.getAttribute('aria-disabled'), null);
      await library.focus();
      await page.keyboard.press('Enter');
      await page.waitForFunction(() => document.querySelector('#mode').textContent.startsWith('我的近期'));
      assert.equal(await focus(prompt), true);
      await page.waitForFunction(() => {
        const art = document.querySelector('#art');
        return art.currentSrc.includes('/301/') && art.complete && art.naturalWidth > 0 && !art.hidden;
      });
      assert.equal(imageReads, 1);
      assert.equal(pending.length, 1);
      await library.click(); // back to demo
      const second = await start(true);
      await choice.focus(); // navigation is not a guess; do not swap the controls under focus
      second.resolve(200);
      await waitStatus('曲绘已读好');
      assert.equal(await focus(choice), true);
      assert.match(await mode.innerText(), /演示/);
      await library.focus();
      await page.keyboard.press('Enter');
      await page.waitForFunction(() => document.querySelector('#mode').textContent.startsWith('我的近期'));
      assert.equal(await focus(prompt), true);
      await library.click();
      const third = await start(true);
      await choice.focus();
      third.resolve(401);
      await waitStatus('登录箱庭');
      assert.equal(await focus(choice), true);
      assert.equal(await page.locator('#library-login').isVisible(), true);
      assert.equal(pending.length, 3);
    }
    assert.deepEqual(unexpected, []);
    assert.deepEqual(errors, []);
    if (!old) console.log(name, width, 'KEEP_DEMO_REVEAL_AND_ROTATION/PENDING_KEYBOARD/401/EXPLICIT_SWITCH');
    await page.close();
  }
} finally { await browser.close(); }
