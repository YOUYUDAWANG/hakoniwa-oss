#!/usr/bin/env node
/**
 * 说话栏只留还在跑、卡住、或要你处理的后台单。
 * 对着已提交的 agent-ui/ask.js 渲染（发布仓不装 frontend/node_modules，不能靠 esbuild 现编源码）：
 * side.tasks 全是 phase=done（含「[自进化]」已上线、转存完成）时不渲染 .ask-tasks；
 * 混有一条 phase=running 时只显示这一条；卡住和待处理的留下。刷新后已完成的也不回来。
 */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

function task(over) {
  return {
    kind: 'deliverable', kind_label: '改动交付', detail: '', progress: null, progress_label: '',
    updated_at: '2026-11-24T03:00:00Z', started_at: null, age_label: '24分钟前', stale: false, here: false,
    ...over,
  };
}

const DONE_TASKS = [
  task({id: 'd1', title: '[自进化] 停订后日历仍预告续费', phase: 'done', status_text: '已上线', age_label: '24分钟前'}),
  task({id: 'd2', title: '[自进化] 另一份已上线', phase: 'done', status_text: '已上线', age_label: '56分钟前'}),
  task({id: 'd3', title: '[自进化] 一小时前那份', phase: 'done', status_text: '已上线', age_label: '1小时前'}),
  task({id: 'd4', title: '[自进化] 两小时前那份', phase: 'done', status_text: '已上线', age_label: '2小时前'}),
  task({id: 'g1', kind: 'gdrive', kind_label: '云盘转存', title: 'hiro Drive 转存', phase: 'done', status_text: '转存完成', age_label: '12小时前'}),
];
const MIXED_TASKS = [
  task({id: 'r1', title: '还在改日历预告', phase: 'running', status_text: '正在处理', age_label: '2分钟前', progress: 0.4}),
  ...DONE_TASKS,
];
const KEPT_TASKS = [
  task({id: 's1', kind: 'gdrive', kind_label: '云盘转存', title: '转存卡住了', phase: 'stalled', status_text: '可能卡住了'}),
  task({id: 'w1', title: '等你点头的那份', phase: 'waiting', status_text: '等你点头'}),
  ...DONE_TASKS,
];
const TASKS = {done: DONE_TASKS, mixed: MIXED_TASKS, kept: KEPT_TASKS};

const bundle = fs.readFileSync(path.join(ROOT, 'hakoniwa/static/agent-ui/ask.js'), 'utf8')
  .replace(/\\u([0-9a-fA-F]{4})/g, (_, h) => String.fromCharCode(parseInt(h, 16)));
assert.doesNotMatch(bundle, /收起已完成提示/, '构建产物里还留着只改内存的收起按钮，要重新 node build.mjs');
assert.match(bundle, /phase!=="done"/, '构建产物要带上「已完成不进说话栏」');

function pageHtml() {
  return `<!doctype html>
<meta charset="utf-8">
<title>说话栏</title>
<link rel="stylesheet" href="/static/agent-ui/ask.css">
<style>html,body,#host{height:100%;margin:0;background:#1c1916}#host{display:flex}#host>.ask{flex:1 1 auto;min-height:0}</style>
<div id="host"></div>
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

const STATIC = path.join(ROOT, 'hakoniwa/static');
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
  const page = await browser.newPage();
  let mode = 'done';
  const json = (data) => ({status: 200, contentType: 'application/json', body: JSON.stringify(data)});
  await page.route('**/api/**', (route) => {
    const reqPath = new URL(route.request().url()).pathname;
    if (reqPath === '/api/chat/side') {
      return route.fulfill(json({
        topics: [], outline: [], memories: [], remembers: [], remembers_total: 0,
        her: {online: true, ever: true, last_seen_at: null, busy: false, line: ''},
        made: [], tasks: TASKS[mode], tasks_sampled_at: new Date().toISOString(),
      }));
    }
    if (reqPath === '/api/chat/threads') return route.fulfill(json({threads: [], more: false, pinned: []}));
    if (reqPath === '/api/chat/current') return route.fulfill(json({thread: null, spoken_at: null, fresh: false}));
    if (reqPath === '/api/chat/models') return route.fulfill(json({models: ['助手'], default: '助手'}));
    if (reqPath === '/api/chat/her') return route.fulfill(json({online: true, ever: true, last_seen_at: null, line: ''}));
    if (reqPath.startsWith('/api/nijika/screen')) return route.fulfill(json({configured: false, reachable: false, sampled_at: new Date().toISOString()}));
    return route.fulfill(json({}));
  });
  const aboveInput = () => page.evaluate(() => {
    const input = document.querySelector('.ask-input');
    const foot = document.querySelector('.ask-foot');
    const bar = foot?.querySelector('.ask-tasks');
    const box = input?.getBoundingClientRect();
    const hits = [];
    if (box) {
      const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      while (walker.nextNode()) {
        const text = walker.currentNode.textContent || '';
        if (!text.includes('已上线') && !text.includes('转存完成')) continue;
        const el = walker.currentNode.parentElement;
        const r = el?.getBoundingClientRect();
        if (!r || r.width === 0 || r.height === 0) continue;
        const overlaps = r.left < box.right && r.right > box.left && r.bottom <= box.top + 1;
        if (overlaps) hits.push(text.trim());
      }
    }
    return {
      bootError: document.documentElement.dataset.bootError || '',
      bar: bar?.textContent || '',
      hasBar: Boolean(bar),
      hits,
      hasInput: Boolean(input),
    };
  });
  const openTalk = async (next) => {
    mode = next;
    await Promise.all([
      page.waitForResponse((r) => r.url().includes('/api/chat/side') && r.ok(), {timeout: 8000}),
      page.goto(`http://127.0.0.1:${port}/talk?mode=${next}`, {waitUntil: 'domcontentloaded'}),
    ]);
    await page.waitForFunction(() => document.documentElement.dataset.booted === '1' && document.querySelector('.ask-input'), {timeout: 8000});
    await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  };
  const expect = (view, next, width, height, reloaded) => {
    const where = `${width}×${height}${reloaded ? ' 刷新后' : ''}`;
    assert.equal(view.bootError, '', view.bootError);
    assert.equal(view.hasInput, true, `${where} 没有输入框`);
    assert.deepEqual(view.hits, [], `${where} 输入框上方还有已完成：${view.hits.join(' / ')} / ${view.bar}`);
    if (next === 'done') {
      assert.equal(view.hasBar, false, `${where} 全部完成时不该渲染 .ask-tasks：${view.bar}`);
      assert.equal(view.bar, '');
      return;
    }
    assert.equal(view.hasBar, true, `${where} 应渲染 .ask-tasks`);
    assert.doesNotMatch(view.bar, /已上线|转存完成|自进化|hiro Drive/);
    if (next === 'mixed') {
      assert.match(view.bar, /还在改日历预告/);
      assert.match(view.bar, /正在处理/);
      assert.doesNotMatch(view.bar, /项/, `${where} 不应把已完成的算进条数：${view.bar}`);
      return;
    }
    assert.match(view.bar, /转存卡住了/);
    assert.match(view.bar, /可能卡住了/);
    assert.match(view.bar, /2 项/);
  };
  for (const [width, height] of [[390, 844], [1280, 800]]) {
    await page.setViewportSize({width, height});
    for (const next of ['done', 'mixed', 'kept']) {
      await openTalk(next);
      expect(await aboveInput(), next, width, height, false);
      await Promise.all([
        page.waitForResponse((r) => r.url().includes('/api/chat/side') && r.ok(), {timeout: 8000}),
        page.reload({waitUntil: 'domcontentloaded'}),
      ]);
      await page.waitForFunction(() => document.documentElement.dataset.booted === '1' && document.querySelector('.ask-input'), {timeout: 8000});
      await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      expect(await aboveInput(), next, width, height, true);
    }
  }
  console.log('ok ask composer tasks');
} finally {
  await browser.close();
  await new Promise((resolve) => server.close(resolve));
}
