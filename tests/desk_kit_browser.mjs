import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import http from 'node:http';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const cache = path.join(process.env.HOME, '.bun/install/cache');
const pkg = fs.readdirSync(cache).find((x) => x.startsWith('playwright-core@'));
if (!pkg) {
  console.log('skip: no playwright-core in bun cache');
  process.exit(0);
}
const { chromium } = require(path.join(cache, pkg));
const root = process.cwd();
const items = [{
  id: 1,
  slug: 'buy-today',
  title: '今天代买',
  kind: 'mini_tool',
  placement: 'desk',
  widget_type: 'checklist',
  widget_spec: {
    title: '今天代买',
    items: [
      { id: 'towel', label: '毛巾', qty: '2' },
      { id: 'soap', label: '香皂' },
      { id: 'plush', label: '娃娃' },
      { id: 'stand', label: '立牌' },
      { id: 'band', label: '橡胶手环' },
      { id: 'tee', label: '长袖' },
      { id: 'tap', label: '挂毯' },
    ],
  },
  version: 1,
}];
const kv = {};
const html = `<!doctype html><meta charset="utf-8">
<link rel="stylesheet" href="/static/space/space.css">
<link rel="stylesheet" href="/static/space/space-clear.css">
<style>html,body{margin:0;background:#32302b}.hk-space-root{min-height:100vh;color:#fff8ee}</style>
<div class="hk-space-root" id="app"></div>
<script type="module">
import {createDeskView} from '/static/space/desk-view.js';
const lead = {
  id: 'buy-day',
  title: '白金高轮',
  whyNow: '十二点到白金高轮。只收现金。要买：挂毯 1000、手环 3000、长袖 6000。共七件。',
};
document.querySelector('#app').append(createDeskView({
  deskState: { leadCompass: lead, curatedCards: [], workshopItems: [] },
  companionPulse: {},
}).root);
</script>`;

const server = http.createServer((req, res) => {
  const u = new URL(req.url, 'http://localhost');
  if (u.pathname === '/') {
    res.setHeader('Content-Type', 'text/html');
    return res.end(html);
  }
  if (u.pathname.startsWith('/api/')) {
    res.setHeader('Content-Type', 'application/json');
    if (u.pathname === '/api/sanctuary/creations') return res.end(JSON.stringify(items));
    const m = u.pathname.match(/^\/api\/sanctuary\/creations\/([^/]+)/);
    if (m) {
      if (u.pathname.includes('/kv/')) {
        let body = '';
        req.on('data', (d) => { body += d; });
        req.on('end', () => {
          const key = u.pathname.split('/').pop();
          kv[key] = JSON.parse(body).value;
          res.end(JSON.stringify({ ok: true }));
        });
        return;
      }
      if (u.pathname.endsWith('/kv')) return res.end(JSON.stringify({ data: kv }));
      return res.end(JSON.stringify(items[0]));
    }
    return res.end('{}');
  }
  const file = path.join(root, 'hakoniwa', u.pathname);
  if (!fs.existsSync(file)) {
    res.statusCode = 404;
    return res.end();
  }
  res.setHeader('Content-Type', file.endsWith('.js') ? 'text/javascript' : file.endsWith('.css') ? 'text/css' : 'application/octet-stream');
  res.end(fs.readFileSync(file));
});

await new Promise((r) => server.listen(0, '127.0.0.1', r));
const browser = await chromium.launch({
  executablePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  headless: true,
});
try {
  const page = await browser.newPage();
  const errors = [];
  page.on('pageerror', (e) => errors.push(String(e)));
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 900 });
    await page.goto(`http://127.0.0.1:${server.address().port}`);
    await page.locator('.sp-compass-why').first().waitFor();
    assert.equal(await page.locator('input[type="checkbox"]').count(), 0, 'checklist must not return to the desk');
    assert.equal(await page.locator('.sp-kit-widget').count(), 0, 'checklist widget must not mount on the desk');
    assert.equal(await page.locator('.sp-compass-card ul, .sp-compass-card ol').count(), 0);
    const lines = await page.locator('.sp-compass-why').allTextContents();
    assert.deepEqual(lines, [
      '十二点到白金高轮。',
      '只收现金。',
      '要买：挂毯 1000、手环 3000、长袖 6000。',
      '共七件。',
    ]);
    const paint = await page.locator('.sp-compass-why').first().evaluate((el) => {
      const s = getComputedStyle(el);
      const block = getComputedStyle(el.parentElement);
      return {
        bg: s.backgroundColor,
        blockBg: block.backgroundColor,
        blur: s.backdropFilter || s.webkitBackdropFilter || '',
        shadow: s.textShadow,
        display: s.display,
      };
    });
    assert.match(paint.bg, /^rgba?\(0,\s*0,\s*0,\s*0\)$|^transparent$/);
    assert.match(paint.blockBg, /^rgba?\(0,\s*0,\s*0,\s*0\)$|^transparent$/);
    assert.equal(paint.blur, 'none');
    assert.match(paint.shadow, /rgba\(0,\s*0,\s*0/);
    assert.equal(paint.display, 'block');
  }
  assert.deepEqual(errors, []);
  console.log('desk lead is one sentence per line and the checklist stays off the page');
} finally {
  await browser.close();
  server.close();
}
