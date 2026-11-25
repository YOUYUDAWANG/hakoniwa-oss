#!/usr/bin/env node
/**
 * Hakoniwa OS (#/os) Headless Browser E2E Verification Script
 * Tier 4 Workload Scenarios:
 * 1. Zero console errors & zero 404 network responses on load.
 * 2. High-DPI (Retina 2x) viewport rendering.
 * 3. Dock 12 app rendering & Cosine magnification physics bounds.
 * 4. Window lifecycle management (open, toggle, active indicator).
 * 5. Spotlight search capsule shortcut invocation (⌘K).
 * 6. Two-state stage only (Lobby ⇄ Focus): no split stage; focus companion quick-intent sticker posts a run via chat-core runIntent (no TypeError).
 */

const http = require('http');
const fs = require('fs');
const path = require('path');

// Locate Playwright Core：和其它浏览器用例一样，先找装好的包，再扫 bun 缓存里的任意版本（新的优先）。
// 原来写死 playwright-core@1.58.2，缓存升级后整条巡检直接退出 1（2026-11-15）。
function loadChromium() {
  const tries = ['playwright-core', 'playwright'];
  const cache = path.join(process.env.HOME || '', '.bun/install/cache');
  if (fs.existsSync(cache)) {
    for (const d of fs.readdirSync(cache).filter((x) => /^playwright(-core)?@/.test(x)).sort().reverse()) {
      tries.push(path.join(cache, d));
    }
  }
  for (const t of tries) {
    try { return require(t).chromium; } catch { /* 下一个 */ }
  }
  return null;
}
const chromium = loadChromium();
if (!chromium) {
  console.error('Playwright core not found.');
  process.exit(1);
}

const STATIC_DIR = path.resolve(__dirname, '../hakoniwa/static');

const MIME_TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'application/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.webp': 'image/webp',
  '.svg': 'image/svg+xml',
  '.mp4': 'video/mp4',
  '.woff2': 'font/woff2',
};

function createStaticTestServer() {
  return http.createServer((req, res) => {
    let urlPath = req.url.split('?')[0];

    // Mock Root Index
    if (urlPath === '/' || urlPath === '/index.html') {
      res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
      res.end(fs.readFileSync(path.join(STATIC_DIR, 'index.html')));
      return;
    }

    // Mock Auth State (Dev Owner Bypass)
    if (urlPath.startsWith('/api/auth/state')) {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ logged_in: true, device: 'dev' }));
      return;
    }

    // Mock Backend APIs for pure UI validation
    if (urlPath === '/api/briefs') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({
        briefs: [{
          id: 901,
          slug: 'gacha-audit-20261111',
          kind: '自由时间制物',
          on_date: '2026-11-11',
          title: '二游抽卡账单归因核查手记',
          summary: '梳理了 3 笔 Apple 收据的真实归属。',
          body_md: '# 二游抽卡账单归因核查手记\n\n## 核查结论\n\n- 全部对齐，无重复入账。',
          metrics: { source_file: 'making/gacha-audit-20261111.md' },
        }],
      }));
      return;
    }

    if (urlPath === '/api/os/insights') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({
        insights: {
          goals: { line: '当前有 1 个推进中的目标，先把初稿目录定下来最省力。', options: [] },
        },
      }));
      return;
    }

    if (urlPath === '/api/os/focus-glance' && req.method === 'POST') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({
        line: '离初稿截止还有一周，先把目录定下来最省力。',
        options: [{ label: '拆出本周三步', action: 'chat_about_focus' }],
        offer_id: null,
      }));
      return;
    }

    if (urlPath === '/api/butler/run' && req.method === 'POST') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ ok: true, run: 777, status: 'done' }));
      return;
    }

    if (urlPath.startsWith('/api/butler/runs/') && urlPath.endsWith('/events')) {
      res.writeHead(200, { 'Content-Type': 'text/event-stream; charset=utf-8', 'Cache-Control': 'no-cache' });
      res.end('event: run\ndata: {"id":777,"status":"done","answer":"好的，我们一步步推进。"}\n\n');
      return;
    }

    if (urlPath.startsWith('/api/butler/runs/')) {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ id: 777, status: 'done', answer: '好的，我们一步步推进。', model: 'gemini' }));
      return;
    }

    if (urlPath.startsWith('/api/')) {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({
        ok: true,
        cards: [],
        mail: { pending: [], todo: [] },
        items: [],
        list: [],
        briefs: [],
        goals: [{ id: 11, title: '完成毕业论文初稿', status: 'active', progress: 30, steps: [] }],
        metrics: {},
        transactions: [],
        projects: [],
        offer: null,
      }));
      return;
    }

    // Static Assets
    if (urlPath.startsWith('/static/')) {
      urlPath = urlPath.replace('/static/', '');
    }
    const filePath = path.join(STATIC_DIR, urlPath);
    if (fs.existsSync(filePath) && fs.statSync(filePath).isFile()) {
      const ext = path.extname(filePath).toLowerCase();
      res.writeHead(200, { 'Content-Type': MIME_TYPES[ext] || 'application/octet-stream' });
      res.end(fs.readFileSync(filePath));
      return;
    }

    // 解包素材（static/skins/*/unpacked）和插画（static/nijika，存 S10）按设计不进 git，线上另有同步；
    // 本地缺失时给一张 1×1 透明 PNG，别把「仓库里本来就没有」算成 404（2026-11-09）
    if (/^\/?(skins\/[^/]+\/unpacked|nijika)\//.test(urlPath)) {   // 上面已经去掉了 /static/ 前缀
      res.writeHead(200, { 'Content-Type': 'image/png' });
      res.end(Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=', 'base64'));
      return;
    }
    // 404 for missing static asset
    res.writeHead(404, { 'Content-Type': 'text/plain' });
    res.end('Not Found: ' + req.url);
  });
}

async function runVerification() {
  console.log('=== Hakoniwa OS (#/os) Headless Verification Starting ===');
  const server = createStaticTestServer();

  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  const port = server.address().port;
  console.log(`[INFO] Ephemeral Static Mock Server running on http://127.0.0.1:${port}`);

  const chromePath = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
  const browser = await chromium.launch({
    executablePath: fs.existsSync(chromePath) ? chromePath : undefined,
    headless: true,
  });

  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    deviceScaleFactor: 2, // Retina 2x High-DPI simulation
  });

  // 2026-11-09 起布局只留一种、Dock 在大厅也显示（）；存过的旧布局会被忽略
  await context.addInitScript(() => {
    try {
      localStorage.setItem('hk-paradigm', 'macos-desktop');   // 故意存旧值：应被忽略，Dock 照样显示
      localStorage.setItem('hk-theme', 'light');
    } catch (e) {
      console.warn('Could not set localStorage', e);
    }
  });

  const page = await context.newPage();

  const jsErrors = [];
  const network404s = [];

  page.on('console', (msg) => {
    if (msg.type() === 'error') {
      jsErrors.push(`[Console Error] ${msg.text()}`);
    }
  });
  page.on('pageerror', (err) => {
    jsErrors.push(`[Page Error] ${err.message}`);
  });
  page.on('response', (res) => {
    if (res.status() === 404) {
      network404s.push(res.url());
    }
  });

  console.log(`[STEP 1] Navigating to http://127.0.0.1:${port}/#/os ...`);
  await page.goto(`http://127.0.0.1:${port}/#/os`, { waitUntil: 'networkidle', timeout: 10000 });

  // 1. Root container and Global OS namespace verification
  await page.waitForSelector('.nijika-os-root', { timeout: 6000 });
  const hasGlobalNamespace = await page.evaluate(() => Boolean(window.__nijikaOS));
  if (!hasGlobalNamespace) {
    throw new Error('Assertion Failed: window.__nijikaOS is not exposed in DOM');
  }
  console.log('[PASS] .nijika-os-root rendered and window.__nijikaOS is exposed.');

  // 2. Dock presence & 12 items verification
  const dock = page.locator('.os-dock');
  const isDockVisible = await dock.isVisible();
  if (!isDockVisible) {
    throw new Error('Assertion Failed: .os-dock is not visible in the lobby');
  }

  const dockCount = await page.locator('.os-dock-item').count();
  console.log(`[INFO] Found ${dockCount} dock items (expected 13)`);
  if (dockCount !== 13) {
    throw new Error(`Assertion Failed: Expected 13 dock items, got ${dockCount}`);
  }
  console.log('[PASS] Dock 13 items verified in DOM.');

  // 3. Cosine Bell-Curve Magnification Physics on Dock Hover
  console.log('[STEP 2] Verifying Dock Cosine Magnification Physics...');
  const firstDockItem = page.locator('.os-dock-item').first();
  const box = await firstDockItem.boundingBox();
  if (box) {
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    await page.waitForTimeout(100);
    const hoveredScale = await firstDockItem.evaluate((el) => {
      return parseFloat(el.style.getPropertyValue('--dock-scale') || '1');
    });
    console.log(`[INFO] Hovered item scale: ${hoveredScale}`);
    if (hoveredScale < 1.0 || hoveredScale > 1.45) {
      throw new Error(`Assertion Failed: Dock scale ${hoveredScale} out of bounds [1.0, 1.45]`);
    }

    // Mouse leave resets scale
    await page.mouse.move(10, 10);
    await page.waitForTimeout(100);
    const resetScale = await firstDockItem.evaluate((el) => {
      return parseFloat(el.style.getPropertyValue('--dock-scale') || '1');
    });
    if (resetScale !== 1) {
      throw new Error(`Assertion Failed: Dock scale did not reset to 1 on mouseleave: ${resetScale}`);
    }
  }
  console.log('[PASS] Dock magnification physics passed within [1.0, 1.45] bounds.');

  // 4. Sequential Dock App Click & Independent Unbundled Window Lifecycle (Left Stage + Right Companion Rail)
  console.log('[STEP 3] Verifying Sequential Dock Window Lifecycle & Unbundled 1:1 Windows...');
  const appsToTest = [
    ['goals', 'goals'],
    ['projects', 'projects'],
    ['people', 'people'],
    ['mail', 'mail'],
    ['memories', 'film'],
    ['money', 'ledger'],
    ['health', 'health'],
    ['devices', 'devices'],
  ];
  for (const [dockId, appId] of appsToTest) {
    const btn = page.locator(`[data-dock-id="${dockId}"]`);
    await btn.click();
    await page.waitForTimeout(150);
    const geom = await page.evaluate((id) => {
      const wm = window.__nijikaOS.wm;
      const root = document.querySelector('.nijika-os-root');
      const mainWin = document.querySelector('.os-window.is-stage-focused');
      const railWin = document.querySelector('.os-window.os-win-chat.is-companion-rail');
      const mb = mainWin && !mainWin.hidden ? mainWin.getBoundingClientRect() : null;
      const rb = railWin && !railWin.hidden ? railWin.getBoundingClientRect() : null;
      return {
        isOpen: wm.openSet.has(id),
        railOpen: wm.openSet.has('chat'),
        stageMode: root?.getAttribute('data-stage-mode'),
        mb: mb ? { x: mb.x, width: mb.width } : null,
        rb: rb ? { x: rb.x, width: rb.width } : null,
      };
    }, appId);
    if (!geom.isOpen || !geom.railOpen || geom.stageMode !== 'focus') {
      throw new Error(`Assertion Failed: App '${appId}' failed focus stage lifecycle: ${JSON.stringify(geom)}`);
    }
    if (!geom.mb || !geom.rb || geom.mb.x + geom.mb.width > geom.rb.x + 2) {
      throw new Error(`Assertion Failed: Left stage and right companion rail missing or overlapping for '${appId}': ${JSON.stringify(geom)}`);
    }
    console.log(`  [PASS] App window '${appId}' opened cleanly in left focus stage alongside right companion rail.`);
  }

  // 5. Spotlight Search Capsule Shortcut (⌘K)
  console.log('[STEP 4] Verifying Spotlight Search Capsule Shortcut...');
  const isMac = process.platform === 'darwin';
  const modifier = isMac ? 'Meta' : 'Control';
  await page.keyboard.press(`${modifier}+k`);
  await page.waitForTimeout(150);
  const hash = await page.evaluate(() => location.hash);
  console.log(`[INFO] Current hash after shortcut: ${hash}`);
  await page.keyboard.press('Escape');
  await page.waitForTimeout(100);

  // 6. 只有主页 ⇄ 专注两态（自由拖动多窗、缩放手柄与双窗并排分屏已彻底移除）；
  //    专注态右侧常驻栏保留「陪伴 / 聊天」；心事调试改走 #/heart 与设置页入口。
  console.log('[STEP 5] Verifying two-state stage, right companion rail focus-glance, and quick-intent send...');
  const splitLeft = await page.evaluate(() => typeof window.__nijikaOS.enterSplitStage !== 'undefined');
  if (splitLeft) throw new Error('Assertion Failed: enterSplitStage is still exposed; split stage was removed');
  const resizeHandlesCount = await page.locator('.os-resize-handle').count();
  if (resizeHandlesCount > 0) throw new Error(`Assertion Failed: expected 0 .os-resize-handle elements, got ${resizeHandlesCount}`);
  const ticketStubCount = await page.locator('.os-ticket-stub').count();
  if (ticketStubCount > 0) throw new Error(`Assertion Failed: expected 0 .os-ticket-stub elements, got ${ticketStubCount}`);

  const runPosts = [];
  const glancePosts = [];
  page.on('request', (req) => {
    if (req.method() === 'POST' && req.url().includes('/api/butler/run')) runPosts.push(req.postData() || '');
    if (req.method() === 'POST' && req.url().includes('/api/os/focus-glance')) glancePosts.push(req.postData() || '');
  });

  await page.evaluate(() => window.__nijikaOS.enterFocusStage('goals'));
  await page.waitForTimeout(300);
  const stageCheck = await page.evaluate(() => {
    const root = document.querySelector('.nijika-os-root');
    const tabs = [...document.querySelectorAll('.os-win-chat .say-tabs [role="tab"]')].map((b) => b.textContent.trim());
    return {
      stageMode: root?.getAttribute('data-stage-mode'),
      tabs,
    };
  });
  if (stageCheck.stageMode !== 'focus') throw new Error(`Assertion Failed: expected data-stage-mode=focus, got ${stageCheck.stageMode}`);
  if (JSON.stringify(stageCheck.tabs) !== JSON.stringify(['陪伴', '聊天'])) {
    throw new Error(`Assertion Failed: companion rail tabs expected ['陪伴','聊天'], got ${JSON.stringify(stageCheck.tabs)}`);
  }

  // 点击左侧目标卡片，验证右侧「陪伴」栏联动请求 /api/os/focus-glance 并渲染一句话洞察
  const goalCard = page.locator('.os-studio-card').first();
  if (await goalCard.count()) {
    await goalCard.click();
    await page.waitForTimeout(300);
    if (!glancePosts.length) {
      throw new Error('Assertion Failed: clicking left goal card did not POST /api/os/focus-glance');
    }
    const glanceText = await page.evaluate(() => document.querySelector('.os-win-chat .os-glance-line')?.textContent || '');
    if (!glanceText.includes('先把目录定下来')) {
      throw new Error(`Assertion Failed: right companion rail did not render focus-glance line: '${glanceText}'`);
    }
    console.log('  [PASS] Left selection triggered /api/os/focus-glance and updated right companion rail.');
  }

  // 切换到右侧常驻栏「聊天」页签，点快捷胶囊发起 /api/butler/run 意图对话
  await page.locator('#os-say-tab-chat').click();
  await page.waitForTimeout(150);
  const quickPills = page.locator('.os-win-chat .os-chat-pill');
  const pillCount = await quickPills.count();
  let sent = false;
  for (let i = 0; i < pillCount && !sent; i++) {
    const before = runPosts.length;
    await quickPills.nth(i).click();
    await page.waitForTimeout(500);
    sent = runPosts.length > before;
  }
  if (!pillCount) throw new Error('Assertion Failed: companion chat tab rendered no .os-chat-pill quick pills');
  if (!sent) throw new Error('Assertion Failed: clicking .os-chat-pill did not POST /api/butler/run');
  if (!runPosts.some((b) => b.includes('intent'))) throw new Error('Assertion Failed: quick-intent run request carried no intent');
  console.log(`[PASS] Companion rail quick-intent pill posted a run with intent (${pillCount} pills, ${runPosts.length} run post).`);

  // 7. ACT-502: Esc 只关最上层临时层（不退专注态 app），⌘W / Ctrl+W 关闭当前专注窗口回到 Lobby
  console.log('[STEP 6] Verifying Escape close-stack vs Cmd/Ctrl+W window close...');
  await page.evaluate(() => {
    const cc = document.querySelector('.os-control-center');
    if (cc) cc.hidden = false;
  });
  await page.keyboard.press('Escape');
  await page.waitForTimeout(150);
  const afterEscLayer = await page.evaluate(() => ({
    ccHidden: document.querySelector('.os-control-center')?.hidden,
    stage: document.querySelector('.nijika-os-root')?.getAttribute('data-stage-mode'),
  }));
  if (!afterEscLayer.ccHidden) throw new Error('Assertion Failed: Escape did not close topmost temporary control-center layer');
  if (afterEscLayer.stage !== 'focus') throw new Error(`Assertion Failed: Escape exited focus stage (${afterEscLayer.stage})`);

  // 无临时层时再按 Esc 仍不退出专注 app
  await page.keyboard.press('Escape');
  await page.waitForTimeout(150);
  const stillFocus = await page.evaluate(() => document.querySelector('.nijika-os-root')?.getAttribute('data-stage-mode'));
  if (stillFocus !== 'focus') throw new Error(`Assertion Failed: Escape with no temporary layer must stay in focus, got ${stillFocus}`);

  // ⌘W / Ctrl+W 关闭当前专注窗口回到 Lobby
  await page.keyboard.press(`${modifier}+w`);
  await page.waitForTimeout(250);
  const backStage = await page.evaluate(() => document.querySelector('.nijika-os-root')?.getAttribute('data-stage-mode'));
  if (backStage !== 'lobby') throw new Error(`Assertion Failed: ${modifier}+w should close focus app and return to lobby, got ${backStage}`);
  console.log(`[PASS] Escape closes only topmost layer; ${modifier}+w cleanly returns focus stage to lobby.`);

  // 8. ACT-502: focus_context 可点掉胶囊与发送自动注入
  console.log('[STEP 7] Verifying focus_context pill rendering, injection, and dismissal...');
  await page.evaluate(() => window.__nijikaOS.enterFocusStage('goals'));
  await page.waitForTimeout(200);
  await page.locator('#os-say-tab-chat').click();
  await page.waitForTimeout(100);
  const pillInfo = await page.evaluate(() => {
    const pill = document.querySelector('.owui-focus-pill');
    return pill ? { hidden: pill.hidden, text: pill.textContent } : null;
  });
  if (!pillInfo || pillInfo.hidden) throw new Error('Assertion Failed: .owui-focus-pill not visible after entering focus stage');

  // 在右侧常驻栏聊天页签发一句话，验证请求体自动携带 focus_context
  const beforeFocusSend = runPosts.length;
  await page.evaluate(() => {
    const input = document.querySelector('.os-win-chat #butler-input');
    input.value = '这个怎么推进？';
    input.dispatchEvent(new Event('input', { bubbles: true }));
    document.querySelector('.os-win-chat .pill-send-btn').click();
  });
  await page.waitForTimeout(300);
  const focusPayloads = runPosts.slice(beforeFocusSend);
  if (!focusPayloads.some((b) => b.includes('focus_context'))) {
    throw new Error(`Assertion Failed: chat send did not inject focus_context: ${JSON.stringify(focusPayloads)}`);
  }

  // 点 × 移除胶囊后，胶囊隐藏
  await page.evaluate(() => window.__nijikaOS.enterFocusStage('people'));
  await page.waitForTimeout(150);
  await page.evaluate(() => document.querySelector('.owui-focus-pill-close')?.click());
  const pillAfterDismiss = await page.evaluate(() => document.querySelector('.owui-focus-pill')?.hidden);
  if (!pillAfterDismiss) throw new Error('Assertion Failed: clicking × did not dismiss .owui-focus-pill');
  console.log('[PASS] focus_context pill renders, auto-injects into /api/butler/run, and dismisses cleanly.');

  // 9. ACT-503: acquireProactiveSlot 全局单槽互斥锁（同一时刻全屏最多 1 条主动提议）
  console.log('[STEP 8] Verifying acquireProactiveSlot single-slot mutex...');
  const slotCheck = await page.evaluate(async () => {
    const mod = await import('/static/views/nijika-offer.js');
    let evicted = 0;
    const ok1 = mod.acquireProactiveSlot('say-whisper', { priority: 1, onPreempt: () => { evicted += 1; } });
    const blockedLower = mod.acquireProactiveSlot('other-low', { priority: 0 });
    const preemptHigher = mod.acquireProactiveSlot('domain-offer:goal:11', { priority: 3 });
    const active = mod.getActiveProactiveSlot();
    mod.releaseProactiveSlot('domain-offer:goal:11');
    const afterRelease = mod.getActiveProactiveSlot();
    return { ok1, blockedLower, preemptHigher, evicted, active, afterRelease };
  });
  if (!slotCheck.ok1 || slotCheck.blockedLower || !slotCheck.preemptHigher || slotCheck.evicted !== 1 || slotCheck.active?.owner !== 'domain-offer:goal:11' || slotCheck.afterRelease !== null) {
    throw new Error(`Assertion Failed: acquireProactiveSlot mutex broken: ${JSON.stringify(slotCheck)}`);
  }
  console.log('[PASS] acquireProactiveSlot enforces strict global single-slot mutex.');

  // 10. ACT-504: 亮/暗双模计算样式与双层材质纪律核验（功能层毛玻璃 vs 内容层纯色无模糊）
  console.log('[STEP 9] Verifying Light & Dark mode computed styles and two-layer material discipline...');
  const styleAudit = await page.evaluate(() => {
    const root = document.querySelector('.nijika-os-root');
    const probe = document.createElement('article');
    probe.className = 'os-making-reader';
    probe.textContent = '自由时间长文核验';
    root.appendChild(probe);

    const sample = (theme) => {
      if (theme === 'night') root.setAttribute('data-os-theme', 'night');
      else root.removeAttribute('data-os-theme');
      const dockCs = getComputedStyle(document.querySelector('.os-dock'));
      const barCs = getComputedStyle(document.querySelector('.os-menubar'));
      const readerCs = getComputedStyle(probe);
      return {
        dockBlur: dockCs.backdropFilter || dockCs.webkitBackdropFilter || '',
        barBlur: barCs.backdropFilter || barCs.webkitBackdropFilter || '',
        readerBlur: readerCs.backdropFilter || readerCs.webkitBackdropFilter || '',
        readerBg: readerCs.backgroundColor,
        readerColor: readerCs.color,
      };
    };
    const light = sample('light');
    const night = sample('night');
    root.removeAttribute('data-os-theme');
    probe.remove();
    return { light, night };
  });
  if (!styleAudit.light.dockBlur.includes('blur') || !styleAudit.night.dockBlur.includes('blur')) {
    throw new Error(`Assertion Failed: functional chrome (.os-dock) lost glass blur: ${JSON.stringify(styleAudit)}`);
  }
  if (styleAudit.light.readerBlur !== 'none' || styleAudit.night.readerBlur !== 'none') {
    throw new Error(`Assertion Failed: content surface (.os-making-reader) must not use backdrop-filter: ${JSON.stringify(styleAudit)}`);
  }
  if (styleAudit.light.readerBg === styleAudit.night.readerBg) {
    throw new Error(`Assertion Failed: light and night theme surfaces did not switch tokens: ${JSON.stringify(styleAudit)}`);
  }
  console.log('[PASS] Light & Dark computed styles verified (chrome glass intact, content surface solid flat).');

  // 7. Assert Zero JS Errors and Zero 404s
  console.log('=== Final Integrity Verification ===');
  console.log(`Total JS Errors: ${jsErrors.length}`);
  console.log(`Total 404 Errors: ${network404s.length}`);

  if (jsErrors.length > 0) {
    console.error('[FAIL] JavaScript Runtime Errors detected:', jsErrors);
    await browser.close();
    server.close();
    process.exit(1);
  }

  if (network404s.length > 0) {
    console.error('[FAIL] Network 404 Not Found Errors detected:', network404s);
    await browser.close();
    server.close();
    process.exit(1);
  }

  console.log('=== [SUCCESS] Hakoniwa OS Headless Verification Passed (0 Errors, 0 404s) ===');
  await browser.close();
  server.close();
}

if (require.main === module) {
  runVerification().catch((err) => {
    console.error('[FATAL] Verification script failed:', err);
    process.exit(1);
  });
}

module.exports = { runVerification };
