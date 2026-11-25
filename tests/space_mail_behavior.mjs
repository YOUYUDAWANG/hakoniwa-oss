// 新空间专门邮箱姿态（2026-11-14）：哈希直达、列表、读信、写信入口、等发送草稿。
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
<title>箱庭邮箱验证</title>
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

  // 2026-11-16：单行工具条；账户是下拉，不再常驻地址芯片墙；无「邮箱」大标题
  assert.equal(await page.locator('.sp-mail-title').count(), 0);
  assert.equal(await page.locator('.sp-mail-toolbar').count(), 1);
  assert.equal(await page.locator('.sp-mail-scope-sum').textContent(), '聚合');
  assert.equal(await page.locator('.sp-mail-filters .sp-mail-chip.is-on', { hasText: '有用的' }).count(), 1);
  assert.equal(await page.locator('.sp-mail-search-toggle').count(), 1);
  // 聚合列表读的是后台收信收进来的信：写上次收信是什么时候，不写「本地缓存 · 点刷新才拉远端」（2026-11-15）
  const aggHint = await page.locator('.sp-mail-cache-hint').first().textContent();
  assert.match(aggHint, /上次收信 3 分钟前/);
  assert.match(aggHint, /聚合里不标未读/);
  assert.doesNotMatch(aggHint, /缓存/);
  assert.equal(await page.locator('.sp-mail-head-acts .sp-mail-btn', { hasText: '刷新' }).getAttribute('title'), '现在收一次信');
  // 聚合里不知道读没读过：一行未读样式都没有（原来接口写死「都读过」，夹具里又带着未读，两头都不对）
  assert.equal(await page.locator('.sp-mail-row.is-unread').count(), 0);

  const listText = await page.locator('.sp-mail-list-pane').textContent();
  assert.match(listText, /示例大学|ゼミ/);
  assert.match(listText, /等你点发送/);
  assert.match(listText, /需要处理/);
  assert.doesNotMatch(listText, /聚合 · 有用的/);
  // 「有用的」不应出现纯收据 Apple
  assert.doesNotMatch(listText, /Your receipt from Apple/);

  await page.locator('.sp-mail-filters .sp-mail-chip', { hasText: '全部' }).click();
  await page.waitForFunction(() => (document.querySelector('.sp-mail-list-pane')?.textContent || '').includes('Apple'));

  await page.locator('.sp-mail-filters .sp-mail-chip', { hasText: '有用的' }).click();
  await page.waitForFunction(() => !(document.querySelector('.sp-mail-list-pane')?.textContent || '').includes('Apple'));
  // 点刷新是收一次信：收完写结果
  await page.locator('.sp-mail-head-acts .sp-mail-btn', { hasText: '刷新' }).click();
  await page.waitForFunction(() => /上次收信 刚刚 · 没有新信/.test(document.querySelector('.sp-mail-cache-hint')?.textContent || ''));

  // 切到单个邮箱：下拉里选；那边的列表是现查的，有已读未读，提示写的是列表缓存
  await page.locator('.sp-mail-scope-sum').click();
  await page.locator('.sp-mail-scope-opt', { hasText: 'me@example.com' }).click();
  await page.waitForSelector('.sp-mail-row.is-unread', { timeout: 5000 });
  assert.match(await page.locator('.sp-mail-cache-hint').first().textContent(), /本地缓存/);
  assert.equal(await page.locator('.sp-mail-head-acts .sp-mail-btn', { hasText: '刷新' }).getAttribute('title'), '强制从邮箱服务商拉取并更新缓存');
  await page.locator('.sp-mail-scope-sum').click();
  await page.locator('.sp-mail-scope-opt', { hasText: '聚合' }).click();
  await page.waitForFunction(() => /上次收信/.test(document.querySelector('.sp-mail-cache-hint')?.textContent || ''));

  // 主按钮层级：未打开信件时，左栏与顶栏只留「写信」一颗琥珀主按钮（待发与待办用柔和 tonal，不抢视觉焦点）
  assert.equal(await page.locator('.sp-mail-posture .sp-mail-btn.is-primary').count(), 1);
  // U18 补充：需要处理的条目点正文也能直接打开原信，不必只瞄准小按钮
  await page.locator('.sp-mail-todo .sp-mail-line-main.is-clickable').first().click();
  await page.waitForSelector('.sp-mail-letter-subj', { timeout: 8000 });
  assert.equal(await page.locator('.sp-mail-letter-acts .sp-mail-btn', { hasText: '拟回信' }).count(), 1, 'U18：读信页应有一键「拟回信」');

  await page.locator('.sp-mail-row', { hasText: '示例大学' }).first().click();
  await page.waitForSelector('.sp-mail-letter-subj', { timeout: 8000 });
  const letter = await page.locator('.sp-mail-letter').textContent();
  assert.match(letter, /投影仪|投影|ゼミ|发表/);
  assert.equal(await page.locator('.sp-mail-letter .sp-mail-btn.is-primary', { hasText: '回信' }).count(), 1);
  // 读信与列表同一层透气：不铺纯黑板；正文靠字影可读；链接默认折叠
  const letterBg = await page.locator('.sp-mail-letter').evaluate((n) => getComputedStyle(n).backgroundColor);
  assert.ok(letterBg === 'rgba(0, 0, 0, 0)' || letterBg === 'transparent', letterBg);
  const bodyShadow = await page.locator('.sp-mail-body-slot').evaluate((n) => getComputedStyle(n).textShadow);
  assert.ok(bodyShadow && bodyShadow !== 'none', bodyShadow);
  assert.equal(await page.locator('.sp-mail-letter > .sp-mail-links').count(), 0);
  await page.screenshot({ path: path.join(SHOTS, 'mail-read.png') });

  // 收拾一封（功能缺口 F09）：读信页先要真有「归档」「删除」「标成未读」；归档后列表里没了、提示条能撤销；右键一封能删
  const rowsNow = () => page.evaluate(() => [...document.querySelectorAll('.sp-mail-row .sp-mail-row-subj')].map((x) => x.textContent));
  for (const name of ['归档', '删除', '标成未读']) {
    assert.equal(await page.locator('.sp-mail-letter-acts .sp-mail-btn', { hasText: name }).count(), 1, `读信页要有「${name}」`);
  }
  const before = await rowsNow();
  await page.locator('.sp-mail-letter-acts .sp-mail-btn', { hasText: '归档' }).click();
  await page.waitForFunction(() => ![...document.querySelectorAll('.sp-mail-row')].some((x) => /ゼミ発表順/.test(x.textContent)));
  assert.equal(await page.locator('.sp-mail-letter-subj').count(), 0, '归档以后读信页回到空的');
  await page.locator('.toast-act', { hasText: '撤销' }).first().click();
  await page.waitForFunction(() => [...document.querySelectorAll('.sp-mail-row')].some((x) => /ゼミ発表順/.test(x.textContent)));
  assert.deepEqual(await rowsNow(), before, '撤销归档以后回到原来的位置');
  const target = page.locator('.sp-mail-row').nth(1);
  const targetSubj = await target.locator('.sp-mail-row-subj').textContent();
  await target.click({ button: 'right' });
  await page.waitForSelector('.sp-mail-menu', { timeout: 3000 });
  assert.deepEqual(await page.locator('.sp-mail-menu [role="menuitem"]').allTextContents(), ['归档', '删除', '标成未读']);
  await page.keyboard.press('ArrowDown');
  assert.equal(await page.evaluate(() => document.activeElement?.textContent?.trim()), '删除', '右键菜单支持方向键移动焦点');
  await page.locator('.sp-mail-menu [role="menuitem"]', { hasText: '删除' }).click();
  await page.waitForFunction((t) => ![...document.querySelectorAll('.sp-mail-row-subj')].some((x) => x.textContent === t), targetSubj);
  assert.match(await page.locator('#toast-host').textContent(), /废纸篓/);
  await page.locator('.toast-act', { hasText: '撤销' }).last().click();
  await page.waitForFunction((t) => [...document.querySelectorAll('.sp-mail-row-subj')].some((x) => x.textContent === t), targetSubj);
  await page.locator('.sp-mail-row', { hasText: 'ゼミ発表順' }).first().click();
  await page.waitForSelector('.sp-mail-letter-subj', { timeout: 8000 });

  await page.locator('.sp-mail-head-acts .sp-mail-btn.is-primary', { hasText: '写信' }).click();
  await page.waitForSelector('.sp-mail-compose', { timeout: 5000 });
  assert.equal(await page.locator('.sp-mail-compose-title').textContent(), '写信');

  await page.screenshot({ path: path.join(SHOTS, 'mail-compose.png') });
  await page.locator('.sp-mail-compose-acts .sp-mail-btn', { hasText: '取消' }).click();

  await page.locator('.sp-mail-pending .sp-mail-btn', { hasText: '改一下' }).click();
  await page.waitForSelector('.sp-mail-compose-title', { timeout: 5000 });
  assert.match(await page.locator('.sp-mail-compose-title').textContent(), /改好再发/);

  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForTimeout(200);
  const overflow = await page.evaluate(() => {
    const root = document.querySelector('.sp-mail-posture');
    return root ? root.scrollWidth - root.clientWidth : -1;
  });
  assert.ok(overflow <= 2, `手机宽不应横向溢出：${overflow}`);
  await page.screenshot({ path: path.join(SHOTS, 'mail-phone.png') });

  assert.deepEqual(errors, []);
  console.log('ok mail posture', JSON.stringify({ shots: SHOTS }));
} finally {
  await browser.close();
  server.close();
}
