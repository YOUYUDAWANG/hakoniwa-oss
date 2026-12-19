import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { launchChromium } from './_playwright_helper.mjs';

const base = 'https://hakoniwa.example.com';
const url = base + '/static/lab/ephemeral/';
const baseline = process.argv.includes('--baseline');
const live = process.argv.includes('--live');
const browser = await launchChromium();
try {
  const page = await browser.newPage({ viewport: { width: 390, height: 830 } });
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  await page.route('**/*', async route => {
    const req = route.request();
    const u = new URL(req.url());
    if (u.origin !== base || req.method() !== 'GET') return route.abort();
    if (live) return route.continue();
    if (u.pathname === '/api/sanctuary/ephemeral') return route.fulfill({ status: 401, json: {} });
    const name = u.pathname.split('/').pop() || 'index.html';
    if (!['index.html','ephemeral.css','ephemeral.js','templates.js'].includes(name)) return route.abort();
    const contentType = name.endsWith('.js') ? 'text/javascript' : name.endsWith('.css') ? 'text/css' : 'text/html';
    return route.fulfill({ contentType, body: await readFile(new URL('../hakoniwa/static/lab/ephemeral/' + name, import.meta.url)) });
  });
  await page.goto(url);
  await page.locator('#stage-head').waitFor();
  const active = () => page.evaluate(() => document.activeElement?.id || document.activeElement?.dataset.slug || '');
  const first = page.locator('#active-list button').first();
  if (baseline) {
    await first.focus();
    assert.match(await active(), /^demo-/);
    await page.locator('#rail-toggle').click();
    assert.equal(await active(), 'rail-toggle');
    await page.keyboard.press('Escape');
    assert.equal(await page.locator('#rail-toggle').getAttribute('aria-expanded'), 'true');
    console.log('baseline: hidden chapter can get focus, opening fails to move focus, Escape leaves panel open');
  } else {
    assert.equal(await first.isVisible(), false);
    await first.evaluate(el => el.focus());
    assert.doesNotMatch(await active(), /^demo-/);
    await page.locator('#rail-toggle').focus();
    await page.keyboard.press('Enter');
    assert.equal(await active(), 'rail-close');
    assert.equal(await page.locator('#rail').getAttribute('aria-modal'), 'true');
    await page.keyboard.press('Shift+Tab');
    assert.match(await active(), /^demo-/);
    await page.keyboard.press('Tab');
    assert.equal(await active(), 'rail-close');
    await page.keyboard.press('Escape');
    assert.equal(await active(), 'rail-toggle');
    await page.keyboard.press('Enter');
    await page.keyboard.press('Tab');
    await page.keyboard.press('Tab');
    assert.equal(await active(), 'demo-oikawa-rehearsal-ribbon');
    await page.keyboard.press('Enter');
    assert.equal(await active(), 'stage-title');
    assert.equal(await page.locator('#rail-toggle').getAttribute('aria-expanded'), 'false');
    await page.locator('#rail-toggle').click();
    await page.locator('#rail-backdrop').click({ position: { x: 375, y: 350 } });
    assert.equal(await active(), 'rail-toggle');
    await page.locator('#rail-toggle').click();
    await page.setViewportSize({width:1280,height:830});
    await page.locator('#rail-backdrop').waitFor({state:'hidden'});
    await first.focus();
    assert.match(await active(), /^demo-/);
    assert.equal(await page.locator('#rail').getAttribute('role'), null);
    await page.keyboard.press('Escape');
    assert.match(await active(), /^demo-/);
    await page.setViewportSize({width:320,height:830});
    assert.equal(await first.isVisible(), false);
    await page.locator('#rail-toggle').focus();
    await page.keyboard.press('Enter');
    assert.equal(await active(), 'rail-close');
    console.log('320/390/1280: hidden rail is not focusable, keyboard & pointer dismissal restore focus, selection moves to stage, and resizing restores desktop navigation');
  }
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}
