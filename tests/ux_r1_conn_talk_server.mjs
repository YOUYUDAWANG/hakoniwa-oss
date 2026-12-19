#!/usr/bin/env node
/**
 * Stream 1 端到端浏览器回归套件（2026-12-04）：
 * 1. 主壳单一连接态感知（2.5~3s 防抖离线胶囊 + 恢复联网自动消隐并重拉视图/未读数）+ 机器页采集源断流可见；
 * 2. 整页对话冷启动固定进 pin='main' 主对话「虹夏」、本机断网屏蔽远端排队提示改显诚实断网提示、390px 抽屉 #141210 实底且首项无强制金框；
 * 3. 底部气泡 409 -> /steer 插话成功后直连 attachStreaming(GET /events?after=0) 实时续流出字。
 */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa/static');

const MIME = {
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.html': 'text/html; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.webp': 'image/webp',
};

function createTestServer() {
  const stats = { unreadCalls: 0, opsCalls: 0, steerCalls: 0, attachedEventsCalls: 0, thread1Calls: 0 };
  const tenMinAgo = new Date(Date.now() - 10 * 60_000).toISOString();
  const srv = http.createServer(async (req, res) => {
    const url = new URL(req.url || '/', 'http://127.0.0.1');
    const p = url.pathname;
    const sendJson = (obj, code = 200) => {
      res.writeHead(code, { 'content-type': 'application/json; charset=utf-8' });
      res.end(JSON.stringify(obj));
    };
    if (p === '/shell-test') {
      res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
      res.end(`<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/static/space/space.css"><link rel="stylesheet" href="/static/space/space-clear.css">
<body class="is-space-mode"><div id="host"></div>
<script type="module">
  window.__hkForceSpaceStream = true;
  const { default: spaceView } = await import('/static/space/space-shell.js');
  await spaceView(document.getElementById('host'));
  document.documentElement.dataset.ready = '1';
</script></body>`);
      return;
    }
    if (p === '/talk-test') {
      res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
      res.end(`<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/static/space/space.css"><link rel="stylesheet" href="/static/space/space-clear.css"><link rel="stylesheet" href="/static/agent-ui/ask.css">
<style>html,body,.hk-space-root,#host{height:100%;margin:0;background:#1c1916}#host{display:flex}#host>.ask{flex:1 1 auto;min-height:0}</style>
<div class="hk-space-root" data-posture="talk"><div id="host" class="sp-ask"></div></div>
<script type="module">
  const { mountAsk } = await import('/static/agent-ui/ask.js');
  window.__ask = mountAsk(document.getElementById('host'), { herSide: true, pins: true, toast() {} });
  document.documentElement.dataset.ready = '1';
</script>`);
      return;
    }
    if (p === '/bubble-test') {
      res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
      res.end(`<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/static/space/space.css"><link rel="stylesheet" href="/static/space/space-talk.css"><link rel="stylesheet" href="/static/space/space-clear.css">
<body class="is-space-mode"><div class="hk-space-root is-chat-summoned"><div id="dock"></div></div>
<script type="module">
  const { createConversationDraft } = await import('/static/space/conversation-draft.js');
  const { createOmniConverse } = await import('/static/space/omni-converse.js');
  const draft = createConversationDraft({ upload: 'chat' });
  const omni = createOmniConverse({ draft, getSceneContext: () => ({ area: '台面', title: '台面', scope: { area: 'desk', object: '' } }) });
  document.getElementById('dock').append(omni.root);
  window.__omni = omni;
  document.documentElement.dataset.ready = '1';
</script></body>`);
      return;
    }
    if (p.startsWith('/static/')) {
      const fp = path.join(STATIC, p.slice('/static/'.length));
      if (fp.startsWith(STATIC) && fs.existsSync(fp) && fs.statSync(fp).isFile()) {
        res.writeHead(200, { 'content-type': MIME[path.extname(fp)] || 'application/octet-stream' });
        res.end(fs.readFileSync(fp));
        return;
      }
      res.writeHead(404); res.end('not found'); return;
    }
    if (p === '/api/space/stream') {
      res.writeHead(200, { 'content-type': 'text/event-stream', 'cache-control': 'no-cache', connection: 'keep-alive' });
      res.write(': connected\n\n');
      req.on('close', () => res.end());
      return;
    }
    if (p === '/api/space/desk') return sendJson({ version: 1, sampled_at: new Date().toISOString(), lead: null, ready_plates: [], awaiting_handoffs: [], quiet_line: '' });
    if (p === '/api/space/decide') return sendJson({ sampled_at: new Date().toISOString(), pending: [], cards: [], promises: [], drafts: [], mail_todo: [], portrait: [] });
    if (p === '/api/observatory/snapshot') return sendJson({ generated_at: new Date().toISOString(), fleet: { machines: [], quotas: [] }, finance: {}, projects: [] });
    if (p === '/api/butler/ops') {
      stats.opsCalls += 1;
      return sendJson({
        ready: true,
        sampled_at: new Date().toISOString(),
        sources_down: [{ source: 'wallet', label: 'Apple Pay 流水', hours: 96, expect: 86400 }],
        jobs: { jobs: [{ name: 'mail', label: '收信', state: 'ok', age_label: '1 分钟前', schedule: '每 2 分钟' }], mail_reauth: 0 },
        usage: { today: { tokens: 1200, runs: 2, by_job: {} }, week: { tokens: 8400, runs: 12, by_job: {} } },
        runs: [],
        missed: [],
      });
    }
    if (p === '/api/backfill') return sendJson({ sources: [] });
    if (p === '/api/chat/unread') { stats.unreadCalls += 1; return sendJson({ threads: 1 }); }
    if (p === '/api/chat/threads') {
      return sendJson({
        pinned: [{ id: 1, pin: 'main', title: '小夏', updated_at: tenMinAgo, unread: false }],
        threads: [{ id: 2, title: '晚到回执 · 曲库整理核验', updated_at: new Date().toISOString(), unread: true }],
        more: false,
      });
    }
    if (p === '/api/chat/current') {
      return sendJson({
        thread: { id: 2, title: '晚到回执 · 曲库整理核验', updated_at: new Date().toISOString() },
        spoken_at: tenMinAgo,
        fresh: true,
        main_thread: { id: 1, pin: 'main', title: '小夏' },
      });
    }
    if (p === '/api/chat/threads/1') {
      stats.thread1Calls += 1;
      return sendJson({
        thread: { id: 1, pin: 'main', title: '小夏' },
        messages: [{ id: 10, parent_id: null, role: 'assistant', status: 'done', parts: [{ type: 'text', text: '早安，主对话一直在这儿。' }], created_at: tenMinAgo }],
      });
    }
    if (p === '/api/chat/threads/2') {
      return sendJson({
        thread: { id: 2, title: '晚到回执 · 曲库整理核验' },
        messages: [{ id: 20, parent_id: null, role: 'assistant', status: 'done', parts: [{ type: 'text', text: '【晚到回执】曲库核验完成' }], created_at: tenMinAgo }],
      });
    }
    if (p === '/api/chat/her') {
      return sendJson({ online: false, ever: true, last_seen_at: tenMinAgo, line: '小夏现在不在线（最后在线 05:51），你的话排着，她回来就答' });
    }
    if (p === '/api/chat/models') return sendJson({ models: ['slot/chat'], default: 'slot/chat' });
    if (p === '/api/chat/side') {
      return sendJson({
        topics: [], outline: [], memories: [], remembers: [], remembers_total: 0,
        her: { online: false, ever: true, last_seen_at: tenMinAgo, busy: false, line: '不在线' },
        made: [], tasks: [], tasks_sampled_at: new Date().toISOString(),
      });
    }
    if (p === '/api/nijika/screen') return sendJson({ configured: false, reachable: false, sampled_at: new Date().toISOString() });
    if (p === '/api/chat/bubble' && req.method === 'POST') {
      return sendJson({ error: 'busy', detail: '上一轮还在回复', assistant_id: 88 }, 409);
    }
    if (p === '/api/chat/messages/88/steer' && req.method === 'POST') {
      stats.steerCalls += 1;
      return sendJson({ ok: true });
    }
    if (p === '/api/chat/messages/88/events') {
      stats.attachedEventsCalls += 1;
      res.writeHead(200, { 'content-type': 'text/event-stream; charset=utf-8', 'cache-control': 'no-cache' });
      const msg = { id: 88, parent_id: 87, role: 'assistant', status: 'done', parts: [{ type: 'text', text: '收到你的插话补充，已一并汇总处理好啦！' }] };
      res.write(`event: nijika\ndata: ${JSON.stringify({ message_id: 88, text: '正在汇总你的补充…', steps: [], ops: [] })}\n\n`);
      setTimeout(() => {
        res.write(`event: done\ndata: ${JSON.stringify({ message: msg })}\n\n`);
        res.end();
      }, 60);
      return;
    }
    return sendJson({ ok: true });
  });
  return { srv, stats };
}
export { createTestServer, launchChromium };
