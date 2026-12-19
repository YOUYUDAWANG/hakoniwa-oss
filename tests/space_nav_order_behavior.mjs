// 新空间顶栏顺序（2026-11-13 需求：「顶部菜单我感觉音乐可以放到2」）。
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
    title: t.getAttribute('data-tip') || t.getAttribute('title') || '',
    active: t.classList.contains('is-active'),
    selected: t.getAttribute('aria-selected'),
    groupStart: t.classList.contains('is-group-start'),
    left: t.getBoundingClientRect().left,
    right: t.getBoundingClientRect().right,
    top: t.getBoundingClientRect().top,
    bottom: t.getBoundingClientRect().bottom,
  })));

  const topOrder = ['desk', 'talk', 'workshop', 'calendar', 'economy', 'projects', 'review', 'atelier', 'fleet', 'growth'];
  const first = await tabs();
  const shown = first.filter((t) => t.right > t.left && t.bottom > t.top);
  assert.deepEqual(shown.map((t) => t.id), topOrder);
  assert.deepEqual(shown.map((t) => t.label), ['台面', '对话', '工坊', '日历', '经济', '项目', '复盘', '画桌', '机器', '成长']);
  assert.deepEqual(first.map((t) => t.key), ['1', '2', '3', '4', '5', '6', '7', '8', '9', '']);
  assert.deepEqual(shown.filter((t) => t.groupStart).map((t) => t.id), ['calendar', 'atelier']);
  assert.equal(first[5].title, '项目（按 6）');
  assert.equal(first[0].selected, 'true');
  assert.ok(shown.every((t, i) => i === 0 || t.top >= shown[i - 1].top), '桌面左脊柱图标应从上到下按这个顺序排');
  const launchBtn = page.locator('.sp-more-nav-btn');
  assert.equal(await launchBtn.getAttribute('aria-label'), '启动台');
  assert.equal(await launchBtn.isVisible(), false, '桌面左脊柱已展开全部 10 页，不显示多余的启动台按钮');
  await page.keyboard.press('0');                    // 数字键 0 仍能唤起全量启动台
  await page.waitForSelector('.sp-launchpad.is-open');
  const pad = await page.evaluate(() => [...document.querySelectorAll('.sp-launch-group')].map((g) => [g.querySelector('.sp-launch-head').textContent, [...g.querySelectorAll('.sp-launch-tile')].map((t) => t.dataset.launch)]));
  assert.deepEqual(pad, [
    ['日常', ['desk', 'talk', 'workshop']],
    ['打理', ['calendar', 'economy', 'projects', 'fleet']],
    ['看与做', ['atelier', 'growth']],
    ['回看', ['review']],
  ]);
  await page.keyboard.type('机');                    // 打字就是筛选
  assert.deepEqual(await page.evaluate(() => [...document.querySelectorAll('.sp-launch-tile:not([hidden])')].map((t) => t.dataset.launch)), ['fleet']);
  await page.keyboard.press('Escape');               // Esc 只收起启动台，不切页
  await page.waitForFunction(() => document.querySelector('.sp-launchpad')?.hidden === true);
  assert.equal(await page.evaluate(() => document.querySelector('.hk-space-root')?.dataset.posture), 'desk');
  await page.keyboard.press('0');                    // 再按 0 唤起后点空白处收起
  await page.waitForSelector('.sp-launchpad.is-open');
  await page.locator('.sp-launchpad').click({ position: { x: 8, y: 8 } });   // 点空白处收起
  await page.waitForFunction(() => document.querySelector('.sp-launchpad')?.hidden === true);

  const posture = () => page.evaluate(() => {
    const root = document.querySelector('.hk-space-root');
    return { posture: root?.dataset.posture || '', board: root?.dataset.board || '' };
  });
  const stage = (label) => page.locator(`.sp-stage-main [aria-label="${label}"]`);

  await page.locator('[data-posture-tab="talk"]').click();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'talk');
  assert.equal((await posture()).posture, 'talk');
  let now = await tabs();
  assert.equal(now.find((t) => t.id === 'talk').selected, 'true');
  assert.equal(now.find((t) => t.id === 'desk').selected, 'false');

  // 直接访问已收起的 5 个消费 App hash 时优雅回退到 desk，不报错不白屏
  for (const retired of ['books', 'cinema', 'music', 'gallery', 'mail']) {
    await page.evaluate((id) => { location.hash = `#/space/${id}`; }, retired);
    await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'desk');
    assert.equal(await page.evaluate(() => location.hash), '#/space/desk', `退役入口 #/space/${retired} 应回退到 #/space/desk`);
  }

  await page.keyboard.press('7');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'review');
  assert.equal(await stage('复盘').count(), 1);

  await page.keyboard.press('1');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'desk');
  assert.equal(await stage('当下台面').count(), 1);

  await page.keyboard.press('r');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'review');
  assert.equal(await stage('复盘').count(), 1);

  await page.locator('[data-posture-tab="desk"]').click();
  await page.waitForFunction(() => document.querySelector('.sp-stage-main [aria-label="当下台面"]'));
  assert.equal((await posture()).posture, 'desk');

  await page.keyboard.press('5');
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
  await page.locator('[data-posture-tab="fleet"]').click();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.board === 'fleet');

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
  await page.keyboard.press('4');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'calendar');
  assert.equal(await stage('日历').count(), 1);

  await page.keyboard.press('0');                    // 桌面端启动台点击磁贴应真实跳页并自动关闭
  await page.waitForSelector('.sp-launchpad.is-open');
  await page.locator('[data-launch="growth"]').click();
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.dataset.posture === 'growth');
  assert.equal(await page.evaluate(() => document.querySelector('.sp-launchpad')?.hidden), true, '桌面点选启动台磁贴后应自动收起');
  assert.equal(await page.evaluate(() => location.hash), '#/space/growth');
  assert.equal(await page.locator('[data-posture-tab="growth"]').getAttribute('aria-selected'), 'true');

  const atPage = async (id) => {
    await page.waitForFunction((next) => {
      const root = document.querySelector('.hk-space-root');
      return (root?.dataset.board || root?.dataset.posture) === next;
    }, id, { timeout: 6000 });
  };
  const press = async (key, id) => { await page.keyboard.press(key); await atPage(id); };
  const fullOrder = topOrder;
  for (const [i, id] of fullOrder.slice(0, 9).entries()) await press(String(i + 1), id);
  await press('1', 'desk');
  for (const id of fullOrder.slice(1)) await press('ArrowRight', id);
  await press('ArrowRight', 'desk');
  for (const id of [...fullOrder].reverse()) await press('ArrowLeft', id);
  assert.equal((await posture()).posture, 'desk', '左右键可以畅通完成整圈核心菜单切换');
  await press('ArrowDown', 'talk');
  await press('ArrowDown', 'workshop');
  await press('ArrowUp', 'talk');
  await press('ArrowUp', 'desk');

  // 回归（2026-12-03）：普通菜单点击内部 tablist 分轨/分类后，左右键不得失灵
  for (const [pageId, btnSel, nextId] of [
    ['economy', '.sp-econ-tracks button', 'projects'],
    ['calendar', '.sp-cal-mode-switch button', 'economy'],
    ['review', '.sp-rev-tablist button', 'atelier'],
  ]) {
    await page.evaluate((id) => window.__hkSpaceShell.switchPosture(id), pageId);
    await atPage(pageId);
    const btn = page.locator(btnSel).first();
    await btn.waitFor({ state: 'visible', timeout: 6000 });
    await btn.focus();
    await press('ArrowRight', nextId);
  }
  // 回归（2026-12-03）：文本编辑光标与原生范围滑块不得被顶栏左右切页截走
  await press('1', 'desk');
  const caretPos = await page.evaluate(() => {
    const inp = document.createElement('input');
    inp.id = 'arrow-cursor-guard';
    inp.value = 'abcd';
    document.querySelector('.sp-stage-main').append(inp);
    inp.focus();
    inp.setSelectionRange(3, 3);
    return inp.selectionStart;
  });
  assert.equal(caretPos, 3);
  await page.keyboard.press('ArrowLeft');
  await page.waitForTimeout(80);
  assert.equal((await posture()).posture, 'desk', '文本输入框按左键只移光标，不切菜单');
  assert.equal(await page.evaluate(() => document.getElementById('arrow-cursor-guard')?.selectionStart), 2);
  await page.keyboard.press('ArrowRight');
  await page.waitForTimeout(80);
  assert.equal((await posture()).posture, 'desk', '文本输入框按右键只移光标，不切菜单');
  assert.equal(await page.evaluate(() => document.getElementById('arrow-cursor-guard')?.selectionStart), 3);
  await page.evaluate(() => document.getElementById('arrow-cursor-guard')?.remove());
  await press('1', 'desk');

  // 画桌为左脊柱第 8 项（快捷键 8）
  await press('8', 'atelier');
  assert.equal(await page.locator('[data-posture-tab="atelier"]').getAttribute('aria-selected'), 'true');
  await press('ArrowLeft', 'review');
  await press('ArrowRight', 'atelier');
  await press('ArrowRight', 'fleet');

  await page.locator('[data-posture-tab="growth"]').click();
  await atPage('growth');
  assert.equal(await page.locator('.sp-sanctuary-tabs').count(), 0);
  assert.equal(await page.locator('[data-posture-tab="growth"]').getAttribute('aria-selected'), 'true');
  await press('ArrowLeft', 'fleet');
  await page.goBack();
  await atPage('growth');
  await press('ArrowRight', 'desk');

  await press('4', 'calendar');
  await page.evaluate(() => { location.hash = '#/space/atelier'; });
  await atPage('atelier');
  await press('Escape', 'calendar');

  // 旧版可以把 4 绑给成长：新默认 4 日历让给已存的设置。画桌可绑组合键。
  await page.evaluate(() => {
    localStorage.setItem('hk.space.shortcuts.v1', JSON.stringify({
      'posture.economy': 'x',
      'posture.atelier': 'mod+u',
      'posture.growth': '4',
      'posture.fleet': 'ArrowRight',
    }));
    window.dispatchEvent(new Event('hk-shortcuts-change'));
  });
  await press('4', 'growth');
  await press('Control+u', 'atelier');
  await press('x', 'economy');
  assert.equal(await page.locator('[data-posture-tab="calendar"] kbd').isVisible(), false);
  await press('7', 'review');
  await page.keyboard.press('ArrowRight');
  await atPage('fleet');
  await page.evaluate(async () => {
    const { resetBindings } = await import('/static/space/space-shortcuts.js');
    resetBindings();
  });
  await press('1', 'desk');

  // 手机常驻核心两格（台面 / 对话）+ 启动台，启动台只列核心分组，不含 5 个独立消费 App。
  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForFunction(() => document.querySelector('[data-posture-tab="calendar"]').offsetWidth === 0);
  assert.deepEqual((await tabs()).filter((t) => t.right > t.left).map((t) => t.id), ['desk', 'talk']);
  await launchBtn.click();
  assert.deepEqual(await page.evaluate(() => [...document.querySelectorAll('.sp-launch-group')].map((g) => [
    g.querySelector('.sp-launch-head').textContent,
    [...g.querySelectorAll('.sp-launch-tile')].map((t) => t.dataset.launch),
  ])), [['打理', ['calendar', 'economy', 'projects', 'fleet']], ['看与做', ['workshop', 'atelier', 'growth']], ['回看', ['review']]]);
  await page.locator('[data-launch="growth"]').click();
  await atPage('growth');
  assert.equal(await page.evaluate(() => document.querySelector('.sp-launchpad')?.hidden), true, '手机点选启动台磁贴后应自动收起');
  assert.equal(await launchBtn.getAttribute('aria-label'), '启动台，现在在成长');
  await press('2', 'talk');
  await press('ArrowRight', 'workshop');
  await press('ArrowRight', 'calendar');
  await press('ArrowRight', 'economy');
  await press('ArrowLeft', 'calendar');
  assert.deepEqual(errors, []);
  console.log('ok ' + JSON.stringify((await tabs()).map((t) => [t.key, t.label])));
} finally {
  await browser.close();
  await new Promise((resolve) => server.close(resolve));
}
