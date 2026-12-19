#!/usr/bin/env node
/**
 * 回归：对话页不再永久卡死在「正在取这段对话… / 正在找…」。
 * 1) 首次进入列表与正文请求挂起：4 秒后露出「重试」，点击「重试」（或调用 refresh）能掐断挂死请求并立即加载成功；
 * 2) 成功加载后刷新页面：即使接口暂时挂起，也能从本地缓存秒出上次的会话列表、对话正文与模型名，不卡空白转圈；
 * 3) 离线时缓存内待拍板卡只读，实况恢复后按服务端状态展示；
 * 4) 已确认的回复接流耗尽，恢复联网只核对一次原消息，不重提、不丢草稿；
 * 5) 收到 401 时清掉本地缓存，不继续展示过期登录的旧内容。
 */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa/static');

function pageHtml() {
  return `<!doctype html>
<meta charset="utf-8">
<title>对话加载自愈</title>
<link rel="stylesheet" href="/static/agent-ui/ask.css">
<style>html,body,#host{height:100%;margin:0;background:#1c1916}#host{display:flex}#host>.ask{flex:1 1 auto;min-height:0}</style>
<div id="host"></div>
<script type="module">
  try {
    const {mountAsk} = await import('/static/agent-ui/ask.js');
    window.__ask = mountAsk(document.getElementById('host'), {herSide: true, pins: true, toast() {}});
    document.documentElement.dataset.booted = '1';
  } catch (err) {
    document.documentElement.dataset.bootError = String(err && (err.stack || err));
  }
</script>`;
}

const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  if (url.pathname === '/talk') {
    res.writeHead(200, {'content-type': 'text/html; charset=utf-8'});
    res.end(pageHtml());
    return;
  }
  if (url.pathname.startsWith('/static/')) {
    const file = path.normalize(path.join(STATIC, url.pathname.slice('/static/'.length)));
    if (file.startsWith(STATIC) && fs.existsSync(file)) {
      const ext = path.extname(file);
      const type = ext === '.css' ? 'text/css' : ext === '.js' ? 'text/javascript' : 'application/octet-stream';
      res.writeHead(200, {'content-type': type});
      res.end(fs.readFileSync(file));
      return;
    }
  }
  res.writeHead(404); res.end();
});

await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
const port = server.address().port;
const browser = await launchChromium();
const pendingRoutes = [];

try {
  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  const json = (data, status = 200) => ({status, contentType: 'application/json', body: JSON.stringify(data)});

  let phase = 'hang-first';
  let holdNext;
  const added = [];
  const longOriginal = '封面'.repeat(39) + '🟡📒' + '\n只做窄版，不发布。';
  let threadReqCount = 0;
  let threadsReqCount = 0;
  let streamStatus = '', eventReads = 0, submissions = 0;

  await page.addInitScript(() => {
    // 预置上次看过主对话 #64，模拟刷新或冷启动恢复
    if (!localStorage.getItem('hk.ask.thread')) localStorage.setItem('hk.ask.thread', '64');
  });

  await page.route('**/api/**', async (route) => {
    const reqPath = new URL(route.request().url()).pathname;
    if (streamStatus && route.request().method() === 'POST' && reqPath.startsWith('/api/chat/')) submissions++;
    if (reqPath === '/api/chat/messages/104/events') {
      const body = eventReads++ === 0 ? 'id: 1\nevent: nijika\ndata: {"message_id":104,"text":"已核对三份。"}\n\n' : '';
      return route.fulfill({contentType: 'text/event-stream', body});
    }
    if (reqPath === '/api/chat/threads') {
      threadsReqCount += 1;
      if (phase === 'hang-first' && threadsReqCount === 1) { pendingRoutes.push(route); return; }
      if (phase === 'hang-all') { pendingRoutes.push(route); return; }
      if (phase === 'unauth') return route.fulfill(json({error: 'unauthorized', detail: '登录过期了'}, 401));
      return route.fulfill(json({
        pinned: [{id: 64, title: '虹夏', pin: 'main', updated_at: '2026-11-28T09:00:00Z', preview: '晚饭吃什么'}],
        threads: [{id: 88, title: '周末看番清单', updated_at: '2026-11-28T08:00:00Z', preview: '孤独摇滚'}],
        more: false,
      }));
    }
    if (reqPath === '/api/chat/threads/64') {
      threadReqCount += 1;
      if (phase === 'hang-first' && threadReqCount === 1) { pendingRoutes.push(route); return; }
      if (phase === 'hang-all') { pendingRoutes.push(route); return; }
      if (phase === 'offline') return route.abort('internetdisconnected');
      if (phase === 'unauth') return route.fulfill(json({error: 'unauthorized', detail: '登录过期了'}, 401));
      const response = json({
        thread: {id: 64, title: '虹夏', pin: 'main', updated_at: '2026-11-28T09:00:00Z'},
        messages: [
          {id: 101, parent_id: null, role: 'user', parts: [{type: 'text', text: '今天天气不错'}], status: 'done', created_at: '2026-11-28T08:59:00Z'},
          {id: 102, parent_id: 101, role: 'assistant', model: 'slot/chat', parts: [{type: 'text', text: '是呀，刚好适合出去走走'}, {type: 'widget', id: 'workshop-1', prompt: '工坊继续吗？', options: [{label: '继续跑', value: 'continue'}], state: phase === 'dismissed' ? 'dismissed' : 'open', t3_target: {thread_id: 'th-1', env_id: 'env-test', request_id: 'req-1'}}], status: 'done', created_at: '2026-11-28T09:00:00Z'},
          ...(streamStatus ? [
            {id: 103, parent_id: 102, role: 'user', parts: [{type: 'text', text: longOriginal}], status: 'done'},
            {id: 104, parent_id: 103, role: 'assistant', parts: [{type: 'text', text: '已核对三份。'}], status: streamStatus, error: streamStatus === 'failed' ? '原目录暂不可用' : ''},
          ] : []),
          ...added,
        ],
        has_more: false,
        earliest_id: 101,
      });
      if (holdNext) {
        holdNext(() => route.fulfill(response));
        holdNext = undefined;
        return;
      }
      return route.fulfill(response);
    }
    if (reqPath === '/api/chat/models') {
      if (phase === 'hang-all') { pendingRoutes.push(route); return; }
      if (phase === 'unauth') return route.fulfill(json({error: 'unauthorized'}, 401));
      return route.fulfill(json({
        models: ['slot/chat', 'gemini-4-neon'],
        default: 'slot/chat',
        default_meta: {managed: true, resolved_model: 'gemini-4-neon', display_name: '默认 · gemini-4-neon'},
      }));
    }
    if (reqPath === '/api/chat/her') return route.fulfill(json({online: true, ever: true, last_seen_at: null, line: ''}));
    if (reqPath === '/api/chat/current') return route.fulfill(json({thread: null, spoken_at: null, fresh: false}));
    if (reqPath === '/api/chat/side') {
      return route.fulfill(json({
        topics: [], outline: [], memories: [], remembers: [], remembers_total: 0,
        her: {online: true, ever: true, last_seen_at: null, busy: false, line: ''},
        made: [], tasks: [], tasks_sampled_at: new Date().toISOString(),
      }));
    }
    if (reqPath.startsWith('/api/nijika/screen')) return route.fulfill(json({configured: false, reachable: false, sampled_at: new Date().toISOString()}));
    return route.fulfill(json({}));
  });

  // 场景 1：首次加载挂起，超过 4 秒露出「重试」，点击后立刻打断挂死请求并加载成功
  await page.goto(`http://127.0.0.1:${port}/talk`, {waitUntil: 'domcontentloaded'});
  await page.waitForFunction(() => document.documentElement.dataset.booted === '1', {timeout: 8000});
  await page.waitForSelector('.ask-blank .ask-note', {timeout: 3000});
  await page.waitForSelector('.ask-blank .ask-note .ask-link', {timeout: 6500});
  await page.click('.ask-blank .ask-note .ask-link');
  await page.waitForFunction(() => document.body.innerText.includes('是呀，刚好适合出去走走') && document.body.innerText.includes('周末看番清单'), {timeout: 5000});
  assert.ok(threadReqCount >= 2, `期望点击重试后发起第 2 次正文请求，实际=${threadReqCount}`);

  assert.equal(await page.getByRole("button", {name: "继续跑", exact: true}).count(), 1);

  // 场景 2：刷新页面但全部聊天接口挂起 -> 本地缓存秒出上次对话、列表与模型名
  // 升级前的缓存：旧工具名不代表接单。标题与详情同改，回答里的同一句话不改。
  await page.evaluate(() => {
    const key = 'hk.ask.cache.v1', cache = JSON.parse(localStorage.getItem(key));
    cache.active.messages.find(m => m.id === 102).parts.push(
      {type: 'tool', label: '查记录 · 交后台查办 2 次', steps: [{label: '交后台查办', ok: false}]},
      {type: 'text', text: '原话：交后台查办。'},
    );
    localStorage.setItem(key, JSON.stringify(cache));
  });
  phase = 'hang-all';
  await page.reload({waitUntil: 'domcontentloaded'});
  await page.waitForFunction(
    () => document.documentElement.dataset.booted === '1'
      && document.body.innerText.includes('是呀，刚好适合出去走走')
      && document.body.innerText.includes('周末看番清单')
      && document.body.innerText.includes('gemini-4-neon'),
    {timeout: 3000},
  );
  const blankLoading = await page.$('.ask-blank .ask-note');
  assert.equal(blankLoading, null, '有本地缓存时不应退回全屏空白转圈');

  const steps = page.locator('.ask-steps');
  assert.equal(await steps.locator('button').innerText(), '查记录 · 调用后台工具 2 次');
  await steps.locator('button').click();
  assert.match(await steps.locator('li').innerText(), /调用后台工具.*没办成/s);
  assert.match(await page.locator('.ask-answer').innerText(), /原话：交后台查办。/);

  // 场景 3：缓存正文照常出现，刷新失败的旧卡保持只读。
  phase = 'offline';
  const offlineFailure = page.waitForEvent('requestfailed', req =>
    new URL(req.url()).pathname === '/api/chat/threads/64' && req.failure()?.errorText.includes('ERR_INTERNET_DISCONNECTED'));
  await page.reload({waitUntil: 'domcontentloaded'});
  await offlineFailure;
  await page.getByText('正在同步最新状态…').waitFor();
  assert.equal(await page.getByRole('button', {name: '继续跑', exact: true}).count(), 0);
  assert.equal(await page.getByText('是呀，刚好适合出去走走').count(), 1);

  phase = 'dismissed';
  await page.evaluate(() => window.__ask.refresh());
  await page.getByText('已略过：工坊继续吗？').waitFor();
  assert.equal(await page.getByText('正在同步最新状态…').count(), 0);

  // 场景 4：断流和服务端失败都是 failed，不能因状态名相同一直显示客户端断流错误。
  streamStatus = 'streaming';
  await page.evaluate(() => window.__ask.refresh());
  const reply = page.locator('.ask-answer[data-msg-id="104"]');
  await reply.getByText(/已核对三份/).waitFor();
  await page.locator('.ask-input').fill('下一句还没写完');
  await reply.getByText(/网络断了，这条回复没收完/).waitFor({timeout: 20000});
  const before = threadReqCount;
  streamStatus = 'failed';
  await page.evaluate(() => { window.dispatchEvent(new Event('online')); window.dispatchEvent(new Event('online')); });
  await reply.getByText(/原目录暂不可用/).waitFor({timeout: 1700});
  assert.equal(threadReqCount, before + 1);
  assert.equal(submissions, 0);
  assert.equal(await reply.count(), 1);
  assert.equal(await page.locator('.ask-input').inputValue(), '下一句还没写完');

  // 场景 5：资源通知排队后已离页，气泡再通知刷新也不应清整页未读。回来才补读一次。
  const hiddenAt = threadReqCount;
  await page.evaluate(() => {
    window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed', {detail: {collection: 'chat'}}));
    window.__ask.setActive(false);
    window.__ask.refresh();
  });
  await page.waitForTimeout(350);
  assert.equal(threadReqCount, hiddenAt);
  const resumed = page.waitForResponse(r => new URL(r.url()).pathname === '/api/chat/threads/64');
  await page.evaluate(() => { window.__ask.setActive(true); window.__ask.refresh(); });
  await resumed;
  assert.equal(threadReqCount, hiddenAt + 1);
  assert.equal(submissions, 0);
  assert.equal(await page.locator('.ask-input').inputValue(), '下一句还没写完');

  // 场景 6：切后台前的旧 GET 在恢复前后返回，都不能让新回执等到下个轮询。
  const settledReads = eventReads;
  const visibility = hidden => page.evaluate(hidden => {
    Object.defineProperty(document, 'visibilityState', {configurable: true, value: hidden ? 'hidden' : 'visible'});
    Object.defineProperty(document, 'hidden', {configurable: true, value: hidden});
    document.dispatchEvent(new Event('visibilitychange'));
  }, hidden);
  for (const id of [105, 106]) {
    const started = new Promise(resolve => { holdNext = resolve; });
    await page.evaluate(() => window.__ask.refresh());
    const releaseOld = await started;
    await visibility(true);
    if (id === 105) await releaseOld();
    added.push({id, parent_id: id - 1, role: 'assistant', parts: [{type: 'text', text: '新回执' + id}], status: 'done'});
    const requests = threadReqCount;
    await visibility(false);
    const receipt = page.locator('.ask-answer[data-msg-id="' + id + '"]');
    await receipt.waitFor({timeout: 2000});
    if (id === 106) await releaseOld();
    await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
    assert.equal(threadReqCount, requests + 1);
    assert.equal(await receipt.count(), 1);
    assert.equal(await page.locator('.ask-input').inputValue(), '下一句还没写完');
    assert.equal(submissions, 0);
  }

  // 先回前台、后联网。没有本机断流草稿时，另一端发来的回执也要及时补读。
  await visibility(true);
  await ctx.setOffline(true);
  await page.waitForFunction(() => !navigator.onLine);
  added.push({id: 107, parent_id: 106, role: 'assistant', parts: [{type: 'text', text: '夜景稿已送达'}], status: 'done'});
  const offlineAt = threadReqCount;
  await visibility(false);
  await ctx.setOffline(false);
  await page.locator('.ask-answer[data-msg-id="107"]').waitFor({timeout: 2000});
  await page.evaluate(() => window.dispatchEvent(new Event('online')));
  await page.waitForTimeout(100);
  assert.equal(threadReqCount, offlineAt + 1);
  assert.equal(await page.locator('.ask-input').inputValue(), '下一句还没写完');
  assert.equal(submissions, 0);

  // 较长离线由外壳先发连接态事件，再合并刷新。不要额外拉一遍或重接已结束的流。
  const shellAt = threadReqCount;
  const shellRead = page.waitForResponse(r => new URL(r.url()).pathname === '/api/chat/threads/64');
  await page.evaluate(() => {
    for (const offline of [true, false]) window.dispatchEvent(new CustomEvent('hakoniwa:conn-change', {detail: {offline}}));
    window.dispatchEvent(new Event('online'));
  });
  await page.waitForTimeout(180);
  await page.evaluate(() => window.__ask.refresh());
  await shellRead;
  assert.equal(threadReqCount, shellAt + 1);
  assert.equal(eventReads, settledReads);

  // 场景 7：接流连响应头都没拿到。切出后服务端已收尾，回来不等旧连接断掉。
  // 旧回答还在续流：只查点中的原话，不因别的请求忙碌而隐藏，也不放开改写。
  const checked = [];
  let lostAccess = false, holdProgress;
  await page.route('**/api/chat/threads/64/messages/*/progress', route => {
    const path = new URL(route.request().url()).pathname;
    checked.push([route.request().method(), path]);
    if (holdProgress) { holdProgress(route); holdProgress = null; return; }
    if (lostAccess) return route.fulfill(json({detail: '内部原因'}, 403));
    return route.fulfill(json(path.includes('/103/') ? {
      line: '有 1 份原件可打开。', files: [{name: '目录.txt', url: '/api/chat/files/list'}],
    } : {line: '最新一份仍在核对。', files: []}));
  });
  let holdEvents;
  const held = new Promise(resolve => { holdEvents = resolve; });
  await page.route('**/api/chat/messages/109/events?*', route => {
    pendingRoutes.push(route);
    holdEvents(route);
  });
  const waiting = {id: 109, parent_id: 108, role: 'assistant', parts: [], status: 'streaming'};
  added.push({id: 108, parent_id: 107, role: 'user', parts: [{type: 'text', text: '最后一份？'}], status: 'done'}, waiting);
  await page.evaluate(() => window.__ask.refresh());
  const oldStream = await held;
  const answer = page.locator('.ask-answer[data-msg-id="109"]');
  await answer.waitFor();
  assert.equal(await page.evaluate(() => window.__ask.isBusy()), true);

  const progress = page.getByRole('dialog', {name: '这件事后来呢'});
  const check = async id => {
    const origin = page.locator('.ask-said[data-msg-id="' + id + '"]');
    await origin.hover();
    assert.equal(await origin.getByRole('button', {name: '改写'}).count(), 0);
    await origin.getByRole('button', {name: '查这句话的进展'}).click({timeout: 2000});
  };
  assert.deepEqual(checked, []);
  await check(103);
  assert.equal(await progress.getByRole('link', {name: '目录.txt'}).getAttribute('href'), '/api/chat/files/list?protected=09');
  const expand = progress.getByRole('button', {name:'展开原话'});
  assert.equal(await expand.getAttribute('aria-expanded'), 'false');
  assert.doesNotMatch(await progress.innerText(), /只做窄版/);
  await expand.click();
  assert.ok((await progress.innerText()).includes(longOriginal));
  await progress.getByRole('button', {name:'收起原话', expanded:true}).click();
  assert.doesNotMatch(await progress.innerText(), /只做窄版/);
  await expand.click();
  // 刚打开回执后回前台：原段明确撤权才撤下，不因 500 猜失权，也不重查原件。
  const probePath = '**/api/chat/threads/64?limit=20&before_id=110';
  for (const status of [500, 403]) {
    await page.route(probePath, route => route.fulfill(json({detail:'内部原因'}, status)), {times:1});
    const seen = page.waitForResponse(r => r.url().includes('before_id=110') && r.status() === status, {timeout:2000});
    await visibility(true);
    await visibility(false);
    await (await seen).finished();
    if (status === 500) assert.equal(await progress.getByRole('link').count(), 1);
    else await progress.getByText('当前无法查看这段对话的回执。').waitFor({timeout:1600});
  }
  assert.doesNotMatch(await progress.innerText(), /目录\.txt|有 1 份原件|内部原因/);
  assert.equal(await progress.getByRole('link').count(), 0);
  assert.equal(checked.length, 1);
  assert.doesNotMatch(await progress.innerText(), /原话|只做窄版/);
  await page.keyboard.press('Escape');
  await check(103);
  const earlier = new Promise(resolve => { holdProgress = resolve; });
  await progress.getByRole('button', {name: '重新核对'}).click();
  const oldRead = await earlier;
  await page.keyboard.press('Escape');
  await check(108);
  await progress.getByText('最新一份仍在核对。').waitFor();
  assert.equal(await expand.count(), 0);
  await oldRead.fulfill(json({line: '旧原话的迟到回执', files: [{name: '旧稿.txt', url: '/api/chat/files/old'}]})).catch(() => {});
  await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
  assert.doesNotMatch(await progress.innerText(), /迟到回执|旧稿/);
  assert.equal(await progress.getByRole('link').count(), 0);
  await page.keyboard.press('Escape');
  lostAccess = true;
  await check(103);
  await progress.getByText(/暂时查不到进展/).waitFor();
  assert.equal(await expand.count(), 0);
  assert.doesNotMatch(await progress.innerText(), /目录\.txt|内部原因/);
  assert.deepEqual(checked, [103, 103, 103, 108, 103].map(id => ['GET', '/api/chat/threads/64/messages/' + id + '/progress']));
  assert.equal(submissions, 0);
  assert.equal(await page.evaluate(() => window.__ask.isBusy()), true);
  assert.equal(await page.locator('.ask-input').inputValue(), '下一句还没写完');
  await page.evaluate(() => window.__ask.setActive(false));
  await progress.waitFor({state: 'hidden', timeout: 1800});
  const isProbe = r => {
    const url = new URL(r.url());
    return url.pathname === '/api/chat/threads/64' && url.search === '?limit=20&before_id=110';
  };
  const stillWaiting = page.waitForResponse(isProbe, {timeout: 2500});
  await page.evaluate(() => { window.__ask.setActive(false); window.__ask.setActive(true); window.__ask.refresh(); });
  await stillWaiting;
  assert.equal(await progress.count(), 0);
  assert.equal(await page.evaluate(() => window.__ask.isBusy()), true);
  // 再次切出，前一次核对仍在路上：旧的“在答”不能挡住新结果。
  await visibility(true);
  const blocked = new Promise(resolve => { holdNext = resolve; });
  await visibility(false);
  const releaseEarlier = await blocked;
  await visibility(true);
  Object.assign(waiting, {status: 'done', parts: [{type: 'text', text: '已核实：共四份。'}]});
  const requestsBeforeReturn = threadReqCount;
  await visibility(false);
  await answer.getByText('已核实：共四份。').waitFor({timeout: 2500});
  assert.equal(threadReqCount, requestsBeforeReturn + 1);
  await releaseEarlier().catch(() => {});
  await oldStream.fulfill({contentType: 'text/event-stream', body: 'id: 1\nevent: nijika\ndata: {"text":"旧回复"}\n\n'}).catch(() => {});
  await page.waitForTimeout(100);
  assert.equal(await page.evaluate(() => window.__ask.isBusy()), false);
  assert.equal(await answer.count(), 1);
  assert.match(await answer.innerText(), /已核实：共四份/);
  assert.equal(await page.locator('.ask-input').inputValue(), '下一句还没写完');
  assert.equal(submissions, 0);

  // 收到首段后断开，续流 GET 失败不等于生成失败；重试只应核对原回答。
  const user = {id: 110, parent_id: 109, role: 'user', parts: [{type: 'text', text: '把清单给我'}], status: 'done'};
  const assistant = {id: 111, parent_id: 110, role: 'assistant', parts: [], status: 'streaming'};
  const sends = [];
  await page.route('**/api/chat/threads/64/messages', route => {
    sends.push(route.request().postDataJSON().text);
    added.push(user, assistant);
    const body = 'id: 1\nevent: start\ndata: ' + JSON.stringify({user, assistant})
      + '\n\nid: 2\nevent: nijika\ndata: {"message_id":111,"text":"已核对清单。"}\n\n';
    return route.fulfill({contentType: 'text/event-stream', body});
  });
  await page.route('**/api/chat/messages/111/events?*', route =>
    route.fulfill(json({detail: '暂时无法接续'}, 500)));
  const input = page.locator('.ask-input');
  await input.fill('把清单给我');
  await input.press('Enter');
  const accepted = page.locator('.ask-answer[data-msg-id="111"]');
  await accepted.getByText('已核对清单。').waitFor({timeout: 3000});
  await input.fill('还没想好下一句');
  await accepted.getByText('暂时无法接续').waitFor({timeout: 4000});
  // 列表先回、正文慢到。缓存断流现场，等下验冷启动的父链。
  const slowSync = new Promise(resolve => { holdNext = resolve; });
  await page.evaluate(() => window.__ask.refresh());
  const releaseSync = await slowSync;
  await page.waitForFunction(() => JSON.parse(localStorage.getItem('hk.ask.cache.v1'))?.active?.messages?.some(m => m.id === 111 && m.status === 'failed'), null, {timeout: 3000});
  const failedBoot = await page.evaluate(() => localStorage.getItem('hk.ask.cache.v1'));
  Object.assign(assistant, {status: 'done', parts: [{type: 'file', file_id: 'list', name: '核实清单.txt'}]});
  const nextRequest = page.waitForRequest(r => ['/api/chat/threads/64', '/api/chat/messages/111/regenerate'].includes(new URL(r.url()).pathname), {timeout: 3000});
  await accepted.getByRole('button', {name: '重试', exact: true}).click();
  assert.equal((await nextRequest).method(), 'GET', '已经收到首段，重试不能重新生成');
  await accepted.getByRole('link', {name: '核实清单.txt'}).waitFor({timeout: 3000});
  assert.deepEqual(sends, ['把清单给我']);
  assert.equal(submissions, 0);
  await releaseSync().catch(() => {});
  assert.equal(await input.inputValue(), '还没想好下一句');

  await page.evaluate(data => localStorage.setItem('hk.ask.cache.v1', data), failedBoot);
  const slowBoot = new Promise(resolve => { holdNext = resolve; });
  await page.reload({waitUntil: 'domcontentloaded'});
  const releaseBoot = await slowBoot;
  await accepted.getByText('这条回复还没重新核对。').waitFor({timeout: 3000});
  assert.equal(await accepted.getByRole('button', {name: '重新生成'}).count(), 0);
  assert.equal(await page.getByText('把清单给我', {exact: true}).count(), 1);
  assert.equal(await accepted.getByRole('button', {name: '重试'}).count(), 0);
  await releaseBoot();
  await accepted.getByRole('link', {name: '核实清单.txt'}).waitFor({timeout: 3000});
  assert.equal(submissions, 0);

  // 回到前台时还在答，核对刚结束才完成；旧续流连响应头都没拿到。无需再切一次。
  await page.clock.install();
  let eventOpens = 0;
  let holdStream;
  const stalled = new Promise(resolve => { holdStream = resolve; });
  await page.route('**/api/chat/messages/113/events?*', route => {
    eventOpens++;
    pendingRoutes.push(route);
    holdStream(route);
  });
  const last = {id: 113, parent_id: 112, role: 'assistant', parts: [], status: 'streaming'};
  added.push({id: 112, parent_id: 111, role: 'user', parts: [{type: 'text', text: '另有几份？'}], status: 'done'}, last);
  await input.fill('这句还不发');
  await page.evaluate(() => window.__ask.refresh());
  const stream = await stalled;
  const finalAnswer = page.locator('.ask-answer[data-msg-id="113"]');
  await finalAnswer.waitFor({timeout: 2500});
  let probes = 0;
  page.on('request', req => { if (req.url().endsWith('/threads/64?limit=20&before_id=114')) probes++; });
  const initial = page.waitForResponse(r => r.url().endsWith('/threads/64?limit=20&before_id=114'));
  await page.evaluate(() => { window.__ask.setActive(false); window.__ask.setActive(true); });
  await initial;
  Object.assign(last, {status: 'done', parts: [{type: 'text', text: '另有五份。'}]});
  await page.clock.fastForward(10500);
  await finalAnswer.getByText('另有五份。').waitFor({timeout: 2500});
  await stream.fulfill({contentType: 'text/event-stream', body: 'id: 1\nevent: nijika\ndata: {"text":"已过期"}\n\n'}).catch(() => {});
  await page.clock.fastForward(11000);
  assert.equal(await page.evaluate(() => window.__ask.isBusy()), false);
  assert.equal(probes, 2); // 返回时一次、等不到续流头后一次
  assert.equal(eventOpens, 1);
  assert.equal(await finalAnswer.getByText('另有五份。').count(), 1);
  assert.equal(await input.inputValue(), '这句还不发');
  assert.deepEqual(sends, ['把清单给我']);
  assert.equal(submissions, 0);

  // 工坊业务与回复是否正常结束独立。旧原话的进展仍能查，重生成不是只读查询。
  for (const [i, label] of ['工坊启动失败 1 次', '工坊结果未确认', '工坊已建 1 个会话', '调用工坊'].entries()) {
    const id = 114 + 2 * i;
    added.push({id, parent_id:id-1, role:'user', status:'done', parts:[{type:'text',text:'同名封面'}]},
      {id:id+1, parent_id:id, role:'assistant', status:i===1?'done':'failed', error:'合成对照',
        parts:[{type:'tool', label, ...(i===3?{}:{workshop_receipt:label})}, {type:'text', text:'工坊结果未确认'}]});
  }
  await page.evaluate(() => window.__ask.refresh());
  await page.locator('.ask-answer[data-msg-id="121"]').waitFor();
  for (const id of [115,117,119,121]) {
    const row = page.locator('.ask-answer[data-msg-id="'+id+'"]');
    await row.hover();
    for (const name of ['重试','重新生成']) {
      assert.equal(await row.getByRole('button',{name,exact:true}).count(), id===121?1:0, name+' '+id);
    }
    const owner = page.locator('.ask-said[data-msg-id="'+(id-1)+'"]');
    await owner.hover();
    assert.equal(await owner.getByRole('button',{name:'查这句话的进展'}).count(), 1);
  }
  assert.equal(await input.inputValue(), '这句还不发');
  assert.equal(submissions, 0);

  // 场景 8：401 刷新时清掉本地缓存
  await page.evaluate(() => window.__ask.setActive(false));
  phase = 'unauth';
  await page.evaluate(() => { window.__ask.setActive(true); window.__ask.refresh(); });
  await page.waitForFunction(() => !localStorage.getItem('hk.ask.cache.v1'), {timeout: 5000});

  console.log('ok ask load resilience');
} finally {
  for (const r of pendingRoutes) { try { await r.abort(); } catch { /* ignore */ } }
  await browser.close();
  await new Promise((resolve) => server.close(resolve));
}
