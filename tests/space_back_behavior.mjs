// 全局「回到上一层」：从台面进每一页，Esc 回到进来之前的那一页；打开的层先关。
// 用法：node tests/space_back_behavior.mjs
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');

const HTML = `<!doctype html>
<meta charset="utf-8">
<title>回到上一层</title>
<style>html,body{margin:0;background:#1c1916}</style>
<div id="toast-host" popover="manual"></div>
<div id="host"></div>
<script>
  localStorage.removeItem('hk.space.shortcuts.v1');
  localStorage.removeItem('hk.space.music.mode');
</script>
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

const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  if (url.pathname === '/back-harness.html') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(HTML);
    return;
  }
  if (url.pathname.startsWith('/api/')) {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify(API[url.pathname] || {}));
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
const browser = await launchChromium();
const errors = [];
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
  page.on('pageerror', (e) => errors.push(String(e).slice(0, 400)));
  await page.goto(`http://127.0.0.1:${port}/back-harness.html?fixture=1#/space`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError, null, { timeout: 20000 });
  assert.equal(await page.evaluate(() => document.documentElement.dataset.spaceError || ''), '');

  const where = () => page.evaluate(() => {
    const root = document.querySelector('.hk-space-root');
    const posture = root?.dataset.posture || '';
    const board = root?.dataset.board || '';
    return posture === 'observatory' ? board : posture;
  });
  const hashAndHistory = () => page.evaluate(() => ({ hash: location.hash, history: history.length }));
  async function go(id) {
    if (await page.locator(`[data-posture-tab="${id}"]`).isVisible()) await page.locator(`[data-posture-tab="${id}"]`).click();
    else { await page.locator('.sp-more-nav-btn').click(); await page.locator(`[data-launch="${id}"]`).click(); }   // 收在启动台里的页（2026-11-22）
    await page.waitForFunction((want) => {
      const root = document.querySelector('.hk-space-root');
      const posture = root?.dataset.posture || '';
      const board = root?.dataset.board || '';
      return (posture === 'observatory' ? board : posture) === want;
    }, id);
  }
  async function blurFields() {
    await page.evaluate(() => {
      const el = document.activeElement;
      if (!el || el === document.body) return;
      const tag = (el.tagName || '').toLowerCase();
      if (tag === 'input' || tag === 'textarea' || tag === 'select' || el.isContentEditable) el.blur();
    });
  }
  async function escBack() {
    await blurFields();
    await page.keyboard.press('Escape');
  }

  const tabs = await page.evaluate(() => [...document.querySelectorAll('.sp-posture-tab')].map((t) => t.getAttribute('aria-label')));
  assert.deepEqual(tabs, ['台面', '对话', '工坊', '日历', '经济', '项目', '复盘', '画桌', '机器', '成长']);
  assert.equal(await where(), 'desk');

  const origin = await hashAndHistory();
  assert.equal(origin.hash, '#/space/desk', '进来就把当前页写进地址');
  const pages = ['economy', 'review', 'projects', 'fleet', 'growth', 'talk', 'workshop', 'calendar', 'atelier'];
  for (const id of pages) {
    await go('desk');
    await go(id);
    if (id === 'talk') {
      await page.waitForSelector('.ask-input');
      await page.waitForTimeout(50);
      assert.notEqual(
        await page.evaluate(() => document.activeElement?.classList?.contains('ask-input') || false),
        true,
        '切进对话页不得自动把光标锁进输入框',
      );
    }
    await escBack();
    await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'desk');
    assert.equal(await where(), 'desk', id);
  }
  // 2026-11-15 起切页写进地址、记一步浏览器历史；Esc 退回的正好是上一步时走浏览器后退，历史不会越积越多
  const afterLoop = await hashAndHistory();
  assert.equal(afterLoop.hash, '#/space/desk', '每一页 Esc 回台面后地址也回到台面');
  assert.ok(afterLoop.history <= origin.history + 1, `Esc 退回走浏览器后退，不让历史越积越多：${origin.history} → ${afterLoop.history}`);

  await go('calendar');
  // 回归：按数字键 2 进对话时 preventDefault（避免 WKWebView 警报音），且不被输入框捕捉
  const prevented = await page.evaluate(() => {
    const ev = new KeyboardEvent('keydown', { key: '2', cancelable: true, bubbles: true });
    return window.dispatchEvent(ev) === false && ev.defaultPrevented;
  });
  assert.equal(prevented, true, '数字键切页应 preventDefault 避免 WKWebView 响铃');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'talk');
  await page.waitForSelector('.ask-input');
  await page.waitForTimeout(50);
  assert.notEqual(
    await page.evaluate(() => document.activeElement?.classList?.contains('ask-input') || false),
    true,
    '按 2 进入对话后不得自动抢焦点到输入框',
  );
  assert.equal(await page.locator('.ask-input').inputValue(), '', '按 2 进对话不得把字符漏打进输入框');
  await page.locator('.ask-input').click();
  await page.waitForFunction(() => document.activeElement?.classList?.contains('ask-input'));
  await page.keyboard.press('Escape');
  await page.waitForTimeout(150);
  assert.equal(await where(), 'talk', '整页对话的输入框有焦点时，第一下 Esc 只失焦不离开这一页');
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'calendar');
  assert.equal(await where(), 'calendar', '台面 → 日历 → 整页对话，失焦后再按 Esc 应回日历');
  await escBack();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'desk');

  // 回归：按 2 进对话后不点鼠标、不按 Esc，直接按 4 / 1 立刻跳出；用左右键进出也顺畅不被捕获
  await page.keyboard.press('2');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'talk');
  await page.waitForSelector('.ask-input');
  await page.waitForTimeout(50);
  await page.keyboard.press('4');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'calendar');
  await page.keyboard.press('1');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'desk');
  await page.keyboard.press('ArrowRight');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'talk');
  await page.keyboard.press('ArrowRight');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'workshop');
  await page.keyboard.press('ArrowRight');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'calendar');
  await page.keyboard.press('ArrowLeft');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'workshop');
  await page.keyboard.press('ArrowLeft');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'talk');
  await page.keyboard.press('ArrowLeft');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'desk');

  await go('economy');
  await go('projects');
  await escBack();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.board === 'economy');
  assert.equal(await where(), 'economy', '从项目退回应回经济，不是台面');
  await escBack();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'desk');

  const onDesk = await hashAndHistory();
  await page.keyboard.press('Escape');
  await page.waitForTimeout(150);
  assert.equal(await where(), 'desk');
  assert.deepEqual(await hashAndHistory(), onDesk);

  await go('economy');
  await page.evaluate(() => {
    const input = document.createElement('input');
    input.id = 'back-type-guard';
    input.setAttribute('aria-label', '打字时不跳页');
    document.querySelector('.sp-stage-main').append(input);
    input.focus();
  });
  await page.keyboard.insertText('还在写');
  await page.keyboard.press('Escape');
  await page.waitForTimeout(150);
  assert.equal(await where(), 'economy');
  assert.equal(await page.evaluate(() => document.getElementById('back-type-guard').value), '还在写');
  await page.evaluate(() => {
    const ce = document.createElement('div');
    ce.id = 'back-ce-guard';
    ce.contentEditable = 'true';
    document.querySelector('.sp-stage-main').append(ce);
    ce.focus();
  });
  await page.keyboard.press('Escape');
  await page.waitForTimeout(150);
  assert.equal(await where(), 'economy', '正在编辑时 Esc 不换页');
  await escBack();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'desk');

  await go('growth');
  await page.locator('.sp-sidechat-pill').click();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.classList.contains('is-chat-summoned'));
  await page.waitForFunction(() => document.activeElement?.classList?.contains('sp-omni-input'));
  await page.keyboard.insertText('这句话先别发出去');
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('.hk-space-root')?.classList.contains('is-chat-summoned'));
  assert.equal(await where(), 'growth', '说话栏开着时第一次 Esc 只收起说话栏');
  await escBack();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'desk');

  await go('calendar');
  await page.locator('.sp-settings-link').click();
  await page.waitForSelector('dialog.sp-settings[open]', { timeout: 10000 });
  await page.locator('dialog.sp-settings .subtabs > button', { hasText: '快捷键' }).click();
  await page.waitForSelector('.sp-hk-panel .sp-hk-row', { timeout: 15000 });
  const backRow = page.locator('.sp-hk-row', { hasText: '回到上一层' });
  assert.equal(await backRow.count(), 1);
  assert.equal((await backRow.locator('.sp-hk-chord').textContent()).trim(), 'Esc');
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('dialog.sp-settings[open]'));
  assert.equal(await where(), 'calendar', '设置开着时第一次 Esc 只关设置');
  await escBack();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'desk');

  await page.locator('.sp-settings-link').click();
  await page.waitForSelector('dialog.sp-settings[open]', { timeout: 10000 });
  await page.locator('dialog.sp-settings .subtabs > button', { hasText: '快捷键' }).click();
  await page.waitForSelector('.sp-hk-panel .sp-hk-row');
  const row = page.locator('.sp-hk-row', { hasText: '回到上一层' });
  await row.locator('.sp-hk-chord').click();
  await page.waitForSelector('.sp-hk-chord.is-capturing');
  await page.keyboard.press('u');
  await page.waitForFunction(() => {
    const found = [...document.querySelectorAll('.sp-hk-row')].find((r) => r.textContent.includes('回到上一层'));
    return found?.querySelector('.sp-hk-chord')?.textContent?.trim() === 'U';
  });
  await row.locator('.sp-hk-chord').click();
  await page.waitForSelector('.sp-hk-chord.is-capturing');
  await page.keyboard.press('1');
  await page.waitForFunction(() => {
    const found = [...document.querySelectorAll('.sp-hk-row')].find((r) => r.textContent.includes('回到上一层'));
    const chord = found?.querySelector('.sp-hk-chord');
    return chord && !chord.classList.contains('is-capturing') && chord.textContent.trim() === 'U';
  });
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('dialog.sp-settings[open]'));
  assert.equal(await where(), 'desk');

  await go('growth');
  await page.locator('.sp-sidechat-pill').click();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.classList.contains('is-chat-summoned'));
  await blurFields();
  await page.keyboard.press('Escape');
  await page.waitForTimeout(200);
  assert.equal(await page.evaluate(() => document.querySelector('.hk-space-root')?.classList.contains('is-chat-summoned')), true, '改绑之后 Esc 不再收起说话栏');
  assert.equal(await where(), 'growth');
  await page.keyboard.press('u');
  await page.waitForFunction(() => !document.querySelector('.hk-space-root')?.classList.contains('is-chat-summoned'));
  assert.equal(await where(), 'growth', '改绑后的键第一次只收起说话栏');
  await page.keyboard.press('u');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'desk');
  assert.equal(await page.evaluate(() => location.hash), '#/space/desk');

  // 2026-11-15 体验审查：切页不改地址，刷新掉回空台面、浏览器后退直接离开箱庭；从 #/space/calendar 进来再点经济，地址还停在日历。
  await go('economy');
  assert.equal(await page.evaluate(() => location.hash), '#/space/economy');
  await go('review');
  assert.equal(await page.evaluate(() => location.hash), '#/space/review');
  await page.goBack();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.board === 'economy');
  assert.equal(await page.evaluate(() => location.hash), '#/space/economy', '浏览器后退回上一页，不离开箱庭');
  await page.goForward();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'review');
  await blurFields();
  await page.keyboard.press('u');   // 上面把退一层改绑成了 u
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.board === 'economy');
  assert.equal(await page.evaluate(() => location.hash), '#/space/economy', '后退、前进以后 Esc 仍退回上一页');
  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError, null, { timeout: 20000 });
  assert.equal(await where(), 'economy', '刷新停在当前页，不掉回台面');
  await page.goto(`http://127.0.0.1:${port}/back-harness.html?fixture=1#/space/calendar`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'calendar' || document.documentElement.dataset.spaceError, null, { timeout: 20000 });
  assert.equal(await where(), 'calendar');
  await go('economy');
  assert.equal(await page.evaluate(() => location.hash), '#/space/economy', '从日历的地址进来再切页，地址跟着变');

  await page.evaluate(async () => {
    const { resetBindings } = await import('/static/space/space-shortcuts.js');
    resetBindings();
  });
  // 成长已独立为顶级启动台页：全屏下第一下 Esc 只退出全屏，非全屏无来处时留在当前页；从台面切进成长后按 Esc 退回台面。
  await page.goto(`http://127.0.0.1:${port}/back-harness.html?fixture=1&direct=growth#/space/growth`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError);
  assert.equal(await where(), 'growth');
  const before = await hashAndHistory();
  await page.locator('.sp-fullscreen-btn').click();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.classList.contains('is-fullscreen'));
  // 回归：全屏下打开并排小夏（历史抽屉展开 + 输入框聚焦），第一下 Esc 应一步收起整个并排栏且不退出全屏
  await page.locator('.sp-sidechat-pill').click();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.classList.contains('is-chat-summoned'));
  await page.waitForFunction(() => {
    const bubble = document.querySelector('.sp-omni-dock .sp-chat-bubble');
    return Boolean(bubble && !bubble.hidden);
  });
  await page.waitForFunction(() => document.activeElement?.classList?.contains('sp-omni-input'));
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('.hk-space-root')?.classList.contains('is-chat-summoned'), null, { timeout: 5000 });
  assert.equal(await page.evaluate(() => document.querySelector('.hk-space-root')?.classList.contains('is-fullscreen')), true, '全屏收起并排小夏后不应顺带退出全屏');
  assert.equal(await where(), 'growth', '全屏收起并排小夏后仍停在当前页');
  await escBack();
  await page.waitForFunction(() => !document.fullscreenElement && !document.querySelector('.hk-space-root')?.classList.contains('is-fullscreen'));
  assert.equal(await where(), 'growth', '全屏下第二下 Esc 才退出全屏');
  assert.deepEqual(await hashAndHistory(), before);
  await go('desk');
  await go('growth');
  await escBack();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'desk');
  assert.equal((await hashAndHistory()).hash, '#/space/desk', '从台面进入成长后按 Esc 退回台面');

  assert.deepEqual(errors, []);
  console.log('ok space back');
} finally {
  await browser.close();
  server.close();
}
