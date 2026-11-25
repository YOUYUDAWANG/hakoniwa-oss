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
const chromePath = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';

function createStaticTestServer() {
  return http.createServer((req, res) => {
    let urlPath = req.url.split('?')[0];

    if (urlPath === '/' || urlPath === '/test_m1.html') {
      res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
      res.end(`<!DOCTYPE html>
<html>
<head>
  <meta charset="utf-8">
  <link rel="stylesheet" href="/static/app.css">
</head>
<body class="is-os-mode">
  <div class="nijika-os-root" id="root-light" data-os-theme="light">
    <div class="os-dock" id="dock-el">
      <div class="os-dock-item" id="dock-item-el">
        <div class="os-dock-squircle" id="dock-sq-el">
          <svg viewBox="0 0 24 24"><path d="M4 4h16v16H4z"/></svg>
        </div>
      </div>
    </div>

    <div class="os-lp-squircle" id="lp-sq-el"></div>
    <div class="os-win-icon-badge" id="win-badge-el"></div>
    <div class="os-cat-squircle" id="cat-sq-el"></div>
    <div class="os-project-badge" id="proj-badge-el">A</div>
    <div class="os-person-avatar" id="avatar-sq-el">U</div>

    <div class="os-window" id="win-el">
      <div class="os-window-header"></div>
    </div>
    <div class="os-window is-focused" id="win-focused-el"></div>

    <div class="os-card" id="card-el"></div>
    <div class="os-studio-card" id="studio-card-el"></div>

    <div class="os-decide-card" id="decide-card-stamped" data-phys-state="stamped">
      <div class="os-card-physical-stamp" id="stamp-stamped">STAMP</div>
    </div>
    <div class="os-decide-card" id="decide-card-folded" data-phys-state="folded">
      <div class="os-card-physical-stamp" id="stamp-folded">FOLD</div>
    </div>
    <div class="os-decide-card" id="decide-card-clipped" data-phys-state="clipped">
      <div class="os-card-physical-stamp" id="stamp-clipped">CLIP</div>
    </div>

    <div class="os-airmail-trim" id="airmail-el"></div>
    <div class="os-postmark-seal" id="postmark-el">APPROVED</div>
    <div class="os-ticket-stub" id="ticket-stub-el">
      <span class="os-ticket-stub-icon" id="stub-icon-el">✂</span>
    </div>
    <div class="os-washi-tape" id="washi-el"></div>
    <div class="os-sticky-torn-edge" id="torn-edge-el"></div>
    <div class="os-pulse-ring-card" id="pulse-card-el">
      <div class="os-amber-ring" id="amber-ring-el"></div>
    </div>
  </div>

  <div class="nijika-os-root" id="root-night" data-os-theme="night">
    <div class="os-dock" id="dock-night-el">
      <div class="os-dock-item">
        <div class="os-dock-squircle" id="dock-sq-night-el"></div>
      </div>
    </div>
    <div class="os-window" id="win-night-el"></div>
    <div class="os-win-icon-badge" id="win-badge-night-el"></div>
    <div class="os-cat-squircle" id="cat-sq-night-el"></div>
    <div class="os-decide-card" data-phys-state="stamped">
      <div class="os-card-physical-stamp" id="stamp-night-stamped">STAMP</div>
    </div>
    <div class="os-postmark-seal" id="postmark-night-el">NIGHT</div>
  </div>
</body>
</html>`);
      return;
    }

    if (urlPath.startsWith('/static/')) {
      urlPath = urlPath.replace('/static/', '');
    }
    const filePath = path.join(STATIC_DIR, urlPath);
    if (fs.existsSync(filePath) && fs.statSync(filePath).isFile()) {
      res.writeHead(200, { 'Content-Type': 'text/css; charset=utf-8' });
      res.end(fs.readFileSync(filePath));
      return;
    }

    res.writeHead(404, { 'Content-Type': 'text/plain' });
    res.end('Not Found');
  });
}

async function runAdversarialChallenge() {
  console.log('=== Milestone 1 Empirical Adversarial Challenge Starting ===');
  const server = createStaticTestServer();
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  const port = server.address().port;

  const browser = await chromium.launch({
    executablePath: fs.existsSync(chromePath) ? chromePath : undefined,
    headless: true,
  });

  const findings = [];
  const testResults = [];

  function record(title, passed, detail) {
    testResults.push({ title, passed, detail });
    const tag = passed ? '[PASS]' : '[FAIL]';
    console.log(`${tag} ${title}: ${detail}`);
    if (!passed) {
      findings.push({ title, detail });
    }
  }

  try {
    // =========================================================================
    // Challenge 1: Retina 2x Mode (deviceScaleFactor = 2.0)
    // =========================================================================
    console.log('\n--- Challenge 1: Retina 2x Environment ---');
    const retinaCtx = await browser.newContext({
      viewport: { width: 1440, height: 900 },
      deviceScaleFactor: 2.0,
    });
    const retinaPage = await retinaCtx.newPage();
    await retinaPage.goto(`http://127.0.0.1:${port}/test_m1.html`, { waitUntil: 'networkidle' });

    // Helper: inspect CSSOM rule properties
    const cssomInspect = await retinaPage.evaluate(() => {
      const inspect = {};
      for (const sheet of document.styleSheets) {
        try {
          for (const rule of sheet.cssRules) {
            if (rule.selectorText) {
              const sel = rule.selectorText;
              if (['.os-dock-squircle', '.os-lp-squircle', '.os-win-icon-badge', '.os-cat-squircle', '.os-project-badge', '.os-person-avatar', '.os-window'].includes(sel)) {
                inspect[sel] = {
                  borderRadius: rule.style.borderRadius,
                  border: rule.style.border,
                  borderWidth: rule.style.borderWidth,
                  boxShadow: rule.style.boxShadow,
                  transform: rule.style.transform,
                  backfaceVisibility: rule.style.backfaceVisibility,
                  backdropFilter: rule.style.backdropFilter || rule.style.webkitBackdropFilter,
                };
              }
            }
          }
        } catch(e) {}
      }
      return inspect;
    });

    // 1.1 CSSOM Rule Verification for Continuous Curvature & 0.5px Border
    record(
      'CSSOM: .os-dock-squircle uses Apple 22.5% continuous curvature',
      cssomInspect['.os-dock-squircle']?.borderRadius === '22.5%',
      `borderRadius: ${cssomInspect['.os-dock-squircle']?.borderRadius}`
    );

    record(
      'CSSOM: .os-dock-squircle defines 0.5px hairline border',
      cssomInspect['.os-dock-squircle']?.borderWidth === '0.5px' || cssomInspect['.os-dock-squircle']?.border.includes('0.5px'),
      `border: ${cssomInspect['.os-dock-squircle']?.border}`
    );

    record(
      'CSSOM: .os-lp-squircle uses Apple 22.5% continuous curvature',
      cssomInspect['.os-lp-squircle']?.borderRadius === '22.5%',
      `borderRadius: ${cssomInspect['.os-lp-squircle']?.borderRadius}`
    );

    record(
      'CSSOM: .os-project-badge uses Apple 22.5% continuous curvature',
      cssomInspect['.os-project-badge']?.borderRadius === '22.5%',
      `borderRadius: ${cssomInspect['.os-project-badge']?.borderRadius}`
    );

    record(
      'CSSOM: .os-person-avatar uses Apple 22.5% continuous curvature',
      cssomInspect['.os-person-avatar']?.borderRadius === '22.5%',
      `borderRadius: ${cssomInspect['.os-person-avatar']?.borderRadius}`
    );

    record(
      'CSSOM: .os-win-icon-badge defines 20x20 squircle micro-badge with 6px radius',
      cssomInspect['.os-win-icon-badge']?.borderRadius === '6px',
      `borderRadius: ${cssomInspect['.os-win-icon-badge']?.borderRadius}`
    );

    record(
      'CSSOM: .os-cat-squircle defines 26x26 squircle micro-badge with 7px radius',
      cssomInspect['.os-cat-squircle']?.borderRadius === '7px',
      `borderRadius: ${cssomInspect['.os-cat-squircle']?.borderRadius}`
    );

    // 1.2 Computed Styles on Rendered DOM
    const sqDock = await retinaPage.evaluate(() => {
      const el = document.getElementById('dock-sq-el');
      const cs = window.getComputedStyle(el);
      return {
        borderRadius: cs.borderRadius,
        boxShadow: cs.boxShadow,
        transform: cs.transform,
        backfaceVisibility: cs.backfaceVisibility,
      };
    });

    record(
      'Computed: .os-dock-squircle computed borderRadius is 22.5%',
      sqDock.borderRadius === '22.5%',
      `got ${sqDock.borderRadius}`
    );

    record(
      'Computed: .os-dock-squircle GPU hardware acceleration active',
      sqDock.backfaceVisibility === 'hidden' && sqDock.transform !== 'none',
      `transform: ${sqDock.transform}, backfaceVisibility: ${sqDock.backfaceVisibility}`
    );

    record(
      'Computed: .os-dock-squircle double specular ridge light',
      sqDock.boxShadow.includes('inset'),
      `boxShadow: ${sqDock.boxShadow}`
    );

    // 1.3 Check .os-window acrylic glass styling
    const winProps = await retinaPage.evaluate(() => {
      const el = document.getElementById('win-el');
      const cs = window.getComputedStyle(el);
      return {
        backdropFilter: cs.backdropFilter || cs.webkitBackdropFilter,
        borderWidth: cs.borderWidth,
        borderRadius: cs.borderRadius,
        boxShadow: cs.boxShadow,
      };
    });

    record(
      'Window .os-window pure white acrylic backdrop-filter',
      Boolean(winProps.backdropFilter && winProps.backdropFilter.includes('blur')),
      `backdropFilter: ${winProps.backdropFilter}`
    );

    record(
      'Window .os-window dual specular ridge highlight',
      winProps.boxShadow.includes('inset'),
      `boxShadow: ${winProps.boxShadow}`
    );

    // 1.4 Check Physical Skeuomorphic Classes
    const stampProps = await retinaPage.evaluate(() => {
      const stamped = window.getComputedStyle(document.getElementById('stamp-stamped'));
      const folded = window.getComputedStyle(document.getElementById('stamp-folded'));
      const clipped = window.getComputedStyle(document.getElementById('stamp-clipped'));
      return {
        stampedColor: stamped.color,
        stampedBorder: stamped.border,
        stampedTransform: stamped.transform,
        stampedAnimation: stamped.animationName,
        foldedColor: folded.color,
        clippedColor: clipped.color,
      };
    });

    record(
      'Physical Stamp .os-card-physical-stamp stamped state machine',
      stampProps.stampedColor.includes('220, 38, 38') || stampProps.stampedColor.includes('rgb(220, 38, 38)'),
      `stampedColor: ${stampProps.stampedColor}`
    );

    record(
      'Physical Stamp stamped slam animation defined',
      stampProps.stampedAnimation.includes('osStampSlam'),
      `animation: ${stampProps.stampedAnimation}`
    );

    // Airmail trim
    const airmailProps = await retinaPage.evaluate(() => {
      const el = document.getElementById('airmail-el');
      const cs = window.getComputedStyle(el);
      return {
        height: cs.height,
        backgroundImage: cs.backgroundImage,
        borderRadius: cs.borderRadius,
      };
    });

    record(
      'Airmail trim .os-airmail-trim styling & gradient',
      airmailProps.height === '4px' && airmailProps.backgroundImage.includes('repeating-linear-gradient'),
      `height: ${airmailProps.height}, backgroundImage: ${airmailProps.backgroundImage}`
    );

    // Postmark seal
    const postmarkProps = await retinaPage.evaluate(() => {
      const el = document.getElementById('postmark-el');
      const cs = window.getComputedStyle(el);
      return {
        textTransform: cs.textTransform,
        borderStyle: cs.borderTopStyle,
        borderRadius: cs.borderRadius,
        transform: cs.transform,
      };
    });

    record(
      'Postmark seal .os-postmark-seal styling & rotation',
      postmarkProps.textTransform === 'uppercase' && postmarkProps.borderStyle === 'dashed' && postmarkProps.transform !== 'none',
      `textTransform: ${postmarkProps.textTransform}, borderStyle: ${postmarkProps.borderStyle}, transform: ${postmarkProps.transform}`
    );

    // Ticket stub icon compatibility (.os-ticket-stub-icon)
    const stubProps = await retinaPage.evaluate(() => {
      const stub = window.getComputedStyle(document.getElementById('ticket-stub-el'));
      const icon = window.getComputedStyle(document.getElementById('stub-icon-el'));
      return {
        stubBorderLeft: stub.borderLeftStyle,
        stubBackdrop: stub.backdropFilter || stub.webkitBackdropFilter,
        iconDisplay: icon.display,
      };
    });

    record(
      'Ticket stub .os-ticket-stub & .os-ticket-stub-icon styling',
      stubProps.stubBorderLeft === 'dashed' && stubProps.iconDisplay.includes('flex'),
      `stubBorderLeft: ${stubProps.stubBorderLeft}, iconDisplay: ${stubProps.iconDisplay}`
    );

    // 1.5 Night Theme Token Contrast
    const nightProps = await retinaPage.evaluate(() => {
      const dockNight = window.getComputedStyle(document.getElementById('dock-night-el'));
      const winNight = window.getComputedStyle(document.getElementById('win-night-el'));
      const stampNight = window.getComputedStyle(document.getElementById('stamp-night-stamped'));
      return {
        dockBorderColor: dockNight.borderColor,
        dockShadow: dockNight.boxShadow,
        winBorderColor: winNight.borderColor,
        stampColor: stampNight.color,
      };
    });

    record(
      'Night Mode .os-dock amber smoked glass border & highlights',
      nightProps.dockBorderColor.includes('255, 196, 112') || nightProps.dockBorderColor.includes('rgba(255, 196, 112'),
      `dockBorderColor: ${nightProps.dockBorderColor}`
    );

    record(
      'Night Mode .os-window amber border color',
      nightProps.winBorderColor.includes('255, 200, 122') || nightProps.winBorderColor.includes('rgba(255, 200, 122'),
      `winBorderColor: ${nightProps.winBorderColor}`
    );

    await retinaCtx.close();

    // =========================================================================
    // Challenge 2: Standard 1x Low-DPI Mode (deviceScaleFactor = 1.0)
    // =========================================================================
    console.log('\n--- Challenge 2: Standard 1x Display Fallback ---');
    const stdCtx = await browser.newContext({
      viewport: { width: 1440, height: 900 },
      deviceScaleFactor: 1.0,
    });
    const stdPage = await stdCtx.newPage();
    await stdPage.goto(`http://127.0.0.1:${port}/test_m1.html`, { waitUntil: 'networkidle' });

    const stdBorderMatches = await stdPage.evaluate(() => {
      const mq = window.matchMedia('(-webkit-max-device-pixel-ratio: 1.5), (max-resolution: 144dpi)');
      const getBw = (id) => window.getComputedStyle(document.getElementById(id)).borderWidth;
      return {
        mediaMatches: mq.matches,
        dock: getBw('dock-el'),
        dockSq: getBw('dock-sq-el'),
        lpSq: getBw('lp-sq-el'),
        winBadge: getBw('win-badge-el'),
        catSq: getBw('cat-sq-el'),
        win: getBw('win-el'),
        card: getBw('card-el'),
        studioCard: getBw('studio-card-el'),
      };
    });

    record(
      'Standard 1x Display media query matches in browser',
      stdBorderMatches.mediaMatches === true,
      `window.matchMedia matches: ${stdBorderMatches.mediaMatches}`
    );

    record(
      'Standard 1x Display border-width graceful degradation to 1px (dock)',
      stdBorderMatches.dock === '1px',
      `Expected 1px on 1x display, got ${stdBorderMatches.dock}`
    );

    record(
      'Standard 1x Display border-width graceful degradation to 1px (dock-sq)',
      stdBorderMatches.dockSq === '1px',
      `Expected 1px on 1x display, got ${stdBorderMatches.dockSq}`
    );

    record(
      'Standard 1x Display border-width graceful degradation to 1px (window)',
      stdBorderMatches.win === '1px',
      `Expected 1px on 1x display, got ${stdBorderMatches.win}`
    );

    record(
      'Standard 1x Display border-width graceful degradation to 1px (card)',
      stdBorderMatches.card === '1px',
      `Expected 1px on 1x display, got ${stdBorderMatches.card}`
    );

    await stdCtx.close();

    // =========================================================================
    // Challenge 3: CSS Variable Fallback Resilience
    // =========================================================================
    console.log('\n--- Challenge 3: CSS Variable Fallback Resilience ---');
    const varCtx = await browser.newContext({
      viewport: { width: 1440, height: 900 },
      deviceScaleFactor: 2.0,
    });
    const varPage = await varCtx.newPage();
    await varPage.goto(`http://127.0.0.1:${port}/test_m1.html`, { waitUntil: 'networkidle' });

    // Verify when --sq-bg, --badge-bg, --cat-bg are undefined, elements render with default linear gradients
    const varFallbacks = await varPage.evaluate(() => {
      const sq = document.getElementById('dock-sq-el');
      const badge = document.getElementById('win-badge-el');
      const cat = document.getElementById('cat-sq-el');

      const sqBg = window.getComputedStyle(sq).backgroundImage;
      const badgeBg = window.getComputedStyle(badge).backgroundImage;
      const catBg = window.getComputedStyle(cat).backgroundImage;

      return {
        sqHasGradient: sqBg.includes('gradient'),
        badgeHasGradient: badgeBg.includes('gradient'),
        catHasGradient: catBg.includes('gradient'),
        sqBg,
        badgeBg,
        catBg,
      };
    });

    record(
      'CSS Variable --sq-bg fallback to linear-gradient',
      varFallbacks.sqHasGradient,
      `sqBg: ${varFallbacks.sqBg}`
    );

    record(
      'CSS Variable --badge-bg fallback to linear-gradient',
      varFallbacks.badgeHasGradient,
      `badgeBg: ${varFallbacks.badgeBg}`
    );

    record(
      'CSS Variable --cat-bg fallback to linear-gradient',
      varFallbacks.catHasGradient,
      `catBg: ${varFallbacks.catBg}`
    );

    await varCtx.close();

  } finally {
    await browser.close();
    server.close();
  }

  console.log('\n======================================================');
  console.log(`Milestone 1 Adversarial Challenge Summary:`);
  console.log(`Total Assertions: ${testResults.length}`);
  console.log(`Passed: ${testResults.filter((t) => t.passed).length}`);
  console.log(`Failed: ${findings.length}`);
  console.log('======================================================\n');

  if (findings.length > 0) {
    console.error('FAILURES DETECTED:');
    findings.forEach((f) => console.error(`- ${f.title}: ${f.detail}`));
    process.exit(1);
  } else {
    console.log('ALL ADVERSARIAL STRESS TESTS EMPIRICALLY PASSED!');
    process.exit(0);
  }
}

runAdversarialChallenge().catch((err) => {
  console.error('[FATAL]', err);
  process.exit(1);
});
