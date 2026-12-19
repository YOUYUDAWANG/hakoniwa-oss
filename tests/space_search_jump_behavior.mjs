// 全局搜索直达页面、一键快捷动作（记一笔/记日程/写信/换壁纸）与启动台切页自动关闭回归测试
// 用法：node tests/space_search_jump_behavior.mjs
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const SAVE_SHOTS = process.env.SAVE_SHOTS === '1';

const HTML = `<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>全局搜索直达与快捷动作回归</title>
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
  '.jpg': 'image/jpeg',
  '.woff2': 'font/woff2',
};

const askedPrompts = [];
let cellarDelayMs = 0;

const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  if (url.pathname === '/search-jump-harness.html') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(HTML);
    return;
  }
  if ((url.pathname === '/api/chat/bubble' || /^\/api\/chat\/threads\/\d+\/messages/.test(url.pathname)) && req.method === 'POST') {
    let raw = '';
    req.on('data', (c) => { raw += c; });
    req.on('end', () => {
      try { askedPrompts.push(JSON.parse(raw)); } catch { askedPrompts.push({ raw }); }
      res.writeHead(200, { 'content-type': 'application/json' });
      res.end(JSON.stringify({ reply: '收到啦', thread_id: 1 }));
    });
    return;
  }
  if (url.pathname === '/api/space/cellar/search') {
    const reply = () => {
      res.writeHead(200, { 'content-type': 'application/json' });
      res.end(JSON.stringify({ items: [] }));
    };
    if (cellarDelayMs > 0) setTimeout(reply, cellarDelayMs);
    else reply();
    return;
  }
  if (url.pathname.startsWith('/api/music/stream')) {
    res.writeHead(204);
    res.end();
    return;
  }
  if (url.pathname.startsWith('/api/')) {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end('{}');
    return;
  }
  let file = null;
  if (url.pathname.startsWith('/static/')) file = safeFile(STATIC, url.pathname.slice('/static/'.length));
  if (!file || !fs.existsSync(file) || !fs.statSync(file).isFile()) { res.writeHead(404); res.end(); return; }
  res.writeHead(200, { 'content-type': TYPES[path.extname(file)] || 'application/octet-stream' });
  res.end(fs.readFileSync(file));
});

await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
const port = server.address().port;
const browser = await launchChromium();
const errors = [];

async function openSearch(page, viaShortcut = false) {
  if (viaShortcut) {
    await page.keyboard.press('Control+/');
  } else {
    await page.locator('.sp-topbar .sp-top-right [aria-label="搜索"]').click();
  }
  await page.waitForSelector('dialog.sp-search-dialog[open] .sp-search-input', { timeout: 5000 });
}

async function checkQuickRowLayout(page, label) {
  const m = await page.evaluate(() => {
    const dlg = document.querySelector('dialog.sp-search-dialog[open]');
    const row = dlg?.querySelector('.sp-search-quick-row');
    const btns = [...(row?.querySelectorAll('.sp-search-quick-btn') || [])];
    const rects = btns.map((b) => {
      const r = b.getBoundingClientRect();
      return { text: b.textContent.trim(), left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width, height: r.height };
    });
    const dlgRect = dlg?.getBoundingClientRect();
    return {
      labels: rects.map((r) => r.text),
      rects,
      rowScrollWidth: row?.scrollWidth || 0,
      rowClientWidth: row?.clientWidth || 0,
      dlgRight: dlgRect?.right || 0,
      vw: window.innerWidth,
      docOverflow: document.documentElement.scrollWidth - window.innerWidth,
    };
  });
  assert.deepEqual(m.labels, ['记一笔', '记日程', '换壁纸'], `${label}: 应显示 3 个核心快捷动作胶囊`);
  const topSet = new Set(m.rects.map((r) => Math.round(r.top / 2)));
  assert.equal(topSet.size, 1, `${label}: 快捷胶囊应单行排布不折行: ${JSON.stringify(m.rects)}`);
  assert.ok(m.rowScrollWidth <= m.rowClientWidth + 1, `${label}: 快捷胶囊行不应横向溢出 (${m.rowScrollWidth} > ${m.rowClientWidth})`);
  assert.ok(m.rects[m.rects.length - 1].right <= m.dlgRight + 1, `${label}: 末枚胶囊不应超出搜索框右边界`);
  assert.ok(m.docOverflow <= 1, `${label}: 整页不应横向溢出 (${m.docOverflow})`);
}

try {
  // ===== 桌面 1280×800 =====
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 }, reducedMotion: 'reduce' });
  page.on('pageerror', (e) => errors.push(`desktop: ${String(e).slice(0, 400)}`));

  await page.goto(`http://127.0.0.1:${port}/search-jump-harness.html?fixture=1#/space/desk`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError, null, { timeout: 20000 });
  assert.equal(await page.evaluate(() => document.documentElement.dataset.spaceError || ''), '');
  await page.waitForFunction(() => Boolean(document.querySelector('link[data-hk-space-clear-css]')?.sheet), null, { timeout: 10000 });

  // 1) 台面 Ctrl+/ 唤起搜索：空态显示 4 个快捷动作胶囊 + 今天的事，布局无溢出
  await openSearch(page, true);
  await checkQuickRowLayout(page, 'desktop-desk');
  if (SAVE_SHOTS) await page.screenshot({ path: '/tmp/hakoniwa-search-empty-desktop.png' });

  // 2) 切到复盘页点「记一笔」：原地拉起记账弹层，路由与姿态不变；Esc 关后仍留在复盘页
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('dialog.sp-search-dialog[open]'), null, { timeout: 5000 });
  await page.evaluate(() => { location.hash = '#/space/review'; });
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'review', null, { timeout: 10000 });

  await openSearch(page, false);
  await checkQuickRowLayout(page, 'desktop-review');
  await page.locator('dialog.sp-search-dialog[open] .sp-search-quick-btn', { hasText: '记一笔' }).click();
  await page.waitForFunction(() => {
    const dlg = document.querySelector('dialog.sp-dialog[open]');
    return Boolean(dlg && !dlg.classList.contains('sp-search-dialog') && /记一笔/.test(dlg.textContent));
  }, null, { timeout: 5000 });
  assert.equal(await page.evaluate(() => document.querySelector('.hk-space-root')?.dataset.posture), 'review', '点「记一笔」不应切走复盘页');
  assert.equal(await page.evaluate(() => location.hash), '#/space/review', '点「记一笔」不应改变路由');
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('dialog.sp-dialog[open]'), null, { timeout: 5000 });
  assert.equal(await page.evaluate(() => document.querySelector('.hk-space-root')?.dataset.posture), 'review', '关闭记账框后仍留在复盘页');
  assert.equal(await page.evaluate(() => location.hash), '#/space/review');

  // 3) 0ms 本地即时匹配「日历」并支持 ArrowDown + Enter 跳转（即使后端接口延迟 500ms）
  cellarDelayMs = 500;
  await openSearch(page, true);
  await page.locator('dialog.sp-search-dialog[open] .sp-search-input').fill('日历');
  const calJump = await page.evaluate(() => {
    const sec = document.querySelector('dialog.sp-search-dialog[open] .sp-search-section.is-local');
    return {
      hidden: sec?.hidden ?? true,
      label: sec?.querySelector('.sp-search-label')?.textContent?.trim() || '',
      hits: [...(sec?.querySelectorAll('.sp-search-hit.is-jump') || [])].map((b) => b.querySelector('strong')?.textContent?.trim()),
    };
  });
  assert.equal(calJump.hidden, false, '输入「日历」应 0ms 即时出现直达区');
  assert.equal(calJump.label, '直达');
  assert.equal(calJump.hits[0], '日历', `「日历」应排在直达首位，实测 ${JSON.stringify(calJump.hits)}`);
  if (SAVE_SHOTS) await page.screenshot({ path: '/tmp/hakoniwa-search-jump-desktop.png' });
  await page.keyboard.press('ArrowDown');
  assert.equal(await page.evaluate(() => document.querySelector('dialog.sp-search-dialog[open] .sp-search-hit.is-kb-active strong')?.textContent?.trim()), '日历');
  await page.keyboard.press('Enter');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'calendar', null, { timeout: 10000 });
  assert.equal(await page.evaluate(() => !document.querySelector('dialog.sp-search-dialog[open]')), true);

  // 4) 英文/拼音别名命中验证：econ / zhangdan / fupan / huazhuo / bizhi / shezhi / 记一笔（5 个消费 App 不再出现在直达目录）
  cellarDelayMs = 0;
  await openSearch(page, true);
  for (const [q, expectedTop] of [
    ['econ', '经济'],
    ['zhangdan', '经济'],
    ['fupan', '复盘'],
    ['huazhuo', '画桌'],
    ['bizhi', '换壁纸'],
    ['shezhi', '设置'],
    ['记一笔', '记一笔'],
  ]) {
    await page.locator('dialog.sp-search-dialog[open] .sp-search-input').fill(q);
    const first = await page.evaluate(() => document.querySelector('dialog.sp-search-dialog[open] .sp-search-section.is-local .sp-search-hit.is-jump strong')?.textContent?.trim() || '');
    assert.equal(first, expectedTop, `输入「${q}」首位直达应为「${expectedTop}」，实测「${first}」`);
  }
  // 输入 huazhuo 后 ArrowDown + Enter 跳到画桌
  await page.locator('dialog.sp-search-dialog[open] .sp-search-input').fill('huazhuo');
  await page.keyboard.press('ArrowDown');
  await page.keyboard.press('Enter');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'atelier', null, { timeout: 10000 });

  // 5) 快捷动作：记日程 -> 切到日历并打开新建日程表单；换壁纸 -> 打开独立壁纸选择器（绝不误伤换壁纸）
  await page.evaluate(() => { location.hash = '#/space/desk'; });
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'desk', null, { timeout: 10000 });

  await openSearch(page, false);
  await page.locator('dialog.sp-search-dialog[open] .sp-search-quick-btn', { hasText: '记日程' }).click();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'calendar', null, { timeout: 10000 });
  await page.waitForSelector('dialog.sp-cal-dialog[open] #sp-cal-event-form', { timeout: 5000 });
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('dialog.sp-dialog[open]'), null, { timeout: 5000 });

  await openSearch(page, false);
  await page.locator('dialog.sp-search-dialog[open] .sp-search-quick-btn', { hasText: '换壁纸' }).click();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'gallery', null, { timeout: 10000 });
  const wallTab=page.getByRole('tab',{name:'壁纸',exact:true});
  assert.equal(await wallTab.getAttribute('aria-selected'),'true','换壁纸 goes to the wallpaper category');
  // 直接访问已退役的 #/space/gallery 优雅回退至 desk
  await page.evaluate(()=>{location.hash='#/space/gallery';});
  await page.waitForFunction(()=>document.querySelector('.hk-space-root')?.dataset.posture==='desk');
  await openSearch(page);
  await page.locator('dialog.sp-search-dialog[open] .sp-search-quick-btn',{hasText:'换壁纸'}).click();
  await page.waitForFunction(()=>[...document.querySelectorAll('[role="tab"]')].some(el=>el.textContent==='壁纸'&&el.getAttribute('aria-selected')==='true'));

  // 6) 无选中结果时 Enter 只搜索；点「问她」才交给虹夏
  await page.locator('[data-posture-tab="desk"]').click();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'desk', null, { timeout: 10000 });
  const beforeAskCount = askedPrompts.length;
  await openSearch(page, true);
  await page.locator('dialog.sp-search-dialog[open] .sp-search-input').fill('今天晚饭吃什么呀');
  await page.waitForTimeout(250);
  assert.equal(await page.evaluate(() => document.querySelectorAll('dialog.sp-search-dialog[open] .sp-search-hit.is-kb-active').length), 0);
  await page.keyboard.press('Enter');
  const dlg = page.locator('dialog.sp-search-dialog[open]');
  await dlg.getByRole('button', { name: '问她' }).waitFor();
  assert.equal(askedPrompts.length, beforeAskCount, '未选中结果的回车不能发送消息');
  assert.equal(await page.locator('.hk-space-root.is-chat-summoned').count(), 0);
  await dlg.getByRole('button', { name: '问她' }).click();
  await page.waitForFunction(() => !document.querySelector('dialog.sp-search-dialog[open]'), null, { timeout: 5000 });
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.classList.contains('is-chat-summoned'), null, { timeout: 5000 });
  await page.waitForFunction((prompt) => {
    const dock = document.querySelector('.sp-omni-dock');
    const txt = dock?.textContent || '';
    const inp = dock?.querySelector('textarea, input')?.value || '';
    return txt.includes(prompt) || inp.includes(prompt);
  }, '今天晚饭吃什么呀', { timeout: 5000 });
  assert.ok(
    askedPrompts.length > beforeAskCount
      || await page.evaluate(() => (document.querySelector('.sp-omni-dock')?.textContent || '').includes('今天晚饭吃什么呀')),
    '点「问她」才发送给虹夏',
  );
  // 桌面端 .sp-chat-toggle 已隐去，按 Ctrl+K 收起说话栏
  await page.keyboard.press('Control+k');
  await page.waitForFunction(() => !document.querySelector('.hk-space-root')?.classList.contains('is-chat-summoned'), null, { timeout: 5000 });

  // 7) 启动台打开状态下触发 hashchange / switchPosture 自动关闭，无遮罩残留（桌面按 0 呼出启动台）
  await page.keyboard.press('0');
  await page.waitForSelector('.sp-launchpad.is-open:not([hidden])', { timeout: 5000 });
  await page.evaluate(() => { location.hash = '#/space/review'; });
  await page.waitForFunction(() => {
    const lp = document.querySelector('.sp-launchpad');
    return document.querySelector('.hk-space-root')?.dataset.posture === 'review' && Boolean(lp?.hidden) && !lp?.classList.contains('is-open');
  }, null, { timeout: 10000 });

  await page.keyboard.press('0');
  await page.waitForSelector('.sp-launchpad.is-open:not([hidden])', { timeout: 5000 });
  await page.evaluate(() => {
    window.dispatchEvent(new CustomEvent('hakoniwa:open-page', { detail: { page: 'economy' } }));
  });
  await page.waitForFunction(() => {
    const lp = document.querySelector('.sp-launchpad');
    return document.querySelector('.hk-space-root')?.dataset.posture === 'observatory' && Boolean(lp?.hidden) && !lp?.classList.contains('is-open');
  }, null, { timeout: 10000 });

  await page.close();

  // ===== 手机 390×844 =====
  const mobile = await browser.newPage({ viewport: { width: 390, height: 844 }, reducedMotion: 'reduce' });
  mobile.on('pageerror', (e) => errors.push(`mobile: ${String(e).slice(0, 400)}`));

  await mobile.goto(`http://127.0.0.1:${port}/search-jump-harness.html?fixture=1#/space/desk`, { waitUntil: 'domcontentloaded' });
  await mobile.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError, null, { timeout: 20000 });
  assert.equal(await mobile.evaluate(() => document.documentElement.dataset.spaceError || ''), '');
  await mobile.waitForFunction(() => Boolean(document.querySelector('link[data-hk-space-clear-css]')?.sheet), null, { timeout: 10000 });

  await openSearch(mobile, false);
  await checkQuickRowLayout(mobile, 'mobile-desk');
  if (SAVE_SHOTS) await mobile.screenshot({ path: '/tmp/hakoniwa-search-empty-mobile.png' });

  // 手机搜索输入「记一笔」原地弹出记账框，Esc 关后仍留在台面
  await mobile.locator('dialog.sp-search-dialog[open] .sp-search-input').fill('记一笔');
  await mobile.locator('dialog.sp-search-dialog[open] .sp-search-hit.is-jump', { hasText: '记一笔' }).click();
  await mobile.waitForFunction(() => {
    const dlg = document.querySelector('dialog.sp-dialog[open]');
    return Boolean(dlg && !dlg.classList.contains('sp-search-dialog') && /记一笔/.test(dlg.textContent));
  }, null, { timeout: 5000 });
  assert.equal(await mobile.evaluate(() => document.querySelector('.hk-space-root')?.dataset.posture), 'desk');
  await mobile.keyboard.press('Escape');
  await mobile.waitForFunction(() => !document.querySelector('dialog.sp-dialog[open]'), null, { timeout: 5000 });

  // 手机打开启动台后触发 hashchange 自动关闭
  await mobile.locator('.sp-more-nav-btn').click();
  await mobile.waitForSelector('.sp-launchpad.is-open:not([hidden])', { timeout: 5000 });
  await mobile.evaluate(() => { location.hash = '#/space/review'; });
  await mobile.waitForFunction(() => {
    const lp = document.querySelector('.sp-launchpad');
    return document.querySelector('.hk-space-root')?.dataset.posture === 'review' && Boolean(lp?.hidden) && !lp?.classList.contains('is-open');
  }, null, { timeout: 10000 });

  await openSearch(mobile, false);
  await checkQuickRowLayout(mobile, 'mobile-review');
  await mobile.close();

  assert.deepEqual(errors, []);
  console.log('search jump & quick actions ok');
} finally {
  await browser.close();
  await new Promise((resolve) => server.close(resolve));
}
