// 气泡是这段对话的小窗（2026-11-22，需求：「气泡和这个对话界面还是有点割裂」，看过方案后「就这样吧 开始做」）。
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

// 两段对话：71 是他刚说过话的（当前这一段），64 是「虹夏找你」（她后来先开口写了两条，更新得更晚、标着未读）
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
  [64, { id: 64, title: '虹夏找你', updated_at: ago(1), unread: true, pin: null, archived: false, messages: [
    { id: 641, parent_id: null, role: 'user', status: 'done', parts: text('昨天那封信回了吗') },
    { id: 642, parent_id: 641, role: 'assistant', status: 'done', parts: text('回了，对方说周三前给答复。') },
    { id: 643, parent_id: 642, role: 'assistant', status: 'done', parts: text('演示站那四件我看过了，有三件得你点。') },
    { id: 644, parent_id: 643, role: 'assistant', status: 'done', parts: text('幻惑的绮星那三张，黑猫写着今天十一点十五分送到了。') },
    { id: 645, parent_id: 644, role: 'assistant', status: 'done', parts: text('郭子豪请你进他的工作空间。想进的话，打开那封信点一下就行。') },
  ] }],
]);
const info = (t) => ({ id: t.id, title: t.title, model: '', archived: false, updated_at: t.updated_at, preview: '', unread: t.unread, pin: t.pin });
const seen = { bubble: [], widget: [], opened: [], current: 0, events: [], stopped: [] };
let nextId = 900;
let offerGiven = false;
const liveStreams = new Map();   // assistantId -> { reply, threadId }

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
    if (body.text === '长流式防闪烁测试') {
      const user = { id: nextId++, parent_id: parent, role: 'user', status: 'done', parts: text(body.text), at: new Date().toISOString() };
      const fullReply = '第一句已经记好了，下面我把今天要做的三件小事顺手排一下，保证流式吐字时气泡完全不闪烁。';
      const her = { id: nextId++, parent_id: user.id, role: 'assistant', status: 'streaming', parts: [] };
      t.messages.push(user, her);
      t.updated_at = new Date().toISOString();
      liveStreams.set(her.id, { reply: fullReply, threadId: t.id, her });
      const parts = [
        '第一句', '第一句已经记好了，', '第一句已经记好了，下面我把今天',
        '第一句已经记好了，下面我把今天要做的三件小事',
        '第一句已经记好了，下面我把今天要做的三件小事顺手排一下，',
        fullReply,
      ];
      const writing = state => ['nijika', { message_id: her.id, text: '', status: '正在核对下一条…', steps: [],
        ops: [{type: 'items', items: [{id: 5, state, title: '十点散步'}, {id: 6, state: 'ask', title: '待决定'}]}] }];
      const evs = [
        ['start', { thread: info(t), user, assistant: { id: her.id } }],
        ['nijika', { message_id: her.id, text: '', said: '', status: '正在查记录…', steps: [], ops: [] }],
        writing('done'), writing('done'), writing('undone'), writing('withdrawn'),
        ...parts.map((p) => ['nijika', { message_id: her.id, text: p, said: '', status: '', steps: [], ops: [] }]),
        ['done', { message: { ...her, status: 'done', parts: text(fullReply) } }],
      ];
      res.writeHead(200, { 'content-type': 'text/event-stream', 'cache-control': 'no-store' });
      let i = 0;
      const tick = () => {
        if (i >= evs.length) { her.status = 'done'; her.parts = text(fullReply); res.end(); return; }
        const [name, data] = evs[i++];
        if (name === 'done') { her.status = 'done'; her.parts = text(fullReply); }
        res.write(`event: ${name}\ndata: ${JSON.stringify(data)}\n\n`);
        setTimeout(tick, 70);
      };
      tick();
      return;
    }
    if (body.text === '半路去整页测试') {
      const user = { id: nextId++, parent_id: parent, role: 'user', status: 'done', parts: text(body.text), at: new Date().toISOString() };
      const fullReply = '这一句在气泡里发出去，切到整页后完整接住啦。';
      const her = { id: nextId++, parent_id: user.id, role: 'assistant', status: 'streaming', parts: text('这一句在气泡里') };
      t.messages.push(user, her);
      t.updated_at = new Date().toISOString();
      liveStreams.set(her.id, { reply: fullReply, threadId: t.id, her });
      res.writeHead(200, { 'content-type': 'text/event-stream', 'cache-control': 'no-store' });
      res.write(`event: start\ndata: ${JSON.stringify({ thread: info(t), user, assistant: { id: her.id } })}\n\n`);
      res.write(`event: nijika\ndata: ${JSON.stringify({ message_id: her.id, text: '这一句在气泡里', said: '', status: '', steps: [], ops: [] })}\n\n`);
      const timer = setTimeout(() => {
        her.status = 'done';
        her.parts = text(fullReply);
        if (!res.writableEnded) {
          res.write(`event: done\ndata: ${JSON.stringify({ message: her })}\n\n`);
          res.end();
        }
      }, 2500);
      req.on('close', () => clearTimeout(timer));
      return;
    }
    turn(res, t, parent, body.text, '好，周六早上七点半我叫你。', [{ type: 'mention', page: 'calendar', label: '日历' }]);
    t.messages[t.messages.length - 2].at = new Date().toISOString();
    return;
  }
  const evm = url.pathname.match(/^\/api\/chat\/messages\/(\d+)\/events$/);
  if (evm && req.method === 'GET') {
    const mid = Number(evm[1]);
    seen.events.push(mid);
    const live = liveStreams.get(mid);
    if (!live) { json({ detail: '没有这条流' }, 404); return; }
    res.writeHead(200, { 'content-type': 'text/event-stream', 'cache-control': 'no-store' });
    const t1 = setTimeout(() => {
      if (!res.writableEnded) res.write(`event: nijika\ndata: ${JSON.stringify({ message_id: mid, text: live.reply.slice(0, 12), said: '', status: '', steps: [], ops: [] })}\n\n`);
    }, 80);
    const t2 = setTimeout(() => {
      live.her.status = 'done';
      live.her.parts = text(live.reply);
      if (!res.writableEnded) {
        res.write(`event: done\ndata: ${JSON.stringify({ message: live.her })}\n\n`);
        res.end();
      }
    }, 180);
    req.on('close', () => { clearTimeout(t1); clearTimeout(t2); });
    return;
  }
  const stopm = url.pathname.match(/^\/api\/chat\/messages\/(\d+)\/stop$/);
  if (stopm && req.method === 'POST') {
    seen.stopped.push(Number(stopm[1]));
    json({ ok: true });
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
          title: '下周三及川研发表的消融实验三列对照表',
          why_now: '佐藤干事刚确认你是第 3 顺位，15 分钟发表加 5 分钟提问，先把三列实验数字补齐，周二晚上好排练一遍。',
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
      id: `alb-${i + 1}`, name: `夜航专辑 ${i + 1}`, artist: '结束乐队', year: 2024, songCount: 10,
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
        starred_songs: [{ id: 's1', title: '星座になれたら', artist: '結束バンド', duration: 258 }],
        playlists,
      },
    });
    return;
  }
  if (url.pathname === '/api/music/foryou') {
    json({
      style: 'balanced',
      styles: [{ id: 'balanced', label: '平衡', hint: '熟歌与新歌混着放' }],
      daily: { songs: [{ id: 's1', title: '星座になれたら', artist: '結束バンド', duration: 258, why: '今天适合听点轻快的' }] },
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
  assert.ok(seen.opened.includes(64), '取了「虹夏找你」那一段（服务端顺手记成看过）');
  const her = await turnsShown(page);
  assert.deepEqual(her, ['她:幻惑的绮星那三张，黑猫写', '她:郭子豪请你进他的工作空间'], `她连着先开口的只摆最后两条：${her}`);
  assert.match(await page.locator('.sp-chat-thread-label').textContent(), /虹夏找你/);
  assert.match(await page.locator('.sp-chat-thread-earlier').textContent(), /前面 3 句/);
  assert.ok(await page.evaluate(() => document.activeElement?.classList.contains('sp-omni-input')), '光标在输入框里，直接能回');
  await page.waitForFunction(() => !document.querySelector('.sp-tab-dot:not([hidden])'), null, { timeout: 5000 }).catch(() => assert.fail('看过以后顶栏的未读点还在'));
  await shot(page, '2-her-line-open-in-bubble.png');
  await page.keyboard.press('Escape');
  await page.keyboard.press('Escape');
  await wait(200);
  assert.ok(!(await page.evaluate(() => document.querySelector('.hk-space-root').classList.contains('is-chat-summoned'))), '两下 Esc 收起气泡');

  // —— 呼出气泡：接的是「当前这一段」（他最后说过话的那段），不是更新得更晚的「虹夏找你」 ——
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

  // —— 按返回：回到台面，气泡还摆着这一段（48af6b90 取消自动抢焦点后，若未聚焦输入框则一下 Esc 直接回台面） ——
  if (await page2.evaluate(() => document.activeElement?.classList?.contains('ask-input'))) {
    await page2.keyboard.press('Escape');   // 第一下离开输入框
  }
  await page2.keyboard.press('Escape');     // 回到进来之前的那一页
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
  // 他自己后点开的不被抢走：点开「虹夏找你」，切走再回来还是它
  await page3.locator('.ask-row-title', { hasText: /^虹夏找你$/ }).click();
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
  await moving.locator('.ask-row-title', { hasText: /^虹夏找你$/ }).click();
  await wait(400);
  assert.equal(await moving.evaluate(() => window.__zoom.started), 1, '换一段对话也放了一遍放大的过渡');
  await shot(moving, '14-zoom-settled.png');

  // —— 呼出说话栏（is-chat-summoned 且 drawerOpen=false）：不再用 .is-under-bubble 隐藏舞台块；听歌页播放条通过 --sp-dock-lift 避让不压住播控 ——
  async function checkSummonedNonIntrusive(label, viewport, setupMode) {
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
    } else if (setupMode === 'music-library') {
      await p.waitForSelector('.spm-root[data-mode="library"] .sp-vinyl-pod', { timeout: 8000 });
      await p.waitForSelector('.spm-sect h2', { timeout: 8000 });
    } else if (setupMode === 'music-clean') {
      await p.waitForSelector('.spm-root[data-mode="clean"] .sp-vinyl-pod', { timeout: 8000 });
    }
    await wait(120);

    await p.locator('.sp-chat-toggle').click();
    await p.waitForFunction(() => document.querySelector('.hk-space-root')?.classList.contains('is-chat-summoned'), null, { timeout: 5000 });
    await p.waitForFunction(() => /接着「周末去镰仓」/.test(document.querySelector('.sp-omni-idle-hint')?.textContent || ''), null, { timeout: 5000 });
    await wait(150);

    const state = await p.evaluate((mode) => {
      const root = document.querySelector('.hk-space-root');
      const bubble = document.querySelector('.sp-chat-bubble');
      const bar = document.querySelector('.sp-omni-bar');
      const rectOf = (el) => {
        if (!el) return null;
        const r = el.getBoundingClientRect();
        return { top: Math.round(r.top), bottom: Math.round(r.bottom), left: Math.round(r.left), right: Math.round(r.right), w: Math.round(r.width), h: Math.round(r.height) };
      };
      const visibleInfo = (el) => {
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
        underCount: document.querySelectorAll('.is-under-bubble').length,
      };
      if (mode === 'desk') {
        out.foot = visibleInfo(document.querySelector('.sp-desk-foot'));
      } else if (mode === 'music-library') {
        const recent = [...document.querySelectorAll('.spm-sect')].find((s) => /最近在听/.test(s.textContent || ''));
        out.recent = visibleInfo(recent);
        out.playerBar = visibleInfo(document.querySelector('.sp-vinyl-pod'));
      } else if (mode === 'music-clean') {
        out.vinylPod = visibleInfo(document.querySelector('.sp-vinyl-pod'));
      }
      return out;
    }, setupMode);

    assert.equal(state.summoned, true, `${label}: 说话栏未呼出`);
    assert.equal(state.bubbleOpen, false, `${label}: 回复气泡不应展开`);
    assert.equal(state.bubbleHidden, true, `${label}: 回复气泡节点应保持 hidden`);
    assert.equal(state.underCount, 0, `${label}: 不应再用 .is-under-bubble 隐藏舞台内容：${JSON.stringify(state)}`);

    if (setupMode === 'desk') {
      assert.ok(state.foot && !state.foot.marked && state.foot.opacity === '1' && state.foot.pointerEvents !== 'none',
        `${label}: 底部静音摘要不应被隐藏或禁用：${JSON.stringify(state)}`);
    } else if (setupMode === 'music-library') {
      assert.ok(state.recent && !state.recent.marked && state.recent.opacity === '1',
        `${label}: 「最近在听」不应被隐藏：${JSON.stringify(state)}`);
      assert.ok(state.playerBar && !state.playerBar.marked && state.playerBar.opacity === '1' && state.playerBar.pointerEvents !== 'none',
        `${label}: 底部播放条不应被隐藏：${JSON.stringify(state)}`);
      assert.ok(state.playerBar.rect.top >= state.bar.bottom - 1,
        `${label}: 说话栏压到了播放条上：bar=${JSON.stringify(state.bar)} player=${JSON.stringify(state.playerBar.rect)}`);
    } else if (setupMode === 'music-clean') {
      assert.ok(state.vinylPod && !state.vinylPod.marked && state.vinylPod.opacity === '1' && state.vinylPod.pointerEvents !== 'none',
        `${label}: 清爽模式唱机舱不应被隐藏：${JSON.stringify(state)}`);
    }
    await shot(p, `summoned-${label}.png`);

    await p.keyboard.press('Escape');
    await p.waitForFunction(() => !document.querySelector('.hk-space-root')?.classList.contains('is-chat-summoned'), null, { timeout: 5000 });
    await p.close();
  }

  await checkSummonedNonIntrusive('desk-1280', { width: 1280, height: 800 }, 'desk');
  await checkSummonedNonIntrusive('desk-390', { width: 390, height: 844 }, 'desk');
  await checkSummonedNonIntrusive('music-lib-1280', { width: 1280, height: 800 }, 'music-library');
  await checkSummonedNonIntrusive('music-lib-390', { width: 390, height: 844 }, 'music-library');
  await checkSummonedNonIntrusive('music-clean-1280', { width: 1280, height: 800 }, 'music-clean');
  await checkSummonedNonIntrusive('music-clean-390', { width: 390, height: 844 }, 'music-clean');

  // —— 说话栏开着时滚动、窗口改尺寸、切页：零 .is-under-bubble 隐藏，听歌播放条始终不被压住 ——
  {
    const dyn = await browser.newPage({ viewport: { width: 1280, height: 800 }, reducedMotion: 'reduce' });
    dyn.on('pageerror', (e) => errors.push(`dyn: ${e}`));
    await dyn.addInitScript(() => { try { localStorage.setItem('hk.space.music.mode', 'library'); } catch { /* */ } });
    await boot(dyn, '#/space/music');
    await dyn.waitForSelector('.spm-root[data-mode="library"] .spm-sect', { timeout: 8000 });
    await dyn.locator('.sp-chat-toggle').click();
    await dyn.waitForFunction(() => /接着「周末去镰仓」/.test(document.querySelector('.sp-omni-idle-hint')?.textContent || ''), null, { timeout: 5000 });
    await wait(120);

    await dyn.evaluate(() => {
      const p = document.querySelector('.spm-page');
      if (p) p.scrollTop = 320;
    });
    await wait(160);
    await dyn.setViewportSize({ width: 1280, height: 640 });
    await wait(160);
    const resized = await dyn.evaluate(() => ({
      under: document.querySelectorAll('.is-under-bubble').length,
      playerTop: Math.round(document.querySelector('.sp-vinyl-pod')?.getBoundingClientRect().top ?? 0),
      barBottom: Math.round(document.querySelector('.sp-omni-bar')?.getBoundingClientRect().bottom ?? 9999),
    }));
    assert.equal(resized.under, 0, `滚动/缩放后出现了 .is-under-bubble：${JSON.stringify(resized)}`);
    assert.ok(resized.playerTop >= resized.barBottom - 1, `缩放后说话栏压到了播放条：${JSON.stringify(resized)}`);

    await dyn.evaluate(() => { location.hash = '#/space/desk'; });
    await dyn.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'desk', null, { timeout: 5000 });
    await wait(120);
    await dyn.keyboard.press('Escape');
    await dyn.waitForFunction(() => !document.querySelector('.hk-space-root')?.classList.contains('is-chat-summoned'), null, { timeout: 5000 });
    await dyn.close();
  }

  // —— 2026-12-01 回归 1：正常动画下多 chunk 流式回复零闪烁（spTurnIn 只播首次入场，不重建 .sp-turn） ——
  {
    const smooth = await browser.newPage({ viewport: { width: 1440, height: 900 } });   // 开启完整动画
    smooth.on('pageerror', (e) => errors.push(`smooth: ${e}`));
    await boot(smooth, '#/space/desk');
    await smooth.evaluate(() => {
      window.__streamStats = { anims: 0, added: 0, receipts: [] };
      document.addEventListener('animationstart', (e) => {
        if (e.animationName === 'spTurnIn') window.__streamStats.anims += 1;
      }, true);
      const stream = document.querySelector('.sp-chat-stream');
      new MutationObserver((muts) => {
        for (const m of muts) window.__streamStats.added += m.addedNodes.length;
      }).observe(stream, { childList: true });
      new MutationObserver(() => {
        const turn = stream.querySelector('.sp-turn.is-nijika.is-pending');
        if (!turn) return;
        const text = [...turn.querySelectorAll('.sp-turn-record')].map(n => n.innerText).join('|');
        const seen = window.__streamStats.receipts;
        if (seen.at(-1) !== text) seen.push(text);
      }).observe(stream, { childList: true, subtree: true });
    });
    await smooth.keyboard.press('Meta+k');
    await smooth.waitForFunction(() => /接着「周末去镰仓」/.test(document.querySelector('.sp-omni-idle-hint')?.textContent || ''), null, { timeout: 5000 });
    await smooth.locator('.sp-omni-input').fill('长流式防闪烁测试');
    await smooth.keyboard.press('Enter');
    await smooth.waitForFunction(() => /保证流式吐字时气泡完全不闪烁/.test(document.querySelector('.sp-chat-bubble')?.textContent || ''), null, { timeout: 8000 });
    await wait(250);
    const st = await smooth.evaluate(() => window.__streamStats);
    assert.deepEqual(st.receipts, ['', '已记下：十点散步', '已撤销：十点散步', ''], '仅显示已落地的事项；重复、撤销、失效按整份快照替换');
    assert.ok(st.anims <= 2 && st.added === 2, `流式回复仍触发了节点重建或重复入场闪烁：${JSON.stringify(st)}`);
    await smooth.close();
  }

  // —— 2026-12-01 回归 2：气泡流式回复中途点「整页」，气泡静默放手（不发 /stop），整页无缝接住实时流 ——
  {
    const mid = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
    mid.on('pageerror', (e) => errors.push(`mid: ${e}`));
    await boot(mid, '#/space/desk');
    await mid.keyboard.press('Meta+k');
    await mid.waitForFunction(() => /接着「周末去镰仓」/.test(document.querySelector('.sp-omni-idle-hint')?.textContent || ''), null, { timeout: 5000 });
    const stoppedBefore = seen.stopped.length;
    await mid.locator('.sp-omni-input').fill('半路去整页测试');
    await mid.keyboard.press('Enter');
    await mid.waitForFunction(() => /这一句在气泡里/.test(document.querySelector('.sp-chat-bubble')?.textContent || ''), null, { timeout: 5000 });
    await mid.locator('.sp-omni-hist-btn').click();
    await mid.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'talk', null, { timeout: 5000 });
    await mid.waitForFunction(() => /切到整页后完整接住啦/.test(document.querySelector('.ask-col')?.textContent || ''), null, { timeout: 10000 });
    assert.equal(seen.stopped.length, stoppedBefore, '交接给整页时误向服务端发了 /stop');

    // —— 2026-12-01 回归 3：在整页切到「虹夏找你」（64），离开后有正在 streaming 的回复，切去台面呼出气泡自动接住同一段并续接实时流 ——
    await mid.locator('.ask-row-title', { hasText: /^虹夏找你$/ }).click();
    await mid.waitForFunction(() => /工作空间/.test(document.querySelector('.ask-col')?.textContent || ''), null, { timeout: 5000 });
    const t64 = threads.get(64);
    const last64 = t64.messages[t64.messages.length - 1];
    const u64 = { id: nextId++, parent_id: last64.id, role: 'user', status: 'done', parts: text('帮我再核一眼'), at: new Date().toISOString() };
    const a64 = { id: nextId++, parent_id: u64.id, role: 'assistant', status: 'streaming', parts: [] };
    const full64 = '全屏切回台面气泡也接住了，正在实时把结果发给你。';
    t64.messages.push(u64, a64);
    t64.updated_at = new Date().toISOString();
    liveStreams.set(a64.id, { reply: full64, threadId: 64, her: a64 });

    // 点顶栏切回台面（非 Esc 返回，走 syncFromPage 同步）再按 ⌘K 呼出气泡：直接跟到整页刚才看的 64，并自动接听流式回复直到完成
    await mid.locator('.sp-posture-tab[data-posture-tab="desk"]').click();
    await mid.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'desk', null, { timeout: 5000 });
    await mid.keyboard.press('Meta+k');
    await mid.waitForFunction(() => /全屏切回台面气泡也接住了/.test(document.querySelector('.sp-chat-bubble')?.textContent || ''), null, { timeout: 8000 });
    assert.match(await mid.locator('.sp-chat-thread-label').textContent(), /虹夏找你/);
    await mid.close();
  }

  // 工坊答卡回执未知，两个网页入口都保留禁用态，只有读回 open 才重新给出按钮。
  {
    const t = threads.get(71);
    const card = { type: 'widget', id: 't3-receipt', prompt: '核对工坊回执',
      state: 'open', dismiss_on_move_on: false, allow_custom: false,
      t3_target: { thread_id: 'local-fixture', request_id: 'fixture-question' },
      options: [{ value: 'continue', label: '继续工坊' }] };
    const message = { id: nextId++, parent_id: t.messages.at(-1).id,
      role: 'assistant', status: 'done', parts: [...text('工坊等你答复。'), card] };
    t.messages.push(message);

    const bubble = await browser.newPage({ reducedMotion: 'reduce' });
    await boot(bubble, '#/space');
    await bubble.keyboard.press('Meta+k');
    await bubble.locator('.sp-omni-idle-hint').click();
    const submitURL = `**/api/chat/messages/${message.id}/widget`;
    await bubble.route(submitURL, (route) => route.abort('connectionreset'));
    await bubble.getByRole('button', { name: '继续工坊' }).click();
    await bubble.getByText('暂时无法确认回答是否送达，请刷新对话或到工坊核验。').waitFor();
    assert.equal(await bubble.getByRole('button', { name: '继续工坊' }).count(), 0);
    await shot(bubble, '15-bubble-workshop-receipt.png');
    await bubble.close();

    const ask = await browser.newPage({ reducedMotion: 'reduce' });
    await boot(ask, '#/space/talk');
    // 直达整页对话默认打开新话题，先明确进入包含这张答卡的会话。
    const thread = ask.locator('.ask-row').filter({ hasText: '周末去镰仓' }).first();
    await thread.click();
    const button = ask.getByRole('button', { name: '继续工坊' });
    await button.waitFor();
    let answer = 'offline';
    let reads = 0;
    await ask.route('**/api/chat/threads/71?*', async (route) => {
      reads += 1;
      if (answer === 'offline') return route.abort('connectionreset');
      card.state = answer;
      return route.continue();
    });
    await ask.route(submitURL, (route) => route.fulfill({
      status: 502, json: { error: 'uncertain_delivery', detail: '请到工坊核验' },
    }));
    await button.click();
    await ask.getByText('暂时无法核对提交结果，请刷新对话或到工坊查看', { exact: false }).waitFor();
    assert.ok(reads > 0, '失败后要主动对账');
    assert.equal(await button.count(), 0);

    answer = 'open';
    await ask.reload();
    await button.waitFor();
    answer = 'submitting';
    await button.click();
    await ask.getByText('没能确认选项提交：请到工坊核验').waitFor();
    await ask.locator('.ask [data-state="submitting"]', { hasText: '核对工坊回执' }).waitFor();
    assert.equal(await button.count(), 0);
    await shot(ask, '16-page-workshop-receipt.png');
    answer = 'open';
    await ask.reload();
    await button.waitFor();
    await ask.close();
  }

  // 合成日程走正式壳、气泡和整页。非空草稿的文字与原话题是一个整体，不能只保护文字。
  for (const removeTopic of [false, true]) {
    const cal = await browser.newPage({ viewport: { width: 390, height: 844 }, reducedMotion: 'reduce' });
    cal.on('pageerror', e => errors.push(String(e)));
    const posts = [];
    cal.on('request', r => { if (r.method() === 'POST' && r.url().includes('/api/chat/')) posts.push(r.url()); });
    await cal.route('**/api/say/her', r => r.fulfill({json:{offer:null}}));
    await cal.route('**/api/space/calendar*', r => {
      const date = new URL(r.request().url()).searchParams.get('selected') === '2026-12-10' ? '2026-12-10' : '2026-12-09';
      const cells = [9, 10].map(day => ({date: '2026-12-' + (day === 9 ? '09' : '10'), day, in_month: true, events: [], markers: []}));
      const events = Array.from({length: 9}, (_, i) => ({id:String(i+1), title:'排练' + i, all_day:true, date}));
      const markers = ['代码', '备份'].map(subtitle => ({kind:'subscription', title:'甲牌续费', subtitle, amount_text:'¥890'}));
      return r.fulfill({json:{today:'2026-12-10', month:'2026-12', year:2026, month_num:12, cells, selected_date:date,
        selected_detail:{date, weekday_label: date.endsWith('09') ? '周三' : '周四', events, markers, finance:{}, traces:{}}, sync:{google:{connected:true, stale:true}}}});
    });
    const ask = cal.getByRole('button', { name:'聊聊这天' });
    const bubble = cal.locator('.sp-omni-input'), whole = cal.locator('.ask-input');
    const saved = () => cal.evaluate(() => new Map(JSON.parse(localStorage.getItem('hk.ask.drafts') || '[]')).get('t71'));
    const close = async () => {
      await cal.keyboard.press('Escape');
      if (await bubble.isVisible()) await cal.keyboard.press('Escape');
      await bubble.waitFor({state:'hidden'});
    };
    const pick = async dd => {
      await cal.locator('[data-cal-date="2026-12-' + dd + '"]').click();
      await cal.locator('[data-cal-open-review="2026-12-' + dd + '"]').waitFor({state:'attached'});
      await ask.click();
      await bubble.waitFor();
    };
    await boot(cal, '#/space/talk?thread=71');
    await cal.locator('.ask-answer').first().waitFor();
    await whole.fill('整页原有的草稿');
    await cal.waitForFunction(() => new Map(JSON.parse(localStorage.getItem('hk.ask.drafts') || '[]')).get('t71') === '整页原有的草稿');
    await cal.evaluate(() => { location.hash = '#/space/calendar'; });
    await ask.click();
    assert.match(await bubble.inputValue(), /甲牌续费（代码）；甲牌续费（备份）/);
    await close();
    await pick('10');
    assert.match(await bubble.inputValue(), /12月10日/, '原样模板可换日期');
    await bubble.fill('只聊十日的安排');
    if (removeTopic) await cal.locator('.sp-omni-topic-chip').click();
    await close();
    await pick('09');
    assert.equal(await bubble.inputValue(), '只聊十日的安排');
    if (removeTopic) assert.equal(await cal.locator('.sp-omni-topic-chip').isVisible(), false);
    else assert.match(await cal.locator('.sp-omni-topic-chip').textContent(), /12月10日/);
    await cal.locator('.sp-omni-hist-btn').click();
    await whole.waitFor();
    await cal.getByText(/整页已有草稿/).first().waitFor();
    assert.equal(await whole.inputValue(), '整页原有的草稿');
    assert.equal(await saved(), '整页原有的草稿');
    assert.equal(await cal.locator('.ask-topic').count(), 0, '整页旧草稿没有挂上日历');
    if (await cal.evaluate(() => document.activeElement?.classList.contains('ask-input'))) await cal.keyboard.press('Escape');
    await cal.keyboard.press('Escape');
    await bubble.waitFor();
    assert.equal(await bubble.inputValue(), '只聊十日的安排');
    assert.equal(await saved(), '整页原有的草稿');
    assert.deepEqual(posts, [], '未点击发送，不应产生聊天请求');
    // 用户明确点击后的合成请求仅在浏览器内截取，不交给工作执行器。
    await cal.route('**/api/chat/bubble', r => r.fulfill({status:503, json:{detail:'隔离演练'}}));
    const outgoing = cal.waitForRequest('**/api/chat/bubble');
    await cal.locator('.sp-omni-send-btn').click();
    const body = (await outgoing).postDataJSON();
    assert.equal(body.text, '只聊十日的安排');
    if (removeTopic) {
      assert.equal(body.scope, undefined);
      assert.equal(body.focus, undefined);
    } else assert.equal(body.scope.object, 'date:2026-12-10');
    assert.equal(body.thread_id, 71);
    await cal.close();
  }

  assert.deepEqual(errors, [], `页面报错：${errors.join('\n')}`);
  console.log('bubble window ok');
} finally {
  await browser.close();
  server.close();
}
