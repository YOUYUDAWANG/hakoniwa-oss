import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { launchChromium } from './_playwright_helper.mjs';

const live = process.argv.includes('--live');
const baseline = process.argv.includes('--baseline');
const base = 'https://hakoniwa.example.com';
const url = base + '/static/lab/ephemeral/';
const assets = new Map([
  ['', 'index.html'], ['index.html', 'index.html'], ['ephemeral.js', 'ephemeral.js'],
  ['ephemeral.css', 'ephemeral.css'], ['templates.js', 'templates.js'],
]);
const contentType = (name) => name.endsWith('.js') ? 'text/javascript' : name.endsWith('.css') ? 'text/css' : 'text/html';
const browser = await launchChromium();
try {
  for (const width of [320, 390, 1280]) {
    const context = await browser.newContext({ viewport: { width, height: 830 } });
    const page = await context.newPage();
    const errors = [];
    const statuses = [];
    const nonReads = [];
    let nextStatus = 401;
    let reads = 0;
    let hold = null;
    page.on('pageerror', e => errors.push(e.message));
    page.on('response', response => {
      if (new URL(response.url()).pathname === '/api/sanctuary/ephemeral') statuses.push(response.status());
    });
    await context.route('**/*', async route => {
      const req = route.request();
      const u = new URL(req.url());
      if (req.method() !== 'GET') {
        if (u.origin === base && !/^\/api\/music\/sessions\//.test(u.pathname)) nonReads.push(req.method());
        return route.abort();
      }
      if (u.origin !== base) return route.abort();
      if (u.pathname === '/api/sanctuary/ephemeral') {
        reads++;
        if (live && reads === 1) return route.continue();
        if (hold) await hold;
        return route.fulfill({ status: nextStatus, json: nextStatus === 200 ? { active: [], archived: [] } : {} });
      }
      if (live && ['/api/space/bootstrap', '/api/auth/state'].includes(u.pathname)) return route.continue();
      if (u.pathname.startsWith('/api/')) return route.abort();
      if (live) return route.continue();
      const name = assets.get(u.pathname.replace('/static/lab/ephemeral/', ''));
      if (name) return route.fulfill({ contentType: contentType(name), body: await readFile(new URL('../hakoniwa/static/lab/ephemeral/' + name, import.meta.url)) });
      if (u.pathname === '/') return route.fulfill({ contentType:'text/html', body:'<h1>箱庭登录页占位</h1>' });
      return route.abort();
    });
    await page.goto(url);
    await page.locator('#stage-head').waitFor();
    assert.deepEqual(statuses, [401]);
    if (baseline) {
      assert.equal(await page.getByRole('link', { name: '登录箱庭', exact: true }).count(), 0);
      if(width < 860) assert.equal(await page.locator('#mode-pill').isVisible(), false);
      await page.locator('#retry-online').click();
      await page.getByText('当前尚未登录箱庭，继续使用本地演示态').waitFor();
      console.log(`${width}: old anonymous browser has no login action; ${width < 860 ? 'mobile status hidden' : 'desktop status exists'}`);
      await context.close();
      continue;
    }
    const signIn = page.getByRole('link', { name: '登录箱庭', exact: true });
    const notice = page.locator('#demo-note');
    assert.equal(await signIn.getAttribute('href'), '/');
    assert.equal(await signIn.getAttribute('target'), '_blank');
    assert.match(await notice.textContent(), /不会保存到箱庭/);
    const popupReady = page.waitForEvent('popup');
    await signIn.click();
    const popup = await popupReady;
    await popup.waitForLoadState('domcontentloaded');
    assert.equal(new URL(popup.url()).pathname, '/');
    if (live) await popup.getByRole('button', { name: '用通行密钥登录' }).waitFor();
    await popup.close();
    assert.equal(page.url(), url);
    if(width < 860) await page.locator('#rail-toggle').click();
    await page.locator('[data-slug="demo-vinyl-darkroom-tray"]').click();
    const frame = page.frameLocator('#instrument-frame');
    await frame.locator('.t-plate').first().click();
    const round = await frame.locator('#t-round').textContent();
    assert.match(round, /第 2/);
    nextStatus = 503;
    let release;
    hold = new Promise(resolve => { release = resolve; });
    await page.locator('#retry-online').click();
    await notice.getByText(/正在连接箱庭/).waitFor();
    await page.keyboard.press('Enter');
    assert.equal(await page.locator('#retry-online').getAttribute('aria-disabled'), 'true');
    release();
    hold = null;
    await notice.getByText(/连接暂时失败/).waitFor();
    assert.equal(await signIn.isVisible(), false);
    assert.equal(await frame.locator('#t-round').textContent(), round);
    assert.equal(await page.locator('#retry-online').evaluate(el => document.activeElement === el), true);
    nextStatus = 403;
    await page.locator('#retry-online').click();
    await notice.getByText(/当前账号无权/).waitFor();
    assert.equal(await signIn.isVisible(), false);
    assert.equal(await frame.locator('#t-round').textContent(), round);
    const noOverflow = await page.locator('#demo-note').evaluate(el => [...el.querySelectorAll('p,a,button')].filter(el => !el.hidden).every(el => el.getBoundingClientRect().right <= innerWidth && el.scrollWidth <= el.clientWidth + 1));
    assert.ok(noOverflow, 'demo notice fits the viewport');
    nextStatus = 200;
    await page.locator('#retry-online').click();
    await page.locator('#stage-empty').waitFor();
    assert.equal(await notice.isVisible(), false);
    assert.deepEqual(statuses, [401,503,403,200]);
    assert.deepEqual(nonReads, []);
    assert.deepEqual(errors, []);
    console.log(`${width}: shows actionable 401, no login on 503/403, preserves round & focus, separates online and demo (no writes)`);
    await context.close();
  }
} finally {
  await browser.close();
}
