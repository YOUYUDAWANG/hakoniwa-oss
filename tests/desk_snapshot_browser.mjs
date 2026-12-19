// 可独立用 node tests/desk_snapshot_browser.mjs 运行。两个真浏览器上下文，正式 app 入口；
// 全部网络拦截，合成 API + 可控 SSE。覆盖同版落后 GET、双端写逆序、重连、回退、409、冷启。
import fs from 'node:fs';
import path from 'node:path';
import assert from 'node:assert/strict';
import { launchChromium } from './_playwright_helper.mjs';

const root = path.resolve('hakoniwa/static');
const manifest = JSON.parse(fs.readFileSync(path.join(root, 'dist/manifest.json')));
const origin = 'http://127.0.0.1:31316';
const html = `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="stylesheet" href="${manifest.bootCss}">
<link rel="stylesheet" href="${manifest.bootClearCss}" data-hk-space-clear-css="1">
<script id="hk-dist-manifest" type="application/json">${JSON.stringify(manifest)}</script>
<div id="toast-host" popover="manual"></div><nav id="tabs"></nav><main id="page"></main><script type="module" src="${process.env.SRC ? '/static/app.js' : manifest.appJs}"></script>`;
const browser = await launchChromium();
const errors = [], posts = [];
const stamp = '2026-12-12T03:52:00.123456+00:00';
function snapshot(ids, version = 7, updated_at = stamp) {
  return { version, updated_at, actor: updated_at ? 'owner' : 'system',
    manifest: { curated_cards: [...ids].map(id => ({ id, title: '合成任务' + id })) } };
}
let state = snapshot('AB');

function gate() {
  const pending = Promise.withResolvers(), released = Promise.withResolvers();
  return { started: pending.promise, release: released.resolve,
    wait() { pending.resolve(); return released.promise; } };
}
function emit(page, type, data, lastEventId = '') {
  return page.evaluate(([t, d, id]) => window.deskStream.dispatchEvent(
    new MessageEvent(t, {data: JSON.stringify(d), lastEventId: id})), [type, data, lastEventId]);
}
const cards = async p => (await p.locator('.sp-artifact-title').allTextContents()).map(x => x.slice(-1)).join('');
function expectCards(p, expected) {
  return p.waitForFunction(ids => [...document.querySelectorAll('.sp-artifact-title')]
    .map(v => v.textContent.slice(-1)).join('') === ids, expected);
}
async function click(page, id, action = '做完了') {
  const row = page.locator('.sp-desk-row').filter({hasText: '合成任务' + id});
  const toggle = row.locator('.sp-row-toggle');
  if (await toggle.getAttribute('aria-expanded') === 'false') await toggle.click();
  await row.getByRole('button', {name: action}).click();
}
async function release(page, hold, path = '/api/space/desk') {
  const response = page.waitForResponse(r => r.url() === origin + path);
  hold.release();
  await (await response).finished();
  await page.evaluate(() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))));
}
async function device(name, width, control) {
  const context = await browser.newContext({viewport: {width, height: 930}, serviceWorkers: 'block'});
  context.setDefaultTimeout(9000);
  await context.addInitScript(() => {
    window.EventSource = class extends EventTarget {
      constructor(url) { super(); if (url.endsWith('/api/space/stream')) window.deskStream = this; }
      close() {}
    };
  });
  await context.route('**/*', async route => {
    const req = route.request(), url = new URL(req.url()), p = url.pathname;
    if (url.origin !== origin) return route.abort();
    if (p === '/') return route.fulfill({contentType: 'text/html', body: html});
    if (p.startsWith('/static/')) {
      const file = path.resolve(root, p.slice(8));
      if (file.startsWith(root + path.sep) && fs.existsSync(file) && fs.statSync(file).isFile()) return route.fulfill({path: file});
      return route.fulfill({status: 404});
    }
    const send = (json, status = 200) => route.fulfill({status, json, headers: {'Cache-Control': 'no-store'}});
    if (p === '/api/space/bootstrap') return control.offline ? route.abort() : send({auth: {logged_in: true, device: name}, desk: state});
    if (p === '/api/space/desk') {
      if (control.unavailable) return send({error: 'unavailable'}, 503);
      const copy = state;
      if (control.hold) { const h = control.hold; control.hold = null; await h.wait(); }
      return send(copy);
    }
    if (p === '/api/space/desk/mark') {
      const body = req.postDataJSON();
      posts.push(body);
      if (control.conflict) { state = control.conflict; return send({error: 'changed'}, 409); }
      const ids = state.manifest.curated_cards.map(c => c.id).filter(id => id !== body.card_id);
      const copy = state = snapshot(ids, state.version, state.updated_at);
      if (control.delay) { const h = control.delay; control.delay = null; await h.wait(); }
      return send(copy);
    }
    if (p === '/api/space/decide') return send({pending: [], cards: [], promises: [], drafts: [], mail_todo: [], portrait: []});
    if (p === '/api/chat/threads') return send({pinned: [], threads: []});
    if (p === '/api/chat/models') return send({models: []});
    return send({});
  });
  const page = await context.newPage();
  page.on('pageerror', e => errors.push(e.message));
  await page.goto(origin + '/#/space');
  await expectCards(page, 'AB');
  await page.waitForFunction(() => !!window.deskStream);
  return page;
}

const timeout = setTimeout(() => { throw Error('desk browser timeout'); }, 45000);
try {
  const pc = {}, mobile = {};
  const a = await device('pc', 1440, pc), b = await device('mobile', 390, mobile);
  const publish = expected => Promise.all([a, b].map(async p => {
    await emit(p, 'desk_patch', state);
    await expectCards(p, expected);
  }));
  await publish('AB');
  const held = mobile.hold = gate();
  await emit(b, 'resource_changed', {collection: 'deliverables'});
  await held.started;
  await click(a, 'A');
  await expectCards(a, 'B');
  await publish('B');
  await release(b, held);
  assert.equal(await cards(b), 'B', '旧 GET 不得覆盖跨端确认');
  await b.reload();
  await expectCards(b, 'B');
  mobile.offline = true;
  await b.reload();
  await b.locator('.error').waitFor();
  assert.equal(await cards(b), '');
  mobile.offline = false;
  state = snapshot('XYZ');
  await b.reload();
  await b.waitForFunction(() => !!window.deskStream);
  await publish('XYZ');
  const delayed = pc.delay = gate();
  await click(a, 'X');
  await delayed.started;
  await publish('YZ');
  await click(b, 'Y');
  await expectCards(b, 'Z');
  await publish('Z');
  await release(a, delayed, '/api/space/desk/mark');
  assert.equal(await cards(a), 'Z', '迟到 POST 不得带回另一端做完的卡');

  state = snapshot('ZD');
  await publish('ZD');
  await emit(a, 'open', {});
  await emit(a, 'desk_patch', state, 'gen:40');
  await emit(a, 'desk_patch', snapshot('Z'), 'gen:38');
  assert.equal(await cards(a), 'ZD', '重连时先发的当前快照优先于随后补发的历史');
  const reread = a.waitForResponse(r => r.url() === origin + '/api/space/desk');
  await emit(a, 'desk_patch', snapshot('XZD'), 'gen:41');
  await (await reread).finished();
  assert.equal(await cards(a), 'ZD', '另一连接传来明确已消失的卡需回读确认');
  state = {...snapshot('FG', 0, null), rolled_back: true};
  await publish('FG');
  pc.conflict = snapshot('FH', 1);
  await click(a, 'F');
  await expectCards(a, 'FH');
  assert.deepEqual(posts, ['A', 'X', 'Y', 'F'].map((card_id, i) => ({
    card_id, verdict: 'done', expected_version: i === 3 ? 0 : 7, expected_updated_at: i === 3 ? null : stamp,
  })), '409 仅刷新，不得把旧意图重发给同 ID 新卡；0 和空时间也不能改写');
  assert.match(await a.locator('#toast-host').textContent(), /已为你刷新/);
  // 409 后重取失败不能说已刷新。手动重试只取新版，不替用户收起同名新卡。
  mobile.conflict = snapshot('FI', 1, null);
  mobile.unavailable = true;
  await click(b, 'F', '收起，先不看');
  await b.locator('.sp-desk-unavailable').waitFor();
  const notice = b.locator('#toast-host');
  assert.match(await notice.textContent(), /没记上/);
  // 失联时若收到刚被拒绝的那版旧首包，不能把旧按钮重新放回去。
  await emit(b, 'open', {});
  await emit(b, 'desk_patch', snapshot('FG', 0, null), 'offline:1');
  assert.equal(await cards(b), '');
  mobile.unavailable = false;
  await notice.getByRole('button', {name: '重新加载'}).click();
  await expectCards(b, 'FI');
  // 同一版号和相同卡 ID，409 后刚读到早间系统卡，此时昨晚的 SSE 首包才迟到。
  const night = snapshot('FI', 1, stamp);
  night.manifest.curated_cards[0].title = '昨晚的甲';
  await emit(b, 'open', {});
  const check = mobile.hold = gate();
  await emit(b, 'desk_patch', night, 'night:1');
  assert.equal(await cards(b), 'FI', '不能先用旧首包覆盖晨间卡');
  await check.started;
  await release(b, check);
  assert.equal(await cards(b), 'FI');
  // 正常同版换展示戳仍能经核实显示；不是永远锁住上次的结果。
  state = night;
  await emit(b, 'desk_patch', night, 'night:2');
  await expectCards(b, '甲I');
  assert.equal(posts.length, 5);
  assert.deepEqual(posts.at(-1), {card_id: 'F', verdict: 'hide', expected_version: 0, expected_updated_at: null});
  // 同版同戳同 ID，卷宗所指的到期凭据已换。旧按钮只带所见的甲，不能直接套用乙。
  const due = (label) => ({version: 8, updated_at: null, actor: 'system', manifest: {
    lead_compass: {id: 'lead', title: '主卡' + label, mark_token: 'lead-' + label},
    curated_cards: [{id: 'slot', title: '合成任务' + label, mark_token: 'card-' + label}],
  }});
  state = due('甲');
  await publish('甲');
  mobile.conflict = due('乙');
  await click(b, '甲', '收起，先不看');
  await expectCards(b, '乙');
  assert.deepEqual(posts.slice(5), [{card_id: 'slot', verdict: 'hide', expected_version: 8,
    expected_updated_at: null, expected_mark_token: 'card-甲'}]);
  await emit(b, 'open', {});
  const verify = mobile.hold = gate();
  await emit(b, 'desk_patch', due('甲'), 'late:1');
  assert.equal(await cards(b), '乙', '不同凭据的迟到首包不能画回旧卡');
  await verify.started;
  await release(b, verify);
  assert.equal(await cards(b), '乙');
  mobile.conflict = null;
  await b.locator('.sp-compass-card').getByRole('button', {name: '做完了'}).click();
  await b.locator('.sp-compass-card').waitFor({state: 'detached'});
  assert.equal(posts.length, 7);
  assert.deepEqual(posts.at(-1), {card_id: 'lead', verdict: 'done', expected_version: 8,
    expected_updated_at: null, expected_mark_token: 'lead-乙'});
  // 工坊交付物换 head 或同线程换题：收起只作用在看到的那一张，不能把回复当审批。
  for (const [n, item] of [
    {id: 91, deliverable_id: 91}, {kind: 't3_thread', id: 't3:env8:t', t3_thread_id: 't'},
  ].entries()) {
    const strip = (label, mark_token, status = 'waiting') => ({
      ...snapshot('', 9 + n, null),
      manifest: { curated_cards: [], workshop_strip: {items: [
        {...item, title: '合成任务' + label, mark_token, state: status},
      ]} },
    });
    const prior = state = strip('甲', 'first');
    await publish('甲');
    const start = posts.length;
    mobile.conflict = strip('乙', 'second');
    await click(b, '甲', '收起，先不看');
    await expectCards(b, '乙');
    assert.deepEqual(posts.slice(start), [{card_id: n ? item.id : 'ws:91', verdict: 'hide',
      expected_version: 9 + n, expected_updated_at: null, expected_mark_token: 'first'}]);
    await emit(b, 'open', {});
    const hold = mobile.hold = gate();
    await emit(b, 'desk_patch', prior, 'ws' + n + ':1');
    assert.equal(await cards(b), '乙');
    await hold.started;
    await release(b, hold);
    assert.equal(await cards(b), '乙');
    // 只是状态和标题变化，凭据未换，普通事件直接可信，不等回读。
    state = strip('丙', 'second', 'running');
    await emit(b, 'desk_patch', state, 'ws' + n + ':2');
    await expectCards(b, '丙');
    mobile.conflict = null;
    await click(b, '丙', '收起，先不看');
    await expectCards(b, '');
    assert.equal(posts.length, start + 2);
    assert.equal(posts.at(-1).expected_mark_token, 'second');
  }
  // 卡号和标题未变，已编辑的草稿仍属于先前点开的话题，另一端点进来的新话题只接乙。
  const proposal = (item_id, kind) => ({...snapshot('', 12, null), manifest: {lead_compass: {
    id: 'dossier:review', title: '同名提案', action_payload: {kind, item_id}, mark_token: 'opaque-' + item_id,
  }}});
  state = proposal(11, 'butler_item');
  await publish('');
  const startDraft = async p => {
    await p.route('**/api/chat/bubble', r => r.fulfill({status: 503, json: {detail: '隔离退回'}}));
    await p.locator('.sp-compass-card .sp-chat-about').click();
    await p.locator('.sp-omni-input').fill('这件事后来呢');
  };
  await startDraft(a);
  state = proposal(12, 'item');
  const fresh = a.waitForResponse(r => r.url() === origin + '/api/space/desk');
  await publish('');
  await (await fresh).finished();
  await startDraft(b);
  for (const [page, id] of [[a, 11], [b, 12]]) {
    const req = page.waitForRequest('**/api/chat/bubble');
    await page.locator('.sp-omni-input').press('Enter');
    const payload = (await req).postDataJSON();
    assert.deepEqual(payload.scope, {area: 'desk', object: 'item:' + id});
    assert.equal(payload.focus.title, '同名提案');
    assert.equal(payload.focus.kind, 'butler_item');
    assert.equal(payload.focus.id, payload.scope.object);
    assert.ok(!JSON.stringify(payload).includes('opaque-'));
  }
  // 顶栏默认、主动移除、空白重开都不是对头卡的选择。忙时不能降成给旧轮的纯文本插话。
  const steers = [];
  const pageWithCard = async (name, width) => {
    state = snapshot('AB');
    const p = await device(name, width, {});
    state = proposal(12, 'item');
    await emit(p, 'desk_patch', state);
    await p.locator('.sp-compass-card .sp-chat-about').waitFor();
    await p.route('**/api/chat/messages/*/steer', r => {
      steers.push(name);
      return r.fulfill({status: 503, json: {detail: '隔离退回'}});
    });
    return p;
  };
  const text = '这件事后来呢';
  for (const name of ['selected', 'default', 'removed', 'reopened']) {
    const p = await pageWithCard(name, name === 'selected' ? 390 : 1440);
    await p.route('**/api/chat/bubble', r => r.fulfill({status: 409, json: {assistant_id: 49, detail: '上一轮还在回复'}}));
    const toggle = p.locator('.sp-chat-toggle');
    if (name !== 'default') await p.locator('.sp-compass-card .sp-chat-about').click();
    if (name === 'reopened') await toggle.click();
    if (name === 'default' || name === 'reopened') await toggle.click();
    const input = p.locator('.sp-omni-input');
    await input.fill(text);
    if (name === 'removed') await p.locator('.sp-omni-topic-chip').click();
    const request = p.waitForRequest('**/api/chat/bubble');
    await input.press('Enter');
    const payload = (await request).postDataJSON();
    assert.equal(payload.text, text);
    await p.waitForFunction(t => document.querySelector('.sp-omni-input').value === t, text);
    assert.equal(payload.scope.object, name === 'selected' ? 'item:12' : '');
    assert.equal(payload.focus.kind, name === 'selected' ? 'butler_item' : 'desk_overview');
    assert.equal(steers.includes(name), name !== 'selected');
    await p.context().close();
  }
  for (const name of ['page-running', 'page-ready', 'page-back', 'page-cleared']) {
    const busy = name === 'page-running';
    const p = await pageWithCard(name, 390);
    const thread = {id: 77, title: '合成对话'};
    const running = gate();
    let switched = false;
    await p.route('**/api/chat/current*', r => r.fulfill({json: {thread, fresh: true}}));
    await p.route('**/api/chat/threads/77*', r => r.fulfill({json: {thread, messages: switched && busy
      ? [{id: 49, parent_id: null, role: 'assistant', status: 'streaming', parts: []}] : []}}));
    await p.route('**/api/chat/messages/49/events*', async r => { await running.wait(); await r.abort(); });
    await p.route('**/api/chat/threads/77/messages', r => r.fulfill({status: 503, json: {detail:'隔离退回'}}));
    const loaded = p.waitForResponse(r => r.url().includes('/api/chat/threads/77?'));
    await p.locator('.sp-compass-card .sp-chat-about').click();
    await p.locator('.sp-omni-input').fill(text);
    await (await loaded).finished();
    switched = true;
    await p.locator('.sp-omni-hist-btn').click();
    const full = p.locator('.ask-input');
    await p.waitForFunction(t => document.querySelector('.ask-input')?.value === t, text);
    if (busy) {
      await running.started;
      await full.press('Enter');
      await p.getByText('上一轮还在回复，这件事还没发。等回复结束后再发。').first().waitFor();
      assert.ok(!steers.includes(name));
      assert.equal(await full.inputValue(), text);
      running.release();
    } else if (name === 'page-back' || name === 'page-cleared') {
      if (name === 'page-cleared') await p.locator('.ask-topic-x').click();
      if (await full.evaluate(e => e === document.activeElement)) await p.keyboard.press('Escape');
      await p.keyboard.press('Escape');
      const request = p.waitForRequest('**/api/chat/bubble');
      await p.locator('.sp-omni-input:visible').press('Enter');
      const payload = (await request).postDataJSON();
      assert.equal(payload.text, text);
      assert.equal(payload.scope.object, name === 'page-back' ? 'item:12' : '');
    } else {
      const request = p.waitForRequest('**/api/chat/threads/77/messages');
      await full.press('Enter');
      const payload = (await request).postDataJSON();
      assert.equal(payload.scope.object, 'item:12');
      assert.equal(payload.focus.id, 'item:12');
    }
    await p.context().close();
  }
  assert.deepEqual(errors, []);
  console.log(JSON.stringify({app: manifest.appJs, screens: [1440,390], afterLateGet: 'B', afterLatePost: 'Z', fresh: 'ZD', rollback: 'FG', conflict: 'FH', posts}));
} finally {
  clearTimeout(timeout);
  await browser.close();
}
