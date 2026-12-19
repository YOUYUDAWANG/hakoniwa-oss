// 设置 → 快捷键：改邮箱键为 m，关掉设置后按 m 进邮箱；恢复默认。
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const SHOTS = process.env.SPACE_HK_SHOTS || '/tmp/hakoniwa-shortcut-shots';

const HTML = `<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>快捷键设置</title>
<link rel="stylesheet" href="/static/ui/tokens.css">
<link rel="stylesheet" href="/static/ui/components.css">
<link rel="stylesheet" href="/static/app.css">
<style>html,body{margin:0;background:#1c1916}</style>
<div id="toast-host" popover="manual"></div>
<div id="host"></div>
<script type="module">
  import spaceView from '/static/space/space-shell.js';
  try {
    await spaceView(document.getElementById('host'));
    document.documentElement.dataset.spaceReady = '1';
  } catch (err) {
    document.documentElement.dataset.spaceError = String(err && (err.stack || err));
  }
</script>`;

function safeFile(root, rel) {
  const file = path.resolve(root, rel);
  if (file !== root && !file.startsWith(root + path.sep)) return null;
  return file;
}

const TYPES = {
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.webp': 'image/webp',
  '.png': 'image/png',
  '.woff2': 'font/woff2',
};

const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  if (url.pathname === '/hk-harness.html') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(HTML);
    return;
  }
  // 设置页会打 API；夹具里给空壳。usage 必须是 null 或完整对象，不能写成 today: 数字。
  if (url.pathname.startsWith('/api/')) {
    const empty = {
      '/api/auth/passkeys': { you: 'passkey:test', passkeys: [{ id: 1, name: '本机', created_at: '2026-11-01', last_used_at: null, sessions: 1 }] },
      '/api/butler': {
        config: { kind: 'openai', base_url: '', has_key: false, key_tail: '', model_deep: '', model_fast: '', enabled: false, ready: false },
        prefs: { schedule: false, tell_morning: false, daily_tokens: null },
        loop: false,
        runs: [],
        usage: null,
      },
      '/api/keys': { keys: [], audit: [] },
      '/api/mail': { accounts: [], configured: false, client_id: '', has_secret: false, redirect_uri: 'http://127.0.0.1/cb', primary: null },
      '/api/quotas/keys': { keys: [] },
      '/api/understanding': { identity: [], feedback: {} },
      '/api/butler/notes': { notes: [] },
      '/api/backfill': { sources: [] },
      '/api/events': { sources: [], items: [] },
      '/api/attention/rules': { rules: [] },
      '/api/subscriptions': [],
    };
    const body = empty[url.pathname] || {};
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify(body));
    return;
  }
  let file = null;
  if (url.pathname.startsWith('/static/')) file = safeFile(STATIC, url.pathname.slice('/static/'.length));
  if (!file) { res.writeHead(404); res.end(); return; }
  fs.readFile(file, (err, data) => {
    if (err) { res.writeHead(404); res.end(); return; }
    res.writeHead(200, { 'content-type': TYPES[path.extname(file)] || 'application/octet-stream' });
    res.end(data);
  });
});

await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
const port = server.address().port;
fs.mkdirSync(SHOTS, { recursive: true });
const browser = await launchChromium();
const errors = [];
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
  page.on('pageerror', (e) => errors.push(String(e).slice(0, 400)));

  await page.goto(`http://127.0.0.1:${port}/hk-harness.html?fixture=1#/space`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError, null, { timeout: 20000 });
  assert.equal(await page.evaluate(() => document.documentElement.dataset.spaceError || ''), '');

  // 清掉上次残留
  await page.evaluate(() => localStorage.removeItem('hk.space.shortcuts.v1'));

  await page.locator('.sp-settings-link').click();
  await page.waitForSelector('dialog.sp-settings[open]', { timeout: 10000 });
  const tab = page.locator('dialog.sp-settings .subtabs > button', { hasText: '快捷键' });
  await tab.waitFor({ timeout: 8000 });
  await tab.click();
  await page.waitForSelector('.sp-hk-panel .sp-hk-row', { timeout: 8000 });

  // U42 / 浮层隔离：设置弹层开着时，顶栏连同主画布一并隐去，不在背后露字或撞手机右上关钮
  assert.equal(await page.evaluate(() => getComputedStyle(document.querySelector('.sp-topbar')).opacity), '0');

  // 旧退役姿态与已独立的 5 个消费 App 不再列进面板；核心页（画桌、成长、项目、日历）均在面板里可绑
  const rowLabels = await page.evaluate(() => [...document.querySelectorAll('.sp-hk-row .sp-hk-label')].map((n) => n.textContent.trim()));
  for (const gone of ['经济 · 煤炉（旧）', '经济 · 个人（旧）', '听歌', '邮箱', '看图', '放映厅', '阅读']) {
    assert.ok(!rowLabels.includes(gone), `「${gone}」不应列进主空间快捷键面板`);
  }
  for (const name of ['台面', '对话', '工坊', '日历', '经济', '项目', '复盘', '画桌', '机器', '成长']) {
    assert.ok(rowLabels.includes(name), `快捷键面板应包含页面「${name}」`);
  }

  const calRow = page.locator('.sp-hk-row', { hasText: '日历' });
  await calRow.locator('.sp-hk-chord').click();
  await page.waitForSelector('.sp-hk-chord.is-capturing', { timeout: 3000 });
  await page.keyboard.press('c');
  await page.waitForFunction(() => {
    const row = [...document.querySelectorAll('.sp-hk-row')].find((r) => r.textContent.includes('日历'));
    return row?.querySelector('.sp-hk-chord')?.textContent?.trim() === 'C';
  }, null, { timeout: 5000 });

  await page.screenshot({ path: path.join(SHOTS, 'shortcuts-panel.png') });

  // 关设置
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('dialog.sp-settings[open]'), null, { timeout: 5000 });

  // 顶栏日历应显示 C
  const calTab = page.locator('[data-posture-tab="calendar"]');
  assert.equal(await calTab.locator('kbd').textContent(), 'C');

  await page.evaluate(() => { if (document.activeElement instanceof HTMLElement) document.activeElement.blur(); });
  await page.keyboard.press('c');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'calendar', null, { timeout: 5000 });
  await page.locator('.sp-cal-posture').waitFor({ state: 'visible', timeout: 5000 });
  assert.equal(await page.locator('.sp-cal-posture').count(), 1);

  // 恢复默认：日历回到 4，c 不再切页
  await page.locator('.sp-settings-link').click();
  await page.waitForSelector('dialog.sp-settings[open]');
  const tab2 = page.locator('dialog.sp-settings .subtabs > button', { hasText: '快捷键' });
  if (await tab2.count()) await tab2.click();
  await page.waitForSelector('.sp-hk-foot .btn', { hasText: '全部恢复默认' });
  await page.locator('.sp-hk-foot .btn', { hasText: '全部恢复默认' }).click();
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('dialog.sp-settings[open]'));
  assert.equal(await calTab.locator('kbd').textContent(), '4');

  await page.locator('[data-posture-tab="desk"]').click();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'desk');
  await page.keyboard.press('c');
  await page.waitForTimeout(200);
  assert.equal(await page.evaluate(() => document.querySelector('.hk-space-root')?.dataset.posture), 'desk');

  // 全局搜索（Spotlight）：方向键上下挑结果、再按上退回输入态、Alt+→ 切分类
  await page.locator('.sp-topbar button[aria-label="搜索"]').click();
  await page.waitForSelector('dialog.sp-search-dialog[open]', { timeout: 5000 });
  assert.equal(await page.evaluate(() => getComputedStyle(document.querySelector('.sp-topbar')).opacity), '0');
  await page.waitForSelector('dialog.sp-search-dialog .sp-search-hit', { timeout: 5000 });
  await page.keyboard.press('ArrowDown');
  assert.equal(await page.evaluate(() => document.querySelectorAll('dialog.sp-search-dialog .sp-search-hit.is-kb-active').length), 1);
  await page.keyboard.press('ArrowUp');
  assert.equal(await page.evaluate(() => document.querySelectorAll('dialog.sp-search-dialog .sp-search-hit.is-kb-active').length), 0);
  await page.keyboard.press('Alt+ArrowRight');
  assert.equal(await page.evaluate(() => document.querySelector('dialog.sp-search-dialog .sp-filter-pills .sp-chip-btn.is-active')?.textContent?.trim() !== '全部'), true);
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('dialog.sp-search-dialog[open]'), null, { timeout: 5000 });

  assert.deepEqual(errors, []);
  console.log('ok shortcuts', JSON.stringify({ shots: SHOTS }));
} finally {
  await browser.close();
  server.close();
}
