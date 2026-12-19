import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = fileURLToPath(new URL('..', import.meta.url));
const STATIC = path.join(ROOT, 'hakoniwa', 'static');

const TYPES = {
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
};

const HARNESS_HTML = `<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="/static/ui/tokens.css">
<link rel="stylesheet" href="/static/ui/components.css">
<link rel="stylesheet" href="/static/space/space.css">
<link rel="stylesheet" href="/static/space/space-talk.css">
<div id="toast-host" popover="manual"></div>
<main id="host"></main>
<script type="module">
  import { createT3WorkspaceView } from '/static/space/t3-workspace-view.js';
  import { createOmniConverse } from '/static/space/omni-converse.js';
  import { createConversationDraft } from '/static/space/conversation-draft.js';
  import { resolveSceneContext } from '/static/space/stage-bus.js';

  const draft = createConversationDraft({ upload: 'chat' });
  const presenceEvents = [];
  let t3View = null;
  const omni = createOmniConverse({
    draft,
    getSceneContext: () => resolveSceneContext({
      activePosture: 'workshop',
      postures: [['workshop', '工坊']],
      views: { workshop: t3View },
    }),
  });
  t3View = createT3WorkspaceView({
    onAskNijika: (ctx) => omni.askWithContext(ctx),
    initialThreadId: 'th-a',
    initialEnvId: 'env-mac',
    onPresenceChange: (info) => {
      presenceEvents.push(info);
      omni.setPresence('同看 · ' + info.label);
      omni.refreshSceneContext();
    },
  });
  omni.input.id = 'ws-omni-input';
  document.getElementById('host').append(t3View.root, omni.root);
  t3View.reveal({ threadId: 'th-a', envId: 'env-mac', mode: 'desk' });
  omni.setSceneContext();

  window.__wsTest = { t3View, omni, draft, presenceEvents };
  document.documentElement.dataset.ready = '1';
</script>
</html>`;

const SHELL_HARNESS_HTML = `<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="/static/ui/tokens.css">
<link rel="stylesheet" href="/static/ui/components.css">
<link rel="stylesheet" href="/static/app.css">
<div id="toast-host" popover="manual"></div>
<div id="host"></div>
<script type="module">
  import spaceView from '/static/space/space-shell.js';
  await spaceView(document.getElementById('host'));
  document.documentElement.dataset.spaceReady = '1';
</script>
</html>`;

function createTestOverview(reachable = true) {
  return {
    ok: true,
    configured: true,
    reachable,
    sampled_at: new Date().toISOString(),
    environment: { id: 'env-wsl', label: 'WSL' },
    peers: [{ connected: true, environment_id: 'env-mac', label: 'MacBook' }],
    pool: { providers: [{ provider: 'agy', label: 'AGY', state: 'ready', today_ok: 1 }] },
    projects: [{ project: '箱庭' }, { project: '年轮' }],
    threads: reachable ? [
      { thread_id: 'th-a', environment_id: 'env-mac', environment_label: 'MacBook', project: '箱庭', title: '修复登录', branch: 'feat/login', status: 'running' },
      { thread_id: 'th-b', environment_id: 'env-wsl', environment_label: 'WSL', project: '年轮', title: '优化列表', branch: 'feat/list', status: 'idle' },
      { thread_id: 'same-tid', environment_id: 'env-wsl', environment_label: 'WSL', project: '箱庭', title: '同名任务', branch: 'main', status: 'running' },
      { thread_id: 'same-tid', environment_id: 'env-mac', environment_label: 'MacBook', project: '箱庭', title: '同名任务', branch: 'main', status: 'waiting' },
      { thread_id: 'th-dup-1', environment_id: 'env-wsl', environment_label: 'WSL', project: '箱庭', title: '完全同名', branch: 'main', status: 'running' },
      { thread_id: 'th-dup-2', environment_id: 'env-wsl', environment_label: 'WSL', project: '箱庭', title: '完全同名', branch: 'main', status: 'idle' },
    ] : [],
  };
}

let overviewReachable = true;
let swapped = false;
let redirects = 0;
let overviewGate = null;
let bubbleMode = 'ok';
let bubbleGate = null;
let fileUploadGate = null;
let fileSeq = 100;
const bubbleRequests = [];
const presencePosts = [];
const fileUploads = [];

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  const readBody = () => new Promise((resolve) => {
    const chunks = [];
    req.on('data', (c) => chunks.push(c));
    req.on('end', () => resolve(Buffer.concat(chunks).toString('utf-8')));
  });

  if (url.pathname === '/harness.html') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(HARNESS_HTML);
    return;
  }
  if (url.pathname === '/shell-harness.html') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(SHELL_HARNESS_HTML);
    return;
  }
  if (url.pathname === '/api/t3/board') {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ ok: true, counts: { waiting: 1 }, lanes: [{
      key: 'waiting', label: '等你', count: 1, machines: [{ label: 'MacBook', online: true,
        items: [{ thread_id: 'same-tid', environment_id: 'env-mac', title: '同名任务', lane: 'waiting', reason: '等答复' }] }],
    }] }));
    return;
  }
  if (url.pathname === '/api/t3/overview') {
    if (overviewGate) await overviewGate();
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify(createTestOverview(overviewReachable)));
    return;
  }
  if (url.pathname.startsWith('/api/t3/threads/')) {
    const tid = decodeURIComponent(url.pathname.split('/').pop());
    const env = url.searchParams.get('env') || 'env-wsl';
    res.writeHead(200, { 'content-type': 'application/json' });
    if (tid === 'diff') {
      const to = Number(url.searchParams.get('to_turn'));
      res.end(JSON.stringify({ thread_id: 'th-a', environment_id: env, from_turn: to - 1, to_turn: to,
        diff_files: [{ path: 'src/main.py', status: 'modified', additions: 1, deletions: 1,
          patch: '@@ -1 +1 @@\n-old\n+revision' + to }] }));
    } else {
      res.end(JSON.stringify({ meta: { environment_id: swapped ? 'wrong' : env, thread_id: tid,
        run_count: 3, status: 'running', latest_run_id: 'r3' }, messages: [{ role: 'assistant', text: env + ':' + tid }], pending_requests: [] }));
    }
    return;
  }
  if (url.pathname === '/api/chat/current') {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ thread: { id: 9, title: '当前对话' }, spoken_at: new Date().toISOString(), fresh: false }));
    return;
  }
  if (url.pathname.startsWith('/api/chat/threads/9')) {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ thread: { id: 9, title: '当前对话' }, messages: [] }));
    return;
  }
  if (url.pathname === '/api/chat/files' && req.method === 'POST') {
    const name = url.searchParams.get('name') || 'file.txt';
    await readBody();
    if (fileUploadGate) await fileUploadGate();
    const id = ++fileSeq;
    fileUploads.push({ id, name });
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ file: { id, name, mime: 'text/plain', size: 4, kind: 'file' } }));
    return;
  }
  if (url.pathname.endsWith('/steer')) redirects++;
  if (url.pathname === '/api/chat/bubble' && req.method === 'POST') {
    const raw = await readBody();
    bubbleRequests.push(JSON.parse(raw));
    if (bubbleGate) await bubbleGate();
    if (bubbleMode === 'busy') {
      res.writeHead(409, { 'content-type': 'application/json' });
      res.end(JSON.stringify({ assistant_id: 11, detail: '正在回复' }));
      return;
    }
    if (bubbleMode === 'fail-503') {
      res.writeHead(503, { 'content-type': 'application/json' });
      res.end(JSON.stringify({ detail: '合成拦截失败' }));
      return;
    }
    res.writeHead(200, { 'content-type': 'text/event-stream; charset=utf-8' });
    res.end(
      'event: start\ndata: {"thread":{"id":9,"title":"当前对话"},"user":{"id":10},"assistant":{"id":11}}\n\n'
      + 'event: done\ndata: {"message":{"id":11,"status":"done","parts":[{"type":"text","text":"收到啦"}]}}\n\n',
    );
    return;
  }
  if (url.pathname === '/api/space/presence' && req.method === 'POST') {
    const raw = await readBody();
    presencePosts.push(JSON.parse(raw));
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ ok: true }));
    return;
  }
  if (url.pathname === '/api/auth/me' || url.pathname === '/api/auth/state') {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ logged_in: true, authenticated: true, owner: true }));
    return;
  }
  if (url.pathname.startsWith('/api/')) {
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ ok: true, items: [], threads: [], manifest: { lead_compass: null, curated_cards: [], workshop_strip: { active_count: 0, items: [] }, shield_whisper: { text: '' } } }));
    return;
  }
  const rel = url.pathname.startsWith('/static/') ? url.pathname.slice('/static/'.length) : '';
  const file = rel ? path.resolve(STATIC, rel) : '';
  if (!file || !file.startsWith(STATIC)) { res.writeHead(404); res.end(); return; }
  fs.readFile(file, (err, data) => {
    if (err) { res.writeHead(404); res.end(); return; }
    res.writeHead(200, { 'content-type': TYPES[path.extname(file)] || 'application/octet-stream' });
    res.end(data);
  });
});

await new Promise((r) => server.listen(0, '127.0.0.1', r));
const port = server.address().port;
const baseUrl = `http://127.0.0.1:${port}`;
const browser = await launchChromium();

try {
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  page.setDefaultTimeout(5000);
  const errors = [];
  page.on('pageerror', (e) => errors.push(e.message));

  await page.goto(`${baseUrl}/harness.html`, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('html[data-ready="1"]');
  await page.waitForSelector('.wk-desk:not([hidden])');

  const input = page.locator('#ws-omni-input');
  const topicChip = page.locator('.sp-omni-topic-chip');
  const presencePill = page.locator('.sp-omni-presence');
  const fileInput = page.locator('.sp-omni-dock input[type="file"]');

  const switchThread = async (envId, threadId) => {
    await page.evaluate(([e, t]) => {
      window.__wsTest.t3View.openThread({ envId: e, threadId: t, viewMode: 'desk' });
    }, [envId, threadId]);
    await page.waitForTimeout(40);
  };

  // 0) 初次仅添加附件（未打字）时也必须立刻固定上下文并明确显示引用对象；空稿切换可自由跟随
  await page.waitForFunction(() => document.querySelector('.sp-omni-topic-chip')?.textContent?.includes('修复登录'));
  await switchThread('env-wsl', 'th-b');
  await page.waitForFunction(() => document.querySelector('.sp-omni-topic-chip')?.textContent?.includes('优化列表'));
  await switchThread('env-mac', 'th-a');
  await page.waitForFunction(() => document.querySelector('.sp-omni-topic-chip')?.textContent?.includes('修复登录'));
  await fileInput.setInputFiles({ name: 'only-file.txt', mimeType: 'text/plain', buffer: Buffer.from('OF') });
  await page.getByRole('button', { name: '不发 only-file.txt', exact: true }).waitFor();
  assert.equal((await page.evaluate(() => window.__wsTest.draft.state.scope?.object)), 'env-mac:th-a');
  assert.match(await topicChip.textContent(), /修复登录/);
  await page.getByRole('button', { name: '不发 only-file.txt', exact: true }).click();

  // 1) A 写半句（含附件）-> 切 B 显示独立草稿 -> 回 A 恢复 -> 各自发送隔离
  await input.fill('检查 A 的日志');
  await fileInput.setInputFiles({ name: 'a.txt', mimeType: 'text/plain', buffer: Buffer.from('A1') });
  await page.getByRole('button', { name: '不发 a.txt', exact: true }).waitFor();
  assert.match(await topicChip.textContent(), /修复登录/);
  assert.match(await topicChip.textContent(), /MacBook/);

  await switchThread('env-wsl', 'th-b');
  await page.waitForFunction(() => document.querySelector('.sp-omni-topic-chip')?.textContent?.includes('优化列表'));
  assert.equal(await input.inputValue(), '', '切到 B 后应显示独立空草稿，不能带着 A 的半句');
  assert.equal(await page.getByRole('button', { name: '不发 a.txt', exact: true }).count(), 0, '切到 B 后不能带着 A 的附件');

  await input.fill('补充 B 的需求');
  await fileInput.setInputFiles({ name: 'b.txt', mimeType: 'text/plain', buffer: Buffer.from('B1') });
  await page.getByRole('button', { name: '不发 b.txt', exact: true }).waitFor();

  await switchThread('env-mac', 'th-a');
  await page.waitForFunction(() => document.querySelector('.sp-omni-topic-chip')?.textContent?.includes('修复登录'));
  assert.equal(await input.inputValue(), '检查 A 的日志', '切回 A 必须恢复 A 的半句草稿');
  assert.equal(await page.getByRole('button', { name: '不发 a.txt', exact: true }).count(), 1, '切回 A 必须恢复 A 的附件');
  assert.equal(await page.getByRole('button', { name: '不发 b.txt', exact: true }).count(), 0, '切回 A 不能混入 B 的附件');

  await switchThread('env-wsl', 'th-b');
  await page.waitForFunction(() => document.querySelector('.sp-omni-topic-chip')?.textContent?.includes('优化列表'));
  assert.equal(await input.inputValue(), '补充 B 的需求', '再次切回 B 必须恢复 B 的草稿');
  await input.press('Enter');
  await page.waitForFunction(() => !window.__wsTest.omni.isSending());
  const sentB = bubbleRequests.at(-1);
  assert.equal(sentB.text, '补充 B 的需求');
  assert.equal(sentB.scope.area, 'workshop');
  assert.equal(sentB.scope.object, 'env-wsl:th-b');
  assert.equal(sentB.focus.kind, 't3_thread');
  assert.equal(sentB.focus.env_id, 'env-wsl');
  assert.equal(sentB.file_ids.length, 1);

  await switchThread('env-mac', 'th-a');
  await page.waitForFunction(() => document.querySelector('.sp-omni-topic-chip')?.textContent?.includes('修复登录'));
  assert.equal(await input.inputValue(), '检查 A 的日志', 'B 发送完毕后，A 的草稿仍完好保留');
  console.log('PASS 1: A -> B -> A draft & attachment isolation');

  // 2) 设备 + 会话共同精确匹配：同会话 ID 不同设备 + 同名不同会话 ID + 未命中设备不串线
  await switchThread('env-mac', 'same-tid');
  await page.waitForFunction(() => {
    const t = document.querySelector('.sp-omni-topic-chip')?.textContent || '';
    return t.includes('同名任务') && t.includes('MacBook');
  });
  await input.fill('Mac 同号草稿');
  await fileInput.setInputFiles({ name: 'mac.txt', mimeType: 'text/plain', buffer: Buffer.from('M1') });
  await page.getByRole('button', { name: '不发 mac.txt', exact: true }).waitFor();

  await switchThread('env-wsl', 'same-tid');
  await page.waitForFunction(() => {
    const t = document.querySelector('.sp-omni-topic-chip')?.textContent || '';
    return t.includes('同名任务') && t.includes('WSL');
  });
  assert.equal(await input.inputValue(), '', '同 thread_id 不同设备必须视作不同会话并给独立草稿');
  await input.fill('WSL 同号草稿');
  await input.press('Enter');
  await page.waitForFunction(() => !window.__wsTest.omni.isSending());
  const sentWslSame = bubbleRequests.at(-1);
  assert.equal(sentWslSame.scope.object, 'env-wsl:same-tid');
  assert.equal(sentWslSame.focus.env_id, 'env-wsl');

  await switchThread('env-mac', 'same-tid');
  await page.waitForFunction(() => {
    const t = document.querySelector('.sp-omni-topic-chip')?.textContent || '';
    return t.includes('同名任务') && t.includes('MacBook');
  });
  assert.equal(await input.inputValue(), 'Mac 同号草稿', '回到 Mac 同号会话必须恢复 Mac 草稿');
  await input.press('Enter');
  await page.waitForFunction(() => !window.__wsTest.omni.isSending());
  const sentMacSame = bubbleRequests.at(-1);
  assert.equal(sentMacSame.scope.object, 'env-mac:same-tid');
  assert.equal(sentMacSame.focus.env_id, 'env-mac');

  // 同设备同名不同 ID
  await switchThread('env-wsl', 'th-dup-1');
  await page.waitForFunction(() => {
    const t = document.querySelector('.sp-omni-topic-chip')?.textContent || '';
    return t.includes('完全同名') && t.includes('th-dup-1');
  });
  await input.fill('同名一号');
  await switchThread('env-wsl', 'th-dup-2');
  await page.waitForFunction(() => {
    const t = document.querySelector('.sp-omni-topic-chip')?.textContent || '';
    return t.includes('完全同名') && t.includes('th-dup-2');
  });
  assert.equal(await input.inputValue(), '');
  await switchThread('env-wsl', 'th-dup-1');
  await page.waitForFunction(() => document.querySelector('#ws-omni-input').value === '同名一号');
  await input.fill('');
  await page.evaluate(() => { window.__wsTest.draft.update({ text: '' }); });

  // 不存在的设备 + 存在於另一设备的同名 thread_id：不得错误匹配 WSL 的元数据
  await switchThread('env-other', 'same-tid');
  await page.waitForFunction(() => window.__wsTest.t3View.getTalkContext().scope.object === 'env-other:same-tid');
  const otherCtx = await page.evaluate(() => window.__wsTest.t3View.getTalkContext());
  assert.equal(otherCtx.focus.env_id, 'env-other');
  assert.ok(!otherCtx.title.includes('WSL'), `不能跨设备借用 WSL 标题: ${otherCtx.title}`);
  console.log('PASS 2: exact device + thread matching (same id / same title)');

  // 3) 快览无具体对象时不得默默指向别的线程
  await switchThread('env-mac', 'th-a');
  await page.waitForFunction(() => document.querySelector('.sp-omni-topic-chip')?.textContent?.includes('修复登录'));
  await page.locator('.wk-navbottom button[aria-label="切到旧快览"]').click();
  await page.waitForFunction(() => !document.querySelector('.sp-omni-topic-chip') || document.querySelector('.sp-omni-topic-chip').hidden);
  assert.equal(await input.inputValue(), '', '切入快览时不应带着原线程 A 的草稿');
  assert.equal(await presencePill.textContent(), '同看 · 工坊');
  await page.locator('.sp-wb .sp-wb-row').waitFor({ state: 'attached' });
  assert.doesNotMatch(await page.locator('.sp-wb').textContent(), /null|undefined/);
  const cardsCtx = await page.evaluate(() => window.__wsTest.t3View.getTalkContext());
  assert.equal(cardsCtx.scope.object, '', '快览无具体对象时 scope.object 必须为空');
  const lastPres = await page.evaluate(() => window.__wsTest.presenceEvents.at(-1));
  assert.equal(lastPres.focusCard, null, '快览无具体对象时 focusCard 必须为 null');
  await input.fill('工坊总览提问');
  await input.press('Enter');
  await page.waitForFunction(() => !window.__wsTest.omni.isSending());
  const sentCards = bubbleRequests.at(-1);
  assert.equal(sentCards.scope.object, '', '快览无具体对象时发送不得指向别的线程');
  assert.ok(!sentCards.focus?.id && sentCards.focus?.kind !== 't3_thread');

  // 展开快览卡片 -> 指向该卡 -> 收起卡片 -> 回到无具体对象
  await page.locator('[data-thread="th-b"]').click();
  await page.waitForFunction(() => document.querySelector('.sp-omni-topic-chip')?.textContent?.includes('优化列表'));
  await page.locator('[data-thread="th-b"]').click();
  await page.waitForFunction(() => document.querySelector('.sp-omni-topic-chip')?.hidden === true);
  assert.equal((await page.evaluate(() => window.__wsTest.t3View.getTalkContext())).scope.object, '');

  // 离线状态切回工作台再切快览也不能保留旧 activeFocus
  overviewReachable = false;
  await page.locator('.sp-t3-float-dock button', { hasText: '三栏工坊' }).click();
  await page.evaluate(() => window.__wsTest.t3View.refresh());
  await page.locator('.wk-navbottom button[aria-label="切到旧快览"]').click();
  assert.equal((await page.evaluate(() => window.__wsTest.t3View.getTalkContext())).scope.object, '');
  overviewReachable = true;
  await page.evaluate(() => window.__wsTest.t3View.refresh());
  await page.locator('.sp-t3-float-dock button', { hasText: '三栏工坊' }).click();
  await page.waitForFunction(() => document.querySelector('.sp-omni-topic-chip')?.textContent?.includes('修复登录'));
  assert.equal(await input.inputValue(), '检查 A 的日志', '回到工作台后 A 的草稿仍在');
  console.log('PASS 3: cards overview without concrete target never points to another thread');

  // 4) 用户取消引用后不要随焦点跳动自动挂回（含非空草稿与空草稿）
  await input.fill('通用不绑定会话的问题');
  await topicChip.click();
  assert.equal(await topicChip.isVisible(), false, '点击取消引用后芯片必须隐藏');
  await page.evaluate(() => window.__wsTest.t3View.refresh());
  await switchThread('env-wsl', 'th-b');
  await switchThread('env-mac', 'th-a');
  await input.fill('通用不绑定会话的问题（再补充）');
  assert.equal(await topicChip.isVisible(), false, '焦点跳动与继续输入后绝不能自动挂回引用');
  await input.press('Enter');
  await page.waitForFunction(() => !window.__wsTest.omni.isSending());
  const sentUnscoped = bubbleRequests.at(-1);
  assert.equal(sentUnscoped.scope, undefined, '取消引用后发送不应带 workshop scope');
  assert.ok(!sentUnscoped.focus?.id && sentUnscoped.focus?.kind !== 't3_thread');

  // 发送完后留在同一会话继续初次输入/附件，应重新固定当前会话并显示引用对象
  await input.fill('发送后再聊 A');
  await page.waitForFunction(() => document.querySelector('.sp-omni-topic-chip')?.textContent?.includes('修复登录'));
  await input.fill('');
  await page.evaluate(() => { window.__wsTest.draft.update({ text: '' }); });

  // 切换到 B 再切回 A，在空草稿上先取消引用，再触发刷新后输入，也不得自动挂回当前会话
  await switchThread('env-wsl', 'th-b');
  await switchThread('env-mac', 'th-a');
  await page.waitForFunction(() => document.querySelector('.sp-omni-topic-chip')?.textContent?.includes('修复登录'));
  await topicChip.click();
  assert.equal(await topicChip.isVisible(), false);
  await page.evaluate(() => window.__wsTest.t3View.refresh());
  await page.waitForTimeout(40);
  assert.equal(await topicChip.isVisible(), false, '空稿取消引用后随刷新不得自动挂回');
  await input.fill('空稿取消后再输入');
  assert.equal(await topicChip.isVisible(), false);
  await input.press('Enter');
  await page.waitForFunction(() => !window.__wsTest.omni.isSending());
  assert.equal(bubbleRequests.at(-1).scope, undefined);
  console.log('PASS 4: cancelled reference does not re-attach on focus bounce');

  // 5) 发送失败应归回正确草稿 + 切换竞态不串线
  await switchThread('env-mac', 'th-a');
  await page.waitForFunction(() => document.querySelector('.sp-omni-topic-chip')?.textContent?.includes('修复登录'));
  await input.fill('A 失败待归位');
  await fileInput.setInputFiles({ name: 'fail-a.txt', mimeType: 'text/plain', buffer: Buffer.from('FA') });
  await page.getByRole('button', { name: '不发 fail-a.txt', exact: true }).waitFor();

  let releaseBubble;
  bubbleMode = 'fail-503';
  bubbleGate = () => new Promise((r) => { releaseBubble = r; });
  const reqPromise = page.waitForRequest('**/api/chat/bubble');
  await input.press('Enter');
  await reqPromise;

  // 在 A 请求仍在途时切换到 B，并在 B 输入新内容
  await switchThread('env-wsl', 'th-b');
  await page.waitForFunction(() => document.querySelector('.sp-omni-topic-chip')?.textContent?.includes('优化列表'));
  await input.fill('B 独立进行中');

  releaseBubble();
  await page.waitForFunction(() => !window.__wsTest.omni.isSending());
  assert.equal(await input.inputValue(), 'B 独立进行中', 'A 发送失败绝不能覆盖 B 的草稿');
  assert.match(await topicChip.textContent(), /优化列表/, 'A 发送失败绝不能把 B 的引用切回 A');
  assert.equal(await page.getByRole('button', { name: '不发 fail-a.txt', exact: true }).count(), 0);

  // 切回 A，A 的失败草稿和附件及引用对象必须完好归回 A
  await switchThread('env-mac', 'th-a');
  await page.waitForFunction(() => document.querySelector('.sp-omni-topic-chip')?.textContent?.includes('修复登录'));
  assert.equal(await input.inputValue(), 'A 失败待归位', 'A 发送失败后切回 A 必须归回 A 的原稿');
  assert.equal(await page.getByRole('button', { name: '不发 fail-a.txt', exact: true }).count(), 1, 'A 的附件也必须归回 A');
  bubbleMode = 'ok';
  bubbleGate = null;
  await input.press('Enter');
  await page.waitForFunction(() => !window.__wsTest.omni.isSending());
  const resentA = bubbleRequests.at(-1);
  assert.equal(resentA.text, 'A 失败待归位');
  assert.equal(resentA.scope.object, 'env-mac:th-a');
  assert.equal(resentA.file_ids.length, 1);

  swapped = true;
  const count = bubbleRequests.length;
  await input.fill('设备已变化');
  await input.press('Enter');
  await page.waitForFunction(() => !window.__wsTest.omni.isSending());
  assert.equal(bubbleRequests.length, count);
  assert.equal(await input.inputValue(), '设备已变化');
  swapped = false;
  bubbleMode = 'busy';
  await input.press('Enter');
  await page.waitForFunction(() => !window.__wsTest.omni.isSending());
  assert.equal(redirects, 0, '工坊绑定的消息不能变成给另一个回答的纯文本插话');
  assert.equal(await input.inputValue(), '设备已变化');
  bubbleMode = 'ok';
  await input.fill('');

  // 附件在途上传时从 A 切到 B：上传完成不能漏进 B，切回 A 才出现在 A
  let releaseUpload;
  fileUploadGate = () => new Promise((r) => { releaseUpload = r; });
  await fileInput.setInputFiles({ name: 'slow-a.txt', mimeType: 'text/plain', buffer: Buffer.from('SA') });
  await switchThread('env-wsl', 'th-b');
  await page.waitForFunction(() => document.querySelector('.sp-omni-topic-chip')?.textContent?.includes('优化列表'));
  assert.equal(await input.inputValue(), 'B 独立进行中');
  releaseUpload();
  fileUploadGate = null;
  await page.waitForTimeout(60);
  assert.equal(await page.getByRole('button', { name: '不发 slow-a.txt', exact: true }).count(), 0, 'A 在途附件完成后不能漏入 B');
  await switchThread('env-mac', 'th-a');
  await page.waitForFunction(() => document.querySelector('.sp-omni-topic-chip')?.textContent?.includes('修复登录'));
  await page.getByRole('button', { name: '不发 slow-a.txt', exact: true }).waitFor();

  // 同步竞态：迟到的 overview 不能倒灌旧焦点
  const overviewStarted = Promise.withResolvers();
  const releaseOverview = Promise.withResolvers();
  overviewGate = () => { overviewStarted.resolve(); return releaseOverview.promise; };
  const staleRefresh = page.evaluate(() => window.__wsTest.t3View.refresh());
  try {
    await Promise.race([
      overviewStarted.promise,
      staleRefresh.then(() => { throw new Error('旧概览请求未到夹具'); }),
    ]);
    await switchThread('env-wsl', 'th-b');
    const liveCtx = await page.evaluate(() => window.__wsTest.t3View.getTalkContext());
    assert.equal(liveCtx.scope.object, 'env-wsl:th-b', '未等定时轮询时必须即时读出新会话，防止请求错投');
  } finally {
    overviewGate = null;
    releaseOverview.resolve();
    await staleRefresh;
  }
  assert.equal((await page.evaluate(() => window.__wsTest.t3View.getTalkContext())).scope.object, 'env-wsl:th-b');
  console.log('PASS 5: failure recovery + upload & overview/route races');

  // 6) space-shell.js 真实联动验收：onPresenceChange 与草稿隔离在完整壳内生效
  const shellPage = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  shellPage.setDefaultTimeout(8000);
  shellPage.on('pageerror', (e) => errors.push(e.message));
  await shellPage.goto(`${baseUrl}/shell-harness.html#/space/workshop?thread=th-a&env=env-mac`, { waitUntil: 'domcontentloaded' });
  await shellPage.waitForSelector('html[data-space-ready="1"]');
  await shellPage.waitForSelector('.wk-desk:not([hidden])');
  await shellPage.getByRole('button', { name: '打开对话' }).click();
  await shellPage.waitForFunction(() => document.querySelector('.sp-omni-topic-chip')?.textContent?.includes('修复登录'));
  const shellInput = shellPage.locator('.sp-omni-input');
  await shellInput.fill('壳内 A 草稿');
  await shellPage.locator('.wk-projectthreads [data-wk-thread="env-wsl:th-b"]').click();
  await shellPage.waitForFunction(() => document.querySelector('.sp-omni-topic-chip')?.textContent?.includes('优化列表'));
  assert.equal(await shellInput.inputValue(), '', 'space-shell 内切到 B 必须显示独立空草稿');
  await shellPage.locator('.wk-projectthreads [data-wk-thread="env-mac:th-a"]').click();
  await shellPage.waitForFunction(() => document.querySelector('.sp-omni-topic-chip')?.textContent?.includes('修复登录'));
  assert.equal(await shellInput.inputValue(), '壳内 A 草稿', 'space-shell 内切回 A 必须恢复 A 草稿');
  await shellPage.keyboard.press('Escape');
  await shellPage.waitForFunction(() => !document.querySelector('.hk-space-root').classList.contains('is-chat-summoned'));
  await shellPage.close();
  console.log('PASS 6: full space-shell workshop draft isolation');

  assert.deepEqual(errors, [], `unexpected page errors: ${errors.join('; ')}`);
  console.log('space_workshop_draft_scope_behavior OK');
} finally {
  await browser.close();
  server.close();
}
