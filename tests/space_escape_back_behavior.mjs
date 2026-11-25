// 按 Esc 退出到上一层（2026-11-14 需求说明：「我希望esc键可以退出到上一层」）。
// 夹具页把新空间真的画出来：台面 ↔ 整页对话 ↔ 听歌，菜单和右栏先收一层，打字时不换页。
// 用法：node tests/space_escape_back_behavior.mjs
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');

function loadChromium() {
  const tries = ['playwright-core', 'playwright'];
  const cache = path.join(process.env.HOME || '', '.bun/install/cache');
  if (fs.existsSync(cache)) {
    for (const d of fs.readdirSync(cache).filter((x) => /^playwright(-core)?@/.test(x)).sort().reverse()) {
      tries.push(path.join(cache, d));
    }
  }
  for (const t of tries) {
    try { return require(t).chromium; } catch { /* 下一个 */ }
  }
  throw new Error('找不到 playwright-core');
}

const HTML = `<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Esc 回到上一层</title>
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

const API = {
  '/api/auth/passkeys': { you: 'passkey:test', passkeys: [{ id: 1, name: '本机', created_at: '2026-11-01', last_used_at: null, sessions: 1 }] },
  '/api/butler': {
    config: { kind: 'openai', base_url: '', has_key: false, key_tail: '', model_deep: '', model_fast: '', enabled: false, ready: false },
    prefs: { schedule: false, tell_morning: false, daily_tokens: null },
    loop: false,
    runs: [],
    usage: null,
    chat_turns: [],
    chat_titles: [],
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
  '/api/music': {},
};

const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  if (url.pathname === '/hk-harness.html') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(HTML);
    return;
  }
  if (url.pathname.startsWith('/api/')) {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify(API[url.pathname] ?? {}));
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
const chrome = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
const browser = await loadChromium().launch({
  executablePath: fs.existsSync(chrome) ? chrome : undefined,
  headless: true,
});
const errors = [];

function attach(page) {
  page.on('pageerror', (e) => errors.push(String(e).slice(0, 400)));
}

async function boot(page, hash) {
  await page.goto(`http://127.0.0.1:${port}/hk-harness.html?fixture=1${hash}`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError, null, { timeout: 20000 });
  assert.equal(await page.evaluate(() => document.documentElement.dataset.spaceError || ''), '');
  await page.evaluate(() => localStorage.removeItem('hk.space.shortcuts.v1'));
}

const TABS = 'desk,music,talk,economy,review,projects,fleet,sanctuary,calendar,mail,gallery,atelier,cinema';

try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
  attach(page);
  await boot(page, '#/space');

  const snap = () => page.evaluate(() => {
    const root = document.querySelector('.hk-space-root');
    const music = document.querySelector('.spm-root');
    const right = document.querySelector('.spm-right');
    return {
      posture: root?.dataset.posture || '',
      board: root?.dataset.board || '',
      chat: Boolean(root?.classList.contains('is-chat-summoned')),
      mode: music?.getAttribute('data-mode') || '',
      right: Boolean(right && !right.hidden),
      menu: Boolean(document.querySelector('.spm-menu')),
      dialog: Boolean(document.querySelector('dialog[open]')),
      hash: location.hash,
      hist: history.length,
      sentinel: history.state?.sentinel || 0,
      vignette: document.querySelectorAll('.sp-bg-vignette').length,
      wallpaper: document.querySelectorAll('img.sp-bg-img').length,
      tabs: [...document.querySelectorAll('[data-posture-tab]')].map((t) => t.getAttribute('data-posture-tab')).join(','),
    };
  });

  async function go(id) {
    await page.locator(`[data-posture-tab="${id}"]`).click();
    await page.waitForFunction((want) => {
      const root = document.querySelector('.hk-space-root');
      if (['economy', 'mercari', 'ledger', 'projects', 'fleet'].includes(want)) return root?.dataset.board === want;
      return root?.dataset.posture === want;
    }, id, { timeout: 8000 });
  }

  const esc = () => page.keyboard.press('Escape');
  const blur = () => page.evaluate(() => { if (document.activeElement instanceof HTMLElement) document.activeElement.blur(); });

  let now = await snap();
  assert.equal(now.posture, 'desk');
  assert.equal(now.tabs, TABS);
  assert.equal(now.vignette, 1);
  assert.ok(now.wallpaper >= 1);
  assert.equal(now.hash, '#/space/desk');

  await page.evaluate(() => history.pushState({ sentinel: 1 }, ''));
  const histAt = (await snap()).hist;
  await esc();
  await page.waitForTimeout(80);
  now = await snap();
  assert.equal(now.posture, 'desk', '已经在台面时 Esc 不做事');
  assert.equal(now.hist, histAt);
  assert.equal(now.sentinel, 1);
  assert.equal(now.hash, '#/space/desk');

  await page.keyboard.press('3');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'talk');
  await page.waitForSelector('.ask-input');
  await blur();   // 新对话页一进来光标就在输入框里；输入框有焦点时 Esc 不换页（下面单独测），这里测的是没在打字时退回上一页
  await esc();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'desk');
  now = await snap();
  assert.equal(now.posture, 'desk');
  assert.equal(now.hash, '#/space/desk');
  // 按「3」切页会写一格历史（fcbd2df：切页写进地址栏，浏览器后退回上一页）；Esc 退回走 history.back()，不再多写。
  // history.length 后退时不会变小，所以这里比按「3」之前多一格
  assert.equal(now.hist, histAt + 1, '退回上一页不写浏览器历史');
  assert.equal(now.sentinel, 1);

  await go('music');
  await go('talk');
  await page.waitForSelector('.ask-input');
  await blur();   // 新对话页一进来光标就在输入框里；输入框有焦点时 Esc 不换页（下面单独测），这里测的是没在打字时退回上一页
  await esc();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'music');
  now = await snap();
  assert.equal(now.posture, 'music', '从听歌进整页对话，Esc 回到听歌而不是台面');
  assert.equal(now.hash, '#/space/music');   // 地址栏跟着当前页（fcbd2df）

  await page.locator('.sp-vinyl-pod button[aria-label="睡眠定时"]').click();
  await page.waitForSelector('.spm-menu');
  await esc();
  await page.waitForFunction(() => !document.querySelector('.spm-menu'));
  now = await snap();
  assert.equal(now.menu, false);
  assert.equal(now.posture, 'music', '菜单开着时第一次 Esc 只关菜单');

  await page.locator('.sp-vinyl-pod .sp-chip-btn', { hasText: '接下来' }).click();
  await page.waitForFunction(() => {
    const right = document.querySelector('.spm-right');
    return Boolean(right && !right.hidden);
  });
  await esc();
  await page.waitForFunction(() => {
    const right = document.querySelector('.spm-right');
    return Boolean(right && right.hidden);
  });
  now = await snap();
  assert.equal(now.right, false);
  assert.equal(now.posture, 'music', '右栏开着时第一次 Esc 只关右栏');
  assert.equal(now.mode, 'clean');
  await esc();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'desk');

  await go('music');
  await page.locator('.sp-chat-toggle').click();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.classList.contains('is-chat-summoned'));
  await page.waitForSelector('.sp-omni-input');
  await page.locator('.sp-omni-input').fill('还在说');
  await esc();
  await page.waitForFunction(() => !document.querySelector('.hk-space-root')?.classList.contains('is-chat-summoned'));
  now = await snap();
  assert.equal(now.chat, false);
  assert.equal(now.posture, 'music', '说话栏开着时第一次 Esc 只收起说话栏');
  await esc();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'desk');

  await go('talk');
  const typed = page.locator('.ask-input');
  await typed.click();
  await typed.fill('还没说完');
  await esc();
  await page.waitForTimeout(80);
  now = await snap();
  assert.equal(now.posture, 'talk', '正在打字时 Esc 不换页');
  assert.equal(await typed.inputValue(), '还没说完');
  await typed.fill('');
  await blur();
  await esc();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'desk');

  await go('talk');
  await page.evaluate(() => {
    const field = document.createElement('input');
    field.id = 'esc-guard-input';
    field.setAttribute('aria-label', '别的输入框');
    document.body.append(field);
    field.focus();
  });
  await esc();
  await page.waitForTimeout(80);
  assert.equal((await snap()).posture, 'talk', '焦点在输入框时 Esc 不换页');
  await page.evaluate(() => {
    const box = document.createElement('div');
    box.id = 'esc-guard-edit';
    box.contentEditable = 'true';
    box.textContent = '编辑';
    document.body.append(box);
    box.focus();
  });
  await esc();
  await page.waitForTimeout(80);
  assert.equal((await snap()).posture, 'talk', '正在编辑内容时 Esc 不换页');
  await page.evaluate(() => {
    document.getElementById('esc-guard-input')?.remove();
    document.getElementById('esc-guard-edit')?.remove();
  });
  await blur();
  await esc();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'desk');

  await go('talk');
  await page.locator('.sp-settings-link').click();
  await page.waitForSelector('dialog.sp-settings[open]');
  await esc();
  await page.waitForFunction(() => !document.querySelector('dialog[open]'));
  now = await snap();
  assert.equal(now.posture, 'talk', '设置开着时第一次 Esc 只关设置');
  assert.equal(now.dialog, false);
  await esc();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'desk');

  now = await snap();
  // 来回切了好几页、Esc 退了好几次，历史始终只比开头多一格：每次切页写一格、Esc 走后退，前面那格被下一次切页盖掉，不会越攒越多
  assert.equal(now.hist, histAt + 1);
  assert.equal(now.sentinel, 1);
  assert.equal(now.hash, '#/space/desk');
  assert.equal(now.tabs, TABS);
  assert.equal(now.vignette, 1);
  assert.ok(now.wallpaper >= 1);

  await go('music');
  await page.locator('.sp-vinyl-pod .sp-chip-btn', { hasText: '曲库' }).click();
  await page.waitForFunction(() => document.querySelector('.spm-root')?.getAttribute('data-mode') === 'library');
  if ((await snap()).right) {
    await esc();
    await page.waitForTimeout(150);
    now = await snap();
    assert.equal(now.mode, 'library');
    assert.equal(now.right, false);
    assert.equal(now.posture, 'music', '曲库里右栏开着时 Esc 先关右栏');
  }
  await esc();
  await page.waitForFunction(() => document.querySelector('.spm-root')?.getAttribute('data-mode') === 'clean');
  assert.equal((await snap()).posture, 'music', '曲库按 Esc 先回清爽，不离开听歌页');
  await page.waitForTimeout(400);
  await esc();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'desk');

  const direct = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
  attach(direct);
  await boot(direct, '#/space?posture=talk');
  await direct.waitForSelector('.ask-input');
  assert.equal(await direct.evaluate(() => document.querySelector('.hk-space-root')?.dataset.posture), 'talk');
  const directHash = await direct.evaluate(() => location.hash);
  await direct.keyboard.press('Escape');
  await direct.waitForTimeout(120);
  assert.equal(await direct.evaluate(() => document.querySelector('.hk-space-root')?.dataset.posture), 'talk', '直接打开整页对话、没有来处时 Esc 不回台面');
  assert.equal(await direct.evaluate(() => location.hash), directHash);
  await direct.close();

  async function openBackRow() {
    await page.locator('.sp-settings-link').click();
    await page.waitForSelector('dialog.sp-settings[open]');
    await page.waitForSelector('.sp-hk-panel .sp-hk-row', { timeout: 15000 });
    const tab = page.locator('dialog.sp-settings .subtabs > button', { hasText: '快捷键' });
    if (await tab.count()) await tab.click();
    const row = page.locator('.sp-hk-row', { hasText: '回到上一层' });
    await row.waitFor();
    return row;
  }

  await go('desk');
  let row = await openBackRow();
  assert.equal((await row.locator('.sp-hk-chord').innerText()).trim(), 'Esc');
  await row.locator('.sp-hk-chord').click();
  await page.waitForSelector('.sp-hk-chord.is-capturing');
  await page.keyboard.press('1');
  await page.waitForFunction(() => {
    const line = [...document.querySelectorAll('.sp-hk-row')].find((r) => r.textContent.includes('回到上一层'));
    const chord = line?.querySelector('.sp-hk-chord');
    return chord && !chord.classList.contains('is-capturing') && chord.textContent.trim() === 'Esc';
  });
  row = page.locator('.sp-hk-row', { hasText: '回到上一层' });
  await row.locator('.sp-hk-chord').click();
  await page.waitForSelector('.sp-hk-chord.is-capturing');
  await page.keyboard.press('b');
  await page.waitForFunction(() => {
    const line = [...document.querySelectorAll('.sp-hk-row')].find((r) => r.textContent.includes('回到上一层'));
    return line?.querySelector('.sp-hk-chord')?.textContent?.trim() === 'B';
  });
  await esc();
  await page.waitForFunction(() => !document.querySelector('dialog.sp-settings[open]'));
  assert.equal((await snap()).posture, 'desk');

  await go('talk');
  await blur();
  await esc();
  await page.waitForTimeout(80);
  assert.equal((await snap()).posture, 'talk', '改绑之后 Esc 不再负责退回上一页');
  await page.keyboard.press('b');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'desk');

  row = await openBackRow();
  await row.locator('button', { hasText: '默认' }).click();
  await page.waitForFunction(() => {
    const line = [...document.querySelectorAll('.sp-hk-row')].find((r) => r.textContent.includes('回到上一层'));
    return line?.querySelector('.sp-hk-chord')?.textContent?.trim() === 'Esc';
  });
  await esc();
  await page.waitForFunction(() => !document.querySelector('dialog[open]'));
  await go('talk');
  await blur();
  await esc();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'desk');

  now = await snap();
  assert.equal(now.tabs, TABS);
  assert.equal(now.vignette, 1);
  assert.ok(now.wallpaper >= 1);
  assert.equal(now.hash, '#/space/desk');
  assert.deepEqual(errors, []);
  console.log('ok escape back');
} finally {
  await browser.close();
  server.close();
}
