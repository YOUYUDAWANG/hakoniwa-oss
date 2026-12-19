// 新空间顶栏「等你定」里等你验收的改动（2026-11-13 起；2026-11-15 原来的「待验收」弹窗并进「等你定」）。
// 核对两件事：
// 1. 有 stateShort 时（有冲突、没上成、等你点头），每一张都能用平常话看出为什么还停着（即使后端没带 why_waiting 也不漏掉）；
// 2. 没有 stateShort 时，不新造状态，保持原来的一行（谁改了几个文件、检查、复查），不多出空行或空白原因。
// 用法：node tests/space_awaiting_handoffs_behavior.mjs [可选截图路径]
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const SHOT = process.argv[2] || '';

const DESK_PAYLOAD = {
  version: 5,
  can_rollback: false,
  mode: 'flow',
  actor: 'nijika',
  reason_note: '',
  cleared: true,
  manifest: {
    lead_compass: null,
    curated_cards: [],
    workshop_strip: { active_count: 0, items: [] },
    shield_whisper: { text: '' },
  },
  awaiting_handoffs: [
    {
      id: 31,
      deliverable_id: 31,
      project: 'hakoniwa',
      task_title: '在哪个画面说话，就留在哪个画面',
      coder_hand: 'codex',
      files_count: 3,
      test_passed: 42,
      test_failed: 0,
      reviewed: true,
      review_verdict: 'pass',
      reviewer_hand: 'claude',
      state: 'conflict_blocked',
      state_short: '有冲突',
      state_words: '和最新的改动有冲突，等你拿主意',
      why_waiting: '和最新上线的内容撞上了，自动对齐后线上又有新改动撞上',
      awaiting: true,
    },
    {
      id: 32,
      deliverable_id: 32,
      project: 'hakoniwa',
      task_title: '听歌页右栏收起时不挡歌词',
      coder_hand: 'cursor-grok',
      files_count: 2,
      test_passed: 19,
      test_failed: 0,
      reviewed: true,
      review_verdict: 'pass',
      reviewer_hand: 'codex',
      state: 'failed',
      state_short: '没上成',
      state_words: '上线检查没通过，等你拿主意',
      why_waiting: '',
      awaiting: true,
    },
    {
      id: 33,
      deliverable_id: 33,
      project: 'hakoniwa',
      task_title: '封存通行密钥轮换入口',
      coder_hand: 'claude-cli',
      files_count: 4,
      test_passed: 68,
      test_failed: 0,
      reviewed: true,
      review_verdict: 'pass',
      reviewer_hand: 'agy',
      state: 'ready',
      state_short: '等你点头',
      state_words: '改好了，等你点头才上线',
      why_waiting: '碰到了要你点头的地方：涉及登录认证或密钥',
      awaiting: true,
    },
    {
      id: 34,
      deliverable_id: 34,
      project: 'hakoniwa',
      task_title: '顺手清掉多余的静态缓存头',
      coder_hand: 'codex',
      files_count: 1,
      test_passed: 12,
      test_failed: 0,
      reviewed: true,
      review_verdict: 'pass',
      reviewer_hand: 'claude',
      state: '',
      state_short: '',
      state_words: '',
      why_waiting: '',
      awaiting: true,
    },
  ],
};

const CURTAIN_PAYLOAD = {
  deliverable: {
    id: 31,
    project: '箱庭',
    title: '在哪个画面说话，就留在哪个画面',
    state: 'conflict_blocked',
    status_label: '和最新的改动有冲突，等你拿主意',
    status_short: '有冲突',
    coder_label: 'Codex',
    reviewer_label: 'Claude Code',
    review_verdict: 'pass',
    review_words: 'Claude Code 复查通过',
    test_passed: 42,
    test_failed: 0,
    files_count: 3,
    can_merge: true,
    can_revise: true,
    can_discard: true,
    has_diff: false,
    change_notes: { changed: ['说话浮层不再把当前页面拨回台面。'], notice: '' },
  },
  events: [{ id: 1, step: 'completed', status: 'done', created_at: '09:40' }],
  diff: '',
};

const HTML = `<!doctype html>
<meta charset="utf-8">
<title>待拍板弹窗检查</title>
<style>html,body{margin:0;background:#1c1916}</style>
<div id="host"></div>
<script type="module">
  import * as spaceShellMod from '/static/space/space-shell.js';
  import { normalizeDesk } from '/static/space/space-api.js';
  window.__hkTest = { ...spaceShellMod, normalizeDesk };
  const host = document.getElementById('host');
  try {
    await spaceShellMod.default(host);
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

const TYPES = {
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.webp': 'image/webp',
  '.png': 'image/png',
  '.woff2': 'font/woff2',
};

const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  if (url.pathname === '/handoff-harness.html') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(HTML);
    return;
  }
  if (url.pathname === '/api/space/desk') {
    res.writeHead(200, { 'content-type': 'application/json; charset=utf-8' });
    res.end(JSON.stringify(DESK_PAYLOAD));
    return;
  }
  if (url.pathname === '/api/observatory/snapshot') {
    res.writeHead(200, { 'content-type': 'application/json; charset=utf-8' });
    res.end(JSON.stringify({}));
    return;
  }
  if (url.pathname === '/api/space/stream') {
    res.writeHead(200, { 'content-type': 'text/event-stream; charset=utf-8', 'cache-control': 'no-cache' });
    res.write(': ok\n\n');
    return;
  }
  if (url.pathname === '/api/space/decide') {   // 别的几样都空着：只看等你验收的改动
    res.writeHead(200, { 'content-type': 'application/json; charset=utf-8' });
    res.end(JSON.stringify({ pending: [], cards: [], promises: [], drafts: [], mail_todo: [] }));
    return;
  }
  if (url.pathname === '/api/space/presence' || url.pathname === '/api/butler') {
    res.writeHead(200, { 'content-type': 'application/json; charset=utf-8' });
    res.end(JSON.stringify({ ok: true, chat_turns: [] }));
    return;
  }
  if (url.pathname.startsWith('/api/workshop/runs/') && url.pathname.endsWith('/curtain')) {
    res.writeHead(200, { 'content-type': 'application/json; charset=utf-8' });
    res.end(JSON.stringify(CURTAIN_PAYLOAD));
    return;
  }
  if (url.pathname.startsWith('/api/workshop/preview/') && url.pathname.endsWith('/status')) {
    res.writeHead(200, { 'content-type': 'application/json; charset=utf-8' });
    res.end(JSON.stringify({ ok: true, active: false, reachable: false }));
    return;
  }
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
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
  page.on('pageerror', (e) => errors.push(String(e).slice(0, 400)));
  await page.goto(`http://127.0.0.1:${port}/handoff-harness.html#/space`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError, null, { timeout: 20000 });
  const bootError = await page.evaluate(() => document.documentElement.dataset.spaceError || '');
  assert.equal(bootError, '', bootError);
  await page.waitForFunction(() => {
    const link = document.querySelector('link[data-hk-space-css]');
    return Boolean(link && link.sheet);
  }, null, { timeout: 10000 });

  // 1. 顶栏「等你定」显示 4 件，点开；开发改动摆开的最多 1 张，其余 3 张收在「还有 3 件不急的」里，展开后逐张核对
  const pill = page.locator('.sp-decide-pill');
  await pill.waitFor({ state: 'visible' });
  await page.waitForFunction(() => document.querySelector('.sp-decide-pill .sp-top-badge')?.textContent === '4', null, { timeout: 10000 });
  await pill.click();

  const dlg = page.locator('dialog.sp-dialog.sp-decide-dialog[open]');
  await dlg.waitFor({ state: 'visible' });
  assert.equal(await dlg.locator('.sp-dialog-title').textContent(), '等你定');
  assert.equal(await dlg.locator('.sp-decide-board > .say').count(), 1, '开发改动一次只摆开 1 张');
  await dlg.locator('.say-rest > summary').click();

  const rows = await page.evaluate(() => {
    const openDlg = document.querySelector('dialog.sp-decide-dialog[open]');
    return [...openDlg.querySelectorAll('.sp-decide-dev')].map((card) => {
      const children = [...card.children].map((c) => ({
        tag: c.tagName.toLowerCase(),
        cls: c.className || '',
        text: c.textContent,
        height: c.getBoundingClientRect().height,
      }));
      const whyNode = card.querySelector('.sp-decide-why');
      return {
        title: card.querySelector('.say-title')?.textContent || '',
        facts: card.querySelector('.say-note:not(.sp-decide-why)')?.textContent || '',
        children,
        whyText: whyNode ? whyNode.textContent : null,
        height: card.getBoundingClientRect().height,
      };
    });
  });

  assert.equal(rows.length, 4, JSON.stringify(rows));

  // 第 1 张：冲突（有 stateShort + whyWaiting）
  assert.equal(rows[0].title, '在哪个画面说话，就留在哪个画面');
  assert.equal(rows[0].facts, 'Codex 改了 3 个文件，42 项检查通过，Claude Code 复查通过');
  assert.ok(rows[0].whyText && rows[0].whyText.includes('有冲突') && rows[0].whyText.includes('撞上'), rows[0].whyText);

  // 第 2 张：没上成（有 stateShort，why_waiting 为空时仍能看出「没上成」及原因）
  assert.equal(rows[1].title, '听歌页右栏收起时不挡歌词');
  assert.equal(rows[1].facts, 'Cursor · Grok 4.7 改了 2 个文件，19 项检查通过，Codex 复查通过');
  assert.ok(rows[1].whyText && rows[1].whyText.includes('没上成') && rows[1].whyText.includes('上线检查没通过'), rows[1].whyText);

  // 第 3 张：敏感改动等他点头（有 stateShort + 敏感原因）
  assert.equal(rows[2].title, '封存通行密钥轮换入口');
  assert.equal(rows[2].facts, 'Claude Code 改了 4 个文件，68 项检查通过，Antigravity 复查通过');
  assert.ok(rows[2].whyText && rows[2].whyText.includes('等你点头') && rows[2].whyText.includes('登录认证或密钥'), rows[2].whyText);

  // 第 4 张：没有 stateShort 时保持原来的一行，没有 .sp-decide-why，也没有任何空子元素或多余空行
  assert.equal(rows[3].title, '顺手清掉多余的静态缓存头');
  assert.equal(rows[3].whyText, null, '没有 stateShort 时不应出现 .sp-decide-why');
  assert.equal(rows[3].facts, 'Codex 改了 1 个文件，12 项检查通过，Claude Code 复查通过');
  assert.ok(!rows[3].children.some((c) => /等你点头|有冲突|没上成/.test(c.text)), `没有 stateShort 时不应新造状态：${JSON.stringify(rows[3].children)}`);
  for (const r of rows) {
    for (const c of r.children) {
      assert.ok(c.text.trim().length > 0 && c.height > 0, `卡片里出现了空白元素：${JSON.stringify(r)}`);
    }
  }
  assert.ok(rows[3].height < rows[0].height, `无状态那张应比带原因的矮：${rows[3].height} vs ${rows[0].height}`);

  // 2. 纯逻辑边界核对：只给 stateShort 时不漏原因，旧 summary 没提冲突时也带出「有冲突」，没有 stateShort 时严格返回空串且不新造状态
  const unitCheck = await page.evaluate(() => {
    const { awaitingHandoffWhy, normalizeDesk } = window.__hkTest;
    assertFn: if (typeof awaitingHandoffWhy !== 'function') throw new Error('space-shell 未导出 awaitingHandoffWhy');
    const normMissing = normalizeDesk({
      awaiting_handoffs: [
        { id: 1, title: '未带状态的条目', coder_hand: 'codex', files_count: 2 },
        { id: 2, title: '显式空短状态的条目', state: 'ready', state_short: '', awaiting: true },
      ],
    });
    return {
      missingShorts: normMissing.awaitingHandoffs.map((x) => x.stateShort),
      onlyConflict: awaitingHandoffWhy({ stateShort: '有冲突' }),
      onlyFailed: awaitingHandoffWhy({ stateShort: '没上成' }),
      onlyReady: awaitingHandoffWhy({ stateShort: '等你点头' }),
      staleSummaryConflict: awaitingHandoffWhy({
        stateShort: '有冲突',
        whyWaiting: '已在独立副本完成改动并通过全部 117 项测试核对。',
      }),
      emptyWhenNoShort: awaitingHandoffWhy({ stateShort: '', stateWords: '改好了，等你点头才上线', whyWaiting: '某句说明' }),
      emptyWhenBlank: awaitingHandoffWhy({ stateShort: '   ' }),
    };
  });
  assert.deepEqual(unitCheck.missingShorts, ['', ''], '没有 state_short 时不应凭空编出「等你点头」');
  assert.equal(unitCheck.onlyConflict, '有冲突');
  assert.equal(unitCheck.onlyFailed, '没上成');
  assert.equal(unitCheck.onlyReady, '等你点头');
  assert.ok(unitCheck.staleSummaryConflict.startsWith('有冲突 · '), unitCheck.staleSummaryConflict);
  assert.equal(unitCheck.emptyWhenNoShort, '');
  assert.equal(unitCheck.emptyWhenBlank, '');

  if (SHOT) {
    fs.mkdirSync(path.dirname(SHOT), { recursive: true });
    await dlg.screenshot({ path: SHOT });
  }

  // 3. 点第一张的「去看看再定」能关掉「等你定」、进到这份改动的验收抽屉
  await page.locator('dialog.sp-decide-dialog[open] .sp-decide-dev').first().getByRole('button', { name: '去看看再定' }).click();
  await page.waitForFunction(() => {
    const openDlg = document.querySelector('dialog.sp-dialog[open]');
    return Boolean(openDlg && openDlg.querySelector('.sp-ws-wrap'));
  }, null, { timeout: 10000 });

  // 4. 看了没定就关（Esc、×）：退回「等你定」那一层，不是全关回台面（体验账本 U15）
  const backToDecide = () => page.waitForFunction(() => {
    const d = document.querySelector('dialog.sp-decide-dialog[open]');
    return Boolean(d && !document.querySelector('dialog.sp-workshop-dialog[open]'));
  }, null, { timeout: 5000 });
  const openHandoff = async () => {
    await page.locator('dialog.sp-decide-dialog[open] .sp-decide-dev').first().getByRole('button', { name: '去看看再定' }).click();
    await page.waitForSelector('dialog.sp-workshop-dialog[open] .sp-ws-wrap', { timeout: 10000 });
  };
  await page.keyboard.press('Escape');
  await backToDecide();
  await openHandoff();
  await page.locator('dialog.sp-workshop-dialog[open] .sp-dialog-head button[aria-label="关闭弹层"]').first().click();
  await backToDecide();
  // 关它是因为要开别的浮层（搜索）：别把「等你定」又顶回来盖住搜索
  await openHandoff();
  await page.evaluate(() => {
    const b = [...document.querySelectorAll('.sp-topbar button')].find((x) => /搜索/.test(x.getAttribute('data-tip') || x.getAttribute('title') || ''));
    b?.click();
  });
  await page.waitForTimeout(400);
  const afterSearch = await page.evaluate(() => ({
    decide: Boolean(document.querySelector('dialog.sp-decide-dialog[open]')),
    drawer: Boolean(document.querySelector('dialog.sp-workshop-dialog[open]')),
    other: [...document.querySelectorAll('dialog[open]')].map((d) => d.className),
  }));
  assert.equal(afterSearch.decide, false, `开搜索时「等你定」又冒出来了：${JSON.stringify(afterSearch)}`);
  assert.equal(afterSearch.drawer, false, JSON.stringify(afterSearch));

  // 5. 手机宽度（390）：验收抽屉最下面「想让它改哪里」一整行，「不要这份 / 采纳上线」换到下一行，互不叠（体验账本 U41）
  const phone = await browser.newPage({ viewport: { width: 390, height: 844 }, reducedMotion: 'reduce' });
  phone.on('pageerror', (e) => errors.push(String(e).slice(0, 400)));
  await phone.goto(`http://127.0.0.1:${port}/handoff-harness.html#/space`, { waitUntil: 'domcontentloaded' });
  await phone.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError, null, { timeout: 20000 });
  await phone.waitForFunction(() => document.querySelector('.sp-decide-pill .sp-top-badge')?.textContent === '4', null, { timeout: 10000 });
  await phone.locator('.sp-decide-pill').click();
  await phone.locator('dialog.sp-decide-dialog[open] .sp-decide-dev').first().getByRole('button', { name: '去看看再定' }).click();
  await phone.waitForSelector('dialog.sp-workshop-dialog[open] .sp-ws-footer', { timeout: 10000 });
  const foot = await phone.evaluate(() => {
    const f = document.querySelector('dialog.sp-workshop-dialog[open] .sp-ws-footer');
    const box = (n) => { const r = n.getBoundingClientRect(); return { l: r.left, r: r.right, t: r.top, b: r.bottom, w: r.width, h: r.height }; };
    const input = box(f.querySelector('.sp-ws-revise-input'));
    const btns = [...f.querySelectorAll('button')].filter((b) => b.getClientRects().length).map((b) => ({ ...box(b), name: b.textContent.trim(), nowrap: getComputedStyle(b).whiteSpace === 'nowrap' }));
    const hit = (a, c) => Math.min(a.r, c.r) - Math.max(a.l, c.l) > 1 && Math.min(a.b, c.b) - Math.max(a.t, c.t) > 1;
    const clash = [];
    for (let i = 0; i < btns.length; i++) {
      if (hit(input, btns[i])) clash.push(`输入框×${btns[i].name}`);
      for (let j = i + 1; j < btns.length; j++) if (hit(btns[i], btns[j])) clash.push(`${btns[i].name}×${btns[j].name}`);
    }
    // 夹具里的字体比真机窄，「让它重改」在这里不会换行；真机上会，所以直接要求它不许换行
    return { inputW: Math.round(input.w), tallBtn: btns.filter((b) => b.h > 56 || (b.name.includes('改') && !b.nowrap)).map((b) => b.name), clash };
  });
  assert.ok(foot.inputW >= 180, `手机上「想让它改哪里」只有 ${foot.inputW}px 宽`);
  assert.deepEqual(foot.clash, [], `手机上验收抽屉底部叠在一起：${foot.clash.join('、')}`);
  assert.deepEqual(foot.tallBtn, [], `手机上按钮被挤成竖排：${foot.tallBtn.join('、')}`);
  await phone.close();

  assert.deepEqual(errors, []);
  console.log('awaiting handoffs in decide sheet ok');
} finally {
  await browser.close();
  await new Promise((resolve) => server.close(resolve));
}
