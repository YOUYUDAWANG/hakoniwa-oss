// 设置 → 管家与模型：四个模型框是能打字的下拉。点开列出网关的模型、点一行就填上、打字筛选、
// 列表里没有的名字照填的用、Esc 只收下拉不关设置、保存时带上选的值。
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const SHOTS = process.env.SPACE_COMBO_SHOTS || '/tmp/hakoniwa-model-combo-shots';

function loadChromium() {
  const tries = ['playwright-core', 'playwright'];
  const cache = path.join(process.env.HOME || '', '.bun/install/cache');
  if (fs.existsSync(cache)) {
    for (const d of fs.readdirSync(cache).filter((x) => /^playwright(-core)?@/.test(x)).sort().reverse()) {
      tries.push(path.join(cache, d));
    }
  }
  for (const t of tries) {
    try { return require(t).chromium; } catch { /* next */ }
  }
  throw new Error('找不到 playwright-core');
}

const HTML = `<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>模型下拉</title>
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

const MODELS = ['claude-fable-5-2', 'claude-opus-5-5', 'claude-sonnet-5-5', 'gpt-5.5', 'gpt-5.5-mini', 'grok-5', 'gemini-3-pro', 'gpt-image-2.6', 'flux-pro', 'deepseek-v4', 'qwen-max', 'kimi-k3', 'glm-5', 'doubao-pro', 'minimax-h3'];
const saved = [];

const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  if (url.pathname === '/hk-harness.html') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(HTML);
    return;
  }
  // 设置页会打 API；夹具里给空壳。usage 必须是 null 或完整对象，不能写成 today: 数字。
  if (url.pathname === '/api/butler/models') {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ models: MODELS }));
    return;
  }
  if (url.pathname === '/api/butler/config' && req.method === 'POST') {
    let raw = '';
    req.on('data', (d) => { raw += d; });
    req.on('end', () => { saved.push(JSON.parse(raw || '{}')); res.writeHead(200, { 'content-type': 'application/json' }); res.end('{"ok":true}'); });
    return;
  }
  if (url.pathname.startsWith('/api/')) {
    const empty = {
      '/api/auth/passkeys': { you: 'passkey:test', passkeys: [{ id: 1, name: '本机', created_at: '2026-11-01', last_used_at: null, sessions: 1 }] },
      '/api/butler/config': {
        config: { kind: 'openai', base_url: 'https://gw.test/v1', has_key: true, key_tail: '1234', model_deep: 'gpt-5.5', model_fast: '', model_chat: 'glm-5', model_image: 'gpt-image-2.6', enabled: true, ready: true },
        prefs: { schedule: false, tell_morning: false, daily_tokens: null },
        loop: false,
        schedule_plan: [],
      },
      '/api/butler': {
        config: { kind: 'openai', base_url: 'https://gw.test/v1', has_key: true, key_tail: '1234', model_deep: 'gpt-5.5', model_fast: '', model_chat: 'glm-5', model_image: 'gpt-image-2.6', enabled: true, ready: true },
        prefs: { schedule: false, tell_morning: false, daily_tokens: null },
        loop: false,
        runs: [],
        usage: null,
      },
      '/api/routines': { mine: [], builtin: [] },
      '/api/keys': { keys: [], audit: [] },
      '/api/mail': { imap_providers: [{ id: 'imap', label: 'IMAP', how: '' }], accounts: [], configured: false, client_id: '', has_secret: false, redirect_uri: 'http://127.0.0.1/cb', primary: null },
      '/api/quotas/keys': { keys: [], sources: [] },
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
const chrome = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
fs.mkdirSync(SHOTS, { recursive: true });
const browser = await loadChromium().launch({
  executablePath: fs.existsSync(chrome) ? chrome : undefined,
  headless: true,
});
const errors = [];
const field = (page, name) => page.locator(`dialog.sp-settings input[name="${name}"]`);
const openPop = (page) => page.locator('.ui-combo-pop:popover-open');
async function run(viewport, tag) {
  const page = await browser.newPage({ viewport, reducedMotion: 'reduce' });
  const base = saved.length;
  page.on('pageerror', (e) => errors.push(String(e).slice(0, 400)));
  await page.goto(`http://127.0.0.1:${port}/hk-harness.html?fixture=1#/space`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError, null, { timeout: 20000 });
  assert.equal(await page.evaluate(() => document.documentElement.dataset.spaceError || ''), '');
  await page.evaluate(() => document.querySelector('.sp-settings-link')?.click());
  await page.waitForSelector('dialog.sp-settings[open]', { timeout: 10000 });
  const tab = page.locator('dialog.sp-settings .subtabs > button', { hasText: '模型与定时' });
  if (await tab.count()) await tab.first().click();
  await field(page, 'model_chat').waitFor({ timeout: 15000 });
  await page.screenshot({ path: path.join(SHOTS, `${tag}-closed.png`) });

  // 点开：列出全部，已选的那行打勾；「留空」那一项在最前
  await field(page, 'model_chat').click();
  await openPop(page).waitFor({ timeout: 3000 });
  const texts = await openPop(page).locator('.ui-combo-item').allTextContents();
  assert.deepEqual(texts, ['用默认挡位', ...MODELS]);
  assert.equal(await openPop(page).locator('.ui-combo-item[aria-selected="true"]').textContent(), 'glm-5');
  // 已选的在列表靠后：点开时要滚到它，不能停在最上面
  const sel = await openPop(page).locator('.ui-combo-item[aria-selected="true"]').boundingBox();
  const listBox = await openPop(page).locator('.ui-combo-list').boundingBox();
  assert.ok(sel.y >= listBox.y - 1 && sel.y + sel.height <= listBox.y + listBox.height + 1, '点开时没滚到已选的那一行');
  // 浮层贴着输入框、没被弹层的滚动区裁掉、整张都在屏幕里
  const box = await openPop(page).boundingBox();
  const inp = await field(page, 'model_chat').boundingBox();
  assert.ok(box.height > 150, `下拉太矮：${box.height}`);
  assert.ok(Math.abs(box.x - inp.x) < 2 || box.x + box.width <= viewport.width, '下拉没对齐输入框');
  assert.ok(box.y >= 0 && box.y + box.height <= viewport.height + 1, '下拉超出屏幕');
  await page.screenshot({ path: path.join(SHOTS, `${tag}-open.png`) });

  // 点一行就填上并收起
  await openPop(page).locator('.ui-combo-item', { hasText: 'grok-5' }).click();
  assert.equal(await field(page, 'model_chat').inputValue(), 'grok-5');
  assert.equal(await openPop(page).count(), 0);

  // 打字筛选，方向键加回车选
  await field(page, 'model_deep').click();
  await field(page, 'model_deep').fill('opus');
  assert.deepEqual(await openPop(page).locator('.ui-combo-item').allTextContents(), ['claude-opus-5-5']);
  await page.keyboard.press('Enter');
  assert.equal(await field(page, 'model_deep').inputValue(), 'claude-opus-5-5');
  assert.equal(saved.length, base, '展开着按回车不该提交表单');

  // 列表里没有的名字：提示照填的用；Esc 只收下拉，设置还开着，填的字还在
  await field(page, 'model_fast').click();
  await field(page, 'model_fast').fill('my-own-model');
  assert.match(await openPop(page).locator('.ui-combo-note').textContent(), /照你填的用/);
  await page.screenshot({ path: path.join(SHOTS, `${tag}-typed.png`) });
  await page.keyboard.press('Escape');
  assert.equal(await openPop(page).count(), 0);
  assert.equal(await page.locator('dialog.sp-settings[open]').count(), 1, 'Esc 把设置也关了');
  assert.equal(await field(page, 'model_fast').inputValue(), 'my-own-model');

  // 生图框分两组，生图模型在前；选「未选择」就清空
  await page.locator('dialog.sp-settings .ui-combo:has(input[name="model_image"]) .ui-combo-toggle').click();
  await openPop(page).waitFor({ timeout: 3000 });
  assert.deepEqual(await openPop(page).locator('.ui-combo-group').allTextContents(), ['生图模型', '其他模型']);
  assert.deepEqual((await openPop(page).locator('.ui-combo-item').allTextContents()).slice(0, 3), ['未选择', 'gpt-image-2.6', 'flux-pro']);
  await page.screenshot({ path: path.join(SHOTS, `${tag}-image.png`) });
  await openPop(page).locator('.ui-combo-item', { hasText: '未选择' }).click();
  assert.equal(await field(page, 'model_image').inputValue(), '');

  // 点别处收起
  await field(page, 'model_chat').click();
  await openPop(page).waitFor({ timeout: 3000 });
  await page.locator('dialog.sp-settings .sp-dialog-title').click();
  assert.equal(await openPop(page).count(), 0);

  // 保存：带上选的和填的
  const before = saved.length;
  await page.locator('dialog.sp-settings button[type="submit"]', { hasText: '保存配置' }).click();
  for (let i = 0; i < 50 && saved.length === before; i += 1) await page.waitForTimeout(50);
  const got = saved.at(-1);
  assert.equal(got.model_chat, 'grok-5');
  assert.equal(got.model_deep, 'claude-opus-5-5');
  assert.equal(got.model_fast, 'my-own-model');
  assert.equal(got.model_image, '');
  await page.close();
}
try {
  await run({ width: 1440, height: 900 }, 'desktop');
  await run({ width: 390, height: 844 }, 'phone');
  assert.deepEqual(errors, []);
  console.log('ok model combo', JSON.stringify({ shots: SHOTS }));
} finally {
  await browser.close();
  server.close();
}
