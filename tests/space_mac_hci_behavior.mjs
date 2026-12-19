// node tests/space_mac_hci_behavior.mjs [截图目录]
// 真实网页、隔离 API 与内嵌页夹具。可选截图固定为 1312×848。
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const staticRoot = fileURLToPath(new URL('../hakoniwa/static/', import.meta.url));
const shots = process.argv[2];
if (shots) fs.mkdirSync(shots, { recursive: true });
const origin = 'https://hakoniwa.test';
const html = `<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<link rel="stylesheet" href="/static/ui/tokens.css">
<link rel="stylesheet" href="/static/ui/components.css">
<link rel="stylesheet" href="/static/app.css">
<div id="toast-host" popover="manual"></div><main id="host"></main>
<script type="module">
  import spaceView from '/static/space/space-shell.js';
  await spaceView(document.getElementById('host'));
  document.documentElement.dataset.ready = '1';
</script>`;
const date = '2026-11-28';
const sampled = new Date().toISOString();
const memoryText = '串行任务的原始年轮记录';
const maintenanceTitle = '自动收尾超 8 小时未活动线程';
const dispatchTitle = '整理这段对话里的研究资料';
const overview = {
  configured: true, reachable: true, sampled_at: sampled,
  environment: { id: 'primary', label: 'WSL 主机' },
  peers: [{ environment_id: 'peer', label: 'Mac mini', connected: true }],
  pool: { providers: [{ provider: 'agy', label: 'AGY·hifumi', state: 'ready' }] },
  projects: [{ project: '箱庭' }],
  threads: [
    { thread_id: 'repair', title: '复盘首屏整理', status: 'failed', branch: 'fix/review',
      environment_id: 'primary', environment_label: 'WSL 主机', provider_label: 'AGY·hifumi', updated_at: sampled },
    { thread_id: 'maintenance', title: maintenanceTitle, status: 'running', environment_id: 'peer', updated_at: sampled },
  ],
};
const task = { kind: 'dispatch', kind_label: '派活', phase: 'running', status_text: '正在后台运行', updated_at: sampled };
const boards = ['光影与窗边', '沼津的午后街道', '下北泽街区摄影', '安静的室内空间', '旅行手账', '海边和夏天', '旧杂志与书封', '舞台与灯光', '京都小店', '吉他与唱片', '纤细的线条'];
const walls = fs.readdirSync(path.join(staticRoot, 'nijika')).filter(name => /^os_wall_numazu_.*\.webp$/.test(name));
const photos = walls.slice(0, 12).map((name, id) => ({
  id: String(id), source: 'pinterest', name: boards[id % boards.length],
  src: `/static/nijika/${name}`, w: 1200, h: 800,
}));
const conversation = { id: 42, title: '研究资料' };
const answers = new Map(Object.entries({
  '/api/observatory/snapshot': {
    generated_at: sampled, projects_momentum: [
      { name: '箱庭', id: '箱庭', milestone: '七处日常操作正在收口', status_label: '1 份等你点头', awaiting_count: 1, activity_label: '今天更新' },
      { name: '年轮', id: '年轮', status_label: '1 项待推进', open_next_count: 1, activity_label: '今天更新' },
    ],
  },
  '/api/cellar/sheet': { kind: 'project', title: '年轮', items: [{ title: memoryText }] },
  '/api/t3/commissions': { items: [], online: true, sampled_at: sampled },
  '/api/t3/overview': overview,
  '/api/t3/threads/repair': { messages: [{ role: 'assistant', text: '正在检查录音和屏幕活动。' }] },
  '/api/space/review/daily': {
    date, today: date, is_today: true, llm_ready: true,
    mentor: { headline: 'Mac 活跃 149m（深度 38m）', source: 'deterministic' },
    kpis: { mac_screen: { synced: true, display: '149 分钟', deep_min: 38 } },
    spectrum: { slots: Array.from({ length: 24 }, (_, h) => ({ hour_label: String(h), track: h < 8 ? 'sleep' : 'deep' })) },
    wrapup_actions: [{ label: '聊聊今天，写成日记', payload: { kind: 'diary_interview' } }],
  },
  '/api/day-page': { date, frozen: false, page: { words: [{ at: '10:20', text: '今天整理了研究资料。' }] } },
  '/api/chat/side': {
    tasks: [{ ...task, id: 't3:maintenance', kind: 't3', title: maintenanceTitle, here: false },
      { ...task, id: 'dispatch:held', title: dispatchTitle, here: true }],
    tasks_sampled_at: sampled,
  },
  '/api/chat/threads': { threads: [conversation], pinned: [] },
  '/api/chat/threads/42': { thread: conversation, messages: [] },
  '/api/chat/current': { thread: conversation, fresh: true, spoken_at: sampled },
  '/api/chat/models': { models: ['虹夏'], default: '虹夏' },
  '/api/gallery/sources': { pinterest: { connected: true } },
  '/api/space/decide': { pending: [{ id: 1, title: '确认时间' }, { id: 2, title: '确认约定' }] },
}));
const byteTypes = { '.js': 'text/javascript', '.css': 'text/css', '.webp': 'image/webp',
  '.svg': 'image/svg+xml', '.png': 'image/png', '.jpg': 'image/jpeg', '.woff2': 'font/woff2' };
const browser = await launchChromium();
try {
  const page = await browser.newPage({ viewport: { width: 1312, height: 848 }, reducedMotion: 'reduce' });
  const errors = [];
  page.on('pageerror', err => errors.push(err.message));
  await page.route('**/*', async route => {
    const url = new URL(route.request().url());
    if (url.origin !== origin) return route.fulfill({ status: 404 });
    if (url.pathname === '/fixture') return route.fulfill({ contentType: 'text/html; charset=utf-8', body: html });
    if (url.pathname === '/api/gallery/feed') {
      const result = url.searchParams.get('feed') === 'boards'
        ? { boards: boards.map((name, id) => ({ id: id + 1, name })) }
        : { items: photos };
      return route.fulfill({ json: result });
    }
    if (url.pathname.startsWith('/api/')) {
      if (route.request().headers().accept === 'text/event-stream') {
        return route.fulfill({ status: 204 });
      }
      const answer = answers.get(url.pathname) || {};
      return route.fulfill({ json: url.pathname === '/api/chat/side' && url.searchParams.get('thread') !== '42'
        ? { ...answer, tasks: answer.tasks.filter(t => !t.here) } : answer });
    }
    if (url.pathname.startsWith('/static/')) {
      const file = path.resolve(staticRoot, url.pathname.slice('/static/'.length));
      if (file.startsWith(staticRoot) && fs.existsSync(file) && fs.statSync(file).isFile()) {
        return route.fulfill({ path: file, contentType: byteTypes[path.extname(file)] });
      }
    }
    return route.fulfill({ status: 404 });
  });

  const shot = async (name) => {
    if (shots) await page.screenshot({ path: path.join(shots, `${name}.png`), animations: 'disabled' });
  };
  const go = async id => {
    await page.locator(`[data-posture-tab="${id}"]`).click();
    await page.waitForSelector(`.hk-space-root[data-posture="${id}"]`);
  };
  await page.goto(`${origin}/fixture#/space/projects`, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('html[data-ready="1"]');
  await page.waitForFunction(() => Boolean(document.querySelector('link[data-hk-space-clear-css]')?.sheet));

  // 1. 项目在会话之上，失败状态和时间可见，工程细节通过键盘展开。
  const projects = page.locator('.sp-projects-card');
  const sessions = page.locator('.sp-t3-card-section.is-compact');
  await sessions.locator('.sp-t3-thread-trigger').first().waitFor();
  assert.ok((await projects.boundingBox()).y < (await sessions.boundingBox()).y);
  assert.equal(await projects.evaluate(el => getComputedStyle(el).borderTopColor), 'rgba(0, 0, 0, 0)');
  assert.match(await projects.innerText(), /七处日常操作正在收口[\s\S]*1 份等你点头|1 份等你点头[\s\S]*七处日常操作正在收口/);
  assert.doesNotMatch(await projects.innerText(), new RegExp(memoryText));
  assert.doesNotMatch(await sessions.innerText(), /WSL 主机|Mac mini|AGY·hifumi|fix\/review|进工坊|叫停/);
  const row = sessions.getByRole('button', { name: /复盘首屏整理.*出错了/ });
  assert.equal(await row.locator('time').getAttribute('datetime'), sampled);
  await shot('01-projects');
  await row.focus();
  await page.keyboard.press('Enter');
  await sessions.getByText('正在检查录音和屏幕活动。').waitFor();
  assert.equal(await row.getAttribute('aria-expanded'), 'true');
  assert.equal(await row.evaluate(el => document.activeElement === el), true);
  assert.match(await sessions.innerText(), /fix\/review/);
  await sessions.locator('summary[aria-label="更多会话操作"]').focus();
  await page.keyboard.press('Enter');
  await sessions.getByRole('button', { name: '进工坊' }).waitFor();
  await row.focus();
  await page.keyboard.press('Enter');
  await sessions.locator('summary', { hasText: '更多' }).focus();
  await page.keyboard.press('Enter');
  await sessions.getByText('AGY·hifumi', { exact: true }).waitFor();
  await projects.getByText('记录', {exact:true}).click();
  await projects.locator('.wc-project').filter({hasText:'年轮'}).click();
  await page.getByText(memoryText, { exact: true }).waitFor();
  await page.keyboard.press('Escape');

  // 2. 今天尚未生成的手账随内容收紧，重复数字不占洞察，日记入口可用。
  await go('review');
  const day = page.locator('[data-day-page="card"]');
  await day.getByRole('button', { name: '还原今日至今' }).waitFor();
  assert.deepEqual(await day.evaluate(el => Array.from(el.children).filter(n => !n.hidden).map(n => n.className)),
    ['sp-rev-thatday-head', 'sp-rev-noise-fold sp-rev-words-fold']);
  assert.ok((await day.boundingBox()).height < 110);
  assert.equal(await page.getByText('复盘洞察', { exact: true }).count(), 0);
  assert.equal(await page.locator('.sp-rev-mentor-lead').count(), 0);
  await day.locator('.sp-rev-thatday-head').getByRole('button', { name: '聊聊写日记' }).waitFor();
  assert.equal(await page.getByRole('button', { name: '聊聊写日记' }).count(), 1);
  assert.equal(await page.locator('.sp-rev-wrapups.is-standalone').count(), 0);
  await shot('02-review');

  // 3. 同时有自动维护和本对话委托时，输入区只呈现已关联的委托。
  await page.evaluate(() => { location.hash = '#/space/talk?thread=42'; });
  await page.locator('.ask-tasks').getByText(dispatchTitle, { exact: true }).waitFor();
  assert.equal(await page.getByText(maintenanceTitle, { exact: true }).count(), 0);
  await shot('03-conversation');

  // 4. 放大镜直接聚焦搜索框。有字先清空，组字 Esc 交给输入法，空框 Esc 关浮层。
  await page.locator('.sp-topbar').getByRole('button', { name: '搜索', exact: true }).click();
  const dialog = page.locator('dialog.sp-search-dialog');
  const input = dialog.getByRole('combobox');
  assert.equal(await input.evaluate(el => document.activeElement === el), true);
  await input.fill('日历');
  await input.dispatchEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true, isComposing: true });
  assert.equal(await input.inputValue(), '日历');
  await page.keyboard.press('Escape');
  assert.equal(await input.inputValue(), '');
  await input.dispatchEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true, isComposing: true });
  assert.equal(await dialog.evaluate(el => el.open), true);
  await page.keyboard.press('Escape');
  await dialog.waitFor({ state: 'detached' });
  assert.equal(await page.locator('.hk-space-root').getAttribute('data-posture'), 'talk');

  // 5. 打开工坊直达原生三栏工作台（不再挂载已退役的 /t3-app/ iframe）。
  await page.evaluate(() => window.dispatchEvent(new CustomEvent('hakoniwa:open-t3', { detail: { mode: 'desk' } })));
  await page.locator('.wk-desk:not([hidden])').waitFor();
  assert.equal(await page.locator('iframe.sp-t3-frame').count(), 0);
  await shot('05-workshop-desk');

  // 6. 整个顶栏没有原生 title 或逐个按钮的伪元素提示。
  const header = page.locator('.sp-topbar');
  const tip = page.locator('.sp-top-tip.is-on');
  const workshopTab = header.getByRole('tab', { name: '项目' });
  await header.dispatchEvent('pointerleave', { pointerType: 'mouse' });
  const firstTip = await workshopTab.evaluate(tab => {
    tab.dispatchEvent(new PointerEvent('pointerover', { bubbles: true, pointerType: 'mouse' }));
    return document.querySelector('.sp-top-tip.is-on')?.textContent;
  });
  assert.match(firstTip, /^项目/);
  for (const label of ['设置', '有 2 件等你定', '搜索', '全屏']) {
    const button = header.getByRole('button', { name: label });
    await button.hover();
    await page.waitForFunction(text => document.querySelector('.sp-top-tip.is-on')?.textContent.includes(text), label);
    assert.equal(await button.evaluate(el => getComputedStyle(el, '::after').content), 'none');
    assert.ok(await tip.isVisible());
  }
  assert.equal(await header.locator('[title]').count(), 0);
  assert.equal(await workshopTab.getAttribute('aria-label'), '项目');

  // 7. 分类独立横滚，左缘有渐隐，选中项滚到看得完整的位置。
  await go('gallery');
  await page.getByRole('button', { name: '拼趣' }).click();
  const categories = page.getByRole('tablist', { name: '看图分类' });
  await categories.getByRole('tab', { name: boards.at(-1) }).waitFor();
  await page.waitForSelector('.sp-wall-cats.is-scrollable');
  const edges = await categories.evaluate(el => {
    const source = document.querySelector('.sp-gal-chrome > .gx-group:first-child');
    const before = source.getBoundingClientRect().left;
    el.scrollLeft = 0;
    const firstOffset = el.firstElementChild.getBoundingClientRect().left - el.getBoundingClientRect().left;
    el.scrollLeft = 45;
    const style = getComputedStyle(el);
    return { left: el.scrollLeft, stable: source.getBoundingClientRect().left === before, firstOffset, inset:parseFloat(style.getPropertyValue('--cat-fade')),
      fade: style.maskImage, scrollPadding: style.scrollPaddingInline };
  });

  assert.ok(edges.left > 0 && edges.stable);
  assert.ok(edges.inset > 0 && edges.firstOffset >= edges.inset);
  assert.ok(edges.fade.includes('linear-gradient') && edges.fade.includes(edges.inset+'px'));
  assert.equal(edges.scrollPadding, edges.inset+'px');
  await page.waitForFunction(() => document.querySelector('.sp-wall-card img')?.naturalWidth > 0);
  await shot('07-gallery');
  await categories.getByRole('tab', { name: boards.at(-1) }).click();
  assert.equal(await categories.evaluate(el => {
    const active = el.querySelector('[aria-selected="true"]').getBoundingClientRect();
    const bar = el.getBoundingClientRect();
    const inset = parseFloat(getComputedStyle(el).scrollPaddingInline);
    return active.left >= bar.left + inset - 1 && active.right <= bar.right - inset + 1;
  }), true);

  // 8. 脱浏览器化：根层禁用两指前进后退、防误选字、防图片幽灵拖拽、按钮默认箭头光标、纯 UI 拦截浏览器右键。
  await page.waitForFunction(() => Boolean(document.querySelector('.sp-wall-card img')));
  const debrowser = await page.evaluate(() => {
    const root = document.querySelector('.hk-space-root');
    const tab = document.querySelector('.sp-posture-tab');
    const img = document.querySelector('.sp-wall-card img');
    const uiMenuEv = new MouseEvent('contextmenu', { bubbles: true, cancelable: true });
    tab.dispatchEvent(uiMenuEv);
    const optMenuEv = new MouseEvent('contextmenu', { bubbles: true, cancelable: true, altKey: true });
    tab.dispatchEvent(optMenuEv);
    const dragEv = new Event('dragstart', { bubbles: true, cancelable: true });
    img.dispatchEvent(dragEv);
    return {
      htmlOverscrollX: getComputedStyle(document.documentElement).overscrollBehaviorX,
      bodyOverscrollX: getComputedStyle(document.body).overscrollBehaviorX,
      rootOverscrollX: getComputedStyle(root).overscrollBehaviorX,
      rootUserSelect: getComputedStyle(root).userSelect,
      tabCursor: getComputedStyle(tab).cursor,
      uiContextBlocked: uiMenuEv.defaultPrevented,
      optContextAllowed: !optMenuEv.defaultPrevented,
      imgDragBlocked: dragEv.defaultPrevented,
    };
  });
  assert.equal(debrowser.htmlOverscrollX, 'none');
  assert.equal(debrowser.bodyOverscrollX, 'none');
  assert.equal(debrowser.rootOverscrollX, 'none');
  assert.equal(debrowser.rootUserSelect, 'none');
  assert.equal(debrowser.tabCursor, 'default');
  assert.equal(debrowser.uiContextBlocked, true);
  assert.equal(debrowser.optContextAllowed, true);
  assert.equal(debrowser.imgDragBlocked, true);

  // 没有手账时，日记入口仍然可用。
  answers.set('/api/space/review/daily', { ...answers.get('/api/space/review/daily'), llm_ready: false });
  answers.set('/api/day-page', { date, frozen: false, page: {} });
  await page.goto(`${origin}/fixture?no-day-card#/space/review`, { waitUntil: 'domcontentloaded' });
  await page.locator('.sp-rev-wrapups.is-standalone').getByRole('button', { name: '聊聊写日记' }).waitFor();
  assert.equal(await page.locator('[data-day-page="card"]').count(), 0);

  assert.deepEqual(errors, []);
  console.log('Mac HCI: 7 个场景通过' + (shots ? `，截图已保存到 ${shots}` : ''));
} finally {
  await browser.close();
}
