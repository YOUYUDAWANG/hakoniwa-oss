// 新空间专门邮箱姿态（箱庭邮局 v3 全量重做回归验证）：
// 三栏桌面工作室、自动平台聚合簇（煤炉/佩佩）、读过即筛门卫条、智能自适应高度暗/亮 HTML + 白纸原色切换、
// 超长会话中间折叠、可折叠 44px 快回胶囊、多选批量悬浮条、护盾抽屉、账号内联改名、快捷键与 390px 手机适配。
// 用法：node tests/space_mail_behavior.mjs
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const SHOTS = process.env.SPACE_MAIL_SHOTS || '/tmp/hakoniwa-mail-shots';

const HTML = `<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>箱庭邮局 v3 验证</title>
<link rel="stylesheet" href="/static/ui/tokens.css">
<link rel="stylesheet" href="/static/ui/components.css">
<link rel="stylesheet" href="/static/app.css">
<style>html,body{margin:0;background:#1c1916}</style>
<div id="toast-host" popover="manual"></div>
<div id="host"></div>
<script type="module">
  import spaceView from '/static/space/space-shell.js';
  const host = document.getElementById('host');
  try {
    await spaceView(host);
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
  if (url.pathname === '/mail-harness.html') {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(HTML);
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
fs.mkdirSync(SHOTS, { recursive: true });
const browser = await launchChromium();
const errors = [];
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
  page.on('pageerror', (e) => errors.push(String(e).slice(0, 500)));

  await page.goto(`http://127.0.0.1:${port}/mail-harness.html?fixture=1#/space/mail`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError, null, { timeout: 20000 });
  assert.equal(await page.evaluate(() => document.documentElement.dataset.spaceError || ''), '');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'mail');
  await page.waitForSelector('.sp-mail-posture .sp-mail-row', { timeout: 10000 });

  // 1) 三栏桌面结构：左轨（唯一琥珀写信 CTA + 视图 + 智能分流 + 多账号直出 + 护盾）+ 中栏会话流 + 右栏阅读台
  assert.equal(await page.locator('.sp-mail-rail').count(), 1);
  assert.equal(await page.locator('.sp-mail-posture .sp-mail-btn.is-primary').count(), 1);
  assert.equal(await page.locator('.sp-mail-rail [data-tab="todo"].is-on').count(), 1);
  assert.ok(await page.locator('.sp-mail-acct-row').count() >= 3, '左轨应直接列出全部已连邮箱');
  assert.match(await page.locator('.sp-mail-cache-hint').first().textContent(), /上次收信 3 分钟前/);

  // 煤炉与佩佩默认自动进「自动聚合」，绝不污染「值得看」
  const focusListText = await page.locator('.sp-mail-list-scroll').textContent();
  assert.match(focusListText, /及川研|ゼミ/);
  assert.match(focusListText, /等你点发送/);
  assert.doesNotMatch(focusListText, /メルカリ|PayPay|Apple/);
  // 时间分组标题存在
  assert.ok(await page.locator('.sp-mail-time-group').count() >= 2);

  // 2) 切「自动聚合」：煤炉 / 佩佩 / Apple 自动折叠成平台簇；点开煤炉簇 -> 打开智能 HTML -> 读过即筛「不值得看·全存档」
  await page.locator('.sp-mail-rail [data-tab="bundle"]').click();
  await page.waitForSelector('.sp-mail-cluster-row[data-cluster-domain="mercari.jp"]', { timeout: 6000 });
  assert.ok(await page.locator('.sp-mail-cluster-row').count() >= 3, '自动聚合应折叠出煤炉/佩佩/Apple 等平台簇');
  await page.screenshot({ path: path.join(SHOTS, 'mail-v3-bundles-dark.png') });

  await page.locator('.sp-mail-cluster-row[data-cluster-domain="mercari.jp"]').click();
  await page.waitForSelector('.sp-mail-cluster-drill', { timeout: 5000 });
  await page.locator('.sp-mail-row', { hasText: '商品が売れました' }).first().click();
  await page.waitForSelector('.sp-mail-letter-subj', { timeout: 8000 });
  // 智能 HTML 默认直接渲染高保真 Shadow DOM 阅读器（零双滚动条、宽版自动等比缩放适配、隔离 pre-wrap 与 text-shadow）
  await page.waitForSelector('.sp-mail-body-slot .sp-mail-shadow-host', { timeout: 6000 });
  await page.waitForFunction(() => document.querySelector('.sp-mail-body-slot .sp-mail-shadow-host')
    ?.shadowRoot?.querySelector('.hk-mail-doc')?.style.transform.startsWith('scale('), null, {timeout: 5000});
  const readerCheck = await page.locator('.sp-mail-body-slot .sp-mail-shadow-host').evaluate((h) => {
    const vp = h.shadowRoot?.querySelector('.hk-mail-viewport');
    const sb = h.shadowRoot?.querySelector('.hk-mail-scale-box');
    const doc = h.shadowRoot?.querySelector('.hk-mail-doc');
    const cs = doc ? getComputedStyle(doc) : null;
    return {
      theme: doc?.getAttribute('data-mail-theme') || '',
      whiteSpace: cs?.whiteSpace || '',
      textShadow: cs?.textShadow || '',
      transform: doc?.style.transform || '',
      vpW: vp?.clientWidth || 0,
      sbW: sb?.offsetWidth || 0,
    };
  });
  assert.equal(readerCheck.theme, 'dark', `暗色舞台下应为 dark 主题：${readerCheck.theme}`);
  assert.equal(readerCheck.whiteSpace, 'normal', `Shadow DOM 不应继承 pre-wrap：${readerCheck.whiteSpace}`);
  assert.equal(readerCheck.textShadow, 'none', `Shadow DOM 不应继承外层 text-shadow：${readerCheck.textShadow}`);
  assert.match(readerCheck.transform, /^scale\(/, `1040px 宽版 HTML 邮件应自动等比缩放：${readerCheck.transform}`);
  assert.ok(readerCheck.sbW <= readerCheck.vpW + 2, `缩放后宽度不应超出阅读栏：${readerCheck.sbW} > ${readerCheck.vpW}`);

  // 列表摘要多行展示且阅读台顶部完整显示摘要（不再单行截断看不完）
  const snipWs = await page.locator('.sp-mail-row-snip').first().evaluate((n) => getComputedStyle(n).whiteSpace);
  assert.equal(snipWs, 'normal', `列表摘要不应再 white-space: nowrap 截断：${snipWs}`);
  const summaryText = await page.locator('.sp-mail-summary-strip .sp-mail-summary-text').textContent();
  assert.match(summaryText || '', /发货后系统会自动通知买家并更新物流进度/, `阅读台应完整展示摘要：${summaryText}`);

  await page.screenshot({ path: path.join(SHOTS, 'mail-v3-html-dark-native.png') });
  await page.locator('.sp-mail-body-tools .sp-mail-chip', { hasText: '白纸原色' }).click();
  await page.waitForFunction(() => document.querySelector('.sp-mail-body-slot .sp-mail-shadow-host')?.shadowRoot?.querySelector('.hk-mail-doc')?.getAttribute('data-mail-theme') === 'paper', null, { timeout: 4000 });
  assert.ok(await page.locator('.sp-mail-body-tools .sp-mail-chip', { hasText: '双语对照' }).isVisible(), '应提供一键双语对照翻译按钮');
  await page.screenshot({ path: path.join(SHOTS, 'mail-v3-html-screener-dark.png') });
  // 校验新写信器（密送 BCC、附件按钮、存草稿、10 秒发送后悔药）与新增「已发送」「垃圾箱」左轨视图
  assert.ok(await page.locator('.sp-mail-rail [data-tab="sent"]').isVisible(), '左轨应包含已发送视图');
  assert.ok(await page.locator('.sp-mail-rail [data-tab="spam"]').isVisible(), '左轨应包含垃圾箱视图');
  await page.locator('.sp-mail-compose-cta').click();
  await page.waitForSelector('.sp-mail-compose', { timeout: 4000 });
  await page.locator('.sp-mail-compose-head-acts .sp-mail-chip', { hasText: '密送' }).click();
  assert.ok(await page.locator('.sp-mail-compose input[placeholder*="密送"]').isVisible(), '点开后应显示密送 BCC 输入框');
  assert.ok(await page.locator('.sp-mail-compose-acts button', { hasText: '+ 附件' }).isVisible(), '写信区应提供附件上传入口');
  assert.ok(await page.locator('.sp-mail-compose-opts', { hasText: '10 秒发送后悔药' }).isVisible(), '写信区应提供 10 秒发送撤回开关');
  await page.locator('.sp-mail-compose-head-acts .sp-mail-chip', { hasText: '关闭' }).click();
  await page.locator('.sp-mail-row', { hasText: '商品が売れました' }).first().click();
  await page.waitForSelector('.sp-mail-screener', { timeout: 6000 });
  // 确保列表头绝不出现误渲染的字面量 "null"
  assert.ok(!(await page.locator('.sp-mail-list-head').textContent()).includes('null'), '列表头不应出现字面量 null');

  // 点击阅读页顶部「读过即筛」门卫条 -> 「不值得看·全存档」 -> 煤炉立刻移入「分流存档」
  await page.locator('.sp-mail-screener .sp-mail-scr-btn', { hasText: '不值得看·全存档' }).click();
  await page.waitForSelector('.sp-mail-rail [data-tab="archived_noise"] .sp-mail-nav-cnt', { timeout: 6000 });
  await page.locator('.sp-mail-rail [data-tab="archived_noise"]').click();
  await page.waitForFunction(() => (document.querySelector('.sp-mail-list-scroll')?.textContent || '').includes('商品が売れました'));

  // 3) 回到「值得看」：测试 8 封超长会话中间折叠（首封 + 展开更早 5 封历史往来 + 末 2 封）
  await page.locator('.sp-mail-rail [data-tab="todo"]').click();
  await page.waitForSelector('.sp-mail-row', { timeout: 6000 });
  await page.locator('.sp-mail-row', { hasText: '音频降噪实验数据' }).first().click();
  await page.waitForSelector('.sp-mail-fold-pill', { timeout: 6000 });
  assert.match(await page.locator('.sp-mail-fold-pill').textContent(), /展开更早 5 封历史往来/);
  await page.locator('.sp-mail-fold-pill').click();
  await page.waitForFunction(() => document.querySelectorAll('.sp-mail-msg-item').length === 8);

  // 4) 键盘流 J/K、可折叠 44px 快回胶囊（R 展开 -> 发送并加入等回复）
  await page.locator('.sp-mail-row', { hasText: '及川研' }).first().click();
  await page.waitForSelector('.sp-mail-letter-subj', { timeout: 6000 });
  assert.equal(await page.locator('.sp-mail-msg-item.is-collapsed').count(), 2);
  assert.equal(await page.locator('.sp-mail-msg-item.is-expanded').count(), 1);
  // 读信透气：不铺黑板，正文靠字影
  const letterBg = await page.locator('.sp-mail-letter').evaluate((n) => getComputedStyle(n).backgroundColor);
  assert.ok(letterBg === 'rgba(0, 0, 0, 0)' || letterBg === 'transparent', letterBg);
  // 底部快回默认折叠为 44px 单行
  assert.equal(await page.locator('.sp-mail-quick-reply.is-expanded').count(), 0);
  await page.keyboard.press('r');
  await page.waitForSelector('.sp-mail-quick-reply.is-expanded', { timeout: 4000 });
  await page.waitForFunction(() => document.activeElement?.classList.contains('sp-mail-qr-input'), null, { timeout: 4000 });
  const first = page.locator('.sp-mail-row', { hasText: '及川研' }).first();
  const other = page.locator('.sp-mail-row', { hasText: '音频降噪实验数据' }).first();
  const replyInput = page.getByRole('textbox', {name:'快速回复正文'});
  await replyInput.fill('还没发送的合成回复');
  await other.click();
  await page.waitForFunction(() => document.querySelector('.sp-mail-letter-subj')?.textContent.includes('音频降噪实验数据'));
  if (await replyInput.count()) assert.equal(await replyInput.inputValue(),'','不同会话不能看到原快回内容');
  await first.click();
  await page.waitForFunction(() => document.querySelector('.sp-mail-letter-subj')?.textContent.includes('及川研'));
  if (!await replyInput.isVisible()) await page.keyboard.press('r');
  await replyInput.waitFor();
  assert.equal(await replyInput.inputValue(),'还没发送的合成回复','切回来可以续写，不必重输');
  await replyInput.fill('明天提交最终题目，需要 HDMI 转换器。');
  await page.locator('.sp-mail-qr-foot .sp-mail-chip', { hasText: '等回复' }).click();
  await page.locator('.sp-mail-qr-foot .sp-mail-btn', { hasText: '发送' }).click();
  await page.waitForFunction(() => (document.querySelector('.sp-mail-timeline')?.textContent || '').includes('明天提交最终题目'));

  // 截图 1：深色桌面三栏工作室读信
  await page.screenshot({ path: path.join(SHOTS, 'mail-read-dark.png') });

  // 截图 2：浅色暖纸桌面三栏工作室读信
  await page.evaluate(() => {
    document.documentElement.dataset.spaceAppearance = 'light';
    const root = document.querySelector('.hk-space-root');
    if (root) { root.dataset.lightStage = '1'; root.dataset.appearance = 'light'; }
    document.body.style.background = '#F6F4F0';
  });
  await page.waitForTimeout(150);
  await page.screenshot({ path: path.join(SHOTS, 'mail-read-light.png') });
  await page.evaluate(() => {
    delete document.documentElement.dataset.spaceAppearance;
    const root = document.querySelector('.hk-space-root');
    if (root) { delete root.dataset.lightStage; delete root.dataset.appearance; }
    document.body.style.background = '#1c1916';
  });

  // 5) 多选批量悬浮条（悬停滑出勾选框并点击后弹出）+ 快捷键 H 延后 / E 归档 + 撤销
  await page.locator('.sp-mail-row').first().hover();
  await page.locator('.sp-mail-row .sp-mail-row-chk').first().click();
  await page.waitForSelector('.sp-mail-batch-bar:not([hidden])', { timeout: 4000 });
  assert.match(await page.locator('.sp-mail-batch-cnt').textContent(), /已选 1/);
  await page.locator('.sp-mail-batch-bar .sp-mail-chip', { hasText: '取消' }).click();
  await page.waitForFunction(() => document.querySelector('.sp-mail-batch-bar')?.hidden === true);

  await page.keyboard.press('h');
  await page.waitForSelector('.sp-mail-snooze-pop', { timeout: 3000 });
  await page.locator('.sp-mail-snooze-opt', { hasText: '明早' }).click();
  await page.waitForFunction(() => ![...document.querySelectorAll('.sp-mail-row')].some((x) => /ゼミ発表順/.test(x.textContent)));
  await page.locator('.toast-act', { hasText: '撤销' }).last().click();
  await page.waitForFunction(() => [...document.querySelectorAll('.sp-mail-row')].some((x) => /ゼミ発表順/.test(x.textContent)));

  // 6) 护盾抽屉与一键筛查预览 + 快捷键 ? 浮层
  await page.locator('.sp-mail-shield-btn').click();
  await page.waitForSelector('dialog.sp-mail-shield-dlg[open]', { timeout: 5000 });
  assert.match(await page.locator('dialog.sp-mail-shield-dlg').textContent(), /mercari\.jp/);
  await page.screenshot({ path: path.join(SHOTS, 'mail-v3-shield.png') });
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('dialog.sp-mail-shield-dlg[open]'));

  await page.keyboard.press('?');
  await page.waitForSelector('dialog.sp-mail-kbd-dlg[open]', { timeout: 4000 });
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('dialog.sp-mail-kbd-dlg[open]'));

  // 7) 快捷键 / 聚焦搜索框，Esc 失焦不退页；C 写信
  await page.keyboard.press('/');
  assert.equal(await page.evaluate(() => document.activeElement?.classList.contains('sp-mail-search')), true);
  await page.keyboard.press('Escape');
  assert.equal(await page.evaluate(() => document.querySelector('.hk-space-root')?.dataset.posture), 'mail');

  await page.keyboard.press('c');
  await page.waitForSelector('.sp-mail-compose', { timeout: 5000 });
  await page.locator('.sp-mail-compose-acts .sp-mail-btn', { hasText: '取消' }).click();

  // 8) 手机 390×844 适配：单栏下钻 + 抽屉切换 + 零横向溢出
  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForTimeout(200);
  const overflow = await page.evaluate(() => {
    const r = document.querySelector('.sp-mail-posture');
    return r ? r.scrollWidth - r.clientWidth : -1;
  });
  assert.ok(overflow <= 2, `手机宽不应横向溢出：${overflow}`);
  await page.locator('.sp-mail-row', { hasText: '及川研' }).first().click();
  await page.waitForSelector('.sp-mail-letter .sp-mail-back', { state: 'visible', timeout: 5000 });
  await page.screenshot({ path: path.join(SHOTS, 'mail-phone-read.png') });
  await page.locator('.sp-mail-letter .sp-mail-back').click();
  await page.waitForSelector('.sp-mail-list-pane', { state: 'visible', timeout: 5000 });
  await page.screenshot({ path: path.join(SHOTS, 'mail-phone-list.png') });

  // 手机打开左轨抽屉
  await page.locator('.sp-mail-rail-toggle').click();
  await page.waitForSelector('.sp-mail-studio.is-rail-open', { timeout: 3000 });
  await page.screenshot({ path: path.join(SHOTS, 'mail-phone-rail.png') });
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('.sp-mail-studio.is-rail-open'));
  assert.equal(await page.evaluate(() => document.querySelector('.hk-space-root')?.dataset.posture), 'mail');

  assert.deepEqual(errors, []);
  console.log('ok mail studio v3', JSON.stringify({ shots: SHOTS }));
} finally {
  await browser.close();
  server.close();
}
