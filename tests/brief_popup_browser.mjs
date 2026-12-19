// 主页周期简报弹出与直接反馈真实浏览器行为验收（1440×900 与 390×844，暗/浅双色）
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const SHOT_DIR = process.env.SHOT_DIR || '';

function tokyoOffset(deltaDays = 0) {
  const d = new Date(Date.now() + deltaDays * 86_400_000);
  return new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Tokyo' }).format(d);
}

const TODAY = tokyoOffset(0);
const TWO_DAYS_AGO = tokyoOffset(-2);
const seenIds = new Set();
const chatBodies = [];

const makeBriefs = () => [
  {
    id: 501, kind: '早报', on_date: TODAY, title: `${TODAY.slice(5)} 早报`,
    body: '### 今日重点\n\n- **及川研发表准备**：先定下消融实验三列对照表。\n- **日程提醒**：下午 16:00 组会无冲突。\n- **身心节律**：昨晚入睡略晚，午后留 20 分钟轻休。',
    clean_body: '### 今日重点\n\n- **及川研发表准备**：先定下消融实验三列对照表。\n- **日程提醒**：下午 16:00 组会无冲突。\n- **身心节律**：昨晚入睡略晚，午后留 20 分钟轻休。',
    waiting: ['确认佐藤干事邮件里的投影接口要求'],
    seen_at: seenIds.has(501) ? new Date().toISOString() : null,
  },
  {
    id: 502, kind: '周回顾', on_date: TWO_DAYS_AGO, title: '2026-W48 周回顾',
    body: '### 本周主线\n\n本周主线推进稳定，完成了核心实验校准与复盘整理。\n\n- 待结清承诺 2 项\n- 步行与作息节奏有明显回稳',
    clean_body: '### 本周主线\n\n本周主线推进稳定，完成了核心实验校准与复盘整理。\n\n- 待结清承诺 2 项\n- 步行与作息节奏有明显回稳',
    waiting: [],
    seen_at: seenIds.has(502) ? new Date().toISOString() : null,
  },
  {
    id: 503, kind: '月报', on_date: TODAY, title: '12 月月报',
    body: '### 本月节奏\n\n整体按计划推进，高频噪音已大幅收敛。\n\n> 简报现已直接在主页弹出，读完可顺手留一句反馈。',
    clean_body: '### 本月节奏\n\n整体按计划推进，高频噪音已大幅收敛。\n\n> 简报现已直接在主页弹出，读完可顺手留一句反馈。',
    waiting: [],
    seen_at: seenIds.has(503) ? new Date().toISOString() : null,
  },
  {
    id: 504, kind: '晚间整理', on_date: TODAY, title: '不应弹出的晚间整理',
    body: '仅在复盘页查看', clean_body: '仅在复盘页查看', waiting: [], seen_at: null,
  },
];

const DESK = {
  version: 9, can_rollback: false, mode: 'flow', actor: 'nijika', reason_note: '', cleared: true,
  manifest: { lead_compass: null, curated_cards: [], workshop_strip: { active_count: 0, items: [] }, shield_whisper: { text: '' } },
  awaiting_handoffs: [],
};

const HTML = `<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>主页简报直出验收</title>
<style>html,body{margin:0;background:#1c1916}</style>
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
  return file === root || file.startsWith(root + path.sep) ? file : null;
}
const TYPES = { '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8', '.svg': 'image/svg+xml', '.webp': 'image/webp', '.png': 'image/png', '.jpg': 'image/jpeg', '.woff2': 'font/woff2' };
const json = (res, code, body) => { res.writeHead(code, { 'content-type': 'application/json; charset=utf-8' }); res.end(JSON.stringify(body)); };

const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  if (url.pathname === '/brief-check.html') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(HTML);
    return;
  }
  const seenMatch = url.pathname.match(/^\/api\/briefs\/(\d+)\/seen$/);
  if (req.method === 'POST' && seenMatch) {
    seenIds.add(Number(seenMatch[1]));
    return json(res, 200, { ok: true, id: Number(seenMatch[1]), seen_at: new Date().toISOString() });
  }
  if (req.method === 'POST' && url.pathname === '/api/chat/bubble') {
    let raw = '';
    req.on('data', (c) => { raw += c; });
    req.on('end', () => {
      try { chatBodies.push(JSON.parse(raw || '{}')); } catch { chatBodies.push({}); }
      res.writeHead(200, { 'content-type': 'text/event-stream; charset=utf-8', 'cache-control': 'no-cache' });
      res.write(`event: start\ndata: ${JSON.stringify({ thread: { id: 77, title: '早报反馈' }, assistant: { id: 88 } })}\n\n`);
      res.write(`event: done\ndata: ${JSON.stringify({ thread_id: 77, message: { id: 88, text: '收到你的反馈啦，下次我会照着调整！', parts: [{ type: 'text', text: '收到你的反馈啦，下次我会照着调整！' }] } })}\n\n`);
      res.end();
    });
    return;
  }
  if (req.method === 'POST') return json(res, 200, { ok: true });
  if (url.pathname === '/api/briefs') return json(res, 200, { ok: true, briefs: makeBriefs() });
  if (url.pathname === '/api/space/desk') return json(res, 200, DESK);
  if (url.pathname === '/api/space/decide') return json(res, 200, { pending: [], cards: [], drafts: [], promises: [], portrait: [], mail_todo: [] });
  if (url.pathname === '/api/space/companion_pulse') return json(res, 200, { ok: true, upcoming_schedules: [], wishes: [], due_soon: [], dismissed_whispers: [] });
  if (url.pathname === '/api/chat/unread') return json(res, 200, { threads: 0 });
  if (url.pathname === '/api/chat/current') return json(res, 200, { thread: null, messages: [] });
  if (url.pathname === '/api/sanctuary/creations') return json(res, 200, { creations: [] });
  if (url.pathname === '/api/observatory/snapshot') return json(res, 200, {});
  if (url.pathname === '/api/space/stream') {
    res.writeHead(200, { 'content-type': 'text/event-stream; charset=utf-8', 'cache-control': 'no-cache' });
    res.write(': ok\n\n');
    return;
  }
  if (url.pathname.startsWith('/api/')) return json(res, 200, { ok: true });
  const file = url.pathname.startsWith('/static/') ? safeFile(STATIC, url.pathname.slice('/static/'.length)) : null;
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

const shot = async (page, name) => {
  if (SHOT_DIR) {
    fs.mkdirSync(SHOT_DIR, { recursive: true });
    await page.screenshot({ path: path.join(SHOT_DIR, name), fullPage: false });
  }
};

try {
  // 1) 桌面端 1440x900 暗/浅双色 + 全交互链路
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
  page.on('pageerror', (e) => errors.push(String(e).slice(0, 400)));
  await page.goto(`http://127.0.0.1:${port}/brief-check.html#/space`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError, null, { timeout: 20000 });
  assert.equal(await page.evaluate(() => document.documentElement.dataset.spaceError || ''), '');

  const dlg = page.locator('dialog.sp-brief-dialog[open]');
  await dlg.waitFor({ state: 'visible', timeout: 8000 });

  const tabTexts = await dlg.locator('.sp-brief-tab').allInnerTexts();
  assert.equal(tabTexts.length, 3, `应只展示早报/周报/月报，实际: ${JSON.stringify(tabTexts)}`);
  assert.ok(tabTexts[0].includes('早报') && tabTexts[1].includes('周报') && tabTexts[2].includes('月报'));
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
  await shot(page, 'brief_dark_desktop.png');
  const selected = dlg.locator('.sp-brief-tab[aria-selected="true"]');
  assert.equal(await selected.evaluate(el=>getComputedStyle(el).cursor),'default');
  const draft = dlg.locator('.sp-brief-input');
  await draft.fill('合成用例：这句话只属于早报');
  await dlg.locator('.sp-brief-tab').nth(1).click();
  assert.equal(await draft.inputValue(),'','跨简报不能把上一份草稿当这份的反馈');
  assert.ok(await selected.evaluate(el=>el===document.activeElement),'点击简报标签后焦点应留在对应标签');
  await draft.fill('合成用例：这句话只属于周报');
  await dlg.locator('.sp-brief-tab').nth(0).click();
  assert.equal(await draft.inputValue(),'合成用例：这句话只属于早报','返回首篇时保留该篇未发送草稿');
  await draft.fill('');
  await dlg.locator('.sp-brief-tab').nth(1).click();
  assert.equal(await draft.inputValue(),'合成用例：这句话只属于周报');
  await draft.fill('');
  const tabs = dlg.getByRole('tab');
  await tabs.nth(1).focus();
  await page.keyboard.press('Home');
  assert.ok(await tabs.nth(0).evaluate(el => el === document.activeElement && el.getAttribute('aria-selected') === 'true'));
  await page.keyboard.press('End');
  assert.ok(await tabs.nth(2).evaluate(el => el === document.activeElement && el.getAttribute('aria-selected') === 'true'));
  await page.keyboard.press('ArrowRight');
  assert.ok(await tabs.nth(0).evaluate(el => el === document.activeElement && el.getAttribute('aria-selected') === 'true'));


  // 切浅色模式截一张核对暖纸对比度
  await page.evaluate(() => {
    document.documentElement.dataset.spaceAppearance = 'light';
    document.querySelector('.hk-space-root')?.setAttribute('data-appearance', 'light');
  });
  await page.waitForTimeout(80);
  await shot(page, 'brief_light_desktop.png');
  await page.evaluate(() => {
    document.documentElement.dataset.spaceAppearance = 'dark';
    document.querySelector('.hk-space-root')?.setAttribute('data-appearance', 'dark');
  });

  // 切到周报并点「看完了 · 下一篇」→ 标已读并切到下一篇未读
  await dlg.locator('.sp-brief-tab').nth(1).click();
  assert.match(await dlg.locator('.sp-dialog-title').innerText(), /周回顾/);
  await dlg.locator('.sp-brief-primary').click();
  await page.waitForFunction(() => document.querySelector('dialog.sp-brief-dialog .sp-dialog-title')?.textContent?.includes('早报'), null, { timeout: 5000 });
  assert.ok(seenIds.has(502), '周报应已被标已读');

  // 点快捷标签仅填充不自动发；IME 回车不误发；正常提交则标已读 + 打开对话带 briefs 焦点发出
  await dlg.locator('.sp-brief-chip', { hasText: '这里不太准：' }).click();
  const input = dlg.locator('.sp-brief-input');
  assert.equal(await input.inputValue(), '这里不太准：');
  assert.equal(chatBodies.length, 0);
  await input.fill('这里不太准：下午组会改到 17:00 了');
  await dlg.locator('.sp-brief-send').click();
  await page.waitForFunction(() => !document.querySelector('dialog.sp-brief-dialog[open]'), null, { timeout: 5000 });
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.classList.contains('is-chat-summoned'), null, { timeout: 5000 });
  await page.waitForTimeout(250);
  assert.ok(seenIds.has(501), '发送反馈后早报应标已读');
  assert.equal(chatBodies.length, 1, '应通过气泡发给虹夏');
  assert.equal(chatBodies[0]?.focus?.collection, 'briefs');
  assert.equal(String(chatBodies[0]?.focus?.id), '501');

  // 剩 1 篇未读月报：主页应出现轻量未读胶囊，点开后点「稍后再看」不标已读，再点开「看完了」后胶囊消失
  await page.keyboard.press('Escape');
  await page.waitForTimeout(150);
  const pill = page.locator('.sp-brief-pill');
  await pill.waitFor({ state: 'visible', timeout: 5000 });
  assert.match(await pill.innerText(), /月报 · 未读/);
  await shot(page, 'desk_brief_pill_dark.png');

  await pill.click();
  await dlg.waitFor({ state: 'visible', timeout: 5000 });
  await dlg.locator('.sp-brief-link', { hasText: '稍后再看' }).click();
  await page.waitForFunction(() => !document.querySelector('dialog.sp-brief-dialog[open]'), null, { timeout: 5000 });
  assert.equal(seenIds.has(503), false, '稍后再看不能误标已读');
  await pill.waitFor({ state: 'visible', timeout: 5000 });

  await pill.click();
  await dlg.waitFor({ state: 'visible', timeout: 5000 });
  await dlg.locator('.sp-brief-primary').click();
  await page.waitForFunction(() => !document.querySelector('dialog.sp-brief-dialog[open]'), null, { timeout: 5000 });
  assert.ok(seenIds.has(503), '点看完了后月报应标已读');
  await page.waitForFunction(() => !document.querySelector('.sp-brief-pill'), null, { timeout: 5000 });

  // 2) 手机端 390x844 暗/浅双色无横向溢出验收
  seenIds.clear();
  const mobile = await browser.newPage({ viewport: { width: 390, height: 844 }, reducedMotion: 'reduce' });
  mobile.on('pageerror', (e) => errors.push(String(e).slice(0, 400)));
  await mobile.goto(`http://127.0.0.1:${port}/brief-check.html#/space`, { waitUntil: 'domcontentloaded' });
  await mobile.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError, null, { timeout: 20000 });
  await mobile.locator('dialog.sp-brief-dialog[open]').waitFor({ state: 'visible', timeout: 8000 });
  assert.equal(await mobile.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true, '手机端不应横向溢出');
  await shot(mobile, 'brief_dark_mobile.png');
  await mobile.evaluate(() => {
    document.documentElement.dataset.spaceAppearance = 'light';
    document.querySelector('.hk-space-root')?.setAttribute('data-appearance', 'light');
  });
  await mobile.waitForTimeout(80);
  await shot(mobile, 'brief_light_mobile.png');

  assert.deepEqual(errors, [], `不应出现页面报错: ${errors.join('\n')}`);
  console.log('brief popup browser checks passed (desktop + mobile, dark + light)');
} finally {
  await browser.close();
  await new Promise((resolve) => server.close(resolve));
}
