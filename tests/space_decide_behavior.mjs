// 新空间顶栏「等你定」浏览器行为检查（2026-11-15）。
// 设计约定：「老版的桌面里面的今天 那种卡片式的提案 请求确认之类的做的还挺好的 … 重写一下放进新版界面」。
// 用假的后端把新空间整页跑起来，核对：
// 1. 顶栏件数、浮层里的排序（旧「今天」的轻重：今天要定的提案、快到期的约定在前；还有几天的来信排在提案和提问后面，纯提醒在后）、一次摆开 3 张；
// 2. 全层只有一个实心主按钮，卡片没有底和框、浮层没有毛玻璃；
// 3. 点选项：等服务器回话后收成一行「✓ 已定」，能撤销；失败时卡片原样留着并写明原因；
// 4. 别的 agent 的提问、待发的信、约定都能就地处理，走的是原来的接口；
// 5. Esc 关掉；「换个说法告诉她」关掉这一层并叫出说话栏；手机宽度下不横向溢出。
// 用法：node tests/space_decide_behavior.mjs [可选截图目录]
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const SHOT_DIR = process.argv[2] || '';

const today = new Date();
const iso = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;

const PROPOSAL = {
  id: 9001, key: 'diary:dup', kind: '整理', mode: 'suggested', status: 'open', title: '两篇重复的日记，建议留完整那篇', due: iso(today),
  did: '比对过了：一篇写到第二段就断了，另一篇是五段完整版',
  evidence: [{ label: '两篇的对比', text: 'Obsidian 那篇 212 字，OneNote 那篇 1040 字，前两段一样。' }],
  options: [{ label: '留完整那篇', does: 'accept', recommended: true }, { label: '两篇都留', does: 'reject', recommended: false }],
  action: { type: 'none' }, created_at: new Date().toISOString(), can_undo: true,
};
const REMINDER = {
  id: 9003, key: 'remind:passport', kind: '提醒', mode: 'suggested', status: 'open', title: '护照明年三月到期，可以开始准备续办', due: null,
  did: '查过了：护照有效期到 2027 年 3 月',
  options: [{ label: '记下了，到时再看', does: 'accept', recommended: true }, { label: '晚点再提醒', does: 'later', recommended: false }],
  action: { type: 'none' }, created_at: new Date().toISOString(),
};
const MAIL_TODO_REMINDER = { id: 9004, key: 'mail-todo:city-tax', kind: '提醒', title: '来信生成的提醒：不应单独出现', action: { type: 'none' }, options: [] };

const state = {
  pending: [PROPOSAL, REMINDER, MAIL_TODO_REMINDER],
  cards: [{ id: 134, kind: 'ask', state: 'open', title: '画图服务还没开，这张壁纸仍停着', text: '你刚才说会把本机画图服务打开。我这边再查过，服务仍没在运行。', options: ['我已经打开了，继续画', '这张先不做'], recommend: 0 }],
  drafts: [{ id: 77, subject: '周四面谈的时间', to: ['老师 <sensei@example.com>'], cc: [], account: 'me@example.com', created_by: 'butler:ask', why: '老师上周问过面谈时间，你说周四下午有空', body: '先生\n\n木曜日の15時からはいかがでしょうか。', created_at: new Date().toISOString() }],
  mail_todo: [{ id: 'm-1', ids: ['m-1', 'm-2'], domain: 'city.example.jp', action: '国民健康保险缴费单本月 20 日截止', summary: '区役所寄来本月缴费单，金额 4,200 日元。', in_days: 5, count: 2, account: 'me@example.com' }],
  promises: [{ id: 5, person: '华维', person_id: 3, what: '把上次拍的照片发过去', direction: '我答应的', in_days: 1 }],
};
const posts = [];
let failMailDone = true;

const DESK_PAYLOAD = {
  version: 5, can_rollback: false, mode: 'flow', actor: 'nijika', reason_note: '', cleared: true,
  manifest: { lead_compass: null, curated_cards: [], workshop_strip: { active_count: 0, items: [] }, shield_whisper: { text: '' } },
  awaiting_handoffs: [],
};

const HTML = `<!doctype html>
<meta charset="utf-8">
<title>等你定检查</title>
<style>html,body{margin:0;background:#1c1916}</style>
<div id="host"></div>
<script type="module">
  import spaceView from '/static/space/space-shell.js';
  import * as decideMod from '/static/space/decide-sheet.js';
  window.__decide = decideMod;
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
const TYPES = { '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8', '.svg': 'image/svg+xml', '.webp': 'image/webp', '.png': 'image/png', '.jpg': 'image/jpeg', '.woff2': 'font/woff2' };

function json(res, code, body) {
  res.writeHead(code, { 'content-type': 'application/json; charset=utf-8' });
  res.end(JSON.stringify(body));
}

const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  if (url.pathname === '/decide-harness.html') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(HTML);
    return;
  }
  if (req.method === 'POST') {
    let raw = '';
    req.on('data', (c) => { raw += c; });
    req.on('end', () => {
      const body = raw ? JSON.parse(raw) : {};
      posts.push({ path: url.pathname, body });
      let m;
      if ((m = url.pathname.match(/^\/api\/butler\/items\/(\d+)\/reply$/))) {
        const id = Number(m[1]);
        const it = state.pending.find((x) => x.id === id);
        state.pending = state.pending.filter((x) => x.id !== id);
        json(res, 200, { item: { ...it, status: 'accepted', result: body.answer }, run: null });
        return;
      }
      if (url.pathname === '/__test/add-inquiries') {
        state.pending.push(
          {
            id: 432, key: 'buyna:demo-form-mail', kind: '叩问', mode: 'suggested', status: 'open',
            title: '演示站的咨询表单，要不要真的发信', due: iso(today),
            did: '我刚打开过演示站。点了提交只在页面上显示已收到，信不会发到任何地方。',
            options: [], action: { type: 'inquire', options: [] }, created_at: new Date().toISOString(),
          },
          {
            id: 433, key: 'buyna:demo-form-copy', kind: '叩问', mode: 'suggested', status: 'open',
            title: '演示站页脚邮箱要不要改', due: iso(today),
            did: '页脚写着 info@example.com。',
            options: [{ label: '保留现状', does: 'answer', recommended: false }, { label: '换测试邮箱', does: 'answer', recommended: false }],
            action: { type: 'inquire', options: ['保留现状', '换测试邮箱'] }, created_at: new Date().toISOString(),
          },
        );
        json(res, 200, { ok: true });
        return;
      }
      if ((m = url.pathname.match(/^\/api\/butler\/items\/(\d+)\/decide$/))) {
        const id = Number(m[1]);
        const it = state.pending.find((x) => x.id === id);
        state.pending = state.pending.filter((x) => x.id !== id);
        const status = body.decision === 'accept' ? 'accepted' : body.decision === 'later' ? 'later' : 'rejected';
        json(res, 200, { item: { ...it, status, can_undo: true, result: '' } });
        return;
      }
      if ((m = url.pathname.match(/^\/api\/butler\/items\/(\d+)\/undo$/))) {
        const id = Number(m[1]);
        if (id === PROPOSAL.id && !state.pending.some((x) => x.id === id)) state.pending.unshift(PROPOSAL);
        json(res, 200, { item: { ...PROPOSAL, status: 'open' } });
        return;
      }
      if ((m = url.pathname.match(/^\/api\/cards\/(\d+)\/answer$/))) {
        state.cards = state.cards.filter((c) => c.id !== Number(m[1]));
        json(res, 200, { ok: true });
        return;
      }
      if ((m = url.pathname.match(/^\/api\/mailbox\/outbox\/(\d+)\/cancel$/))) {
        state.drafts = state.drafts.filter((d) => d.id !== Number(m[1]));
        json(res, 200, { ok: true });
        return;
      }
      if (url.pathname === '/api/mail/info/done') {
        if (failMailDone) { failMailDone = false; json(res, 409, { error: 'conflict', detail: '测试用的失败' }); return; }
        state.mail_todo = [];
        json(res, 200, { ok: true, done: 1, already_done: 1, unavailable: 0, detail: '本次标记 1 封，另有 1 封此前已处理' });
        return;
      }
      if ((m = url.pathname.match(/^\/api\/c\/promises\/(\d+)$/))) {
        state.promises = state.promises.filter((p) => p.id !== Number(m[1]));
        json(res, 200, { ok: true });
        return;
      }
      json(res, 200, { ok: true });
    });
    return;
  }
  if (url.pathname === '/api/space/decide') return json(res, 200, state);
  if (url.pathname === '/api/space/desk') return json(res, 200, DESK_PAYLOAD);
  if (url.pathname === '/api/observatory/snapshot') return json(res, 200, {});
  if (url.pathname === '/api/space/stream') {
    res.writeHead(200, { 'content-type': 'text/event-stream; charset=utf-8', 'cache-control': 'no-cache' });
    res.write(': ok\n\n');
    return;
  }
  if (url.pathname === '/api/space/presence' || url.pathname === '/api/butler') return json(res, 200, { ok: true, chat_turns: [] });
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
const shot = async (target, name) => {
  if (!SHOT_DIR) return;
  fs.mkdirSync(SHOT_DIR, { recursive: true });
  await target.screenshot({ path: path.join(SHOT_DIR, name) });
};
const lastPost = (re) => [...posts].reverse().find((p) => re.test(p.path));

try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
  page.on('pageerror', (e) => errors.push(String(e).slice(0, 400)));
  await page.goto(`http://127.0.0.1:${port}/decide-harness.html#/space`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError, null, { timeout: 20000 });
  assert.equal(await page.evaluate(() => document.documentElement.dataset.spaceError || ''), '');
  await page.waitForFunction(() => Boolean(document.querySelector('link[data-hk-space-decide-css]')?.sheet), null, { timeout: 10000 });

  // 0. 纯排序：和旧「今天」同一套轻重
  const order = await page.evaluate(() => {
    const { buildDecideQueue, splitShown } = window.__decide;
    const day = (n) => { const d = new Date(); d.setDate(d.getDate() + n); return d.toISOString().slice(0, 10); };
    const q = buildDecideQueue({
      pending: [
        { id: 1, key: 'x', kind: '整理', title: '不急的提案', options: [], action: { type: 'none' } },
        { id: 2, key: 'renew:gpt', kind: '续费', title: '续费', options: [], action: { type: 'none' } },
        { id: 3, key: 'y', kind: '整理', title: '今天要定', due: day(0), options: [], action: { type: 'none' } },
        { id: 4, key: 'mail-todo:z', kind: '提醒', title: '来信提醒', action: { type: 'none' } },
        { id: 5, key: 'r', kind: '提醒', title: '纯提醒', action: { type: 'none' } },
      ],
      cards: [{ id: 8, kind: 'ask', state: 'open', title: '提问' }, { id: 9, kind: 'notice', state: 'open', title: '通知' }],
      promises: [{ id: 6, what: '约定', direction: '我答应的', in_days: 2 }, { id: 7, what: '对方的', direction: '对方答应的', in_days: 0 }],
      mail_todo: [{ id: 'far', action: '五天后截止的信', in_days: 5 }, { id: 'near', action: '明天截止的信', in_days: 1 }],
    }, [{ deliverableId: 41 }, { deliverableId: 42 }]);
    const { top, rest } = splitShown(q);
    return { ids: q.map((e) => e.id), top: top.map((e) => e.id), rest: rest.map((e) => e.id) };
  });
  // 明天截止的信排最前；五天后截止的信排在提案和提问后面（2026-11-15 线上六封这样的信把提案挤进了「不急的」）
  assert.deepEqual(order.ids, ['i3', 'mnear', 'p6', 'i2', 'i1', 'c8', 'mfar', 'i5', 'w41', 'w42'], JSON.stringify(order));
  assert.deepEqual(order.top, ['i3', 'mnear', 'p6']);

  // 0b. 计划阶段 2.1：她对你的理解等你确认的也在这里；她已经就某份交付提了建议卡的，交付单不再重复列一次
  const merged = await page.evaluate(() => {
    const { buildDecideQueue } = window.__decide;
    const q = buildDecideQueue({
      pending: [{ id: 11, key: 'dev:merge:41', kind: '派活', title: '采纳上线吗', options: [], action: { type: 'dev_merge', deliverable_id: 41 } }],
      portrait: [{ id: 21, facet_label: '什么让用户有劲', text: '晚上效率比白天高', quotes: [] }],
    }, [{ deliverableId: 41 }, { deliverableId: 42 }]);
    return q.map((e) => e.id);
  });
  assert.deepEqual(merged, ['i11', 'u21', 'w42'], JSON.stringify(merged));

  // 1. 顶栏件数：提案、纯提醒、提问、草稿、来信、约定 = 6（来信生成的提醒不单算）
  const pill = page.locator('.sp-decide-pill');
  await pill.waitFor({ state: 'visible' });
  await page.waitForFunction(() => document.querySelector('.sp-decide-pill .sp-top-badge')?.textContent === '6', null, { timeout: 10000 });
  await pill.click();
  const dlg = page.locator('dialog.sp-decide-dialog[open]');
  await dlg.waitFor({ state: 'visible' });
  assert.equal(await dlg.locator('.sp-dialog-title').textContent(), '等你定');
  // 件数后面可以带这件事自己的到来时刻（夹具里提案是刚刚出现的）；不再要求把取数时间写成后缀
  assert.match(await dlg.locator('.sp-dialog-titles .sp-pill-tag').textContent(), /^6 件/);

  const layout = await page.evaluate(() => {
    const d = document.querySelector('dialog.sp-decide-dialog[open]');
    const cards = [...d.querySelectorAll('.sp-decide-board > .say')];
    const solid = [...d.querySelectorAll('.btn')].filter((b) => !b.classList.contains('quiet') && b.offsetParent);
    const cs = (n) => getComputedStyle(n);
    return {
      kinds: cards.map((c) => c.dataset.obj || 'say'),
      titles: cards.map((c) => c.querySelector('.say-title')?.textContent),
      rest: d.querySelector('.say-rest > summary')?.textContent,
      solid: solid.map((b) => ({ text: b.textContent, inFirst: cards[0].contains(b) })),
      dialogFilter: cs(d).backdropFilter,
      card: { bg: cs(cards[0]).backgroundColor, top: cs(cards[0]).borderTopWidth, bottom: cs(cards[0]).borderBottomWidth, shadow: cs(cards[0]).boxShadow },
      nullText: d.textContent.includes('null') || d.textContent.includes('undefined'),
      overflowX: d.scrollWidth > d.clientWidth + 1,
    };
  });
  // 今天要定的提案 → 明天到期的约定 → 别的 agent 的提问；待发的信、5 天后截止的来信、纯提醒收起
  assert.deepEqual(layout.titles, ['两篇重复的日记，建议留完整那篇', '把上次拍的照片发过去', '画图服务还没开，这张壁纸仍停着'], JSON.stringify(layout));
  assert.deepEqual(layout.kinds, ['decision', 'promise', 'say']);
  assert.equal(layout.rest, '还有 3 件不急的');
  assert.deepEqual(layout.solid, [{ text: '留完整那篇', inFirst: true }], '全层只有第一张的推荐项是实心按钮');
  assert.equal(layout.dialogFilter, 'none', '浮层不要毛玻璃');
  assert.equal(layout.card.bg, 'rgba(0, 0, 0, 0)', '卡片没有底');
  assert.equal(layout.card.top, '0px');
  assert.equal(layout.card.bottom, '1px', '卡与卡之间一条细线');
  assert.equal(layout.card.shadow, 'none');
  assert.equal(layout.nullText, false, '卡片里不能露出 null / undefined');
  assert.equal(layout.overflowX, false);
  await shot(dlg, 'decide-1440.png');
  await shot(page, 'decide-1440-page.png');

  // 2. 点推荐项：先等服务器，成了收成一行「✓ 已定」，顶栏件数跟着少一件
  await dlg.getByRole('button', { name: '留完整那篇' }).click();
  await dlg.locator('.say-done', { hasText: '已定：留完整那篇' }).waitFor();
  assert.deepEqual(lastPost(/\/api\/butler\/items\/9001\/decide$/).body, { decision: 'accept' });
  await page.waitForFunction(() => document.querySelector('.sp-decide-pill .sp-top-badge')?.textContent === '5', null, { timeout: 10000 });
  await page.waitForFunction(() => /^5 件/.test(document.querySelector('dialog.sp-decide-dialog .sp-pill-tag')?.textContent || ''), null, { timeout: 10000 });

  // 3. 撤销：放回去，卡片重新出现
  await dlg.locator('.say-done', { hasText: '已定：留完整那篇' }).getByRole('button', { name: '撤销' }).click();
  await dlg.locator('[data-item-id="9001"]').waitFor();
  assert.ok(lastPost(/\/api\/butler\/items\/9001\/undo$/));
  await page.waitForFunction(() => document.querySelector('.sp-decide-pill .sp-top-badge')?.textContent === '6', null, { timeout: 10000 });

  // 4. 失败：卡片原样留着，写明原因，按钮能再点（来信在收起的那一组里，先展开）
  const restFold = dlg.locator('.say-rest');
  if (!(await restFold.evaluate((n) => n.open))) await restFold.locator(':scope > summary').click();
  const mailCard = dlg.locator('[data-obj="mail"]');
  assert.match(await mailCard.textContent(), /组内最早：5 天后截止/);
  await mailCard.getByRole('button', { name: '这 2 封都处理了', exact: true }).click();
  await mailCard.locator('.say-error', { hasText: '没办成：测试用的失败' }).waitFor();
  assert.equal(await mailCard.getByRole('button', { name: '这 2 封都处理了', exact: true }).isEnabled(), true);
  assert.deepEqual(lastPost(/\/api\/mail\/info\/done$/).body, { ids: ['m-1', 'm-2'], scope: 'group' });
  await mailCard.getByRole('button', { name: '这 2 封都处理了', exact: true }).click();
  await dlg.locator('.say-done', { hasText: '本次标记 1 封，另有 1 封此前已处理' }).waitFor({timeout: 3000});

  // 5. 约定：做到了
  await dlg.locator('[data-obj="promise"]').getByRole('button', { name: '做到了' }).click();
  await dlg.locator('.say-done', { hasText: '做到了：把上次拍的照片发过去' }).waitFor();
  assert.deepEqual(lastPost(/\/api\/c\/promises\/5$/).body, { done: true });

  // 6. 收起来的：别的 agent 的提问、待发的信
  const rest = dlg.locator('.say-rest');
  if (!(await rest.evaluate((n) => n.open))) await rest.locator(':scope > summary').click();
  await dlg.getByRole('button', { name: '我已经打开了，继续画' }).click();
  await dlg.locator('.say-done', { hasText: '已回复：我已经打开了，继续画' }).waitFor();
  assert.deepEqual(lastPost(/\/api\/cards\/134\/answer$/).body, { choice: 0 });
  const draft = dlg.locator('[data-obj="draft"]');
  assert.equal(await draft.locator('.say-title').textContent(), '给 老师：周四面谈的时间');
  await draft.getByRole('button', { name: '不发' }).click();
  await dlg.locator('.say-done', { hasText: '这封不发了：周四面谈的时间' }).waitFor();
  assert.ok(lastPost(/\/api\/mailbox\/outbox\/77\/cancel$/));
  await shot(dlg, 'decide-after-actions.png');

  // 7. Esc 关掉这一层
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('dialog.sp-decide-dialog[open]'), null, { timeout: 5000 });

  // 8. 「换个说法告诉她」：关掉这一层，叫出说话栏，话题带上这张卡
  await page.locator('.sp-decide-pill').click();
  await dlg.waitFor({ state: 'visible' });
  await dlg.locator('[data-item-id="9001"]').getByRole('button', { name: '换个说法告诉她' }).click();
  await page.waitForFunction(() => !document.querySelector('dialog.sp-decide-dialog[open]')
    && document.querySelector('.hk-space-root')?.classList.contains('is-chat-summoned'), null, { timeout: 5000 });

  // 9. 无选项叩问（#432）与带选项叩问点「换个说法告诉她」（#433）：都在卡内直接走 /reply 结案，不再跳去无关联自由聊天
  await page.evaluate(() => fetch('/__test/add-inquiries', { method: 'POST' }));
  await page.keyboard.press('Escape');
  await page.locator('.sp-decide-pill').click();
  await dlg.waitFor({ state: 'visible' });
  const openAsk = dlg.locator('[data-item-id="432"]');
  await openAsk.waitFor({ state: 'visible' });
  assert.equal(await openAsk.getByRole('button', { name: '回她一句' }).count(), 0, '无选项叩问直接亮出输入框，不再多点一步或跳聊天');
  const openInput = openAsk.locator('.say-reply input.ui-input');
  await openInput.waitFor({ state: 'visible' });
  await openInput.fill('不要发信');
  await openAsk.locator('.say-reply button', { hasText: '回她' }).click();
  await dlg.locator('.say-done', { hasText: '已回答：不要发信' }).waitFor({ timeout: 5000 });
  assert.deepEqual(lastPost(/\/api\/butler\/items\/432\/reply$/).body, { answer: '不要发信' });
  assert.equal(await page.evaluate(() => document.querySelector('.hk-space-root')?.classList.contains('is-chat-summoned')), false, '就地回答叩问不该弹开无关联自由聊天');

  const choiceAsk = dlg.locator('[data-item-id="433"]');
  await choiceAsk.waitFor({ state: 'visible' });
  await choiceAsk.getByRole('button', { name: '换个说法告诉她' }).click();
  await choiceAsk.getByRole('button', { name: '换个说法告诉她' }).click();
  assert.equal(await choiceAsk.locator('.say-reply').count(), 1, '重复点击「换个说法告诉她」只聚焦同一输入框，不叠第二个');
  const choiceInput = choiceAsk.locator('.say-reply input.ui-input');
  await choiceInput.fill('先留着，过阵子再改');
  await choiceInput.press('Enter');
  await dlg.locator('.say-done', { hasText: '已回答：先留着，过阵子再改' }).waitFor({ timeout: 5000 });
  assert.deepEqual(lastPost(/\/api\/butler\/items\/433\/reply$/).body, { answer: '先留着，过阵子再改' });

  // 10. 手机宽度：不横向溢出，按钮够大
  await page.setViewportSize({ width: 390, height: 844 });
  await page.keyboard.press('Escape');
  await page.locator('.sp-decide-pill').click();
  await dlg.waitFor({ state: 'visible' });
  const narrow = await page.evaluate(() => {
    const d = document.querySelector('dialog.sp-decide-dialog[open]');
    const r = d.getBoundingClientRect();
    const btn = d.querySelector('.say-opts .btn');
    return { left: r.left, right: r.right, overflow: d.scrollWidth > d.clientWidth + 1, btnH: btn?.offsetHeight || 0 };   // 量布局高度：打开动画那一下有 scale(0.985)
  });
  assert.ok(narrow.left >= 0 && narrow.right <= 390, JSON.stringify(narrow));
  assert.equal(narrow.overflow, false);
  assert.ok(narrow.btnH >= 40, `手机上按钮至少 40px 高：${narrow.btnH}`);
  await shot(dlg, 'decide-390.png');

  assert.deepEqual(errors, []);
  console.log('decide sheet ok');
} finally {
  await browser.close();
  await new Promise((resolve) => server.close(resolve));
}
