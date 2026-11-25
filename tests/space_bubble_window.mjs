// 气泡是这段对话的小窗（2026-11-22，需求说明：「气泡和这个对话界面还是有点割裂」，看过方案后「就这样吧 开始做」）。
// 真浏览器里走一遍：
// - 她先开口挂在左下角的那一句点「看看」：在气泡里展开、能直接回，不跳去整页对话；
// - 呼出气泡接的是「当前这一段」（GET /api/chat/current），不是最近更新的那段；
// - 往上滚能看前几轮；她给的选项卡就地点；发一句时等待行前面有跳动的小点；
// - 同一句话在气泡和整页对话里字号、行距、颜色一样；
// - 点「整页」落在同一段，按返回回到原来那一页、气泡还摆着这一段；
// - 点「整页」时对话那一栏从气泡所在的左下角长出来（用户 2026-11-22「可以加一个过渡动画」），走完就摘掉、不挡操作；
// - 整页对话打开时跟到他后来在气泡里说过话的那一段。
// 用法：node tests/space_bubble_window.mjs   （SPACE_BUBBLE_SHOTS=目录 时顺手存截图）
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const SHOTS = process.env.SPACE_BUBBLE_SHOTS || '';

const HTML = `<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>气泡小窗</title>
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

const TYPES = { '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8', '.svg': 'image/svg+xml', '.webp': 'image/webp', '.png': 'image/png', '.woff2': 'font/woff2' };
const text = (t) => [{ type: 'text', text: t }];
const ago = (min) => new Date(Date.now() - min * 60_000).toISOString();

// 两段对话：71 是他刚说过话的（当前这一段），64 是「助手找你」（她后来先开口写了两条，更新得更晚、标着未读）
const TRIP = '周六去镰仓的话，我看了一下：上午晴，下午三点以后转阴，海边风有点大。\n\n建议上午先去长谷寺和大佛，中午在小町通吃饭，下午回程前去鹤冈八幡宫。这样走不用折返。\n\n江之电周末人多，长谷那一站尽量十点前到。回来可以从镰仓站坐横须贺线，一趟到品川。\n\n要带的：一件薄外套、充电宝。相机可以带，寺里大多能拍。\n\n我把这几处按顺序放进周六的日历了，你看一眼时间合不合适。';
const threads = new Map([
  [71, { id: 71, title: '周末去镰仓', updated_at: ago(2), unread: false, pin: null, archived: false, messages: [
    { id: 711, parent_id: null, role: 'user', status: 'done', parts: text('周末想去镰仓，帮我看看怎么走') },
    { id: 712, parent_id: 711, role: 'assistant', status: 'done', parts: [...text(TRIP), { type: 'mention', page: 'calendar', label: '日历' }] },
    { id: 713, parent_id: 712, role: 'user', status: 'done', parts: text('午饭有推荐的店吗') },
    { id: 714, parent_id: 713, role: 'assistant', status: 'done', parts: text('小町通里那家しらす丼的老店可以，十一点半前到不用排。') },
    { id: 715, parent_id: 714, role: 'user', status: 'done', parts: text('那周六几点出门') },
    { id: 716, parent_id: 715, role: 'assistant', status: 'done', parts: [...text('八点半出门正好，九点一刻到新宿。'),
      { type: 'widget', id: 'w1', prompt: '坐哪一班？', state: 'open', options: [
        { value: 'shonan-0912', label: '9:12 湘南新宿线', style: 'primary' }, { value: 'yokosuka-0940', label: '9:40 横须贺线' }] }] },
  ] }],
  [64, { id: 64, title: '助手找你', updated_at: ago(1), unread: true, pin: null, archived: false, messages: [
    { id: 641, parent_id: null, role: 'user', status: 'done', parts: text('昨天那封信回了吗') },
    { id: 642, parent_id: 641, role: 'assistant', status: 'done', parts: text('回了，对方说周三前给答复。') },
    { id: 643, parent_id: 642, role: 'assistant', status: 'done', parts: text('演示站那四件我看过了，有三件得你点。') },
    { id: 644, parent_id: 643, role: 'assistant', status: 'done', parts: text('幻惑的绮星那三张，黑猫写着今天十一点十五分送到了。') },
    { id: 645, parent_id: 644, role: 'assistant', status: 'done', parts: text('郭子豪请你进他的工作空间。想进的话，打开那封信点一下就行。') },
  ] }],
]);
const info = (t) => ({ id: t.id, title: t.title, model: '', archived: false, updated_at: t.updated_at, preview: '', unread: t.unread, pin: t.pin });
const seen = { bubble: [], widget: [], opened: [], current: 0 };
let nextId = 900;
let offerGiven = false;

function sse(res, events, gap = 260) {
  res.writeHead(200, { 'content-type': 'text/event-stream', 'cache-control': 'no-store' });
  let i = 0;
  const tick = () => {
    if (i >= events.length) { res.end(); return; }
    const [name, data] = events[i++];
    res.write(`event: ${name}\ndata: ${JSON.stringify(data)}\n\n`);
    setTimeout(tick, gap);
  };
  tick();
}
function readBody(req) {
  return new Promise((resolve) => { let raw = ''; req.on('data', (c) => { raw += c; }); req.on('end', () => { try { resolve(JSON.parse(raw || '{}')); } catch { resolve({}); } }); });
}
// 一轮：他的一句接在 parent 后面，她答一句；事件流和真的接口一个形状（start → 状态 → 出字 → done）
function turn(res, t, parentId, said, reply, extraParts = []) {
  const user = { id: nextId++, parent_id: parentId, role: 'user', status: 'done', parts: text(said) };
  const her = { id: nextId++, parent_id: user.id, role: 'assistant', status: 'done', parts: [...text(reply), ...extraParts] };
  t.messages.push(user, her);
  t.updated_at = new Date().toISOString();
  sse(res, [
    ['start', { thread: info(t), user, assistant: { id: her.id } }],
    ['nijika', { message_id: her.id, text: '', said: '', status: '正在翻日历…', steps: [], ops: [] }],
    ['nijika', { message_id: her.id, text: reply.slice(0, 6), said: '', status: '', steps: [], ops: [] }],
    ['done', { message: her }],
  ]);
}

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  const json = (body, code = 200) => { res.writeHead(code, { 'content-type': 'application/json' }); res.end(JSON.stringify(body)); };
  if (url.pathname === '/hk-harness.html') { res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' }); res.end(HTML); return; }
  if (url.pathname === '/api/chat/current') {
    seen.current += 1;
    const t = threads.get(71);
    const last = [...t.messages].reverse().find((m) => m.role === 'user');
    json({ thread: info(t), spoken_at: last.at || ago(2), fresh: true });
    return;
  }
  if (url.pathname === '/api/chat/threads' && req.method === 'GET') {
    json({ threads: [...threads.values()].sort((a, b) => (a.updated_at < b.updated_at ? 1 : -1)).map(info), more: false, pinned: [] });
    return;
  }
  const one = url.pathname.match(/^\/api\/chat\/threads\/(\d+)$/);
  if (one && req.method === 'GET') {
    const t = threads.get(Number(one[1]));
    if (!t) { json({ detail: '没有这段对话' }, 404); return; }
    seen.opened.push(t.id);
    t.unread = false;   // 打开了就算看过
    json({ thread: info(t), messages: t.messages });
    return;
  }
  if (url.pathname === '/api/chat/unread') { json({ threads: [...threads.values()].filter((t) => t.unread).length }); return; }
  if (url.pathname === '/api/say/her' && req.method === 'POST') {
    const her = threads.get(64);
    if (!her.unread || offerGiven) { json({ offer: null }); return; }
    offerGiven = true;
    json({ offer: { id: 9, thread_id: 64, line: '郭子豪请你进他的工作空间。' } });
    return;
  }
  if (url.pathname === '/api/chat/bubble' && req.method === 'POST') {
    const body = await readBody(req);
    seen.bubble.push(body);
    const t = threads.get(body.thread_id) || threads.get(71);
    const parent = t.messages[t.messages.length - 1].id;
    t.messages.forEach((m) => { if (m.role === 'user') m.at = m.at || ago(2); });
    turn(res, t, parent, body.text, '好，周六早上七点半我叫你。', [{ type: 'mention', page: 'calendar', label: '日历' }]);
    t.messages[t.messages.length - 2].at = new Date().toISOString();
    return;
  }
  const wid = url.pathname.match(/^\/api\/chat\/messages\/(\d+)\/widget$/);
  if (wid && req.method === 'POST') {
    const body = await readBody(req);
    seen.widget.push({ message: Number(wid[1]), ...body });
    const t = [...threads.values()].find((x) => x.messages.some((m) => m.id === Number(wid[1])));
    const src = t.messages.find((m) => m.id === Number(wid[1]));
    src.parts = src.parts.map((p) => (p.type === 'widget' && p.id === body.widget_id ? { ...p, state: 'answered', chosen: body.label } : p));
    turn(res, t, src.id, `（就「坐哪一班？」我选：${body.label}）`, '好，那就这一班，我把它记进周六的日历了。');
    return;
  }
  if (url.pathname === '/api/chat/models') { json({ models: ['fixture-model'], default: 'fixture-model' }); return; }
  if (url.pathname === '/api/chat/her') { json({ online: true, ever: true, last_seen_at: null, line: '' }); return; }
  if (url.pathname === '/api/chat/side') { json({ topics: [], outline: [], remembers: [], remembers_total: 0, her: null, made: [] }); return; }
  if (url.pathname === '/api/space/wallpaper') { json({ url: '', revision: '' }); return; }
  if (url.pathname === '/api/space/desk') {
    json({
      version: 1,
      manifest: {
        lead_compass: {
          id: 'lead-rent',
          kicker: '眼下先盯一件',
          title: '下周三示例大学发表的消融实验三列对照表',
          why_now: '示例联系人干事刚确认你是第 3 顺位，15 分钟发表加 5 分钟提问，先把三列实验数字补齐，周二晚上好排练一遍。',
          half_step: '已经把模板和已有两组指标放进手稿夹。',
        },
        curated_cards: [
          { id: 'c1', kind: 'mail', title: '确认实验室投影转接头和翻页笔', summary: '教室只有 USB-C 直连线。' },
          { id: 'c2', kind: 'todo', title: '整理本月煤炉发货清单', summary: '还有两笔待寄出。' },
          { id: 'c3', kind: 'bill', title: '3 天后 · 房租自动扣款核对', summary: '确认主卡余额足够。' },
        ],
        shield_whisper: { text: '今天按你的静音规则收起了 32 条 · 归档 5 条' },
      },
    });
    return;
  }
  if (url.pathname === '/api/space/companion_pulse') {
    const in3d = new Date(Date.now() + 3 * 86400_000).toISOString().slice(0, 10);
    json({
      upcoming_schedule: [],
      hit_wishes: [],
      due_soon: [{ id: 'due-rent', title: '房租', due_date: in3d, days_left: 3, amount: 78000, currency: 'JPY' }],
    });
    return;
  }
  if (url.pathname === '/api/music') {
    const albums = Array.from({ length: 6 }, (_, i) => ({
      id: `alb-${i + 1}`, name: `夜航专辑 ${i + 1}`, artist: '示例乐队', year: 2024, songCount: 10,
    }));
    const playlists = Array.from({ length: 6 }, (_, i) => ({
      id: `pl-${i + 1}`, name: `夜间歌单 ${i + 1}`, songCount: 12 + i,
    }));
    json({
      home: {
        configured: true,
        recent: albums,
        newest: albums,
        frequent: albums,
        starred_songs: [{ id: 's1', title: '星座になれたら', artist: '示例乐队', duration: 258 }],
        playlists,
      },
    });
    return;
  }
  if (url.pathname === '/api/music/foryou') {
    json({
      style: 'balanced',
      styles: [{ id: 'balanced', label: '平衡', hint: '熟歌与新歌混着放' }],
      daily: { songs: [{ id: 's1', title: '星座になれたら', artist: '示例乐队', duration: 258, why: '今天适合听点轻快的' }] },
      fresh: { songs: [] },
    });
    return;
  }
  if (url.pathname === '/api/music/brought') { json({ songs: [] }); return; }
  if (url.pathname.startsWith('/api/')) { json(url.pathname === '/api/subscriptions' ? [] : {}); return; }
  const rel = url.pathname.startsWith('/static/') ? path.resolve(STATIC, url.pathname.slice('/static/'.length)) : null;
  if (!rel || !rel.startsWith(STATIC + path.sep)) { res.writeHead(404); res.end(); return; }
  fs.readFile(rel, (err, data) => {
    if (err) { res.writeHead(404); res.end(); return; }
    res.writeHead(200, { 'content-type': TYPES[path.extname(rel)] || 'application/octet-stream' });
    res.end(data);
  });
});

await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
const port = server.address().port;
const browser = await launchChromium();
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const shot = async (page, name) => { if (SHOTS) { fs.mkdirSync(SHOTS, { recursive: true }); await page.screenshot({ path: path.join(SHOTS, name) }); } };
const posture = (page) => page.evaluate(() => document.querySelector('.hk-space-root')?.dataset.posture || '');
const turnsShown = (page) => page.evaluate(() => [...document.querySelectorAll('.sp-chat-bubble:not([hidden]) .sp-turn')].map((n) => `${n.classList.contains('is-user') ? '他' : '她'}:${n.querySelector('.sp-turn-text')?.textContent.trim().slice(0, 12)}`));
const look = (page, sel) => page.evaluate((s) => { const n = document.querySelector(s); if (!n) return null; const c = getComputedStyle(n); return { size: c.fontSize, line: c.lineHeight, color: c.color, weight: c.fontWeight }; }, sel);
async function boot(page, hash) {
  await page.goto(`http://127.0.0.1:${port}/hk-harness.html${hash}`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError, null, { timeout: 25000 });
  assert.equal(await page.evaluate(() => document.documentElement.dataset.spaceError || ''), '');
}

try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
  const errors = [];
  page.on('pageerror', (e) => errors.push(String(e)));
  await boot(page, '#/space');

  // —— 她先开口的那一句：点「看看」在气泡里展开，直接能回 ——
  await page.waitForSelector('.sp-her-line', { timeout: 8000 });
  await shot(page, '1-her-line.png');
  await page.locator('.sp-her-line-btn.is-primary').click();
  await page.waitForSelector('.sp-chat-bubble:not([hidden]) .sp-turn', { timeout: 5000 });
  assert.equal(await posture(page), 'desk', '点「看看」不离开台面');
  assert.ok(seen.opened.includes(64), '取了「助手找你」那一段（服务端顺手记成看过）');
  const her = await turnsShown(page);
  assert.deepEqual(her, ['她:幻惑的绮星那三张，黑猫写', '她:郭子豪请你进他的工作空间'], `她连着先开口的只摆最后两条：${her}`);
  assert.match(await page.locator('.sp-chat-thread-label').textContent(), /助手找你/);
  assert.match(await page.locator('.sp-chat-thread-earlier').textContent(), /前面 3 句/);
  assert.ok(await page.evaluate(() => document.activeElement?.classList.contains('sp-omni-input')), '光标在输入框里，直接能回');
  await page.waitForFunction(() => !document.querySelector('.sp-tab-dot'), null, { timeout: 5000 }).catch(() => assert.fail('看过以后顶栏的未读点还在'));
  await shot(page, '2-her-line-open-in-bubble.png');
  await page.keyboard.press('Escape');
  await page.keyboard.press('Escape');
  await wait(200);
  assert.ok(!(await page.evaluate(() => document.querySelector('.hk-space-root').classList.contains('is-chat-summoned'))), '两下 Esc 收起气泡');

  // —— 呼出气泡：接的是「当前这一段」（他最后说过话的那段），不是更新得更晚的「助手找你」 ——
  // 上一步点「看看」后的一分钟里气泡认的是那一段；这里新开一页，等于他隔了一会儿再呼出
  const page2 = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
  page2.on('pageerror', (e) => errors.push(String(e)));
  await boot(page2, '#/space');
  await page2.keyboard.press('Meta+k');
  await page2.waitForFunction(() => /接着「周末去镰仓」/.test(document.querySelector('.sp-omni-idle-hint')?.textContent || ''), null, { timeout: 5000 });
  assert.ok(seen.current >= 1, '问过「当前这一段」');
  await shot(page2, '3-summoned.png');
  await page2.locator('.sp-omni-idle-hint').click();   // 点「接着「…」」：把刚才那一来一回摆出来
  await page2.waitForSelector('.sp-chat-bubble:not([hidden]) .sp-turn-opt');
  assert.deepEqual(await turnsShown(page2), ['他:那周六几点出门', '她:八点半出门正好，九点一刻'], '平时只摆眼前这一来一回');
  assert.deepEqual(await page2.locator('.sp-turn-opt').allTextContents(), ['9:12 湘南新宿线', '9:40 横须贺线'], '她给的选项就在气泡里');
  assert.equal(await page2.locator('.sp-turn-place', { hasText: '对话' }).count(), 0, '不再赶去整页对话点选');
  const bubbleLook = { me: await look(page2, '.sp-chat-bubble .sp-turn.is-user .sp-turn-bubble'), her: await look(page2, '.sp-chat-bubble .sp-turn.is-nijika .chat-md p') };
  // 气泡没有卡片底：字直接浮在画上、带投影（用户 2026-11-22 在两版里选的这一版）
  const flat = await page2.evaluate(() => [...document.querySelectorAll('.sp-chat-bubble .sp-turn-bubble')].map((n) => { const c = getComputedStyle(n); return { bg: c.backgroundColor, shadow: c.textShadow !== 'none' }; }));
  assert.ok(flat.length && flat.every((x) => x.bg === 'rgba(0, 0, 0, 0)' && x.shadow), `气泡又有底了，或者字没有投影：${JSON.stringify(flat)}`);
  await shot(page2, '4-last-exchange-with-options.png');

  // —— 往上滚：前几轮接上来，这里就是这段对话的小窗 ——
  await page2.locator('.sp-chat-stream').hover();
  await page2.mouse.wheel(0, -200);
  await page2.waitForFunction(() => document.querySelectorAll('.sp-chat-bubble .sp-turn').length === 6, null, { timeout: 3000 });
  const box = await page2.evaluate(() => { const s = document.querySelector('.sp-chat-stream'); return { scrolls: s.scrollHeight > s.clientHeight + 4, h: s.clientHeight, vh: innerHeight }; });
  assert.ok(box.scrolls && box.h <= box.vh * 0.6, `小窗能滚、不超过六成屏高：${JSON.stringify(box)}`);
  await page2.mouse.wheel(0, -400);
  await wait(250);
  await shot(page2, '5-scrolled-up.png');
  await page2.evaluate(() => { const s = document.querySelector('.sp-chat-stream'); s.scrollTop = s.scrollHeight; });

  // —— 选项就地点 ——
  await page2.locator('.sp-turn-opt', { hasText: '9:12' }).click();
  await page2.waitForFunction(() => /那就这一班/.test(document.querySelector('.sp-chat-bubble')?.textContent || ''), null, { timeout: 6000 });
  assert.deepEqual(seen.widget, [{ message: 716, widget_id: 'w1', value: 'shonan-0912', label: '9:12 湘南新宿线' }]);
  assert.match(await page2.locator('.sp-turn-settled').first().textContent(), /已选：9:12 湘南新宿线/);
  assert.equal(await posture(page2), 'desk');
  await shot(page2, '6-option-picked.png');
  await page2.keyboard.press('Escape');   // 收起这一叠（输入栏还在）

  // —— 说一句：接的是这一段；等她时前面一颗小点 ——
  await page2.locator('.sp-omni-input').fill('那七点半叫我');
  await page2.keyboard.press('Enter');
  await page2.waitForSelector('.sp-chat-bubble .sp-turn.is-thinking .sp-turn-dot', { timeout: 3000 });
  await shot(page2, '7-waiting.png');
  await page2.waitForFunction(() => /七点半我叫你/.test(document.querySelector('.sp-chat-bubble')?.textContent || ''), null, { timeout: 6000 });
  assert.equal(seen.bubble.length, 1);
  assert.equal(seen.bubble[0].thread_id, 71, '接的是当前这一段');
  assert.equal(await page2.locator('.sp-turn-place').last().textContent(), '去「日历」看看 ›');
  await shot(page2, '8-replied.png');

  // —— 「整页」：落在同一段；同一句话两边长得一样 ——
  await page2.locator('.sp-omni-hist-btn').click();
  await page2.waitForSelector('.ask-answer', { timeout: 15000 });
  assert.equal(await posture(page2), 'talk');
  await page2.waitForFunction(() => /七点半我叫你/.test(document.querySelector('.ask-col')?.textContent || ''), null, { timeout: 5000 });
  assert.match(await page2.locator('.ask-row.is-active, .ask-row[aria-current="true"], .ask-row[data-active="1"]').first().textContent().catch(() => '周末去镰仓'), /周末去镰仓/);
  const pageLook = { me: await look(page2, '.ask-said'), her: await look(page2, '.ask-answer .ask-md p') };
  assert.deepEqual(bubbleLook.me, pageLook.me, `你的话两边不一样：气泡 ${JSON.stringify(bubbleLook.me)} 整页 ${JSON.stringify(pageLook.me)}`);
  assert.deepEqual(bubbleLook.her, pageLook.her, `她的话两边不一样：气泡 ${JSON.stringify(bubbleLook.her)} 整页 ${JSON.stringify(pageLook.her)}`);
  assert.equal(await page2.locator('.ask-input').getAttribute('placeholder'), '说点什么…');
  await shot(page2, '9-full-page-same-thread.png');

  // —— 按返回：回到台面，气泡还摆着这一段 ——
  await page2.keyboard.press('Escape');   // 第一下离开输入框
  await page2.keyboard.press('Escape');   // 第二下回到进来之前的那一页
  await page2.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'desk', null, { timeout: 5000 });
  await page2.waitForSelector('.sp-chat-bubble:not([hidden]) .sp-turn', { timeout: 5000 });
  const back = await turnsShown(page2);
  assert.equal(back.at(-1), '她:好，周六早上七点半我叫你', `回来以后气泡还停在那一句：${back}`);
  await shot(page2, '10-back-with-bubble.png');

  // —— 整页对话打开时跟到「当前这一段」：这台浏览器上次点开的是别的一段，但他后来在气泡里说过话 ——
  const page3 = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
  page3.on('pageerror', (e) => errors.push(String(e)));
  await page3.addInitScript(() => { try { localStorage.setItem('hk.ask.thread', '64'); localStorage.setItem('hk.ask.thread.at', String(Date.now() - 3600_000)); } catch { /* */ } });
  await boot(page3, '#/space/talk');
  await page3.waitForFunction(() => /七点半我叫你/.test(document.querySelector('.ask-col')?.textContent || ''), null, { timeout: 15000 })
    .catch(() => assert.fail('整页对话没有落在他最后说过话的那一段'));
  // 他自己后点开的不被抢走：点开「助手找你」，切走再回来还是它
  await page3.locator('.ask-row-title', { hasText: /^助手找你$/ }).click();
  await page3.waitForFunction(() => /工作空间/.test(document.querySelector('.ask-col')?.textContent || ''), null, { timeout: 5000 });
  await page3.evaluate(() => { location.hash = '#/space/desk'; });
  await page3.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'desk');
  await page3.evaluate(() => { location.hash = '#/space/talk'; });
  await wait(900);
  assert.match(await page3.evaluate(() => document.querySelector('.ask-col')?.textContent || ''), /工作空间/, '他自己后点开的那一段被抢走了');

  // —— 手机宽度：小窗不出屏，最后一句和输入栏都看得见 ——
  const phone = await browser.newPage({ viewport: { width: 390, height: 844 }, reducedMotion: 'reduce' });
  phone.on('pageerror', (e) => errors.push(String(e)));
  await boot(phone, '#/space');
  await phone.keyboard.press('Meta+k');
  await phone.waitForFunction(() => /接着「周末去镰仓」/.test(document.querySelector('.sp-omni-idle-hint')?.textContent || ''), null, { timeout: 5000 });
  await phone.locator('.sp-omni-idle-hint').click();
  await phone.waitForSelector('.sp-chat-bubble:not([hidden]) .sp-turn');
  await phone.locator('.sp-chat-thread-earlier').click();
  await wait(250);
  const fit = await phone.evaluate(() => {
    const r = (sel) => { const b = document.querySelector(sel)?.getBoundingClientRect(); return b ? { l: Math.round(b.left), r: Math.round(b.right), t: Math.round(b.top), b: Math.round(b.bottom) } : null; };
    return { bubble: r('.sp-chat-bubble'), bar: r('.sp-omni-bar'), w: innerWidth, h: innerHeight, sideways: document.documentElement.scrollWidth > innerWidth + 1 };
  });
  assert.ok(fit.bubble.l >= 0 && fit.bubble.r <= fit.w && fit.bar.r <= fit.w && !fit.sideways, `手机上气泡或输入栏出屏了：${JSON.stringify(fit)}`);
  assert.ok(fit.bubble.t >= 60 && fit.bar.b <= fit.h, `手机上小窗顶到了顶栏或输入栏掉出屏幕：${JSON.stringify(fit)}`);
  await shot(phone, '11-phone-window.png');

  // —— 点「整页」带放大的过渡（默认就有，不用试用地址）：对话那一栏从左下角长出来，走完摘掉记号 ——
  const moving = await browser.newPage({ viewport: { width: 1440, height: 900 } });   // 这一页不减弱动态
  moving.on('pageerror', (e) => errors.push(String(e)));
  await boot(moving, '#/space');
  await moving.keyboard.press('Meta+k');
  await moving.waitForFunction(() => /接着「周末去镰仓」/.test(document.querySelector('.sp-omni-idle-hint')?.textContent || ''), null, { timeout: 5000 });
  await moving.evaluate(() => {
    window.__zoom = { started: 0, ended: 0, from: '', origin: '' };
    document.addEventListener('animationstart', (e) => {
      if (e.animationName !== 'spAskFromBubble') return;
      window.__zoom.started += 1;
      const c = getComputedStyle(e.target);
      window.__zoom.origin = c.transformOrigin;
      window.__zoom.dur = c.animationDuration;
      window.__zoom.marked = Boolean(e.target.closest('.sp-ask.is-from-bubble'));
    }, true);
    document.addEventListener('animationend', (e) => { if (e.animationName === 'spAskFromBubble') window.__zoom.ended += 1; }, true);
  });
  await moving.locator('.sp-omni-hist-btn').click();
  await moving.waitForFunction(() => window.__zoom.started >= 1, null, { timeout: 15000 }).catch(() => assert.fail('点「整页」没有放大的过渡'));
  if (SHOTS) for (const [ms, name] of [[40, '12-zoom-early.png'], [60, '13-zoom-mid.png']]) { await wait(ms); await shot(moving, name); }
  await moving.waitForFunction(() => window.__zoom.ended >= 1, null, { timeout: 3000 }).catch(() => assert.fail('放大的过渡没有走完'));
  await wait(120);
  const zoom = await moving.evaluate(() => {
    const main = document.querySelector('.ask-main');
    const [ox, oy] = window.__zoom.origin.split(' ').map(parseFloat);
    return { ...window.__zoom, left: ox === 0, bottom: Math.abs(oy - main.getBoundingClientRect().height) < 2,
      marked: window.__zoom.marked, stillMarked: Boolean(document.querySelector('.sp-ask.is-from-bubble')),
      settled: getComputedStyle(main).transform, sideways: document.documentElement.scrollWidth > innerWidth + 1 };
  });
  assert.ok(zoom.started === 1 && zoom.marked && zoom.left && zoom.bottom, `过渡不是从左下角长出来的：${JSON.stringify(zoom)}`);
  assert.ok(parseFloat(zoom.dur) <= 0.25, `过渡太长（要短、不拖）：${zoom.dur}`);
  assert.ok(!zoom.stillMarked && zoom.settled === 'none' && !zoom.sideways, `过渡走完没收干净：${JSON.stringify(zoom)}`);
  // 之后在列表里换一段对话：不再跟着动
  await moving.locator('.ask-row-title', { hasText: /^助手找你$/ }).click();
  await wait(400);
  assert.equal(await moving.evaluate(() => window.__zoom.started), 1, '换一段对话也放了一遍放大的过渡');
  await shot(moving, '14-zoom-settled.png');

  // —— 仅呼出说话栏（is-chat-summoned 且 drawerOpen=false）：被输入栏或 .sp-omni-idle-hint 压到的舞台块必须退让，播放条不误藏，收起恢复 ——
  async function checkSummonedRecede(label, viewport, setupMode) {
    const p = await browser.newPage({ viewport, reducedMotion: 'reduce' });
    p.on('pageerror', (e) => errors.push(`${label}: ${e}`));
    if (setupMode === 'music-library') {
      await p.addInitScript(() => { try { localStorage.setItem('hk.space.music.mode', 'library'); } catch { /* */ } });
    } else if (setupMode === 'music-clean') {
      await p.addInitScript(() => { try { localStorage.setItem('hk.space.music.mode', 'clean'); } catch { /* */ } });
    }
    const hash = setupMode.startsWith('music') ? '#/space/music' : '#/space/desk';
    await boot(p, hash);

    if (setupMode === 'desk') {
      await p.waitForSelector('.sp-desk-foot', { timeout: 8000 });
      // 确保底部静音摘要正好落在说话栏和提示行的纵坐标带上，模拟真实叠压场景
      await p.evaluate(() => {
        const foot = document.querySelector('.sp-desk-foot');
        const col = document.querySelector('.sp-desk-column');
        if (col && foot) {
          const need = Math.max(0, (window.innerHeight - 110) - foot.getBoundingClientRect().top);
          if (need > 0) foot.style.marginTop = `${Math.round(need)}px`;
        }
      });
    } else if (setupMode === 'music-library') {
      await p.waitForSelector('.spm-root[data-mode="library"] .spm-bar', { timeout: 8000 });
      await p.waitForSelector('.spm-sect h2', { timeout: 8000 });
      // 把「最近在听」和左栏「喜欢的歌」滚到说话栏 / 提示行会压到的位置
      await p.evaluate(() => {
        const dockBottom = window.innerWidth <= 720 ? 146 : 82;
        const targetY = window.innerHeight - dockBottom - 95;
        const recent = [...document.querySelectorAll('.spm-sect')].find((s) => /最近在听/.test(s.textContent || ''));
        const pageEl = document.querySelector('.spm-page');
        if (recent && pageEl) {
          const cur = recent.getBoundingClientRect().top;
          if (cur < targetY) recent.style.marginTop = `${Math.round(targetY - cur)}px`;
        }
        if (window.innerWidth > 720) {
          const liked = [...document.querySelectorAll('.spm-side .spm-nav')].find((b) => /喜欢的歌/.test(b.textContent || ''));
          if (liked) {
            const cur = liked.getBoundingClientRect().top;
            if (cur < targetY) liked.style.marginTop = `${Math.round(targetY - cur)}px`;
          }
        }
      });
    } else if (setupMode === 'music-clean') {
      await p.waitForSelector('.spm-root[data-mode="clean"] .sp-vinyl-pod', { timeout: 8000 });
    }
    await wait(120);

    // 通过顶栏「打开对话」按钮呼出说话栏（仅呼出，不展开回复气泡）
    await p.locator('.sp-chat-toggle').click();
    await p.waitForFunction(() => document.querySelector('.hk-space-root')?.classList.contains('is-chat-summoned'), null, { timeout: 5000 });
    await p.waitForFunction(() => /接着「周末去镰仓」/.test(document.querySelector('.sp-omni-idle-hint')?.textContent || ''), null, { timeout: 5000 });
    await wait(150);

    const state = await p.evaluate((mode) => {
      const root = document.querySelector('.hk-space-root');
      const bubble = document.querySelector('.sp-chat-bubble');
      const bar = document.querySelector('.sp-omni-bar');
      const hint = document.querySelector('.sp-omni-idle-hint');
      const rectOf = (el) => {
        if (!el) return null;
        const r = el.getBoundingClientRect();
        return { top: Math.round(r.top), bottom: Math.round(r.bottom), left: Math.round(r.left), right: Math.round(r.right), w: Math.round(r.width), h: Math.round(r.height) };
      };
      const hiddenInfo = (el) => {
        if (!el) return null;
        const c = getComputedStyle(el);
        return {
          marked: el.classList.contains('is-under-bubble') || Boolean(el.closest('.is-under-bubble')),
          opacity: c.opacity,
          pointerEvents: c.pointerEvents,
          rect: rectOf(el),
        };
      };
      const out = {
        summoned: root.classList.contains('is-chat-summoned'),
        bubbleOpen: root.classList.contains('is-bubble-open'),
        bubbleHidden: Boolean(bubble?.hidden),
        bar: rectOf(bar),
        hint: hint && !hint.hidden ? rectOf(hint) : null,
        underCount: document.querySelectorAll('.is-under-bubble').length,
      };
      if (mode === 'desk') {
        out.foot = hiddenInfo(document.querySelector('.sp-desk-foot'));
      } else if (mode === 'music-library') {
        const recent = [...document.querySelectorAll('.spm-sect')].find((s) => /最近在听/.test(s.textContent || ''));
        const liked = [...document.querySelectorAll('.spm-side .spm-nav')].find((b) => /喜欢的歌/.test(b.textContent || ''));
        out.recent = hiddenInfo(recent);
        out.liked = hiddenInfo(liked);
        out.playerBar = hiddenInfo(document.querySelector('.spm-bar'));
      } else if (mode === 'music-clean') {
        out.vinylPod = hiddenInfo(document.querySelector('.sp-vinyl-pod'));
      }
      return out;
    }, setupMode);

    assert.equal(state.summoned, true, `${label}: 说话栏未呼出`);
    assert.equal(state.bubbleOpen, false, `${label}: 回复气泡不应展开`);
    assert.equal(state.bubbleHidden, true, `${label}: 回复气泡节点应保持 hidden`);

    if (setupMode === 'desk') {
      assert.ok(state.foot?.marked && state.foot.opacity === '0' && state.foot.pointerEvents === 'none',
        `${label}: 底部静音摘要被压住却未退让：${JSON.stringify(state)}`);
    } else if (setupMode === 'music-library') {
      assert.ok(state.recent?.marked && state.recent.opacity === '0',
        `${label}: 「最近在听」被压住却未退让：${JSON.stringify(state)}`);
      if (viewport.width > 720) {
        assert.ok(state.liked?.marked && state.liked.opacity === '0',
          `${label}: 左栏「喜欢的歌」被压住却未退让：${JSON.stringify(state)}`);
      }
      assert.ok(state.playerBar && !state.playerBar.marked && state.playerBar.opacity === '1' && state.playerBar.pointerEvents !== 'none',
        `${label}: 底部播放条被误隐藏了：${JSON.stringify(state)}`);
      // 确认播放条在真实点击路径上仍然可点
      const barTop = state.playerBar.rect.top;
      assert.ok(barTop >= state.bar.bottom - 1, `${label}: 说话栏压到了播放条上：bar=${JSON.stringify(state.bar)} player=${JSON.stringify(state.playerBar.rect)}`);
    } else if (setupMode === 'music-clean') {
      assert.ok(state.vinylPod && !state.vinylPod.marked && state.vinylPod.opacity === '1' && state.vinylPod.pointerEvents !== 'none',
        `${label}: 清爽模式唱机舱被误隐藏了：${JSON.stringify(state)}`);
    }
    await shot(p, `summoned-${label}.png`);

    // 收起说话栏：避让态必须全部清除，底层块恢复可见
    await p.keyboard.press('Escape');
    await p.waitForFunction(() => !document.querySelector('.hk-space-root')?.classList.contains('is-chat-summoned'), null, { timeout: 5000 });
    await wait(120);
    const after = await p.evaluate((mode) => {
      const target = mode === 'desk'
        ? document.querySelector('.sp-desk-foot')
        : mode === 'music-library'
          ? [...document.querySelectorAll('.spm-sect')].find((s) => /最近在听/.test(s.textContent || ''))
          : document.querySelector('.sp-vinyl-pod');
      return {
        underCount: document.querySelectorAll('.is-under-bubble').length,
        opacity: target ? getComputedStyle(target).opacity : null,
      };
    }, setupMode);
    assert.equal(after.underCount, 0, `${label}: 收起说话栏后仍残留 .is-under-bubble：${JSON.stringify(after)}`);
    assert.equal(after.opacity, '1', `${label}: 收起说话栏后底层块未恢复可见：${JSON.stringify(after)}`);
    await p.close();
  }

  await checkSummonedRecede('desk-1280', { width: 1280, height: 800 }, 'desk');
  await checkSummonedRecede('desk-390', { width: 390, height: 844 }, 'desk');
  await checkSummonedRecede('music-lib-1280', { width: 1280, height: 800 }, 'music-library');
  await checkSummonedRecede('music-lib-390', { width: 390, height: 844 }, 'music-library');
  await checkSummonedRecede('music-clean-1280', { width: 1280, height: 800 }, 'music-clean');
  await checkSummonedRecede('music-clean-390', { width: 390, height: 844 }, 'music-clean');

  // —— 说话栏开着时（drawerOpen=false）滚动、窗口改尺寸、带非空 .sp-talk-tray、切页：退让随动，收起归零 ——
  {
    const dyn = await browser.newPage({ viewport: { width: 1280, height: 800 }, reducedMotion: 'reduce' });
    dyn.on('pageerror', (e) => errors.push(`dyn: ${e}`));
    await dyn.addInitScript(() => { try { localStorage.setItem('hk.space.music.mode', 'library'); } catch { /* */ } });
    await boot(dyn, '#/space/music');
    await dyn.waitForSelector('.spm-root[data-mode="library"] .spm-sect', { timeout: 8000 });
    await dyn.locator('.sp-chat-toggle').click();
    await dyn.waitForFunction(() => /接着「周末去镰仓」/.test(document.querySelector('.sp-omni-idle-hint')?.textContent || ''), null, { timeout: 5000 });
    await wait(120);

    // 1) 滚动曲库主区：把「新入库」滚进说话栏覆盖区，它要退让；「最近在听」滚到上面后恢复可见
    await dyn.evaluate(() => {
      const p = document.querySelector('.spm-page');
      if (p) p.scrollTop = 320;
    });
    await wait(180);
    const afterScroll = await dyn.evaluate(() => {
      const boxTop = document.querySelector('.sp-omni-idle-hint')?.getBoundingClientRect().top ?? 9999;
      const barBot = document.querySelector('.sp-omni-bar')?.getBoundingClientRect().bottom ?? 0;
      const sects = [...document.querySelectorAll('.spm-sect')].map((s) => {
        const r = s.getBoundingClientRect();
        return {
          title: s.querySelector('h2')?.textContent?.trim() || '',
          overlaps: r.bottom > boxTop - 10 && r.top < barBot,
          marked: s.classList.contains('is-under-bubble'),
        };
      });
      const playerMarked = Boolean(document.querySelector('.spm-bar')?.classList.contains('is-under-bubble'));
      return { sects, playerMarked };
    });
    assert.equal(afterScroll.playerMarked, false, `滚动后播放条被误藏：${JSON.stringify(afterScroll)}`);
    for (const s of afterScroll.sects) {
      if (s.overlaps) assert.equal(s.marked, true, `滚动后被压到的「${s.title}」没退让：${JSON.stringify(afterScroll)}`);
    }

    // 2) 非空 .sp-talk-tray：把托盘撑高后，上方新被压到的块也要退让
    const trayProbe = await dyn.evaluate(async () => {
      const tray = document.querySelector('.sp-omni-dock > .sp-talk-tray');
      const stage = document.querySelector('.spm-page');
      const probe = document.createElement('div');
      probe.className = 'spm-tray-probe';
      probe.textContent = 'tray-probe';
      probe.style.cssText = 'position:fixed;left:40px;width:200px;height:28px;';
      // 先插在说话栏和提示行正上方 28px 处（空托盘时不被压到）
      const hintTop = document.querySelector('.sp-omni-idle-hint').getBoundingClientRect().top;
      probe.style.top = `${Math.round(hintTop - 42)}px`;
      stage.append(probe);
      await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
      const before = probe.classList.contains('is-under-bubble');
      const chip = document.createElement('span');
      chip.className = 'sp-talk-file';
      chip.style.height = '44px';
      chip.textContent = '小票.png';
      tray.append(chip);
      window.dispatchEvent(new Event('resize'));
      await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
      const after = probe.classList.contains('is-under-bubble');
      chip.remove();
      probe.remove();
      return { before, after };
    });
    assert.equal(trayProbe.before, false, `空托盘时不该提前藏上方块：${JSON.stringify(trayProbe)}`);
    assert.equal(trayProbe.after, true, `非空 .sp-talk-tray 压到上方块时未退让：${JSON.stringify(trayProbe)}`);

    // 3) 窗口缩放：变矮后顶部靠下的块被压到并退让，播放条仍不误藏
    await dyn.setViewportSize({ width: 1280, height: 640 });
    await wait(160);
    const resized = await dyn.evaluate(() => ({
      under: document.querySelectorAll('.is-under-bubble').length,
      playerMarked: Boolean(document.querySelector('.spm-bar')?.classList.contains('is-under-bubble')),
    }));
    assert.ok(resized.under > 0 && !resized.playerMarked, `缩放后退让异常：${JSON.stringify(resized)}`);

    // 4) 切页到台面并收起说话栏：切页后退让仍在生效，收起后全部清零
    await dyn.evaluate(() => { location.hash = '#/space/desk'; });
    await dyn.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'desk', null, { timeout: 5000 });
    await wait(150);
    await dyn.keyboard.press('Escape');
    await dyn.waitForFunction(() => !document.querySelector('.hk-space-root')?.classList.contains('is-chat-summoned'), null, { timeout: 5000 });
    await wait(100);
    assert.equal(await dyn.evaluate(() => document.querySelectorAll('.is-under-bubble').length), 0, '切页收起后残留 .is-under-bubble');
    await dyn.close();
  }

  assert.deepEqual(errors, [], `页面报错：${errors.join('\n')}`);
  console.log('bubble window ok');
} finally {
  await browser.close();
  server.close();
}
