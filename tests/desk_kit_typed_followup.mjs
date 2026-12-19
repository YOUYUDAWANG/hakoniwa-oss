import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import http from 'node:http';
import { launchChromium } from './_playwright_helper.mjs';

const root = process.cwd();
const creation = {
  id: 7,
  slug: 'earphone-compare',
  title: '耳机对比',
  kind: 'mini_tool',
  placement: 'desk',
  widget_type: 'compare',
  widget_spec: {
    title: '耳机对比',
    options: [
      { id: 'xm6', title: '索尼 XM6', price: '¥49,800' },
      { id: 'm4', title: '森海 M4', price: '¥36,500' },
    ],
    // Notice: no preset actions array (or user types directly into chat input)
  },
  code_html: '<!-- desk-kit:compare -->',
  version: 1,
};

const second = {...creation, id: 10, slug: 'library-second', title: '另一个比较', placement:'library', version:2};
let kvState = null;
let threadMessages = [
  { id: 10, role: 'user', status: 'done', parts: [{ type: 'text', text: '帮我对比两款耳机' }] },
  { id: 11, role: 'assistant', parent_id: 10, status: 'done', parts: [{ type: 'text', text: '给你列好了：' }, { type: 'page', slug: creation.slug }, {type:'page',slug:second.slug}] },
];
const capturedSendBodies = [];

const html = `<!doctype html><meta charset="utf-8">
<link rel="stylesheet" href="/static/space/space.css">
<link rel="stylesheet" href="/static/space/space-clear.css">
<link rel="stylesheet" href="/static/space/space-talk.css">
<div class="hk-space-root is-chat-summoned" id="app"></div>
<div id="talk-embed-host"></div>
<script type="module">
import { createOmniConverse } from '/static/space/omni-converse.js';
import { createSanctuaryView } from '/static/space/sanctuary-view.js';
const omni = createOmniConverse({
  getSceneContext: () => ({ area: '台面', title: '台面', scope: { area: 'desk', object: '' } }),
});
document.querySelector('#app').append(omni.root);
await omni.openThread(42);
window.__omni = omni;
window.__mountTalkEmbed = (slug) => {
  const v = createSanctuaryView({ initialSlug: slug, embedded: true, companionPulse: {} });
  document.querySelector('#talk-embed-host').replaceChildren(v.root);
};
</script>`;

const server = http.createServer((req, res) => {
  const u = new URL(req.url, 'http://localhost');
  if (u.pathname === '/shell') {
    res.setHeader('Content-Type','text/html; charset=utf-8');
    return res.end('<div id="host" style="height:100vh"></div><script type="module">import space from "/static/space/space-shell.js"; await space(document.querySelector("#host"));</script>');
  }
  if (u.pathname === '/') {
    res.setHeader('Content-Type', 'text/html');
    return res.end(html);
  }
  if (u.pathname.startsWith('/api/')) {
    if (u.pathname === '/api/sanctuary/creations') {
      res.setHeader('Content-Type', 'application/json');
      return res.end(JSON.stringify([creation]));
    }
    if (u.pathname === '/api/chat/threads') {res.setHeader('Content-Type','application/json');return res.end(JSON.stringify({threads:[{id:42,title:'虹夏',pin:'main'}]}));}
    if (u.pathname === '/api/chat/threads/42') {
      res.setHeader('Content-Type', 'application/json');
      return res.end(JSON.stringify({ thread: { id: 42, title: '虹夏' }, messages: threadMessages }));
    }
    if (u.pathname === '/api/chat/threads/42/messages' || u.pathname === '/api/chat/bubble') {
      let raw = '';
      req.on('data', (d) => { raw += d; });
      req.on('end', () => {
        const parsed = JSON.parse(raw || '{}');
        capturedSendBodies.push(parsed);
        const uMsg = { id: threadMessages.at(-1).id + 1, parent_id: threadMessages.at(-1).id, role: 'user', status: 'done', parts: [{ type: 'text', text: parsed.text || '' }] };
        const aMsg = { id: uMsg.id+1, parent_id: uMsg.id, role: 'assistant', status: 'done', parts: [{ type: 'text', text: '收到，按你的选择继续算预算。' }] };
        threadMessages = [...threadMessages, uMsg, aMsg];
        res.setHeader('Content-Type', 'text/event-stream');
        res.end(
          'event: start\ndata: ' + JSON.stringify({ thread: { id: 42 }, user: uMsg, assistant: { ...aMsg, status: 'streaming', parts: [] } }) + '\n\n' +
          'event: done\ndata: ' + JSON.stringify({ message: aMsg }) + '\n\n'
        );
      });
      return;
    }
    if (u.pathname === `/api/sanctuary/creations/${creation.slug}/kv/kit_state` || u.pathname === `/api/sanctuary/creations/${creation.id}/kv/kit_state`) {
      res.setHeader('Content-Type', 'application/json');
      if (req.method === 'GET') return res.end(JSON.stringify({ key: 'kit_state', value: kvState }));
      let raw = '';
      req.on('data', (d) => { raw += d; });
      req.on('end', () => {
        kvState = JSON.parse(raw).value;
        res.end(JSON.stringify({ ok: true }));
      });
      return;
    }
    if (u.pathname.endsWith('/kv/kit_state')) {res.setHeader('Content-Type','application/json');return res.end(JSON.stringify({value:null}));}
    if (u.pathname.startsWith('/api/sanctuary/creations/')) {
      res.setHeader('Content-Type', 'application/json');
      return res.end(JSON.stringify(u.pathname.endsWith(second.slug) ? second : creation));
    }
    res.setHeader('Content-Type', 'application/json');
    return res.end('{}');
  }
  const file = path.join(root, 'hakoniwa', u.pathname);
  if (!fs.existsSync(file)) { res.statusCode = 404; return res.end(); }
  res.setHeader('Content-Type', file.endsWith('.js') ? 'text/javascript' : file.endsWith('.css') ? 'text/css' : 'application/octet-stream');
  res.end(fs.readFileSync(file));
});

await new Promise((r) => server.listen(0, '127.0.0.1', r));
const browser = await launchChromium();
try {
  const page = await browser.newPage();
  await page.goto(`http://127.0.0.1:${server.address().port}`);
  await page.locator('hk-inline-kit .sp-kit-opt').nth(1).waitFor({ timeout: 8000 });

  // 1. User selects option 2 ("森海 M4") on the inline kit in chat
  const kvSaved = page.waitForResponse((r) => r.request().method() === 'PUT' && r.url().includes('/kv/kit_state'));
  await page.locator('hk-inline-kit .sp-kit-opt').nth(1).click();
  await kvSaved;

  // 2. User types directly into the chat input box and presses Enter
  const input = page.locator('textarea, input.sp-omni-input').first();
  await input.fill('我选好了，帮我算下预算');
  await input.press('Enter');
  await page.waitForTimeout(400);

  const inlineCountAfterFollowup = await page.locator('hk-inline-kit').count();

  assert.equal(inlineCountAfterFollowup, 2);
  assert.equal(capturedSendBodies[0].kit_snapshot.state.selected, 'm4');
  assert.equal(capturedSendBodies[0].scope.object, 'kit:earphone-compare');
  await page.locator('hk-inline-kit[data-slug="library-second"] .sp-kit-opt').first().click();
  const sent = page.waitForRequest(r => r.method() === 'POST' && (r.url().includes('/messages') || r.url().includes('/bubble')));
  await input.fill('这个选项呢？');
  await input.press('Enter');
  const body = (await sent).postDataJSON();
  assert.equal(body.scope.object, 'kit:library-second');
  assert.deepEqual([body.kit_snapshot.id,body.kit_snapshot.version,body.kit_snapshot.state.selected],[10,2,'xm6']);
  // 3. Mount #/space/talk embedCreation / sanctuary-view modal for the same desk_kit
  await page.evaluate((slug) => window.__mountTalkEmbed(slug), creation.slug);

  await page.waitForTimeout(300);
  await page.locator('#talk-embed-host .sp-kit-widget').waitFor();
  assert.equal(await page.locator('#talk-embed-host iframe').count(), 0);
  await page.goto(`http://127.0.0.1:${server.address().port}/shell#/space/talk?thread=42`);
  const open = page.locator('button.ask-link[title="library-second"]');
  await open.click({timeout:12000});
  const modal = page.locator('dialog.hk-artifact-dialog');
  await modal.locator('.sp-kit-opt').nth(1).click();
  await page.keyboard.press('Escape');
  await modal.waitFor({state:'hidden',timeout:4000});
  await page.locator('.ask-input').fill('大窗里选的那款怎么样？');
  const follow = page.waitForRequest(r=>r.method()==='POST' && r.url().includes('/threads/42/messages'));
  await page.locator('.ask-send').click();
  const afterModal = (await follow).postDataJSON();
  assert.equal(afterModal.scope.object,'kit:library-second');
  assert.deepEqual([afterModal.kit_snapshot.id,afterModal.kit_snapshot.version,afterModal.kit_snapshot.state.selected],[10,2,'m4']);
  await open.click();
  await modal.locator('.sp-kit-opt').first().click();
  if (process.env.KIT_MODAL_SCREENSHOT) await modal.screenshot({path:process.env.KIT_MODAL_SCREENSHOT});
  await modal.getByRole('button',{name:'改进这件'}).click();
  const bubble = page.locator('.ask-input');
  assert.match(await bubble.inputValue(), /已有作品/);
  await bubble.fill('把我选的那款移到第一位');
  const tweak = page.waitForRequest(r=>r.method()==='POST' && (r.url().includes('/messages') || r.url().includes('/bubble')));
  await page.locator('.ask-send').click();
  const tweakBody=(await tweak).postDataJSON();
  assert.equal(tweakBody.scope.object,'kit:library-second');
  assert.equal(tweakBody.kit_snapshot.state.selected,'xm6');
  console.log('Chromium: shell dialog closed; natural full-page follow-up kept object 10, version 2, selection m4');
  console.log('Chromium: native embed, typed send snapshot and object retained after plain reply');
} finally {
  await browser.close();
  server.close();
}
