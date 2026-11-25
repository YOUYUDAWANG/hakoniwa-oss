// 新空间顶栏顺序（2026-11-13 需求说明：「顶部菜单我感觉音乐可以放到2」）。
// 用夹具页把 space-shell 真的画出来：看第 1、第 2 个入口，点图标，再按数字键。
// 用法：node tests/space_nav_order_behavior.mjs
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const SHOT = '/tmp/hakoniwa-nav-order.png';

const HTML = `<!doctype html>
<meta charset="utf-8">
<title>顶栏顺序</title>
<style>html,body{margin:0;background:#1c1916}</style>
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
  if (url.pathname === '/nav-harness.html') {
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
const browser = await launchChromium();
const errors = [];
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
  page.on('pageerror', (e) => errors.push(String(e).slice(0, 400)));
  await page.goto(`http://127.0.0.1:${port}/nav-harness.html?fixture=1#/space`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError, null, { timeout: 20000 });
  const bootError = await page.evaluate(() => document.documentElement.dataset.spaceError || '');
  assert.equal(bootError, '', bootError);
  await page.waitForFunction(() => {
    const link = document.querySelector('link[data-hk-space-css]');
    return Boolean(link && link.sheet);
  }, null, { timeout: 10000 });

  const tabs = () => page.evaluate(() => [...document.querySelectorAll('.sp-posture-tab')].map((t) => ({
    id: t.getAttribute('data-posture-tab'),
    label: t.getAttribute('aria-label'),
    key: t.querySelector('kbd')?.textContent || '',
    title: t.getAttribute('title') || '',
    active: t.classList.contains('is-active'),
    selected: t.getAttribute('aria-selected'),
    groupStart: t.classList.contains('is-group-start'),
    left: t.getBoundingClientRect().left,
    right: t.getBoundingClientRect().right,
  })));

  const first = await tabs();
  assert.equal(first.length, 14, JSON.stringify(first));   // 屏幕退出顶栏；加了看图整页、放映厅、画桌、成长
  assert.deepEqual(first.slice(0, 2).map((t) => t.label), ['台面', '听歌']);
  assert.deepEqual(first.slice(0, 2).map((t) => t.id), ['desk', 'music']);
  assert.deepEqual(first.map((t) => t.key), ['1', '2', '3', '4', '5', '6', '7', '8', '9', '', '', '', '', '']);   // 邮箱、看图、画桌、放映厅、成长不占数字键
  assert.deepEqual(first.slice(3).map((t) => t.id), ['economy', 'review', 'projects', 'fleet', 'sanctuary', 'calendar', 'mail', 'gallery', 'atelier', 'cinema', 'growth']);
  assert.equal(first[4].title.includes('按 5'), true, first[4].title);
  assert.equal(first[9].title, '邮箱');
  assert.ok(!first.some((t) => t.id === 'screen'), '顶栏不再挂助手的屏幕');
  assert.equal(first[1].title.includes('按 2'), true, first[1].title);
  assert.equal(first[0].active, true);
  assert.equal(first[1].groupStart, false, '听歌要紧跟台面，中间不留分组缝');
  assert.equal(first[2].id, 'talk');
  assert.equal(first[2].groupStart, false);
  // 2026-11-22 需求说明：「做一个像是启动台那样的东西 ... 把首页的这些功能也都给它分一分级」：顶栏只露台面、听歌、对话，其余的页签收着，从启动台进
  const shown = first.filter((t) => t.right > t.left);
  assert.deepEqual(shown.map((t) => t.id), ['desk', 'music', 'talk']);
  assert.ok(shown.every((t, i) => i === 0 || t.left >= shown[i - 1].left), '图标应从左到右按这个顺序排');
  const launchBtn = page.locator('.sp-more-nav-btn');
  assert.equal(await launchBtn.getAttribute('aria-label'), '启动台');
  assert.ok((await launchBtn.boundingBox()).x >= shown[2].right - 1, '启动台那颗按钮紧跟在对话后面');
  await launchBtn.click();
  await page.waitForSelector('.sp-launchpad.is-open');
  const pad = await page.evaluate(() => [...document.querySelectorAll('.sp-launch-group')].map((g) => [g.querySelector('.sp-launch-head').textContent, [...g.querySelectorAll('.sp-launch-tile')].map((t) => t.dataset.launch)]));
  assert.deepEqual(pad, [['打理', ['economy', 'projects', 'calendar', 'mail', 'fleet']], ['看与做', ['gallery', 'atelier', 'cinema', 'sanctuary']], ['回看', ['review', 'growth']]]);
  await page.keyboard.type('看');                    // 打字就是筛选
  assert.deepEqual(await page.evaluate(() => [...document.querySelectorAll('.sp-launch-tile:not([hidden])')].map((t) => t.dataset.launch)), ['gallery']);
  await page.keyboard.press('Escape');               // Esc 只收起启动台，不切页
  await page.waitForFunction(() => document.querySelector('.sp-launchpad')?.hidden === true);
  assert.equal(await page.evaluate(() => document.querySelector('.hk-space-root')?.dataset.posture), 'desk');
  await page.keyboard.press('0');                    // 数字键 0 也能叫出来
  await page.waitForSelector('.sp-launchpad.is-open');
  await page.locator('.sp-launchpad').click({ position: { x: 8, y: 8 } });   // 点空白处收起
  await page.waitForFunction(() => document.querySelector('.sp-launchpad')?.hidden === true);

  const posture = () => page.evaluate(() => {
    const root = document.querySelector('.hk-space-root');
    return { posture: root?.dataset.posture || '', board: root?.dataset.board || '' };
  });
  const stage = (label) => page.locator(`.sp-stage-main [aria-label="${label}"]`);

  await page.locator('[data-posture-tab="music"]').click();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'music');
  assert.equal((await posture()).posture, 'music');
  assert.equal(await stage('画室听歌').count(), 1);
  let now = await tabs();
  assert.equal(now.find((t) => t.id === 'music').selected, 'true');
  assert.equal(now.find((t) => t.id === 'desk').selected, 'false');

  await page.keyboard.press('1');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'desk');
  assert.equal(await stage('当下台面').count(), 1);
  assert.equal(await stage('画室听歌').count(), 0);

  await page.keyboard.press('5');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'review');
  assert.equal(await stage('复盘').count(), 1);

  await page.keyboard.press('2');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'music');
  assert.equal(await stage('画室听歌').count(), 1);

  await page.keyboard.press('r');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'review');
  assert.equal(await stage('复盘').count(), 1);

  await page.keyboard.press('2');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'music');
  assert.equal(await stage('画室听歌').count(), 1);

  await page.locator('[data-posture-tab="desk"]').click();
  await page.waitForFunction(() => document.querySelector('.sp-stage-main [aria-label="当下台面"]'));
  assert.equal((await posture()).posture, 'desk');

  await page.keyboard.press('4');
  await page.waitForFunction(() => {
    const root = document.querySelector('.hk-space-root');
    return root?.dataset.posture === 'observatory' && root?.dataset.board === 'economy';
  });
  // 2026-11-15 四本账：个人收支 / 代购 / 合伙卡牌 / 自营生意
  assert.equal(await page.locator('.sp-econ-tracks [aria-selected="true"]').textContent(), '个人收支');
  await page.locator('.sp-econ-track', { hasText: '代购' }).click();
  await page.waitForFunction(() => document.querySelector('.sp-obs-posture')?.dataset.track === 'daigou');
  await page.locator('.sp-econ-track', { hasText: '合伙卡牌' }).click();
  await page.waitForFunction(() => document.querySelector('.sp-obs-posture')?.dataset.track === 'partner');
  await page.locator('.sp-econ-track', { hasText: '自营生意' }).click();
  await page.waitForFunction(() => document.querySelector('.sp-obs-posture')?.dataset.track === 'own');
  await page.keyboard.press('7');
  await page.waitForFunction(() => {
    const root = document.querySelector('.hk-space-root');
    return root?.dataset.posture === 'observatory' && root?.dataset.board === 'fleet';
  });
  assert.notEqual((await posture()).posture, 'music', '数字键 7 现在是机器与算力，不再是听歌');

  await page.evaluate(() => {
    const input = document.createElement('input');
    input.id = 'nav-type-guard';
    input.setAttribute('aria-label', '打字时不切页');
    document.body.append(input);
    input.focus();
  });
  await page.keyboard.press('2');
  assert.deepEqual(await posture(), { posture: 'observatory', board: 'fleet' });

  await page.evaluate(() => document.getElementById('nav-type-guard').blur());
  await page.keyboard.press('9');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'calendar');
  assert.equal(await stage('日历').count(), 1);

  await launchBtn.click();                            // 邮箱收在启动台里：点开、点那一格
  await page.locator('[data-launch="mail"]').click();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'mail');
  assert.equal(await stage('邮箱').count(), 1);
  assert.equal(await page.evaluate(() => document.querySelector('.sp-launchpad')?.hidden), true);
  assert.equal(await launchBtn.getAttribute('aria-label'), '启动台，现在在邮箱');
  assert.equal((await launchBtn.textContent()).trim(), '邮箱');   // 人在启动台里的某一页时，按钮旁边写着那一页的名字
  await page.waitForSelector('.sp-mail-posture .sp-mail-row', { timeout: 8000 });

  await page.keyboard.press('5');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'review');
  assert.equal(await stage('复盘').count(), 1);

  await page.keyboard.press('2');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'music');
  assert.equal(await stage('画室听歌').count(), 1);

  await page.keyboard.press('r');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'review');
  assert.equal(await stage('复盘').count(), 1);

  await page.keyboard.press('2');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'music');
  assert.equal(await stage('画室听歌').count(), 1);

  await page.locator('.sp-posture-tabs').screenshot({ path: SHOT });
  assert.deepEqual(errors, []);
  console.log('ok ' + JSON.stringify((await tabs()).map((t) => [t.key, t.label])));
} finally {
  await browser.close();
  await new Promise((resolve) => server.close(resolve));
}
