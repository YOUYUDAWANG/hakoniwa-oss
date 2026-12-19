// 气泡流式回复不闪 + 账页不遮挡不重建 + 气泡↔整页无缝交接（真浏览器回归）
// 用法：node tests/space_bubble_streaming_and_handoff.mjs
// 可选环境变量：
//   BUBBLE_EVIDENCE_DIR=<dir>  保存关键帧截图与诊断 JSON
//   BUBBLE_PROBE_ONLY=1        仅输出诊断与截图，不断言退出（用于旧版复现取证）
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const EVIDENCE_DIR = process.env.BUBBLE_EVIDENCE_DIR || '';
const PROBE_ONLY = process.env.BUBBLE_PROBE_ONLY === '1';

const HTML = `<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>箱庭 · 气泡与经济页验收</title>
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

const TYPES = {
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.webp': 'image/webp',
  '.png': 'image/png',
  '.woff2': 'font/woff2',
};

const textPart = (t) => [{ type: 'text', text: t }];
const ago = (min) => new Date(Date.now() - min * 60_000).toISOString();

function makeObservatoryPayload() {
  const days = Array.from({ length: 14 }, (_, i) => {
    const d = String(i + 1).padStart(2, '0');
    const amount = 2400 + ((i * 1730) % 7800);
    return {
      date: `2026-11-${d}`,
      amount,
      amounts: { JPY: amount },
      label: `11/${d} 日常开销`,
      ref: { kind: 'personal_finance', id: `2026-11-${d}` },
    };
  });
  const recent = Array.from({ length: 12 }, (_, i) => ({
    id: `tx-${i + 1}`,
    on_date: `2026-11-${String(28 - i).padStart(2, '0')}`,
    merchant: ['下北泽咖啡馆', '高田马场便当', '新宿纪伊国屋', '全家便利店', '电车通勤充值', '早稻田食堂', '文具店买笔记本', '超市采购', '药妆店日用品', '涩谷拉面', '咖啡豆补货', '洗衣房'][i],
    category: ['餐饮', '餐饮', '书籍', '日用', '交通', '餐饮', '日用', '日用', '日用', '餐饮', '餐饮', '日用'][i],
    direction: '支出',
    amount: 950 + i * 420,
    currency: 'JPY',
    amount_label: `-¥${(950 + i * 420).toLocaleString('ja-JP')}`,
    note: `测试流水 #${i + 1}`,
    ref: { kind: 'personal_finance', id: `tx-${i + 1}` },
  }));
  const partnerRecent = Array.from({ length: 10 }, (_, i) => ({
    id: `ptx-${i + 1}`,
    on_date: `2026-11-${String(28 - i).padStart(2, '0')}`,
    merchant: `卡牌进货批次 #${i + 1}`,
    category: '进货',
    direction: '支出',
    amount: 12000 + i * 1500,
    currency: 'JPY',
    amount_label: `-¥${(12000 + i * 1500).toLocaleString('ja-JP')}`,
    note: '合伙卡牌测试记录',
    ref: { kind: 'book_partner', id: `ptx-${i + 1}` },
  }));
  return {
    generated_at: new Date().toISOString(),
    personal_finance: {
      month_spent: 84620,
      month_spent_in_jpy: true,
      month_spent_by_currency: { JPY: 84620 },
      budget_total: 150000,
      budget_by_currency: { JPY: 150000 },
      budget_remaining: 65380,
      budget_remaining_by_currency: { JPY: 65380 },
      upcoming_sub_total: 6820,
      subscriptions_by_currency: { JPY: 6820 },
      currency: 'JPY',
      daily_series: days,
      categories: [
        { name: '餐饮与咖啡', amount: 34200, currency: 'JPY', ratio: 0.40 },
        { name: '交通与通勤', amount: 16800, currency: 'JPY', ratio: 0.20 },
        { name: '日用与杂货', amount: 15420, currency: 'JPY', ratio: 0.18 },
        { name: '书籍与工具', amount: 11380, currency: 'JPY', ratio: 0.14 },
        { name: '固定订阅', amount: 6820, currency: 'JPY', ratio: 0.08 },
      ],
      recent_items: recent,
    },
    books: {
      daigou: {
        outstanding_by_currency: { JPY: 18500 },
        paid_by_currency: { JPY: 42000 },
        paid_month_by_currency: { JPY: 18500 },
        back_by_currency: { JPY: 23500 },
        count: 4,
        items: [],
      },
      partner: {
        book: '合伙卡牌',
        profit_jpy: 48600,
        received_30d: 186000,
        orders_30d: 19,
        spent_30d: 88800,
        series: days.map((d) => ({ date: d.date, revenue: d.amount * 3, count: 2 })),
        categories: [
          { name: '秋叶原进货', amount: 64000, currency: 'JPY', ratio: 0.72 },
          { name: '快递与耗材', amount: 24800, currency: 'JPY', ratio: 0.28 },
        ],
        recent_items: partnerRecent,
      },
      own: {
        book: '自营生意',
        profit_jpy: 19200,
        received_30d: 54000,
        orders_30d: 7,
        spent_30d: 34800,
        series: days.map((d) => ({ date: d.date, revenue: d.amount, count: 1 })),
        categories: [{ name: '周边进货', amount: 34800, currency: 'JPY', ratio: 1 }],
        recent_items: [],
      },
    },
    mercari_studio: { in_transit_total: 32400 },
  };
}

// 可控的多订阅流式作业（复刻 hakoniwa/plain_chat.py 的 _live_job + /events?after=N）
const STREAM_CHUNKS = [
  '我看了一下你 11 月的个人收支账本：',
  '我看了一下你 11 月的个人收支账本：\n\n1. 本月已经花了 ¥84,620，占预算 ¥150,000 的 56%，节奏很稳。',
  '我看了一下你 11 月的个人收支账本：\n\n1. 本月已经花了 ¥84,620，占预算 ¥150,000 的 56%，节奏很稳。\n2. 餐饮与咖啡占 40%（¥34,200），主要是下北泽咖啡馆和日常便当。',
  '我看了一下你 11 月的个人收支账本：\n\n1. 本月已经花了 ¥84,620，占预算 ¥150,000 的 56%，节奏很稳。\n2. 餐饮与咖啡占 40%（¥34,200），主要是下北泽咖啡馆和日常便当。\n3. 固定订阅合计 ¥6,820，没有漏记的大额扣款。',
  '我看了一下你 11 月的个人收支账本：\n\n1. 本月已经花了 ¥84,620，占预算 ¥150,000 的 56%，节奏很稳。\n2. 餐饮与咖啡占 40%（¥34,200），主要是下北泽咖啡馆和日常便当。\n3. 固定订阅合计 ¥6,820，没有漏记的大额扣款。\n\n接下来两周的建议：',
  '我看了一下你 11 月的个人收支账本：\n\n1. 本月已经花了 ¥84,620，占预算 ¥150,000 的 56%，节奏很稳。\n2. 餐饮与咖啡占 40%（¥34,200），主要是下北泽咖啡馆和日常便当。\n3. 固定订阅合计 ¥6,820，没有漏记的大额扣款。\n\n接下来两周的建议：\n- 预算还剩 ¥65,380，每天控制在 ¥4,000 以内就很宽松。',
  '我看了一下你 11 月的个人收支账本：\n\n1. 本月已经花了 ¥84,620，占预算 ¥150,000 的 56%，节奏很稳。\n2. 餐饮与咖啡占 40%（¥34,200），主要是下北泽咖啡馆和日常便当。\n3. 固定订阅合计 ¥6,820，没有漏记的大额扣款。\n\n接下来两周的建议：\n- 预算还剩 ¥65,380，每天控制在 ¥4,000 以内就很宽松。\n- 合伙卡牌那本账我帮你隔开了，不会混进个人生活支出里。',
  '我看了一下你 11 月的个人收支账本：\n\n1. 本月已经花了 ¥84,620，占预算 ¥150,000 的 56%，节奏很稳。\n2. 餐饮与咖啡占 40%（¥34,200），主要是下北泽咖啡馆和日常便当。\n3. 固定订阅合计 ¥6,820，没有漏记的大额扣款。\n\n接下来两周的建议：\n- 预算还剩 ¥65,380，每天控制在 ¥4,000 以内就很宽松。\n- 合伙卡牌那本账我帮你隔开了，不会混进个人生活支出里。\n- 周末如果要买新书或补咖啡豆，直接在账本里点「+ 记一笔」就行。',
  '我看了一下你 11 月的个人收支账本：\n\n1. 本月已经花了 ¥84,620，占预算 ¥150,000 的 56%，节奏很稳。\n2. 餐饮与咖啡占 40%（¥34,200），主要是下北泽咖啡馆和日常便当。\n3. 固定订阅合计 ¥6,820，没有漏记的大额扣款。\n\n接下来两周的建议：\n- 预算还剩 ¥65,380，每天控制在 ¥4,000 以内就很宽松。\n- 合伙卡牌那本账我帮你隔开了，不会混进个人生活支出里。\n- 周末如果要买新书或补咖啡豆，直接在账本里点「+ 记一笔」就行。\n\n需要我把下周的餐饮预算细分成每日提醒吗？',
  '我看了一下你 11 月的个人收支账本：\n\n1. 本月已经花了 ¥84,620，占预算 ¥150,000 的 56%，节奏很稳。\n2. 餐饮与咖啡占 40%（¥34,200），主要是下北泽咖啡馆和日常便当。\n3. 固定订阅合计 ¥6,820，没有漏记的大额扣款。\n\n接下来两周的建议：\n- 预算还剩 ¥65,380，每天控制在 ¥4,000 以内就很宽松。\n- 合伙卡牌那本账我帮你隔开了，不会混进个人生活支出里。\n- 周末如果要买新书或补咖啡豆，直接在账本里点「+ 记一笔」就行。\n\n需要我把下周的餐饮预算细分成每日提醒吗？\n\n另外，11/28 那笔下北泽咖啡馆的消费我已经归类到餐饮与咖啡里了，点击右侧分类条就可以直接核对原件凭条。',
];

function createHarnessServer() {
  let nextId = 800;
  const threads = new Map([
    [71, {
      id: 71,
      title: '11 月个人收支复盘',
      updated_at: ago(2),
      unread: false,
      pin: 'main',
      archived: false,
      messages: [
        { id: 711, parent_id: null, role: 'user', status: 'done', parts: textPart('这个月餐饮花了多少？'), at: ago(4) },
        { id: 712, parent_id: 711, role: 'assistant', status: 'done', parts: textPart('11 月餐饮与咖啡一共 ¥34,200，占全部支出的 40%。'), at: ago(4) },
      ],
    }],
  ]);
  const info = (t) => ({ id: t.id, title: t.title, model: 'fixture-model', archived: false, updated_at: t.updated_at, preview: '', unread: t.unread, pin: t.pin });
  const liveJobs = new Map();
  const stats = { mediaStatus: 0, mediaHits: [], bubblePosts: 0, threadMsgPosts: 0, eventsSubscribes: 0, stopPosts: 0, obsFetches: 0 };

  function startStreamJob(t, parentId, said, { chunks = STREAM_CHUNKS, gapMs = 130, waitMs = 200 } = {}) {
    const user = { id: nextId++, parent_id: parentId, role: 'user', status: 'done', parts: textPart(said), created_at: new Date().toISOString(), at: new Date().toISOString() };
    const her = { id: nextId++, parent_id: user.id, role: 'assistant', status: 'streaming', parts: [], created_at: new Date().toISOString(), at: new Date().toISOString() };
    t.messages.push(user, her);
    t.updated_at = new Date().toISOString();

    const job = {
      id: her.id,
      thread: t,
      her,
      events: [],
      subs: new Set(),
      done: false,
      stopped: false,
      timers: [],
    };
    liveJobs.set(her.id, job);

    const push = (name, data) => {
      const seq = job.events.length + 1;
      const ev = { seq, name, data };
      job.events.push(ev);
      const frame = `id: ${seq}\nevent: ${name}\ndata: ${JSON.stringify(data)}\n\n`;
      for (const res of [...job.subs]) {
        try { res.write(frame); } catch { job.subs.delete(res); }
      }
      if (name === 'done' || name === 'error') {
        job.done = true;
        for (const res of [...job.subs]) {
          try { res.end(); } catch { /* ignore */ }
        }
        job.subs.clear();
      }
    };

    push('start', { thread: info(t), user, assistant: { id: her.id, model: 'fixture-model', created_at: her.created_at } });
    job.timers.push(setTimeout(() => {
      if (job.done) return;
      push('nijika', { message_id: her.id, text: '', said: '', status: '正在核对 11 月收支明细…', steps: [{ label: '读取个人收支', ok: true }], ops: [] });
    }, 30));

    chunks.forEach((chunk, idx) => {
      const timer = setTimeout(() => {
        if (job.done) return;
        her.parts = textPart(chunk);
        push('nijika', { message_id: her.id, text: chunk, said: '', status: '', steps: [{ label: '读取个人收支', ok: true }], ops: [] });
        if (idx === chunks.length - 1) {
          const doneTimer = setTimeout(() => {
            if (job.done) return;
            her.status = 'done';
            her.parts = textPart(chunk);
            push('done', { message: her });
          }, gapMs);
          job.timers.push(doneTimer);
        }
      }, waitMs + idx * gapMs);
      job.timers.push(timer);
    });

    job.stop = () => {
      if (job.done) return;
      job.stopped = true;
      for (const tm of job.timers) clearTimeout(tm);
      job.timers = [];
      her.status = 'stopped';
      if (!her.parts.length) her.parts = textPart('');
      push('done', { message: her });
    };

    return job;
  }

  function attachSse(res, job, after = 0) {
    res.writeHead(200, { 'content-type': 'text/event-stream', 'cache-control': 'no-store', connection: 'keep-alive' });
    for (const ev of job.events) {
      if (ev.seq > after) res.write(`id: ${ev.seq}\nevent: ${ev.name}\ndata: ${JSON.stringify(ev.data)}\n\n`);
    }
    if (job.done) { res.end(); return; }
    job.subs.add(res);
    res.on('close', () => job.subs.delete(res));
  }

  function readBody(req) {
    return new Promise((resolve) => {
      let raw = '';
      req.on('data', (c) => { raw += c; });
      req.on('end', () => { try { resolve(JSON.parse(raw || '{}')); } catch { resolve({}); } });
    });
  }

  const server = http.createServer(async (req, res) => {
    const url = new URL(req.url || '/', 'http://127.0.0.1');
    const json = (body, code = 200) => { res.writeHead(code, { 'content-type': 'application/json' }); res.end(JSON.stringify(body)); };
    if (url.pathname === '/warm') { res.writeHead(200, { 'content-type': 'text/html' }); res.end('<!doctype html>'); return; }
    if (url.pathname.startsWith('/api/chat/files/') || url.pathname === '/api/atelier/images/42/image') {
      stats.mediaHits.push(req.url);
      const cache = stats.mediaStatus ? 'private, no-store' : 'private, max-age=31536000, immutable';
      res.writeHead(stats.mediaStatus || 200, { 'content-type': 'image/png', 'cache-control': cache });
      res.end(stats.mediaStatus === 403 ? undefined : Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=', 'base64'));
      return;
    }
    if (url.pathname === '/hk-harness.html') { res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' }); res.end(HTML); return; }
    if (url.pathname === '/api/observatory/snapshot') {
      stats.obsFetches += 1;
      json(makeObservatoryPayload());
      return;
    }
    if (url.pathname === '/api/chat/current') {
      const t = threads.get(71);
      const last = [...t.messages].reverse().find((m) => m.role === 'user');
      json({ thread: info(t), main_thread: info(t), spoken_at: last?.at || ago(2), fresh: true });
      return;
    }
    if (url.pathname === '/api/chat/threads' && req.method === 'GET') {
      const list = [...threads.values()].map(info);
      json({ threads: list, pinned: list.filter((x) => x.pin === 'main'), more: false });
      return;
    }
    const one = url.pathname.match(/^\/api\/chat\/threads\/(\d+)$/);
    if (one && req.method === 'GET') {
      const t = threads.get(Number(one[1]));
      if (!t) { json({ detail: '没有这段对话' }, 404); return; }
      json({ thread: info(t), messages: t.messages, has_more: false, earliest_id: t.messages[0]?.id ?? null });
      return;
    }
    const sendThread = url.pathname.match(/^\/api\/chat\/threads\/(\d+)\/messages$/);
    if (sendThread && req.method === 'POST') {
      stats.threadMsgPosts += 1;
      const body = await readBody(req);
      const t = threads.get(Number(sendThread[1])) || threads.get(71);
      const parent = body.parent_id ?? t.messages[t.messages.length - 1]?.id ?? null;
      const slow = String(body.text || '').includes('[SLOW]');
      const tag = String(body.text || '').includes('下月餐饮上限') ? '【下月餐饮上限方案】' : '【整页回复】';
      const chunks = STREAM_CHUNKS.map((c, idx) => `${tag}第 ${idx + 1} 段\n${c}`);
      const job = startStreamJob(t, parent, body.text || '测试', { chunks, gapMs: slow ? 260 : 120, waitMs: slow ? 220 : 140 });
      attachSse(res, job, 0);
      return;
    }
    if (url.pathname === '/api/chat/bubble' && req.method === 'POST') {
      stats.bubblePosts += 1;
      const body = await readBody(req);
      const t = threads.get(body.thread_id) || threads.get(71);
      const parent = t.messages[t.messages.length - 1]?.id ?? null;
      const slow = String(body.text || '').includes('[SLOW]');
      const chunks = slow
        ? STREAM_CHUNKS.map((c, idx) => `【气泡在途流】第 ${idx + 1} 段\n${c}`)
        : STREAM_CHUNKS;
      const job = startStreamJob(t, parent, body.text || '测试', { chunks, gapMs: slow ? 260 : 110, waitMs: slow ? 220 : 150 });
      attachSse(res, job, 0);
      return;
    }
    const evMatch = url.pathname.match(/^\/api\/chat\/messages\/(\d+)\/events$/);
    if (evMatch && req.method === 'GET') {
      stats.eventsSubscribes += 1;
      const mid = Number(evMatch[1]);
      const after = Number(url.searchParams.get('after') || 0);
      const job = liveJobs.get(mid);
      if (job) { attachSse(res, job, after); return; }
      const msg = [...threads.values()].flatMap((t) => t.messages).find((m) => m.id === mid);
      res.writeHead(200, { 'content-type': 'text/event-stream', 'cache-control': 'no-store' });
      res.end(`id: ${after + 1}\nevent: done\ndata: ${JSON.stringify({ message: msg || { id: mid, status: 'done', parts: [] } })}\n\n`);
      return;
    }
    const stopMatch = url.pathname.match(/^\/api\/chat\/messages\/(\d+)\/stop$/);
    if (stopMatch && req.method === 'POST') {
      stats.stopPosts += 1;
      const job = liveJobs.get(Number(stopMatch[1]));
      job?.stop?.();
      json({ ok: true });
      return;
    }
    if (url.pathname === '/api/cellar/detail') {
      json({ title: '测试原件核对单', kind: url.searchParams.get('kind') || '', summary: '隔离测试明细', rows: [{ label: '商户', value: '下北泽咖啡馆' }] });
      return;
    }
    if (url.pathname === '/api/chat/unread') { json({ threads: 0 }); return; }
    if (url.pathname === '/api/say/her') { json({ offer: null }); return; }
    if (url.pathname === '/api/chat/models') { json({ models: ['fixture-model'], default: 'fixture-model' }); return; }
    if (url.pathname === '/api/chat/her') { json({ online: true, ever: true, last_seen_at: null, line: '' }); return; }
    if (url.pathname === '/api/chat/side') { json({ topics: [], outline: [], remembers: [], remembers_total: 0, her: null, made: [] }); return; }
    if (url.pathname === '/api/space/wallpaper') { json({ url: '', revision: '' }); return; }
    if (url.pathname === '/api/space/desk') { json({ version: 1, manifest: { lead_compass: null, curated_cards: [] } }); return; }
    if (url.pathname === '/api/space/companion_pulse') { json({ upcoming_schedule: [], hit_wishes: [], due_soon: [] }); return; }
    if (url.pathname === '/api/space/stream') {
      res.writeHead(200, { 'content-type': 'text/event-stream', 'cache-control': 'no-store' });
      res.write(': ok\n\n');
      return;
    }
    if (url.pathname.startsWith('/api/')) { json(url.pathname === '/api/subscriptions' ? [] : {}); return; }
    const rel = url.pathname.startsWith('/static/') ? path.resolve(STATIC, url.pathname.slice('/static/'.length)) : null;
    if (!rel || !rel.startsWith(STATIC + path.sep)) { res.writeHead(404); res.end(); return; }
    fs.readFile(rel, (err, data) => {
      if (err) { res.writeHead(404); res.end(); return; }
      res.writeHead(200, { 'content-type': TYPES[path.extname(rel)] || 'application/octet-stream' });
      res.end(data);
    });
  });
  return { server, stats, threads, liveJobs };
}

const wait = (ms) => new Promise((r) => setTimeout(r, ms));

async function boot(page, port, hash) {
  await page.goto(`http://127.0.0.1:${port}/hk-harness.html${hash}`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError, null, { timeout: 25000 });
  const err = await page.evaluate(() => document.documentElement.dataset.spaceError || '');
  assert.equal(err, '', `启动失败: ${err}`);
}

async function snapShot(page, name) {
  if (!EVIDENCE_DIR) return;
  fs.mkdirSync(EVIDENCE_DIR, { recursive: true });
  await page.screenshot({ path: path.join(EVIDENCE_DIR, name) });
}

// 场景 1（首要验收）：个人收支原位不动、气泡常开，流式分块回复全程测气泡与账页是否闪烁/卸载/隐藏/重建/跳顶/不可交互
async function runStreamingFlickerCheck(browser, port, report) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } }); // 正常开启动画
  const pageErrors = [];
  page.on('pageerror', (e) => pageErrors.push(String(e)));

  await boot(page, port, '#/space/economy');
  await page.waitForSelector('.sp-obs-recent-card .sp-tx-row', { timeout: 10000 });
  await wait(250);

  // 确认账页可滚动，滚到一个非顶部位置
  const scrollSetup = await page.evaluate(() => {
    const main = document.querySelector('.sp-stage-main');
    const obs = document.querySelector('.sp-obs-posture');
    const scroller = (obs && obs.scrollHeight > obs.clientHeight + 20) ? obs : main;
    const before = scroller ? scroller.scrollTop : 0;
    const target = scroller ? Math.min(220, Math.max(80, scroller.scrollHeight - scroller.clientHeight)) : 0;
    if (scroller) scroller.scrollTop = target;
    return {
      scrollerClass: scroller?.className || '',
      scrollHeight: scroller?.scrollHeight || 0,
      clientHeight: scroller?.clientHeight || 0,
      before,
      after: scroller?.scrollTop || 0,
    };
  });
  await wait(120);

  // 点击顶栏「打开对话」呼出小气泡，后续不再点开关、不切页
  await page.locator('.sp-chat-toggle').click();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.classList.contains('is-chat-summoned'), null, { timeout: 5000 });
  await wait(220);
  await snapShot(page, 's1-01-bubble-summoned.png');

  // 挂入全量 DOM + 动画 + 样式探针
  await page.evaluate(() => {
    const stage = document.querySelector('.sp-stage-main');
    const stream = document.querySelector('.sp-chat-stream');
    const root = document.querySelector('.hk-space-root');
    const obs = document.querySelector('.sp-obs-posture');
    const scroller = (obs && obs.scrollHeight > obs.clientHeight + 20) ? obs : stage;

    window.__probe = {
      phase: 'before-send',
      startedAt: performance.now(),
      initialScrollTop: scroller?.scrollTop ?? 0,
      turnAddedAfterFirst: 0,
      turnRemovedAfterFirst: 0,
      turnAnimStartsAfterFirst: 0,
      bubbleAnimStartsAfterFirst: 0,
      dockAnimStarts: 0,
      stageColumnRebuilds: 0,
      underBubbleClassFlips: 0,
      maxUnderBubbleCount: 0,
      maxHiddenObsCards: 0,
      samples: [],
      firstChunkSeen: false,
      firstReplyNodeRef: null,
      replyNodeReplacedCount: 0,
      allAnimEvents: [],
      underBubbleSnapshots: [],
    };
    const P = window.__probe;

    const animHandler = (e) => {
      const name = e.animationName || '';
      P.allAnimEvents.push({ t: Math.round(performance.now() - P.startedAt), name, phase: P.phase, cls: e.target?.className || '' });
      if (name === 'spDockIn') P.dockAnimStarts += 1;
      if (P.firstChunkSeen) {
        if (name === 'spTurnIn') P.turnAnimStartsAfterFirst += 1;
        if (name === 'spBubbleIn') P.bubbleAnimStartsAfterFirst += 1;
      }
    };
    root.addEventListener('animationstart', animHandler, true);

    const streamMo = new MutationObserver((recs) => {
      for (const r of recs) {
        if (r.type !== 'childList') continue;
        for (const n of r.removedNodes) {
          if (n.nodeType === 1 && n.classList?.contains('sp-turn') && P.firstChunkSeen) P.turnRemovedAfterFirst += 1;
        }
        for (const n of r.addedNodes) {
          if (n.nodeType === 1 && n.classList?.contains('sp-turn') && P.firstChunkSeen) P.turnAddedAfterFirst += 1;
        }
      }
    });
    if (stream) streamMo.observe(stream, { childList: true });

    const stageMo = new MutationObserver((recs) => {
      for (const r of recs) {
        if (r.type === 'childList') {
          for (const n of r.removedNodes) {
            if (n.nodeType === 1 && (n.classList?.contains('sp-obs-column') || n.classList?.contains('sp-obs-body'))) {
              P.stageColumnRebuilds += 1;
            }
          }
        } else if (r.type === 'attributes' && r.attributeName === 'class') {
          const el = r.target;
          const prev = String(r.oldValue || '').split(/\s+/).includes('is-under-bubble');
          const cur = el.classList?.contains('is-under-bubble');
          if (prev !== cur) P.underBubbleClassFlips += 1;
        }
      }
    });
    if (stage) stageMo.observe(stage, { childList: true, subtree: true, attributes: true, attributeOldValue: true, attributeFilter: ['class'] });

    const sampleOnce = () => {
      const replyTurn = document.querySelector('.sp-chat-bubble .sp-turn.is-nijika.is-last');
      const replyText = replyTurn?.querySelector('.sp-turn-text')?.textContent || '';
      if (!P.firstChunkSeen && replyTurn && replyText.includes('11 月的个人收支')) {
        P.firstChunkSeen = true;
        P.firstReplyNodeRef = replyTurn;
        P.phase = 'streaming';
      }
      if (P.firstReplyNodeRef && replyTurn && replyTurn !== P.firstReplyNodeRef) {
        P.replyNodeReplacedCount += 1;
        P.firstReplyNodeRef = replyTurn;
      }
      const replyOp = replyTurn ? parseFloat(getComputedStyle(replyTurn).opacity) : null;
      const bubbleEl = document.querySelector('.sp-chat-bubble');
      const bubbleHidden = Boolean(bubbleEl?.hidden);
      const underNodes = [...document.querySelectorAll('.sp-stage-main .is-under-bubble')];
      if (underNodes.length > P.maxUnderBubbleCount) P.maxUnderBubbleCount = underNodes.length;

      const obsBlocks = [...document.querySelectorAll('.sp-kpi-strip, .sp-obs-split, .sp-obs-chart-card, .sp-obs-side-card, .sp-obs-recent-card, .sp-tx-row')];
      const hiddenBlocks = obsBlocks.filter((b) => {
        const cs = getComputedStyle(b);
        return parseFloat(cs.opacity) < 0.85 || cs.visibility === 'hidden' || cs.display === 'none' || cs.pointerEvents === 'none';
      });
      if (hiddenBlocks.length > P.maxHiddenObsCards) P.maxHiddenObsCards = hiddenBlocks.length;
      if (underNodes.length > 0 && P.underBubbleSnapshots.length < 6) {
        P.underBubbleSnapshots.push({
          t: Math.round(performance.now() - P.startedAt),
          classes: underNodes.map((n) => n.className),
        });
      }
      P.samples.push({
        t: Math.round(performance.now() - P.startedAt),
        phase: P.phase,
        len: replyText.length,
        replyOp,
        bubbleHidden,
        scrollTop: scroller?.scrollTop ?? 0,
        underCount: underNodes.length,
        hiddenObsCards: hiddenBlocks.length,
      });
    };
    P.timer = setInterval(sampleOnce, 35);
    P.stop = () => { clearInterval(P.timer); streamMo.disconnect(); stageMo.disconnect(); root.removeEventListener('animationstart', animHandler, true); };
  });

  // 发送一条会触发 10 块流式长回复的消息
  await page.locator('.sp-omni-input').fill('帮我总结 11 月个人收支并给接下来两周建议');
  await page.keyboard.press('Enter');
  await page.waitForSelector('.sp-chat-bubble:not([hidden]) .sp-turn.is-nijika', { timeout: 5000 });
  await snapShot(page, 's1-02-waiting.png');

  // 关键帧抓拍：首块、中段、多行换行后、完成
  await page.waitForFunction(() => (document.querySelector('.sp-chat-bubble .sp-turn.is-nijika.is-last')?.textContent || '').includes('11 月的个人收支'), null, { timeout: 6000 });
  await snapShot(page, 's1-03-chunk-early.png');

  await page.waitForFunction(() => (document.querySelector('.sp-chat-bubble .sp-turn.is-nijika.is-last')?.textContent || '').includes('接下来两周的建议'), null, { timeout: 6000 });
  await snapShot(page, 's1-04-chunk-mid.png');

  // 流式进行中：实测气泡本体之外右侧分类条和账页滚动是否正常可见、命中、可滚
  const midHit = await page.evaluate(() => {
    const bubbleR = document.querySelector('.sp-chat-bubble')?.getBoundingClientRect();
    const barR = document.querySelector('.sp-omni-bar')?.getBoundingClientRect();
    const sideCard = document.querySelector('.sp-obs-side-card');
    const chartCard = document.querySelector('.sp-obs-chart-card');
    const recentCard = document.querySelector('.sp-obs-recent-card');
    const midTxRow = document.querySelectorAll('.sp-obs-recent-card .sp-tx-row')[3] || null;
    const infoOf = (el) => {
      if (!el) return null;
      const r = el.getBoundingClientRect();
      const cs = getComputedStyle(el);
      const px = Math.min(window.innerWidth - 10, Math.max(10, r.right - 24));
      const py = Math.min(window.innerHeight - 10, Math.max(80, r.top + Math.min(20, r.height / 2)));
      const hit = document.elementFromPoint(px, py);
      const inBubble = Boolean(bubbleR && px >= bubbleR.left && px <= bubbleR.right && py >= bubbleR.top && py <= bubbleR.bottom)
        || Boolean(barR && px >= barR.left && px <= barR.right && py >= barR.top && py <= barR.bottom);
      return {
        opacity: parseFloat(cs.opacity),
        pointerEvents: cs.pointerEvents,
        markedUnder: el.classList.contains('is-under-bubble') || Boolean(el.closest('.is-under-bubble')),
        probePoint: { x: Math.round(px), y: Math.round(py), inBubble },
        hitInsideTarget: Boolean(hit && (el === hit || el.contains(hit))),
        hitClass: hit?.className || hit?.tagName || '',
      };
    };
    return { sideCard: infoOf(sideCard), chartCard: infoOf(chartCard), recentCard: infoOf(recentCard), midTxRow: infoOf(midTxRow) };
  });

  await page.waitForFunction(() => (document.querySelector('.sp-chat-bubble .sp-turn.is-nijika.is-last')?.textContent || '').includes('核对原件凭条')
    && !document.querySelector('.sp-chat-bubble .sp-turn.is-pending'), null, { timeout: 10000 });
  await page.evaluate(() => { window.__probe.phase = 'done'; });
  await wait(450); // 覆盖 onRunFinished -> refreshObservatory 刷新窗口
  await snapShot(page, 's1-05-stream-done.png');

  const diag = await page.evaluate(() => {
    window.__probe.stop();
    const P = window.__probe;
    const streamSamples = P.samples.filter((s) => s.phase === 'streaming' || s.phase === 'done');
    const ops = streamSamples.map((s) => s.replyOp).filter((v) => v != null);
    const minReplyOp = ops.length ? Math.min(...ops) : 0;
    let opacityDrops = 0;
    for (let i = 1; i < ops.length; i += 1) {
      if (ops[i] < ops[i - 1] - 0.05) opacityDrops += 1;
    }
    const steadyOps = ops.slice(Math.min(3, ops.length));
    const minSteadyOp = steadyOps.length ? Math.min(...steadyOps) : minReplyOp;
    const scrollValues = P.samples.map((s) => s.scrollTop);
    const minScroll = scrollValues.length ? Math.min(...scrollValues) : 0;
    const maxScroll = scrollValues.length ? Math.max(...scrollValues) : 0;
    return {
      initialScrollTop: P.initialScrollTop,
      minScroll,
      maxScroll,
      scrollDelta: Math.max(Math.abs(minScroll - P.initialScrollTop), Math.abs(maxScroll - P.initialScrollTop)),
      turnAddedAfterFirst: P.turnAddedAfterFirst,
      turnRemovedAfterFirst: P.turnRemovedAfterFirst,
      replyNodeReplacedCount: P.replyNodeReplacedCount,
      turnAnimStartsAfterFirst: P.turnAnimStartsAfterFirst,
      bubbleAnimStartsAfterFirst: P.bubbleAnimStartsAfterFirst,
      dockAnimStarts: P.dockAnimStarts,
      minReplyOp,
      minSteadyOp,
      opacityDrops,
      stageColumnRebuilds: P.stageColumnRebuilds,
      underBubbleClassFlips: P.underBubbleClassFlips,
      maxUnderBubbleCount: P.maxUnderBubbleCount,
      maxHiddenObsCards: P.maxHiddenObsCards,
      underBubbleSnapshots: P.underBubbleSnapshots,
      sampleCount: P.samples.length,
    };
  });

  // 完成后实测：气泡之外右侧区域能滚、点右侧分类条能真正打开原件抽屉
  const scrollBeforeWheel = await page.evaluate(() => {
    const obs = document.querySelector('.sp-obs-posture');
    const stage = document.querySelector('.sp-stage-main');
    const sc = (obs && obs.scrollHeight > obs.clientHeight + 20) ? obs : stage;
    return sc?.scrollTop ?? 0;
  });
  await page.mouse.move(1180, 320);
  await page.mouse.wheel(0, 140);
  await wait(160);
  const scrollAfterWheel = await page.evaluate(() => {
    const obs = document.querySelector('.sp-obs-posture');
    const stage = document.querySelector('.sp-stage-main');
    const sc = (obs && obs.scrollHeight > obs.clientHeight + 20) ? obs : stage;
    return sc?.scrollTop ?? 0;
  });

  // 点气泡外的右侧分类条，验证原件核对弹层能打开（不被遮挡/禁用）
  let outsideClickOpenedDialog = false;
  const sideBtn = page.locator('.sp-obs-side-card .sp-bar-row').first();
  if (await sideBtn.isVisible()) {
    try {
      await sideBtn.click({ timeout: 2500 });
      await page.waitForSelector('dialog[open]', { timeout: 2500 });
      outsideClickOpenedDialog = true;
      await page.keyboard.press('Escape');
      await wait(120);
    } catch {
      outsideClickOpenedDialog = false;
    }
  }

  report.scenario1 = { scrollSetup, diag, midHit, scrollBeforeWheel, scrollAfterWheel, outsideClickOpenedDialog, pageErrors };
  await page.close();

  if (!PROBE_ONLY) {
    assert.deepEqual(pageErrors, [], `场景1页面报错: ${pageErrors.join('\n')}`);
    assert.equal(diag.turnRemovedAfterFirst, 0, `流式增量期间气泡回复节点被销毁重挂 ${diag.turnRemovedAfterFirst} 次`);
    assert.equal(diag.replyNodeReplacedCount, 0, `流式回复节点被替换 ${diag.replyNodeReplacedCount} 次`);
    assert.equal(diag.turnAnimStartsAfterFirst, 0, `流式增量期间重播了 spTurnIn 入场动画 ${diag.turnAnimStartsAfterFirst} 次`);
    assert.equal(diag.bubbleAnimStartsAfterFirst, 0, `流式期间重播了 spBubbleIn 动画 ${diag.bubbleAnimStartsAfterFirst} 次`);
    assert.equal(diag.opacityDrops, 0, `流式回复期间气泡本体发生透明度回落闪烁（opacityDrops=${diag.opacityDrops}, minOpacity=${diag.minReplyOp}）`);
    assert.ok(diag.minSteadyOp >= 0.99, `流式回复期间气泡本体未稳定保持完全可见（minSteadyOp=${diag.minSteadyOp}, minOpacity=${diag.minReplyOp}）`);
    assert.equal(diag.stageColumnRebuilds, 0, `流式回复期间/完成后经济页被整页重建 ${diag.stageColumnRebuilds} 次`);
    assert.equal(diag.maxHiddenObsCards, 0, `经济页卡片/流水被隐藏或禁用（maxHiddenObsCards=${diag.maxHiddenObsCards}, under=${JSON.stringify(diag.underBubbleSnapshots)}）`);
    assert.equal(diag.maxUnderBubbleCount, 0, `账页元素仍被挂上 is-under-bubble（count=${diag.maxUnderBubbleCount}）`);
    assert.ok(diag.scrollDelta <= 4, `账页滚动位置漂移/跳顶（initial=${diag.initialScrollTop}, range=${diag.minScroll}..${diag.maxScroll}）`);
    assert.ok(midHit.sideCard?.opacity === 1 && midHit.sideCard?.hitInsideTarget, `流式期间气泡外右侧分类卡不可见或不可点: ${JSON.stringify(midHit.sideCard)}`);
    assert.ok(midHit.chartCard?.opacity === 1 && midHit.chartCard?.hitInsideTarget, `流式期间气泡外图表卡不可见或不可点: ${JSON.stringify(midHit.chartCard)}`);
    assert.ok(midHit.midTxRow?.opacity === 1 && midHit.midTxRow?.hitInsideTarget, `流式期间气泡外流水行右侧区域不可见或不可点: ${JSON.stringify(midHit.midTxRow)}`);
    assert.ok(scrollAfterWheel !== scrollBeforeWheel, `气泡打开时无法在气泡外滚动账页（before=${scrollBeforeWheel}, after=${scrollAfterWheel}）`);
    assert.equal(outsideClickOpenedDialog, true, '点击气泡外的分类条未能正常打开原件核对弹层');
  }
}

// 场景 2：气泡 → 整页 → 返回（草稿、同会话历史、在途流式回复、原账本滚动与轨道位置、不重发/重启）
async function runHandoffCheck(browser, port, stats, report) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const pageErrors = [];
  page.on('pageerror', (e) => pageErrors.push(String(e)));

  await boot(page, port, '#/space/economy');
  await page.waitForSelector('.sp-econ-track', { timeout: 10000 });

  // 2a: 切到「合伙卡牌」轨道并滚到中间，在气泡输入草稿 -> 点整页 -> 改草稿 -> 返回
  await page.locator('.sp-econ-track', { hasText: '合伙卡牌' }).click();
  await page.waitForFunction(() => document.querySelector('.sp-obs-posture')?.dataset.track === 'partner', null, { timeout: 5000 });
  await wait(120);
  const initialScroll = await page.evaluate(() => {
    const obs = document.querySelector('.sp-obs-posture');
    const stage = document.querySelector('.sp-stage-main');
    const sc = (obs && obs.scrollHeight > obs.clientHeight + 20) ? obs : stage;
    const t = sc ? Math.min(240, Math.max(80, sc.scrollHeight - sc.clientHeight)) : 0;
    if (sc) sc.scrollTop = t;
    return sc?.scrollTop ?? 0;
  });

  await page.locator('.sp-chat-toggle').click();
  await page.waitForFunction(() => /11 月个人收支复盘/.test(document.querySelector('.sp-omni-idle-hint')?.textContent || ''), null, { timeout: 5000 });
  await page.locator('.sp-omni-input').fill('帮我核对这周合伙卡牌的进货成本');
  const bubblePostsBefore = stats.bubblePosts;
  const threadPostsBefore = stats.threadMsgPosts;

  await page.locator('.sp-omni-hist-btn').click();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'talk', null, { timeout: 8000 });
  await page.waitForSelector('.ask-input', { timeout: 15000 });
  await wait(300);

  const inFullPageDraft = await page.locator('.ask-input').inputValue();
  const inFullPageText = await page.evaluate(() => document.querySelector('.ask-col')?.textContent || '');
  const noResendOnDraftHandoff = stats.bubblePosts === bubblePostsBefore && stats.threadMsgPosts === threadPostsBefore;
  // 在整页改草稿，然后按 Esc 返回经济页
  const editedDraft = '帮我核对这周合伙卡牌的进货成本（含快递与耗材）';
  await page.locator('.ask-input').fill(editedDraft);
  await page.locator('.ask-input').blur();
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'observatory', null, { timeout: 6000 });
  await wait(300);

  const afterBack2a = await page.evaluate(() => {
    const obs = document.querySelector('.sp-obs-posture');
    const stage = document.querySelector('.sp-stage-main');
    const sc = (obs && obs.scrollHeight > obs.clientHeight + 20) ? obs : stage;
    return {
      track: obs?.dataset.track || '',
      scrollTop: sc?.scrollTop ?? 0,
      summoned: Boolean(document.querySelector('.hk-space-root')?.classList.contains('is-chat-summoned')),
      bubbleVisible: Boolean(document.querySelector('.sp-chat-bubble:not([hidden])')),
      bubbleDraft: document.querySelector('.sp-omni-input')?.value || '',
      threadLabel: document.querySelector('.sp-chat-thread-label')?.textContent || '',
    };
  });

  // 2b: 气泡在途流式回复 -> 点「整页」接住在途流（不重发/不重启） -> 等完成
  await page.locator('.sp-omni-input').fill('[SLOW] 请分条列出本月收支明细');
  const postsBefore2b = { b: stats.bubblePosts, t: stats.threadMsgPosts };
  await page.keyboard.press('Enter');
  await page.waitForFunction(() => (document.querySelector('.sp-chat-bubble .sp-turn.is-nijika.is-last')?.textContent || '').includes('【气泡在途流】'), null, { timeout: 6000 });
  const textBeforeExpand = await page.evaluate(() => document.querySelector('.sp-chat-bubble .sp-turn.is-nijika.is-last .sp-turn-text')?.textContent || '');
  await snapShot(page, 's2-01-bubble-midstream.png');

  // 仍在流式回复期间点「整页」
  await page.locator('.sp-omni-hist-btn').click();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'talk', null, { timeout: 6000 });
  await snapShot(page, 's2-02-fullpage-midstream.png');

  // 整页必须接住在途回复并继续收到第 10 段完成，且无重复发送
  let fullPageCompletedStream = false;
  try {
    await page.waitForFunction(() => (document.querySelector('.ask-col')?.textContent || '').includes('【气泡在途流】第 10 段')
      && !document.querySelector('.ask-stop'), null, { timeout: 10000 });
    fullPageCompletedStream = true;
  } catch {
    fullPageCompletedStream = false;
  }
  const postsAfter2b = { b: stats.bubblePosts, t: stats.threadMsgPosts, ev: stats.eventsSubscribes };

  // 2c: 在整页发送一条新的慢速流式回复，未完成直接返回经济页 -> 气泡自动打开并接住在途流直到第 10 段完成
  let fullPageSent2c = false;
  try {
    await page.waitForFunction(() => !document.querySelector('.ask-stop') && Boolean(document.querySelector('.ask-input')), null, { timeout: 5000 });
    await page.locator('.ask-input').click({ timeout: 3000 });
    await page.locator('.ask-input').fill('[SLOW] 再帮我算一下下月餐饮上限');
    await page.waitForSelector('.ask-send[aria-label="发送"]:not([disabled])', { timeout: 4000 });
    await page.locator('.ask-send[aria-label="发送"]').click();
    await page.waitForFunction(() => (document.querySelector('.ask-col')?.textContent || '').includes('【下月餐饮上限方案】第 1 段'), null, { timeout: 6000 });
    fullPageSent2c = true;
  } catch {
    fullPageSent2c = false;
  }
  // 仍在流式中直接返回经济页
  await page.evaluate(() => { document.activeElement?.blur?.(); });
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'observatory', null, { timeout: 6000 });
  await wait(250);
  await snapShot(page, 's2-03-back-bubble-midstream.png');

  let backBubbleCompletedStream = false;
  try {
    await page.waitForFunction(() => {
      const el = document.querySelector('.sp-chat-bubble:not([hidden]) .sp-turn.is-nijika.is-last');
      return Boolean(el && !el.classList.contains('is-pending') && (el.textContent || '').includes('【下月餐饮上限方案】第 10 段'));
    }, null, { timeout: 10000 });
    backBubbleCompletedStream = true;
  } catch {
    backBubbleCompletedStream = false;
  }
  const backBubbleFinal = await page.evaluate(() => ({
    summoned: Boolean(document.querySelector('.hk-space-root')?.classList.contains('is-chat-summoned')),
    bubbleVisible: Boolean(document.querySelector('.sp-chat-bubble:not([hidden])')),
    lastText: document.querySelector('.sp-chat-bubble .sp-turn.is-nijika.is-last .sp-turn-text')?.textContent?.slice(0, 60) || '',
  }));

  report.scenario2 = {
    initialScroll,
    inFullPageDraft,
    hasSameThreadHistory: inFullPageText.includes('¥34,200'),
    noResendOnDraftHandoff,
    afterBack2a,
    textBeforeExpandLen: textBeforeExpand.length,
    postsBefore2b,
    postsAfter2b,
    fullPageCompletedStream,
    fullPageSent2c,
    backBubbleCompletedStream,
    backBubbleFinal,
    pageErrors,
  };
  await page.close();

  if (!PROBE_ONLY) {
    assert.deepEqual(pageErrors, [], `场景2页面报错: ${pageErrors.join('\n')}`);
    assert.equal(inFullPageDraft, '帮我核对这周合伙卡牌的进货成本', `切到整页丢失草稿: ${JSON.stringify(inFullPageDraft)}`);
    assert.equal(report.scenario2.hasSameThreadHistory, true, '整页未接住同一段对话历史');
    assert.equal(report.scenario2.noResendOnDraftHandoff, true, '草稿切换整页触发了重复发送');
    assert.equal(afterBack2a.track, 'partner', `返回经济页后轨道被重置: ${JSON.stringify(afterBack2a)}`);
    assert.ok(Math.abs(afterBack2a.scrollTop - initialScroll) <= 10, `返回经济页后滚动位置跳动: before=${initialScroll}, after=${afterBack2a.scrollTop}`);
    assert.equal(afterBack2a.bubbleDraft, editedDraft, `从整页返回气泡丢失草稿: ${JSON.stringify(afterBack2a.bubbleDraft)}`);
    assert.equal(postsAfter2b.b, postsBefore2b.b + 1, '在途回复切整页重复发起了 bubble 请求');
    assert.equal(postsAfter2b.t, postsBefore2b.t, '在途回复切整页重复发起了整页发送请求');
    assert.equal(fullPageCompletedStream, true, '在途流式回复切到整页后未能接续完成');
    assert.equal(fullPageSent2c, true, '整页发送新的慢速流式回复失败');
    assert.equal(backBubbleCompletedStream, true, '整页在途流式回复返回后，气泡未能接续完成');
  }
}

// 场景 3：快速反复开合、流式 Esc 停答、窄屏 390x844
async function runEdgeCasesCheck(browser, port, stats, report) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const pageErrors = [];
  page.on('pageerror', (e) => pageErrors.push(String(e)));

  await boot(page, port, '#/space/economy');
  await page.waitForSelector('.sp-obs-recent-card .sp-tx-row', { timeout: 10000 });
  // 快速反复开合 6 次
  for (let i = 0; i < 6; i += 1) {
    await page.locator('.sp-chat-toggle').click();
    await wait(45);
  }
  await wait(120);
  const summonedAfterEven = await page.evaluate(() => document.querySelector('.hk-space-root')?.classList.contains('is-chat-summoned'));

  // 呼出发送慢流式回复 -> Esc 停答 -> Esc 收起
  await page.locator('.sp-chat-toggle').click();
  await page.waitForSelector('.hk-space-root.is-chat-summoned .sp-omni-input', { timeout: 5000 });
  const stopBefore = stats.stopPosts;
  await page.locator('.sp-omni-input').fill('[SLOW] 测试中途 Esc 停答');
  await page.keyboard.press('Enter');
  await page.waitForSelector('.sp-chat-bubble:not([hidden]) .sp-turn.is-nijika', { timeout: 5000 });
  await wait(240);
  await page.keyboard.press('Escape');
  await wait(320);
  const afterEscStop = await page.evaluate(() => ({
    stopCalled: true,
    summoned: Boolean(document.querySelector('.hk-space-root')?.classList.contains('is-chat-summoned')),
    sendingBtnStop: Boolean(document.querySelector('.sp-omni-send-btn.is-stop')),
  }));
  await page.keyboard.press('Escape');
  await wait(160);
  const afterEscClose = await page.evaluate(() => Boolean(document.querySelector('.hk-space-root')?.classList.contains('is-chat-summoned')));
  await page.close();

  // 窄屏 390x844 流式回复不闪、不出屏、不重建
  const phone = await browser.newPage({ viewport: { width: 390, height: 844 } });
  phone.on('pageerror', (e) => pageErrors.push(`phone: ${e}`));
  await boot(phone, port, '#/space/economy');
  await phone.waitForSelector('.sp-obs-recent-card .sp-tx-row', { timeout: 10000 });
  await phone.locator('.sp-chat-toggle').click();
  await phone.waitForSelector('.hk-space-root.is-chat-summoned .sp-omni-input', { timeout: 5000 });
  await phone.evaluate(() => {
    window.__phoneAnim = 0;
    let firstSeen = false;
    const root = document.querySelector('.hk-space-root');
    root.addEventListener('animationstart', (e) => {
      if (firstSeen && e.animationName === 'spTurnIn') window.__phoneAnim += 1;
    }, true);
    const mo = new MutationObserver(() => {
      const t = document.querySelector('.sp-chat-bubble .sp-turn.is-nijika.is-last')?.textContent || '';
      if (t.includes('11 月的个人收支')) firstSeen = true;
    });
    const stream = document.querySelector('.sp-chat-stream');
    if (stream) mo.observe(stream, { childList: true, subtree: true, characterData: true });
  });
  await phone.locator('.sp-omni-input').fill('手机上测一下流式回复');
  await phone.keyboard.press('Enter');
  await phone.waitForFunction(() => (document.querySelector('.sp-chat-bubble .sp-turn.is-nijika.is-last')?.textContent || '').includes('核对原件凭条')
    && !document.querySelector('.sp-chat-bubble .sp-turn.is-pending'), null, { timeout: 10000 });
  await wait(250);
  const phoneFit = await phone.evaluate(() => {
    const b = document.querySelector('.sp-chat-bubble')?.getBoundingClientRect();
    const bar = document.querySelector('.sp-omni-bar')?.getBoundingClientRect();
    return {
      animReplay: window.__phoneAnim,
      sideways: document.documentElement.scrollWidth > window.innerWidth + 1,
      bubbleOk: Boolean(b && b.left >= 0 && b.right <= window.innerWidth + 1 && b.top >= 50),
      barOk: Boolean(bar && bar.right <= window.innerWidth + 1 && bar.bottom <= window.innerHeight + 1),
    };
  });
  await snapShot(phone, 's3-01-phone-done.png');
  await phone.close();

  report.scenario3 = {
    summonedAfterEven,
    stopDelta: stats.stopPosts - stopBefore,
    afterEscStop,
    afterEscClose,
    phoneFit,
    pageErrors,
  };

  if (!PROBE_ONLY) {
    assert.deepEqual(pageErrors, [], `场景3页面报错: ${pageErrors.join('\n')}`);
    assert.equal(summonedAfterEven, false, '快速开合 6 次后状态错乱');
    assert.equal(afterEscStop.sendingBtnStop, false, '流式回复中按 Esc 未停止回答');
    assert.equal(afterEscClose, false, '停答后再按 Esc 未收起说话栏');
    assert.equal(phoneFit.animReplay, 0, `手机流式期间重播 spTurnIn ${phoneFit.animReplay} 次`);
    assert.equal(phoneFit.sideways, false, '手机窄屏出现横向溢出');
    assert.equal(phoneFit.bubbleOk && phoneFit.barOk, true, `手机窄屏气泡或输入栏越界: ${JSON.stringify(phoneFit)}`);
  }
}

// 真实同源缓存，不用 page.route（会关闭浏览器缓存）。用升级前的一年旧头预热，
// 切到已不可用的资源后，缩略图和报告都应回源；恢复后不必重发消息。
async function checkPrivateMedia(browser, port, threads, stats) {
  const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
  const errors = [];
  page.on('pageerror', err => errors.push(err.message));
  const urls = ['/api/chat/files/direct', '/api/chat/files/inline', '/api/atelier/images/42/image', '/api/chat/files/report'];
  const messages = threads.get(71).messages;
  messages.push({ id: 713, parent_id: 712, role: 'assistant', status: 'done', parts: [
    { type: 'text', text: '![缩略](/api/chat/files/inline) ![画桌](/api/atelier/images/42/image) [报告](/api/chat/files/report) [站外](https://example.com/api/chat/files/ext)' },
    { type: 'image', file_id: 'direct', name: '原始附件' },
  ] });
  try {
    await page.goto(`http://127.0.0.1:${port}/warm`);
    await page.evaluate(urls => Promise.all(urls.map(url => {
      const img = new Image(); img.src = url; return img.decode();
    })), urls);
    stats.mediaHits.length = 0;
    stats.mediaStatus = 403;
    await boot(page, port, '#/space');
    await page.locator('.sp-chat-toggle').click();
    await page.locator('.sp-omni-idle-hint.is-openable').click();
    const bubble = page.locator('.sp-chat-bubble');
    const report = bubble.getByText('报告', { exact: true });
    await report.waitFor({ timeout: 3000 });
    const widths = root => root.locator('img').evaluateAll(imgs => Promise.all(imgs.map(async img => {
      await img.decode().catch(() => {}); return img.naturalWidth;
    })));
    assert.deepEqual(await widths(bubble), [0, 0, 0], '气泡不应显示已撤回的旧图');
    assert.equal(await report.evaluate(async a => (await fetch(a.href)).status), 403);
    assert.equal(await bubble.getByText('站外').getAttribute('href'), 'https://example.com/api/chat/files/ext');
    assert.deepEqual([...new Set(stats.mediaHits)].sort(), urls.map(url => url + '?protected=09').sort());
    await page.locator('.sp-omni-hist-btn').click();
    const answer = page.locator('.ask-answer[data-msg-id="713"]');
    await page.waitForFunction(() => document.querySelectorAll('.ask-answer[data-msg-id="713"] .ask-chip').length === 3, null, { timeout: 5000 });
    stats.mediaStatus = 200;
    await answer.getByRole('button', { name: /重试：原始附件/ }).click();
    await answer.locator('.ask-thumb img').evaluate(img => img.decode());
    assert.deepEqual(errors, []);
  } finally {
    messages.pop();
    await page.close();
  }
}

// 收到 start 和首段后传输中断，只能读取这一答，不能提示重发或把片段冒充完整答复。
async function checkInterruptedBubble(browser, port, threads) {
  for (const mode of ['lost-again', 'eof', 'failed', 'forbidden']) {
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
    const errors = [], requests = [];
    page.on('pageerror', e => errors.push(e.message));
    const partial = '明天的第一场是九点。';
    const frame = (seq, name, data) => `id: ${seq}\nevent: ${name}\ndata: ${JSON.stringify(data)}\n\n`;
    const sse = (route, body) => route.fulfill({ contentType: 'text/event-stream', body });
    const { messages: history, title } = threads.get(71);
    const before = history.length;
    const user = { id: 724, parent_id: 712, role: 'user', status: 'done', parts: textPart('明天的安排呢？'), at: ago(0) };
    const assistant = { id: 725, parent_id: user.id, role: 'assistant', status: 'streaming', parts: [], at: ago(0) };
    const start = frame(1, 'start', { thread: { id: 71 }, user, assistant });
    const chunk = frame(2, 'nijika', { message_id: 725, text: partial });
    await page.route('**/api/chat/bubble', route => {
      requests.push(route.request().method());
      // 和正式服务一样先落消息再发对应帧；终帧触发的历史刷新也必须能读回这轮。
      history.push(user, assistant);
      if (mode === 'failed') Object.assign(assistant, { status: 'failed', error: '合成任务失败' });
      return sse(route, start + chunk + (mode === 'failed' ? frame(3, 'error', { message: assistant }) : ''));
    });
    await page.route('**/api/chat/messages/**', route => {
      const req = route.request();
      requests.push(req.method() + ' ' + req.url().split('/api/chat/messages/')[1]);
      if (mode === 'forbidden') return route.fulfill({ status: 403, body: '{}' });
      if (mode === 'lost-again' && requests.length === 2) return route.abort();
      Object.assign(assistant, { status: 'done', parts: textPart(partial + '第二场是十点。') });
      // 同轮查日程成功不等于工坊启动成功；只有终帧的明确回执可单独展示。
      assistant.parts.push({ type: 'tool', label: '看工坊会话或递话', ok: true,
        ...(mode === 'lost-again' ? { workshop_receipt: '工坊启动失败 1 次' } : {}) });
      return sse(route, frame(3, 'done', { message: assistant }));
    });
    try {
      await boot(page, port, '#/space');
      await page.locator('.sp-chat-toggle').click();
      const input = page.locator('.sp-omni-input');
      await input.fill('明天的安排呢？');
      await input.press('Enter');
      // 弹出最近一轮可能早于发问。只等这一问紧邻的回复，不读开抽屉时的旧末句。
      const answer = page.locator('.sp-chat-bubble .sp-turn.is-user:has-text("明天的安排呢？") + .sp-turn.is-nijika.is-last:not(.is-pending)');
      await answer.waitFor({ timeout: 3500 });
      if (mode === 'lost-again' || mode === 'forbidden') {
        // 再展开时，服务器仍显示本轮在做；不能让历史刷新把断流状态换成没有订阅的“正在想”。
        threads.get(71).title = '断流后再看';
        await page.keyboard.press('Escape');
        await page.locator('.sp-omni-idle-hint.is-openable').click({ timeout: 2000 });
        await page.locator('.sp-chat-thread-label').filter({ hasText: '断流后再看' }).waitFor({ timeout: 2500 });
        await answer.waitFor({ timeout: 2500 });
      }
      const resume = answer.getByRole('button', { name: /继续接收/ });
      if (mode === 'lost-again') {
        assert.match(await answer.innerText(), /第一场是九点/);
        await input.fill('这句还没发');
        await resume.click({ timeout: 2000 });
        await answer.getByText(/第二场是十点/).waitFor({ timeout: 3000 });
        assert.equal(await input.inputValue(), '这句还没发');
      }
      const label = await answer.innerText();
      if (mode === 'failed') assert.match(label, /合成任务失败/);
      else if (mode === 'forbidden') {
        assert.match(label, /这条回复暂时无法查看/);
        assert.doesNotMatch(label, /第一场是九点/);
      }
      else assert.match(label, /第二场是十点/);
      const receipts = answer.locator('.sp-turn-workshop');
      assert.deepEqual(await receipts.allInnerTexts(), mode === 'lost-again' ? ['工坊启动失败 1 次'] : []);
      if (mode === 'lost-again') {
        assert.doesNotMatch(await answer.locator('.sp-turn-body').innerText(), /工坊/);
        await page.reload();
        await page.locator('.sp-chat-toggle').click();
        await page.locator('.sp-omni-idle-hint.is-openable').click();
        await receipts.waitFor({ timeout: 3000 });
        assert.deepEqual(await receipts.allInnerTexts(), ['工坊启动失败 1 次']);
      }
      assert.equal(await resume.count(), 0);
      assert.deepEqual(requests, ['POST', ...Array(mode === 'failed' ? 0 : mode === 'lost-again' ? 2 : 1).fill('GET 725/events?after=2')]);
      assert.deepEqual(errors, []);
    } finally { await page.close(); history.length = before; threads.get(71).title = title; }
  }
}

const { server, stats, threads } = createHarnessServer();
await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
const port = server.address().port;
const browser = await launchChromium();
const report = { probeOnly: PROBE_ONLY, at: new Date().toISOString() };

try {
  await checkInterruptedBubble(browser, port, threads);
  await checkPrivateMedia(browser, port, threads, stats);
  await runStreamingFlickerCheck(browser, port, report);
  await runHandoffCheck(browser, port, stats, report);
  await runEdgeCasesCheck(browser, port, stats, report);
  if (EVIDENCE_DIR) {
    fs.mkdirSync(EVIDENCE_DIR, { recursive: true });
    fs.writeFileSync(path.join(EVIDENCE_DIR, 'report.json'), JSON.stringify(report, null, 2));
  }
  console.log(JSON.stringify(report, null, 2));
  console.log(PROBE_ONLY ? 'bubble probe done' : 'bubble streaming & handoff ok');
} finally {
  await browser.close();
  server.close();
}
