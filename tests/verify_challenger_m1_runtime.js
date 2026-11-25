#!/usr/bin/env node
/**
 * Hakoniwa OS (#/os) Milestone 1 Runtime Computed Style & Adversarial Stress Harness
 * Executed by teamwork_challenger_hako_m1_2
 */

const http = require('http');
const fs = require('fs');
const path = require('path');

let chromium;
try {
  ({ chromium } = require('playwright-core'));
} catch {
  const cachedPath = path.join(process.env.HOME || '', '.bun/install/cache/playwright-core@1.58.2@@@1');
  ({ chromium } = require(cachedPath));
}

const STATIC_DIR = path.resolve(__dirname, '../hakoniwa/static');

const MIME_TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'application/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.png': 'image/png',
  '.webp': 'image/webp',
  '.svg': 'image/svg+xml',
};

function createStaticTestServer() {
  return http.createServer((req, res) => {
    let urlPath = req.url.split('?')[0];
    if (urlPath === '/' || urlPath === '/index.html') {
      res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
      res.end(fs.readFileSync(path.join(STATIC_DIR, 'index.html')));
      return;
    }
    if (urlPath.startsWith('/api/auth/state')) {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ logged_in: true, device: 'dev' }));
      return;
    }
    if (urlPath.startsWith('/api/')) {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ ok: true, cards: [], items: [], list: [], projects: [] }));
      return;
    }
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
    res.writeHead(404, { 'Content-Type': 'text/plain' });
    res.end('Not Found');
  });
}

async function runAdversarialHarness() {
  console.log('=== Hakoniwa OS M1 Adversarial Runtime Stress Harness ===');
  const server = createStaticTestServer();
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  const port = server.address().port;
  console.log(`[INFO] Mock Server on port ${port}`);

  const chromePath = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
  const browser = await chromium.launch({
    executablePath: fs.existsSync(chromePath) ? chromePath : undefined,
    headless: true,
  });

  // Test 1: Retina 2x Mode
  console.log('\n--- Test Phase 1: High-DPI (2x Retina) Daylight & Squircle Curvature ---');
  const context2x = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    deviceScaleFactor: 2,
  });
  await context2x.addInitScript(() => {
    localStorage.setItem('hk-paradigm', 'macos-desktop');
    localStorage.setItem('hk-theme', 'light');
  });

  const page = await context2x.newPage();
  const errors = [];
  page.on('console', (msg) => { if (msg.type() === 'error') errors.push(msg.text()); });
  page.on('pageerror', (err) => errors.push(err.message));

  await page.goto(`http://127.0.0.1:${port}/#/os`, { waitUntil: 'networkidle', timeout: 10000 });
  await page.waitForSelector('.nijika-os-root', { timeout: 6000 });

  // 1.1 Verify Dock backdrop-filter and border in 2x
  const dockStyles = await page.evaluate(() => {
    const el = document.querySelector('.os-dock');
    const cs = window.getComputedStyle(el);
    return {
      backdropFilter: cs.backdropFilter || cs.webkitBackdropFilter,
      borderWidth: cs.borderWidth,
      boxShadow: cs.boxShadow,
      borderRadius: cs.borderRadius,
    };
  });
  console.log('[INFO] .os-dock styles in 2x:', dockStyles);
  if (!dockStyles.backdropFilter.includes('blur')) {
    throw new Error('FAIL: .os-dock missing blur in backdrop-filter');
  }
  if (!dockStyles.borderWidth.includes('0.5px')) {
    console.warn(`[WARN] 2x border-width is ${dockStyles.borderWidth} (expected 0.5px, depends on browser subpixel rounding)`);
  }

  // 1.2 Verify Dock Squircle Curvature
  const squircleStyles = await page.evaluate(() => {
    const el = document.querySelector('.os-dock-squircle');
    const cs = window.getComputedStyle(el);
    return {
      borderRadius: cs.borderRadius,
      boxShadow: cs.boxShadow,
      borderWidth: cs.borderWidth,
      transform: cs.transform,
    };
  });
  console.log('[INFO] .os-dock-squircle styles:', squircleStyles);
  if (!squircleStyles.borderRadius || squircleStyles.borderRadius === '0px') {
    throw new Error('FAIL: .os-dock-squircle border-radius is 0');
  }

  // 1.3 Open Studio Window and Verify Liquid Frost Acrylic
  await page.locator('[data-dock-id="studio"]').click();
  await page.waitForTimeout(200);
  const winStyles = await page.evaluate(() => {
    const el = document.querySelector('.os-window[data-win-id="studio"]');
    const cs = window.getComputedStyle(el);
    return {
      color: cs.color,
      backdropFilter: cs.backdropFilter || cs.webkitBackdropFilter,
      boxShadow: cs.boxShadow,
      borderRadius: cs.borderRadius,
    };
  });
  console.log('[INFO] .os-window studio light styles:', winStyles);
  if (!winStyles.backdropFilter.includes('blur')) {
    throw new Error('FAIL: .os-window missing blur in backdrop-filter');
  }
  // Light mode color should be #18181B -> rgb(24, 24, 27)
  if (!winStyles.color.includes('24, 24, 27') && !winStyles.color.includes('24,24,27')) {
    throw new Error(`FAIL: .os-window light mode text color expected dark rgb(24, 24, 27), got: ${winStyles.color}`);
  }

  // Test Phase 2: Night Theme Dynamic Switching
  console.log('\n--- Test Phase 2: Dynamic Night Theme Switching & Contrast Integrity ---');
  await page.evaluate(() => {
    const root = document.querySelector('.nijika-os-root');
    root.setAttribute('data-os-theme', 'night');
  });
  await page.waitForTimeout(100);

  const nightWinStyles = await page.evaluate(() => {
    const el = document.querySelector('.os-window[data-win-id="studio"]');
    const cs = window.getComputedStyle(el);
    return {
      color: cs.color,
      borderColor: cs.borderColor,
      boxShadow: cs.boxShadow,
    };
  });
  console.log('[INFO] .os-window studio night styles:', nightWinStyles);
  // Night mode color should be warm cream #F6E7D2 -> rgb(246, 231, 210)
  if (!nightWinStyles.color.includes('246, 231, 210') && !nightWinStyles.color.includes('246,231,210')) {
    throw new Error(`FAIL: .os-window night mode text color expected rgb(246, 231, 210), got: ${nightWinStyles.color}`);
  }

  const nightDockStyles = await page.evaluate(() => {
    const el = document.querySelector('.os-dock');
    const cs = window.getComputedStyle(el);
    return {
      borderColor: cs.borderColor,
      boxShadow: cs.boxShadow,
    };
  });
  console.log('[INFO] .os-dock night styles:', nightDockStyles);
  // Border color in night mode should be amber rgba(255, 196, 112, ...) -> rgb(255, 196, 112)
  if (!nightDockStyles.borderColor.includes('255, 196, 112') && !nightDockStyles.borderColor.includes('255,196,112')) {
    throw new Error(`FAIL: .os-dock night border color expected amber, got: ${nightDockStyles.borderColor}`);
  }

  // Test Phase 3: Physical Skeuomorphic Components in DOM
  console.log('\n--- Test Phase 3: Physical Skeuomorphic State Machine Validation ---');
  const stampTestResults = await page.evaluate(() => {
    // Inject a test card with physical stamp and airmail trim into studio body
    const win = document.querySelector('.os-window[data-win-id="studio"] .os-win-body');
    console.log('[DEBUG] win:', Boolean(win));
    const testCard = document.createElement('div');
    testCard.className = 'os-decide-card';
    testCard.id = 'adversarial-test-card';
    testCard.innerHTML = `
      <div class="os-airmail-trim"></div>
      <div class="os-postmark-seal">CONFIRMED</div>
      <div class="os-card-physical-stamp">SLAPPED</div>
      <div class="os-ticket-stub"><span class="os-ticket-stub-icon">✂</span><span>001</span></div>
    `;
    if (win) {
      win.appendChild(testCard);
    } else {
      document.querySelector('.nijika-os-root').appendChild(testCard);
    }

    const stamp = testCard.querySelector('.os-card-physical-stamp');
    const defaultOpacity = window.getComputedStyle(stamp).opacity;

    // Test 'stamped' state
    testCard.setAttribute('data-phys-state', 'stamped');
    const stampMatches = stamp.matches('.os-decide-card[data-phys-state="stamped"] .os-card-physical-stamp');
    const csStamped = window.getComputedStyle(stamp);
    const stampedColor = csStamped.color;
    const stampedAnim = csStamped.animationName;

    // Test 'folded' state
    testCard.setAttribute('data-phys-state', 'folded');
    const csFolded = window.getComputedStyle(stamp);
    const foldedOpacity = csFolded.opacity;
    const foldedColor = csFolded.color;

    // Test 'clipped' state
    testCard.setAttribute('data-phys-state', 'clipped');
    const csClipped = window.getComputedStyle(stamp);
    const clippedOpacity = csClipped.opacity;
    const clippedColor = csClipped.color;

    // Test airmail trim
    const airmail = testCard.querySelector('.os-airmail-trim');
    const airmailHeight = window.getComputedStyle(airmail).height;

    // Test postmark seal
    const seal = testCard.querySelector('.os-postmark-seal');
    const sealTextTransform = window.getComputedStyle(seal).textTransform;

    // Find all matching CSS rules in document.styleSheets
    const matchingRules = [];
    for (const sheet of document.styleSheets) {
      try {
        for (const rule of sheet.cssRules) {
          if (rule.selectorText && stamp.matches(rule.selectorText)) {
            matchingRules.push({
              selector: rule.selectorText,
              cssText: rule.cssText.slice(0, 150)
            });
          }
        }
      } catch (e) {}
    }

    return {
      matchingRules,
      winFound: Boolean(win),
      stampMatches,
      stampedAnim,
      defaultOpacity,
      stampedColor,
      foldedOpacity,
      foldedColor,
      clippedOpacity,
      clippedColor,
      airmailHeight,
      sealTextTransform,
    };
  });
  console.log('[INFO] Stamp test results:', stampTestResults);
  if (parseFloat(stampTestResults.defaultOpacity) > 0.05) {
    throw new Error(`FAIL: default stamp opacity expected 0, got: ${stampTestResults.defaultOpacity}`);
  }
  if (stampTestResults.stampedAnim !== 'osStampSlam') {
    throw new Error(`FAIL: stamped state animation expected 'osStampSlam', got: ${stampTestResults.stampedAnim}`);
  }
  if (stampTestResults.foldedOpacity !== '1') {
    throw new Error(`FAIL: folded state opacity expected 1, got: ${stampTestResults.foldedOpacity}`);
  }
  if (stampTestResults.clippedOpacity !== '1') {
    throw new Error(`FAIL: clipped state opacity expected 1, got: ${stampTestResults.clippedOpacity}`);
  }
  if (stampTestResults.sealTextTransform !== 'uppercase') {
    throw new Error(`FAIL: postmark seal text-transform expected uppercase, got: ${stampTestResults.sealTextTransform}`);
  }
  if (stampTestResults.airmailHeight !== '4px') {
    throw new Error(`FAIL: airmail trim height expected 4px, got: ${stampTestResults.airmailHeight}`);
  }

  await context2x.close();

  // Test Phase 4: Standard DPI 1x Media Query Fallback
  console.log('\n--- Test Phase 4: Standard DPI (1x) Media Query Fallback Defense ---');
  const context1x = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    deviceScaleFactor: 1, // 1x standard display
  });
  await context1x.addInitScript(() => {
    localStorage.setItem('hk-paradigm', 'macos-desktop');
  });

  const page1x = await context1x.newPage();
  await page1x.goto(`http://127.0.0.1:${port}/#/os`, { waitUntil: 'networkidle', timeout: 10000 });
  await page1x.waitForSelector('.os-dock', { timeout: 6000 });

  const dockBorder1x = await page1x.evaluate(() => {
    const el = document.querySelector('.os-dock');
    return window.getComputedStyle(el).borderWidth;
  });
  console.log('[INFO] .os-dock border-width in 1x display:', dockBorder1x);
  if (dockBorder1x !== '1px') {
    throw new Error(`FAIL: In 1x standard display, .os-dock border-width expected 1px fallback, got: ${dockBorder1x}`);
  }

  await context1x.close();
  await browser.close();
  server.close();

  if (errors.length > 0) {
    throw new Error(`FAIL: Encountered runtime page errors:\n${errors.join('\n')}`);
  }

  console.log('\n=== [ALL ADVERSARIAL RUNTIME CHECKS PASSED] ===');
}

runAdversarialHarness().catch((err) => {
  console.error('[FATAL] Adversarial harness failed:', err);
  process.exit(1);
});
