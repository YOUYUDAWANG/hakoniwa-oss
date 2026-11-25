#!/usr/bin/env node
/**
 * 对话页底栏模型选择器回归验证（1280x800 桌面 + 390x844 手机）：
 * 1) 默认托管槽位 slot/hakoniwa-chat 解析为 grok-4.7 时：
 *    - 桌面底栏显示「默认 · grok-4.7」，无 slot/ 前缀；
 *    - 手机 390x844 底栏完整显示「grok-4.7」，不出现 slot/ 或 slot/hako... 截断；
 * 2) 打开下拉菜单：默认托管项置顶并标明「当前 grok-4.7」，列表中 0 个他系统 slot/* 项；
 * 3) 搜索切换其他真实模型（claude-sonnet-5-5）并切回默认托管；
 * 4) 选中默认托管发消息时，请求体仍传原槽位 ID「slot/hakoniwa-chat」以保持 HG 兜底；
 * 5) HG 解析不可用（resolved_model 为空）时优雅降级显示「默认模型」，不出现 slot/。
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
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>模型选择回归</title>
<link rel="stylesheet" href="/static/agent-ui/ask.css">
<style>html,body,#host{height:100%;margin:0;background:#1c1916}#host{display:flex}#host>.ask{flex:1 1 auto;min-height:0}</style>
<section id="host" class="sp-ask"></section>
<script type="module">
  try {
    const {mountAsk} = await import('/static/agent-ui/ask.js');
    mountAsk(document.getElementById('host'), {herSide: true, pins: true, toast() {}});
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

try {
  let modelsPayload = {
    models: ['slot/hakoniwa-chat', 'claude-sonnet-5-5', 'gpt-5.5', 'grok-4.7'],
    default: 'slot/hakoniwa-chat',
    default_meta: {
      managed: true,
      resolved_model: 'grok-4.7',
      display_name: '默认 · grok-4.7',
      fallbacks: ['claude-sonnet-5-5'],
    },
  };
  const sentPayloads = [];

  const setupPage = async (width, height) => {
    const page = await browser.newPage({viewport: {width, height}});
    await page.route('**/api/**', async (route) => {
      const req = route.request();
      const reqPath = new URL(req.url()).pathname;
      const json = (data) => ({status: 200, contentType: 'application/json', body: JSON.stringify(data)});
      if (reqPath === '/api/chat/models') return route.fulfill(json(modelsPayload));
      if (reqPath === '/api/chat/threads' && req.method() === 'POST') {
        return route.fulfill(json({thread: {id: 42, title: '新对话', model: 'slot/hakoniwa-chat', updated_at: new Date().toISOString(), archived: false, preview: '', unread: false}}));
      }
      if (reqPath === '/api/chat/threads/42/messages' && req.method() === 'POST') {
        sentPayloads.push(JSON.parse(req.postData() || '{}'));
        const sse = [
          'id: 1',
          'event: start',
          `data: ${JSON.stringify({thread: {id: 42, title: '新对话', model: 'slot/hakoniwa-chat', updated_at: new Date().toISOString(), archived: false, preview: '', unread: false}, user: {id: 1, parent_id: null, role: 'user', parts: [{type: 'text', text: '测试'}], status: 'done', created_at: new Date().toISOString()}, assistant: {id: 2, parent_id: 1, role: 'assistant', model: 'slot/hakoniwa-chat', parts: [], status: 'streaming', created_at: new Date().toISOString()}})}`,
          '',
          'id: 2',
          'event: done',
          `data: ${JSON.stringify({message: {id: 2, parent_id: 1, role: 'assistant', model: 'slot/hakoniwa-chat', parts: [{type: 'text', text: '收到'}], status: 'done', created_at: new Date().toISOString()}})}`,
          '',
          '',
        ].join('\n');
        return route.fulfill({status: 200, contentType: 'text/event-stream', body: sse});
      }
      if (reqPath === '/api/chat/threads') return route.fulfill(json({threads: [], more: false, pinned: []}));
      if (reqPath === '/api/chat/current') return route.fulfill(json({thread: null, spoken_at: null, fresh: false}));
      if (reqPath === '/api/chat/her') return route.fulfill(json({online: true, ever: true, last_seen_at: null, line: ''}));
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
    await page.goto(`http://127.0.0.1:${port}/talk`, {waitUntil: 'domcontentloaded'});
    await page.waitForFunction(() => document.documentElement.dataset.booted === '1' && document.querySelector('.ask-model-pill'), {timeout: 8000});
    await page.waitForFunction(() => {
      const txt = document.querySelector('.ask-model-pill')?.innerText || '';
      return txt.includes('grok-4.7') || txt.includes('默认模型');
    }, {timeout: 8000});
    return page;
  };

  // --- 1. 桌面 1280x800 ---
  const desk = await setupPage(1280, 800);
  const deskPill = await desk.evaluate(() => {
    const btn = document.querySelector('.ask-model-pill');
    const name = btn?.querySelector('.ask-model-name');
    return {
      text: (btn?.innerText || '').trim(),
      aria: btn?.getAttribute('aria-label') || '',
      title: btn?.getAttribute('title') || '',
      overflowX: name ? name.scrollWidth > name.clientWidth + 1 : true,
    };
  });
  assert.equal(deskPill.text, '默认 · grok-4.7', `桌面底栏文案不符: ${JSON.stringify(deskPill)}`);
  assert.doesNotMatch(deskPill.text + deskPill.aria + deskPill.title, /slot\//i, '桌面底栏暴露了 slot/');
  assert.equal(deskPill.overflowX, false, '桌面底栏模型名被截断');

  // 打开下拉菜单
  await desk.click('.ask-model-pill');
  await desk.waitForSelector('.ask-model-pop');
  const deskItems = await desk.evaluate(() =>
    Array.from(document.querySelectorAll('.ask-model-list [role="option"]')).map((li) => ({
      text: (li.innerText || '').replace(/\s+/g, ' ').trim(),
      isDefault: li.classList.contains('is-default'),
      isCurrent: li.classList.contains('is-current'),
    }))
  );
  assert.equal(deskItems.length, 4, `应有 1 默认托管 + 3 真实模型: ${JSON.stringify(deskItems)}`);
  assert.equal(deskItems[0].isDefault, true, '第一项应为默认托管');
  assert.equal(deskItems[0].isCurrent, true, '当前应选中默认托管');
  assert.match(deskItems[0].text, /默认托管.*当前 grok-4\.7/, `默认项文案不符: ${deskItems[0].text}`);
  for (const it of deskItems) {
    assert.doesNotMatch(it.text, /slot\//i, `下拉项泄露了 slot/: ${it.text}`);
  }

  // 搜索并切换到 claude-sonnet-5-5
  await desk.fill('.ask-model-search input', 'claude');
  const filtered = await desk.locator('.ask-model-list [role="option"]').allInnerTexts();
  assert.deepEqual(filtered.map((s) => s.trim()), ['claude-sonnet-5-5']);
  await desk.click('.ask-model-list [role="option"]');
  assert.equal((await desk.locator('.ask-model-pill').innerText()).trim(), 'claude-sonnet-5-5');

  // 再打开菜单切回默认托管
  await desk.click('.ask-model-pill');
  await desk.waitForSelector('.ask-model-item.is-default');
  await desk.click('.ask-model-item.is-default');
  assert.equal((await desk.locator('.ask-model-pill').innerText()).trim(), '默认 · grok-4.7');

  // 发消息验证仍传原槽位 ID，且回复底标不暴露 slot/
  await desk.fill('.ask-input', '你好');
  await desk.keyboard.press('Enter');
  await desk.waitForFunction(() => document.querySelector('.ask-answer[data-status="done"]'), {timeout: 8000});
  assert.equal(sentPayloads.length, 1);
  assert.equal(sentPayloads[0].model, 'slot/hakoniwa-chat', '发消息必须保留原槽位 ID 以保持 HG 兜底');
  const replyModelTag = (await desk.locator('.ask-by').innerText()).trim();
  assert.equal(replyModelTag, 'grok-4.7', `回复元信息不应暴露 slot/: ${replyModelTag}`);
  await desk.close();

  // --- 2. 手机 390x844 ---
  const mob = await setupPage(390, 844);
  const mobPill = await mob.evaluate(() => {
    const btn = document.querySelector('.ask-model-pill');
    const name = btn?.querySelector('.ask-model-name');
    return {
      text: (btn?.innerText || '').trim(),
      overflowX: name ? name.scrollWidth > name.clientWidth + 1 : true,
      rect: btn?.getBoundingClientRect().toJSON(),
    };
  });
  assert.equal(mobPill.text, 'grok-4.7', `手机窄屏应优先完整显示实际模型名: ${JSON.stringify(mobPill)}`);
  assert.equal(mobPill.overflowX, false, `手机底栏模型名不应被截断: ${JSON.stringify(mobPill)}`);

  await mob.click('.ask-model-pill');
  await mob.waitForSelector('.ask-model-pop');
  const mobPop = await mob.evaluate(() => {
    const pop = document.querySelector('.ask-model-pop');
    const r = pop.getBoundingClientRect();
    const items = Array.from(pop.querySelectorAll('[role="option"]')).map((li) => (li.innerText || '').replace(/\s+/g, ' ').trim());
    return {left: r.left, right: r.right, vw: window.innerWidth, items};
  });
  assert.ok(mobPop.left >= 0 && mobPop.right <= mobPop.vw + 1, `手机下拉菜单超出视口: ${JSON.stringify(mobPop)}`);
  assert.match(mobPop.items[0], /默认托管.*当前 grok-4\.7/);
  for (const t of mobPop.items) assert.doesNotMatch(t, /slot\//i);
  await mob.close();

  // --- 3. 优雅降级（HG /slots 解析不可用） ---
  modelsPayload = {
    models: ['slot/hakoniwa-chat', 'claude-sonnet-5-5', 'grok-4.7'],
    default: 'slot/hakoniwa-chat',
    default_meta: {
      managed: true,
      resolved_model: '',
      display_name: '默认模型',
      fallbacks: [],
    },
  };
  const deg = await setupPage(1280, 800);
  const degText = (await deg.locator('.ask-model-pill').innerText()).trim();
  assert.equal(degText, '默认模型', `降级展示不符: ${degText}`);
  assert.doesNotMatch(degText, /slot\//i);
  await deg.click('.ask-model-pill');
  const degFirst = (await deg.locator('.ask-model-item.is-default').innerText()).replace(/\s+/g, ' ').trim();
  assert.match(degFirst, /默认托管/);
  assert.doesNotMatch(degFirst, /slot\//i);
  await deg.close();

  console.log('OK: ask_model_slot_picker (desktop 1280x800 + mobile 390x844 + degraded)');
} finally {
  await browser.close();
  server.close();
}
