// 整页对话的消息列（2026-11-13）。
// 宽屏单条不超过 42rem、在页内居中，长句也不拉满这一列；窄屏不横向溢出、不贴屏幕边；
// 消息没有实心底和描边，字带着投影浮在壁纸上。
// 输入栏固定在视口底部，滚到底时最后一条停在它上方；顶栏不压住第一条。
// 用法：node tests/space_talk_bubbles.mjs
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const SHOTS = process.env.SPACE_TALK_SHOTS || '/tmp/space-talk-bubbles';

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
  throw new Error('找不到 playwright-core，没法在浏览器里量整页对话');
}

const LONG = '午后的光从壁纸这边斜过来，我按你昨天说的把这周剩下的事排了一遍，想先跟你对一下再动手。'.repeat(12);
const LINK = `https://example.com/${'verylong'.repeat(24)}`;
// 同一 root_id：整页对话按会话分组后仍是一席，长回复才会出现在当前列表里（2026-11-14）
const TURNS = [
  { id: 1, root_id: 1, job: 'ask', trigger: 'owner', status: 'done', display_input: '今晚吃什么', answer: LONG, started_at: '2026-11-13T09:00:00+09:00' },
  { id: 2, root_id: 1, job: 'ask', trigger: 'owner', status: 'done', display_input: '在吗', answer: '在。', started_at: '2026-11-13T09:01:00+09:00' },
  { id: 3, root_id: 1, job: 'ask', trigger: 'owner', status: 'done', display_input: LINK, answer: '这条链接我收到了。', started_at: '2026-11-13T09:02:00+09:00' },
];
for (let i = 4; i <= 16; i += 1) {
  TURNS.push({
    id: i, root_id: 1, job: 'ask', trigger: 'owner', status: 'done',
    display_input: `第 ${i} 句短问`,
    answer: '好，这句我记下了。',
    started_at: '2026-11-13T09:10:00+09:00',
  });
}

const HTML = `<!doctype html>
<meta charset="utf-8">
<title>整页对话气泡</title>
<link rel="stylesheet" href="/static/ui/tokens.css">
<link rel="stylesheet" href="/static/ui/components.css">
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
  if (url.pathname === '/talk-harness.html') {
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

function alphaOf(color) {
  const m = String(color).match(/rgba?\(([^)]+)\)/);
  if (!m) return 0;
  const parts = m[1].split(',').map((s) => s.trim());
  return parts.length < 4 ? 1 : parseFloat(parts[3]);
}

await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
const port = server.address().port;
const chrome = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
fs.mkdirSync(SHOTS, { recursive: true });
const browser = await loadChromium().launch({
  executablePath: fs.existsSync(chrome) ? chrome : undefined,
  headless: true,
});
const errors = [];
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 860 }, reducedMotion: 'reduce' });
  page.on('pageerror', (e) => errors.push(String(e).slice(0, 500)));
  await page.route(/\/api\/butler$/, async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json; charset=utf-8',
      body: JSON.stringify({ chat_turns: TURNS }),
    });
  });
  await page.goto(`http://127.0.0.1:${port}/talk-harness.html?fixture=1#/space`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady || document.documentElement.dataset.spaceError, null, { timeout: 20000 });
  const bootError = await page.evaluate(() => document.documentElement.dataset.spaceError || '');
  assert.equal(bootError, '', bootError);
  await page.waitForFunction(() => {
    const link = document.querySelector('link[data-hk-space-clear-css]');
    return Boolean(link && link.sheet);
  }, null, { timeout: 10000 });

  const settle = () => page.evaluate(() => new Promise((resolve) => {
    requestAnimationFrame(() => requestAnimationFrame(resolve));
  }));

  async function openTalk() {
    await page.evaluate(() => { if (document.activeElement instanceof HTMLElement) document.activeElement.blur(); });
    await page.keyboard.press('3');
    await page.waitForFunction(() => document.querySelector('.sp-talk-reply .chat-more-btn'), null, { timeout: 8000 });
    await settle();
  }

  const read = () => page.evaluate(() => {
    const box = (el) => {
      const r = el.getBoundingClientRect();
      const s = getComputedStyle(el);
      return {
        top: r.top, left: r.left, right: r.right, bottom: r.bottom, w: r.width, h: r.height,
        bg: s.backgroundColor, bgImage: s.backgroundImage,
        border: parseFloat(s.borderTopWidth) || 0,
        shadow: s.textShadow, box: s.boxShadow,
        blur: s.backdropFilter || s.webkitBackdropFilter || 'none',
      };
    };
    const list = document.querySelector('.sp-talk-list');
    const foot = document.querySelector('.sp-talk-foot');
    const talk = document.querySelector('.sp-talk');
    const main = document.querySelector('.sp-talk-main') || talk;
    const topbar = document.querySelector('.sp-topbar');
    const vignette = document.querySelector('.sp-bg-vignette');
    const vs = getComputedStyle(vignette);
    const cs = getComputedStyle(list);
    const padL = parseFloat(cs.paddingLeft) || 0;
    const padR = parseFloat(cs.paddingRight) || 0;
    const turns = [...document.querySelectorAll('.sp-talk-turn')];
    const longTurn = turns.find((t) => t.querySelector('.chat-more-btn'));
    const shortTurn = turns.find((t) => (t.querySelector('.sp-talk-reply')?.innerText || '').trim().startsWith('在。'));
    const linkTurn = turns.find((t) => (t.querySelector('.sp-talk-said-text')?.textContent || '').includes('https://example.com/'));
    const bubbles = [...document.querySelectorAll('.sp-talk-said, .sp-talk-reply')].map(box);
    return {
      cap: 42 * parseFloat(getComputedStyle(document.documentElement).fontSize),
      vw: window.innerWidth,
      vh: window.innerHeight,
      scrollW: document.documentElement.scrollWidth,
      clientW: document.documentElement.clientWidth,
      list: { ...box(list), scrollH: list.scrollHeight, clientH: list.clientHeight, padL, padR },
      foot: box(foot),
      talk: box(talk),
      main: box(main),
      topbar: box(topbar),
      first: box(list.firstElementChild),
      longSaid: box(longTurn.querySelector('.sp-talk-said')),
      longReply: box(longTurn.querySelector('.sp-talk-reply')),
      shortReply: box(shortTurn.querySelector('.sp-talk-reply')),
      linkSaid: box(linkTurn.querySelector('.sp-talk-said')),
      bubbles,
      folded: Boolean(longTurn.querySelector('.chat-md.is-collapsed')),
      foldedH: longTurn.querySelector('.chat-md.is-collapsed')?.getBoundingClientRect().height || 0,
      vignetteImage: vs.backgroundImage,
      vignetteColor: vs.backgroundColor,
    };
  });

  async function scrollList(to) {
    await page.evaluate((edge) => {
      const list = document.querySelector('.sp-talk-list');
      list.scrollTop = edge === 'end' ? list.scrollHeight : 0;
    }, to);
    await settle();
  }

  function checkFrame(label, m, { wide }) {
    const problems = [];
    if (m.scrollW > m.clientW + 1) problems.push(`页面横向溢出 ${m.scrollW} > ${m.clientW}`);
    if (!(m.list.scrollH > m.list.clientH + 20)) problems.push('消息没有多到需要滚动，遮挡测不到');
    for (const b of m.bubbles) {
      if (b.w > m.cap + 1) problems.push(`消息宽 ${b.w.toFixed(1)} 超过 42rem（${m.cap}）`);
      if (b.left < 12 || b.right > m.vw - 12) problems.push(`消息贴屏幕边 ${b.left.toFixed(1)}..${b.right.toFixed(1)}`);
      if (b.border > 0.5) problems.push(`消息还有描边 ${b.border}`);
      if (alphaOf(b.bg) > 0.04) problems.push(`消息还有底 ${b.bg}`);
      if (b.bgImage !== 'none') problems.push(`消息还有背景图 ${b.bgImage}`);
      if (b.shadow === 'none') problems.push('消息没有文字投影');
      if (b.box !== 'none') problems.push(`消息还有盒子投影 ${b.box}`);
      if (b.blur !== 'none') problems.push(`消息用了磨砂 ${b.blur}`);
    }
    if (!(m.longReply.w > m.shortReply.w + 40)) problems.push(`长回复没有比短句更宽 ${m.longReply.w.toFixed(1)} / ${m.shortReply.w.toFixed(1)}`);
    if (!(m.longReply.w <= m.cap + 1)) problems.push('长回复超过 42rem');
    if (!(m.longSaid.left > m.longReply.left + 8)) problems.push('用户的话没有靠右');
    if (m.longSaid.bottom > m.longReply.top - 4) problems.push('同一轮的两条气泡叠在一起');
    if (m.linkSaid.right > m.vw - 12) problems.push('长链接把用户的话撑出了屏幕');
    if (!m.folded) problems.push('长回复的折叠没了');
    if (!(m.foldedH > 40 && m.foldedH < 280)) problems.push(`长回复没有折到开头几行（高 ${m.foldedH.toFixed(1)}）`);
    const inner = m.list.w - m.list.padL - m.list.padR;
    if (m.longReply.w > inner * 0.9) problems.push(`长回复拉满了整列 ${m.longReply.w.toFixed(1)} / ${inner.toFixed(1)}`);
    if (m.linkSaid.w > inner * 0.9) problems.push(`用户的长句拉满了整列 ${m.linkSaid.w.toFixed(1)} / ${inner.toFixed(1)}`);
    if (wide) {
      if (m.list.w > m.cap + 2) problems.push(`对话列 ${m.list.w.toFixed(1)} 超过 42rem`);
      // 主栏（会话列表右侧）里居中；左边还有会话轨，不能相对整页 .sp-talk 居中
      if (m.main.w - m.list.w < 40) problems.push('宽屏对话列铺满了主栏');
      const midList = (m.list.left + m.list.right) / 2;
      const midMain = (m.main.left + m.main.right) / 2;
      if (Math.abs(midList - midMain) > 8) problems.push('对话列没有在主栏居中');
      if (m.longReply.w > m.main.w - 80) problems.push('长回复仍然铺满主栏');
    } else {
      if (Math.abs(m.list.w - m.main.w) > 4) problems.push(`窄屏对话列没有占满主栏 ${m.list.w.toFixed(1)} / ${m.main.w.toFixed(1)}`);
      if (m.longReply.left < 16) problems.push(`窄屏助手的话贴边了 ${m.longReply.left.toFixed(1)}`);
    }
    assert.deepEqual(problems, [], `${label}：${problems.join('；')}`);
  }

  await openTalk();
  // 2026-11-14：整页对话暗纱与台面有卡时同步（plate 测试里会临时关掉，不在 checkFrame 里硬卡）
  const talkVignette = await page.evaluate(() => getComputedStyle(document.querySelector('.sp-bg-vignette')).backgroundImage);
  assert.ok(talkVignette.includes('gradient'), `整页对话暗纱应与其它页同步，实际 ${talkVignette}`);

  await scrollList('end');
  let m = await read();
  checkFrame('1440 宽屏', m, { wide: true });
  if (m.longReply.bottom > m.foot.top + 1) {
    assert.fail(`最后一条被输入栏挡住：气泡底 ${m.longReply.bottom.toFixed(1)}，输入栏顶 ${m.foot.top.toFixed(1)}`);
  }
  const last = m.bubbles[m.bubbles.length - 1];
  assert.ok(last.bottom <= m.foot.top + 1, `滚到底后最后一条仍压住输入栏 ${last.bottom.toFixed(1)} > ${m.foot.top.toFixed(1)}`);
  assert.ok(m.foot.bottom <= m.vh + 1, `输入栏被窗口下沿切掉 ${m.foot.bottom.toFixed(1)} > ${m.vh}`);
  assert.ok(m.foot.top < m.vh - 24, '输入栏没有固定在视口底部');
  assert.ok(m.list.bottom <= m.foot.top + 1, '消息列表和输入栏重叠');
  await page.screenshot({ path: path.join(SHOTS, '1440-bottom.png') });

  await scrollList('start');
  m = await read();
  assert.ok(m.list.top >= m.topbar.bottom - 1, `消息区顶 ${m.list.top.toFixed(1)} 钻进了顶栏 ${m.topbar.bottom.toFixed(1)}`);
  assert.ok(m.first.top >= m.topbar.bottom - 1, `第一条被顶栏挡住 ${m.first.top.toFixed(1)} < ${m.topbar.bottom.toFixed(1)}`);
  await page.screenshot({ path: path.join(SHOTS, '1440-top.png') });

  await page.setViewportSize({ width: 390, height: 740 });
  await settle();
  await scrollList('end');
  m = await read();
  checkFrame('390 窄屏', m, { wide: false });
  const lastNarrow = m.bubbles[m.bubbles.length - 1];
  assert.ok(lastNarrow.bottom <= m.foot.top + 1, `窄屏最后一条被输入栏挡住 ${lastNarrow.bottom.toFixed(1)} > ${m.foot.top.toFixed(1)}`);
  assert.ok(m.foot.bottom <= m.vh + 1, `窄屏输入栏被窗口下沿切掉 ${m.foot.bottom.toFixed(1)}`);
  await scrollList('start');
  m = await read();
  assert.ok(m.first.top >= m.topbar.bottom - 1, `窄屏第一条被顶栏挡住 ${m.first.top.toFixed(1)} < ${m.topbar.bottom.toFixed(1)}`);
  await page.screenshot({ path: path.join(SHOTS, '390.png') });

  await page.setViewportSize({ width: 1440, height: 860 });
  await page.evaluate(() => { if (document.activeElement instanceof HTMLElement) document.activeElement.blur(); });
  await page.keyboard.press('1');
  await page.waitForFunction(() => document.querySelector('.sp-desk-column .sp-compass-card'), null, { timeout: 8000 });
  await settle();
  const desk = await page.evaluate(() => {
    const v = getComputedStyle(document.querySelector('.sp-bg-vignette'));
    const col = document.querySelector('.sp-desk-column').getBoundingClientRect();
    const stage = document.querySelector('.sp-stage-main').getBoundingClientRect();
    return { image: v.backgroundImage, opacity: v.opacity, col: col.width, stage: stage.width };
  });
  assert.ok(desk.image.includes('gradient'), `台面暗纱被一起拿掉了 ${desk.image}`);
  assert.notEqual(desk.opacity, '0');
  assert.ok(desk.col > 42 * 16 + 80, `台面被收成了对话那么窄 ${desk.col}`);
  await page.evaluate(() => {
    document.querySelector('.sp-desk-posture')?.classList.add('is-empty', 'is-pure-wallpaper');
  });
  await settle();
  const pure = await page.evaluate(() => {
    const v = getComputedStyle(document.querySelector('.sp-bg-vignette'));
    return { opacity: v.opacity, visibility: v.visibility };
  });
  assert.equal(pure.opacity, '0', '空台面壁纸仍被暗纱盖住');
  assert.equal(pure.visibility, 'hidden');

  await page.evaluate(() => { if (document.activeElement instanceof HTMLElement) document.activeElement.blur(); });
  await page.keyboard.press('3');
  await page.waitForFunction(() => document.querySelector('.sp-talk-reply .chat-more-btn'), null, { timeout: 8000 });
  await settle();
  async function plate(color, name) {
    await page.setViewportSize({ width: 1440, height: 860 });
    await page.evaluate((c) => {
      document.querySelectorAll('.sp-bg-img, .sp-bg-video').forEach((el) => { el.style.opacity = '0'; });
      const vignette = document.querySelector('.sp-bg-vignette');
      if (vignette) vignette.style.background = 'none';
      const backdrop = document.querySelector('.sp-backdrop');
      if (backdrop) backdrop.style.background = c;
      const root = document.querySelector('.hk-space-root');
      if (root) root.style.background = c;
    }, color);
    await scrollList('end');
    await settle();
    const plated = await read();
    checkFrame(name, plated, { wide: true });
    await page.screenshot({ path: path.join(SHOTS, name) });
  }
  await plate('#f4efe6', '1440-light-plate.png');
  await plate('#141210', '1440-dark-plate.png');

  assert.deepEqual(errors, []);
  console.log('ok');
} finally {
  await browser.close();
  await new Promise((resolve) => server.close(resolve));
}
