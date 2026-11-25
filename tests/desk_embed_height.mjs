// 主页 desk 小组件按内容高度显示，上限 70vh；自留地全页仍铺满画框。
// 用法：node tests/desk_embed_height.mjs
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const SHOTS = '/tmp/desk-embed-height';

const NAMES = ['收纳盒', '游戏卡', '贴纸', '杯子', '耳机', '帆布袋', '台灯'];
const PRICES = [3000, 4500, 800, 2200, 7000, 1500, 3000];
const WRAP_SUFFIX = '春季限定联名帆布托特包米白色大号内袋可拆附赠整张贴纸和替换肩带以及备用扣具';
const WRAP_NAMES = NAMES.map((name) => `${name}${WRAP_SUFFIX}`);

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
  throw new Error('找不到 playwright-core，没法在浏览器里量主页小组件高度');
}

function rowsHtml(count, names = null) {
  const labels = names
    || (count === NAMES.length ? NAMES : Array.from({ length: count }, (_, i) => `商品${i + 1}`));
  const prices = count === NAMES.length && !names
    ? PRICES
    : Array.from({ length: labels.length }, () => 100);
  return labels.map((name, i) => (
    `<li data-row="${name}"><span class="name">${name}</span><span>${(prices[i] || 100).toLocaleString('en-US')}</span></li>`
  )).join('');
}

const STYLE_ROW = '备用电池';
const HIDDEN_ROW = '备用绳';
const DETAILS_ROW = '备用袋';

function revealDocument() {
  const always = NAMES.slice(0, 2);
  const byClass = NAMES.slice(2);
  const row = (name) => (
    `<li data-row="${name}"><span class="name">${name}</span><span>100</span></li>`
  );
  return `<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><style>
    html,body{height:100%;margin:0}
    main{height:100%;overflow:auto}
    ul{list-style:none;margin:8px 0;padding:0}
    li{display:flex;justify-content:space-between;gap:12px;align-items:center;min-height:44px;border-bottom:1px solid rgba(255,248,238,.18)}
    li .name{flex:1;min-width:0}
    h1{margin:0 0 8px}
    .by-class{display:none}
    main.is-open .by-class{display:block}
    .total{margin:12px 0 0;font-size:22px;font-weight:750}
  </style></head><body><main id="shell">
    <h1>代买清单</h1>
    <ul>${always.map(row).join('')}</ul>
    <ul class="by-class">${byClass.map(row).join('')}</ul>
    <ul id="by-style" style="display:none">${row(STYLE_ROW)}</ul>
    <ul id="by-hidden" hidden>${row(HIDDEN_ROW)}</ul>
    <details id="by-details"><summary>还有一件</summary><ul>${row(DETAILS_ROW)}</ul></details>
    <p class="total" data-total="1">合计 22,000</p>
  </main></body></html>`;
}

function listDocument(count, { shell = false, names = null } = {}) {
  const total = count === NAMES.length ? '22,000' : (count * 100).toLocaleString('en-US');
  const shellCss = shell
    ? 'html,body{height:100%;margin:0}main{height:100%;overflow:auto}'
    : '';
  const body = `<h1>代买清单</h1><ul>${rowsHtml(count, names)}</ul><p class="total" data-total="1">合计 ${total}</p>`;
  return `<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><style>
    ${shellCss}
    ul{list-style:none;margin:8px 0;padding:0}
    li{display:flex;justify-content:space-between;gap:12px;align-items:center;min-height:44px;border-bottom:1px solid rgba(255,248,238,.18)}
    li .name{flex:1;min-width:0}
    h1{margin:0 0 8px}
    .total{margin:12px 0 0;font-size:22px;font-weight:750}
  </style></head><body>${shell ? `<main>${body}</main>` : body}</body></html>`;
}

const FULL_HTML = `<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"></head><body>
  <p data-full="1">自留地全页这一行不该把画框收成内容高度。</p>
</body></html>`;

function creation(slug, html, placement) {
  return {
    id: slug,
    slug,
    title: slug === 'full-note' ? '一行备忘' : '代买清单',
    kind: 'mini_tool',
    placement,
    version: 1,
    seen_at: '2026-11-14T00:00:00Z',
    user_heart: 0,
    nijika_words: '',
    is_sample: false,
    code_html: html,
  };
}

const FIXTURES = {
  list: [creation('desk-list', listDocument(7), 'desk')],
  shell: [creation('desk-shell', listDocument(7, { shell: true }), 'desk')],
  reveal: [creation('desk-reveal', revealDocument(), 'desk')],
  tall: [creation('desk-tall', listDocument(30), 'desk')],
  wrap: [creation('desk-wrap', listDocument(7, { names: WRAP_NAMES }), 'desk')],
  full: [creation('full-note', FULL_HTML, 'library')],
};

let mode = 'list';

const HARNESS = `<!doctype html>
<meta charset="utf-8">
<link rel="stylesheet" href="/static/space/space.css">
<link rel="stylesheet" href="/static/space/space-clear.css">
<div class="hk-space-root" data-posture="desk"><main class="sp-stage-main" id="stage"></main></div>
<script type="module">
  const mode = new URLSearchParams(location.search).get('mode') || 'list';
  const root = document.querySelector('.hk-space-root');
  const stage = document.querySelector('#stage');
  try {
    if (mode === 'full') {
      root.dataset.posture = 'sanctuary';
      const { createSanctuaryView } = await import('/static/space/sanctuary-view.js');
      const view = createSanctuaryView({ initialSlug: 'full-note', embedded: false, companionPulse: {} });
      stage.append(view.root);
    } else {
      const { createDeskView } = await import('/static/space/desk-view.js');
      const view = createDeskView({ deskState: {}, companionPulse: {} });
      stage.append(view.root);
    }
    document.documentElement.dataset.ready = '1';
  } catch (err) {
    document.documentElement.dataset.bootError = String(err && (err.stack || err));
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
};

const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1');
  if (url.pathname === '/harness') {
    mode = url.searchParams.get('mode') || 'list';
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(HARNESS);
    return;
  }
  if (url.pathname.startsWith('/api/sanctuary/creations')) {
    const items = FIXTURES[mode] || [];
    res.writeHead(200, { 'content-type': 'application/json; charset=utf-8' });
    const detail = url.pathname.match(/^\/api\/sanctuary\/creations\/([^/]+)$/);
    if (detail) {
      const found = items.find((item) => item.slug === decodeURIComponent(detail[1]) || String(item.id) === decodeURIComponent(detail[1]));
      res.end(JSON.stringify(found || {}));
      return;
    }
    if (url.pathname.endsWith('/kv')) {
      res.end(JSON.stringify({ data: {} }));
      return;
    }
    if (url.pathname === '/api/sanctuary/creations') {
      res.end(JSON.stringify(items));
      return;
    }
    res.end(JSON.stringify({ ok: true }));
    return;
  }
  if (url.pathname.startsWith('/api/')) {
    res.writeHead(200, { 'content-type': 'application/json; charset=utf-8' });
    res.end('{}');
    return;
  }
  let file = null;
  if (url.pathname.startsWith('/static/')) file = safeFile(STATIC, url.pathname.slice('/static/'.length));
  if (!file || !fs.existsSync(file) || !fs.statSync(file).isFile()) {
    res.writeHead(404); res.end(); return;
  }
  res.writeHead(200, { 'content-type': TYPES[path.extname(file)] || 'application/octet-stream' });
  res.end(fs.readFileSync(file));
});

function childFrame(page) {
  const frames = page.frames().filter((frame) => frame !== page.mainFrame());
  assert.equal(frames.length, 1, `页面里应该只有一个画框，现在有 ${frames.length}`);
  return frames[0];
}

async function openMode(page, name, viewport) {
  await page.setViewportSize(viewport);
  await page.goto(`http://127.0.0.1:${server.address().port}/harness?mode=${name}`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.ready || document.documentElement.dataset.bootError, null, { timeout: 15000 });
  const bootError = await page.evaluate(() => document.documentElement.dataset.bootError || '');
  assert.equal(bootError, '', bootError);
  await page.locator('iframe').first().waitFor({ timeout: 8000 });
  await page.waitForFunction(() => {
    const frame = document.querySelector('iframe');
    return frame && frame.getBoundingClientRect().height > 40;
  }, null, { timeout: 8000 });
}

async function readEmbed(page) {
  const frame = childFrame(page);
  await frame.locator('[data-total]').waitFor({ timeout: 8000 });
  // iframe 的默认高度是 150。内容高度还没写上 inline style 时，连续两帧都是 150 不能当成已经稳住。
  let prev = -1;
  let height = 0;
  let stable = 0;
  for (let i = 0; i < 50; i += 1) {
    const sample = await page.locator('.is-embedded-creation iframe').evaluate((el) => ({
      height: Math.round(el.getBoundingClientRect().height),
      inline: el.style.height,
    }));
    height = sample.height;
    if (sample.inline && height > 120 && height === prev) stable += 1;
    else stable = 0;
    prev = height;
    if (stable >= 2) break;
    await page.waitForTimeout(40);
  }
  for (let i = 0; i < 20; i += 1) {
    const innerH = await frame.evaluate(() => document.documentElement.clientHeight);
    if (Math.abs(innerH - height) <= 4) break;
    await page.waitForTimeout(40);
  }
  const inner = await frame.evaluate(() => {
    const view = document.documentElement.clientHeight;
    const rows = [...document.querySelectorAll('[data-row]')].map((el) => {
      const r = el.getBoundingClientRect();
      return { name: el.getAttribute('data-row'), top: r.top, bottom: r.bottom, text: el.innerText };
    });
    const totalEl = document.querySelector('[data-total]');
    const t = totalEl.getBoundingClientRect();
    const scrolling = [...document.querySelectorAll('html, body, main')].filter((el) => el.scrollHeight > el.clientHeight + 2)
      .map((el) => ({ tag: el.tagName, scrollH: el.scrollHeight, clientH: el.clientHeight }));
    return {
      view,
      scrollH: document.documentElement.scrollHeight,
      rows,
      total: { text: totalEl.innerText, top: t.top, bottom: t.bottom },
      scrolling,
      fit: Boolean(document.querySelector('script[data-hakoniwa-embed-fit]')),
    };
  });
  const host = await page.locator('.is-embedded-creation').evaluate((el) => {
    const wrap = el.querySelector('.sp-sanc-frame-wrap');
    return {
      h: Math.round(el.getBoundingClientRect().height),
      maxH: getComputedStyle(el).maxHeight,
      wrapMin: getComputedStyle(wrap).minHeight,
      scrollH: el.scrollHeight,
      clientH: el.clientHeight,
      embedded: el.classList.contains('is-embedded-creation'),
    };
  });
  const box = await page.locator('.is-embedded-creation iframe').boundingBox();
  const desk = await page.evaluate(() => {
    const el = document.querySelector('.sp-desk-posture');
    return { scrollH: el.scrollHeight, clientH: el.clientHeight, top: el.scrollTop };
  });
  return { inner, host, box, desk, height };
}

async function revealState(page) {
  const frame = childFrame(page);
  const inner = await frame.evaluate(() => {
    const view = document.documentElement.clientHeight;
    const rows = [...document.querySelectorAll('[data-row]')].map((el) => {
      const r = el.getBoundingClientRect();
      return {
        name: el.getAttribute('data-row'),
        top: r.top,
        bottom: r.bottom,
        visible: el.getClientRects().length > 0 && r.height > 0,
      };
    });
    const scrolling = [...document.querySelectorAll('html, body, main')]
      .filter((el) => el.scrollHeight > el.clientHeight + 2)
      .map((el) => el.tagName);
    return { view, rows, scrolling };
  });
  return { inner };
}

async function pollFrameHeight(page, pred, label) {
  let prev = -1;
  let height = 0;
  let stable = 0;
  for (let i = 0; i < 50; i += 1) {
    height = await page.locator('.is-embedded-creation iframe').evaluate((el) => Math.round(el.getBoundingClientRect().height));
    if (height > 80 && height === prev) stable += 1;
    else stable = 0;
    prev = height;
    if (stable >= 2 && pred(height)) return height;
    await page.waitForTimeout(40);
  }
  assert.fail(`${label}：画框高度停在 ${height}px`);
}

function assertFullyVisible(label, read, viewport) {
  assert.equal(read.inner.fit, true, `${label} 嵌入页没有上报内容高度`);
  assert.equal(read.host.wrapMin, '0px', `${label} 画框仍被最小高度钉住：${read.host.wrapMin}`);
  assert.ok(read.height > 280, `${label} 画框只有 ${read.height}px，七行清单还被裁在旧的 220px 附近`);
  const cap = parseFloat(read.host.maxH);
  assert.ok(Number.isFinite(cap) && cap > 0, `${label} 没有 70vh 上限，max-height=${read.host.maxH}`);
  assert.ok(Math.abs(cap - viewport.height * 0.7) <= 2, `${label} 上限应是 70vh（${viewport.height * 0.7}），现在 ${cap}`);
  assert.ok(read.height <= cap + 1, `${label} 画框 ${read.height}px 超过上限 ${cap}px`);
  assert.ok(read.host.scrollH <= read.host.clientH + 2, `${label} 宿主自己还在滚动 ${JSON.stringify(read.host)}`);
  assert.equal(read.desk.top, 0, `${label} 主页被滚开了`);
  assert.deepEqual(read.inner.scrolling, [], `${label} 清单内部还要滚动 ${JSON.stringify(read.inner.scrolling)}`);
  assert.deepEqual(read.inner.rows.map((row) => row.name), NAMES, `${label} 商品名不全`);
  for (const row of read.inner.rows) {
    assert.ok(row.top >= -1 && row.bottom <= read.inner.view + 1, `${label} 「${row.name}」不在可见范围 ${JSON.stringify(row)} / ${read.inner.view}`);
    assert.ok(row.text.includes(row.name), `${label} 看不见商品名 ${row.name}`);
  }
  assert.match(read.inner.total.text, /22,000/, `${label} 合计不是 22,000：${read.inner.total.text}`);
  assert.ok(read.inner.total.top >= -1 && read.inner.total.bottom <= read.inner.view + 1, `${label} 合计不在画框里 ${JSON.stringify(read.inner.total)}`);
  const totalBottom = read.box.y + read.inner.total.bottom;
  const firstTop = read.box.y + read.inner.rows[0].top;
  assert.ok(firstTop >= 0 && totalBottom <= viewport.height + 1, `${label} 主页视口里看不全（${firstTop}–${totalBottom}，视口 ${viewport.height}）`);
  assert.ok(read.desk.scrollH <= read.desk.clientH + 2, `${label} 主页还得往下滚才能看完 ${JSON.stringify(read.desk)}`);
}

await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
fs.mkdirSync(SHOTS, { recursive: true });
const chrome = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
const browser = await loadChromium().launch({
  executablePath: fs.existsSync(chrome) ? chrome : undefined,
  headless: true,
});
const errors = [];
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
  page.on('pageerror', (err) => errors.push(String(err).slice(0, 500)));
  const viewports = [
    { width: 1440, height: 900 },
    { width: 390, height: 844 },
  ];
  for (const viewport of viewports) {
    for (const name of ['list', 'shell']) {
      await openMode(page, name, viewport);
      const read = await readEmbed(page);
      assertFullyVisible(`${viewport.width} ${name}`, read, viewport);
      await page.screenshot({ path: path.join(SHOTS, `${name}-${viewport.width}.png`) });
      console.log(`${viewport.width} ${name}`, read.height, 'cap', read.host.maxH, 'total', read.inner.total.text);
    }

    await openMode(page, 'tall', viewport);
    const tall = await readEmbed(page);
    const cap = parseFloat(tall.host.maxH);
    assert.equal(tall.inner.fit, true, `${viewport.width} 超长清单没有上报高度`);
    assert.ok(tall.height <= cap + 1, `${viewport.width} 超长清单画框 ${tall.height}px 超过 70vh ${cap}px`);
    assert.ok(tall.height >= cap - 2, `${viewport.width} 超长清单没有顶到上限：${tall.height} / ${cap}`);
    const last = tall.inner.rows[tall.inner.rows.length - 1];
    assert.ok(last.bottom > tall.inner.view + 2 || tall.inner.scrolling.length > 0, `${viewport.width} 超过 70vh 却没有滚动 ${JSON.stringify({ last, view: tall.inner.view, scrolling: tall.inner.scrolling })}`);
    assert.ok(tall.inner.rows[0].bottom <= tall.inner.view + 1, `${viewport.width} 超长清单连第一行都看不见`);
    await page.screenshot({ path: path.join(SHOTS, `tall-${viewport.width}.png`) });
    console.log(`${viewport.width} tall`, tall.height, 'cap', cap, 'scrolling', tall.inner.scrolling.length);

    await openMode(page, 'full', viewport);
    const fullFrame = childFrame(page);
    await fullFrame.locator('[data-full]').waitFor({ timeout: 8000 });
    const full = await page.evaluate(() => {
      const posture = document.querySelector('.sp-sanctuary-posture');
      const wrap = document.querySelector('.sp-sanc-frame-wrap');
      const iframe = document.querySelector('.sp-sanc-iframe');
      const wrapBox = wrap.getBoundingClientRect();
      const iframeBox = iframe.getBoundingClientRect();
      return {
        embedded: posture.classList.contains('is-embedded-creation'),
        inlineHeight: iframe.style.height,
        wrapH: Math.round(wrapBox.height),
        iframeH: Math.round(iframeBox.height),
        wrapMin: getComputedStyle(wrap).minHeight,
      };
    });
    const paragraph = await fullFrame.evaluate(() => {
      const el = document.querySelector('[data-full]');
      return { h: Math.round(el.getBoundingClientRect().height), fit: Boolean(document.querySelector('script[data-hakoniwa-embed-fit]')) };
    });
    assert.equal(full.embedded, false, `${viewport.width} 自留地全页被当成主页嵌入`);
    assert.equal(paragraph.fit, false, `${viewport.width} 全页画框不该按内容去量高度`);
    assert.equal(full.inlineHeight, '', `${viewport.width} 全页 iframe 被写成了内容高度 ${full.inlineHeight}`);
    assert.ok(full.iframeH > paragraph.h * 3, `${viewport.width} 全页画框收成了内容高度 ${full.iframeH}px`);
    if (viewport.width >= 1000) {
      assert.ok(full.wrapH > 480, `${viewport.width} 自留地全页画框只有 ${full.wrapH}px，没有铺开`);
      assert.ok(Math.abs(full.iframeH - full.wrapH) <= 4, `${viewport.width} 全页 iframe 没有铺满画框 ${full.iframeH} / ${full.wrapH}`);
    } else {
      assert.ok(full.wrapH >= 300, `${viewport.width} 窄屏自留地画框应至少 300px，现在 ${full.wrapH}px（min-height ${full.wrapMin}）`);
    }
    await page.screenshot({ path: path.join(SHOTS, `full-${viewport.width}.png`) });
    console.log(`${viewport.width} full`, full);
  }

  // 同一页里先窄后宽、再把清单删短。重新加载会把视口高度清掉，盖不住「画框只能变高」的问题。
  await openMode(page, 'wrap', { width: 390, height: 844 });
  await page.evaluate(() => { window.__deskSamePage = 'wrap'; });
  const wrapFrame = childFrame(page);
  await wrapFrame.evaluate(() => { window.__embedSamePage = 'wrap'; });
  const narrowH = await pollFrameHeight(page, (h) => h > 280, '窄屏长清单');
  const narrowRead = await readEmbed(page);
  assert.equal(narrowRead.inner.rows.length, WRAP_NAMES.length, '窄屏长清单行数不对');
  const narrowCap = parseFloat(narrowRead.host.maxH);
  assert.ok(Math.abs(narrowCap - 844 * 0.7) <= 2, `窄屏上限应是 70vh，现在 ${narrowCap}`);
  assert.ok(narrowH <= narrowCap + 1, `窄屏画框 ${narrowH}px 超过上限 ${narrowCap}px`);
  assert.ok(narrowRead.inner.rows[0].bottom <= narrowRead.inner.view + 1, '窄屏连第一行都看不见');

  await page.setViewportSize({ width: 1440, height: 900 });
  const desktopH = await pollFrameHeight(page, (h) => h < narrowH - 24, `窄屏 ${narrowH}px 切到桌面后画框应随少换行变矮`);
  assert.equal(await page.evaluate(() => window.__deskSamePage), 'wrap', '切到桌面时页面被重新加载了');
  assert.equal(await wrapFrame.evaluate(() => window.__embedSamePage), 'wrap', '切到桌面时小组件被重新加载了');
  const desktopRead = await readEmbed(page);
  assert.deepEqual(desktopRead.inner.rows.map((row) => row.name), WRAP_NAMES, '切到桌面后不是原来那份清单');
  assert.equal(desktopRead.inner.scrolling.length, 0, `桌面宽度下清单内部还在滚 ${JSON.stringify(desktopRead.inner.scrolling)}`);
  assert.ok(desktopRead.inner.total.bottom <= desktopRead.inner.view + 1, `桌面合计不在画框里 ${JSON.stringify(desktopRead.inner.total)}`);
  const desktopCap = parseFloat(desktopRead.host.maxH);
  assert.ok(Math.abs(desktopCap - 900 * 0.7) <= 2, `桌面上限应跟着新视口变成 70vh，现在 ${desktopCap}`);
  await page.screenshot({ path: path.join(SHOTS, 'wrap-desktop.png') });
  console.log('wrap narrow', narrowH, 'desktop', desktopH);

  await wrapFrame.evaluate(() => {
    document.querySelectorAll('[data-row]').forEach((el, index) => { if (index >= 2) el.remove(); });
  });
  const shortH = await pollFrameHeight(page, (h) => h < desktopH - 40, `清单从长变短后画框应低于桌面时的 ${desktopH}px`);
  assert.equal(await wrapFrame.evaluate(() => window.__embedSamePage), 'wrap', '清单变短时小组件被重新加载了');
  const shortRead = await readEmbed(page);
  assert.deepEqual(shortRead.inner.rows.map((row) => row.name), WRAP_NAMES.slice(0, 2), '变短后剩下的不是前两行');
  assert.equal(shortRead.inner.fit, true, '变短后没有再上报高度');
  assert.equal(shortRead.inner.scrolling.length, 0, `变短后内部还在滚 ${JSON.stringify(shortRead.inner.scrolling)}`);
  assert.ok(shortRead.inner.total.bottom <= shortRead.inner.view + 1, `变短后合计不在画框里 ${JSON.stringify(shortRead.inner.total)}`);
  assert.ok(shortH < shortRead.inner.total.bottom + 80, `变短后画框 ${shortH}px 仍比内容底 ${shortRead.inner.total.bottom}px 高出一截`);
  await page.screenshot({ path: path.join(SHOTS, 'wrap-short.png') });
  console.log('wrap short', shortH, 'after desktop', desktopH);

  // 百分比高度的外壳里，已有内容只靠 class / style / hidden / details 的 open 展开或收起。
  // 外壳自己不变高，不听这些属性的话，子节点监听和 ResizeObserver 都不会重新量。
  for (const viewport of viewports) {
    await openMode(page, 'reveal', viewport);
    const revealFrame = childFrame(page);
    await revealFrame.evaluate(() => { window.__embedSamePage = 'reveal'; });
    const shellHeight = await revealFrame.evaluate(() => {
      const found = { html: '', main: '' };
      for (const sheet of document.styleSheets) {
        let rules;
        try { rules = [...sheet.cssRules]; } catch { continue; }
        for (const rule of rules) {
          const sel = (rule.selectorText || '').replace(/\s/g, '');
          if (sel === 'html,body') found.html = rule.style.getPropertyValue('height');
          if (sel === 'main') found.main = rule.style.getPropertyValue('height');
        }
      }
      return found;
    });
    assert.equal(shellHeight.html, '100%', `${viewport.width} 测试外壳不是百分比高度`);
    assert.equal(shellHeight.main, '100%', `${viewport.width} 清单外壳不是百分比高度`);
    const nodeCount = await revealFrame.evaluate(() => document.body.querySelectorAll('*').length);
    const collapsedH = await pollFrameHeight(page, (h) => h > 120 && h < 280, '收起的百分比外壳应只包住两行');
    const collapsed = await revealState(page);
    assert.equal(collapsed.inner.scrolling.length, 0, `${viewport.width} 收起时外壳内部还在滚 ${collapsed.inner.scrolling}`);
    const hiddenNames = [...NAMES.slice(2), STYLE_ROW, HIDDEN_ROW];
    for (const name of hiddenNames) {
      const row = collapsed.inner.rows.find((item) => item.name === name);
      assert.ok(row, `${viewport.width} 缺少待展开的「${name}」`);
      assert.equal(row.visible, false, `${viewport.width} 「${name}」还没收起`);
    }
    for (const name of NAMES.slice(0, 2)) {
      const row = collapsed.inner.rows.find((item) => item.name === name);
      assert.equal(row.visible, true, `${viewport.width} 开头两行应该看得见`);
      assert.ok(row.bottom <= collapsed.inner.view + 1, `${viewport.width} 「${name}」不在收起后的画框里`);
    }

    await revealFrame.evaluate(() => { document.querySelector('main').classList.add('is-open'); });
    const classH = await pollFrameHeight(page, (h) => h > collapsedH + 80, `切换类名展开已有五行后，画框应高于收起时的 ${collapsedH}px`);
    assert.equal(await revealFrame.evaluate(() => window.__embedSamePage), 'reveal', `${viewport.width} 切换类名时小组件被重新加载了`);
    assert.equal(await revealFrame.evaluate(() => document.body.querySelectorAll('*').length), nodeCount, `${viewport.width} 切换类名时增删了节点`);
    const opened = await revealState(page);
    assert.equal(opened.inner.scrolling.length, 0, `${viewport.width} 类名展开后内部还在滚 ${opened.inner.scrolling}`);
    for (const name of NAMES) {
      const row = opened.inner.rows.find((item) => item.name === name);
      assert.equal(row.visible, true, `${viewport.width} 类名展开后看不见「${name}」`);
      assert.ok(row.top >= -1 && row.bottom <= opened.inner.view + 1, `${viewport.width} 「${name}」不在画框里 ${JSON.stringify(row)}`);
    }
    const styleRowBefore = opened.inner.rows.find((item) => item.name === STYLE_ROW);
    assert.equal(styleRowBefore.visible, false, `${viewport.width} 样式行不该跟着类名一起出现`);

    await revealFrame.evaluate(() => { document.querySelector('#by-style').style.display = 'block'; });
    const styleH = await pollFrameHeight(page, (h) => h > classH + 30, `改样式展开已有一行后，画框应高于类名展开时的 ${classH}px`);
    assert.equal(await revealFrame.evaluate(() => window.__embedSamePage), 'reveal', `${viewport.width} 改样式时小组件被重新加载了`);
    assert.equal(await revealFrame.evaluate(() => document.body.querySelectorAll('*').length), nodeCount, `${viewport.width} 改样式时增删了节点`);
    const styled = await revealState(page);
    assert.equal(styled.inner.scrolling.length, 0, `${viewport.width} 样式展开后内部还在滚 ${styled.inner.scrolling}`);
    const styleRow = styled.inner.rows.find((item) => item.name === STYLE_ROW);
    assert.equal(styleRow.visible, true, `${viewport.width} 改样式后看不见「${STYLE_ROW}」`);
    assert.ok(styleRow.bottom <= styled.inner.view + 1, `${viewport.width} 「${STYLE_ROW}」不在画框里 ${JSON.stringify(styleRow)}`);
    const cap = await page.locator('.is-embedded-creation').evaluate((el) => parseFloat(getComputedStyle(el).maxHeight));
    assert.ok(styleH <= cap + 1, `${viewport.width} 展开后画框 ${styleH}px 超过上限 ${cap}px`);
    const hiddenRowBefore = styled.inner.rows.find((item) => item.name === HIDDEN_ROW);
    assert.equal(hiddenRowBefore.visible, false, `${viewport.width} hidden 行不该跟着样式一起出现`);

    await revealFrame.evaluate(() => { document.querySelector('#by-hidden').hidden = false; });
    const hiddenOpenH = await pollFrameHeight(page, (h) => h > styleH + 30, `去掉 hidden 展开已有一行后，画框应高于样式展开时的 ${styleH}px`);
    assert.equal(await revealFrame.evaluate(() => window.__embedSamePage), 'reveal', `${viewport.width} 去掉 hidden 时小组件被重新加载了`);
    assert.equal(await revealFrame.evaluate(() => document.body.querySelectorAll('*').length), nodeCount, `${viewport.width} 去掉 hidden 时增删了节点`);
    const hiddenOpen = await revealState(page);
    assert.equal(hiddenOpen.inner.scrolling.length, 0, `${viewport.width} hidden 展开后内部还在滚 ${hiddenOpen.inner.scrolling}`);
    const openedHidden = hiddenOpen.inner.rows.find((item) => item.name === HIDDEN_ROW);
    assert.equal(openedHidden.visible, true, `${viewport.width} 去掉 hidden 后看不见「${HIDDEN_ROW}」`);
    assert.ok(openedHidden.top >= -1 && openedHidden.bottom <= hiddenOpen.inner.view + 1, `${viewport.width} 「${HIDDEN_ROW}」被画框裁切 ${JSON.stringify(openedHidden)} / ${hiddenOpen.inner.view}`);
    for (const name of [...NAMES, STYLE_ROW]) {
      const row = hiddenOpen.inner.rows.find((item) => item.name === name);
      assert.equal(row.visible, true, `${viewport.width} hidden 展开后看不见「${name}」`);
      assert.ok(row.bottom <= hiddenOpen.inner.view + 1, `${viewport.width} 「${name}」在 hidden 展开后被裁切 ${JSON.stringify(row)}`);
    }
    assert.ok(hiddenOpenH <= cap + 1, `${viewport.width} hidden 展开后画框 ${hiddenOpenH}px 超过上限 ${cap}px`);
    await page.screenshot({ path: path.join(SHOTS, `reveal-hidden-open-${viewport.width}.png`) });

    await revealFrame.evaluate(() => { document.querySelector('#by-hidden').hidden = true; });
    const hiddenShutH = await pollFrameHeight(page, (h) => h < hiddenOpenH - 30, `加上 hidden 收起后，画框应矮于展开时的 ${hiddenOpenH}px`);
    assert.equal(await revealFrame.evaluate(() => window.__embedSamePage), 'reveal', `${viewport.width} 加上 hidden 时小组件被重新加载了`);
    assert.equal(await revealFrame.evaluate(() => document.body.querySelectorAll('*').length), nodeCount, `${viewport.width} 加上 hidden 时增删了节点`);
    assert.equal(await revealFrame.evaluate(() => document.querySelector('#by-hidden').hasAttribute('hidden')), true, `${viewport.width} 收起后 hidden 属性不在`);
    const hiddenShut = await revealState(page);
    assert.equal(hiddenShut.inner.scrolling.length, 0, `${viewport.width} hidden 收起后内部还在滚 ${hiddenShut.inner.scrolling}`);
    const shutHidden = hiddenShut.inner.rows.find((item) => item.name === HIDDEN_ROW);
    assert.equal(shutHidden.visible, false, `${viewport.width} 加上 hidden 后「${HIDDEN_ROW}」还露在外面`);
    const stillVisible = hiddenShut.inner.rows.filter((item) => item.name !== HIDDEN_ROW && item.name !== DETAILS_ROW);
    const detailsShutBox = await revealFrame.evaluate(() => {
      const d = document.querySelector('#by-details');
      const summary = d.querySelector('summary').getBoundingClientRect();
      return {
        open: d.open,
        detailsH: Math.round(d.getBoundingClientRect().height),
        summaryH: Math.round(summary.height),
      };
    });
    assert.equal(detailsShutBox.open, false, `${viewport.width} details 一开始不该是展开的`);
    assert.ok(detailsShutBox.detailsH <= detailsShutBox.summaryH + 8, `${viewport.width} 没收起的 details 高 ${detailsShutBox.detailsH}px，超过摘要 ${detailsShutBox.summaryH}px`);
    for (const row of stillVisible) {
      assert.equal(row.visible, true, `${viewport.width} 收起 hidden 后看不见「${row.name}」`);
      assert.ok(row.top >= -1 && row.bottom <= hiddenShut.inner.view + 1, `${viewport.width} 「${row.name}」在收起后不在画框里 ${JSON.stringify(row)}`);
    }
    const tailBottom = await revealFrame.evaluate(() => Math.max(
      document.querySelector('[data-total]').getBoundingClientRect().bottom,
      document.querySelector('#by-details').getBoundingClientRect().bottom,
    ));
    assert.ok(hiddenShut.inner.view - tailBottom <= 40, `${viewport.width} 收起后画框在内容底下留下 ${hiddenShut.inner.view - tailBottom}px 空白`);
    assert.ok(Math.abs(hiddenShutH - styleH) <= 16, `${viewport.width} 收起后画框 ${hiddenShutH}px 没有回到样式展开时的 ${styleH}px`);

    await revealFrame.evaluate(() => { document.querySelector('#by-details').open = true; });
    const detailsOpenH = await pollFrameHeight(page, (h) => h > hiddenShutH + 30, `details 展开后，画框应高于收起时的 ${hiddenShutH}px`);
    assert.equal(await revealFrame.evaluate(() => window.__embedSamePage), 'reveal', `${viewport.width} 展开 details 时小组件被重新加载了`);
    assert.equal(await revealFrame.evaluate(() => document.body.querySelectorAll('*').length), nodeCount, `${viewport.width} 展开 details 时增删了节点`);
    assert.equal(await revealFrame.evaluate(() => document.querySelector('#by-details').open), true, `${viewport.width} details 没有展开`);
    const detailsOpen = await revealState(page);
    assert.equal(detailsOpen.inner.scrolling.length, 0, `${viewport.width} details 展开后内部还在滚 ${detailsOpen.inner.scrolling}`);
    const openedDetailsBox = await revealFrame.evaluate(() => {
      const d = document.querySelector('#by-details');
      const summary = d.querySelector('summary').getBoundingClientRect();
      return {
        open: d.open,
        detailsH: Math.round(d.getBoundingClientRect().height),
        summaryH: Math.round(summary.height),
      };
    });
    assert.equal(openedDetailsBox.open, true, `${viewport.width} details 展开后 open 不是 true`);
    assert.ok(openedDetailsBox.detailsH >= openedDetailsBox.summaryH + 30, `${viewport.width} 展开后 details 只有 ${openedDetailsBox.detailsH}px，摘要 ${openedDetailsBox.summaryH}px`);
    const openedDetails = detailsOpen.inner.rows.find((item) => item.name === DETAILS_ROW);
    assert.equal(openedDetails.visible, true, `${viewport.width} details 展开后看不见「${DETAILS_ROW}」`);
    assert.ok(openedDetails.top >= -1 && openedDetails.bottom <= detailsOpen.inner.view + 1, `${viewport.width} 「${DETAILS_ROW}」被画框裁切 ${JSON.stringify(openedDetails)} / ${detailsOpen.inner.view}`);
    for (const name of [...NAMES, STYLE_ROW]) {
      const row = detailsOpen.inner.rows.find((item) => item.name === name);
      assert.equal(row.visible, true, `${viewport.width} details 展开后看不见「${name}」`);
      assert.ok(row.bottom <= detailsOpen.inner.view + 1, `${viewport.width} 「${name}」在 details 展开后被裁切 ${JSON.stringify(row)}`);
    }
    assert.ok(detailsOpenH <= cap + 1, `${viewport.width} details 展开后画框 ${detailsOpenH}px 超过上限 ${cap}px`);
    await page.screenshot({ path: path.join(SHOTS, `reveal-details-open-${viewport.width}.png`) });

    await revealFrame.evaluate(() => { document.querySelector('#by-details').open = false; });
    const detailsShutH = await pollFrameHeight(page, (h) => h < detailsOpenH - 30, `details 收起后，画框应矮于展开时的 ${detailsOpenH}px`);
    assert.equal(await revealFrame.evaluate(() => window.__embedSamePage), 'reveal', `${viewport.width} 收起 details 时小组件被重新加载了`);
    assert.equal(await revealFrame.evaluate(() => document.body.querySelectorAll('*').length), nodeCount, `${viewport.width} 收起 details 时增删了节点`);
    assert.equal(await revealFrame.evaluate(() => document.querySelector('#by-details').open), false, `${viewport.width} details 没有收起`);
    const detailsShut = await revealState(page);
    assert.equal(detailsShut.inner.scrolling.length, 0, `${viewport.width} details 收起后内部还在滚 ${detailsShut.inner.scrolling}`);
    const shutDetailsBox = await revealFrame.evaluate(() => {
      const d = document.querySelector('#by-details');
      const summary = d.querySelector('summary').getBoundingClientRect();
      return {
        open: d.open,
        detailsH: Math.round(d.getBoundingClientRect().height),
        summaryH: Math.round(summary.height),
      };
    });
    assert.equal(shutDetailsBox.open, false, `${viewport.width} details 收起后 open 仍是 true`);
    assert.ok(shutDetailsBox.detailsH <= shutDetailsBox.summaryH + 8, `${viewport.width} 收起后 details 高 ${shutDetailsBox.detailsH}px，超过摘要 ${shutDetailsBox.summaryH}px`);
    const afterDetails = detailsShut.inner.rows.filter((item) => item.name !== HIDDEN_ROW && item.name !== DETAILS_ROW);
    for (const row of afterDetails) {
      assert.equal(row.visible, true, `${viewport.width} details 收起后看不见「${row.name}」`);
      assert.ok(row.top >= -1 && row.bottom <= detailsShut.inner.view + 1, `${viewport.width} 「${row.name}」在 details 收起后不在画框里 ${JSON.stringify(row)}`);
    }
    assert.ok(Math.abs(detailsShutH - hiddenShutH) <= 16, `${viewport.width} details 收起后画框 ${detailsShutH}px 没有回到展开前的 ${hiddenShutH}px`);
    await page.screenshot({ path: path.join(SHOTS, `reveal-${viewport.width}.png`) });
    await page.screenshot({ path: path.join(SHOTS, `reveal-hidden-shut-${viewport.width}.png`) });
    await page.screenshot({ path: path.join(SHOTS, `reveal-details-shut-${viewport.width}.png`) });
    console.log(`${viewport.width} reveal`, collapsedH, 'class', classH, 'style', styleH, 'hidden-open', hiddenOpenH, 'hidden-shut', hiddenShutH, 'details-open', detailsOpenH, 'details-shut', detailsShutH);
  }

  assert.deepEqual(errors, [], errors.join('\n'));
  console.log('desk embed follows content on desktop and narrow; sanctuary page still fills');
} finally {
  await browser.close();
  server.close();
}
