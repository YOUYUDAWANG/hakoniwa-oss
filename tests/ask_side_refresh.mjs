#!/usr/bin/env node
/**
 * 聊天旁的任务栏多久跟上服务端（对着已提交的 agent-ui/ask.js，接口是假的，用虚拟时钟量秒数）：
 * 在跑→完工 ≤8 秒；她正在答话时照常更新（原来停着不动）；工坊有变化的通知一到马上重取；
 * 断网时旧内容带「可能不是最新」提示，网络恢复立即重取。
 */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa/static');
const html = `<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/static/agent-ui/ask.css">
<style>html,body,#host{height:100%;margin:0}#host{display:flex}#host>.ask{flex:1 1 auto;min-height:0}</style><div id="host"></div>
<script type="module">const {mountAsk}=await import('/static/agent-ui/ask.js');window.opened=[];window.ask=mountAsk(document.getElementById('host'),{herSide:true,pins:true,toast(){},openPage(p){window.opened.push(p)}});</script>`;
const server = http.createServer((req, res) => {
  const p = new URL(req.url, 'http://x').pathname;
  if (p === '/talk') { res.writeHead(200, {'content-type': 'text/html; charset=utf-8'}); return res.end(html); }
  const f = path.join(STATIC, p.replace(/^\/static\//, ''));
  if (p.startsWith('/static/') && f.startsWith(STATIC) && fs.existsSync(f)) {
    res.writeHead(200, {'content-type': f.endsWith('.js') ? 'text/javascript' : f.endsWith('.css') ? 'text/css' : 'application/octet-stream'});
    return res.end(fs.readFileSync(f));
  }
  res.writeHead(404); res.end();
});
await new Promise(r => server.listen(0, '127.0.0.1', r));
const url = `http://127.0.0.1:${server.address().port}/talk`;
const browser = await launchChromium();
const LABEL = {running: '第 2 轮 · 正在推进', done: '第 2 轮已完工 · 待验收'};

async function scene(phase, extras = []) {
  const state = {phase, posts: [], offline: false, calls: 0, streaming: false};
  const ctx = await browser.newContext({viewport: {width: 1440, height: 900}, serviceWorkers: 'block'});
  const page = await ctx.newPage();
  await page.clock.install();
  const json = d => ({status: 200, contentType: 'application/json', body: JSON.stringify(d)});
  const thread = {id: 7, title: '测试对话', pinned: true, archived: false, updated_at: new Date().toISOString()};
  await page.route('**/api/**', route => {
    const p = new URL(route.request().url()).pathname;
    if (state.offline) return route.abort('internetdisconnected');
    if (p === '/api/chat/side') {
      state.calls++;
      const phase = state.phase;
      const response = json({topics: [], outline: [], memories: [], remembers: [], remembers_total: 0, made: [],
        her: {online: true, ever: true, last_seen_at: null, busy: false, line: ''}, tasks_sampled_at: new Date().toISOString(),
        tasks: state.tasks ?? [{id: 'w', kind: 't3_watch', kind_label: '箱庭 · R2', title: '样本单', phase, status_text: LABEL[phase],
          detail: '', progress: null, progress_label: '', updated_at: new Date().toISOString(), started_at: null, age_label: '刚刚', stale: false, here: true}]});
      if (state.holdNext) { state.holdNext = false; state.release = () => route.fulfill(response); return; }
      return route.fulfill(response);
    }
    if (p === '/api/chat/threads') return route.fulfill(json({threads: [], more: false, pinned: [thread]}));
    if (p === '/api/chat/threads/7/messages' && route.request().method() === 'POST') {
      state.posts.push(route.request().postDataJSON());
      return; // 不再返回新一轮，便于核对只发送一次
    }
    if (p === '/api/chat/threads/7') {
      const at = new Date().toISOString();
      return route.fulfill(json({thread, has_more: false, earliest_id: 1, messages: [
        {id: 1, parent_id: null, role: 'user', speaker: 'user', parts: [{type: 'text', text: '测试'}], status: 'done', created_at: at},
        {id: 2, parent_id: 1, role: 'assistant', speaker: 'nijika', parts: [{type: 'text', text: '好'}, ...extras], status: state.streaming ? 'streaming' : 'done', created_at: at}]}));
    }
    if (p.endsWith('/events')) return;   // 她这一轮一直没答完
    if (p === '/api/chat/current') return route.fulfill(json({thread: null, spoken_at: null, fresh: false}));
    if (p === '/api/chat/models') return route.fulfill(json({models: ['虹夏'], default: '虹夏'}));
    if (p === '/api/chat/her') return route.fulfill(json({online: true, ever: true, last_seen_at: null, line: ''}));
    if (p.startsWith('/api/nijika/screen')) return route.fulfill(json({configured: false, reachable: false}));
    return route.fulfill(json({}));
  });
  const settle = () => new Promise(r => setTimeout(r, 40));
  const advance = async sec => { for (let i = 0; i < sec; i++) { await page.clock.runFor(1000); await settle(); } };
  const panel = () => page.evaluate(() => document.querySelector('.ask-her')?.textContent || '');
  const until = async (text, max = 120) => { for (let s = 0; s <= max; s++) { if ((await panel()).includes(text)) return s; await advance(1); } return null; };
  await page.goto(url, {waitUntil: 'domcontentloaded'});
  for (let i = 0; i < 100 && !(await panel()).includes(LABEL[phase]); i++) await advance(1);
  const align = async () => { const n = state.calls; for (let i = 0; i < 90 && state.calls === n; i++) await advance(1); };
  return {ctx, page, state, advance, panel, until, align};
}

try {
  // 在跑 → 完工：最坏 8 秒
  let s = await scene('running'); await s.align(); s.state.phase = 'done';
  const t1 = await s.until(LABEL.done); assert.ok(t1 !== null && t1 <= 9, `在跑→完工应在 8 秒内跟上，实际 ${t1}`); await s.ctx.close();

  // 她正在答话时：照常更新
  s = await scene('running'); await s.align(); s.state.streaming = true; await s.advance(14);
  s.state.phase = 'done'; const t2 = await s.until(LABEL.done);
  assert.ok(t2 !== null && t2 <= 10, `她答话时侧栏也要更新，实际 ${t2}`); await s.ctx.close();

  // 工坊通知：空闲页（60 秒轮询）一收到就重取；别的集合的通知不重取
  s = await scene('done'); await s.align(); s.state.phase = 'running';
  const before = s.state.calls;
  await s.page.evaluate(() => window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed', {detail: {collection: 'calendar'}})));
  await s.advance(2); assert.equal(s.state.calls, before, '别的集合变了不该重取');
  await s.page.evaluate(() => window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed', {detail: {collection: 'workshop'}})));
  const t3 = await s.until(LABEL.running); assert.ok(t3 !== null && t3 <= 3, `工坊通知后应马上重取，实际 ${t3}`); await s.ctx.close();

  // 局部请求失败与全页断网都保留旧内容并标明状态。
  const hasOfflineNotice = text => /可能不是最新|网络已断开/.test(text);
  s = await scene('done'); await s.align(); s.state.offline = true; s.state.phase = 'running';
  for (let i = 0; i < 70 && !hasOfflineNotice(await s.panel()); i++) await s.advance(1);
  assert.ok(hasOfflineNotice(await s.panel()) && (await s.panel()).includes(LABEL.done), '断网时要有过时提示，旧内容还在');
  s.state.offline = false; await s.page.evaluate(() => window.dispatchEvent(new Event('online')));
  const t4 = await s.until(LABEL.running); assert.ok(t4 !== null && t4 <= 3, `网络恢复后应马上更新，实际 ${t4}`);
  assert.ok(!hasOfflineNotice(await s.panel()), '恢复后提示要消失'); await s.ctx.close();
  // 慢的旧轮询晚到时，不能把已刷新到的完成状态盖回运行中。
  s = await scene('running'); await s.align();
  const refreshNow = () => s.page.evaluate(() => window.dispatchEvent(new Event('online')));
  s.state.holdNext = true;
  await refreshNow();
  for (let i = 0; i < 5 && !s.state.release; i++) await s.advance(1);
  assert.ok(s.state.release, '旧请求应已暂停');
  s.state.phase = 'done';
  await refreshNow();
  assert.notEqual(await s.until(LABEL.done, 3), null, '先收到新回复');
  await s.state.release();
  await s.advance(1);
  assert.ok((await s.panel()).includes(LABEL.done), '慢请求不能让任务回到旧状态');
  await s.ctx.close();
  // 只变计数或等待时长时，不重写 live 区。具体进度仍能在按钮上查；状态变化才更新。
  s = await scene('running');
  const drive = count => ({id: 'd', kind: 'gdrive', kind_label: '云盘转存', title: '曲谱',
    phase: 'running', status_text: `正在转存 ${count}/500`, progress: count / 500, here: true});
  const bar = s.page.locator('.ask-tasks');
  s.state.tasks = [drive(1)];
  await refreshNow();
  await bar.getByText('正在转存 1/500', {exact: true}).waitFor({timeout: 3000});
  await s.page.locator('.ask-answer button').first().focus();
  await bar.evaluate(el => {
    window.liveChanges = 0;
    window.readPoint = document.activeElement;
    new MutationObserver(changes => { window.liveChanges += changes.length; })
      .observe(el.querySelector('[role="status"]'), {subtree: true, childList: true, characterData: true});
  });
  s.state.tasks = [drive(2)];
  await s.advance(9);
  assert.match(await bar.locator('.ask-tasks-toggle').innerText(), /正在转存 2\/500/);
  assert.deepEqual(await s.page.evaluate(() => [window.liveChanges, document.activeElement === window.readPoint]), [0, true]);
  s.state.tasks = [{...drive(2), phase: 'stalled', status_text: '超过 5分钟 无进展，可能卡住了'}];
  await refreshNow();
  await bar.getByRole('status').filter({hasText: '待核对'}).waitFor({state: 'attached', timeout: 3000});
  assert.equal(await s.page.evaluate(() => window.liveChanges), 1);
  // 轮询把另一个同名待定项提到前面时，键盘当前操作仍要看得见，并指向原工坊。
  const watches = Array.from({length: 8}, (_, i) => ({id: 'w' + i, kind: 't3_watch', kind_label: '箱庭 · R2',
    title: '同名委托', here: true, detail: '箱庭 · 隔离', phase: 'running', status_text: LABEL.running, t3_thread_id: 'job' + i, t3_env_id: 'room' + i}));
  s.state.tasks = watches;
  await refreshNow();
  await bar.locator('.ask-tasks-count').filter({hasText: '8 项'}).waitFor({timeout: 3000});
  const input = s.page.locator('.ask-input');
  await input.fill('先别发，等我确认');
  await s.page.evaluate(() => {
    window.ask.setTopic({label:'原曲', scope:{area:'music',object:'song:1'}, focus:{title:'原曲'}});
    window.ask.setDraftFiles([{id:'held', name:'谱面.txt', kind:'file'}]);
  });
  const panel = s.page.locator('.ask-her-task');
  const links = panel.getByRole('button', {name:/^查看工坊/});
  assert.equal(await links.count(), 8);
  assert.equal(await panel.getByText('接着聊').count(), 0);
  const names = await links.evaluateAll(nodes => nodes.map(n => n.getAttribute('aria-label')));
  assert.equal(new Set(names).size, 8);
  await links.nth(1).click();
  assert.deepEqual(await s.page.evaluate(() => window.opened), []);
  assert.equal(await input.inputValue(),'先别发，等我确认');
  await s.page.locator('.ask-draft',{hasText:'谱面.txt'}).waitFor();
  await s.page.getByRole('button', {name:'移除 谱面.txt'}).click();
  await links.nth(1).click();
  await s.page.setViewportSize({width: 390, height: 660});
  await bar.locator('.ask-tasks-toggle').click();
  const list = bar.locator('.ask-tasks-list');
  assert.equal(await list.getByText('接着聊').count(), 0);
  const go = list.locator('.ask-task-row').nth(4).getByRole('button',{name:/^查看工坊/});
  // 展开是鼠标操作；要让浏览器进入键盘模式，确实 Tab 到目标，而不是脚本直接 focus。
  await list.locator('.ask-task-row').nth(3).getByRole('button',{name:/^查看工坊/}).focus();
  await s.page.keyboard.press('Tab');
  assert.ok(await go.evaluate(btn => btn.matches(':focus-visible')), 'Tab 应落在第五项工坊入口');
  await go.evaluate(btn => {
    window.target = btn;
    const list = btn.closest('.ask-tasks-list');
    list.scrollTop += btn.getBoundingClientRect().bottom - list.getBoundingClientRect().bottom + 6;
  });
  const spot = () => list.evaluate(el => {
    const b = window.target.getBoundingClientRect(), box = el.getBoundingClientRect();
    return [document.activeElement === window.target, b.top >= box.top && b.bottom <= box.bottom, el.scrollTop];
  });
  const beforeSort = await spot();
  assert.deepEqual(beforeSort.slice(0, 2), [true, true]);
  await s.advance(9);
  assert.deepEqual(await spot(), beforeSort, '相同轮询不能移动当前操作');
  s.state.tasks = [...watches.slice(0, -1), {...watches.at(-1), needs_owner: true, phase: 'waiting', status_text: '等你定方案'}];
  await s.advance(9);
  assert.match(await list.locator('.ask-task-row').first().innerText(), /等你定方案/);
  assert.deepEqual((await spot()).slice(0, 2), [true, true], '重排后键盘操作必须留在视窗内');
  await s.page.keyboard.press('Enter');
  assert.deepEqual(await s.page.evaluate(() => window.opened), [
    {page:'workshop', thread_id:'job1', env_id:'room1'}, {page:'workshop', thread_id:'job4', env_id:'room4'}]);
  assert.equal(await input.inputValue(),'先别发，等我确认');
  await s.page.locator('.ask-topic',{hasText:'原曲'}).waitFor();
  s.state.tasks = [{...watches[0], t3_env_id:'  '}, {...watches[1], t3_thread_id:''}];
  await refreshNow();
  await list.getByText('无法定位工坊会话').first().waitFor({timeout:3000});
  assert.equal(await list.getByRole('button').count(),0);
  await s.ctx.close();
  // 同一回复的主按钮可直接发，铅笔和 mode=fill 只能填。两者都不能替换或带走别的草稿。
  s = await scene('done', [{type:'suggestions', id:'choices', items:[
    {label:'先拟稿', text:'建议拟稿', mode:'fill'}, {label:'直接问', text:'建议问题', mode:'send'},
  ]}]);
  const field = s.page.locator('.ask-input');
  const fill = s.page.getByRole('button', {name:'先拟稿', exact:true});
  const edit = s.page.getByRole('button', {name:'填入输入框微调：直接问', exact:true});
  const direct = s.page.getByRole('button', {name:'直接问', exact:true});
  const saved = () => s.page.evaluate(() => JSON.parse(localStorage.getItem('hk.ask.drafts') || '[]').find(([k]) => k === 't7')?.[1]);
  const protectedDraft = async expected => {
    for (const item of [fill, edit, direct]) {
      await item.click({timeout:3000});
      assert.equal(await field.inputValue(), expected);
    }
    assert.deepEqual(s.state.posts, []);
  };
  await field.fill('我还没写完');
  await protectedDraft('我还没写完');
  assert.equal(await saved(), '我还没写完');
  await field.fill('');
  await s.page.evaluate(() => window.ask.setDraftFiles([{id:'hold', name:'未确认.txt', kind:'file'}]));
  await protectedDraft('');
  await s.page.getByRole('button', {name:'移除 未确认.txt'}).click();
  await s.page.evaluate(() => window.ask.setTopic({label:'原曲', scope:{area:'music',object:'song:1'}, focus:{title:'原曲'}}));
  await protectedDraft('');
  await s.page.getByRole('button', {name:'不带「原曲」'}).click();
  const ime = type => field.evaluate((el, type) => el.dispatchEvent(new CompositionEvent(type, {bubbles:true})), type);
  await field.focus();
  await ime('compositionstart');
  await protectedDraft('');
  await ime('compositionend');
  await fill.click();
  assert.equal(await field.inputValue(), '建议拟稿');
  await field.fill('');
  await edit.click();
  assert.equal(await field.inputValue(), '建议问题');
  await field.fill('');
  assert.equal(await saved(), undefined);
  assert.deepEqual(s.state.posts, []);
  const posting = s.page.waitForRequest(r => r.method() === 'POST' && r.url().endsWith('/threads/7/messages'), {timeout:3000});
  await direct.click();
  await posting;
  await s.advance(1);
  assert.equal(s.state.posts.length, 1);
  const [post] = s.state.posts;
  assert.equal(post.text, '建议问题');
  assert.deepEqual(post.file_ids, []);
  assert.equal(post.scope, undefined);
  assert.equal(post.focus, undefined);
  await s.ctx.close();
  console.log('ok');
} finally {
  await browser.close(); server.close();
}
