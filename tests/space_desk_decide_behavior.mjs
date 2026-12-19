// 新空间台面主卡片：关联了还在等你定的提案时就地给选项（2026-11-15）。
// 设计约定：「感觉这个提示非常不舒服 就是设计的很烂的感觉 她这个也能为我先做什么呢 点击拍板是去是留竟然是对话 我觉得这种就完全没有智能」。
// 用假的后端把新空间整页跑起来，核对：
// 1. 主卡片上直接是两个写明结果的选项，没有「拍板留还是停 ↗」那种点了进对话的按钮；进对话的按钮写明「到对话里聊这件事」；
// 2. 「虹夏先做了的」展开是她查过的事和两种选法的后果；
// 3. 点选项走原来的回答接口，卡上收成一行「已回答」，顶栏「等你定」跟着少一件；过一会儿这张台面卡记成做完了收走。
// 用法：node tests/space_desk_decide_behavior.mjs [可选截图目录]
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const SHOT_DIR = process.argv[2] || '';

// 和 2026-11-15 线上那张卡同样的内容（她摆的主卡 + 关联的叩问 #264）
const LEAD = {
  id: 'lead-compass', kicker: '明天到期先定这件', title: 'ChatGPT 团队订阅明天到期，看你要不要留',
  why_now: '团队空间明天周一到期。你刚精简了重复的谷歌订阅，这份如果不续，写代码还有另一个个人账号能顶上。只是网页版 ChatGPT 连你记忆的那一项靠团队版，停了会跟着断。',
  half_step: '查过现有账号余量了，另一份个人号本周额度还剩一半多，日常派活写代码不会断档。',
  next_label: '拍板留还是停', dossier_slug: '', action_payload: { item_id: 264, kind: 'butler_item' }, evidence_refs: [],
};
const ITEM = {
  id: 264, key: 'sub:chatgpt-team-20261116', kind: '叩问', status: 'open', title: '明天到期的 ChatGPT 团队订阅还续吗', due: null, can_undo: false,
  did: '查过了：另一个个人账号这周还能用一半多，写代码不会断；只有网页版 ChatGPT 连你记忆这一项靠团队版。改连个人账号的步骤我已经写好草稿。',
  evidence: [
    { label: '不续会怎样', text: '省下这笔团队月费；写代码用你另一个个人账号（这周还能用一半多）。网页版 ChatGPT 会连不上你的记忆，我按草稿改连个人账号。' },
    { label: '续下去会怎样', text: '网页版记忆照常能用，两个账号写代码都够用；要你在明天到期前去 ChatGPT 账单页亲手点续订。' },
  ],
  // 2026-11-15 起每个回答带 then（选了以后她做什么）；要他自己去续费的带 url
  options: [
    { label: '不续了', does: 'answer', recommended: false, then: '到期就让它停；网页版 ChatGPT 改连你的个人账号，明早我再确认一遍能用' },
    { label: '继续留着', does: 'answer', recommended: false, then: '你要在 ChatGPT 的账单页点「续订」', url: 'https://example.com/admin/billing' },
  ],
  action: { type: 'inquire', options: ['不续了', '继续留着'], context: '团队空间明天到期，看是要留还是要停。' },
  created_at: new Date().toISOString(),
};
const OPEN_LEAD = {
  id: 'lead-open-ask', kicker: '等你拿主意', title: '演示站的咨询表单，要不要真的发信',
  why_now: '现在点了提交只在页面上说已收到，内容不会到任何人那里。',
  half_step: '我刚打开过演示站，页脚和表单都写着 info@example.com。',
  next_label: '去定夺', dossier_slug: '', action_payload: { item_id: 432, kind: 'butler_item' }, evidence_refs: [],
};
const OPEN_ITEM = {
  id: 432, key: 'buyna:demo-form-mail', kind: '叩问', status: 'open', title: '演示站的咨询表单，要不要真的发信', due: null, can_undo: false,
  did: '我刚打开过演示站。点了提交只在页面上显示已收到，信不会发到任何地方。',
  evidence: [], options: [], action: { type: 'inquire', options: [] },
  created_at: new Date().toISOString(),
};
const state = { pending: [ITEM], lead: LEAD };
const posts = [];
const desk = () => ({
  version: 21, can_rollback: true, mode: 'morning', actor: 'nijika', curated_by: 'nijika', reason_note: '周日早安呀！', cleared: !state.lead,
  manifest: { lead_compass: state.lead, curated_cards: [], workshop_strip: { active_count: 0, items: [] }, shield_whisper: { text: '' } },
  awaiting_handoffs: [],
});

const HTML = `<!doctype html>
<meta charset="utf-8">
<title>台面主卡片检查</title>
<link rel="stylesheet" href="/static/ui/tokens.css">
<link rel="stylesheet" href="/static/ui/components.css">
<style>html,body{margin:0;background:#1c1916}</style>
<div id="host"></div>
<script type="module">
  import spaceView from '/static/space/space-shell.js';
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
const json = (res, code, body) => { res.writeHead(code, { 'content-type': 'application/json; charset=utf-8' }); res.end(JSON.stringify(body)); };

const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  if (url.pathname === '/desk-decide.html') { res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' }); res.end(HTML); return; }
  if (req.method === 'POST') {
    let raw = '';
    req.on('data', (c) => { raw += c; });
    req.on('end', () => {
      const body = raw ? JSON.parse(raw) : {};
      posts.push({ path: url.pathname, body });
      if (url.pathname === '/api/butler/items/264/reply') {
        state.pending = [];
        return json(res, 200, { item: { ...ITEM, status: 'accepted', result: body.answer }, run: 555, thread: 87 });
      }
      if (url.pathname === '/api/butler/items/432/reply') {
        state.pending = [];
        return json(res, 200, { item: { ...OPEN_ITEM, status: 'accepted', result: body.answer }, run: null });
      }
      if (url.pathname === '/__test/switch-open-ask') {
        state.lead = OPEN_LEAD;
        state.pending = [OPEN_ITEM];
        return json(res, 200, { ok: true });
      }
      if (url.pathname === '/api/space/desk/mark') {
        if ((body.card_id === 'lead-compass' || body.card_id === 'lead-open-ask') && body.verdict === 'done') state.lead = null;
        return json(res, 200, desk());
      }
      return json(res, 200, { ok: true });
    });
    return;
  }
  if (url.pathname === '/api/space/decide') return json(res, 200, { pending: state.pending, cards: [], promises: [], drafts: [], mail_todo: [] });
  if (url.pathname === '/api/butler/runs/555/events') {   // 回答以后她接着办的那一轮：先在办，一会儿办完
    res.writeHead(200, { 'content-type': 'text/event-stream; charset=utf-8', 'cache-control': 'no-cache' });
    res.write(`event: run\ndata: ${JSON.stringify({ id: 555, status: 'running', answer: '' })}\n\n`);
    setTimeout(() => {
      res.write(`event: run\ndata: ${JSON.stringify({ id: 555, status: 'done', answer: '好，团队版到期就让它停。网页版 ChatGPT 已经改连你的个人账号，明早我再确认一遍。\n\n另外两个小的我也顺手收了。' })}\n\n`);
    }, 1500);
    return;
  }
  if (url.pathname === '/api/space/desk') return json(res, 200, desk());
  if (url.pathname === '/api/observatory/snapshot') return json(res, 200, {});
  if (url.pathname === '/api/space/stream') { res.writeHead(200, { 'content-type': 'text/event-stream; charset=utf-8' }); res.write(': ok\n\n'); return; }
  if (url.pathname === '/api/space/presence' || url.pathname === '/api/butler') return json(res, 200, { ok: true, chat_turns: [] });
  if (url.pathname.startsWith('/api/')) return json(res, 200, {});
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

try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
  page.on('pageerror', (e) => errors.push(String(e).slice(0, 400)));
  await page.goto(`http://127.0.0.1:${port}/desk-decide.html#/space`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError, null, { timeout: 20000 });
  assert.equal(await page.evaluate(() => document.documentElement.dataset.spaceError || ''), '');

  // 1. 主卡片：就地两个选项；没有点了进对话的「拍板留还是停」
  const lead = page.locator('.sp-compass-card.is-deciding');
  await lead.waitFor({ timeout: 10000 });
  await page.waitForFunction(() => document.querySelector('.sp-decide-pill .sp-top-badge')?.textContent === '1', null, { timeout: 10000 });
  await lead.locator('.say-opts .btn').first().waitFor({ timeout: 10000 });
  const look = await lead.evaluate((card) => ({
    title: card.querySelector('.sp-compass-title')?.textContent,
    options: [...card.querySelectorAll('.say-opts .btn')].map((b) => b.textContent),
    stacked: Boolean(card.querySelector('.say-opts.is-stacked')),
    thens: [...card.querySelectorAll('.say-then')].map((p) => p.textContent),
    go: [...card.querySelectorAll('.say-opts a.say-go')].map((a) => [a.textContent, a.getAttribute('href'), a.getAttribute('target')]),
    buttons: [...card.querySelectorAll('button')].map((b) => b.textContent.trim()).filter(Boolean),
    chat: card.querySelector('.sp-chat-about')?.textContent,
    eyebrow: Boolean(card.querySelector('.say-eyebrow, .say-title')),
    foldOpen: card.querySelector('details.say-fold')?.open,
  }));
  assert.equal(look.title, 'ChatGPT 团队订阅明天到期，看你要不要留');
  assert.deepEqual(look.options, ['不续了', '继续留着']);
  assert.equal(look.stacked, true, '写了「选了之后」的选项一个一行，下面一行小字');
  assert.deepEqual(look.thens, ['到期就让它停；网页版 ChatGPT 改连你的个人账号，明早我再确认一遍能用', '你要在 ChatGPT 的账单页点「续订」打开 example.com ↗']);
  assert.deepEqual(look.go, [['打开 example.com ↗', 'https://example.com/admin/billing', '_blank']], '要他自己去续费的给直达链接');
  assert.ok(!look.buttons.some((t) => t.includes('拍板留还是停')), `二选一的事不再做成「去聊天」：${JSON.stringify(look.buttons)}`);
  assert.equal(look.chat, '到对话里聊这件事');
  assert.equal(look.eyebrow, false, '台面卡自己有标题，嵌进来的定事卡不再画来源行和标题');
  assert.equal(look.foldOpen, false, '「已提前准备」默认收着');
  await page.waitForFunction(() => !document.querySelector('.hk-space-root')?.classList.contains('is-entering'), null, { timeout: 5000 });
  await page.waitForTimeout(400);
  await shot(page, '5-改后-选项带选了之后和链接.png');

  // 2. 「已提前准备」展开：查过的事、两种选法的后果
  await lead.locator('details.say-fold > summary', { hasText: '已提前准备' }).click();
  const fold = await lead.locator('details.say-fold .say-evidence').innerText();
  assert.match(fold, /查过了：另一个个人账号这周还能用一半多/);
  assert.match(fold, /不续会怎样[\s\S]*改连个人账号/);
  assert.match(fold, /续下去会怎样[\s\S]*亲手点续订/);
  assert.ok(!fold.includes('你回了以后'), `每个回答写了「选了之后」时，不再要那一句笼统的（常被写成背景）：${fold}`);
  await shot(page, '6-改后-先做了的展开.png');

  // 3. 「到对话里聊这件事」：叫出说话栏，不动这张卡
  await lead.getByRole('button', { name: '到对话里聊这件事' }).click();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.classList.contains('is-chat-summoned'), null, { timeout: 5000 });
  assert.ok(!posts.some((p) => p.path.includes('/api/butler/items/264')), '进对话不该替他回答');
  await page.keyboard.press('Escape');
  const stillOpen = await page.evaluate(() => document.querySelector('.hk-space-root')?.classList.contains('is-chat-summoned'));
  if (stillOpen) await page.locator('.sp-chat-toggle').first().click().catch(() => {});
  await page.waitForFunction(() => !document.querySelector('.hk-space-root')?.classList.contains('is-chat-summoned'), null, { timeout: 5000 });

  // 4. 点选项：走原来的回答接口；卡上收成一行「已回答」；顶栏「等你定」少一件
  await lead.getByRole('button', { name: '不续了' }).click();
  await page.locator('.sp-compass-card .say-done', { hasText: '已回答：不续了' }).waitFor({ timeout: 5000 });
  assert.deepEqual(posts.find((p) => p.path === '/api/butler/items/264/reply')?.body, { answer: '不续了' });
  const doneText = await page.locator('.sp-compass-card .say-done').innerText();
  assert.match(doneText, /接下来：到期就让它停/);
  assert.match(doneText, /她在办……|小夏回复/);
  assert.ok(!doneText.includes('结果在聊天里'), '结果写回卡上，不再叫他去聊天里找');
  await page.waitForFunction(() => !document.querySelector('.sp-decide-pill .sp-top-badge')?.textContent, null, { timeout: 10000 });
  assert.ok(await page.locator('.sp-compass-card .say-done').isVisible(), '定完那一行要看得见');
  await page.waitForFunction(() => !document.querySelector('.sp-compass-card .sp-chat-about'), null, { timeout: 5000 });   // 那一行自带「去聊天看」
  // 4b. 她办完：结果写回这一行（第一段话），聊天只作补充
  await page.locator('.sp-compass-card .say-follow.is-done', { hasText: '小夏回复：好，团队版到期就让它停。网页版 ChatGPT 已经改连你的个人账号，明早我再确认一遍。' }).waitFor({ timeout: 8000 });
  assert.equal(await page.locator('.sp-compass-card .say-done .say-link', { hasText: '去聊天看全文' }).count(), 1);
  await shot(page, '7-改后-点完之后结果写回卡上.png');

  // 5. 结果在卡上：不自动收走，他看过以后自己点「做完了」
  await page.waitForTimeout(11000);
  assert.ok(await page.locator('.sp-compass-card').isVisible(), '她办完的结果写在卡上，不能自己消失');
  assert.ok(!posts.some((p) => p.path === '/api/space/desk/mark'), '没点「做完了」不记');
  await page.locator('.sp-compass-card').getByRole('button', { name: '做完了' }).click();
  await page.waitForFunction(() => !document.querySelector('.sp-compass-card'), null, { timeout: 8000 });
  assert.deepEqual(posts.find((p) => p.path === '/api/space/desk/mark')?.body, { card_id: 'lead-compass', verdict: 'done', expected_version: 21, expected_updated_at: null });

  // 6. 无选项叩问（#432）挂在台面主卡上：同样就地露出输入框，回车即走 /reply 结案并清顶栏角标
  await page.evaluate(() => fetch('/__test/switch-open-ask', { method: 'POST' }));
  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady === '1', null, { timeout: 20000 });
  const openLead = page.locator('.sp-compass-card.is-deciding');
  await openLead.waitFor({ timeout: 10000 });
  const openInput = openLead.locator('.say-reply input.ui-input');
  await openInput.waitFor({ state: 'visible', timeout: 10000 });
  await shot(page, '8-无选项叩问台面就地回.png');
  await openInput.fill('不要发信');
  await openInput.press('Enter');
  await page.locator('.sp-compass-card .say-done', { hasText: '已回答：不要发信' }).waitFor({ timeout: 5000 });
  assert.deepEqual(posts.find((p) => p.path === '/api/butler/items/432/reply')?.body, { answer: '不要发信' });
  await page.waitForFunction(() => !document.querySelector('.sp-decide-pill .sp-top-badge')?.textContent, null, { timeout: 10000 });

  assert.deepEqual(errors, []);
  console.log('desk decide ok');
} finally {
  await browser.close();
  await new Promise((resolve) => server.close(resolve));
}
