import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import http from 'node:http';
import { launchChromium } from './_playwright_helper.mjs';
const root = process.cwd();
const shotDir = process.env.DESK_KIT_SHOT_DIR || '';
const items = [{
  id: 1,
  slug: 'today-board',
  title: '今天推进',
  kind: 'mini_tool',
  placement: 'desk',
  widget_type: 'board',
  widget_spec: {
    title: '今天推进',
    subtitle: '虹夏按今天任务搭的手头板',
    sections: [
      {
        id: 'm',
        type: 'metrics',
        title: '今日经营',
        items: [
          { id: 'rev', label: '煤炉净利', value: '¥18,400', delta: '+12%', tone: 'up', hint: '5 单' },
          { id: 'pending', label: '待发货', value: '2 单', tone: 'neutral', hint: '17:00 截单' },
        ],
      },
      {
        id: 'c',
        type: 'checklist',
        title: '现场勾选',
        allow_add: true,
        items: [
          { id: 'pack', label: '打包两单现货', qty: '2', note: '气泡袋' },
          { id: 'post', label: '去邮局寄出' },
        ],
      },
      {
        id: 'cmp',
        type: 'compare',
        title: '耳机比选',
        allow_pick: true,
        options: [
          { id: 'a', title: '索尼 XM6', badge: '推荐', price: '¥49,800', pros: ['降噪强', '轻'], cons: ['贵'] },
          { id: 'b', title: '森海 M4', price: '¥36,500', pros: ['续航 60h'], cons: ['略重'] },
        ],
      },
      {
        id: 'sch',
        type: 'schedule',
        title: '下午节奏',
        blocks: [
          { id: 's1', time: '14:00', title: '研究室组会', note: '带实验曲线' },
          { id: 's2', time: '16:30', title: '邮局寄件' },
        ],
      },
    ],
    actions: [
      { id: 'next', label: '按现在进度排下一步', prompt: '看我主页小组件的最新状态，帮我排下一步' },
    ],
  },
  version: 1,
}];
const kv = {};
const writes = [];
const kitReply = {id: 92, role: 'assistant', status: 'done', parts: [
  {type: 'text', text: '已更新'}, {type: 'page', slug: items[0].slug},
]};
let writeRequests = 0;
let currentItems = items;
const html = `<!doctype html><meta charset="utf-8">
<link rel="stylesheet" href="/static/space/space.css">
<link rel="stylesheet" href="/static/space/space-clear.css">
<style>html,body{margin:0;background:#181512}.hk-space-root{box-sizing:border-box;position:static;width:100%;height:auto;min-height:100vh;padding:24px;background:linear-gradient(135deg,#241e19 0%,#141210 58%,#2d241c 100%);color:#fff8ee}.hk-space-root[data-light-stage]{background:#f6f4f0;color:#1c1b19}</style>
<div class="hk-space-root" id="app"></div>
<script type="module">
import {createDeskView} from '/static/space/desk-view.js';
import {createOmniConverse} from '/static/space/omni-converse.js';
import {createSpaceTalkController} from '/static/space/space-stay.js';
const app = document.querySelector('#app');
const omni = createOmniConverse();
const talk = createSpaceTalkController({
  getPosture: () => 'desk', getHash: () => location.hash,
  applySummon: (open) => app.classList.toggle('is-chat-summoned', open),
  askWithContext: (ctx) => omni.askWithContext(ctx),
});
const lead = {
  id: 'focus-day',
  title: '把箱庭动态小组件跑通',
  whyNow: '先验证无边界排版和双向状态回传。再检查手机宽度下不溢出。',
};
app.append(createDeskView({
  deskState: { leadCompass: lead, curatedCards: [], workshopItems: [] },
  companionPulse: {},
  onAskNijika: (ctx) => talk.ask(ctx),
}).root, omni.root);
if (location.hash === '#restore') {
  app.classList.add('is-chat-summoned');
  await omni.openThread(42);
}
</script>`;

const server = http.createServer((req, res) => {
  const u = new URL(req.url, 'http://localhost');
  if (u.pathname === '/') {
    res.setHeader('Content-Type', 'text/html');
    return res.end(html);
  }
  if (u.pathname.startsWith('/api/')) {
    res.setHeader('Content-Type', 'application/json');
    if (u.pathname === '/api/sanctuary/creations') return res.end(JSON.stringify(currentItems));
    if (u.pathname === '/api/chat/bubble') {
      const edited = structuredClone(items[0]);
      edited.version = 2;
      edited.widget_spec.title = '调整后的手头板';
      currentItems = [edited];
      res.setHeader('Content-Type', 'text/event-stream');
      return res.end('event: done\ndata: ' + JSON.stringify({message: kitReply}) + '\n\n');
    }
    if (u.pathname === '/api/chat/threads/42') {
      return res.end(JSON.stringify({thread: {id: 42}, messages: [kitReply]}));
    }
    const m = u.pathname.match(/^\/api\/sanctuary\/creations\/([^/]+)/);
    if (m) {
      if (u.pathname.includes('/kv/')) {
        const key = u.pathname.split('/').pop();
        if (req.method === 'GET') return res.end(JSON.stringify({ key, value: kv[key] ?? null }));
        let body = '';
        req.on('data', (d) => { body += d; });
        req.on('end', () => {
          const patch = JSON.parse(JSON.parse(body).value);
          // 第一笔慢回。后续操作仍须先显示，写入则要排队，尤其是对同一项连续勾选。
          const delay = ++writeRequests === 1 ? 400 : 0;
          setTimeout(() => {
            writes.push(patch);
            // This board writes one section per action. Keep the fixture's cold state.
            const state = JSON.parse(kv[key] || '{"sections":{}}');
            for (const [section, delta] of Object.entries(patch.sections)) {
              const previous = state.sections[section] ||= {};
              for (const [field, value] of Object.entries(delta)) {
                previous[field] = field === 'checked' ? {...previous[field], ...value} : value;
              }
            }
            kv[key] = JSON.stringify(state);
            res.end(JSON.stringify({ ok: true }));
          }, delay);
        });
        return;
      }
      if (u.pathname.endsWith('/kv')) return res.end(JSON.stringify({ data: kv }));
      return res.end(JSON.stringify(currentItems[0]));
    }
    return res.end('{}');
  }
  const file = path.join(root, 'hakoniwa', u.pathname);
  if (!fs.existsSync(file)) {
    res.statusCode = 404;
    return res.end();
  }
  res.setHeader('Content-Type', file.endsWith('.js') ? 'text/javascript' : file.endsWith('.css') ? 'text/css' : 'application/octet-stream');
  res.end(fs.readFileSync(file));
});

await new Promise((r) => server.listen(0, '127.0.0.1', r));
const browser = await launchChromium();
try {
  const page = await browser.newPage();
  const errors = [];
  page.on('pageerror', (e) => errors.push(String(e)));

  await page.setViewportSize({ width: 1440, height: 960 });
  await page.goto(`http://127.0.0.1:${server.address().port}`);
  await page.locator('.sp-kit-widget[data-widget-type="board"]').waitFor();
  await page.locator('.sp-kit-metric-val').first().waitFor();

  // 无边界验证：透明底、无边框、无毛玻璃
  const paint = await page.locator('.sp-kit-widget').evaluate((el) => {
    const s = getComputedStyle(el);
    return { bg: s.backgroundColor, border: s.borderTopWidth, blur: s.backdropFilter || '' };
  });
  assert.match(paint.bg, /^rgba?\(0,\s*0,\s*0,\s*0\)$|^transparent$/);
  assert.equal(paint.border, '0px');
  assert.equal(paint.blur, 'none');

  // 在操作前监听保存响应，等夹具实际记下六笔再核对顺序和请求内容。
  const kitWritePath = `/api/sanctuary/creations/${items[0].id}/kv/kit_state`;
  await Promise.all([
    page.waitForResponse(response =>
      response.request().method() === 'PUT'
      && new URL(response.url()).pathname === kitWritePath
      && response.ok() && writes.length >= 6, { timeout: 10000 }),
    (async () => {
      // 先勾再取消第一项，立即勾第二项，新增一项、选方案 A、点动作按钮。
      await page.locator('.sp-kit-row input[type="checkbox"]').first().evaluate(input => {
        input.click();
        document.querySelector('.sp-kit-row input[type="checkbox"]').click();
        document.querySelectorAll('.sp-kit-row input[type="checkbox"]')[1].click();
      });
      await page.locator('.sp-kit-add-input').fill('顺路买咖啡');
      await page.locator('.sp-kit-add-input').press('Enter');
      await page.locator('.sp-kit-opt').first().click();
      await page.locator('.sp-kit-sched-row').first().click();
      await page.locator('.sp-kit-action-bar button').first().click();
    })(),
  ]);

  await page.locator('.sp-omni-input').waitFor({ state: 'visible' });
  const asked = await page.locator('.sp-omni-input').inputValue();
  assert.match(asked, /看我主页小组件的最新状态，帮我排下一步/);
  assert.equal(asked, items[0].widget_spec.actions[0].prompt);
  assert.equal(writes.length, 6);
  assert.deepEqual(writes.slice(0, 3), [
    { sections: { c: { checked: { pack: true } } } },
    { sections: { c: { checked: { pack: false } } } },
    { sections: { c: { checked: { post: true } } } },
  ]);
  const added = writes[3].sections.c.added[0];
  assert.match(added.id, /^u_/);
  assert.deepEqual(writes[3], { sections: { c: { added: [{ id: added.id, label: '顺路买咖啡' }] } } });
  assert.deepEqual(writes.slice(4), [
    { sections: { cmp: { selected: 'a' } } },
    { sections: { sch: { done: { s1: true } } } },
  ]);

  await page.locator('.sp-kit-opt').last().click();
  const sent = page.waitForRequest(r => r.method() === 'POST' && new URL(r.url()).pathname === '/api/chat/bubble');
  await page.locator('.sp-omni-input').press('Enter');
  const body = (await sent).postDataJSON();
  assert.equal(body.kit_snapshot.id, items[0].id);
  assert.equal(body.kit_snapshot.version, 1);
  assert.equal(body.kit_snapshot.state.sections.cmp.selected, 'b');
  assert.equal(body.text, asked);

  if (shotDir) {
    fs.mkdirSync(shotDir, { recursive: true });
    await page.screenshot({ path: path.join(shotDir, 'desk-kit-dark-1440.png'), fullPage: true });
    await page.evaluate(() => document.querySelector('#app').setAttribute('data-light-stage', '1'));
    await page.waitForTimeout(180);
    await page.screenshot({ path: path.join(shotDir, 'desk-kit-light-1440.png'), fullPage: true });
    await page.evaluate(() => document.querySelector('#app').removeAttribute('data-light-stage'));
    await page.waitForTimeout(180);
  }

  // 390px 手机宽度零水平溢出与右缘不截断验证
  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForTimeout(150);
  const clipCheck = await page.evaluate(() => {
    const docOverflow = document.documentElement.scrollWidth > window.innerWidth + 1;
    const clipped = [];
    for (const node of document.querySelectorAll('.sp-kit-widget, .sp-kit-widget *')) {
      const r = node.getBoundingClientRect();
      if (r.width > 0 && r.right > window.innerWidth + 1) {
        clipped.push(`${node.className}:${Math.round(r.right)}>${window.innerWidth}`);
      }
    }
    return { docOverflow, clipped };
  });
  assert.equal(clipCheck.docOverflow, false, 'mobile 390px must not overflow horizontally');
  assert.deepEqual(clipCheck.clipped, [], `mobile 390px elements clipped: ${clipCheck.clipped.join(', ')}`);
  if (shotDir) {
    await page.screenshot({ path: path.join(shotDir, 'desk-kit-dark-390.png'), fullPage: true });
  }

  const inline = page.locator('hk-inline-kit');
  await inline.getByText('调整后的手头板').waitFor();
  assert.match(await inline.locator('[aria-checked=true]').textContent(), /森海/);
  await page.goto('about:blank');
  await page.goto(`http://127.0.0.1:${server.address().port}/#restore`);
  await inline.getByText('调整后的手头板').waitFor();
  assert.match(await inline.locator('[aria-checked=true]').textContent(), /森海/);
  await inline.getByText('顺路买咖啡').waitFor();
  currentItems = [{ ...items[0], widget_type: 'countdown', widget_spec: { title: '专注', seconds: 60 } }];
  await page.goto(`http://127.0.0.1:${server.address().port}/`);
  const countdown = page.locator('.sp-kit-widget[data-widget-type="countdown"]');
  await countdown.getByText('01:00').waitFor();
  assert.doesNotMatch(await countdown.textContent(), /null/);
  assert.deepEqual(errors, []);
  console.log('Mini-PageKit board rendered borderless, persisted bidirectional state, and passed 1440/390 checks');
} finally {
  await browser.close();
  server.close();
}
