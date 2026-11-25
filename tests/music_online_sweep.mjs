// 云端搜索和云端发现点一遍（由 tests/test_music_online_ui.py 起一个接了假曲库和假在线网关的真服务后调用）。
// 用法：node tests/music_online_sweep.mjs <base> [截图目录]   最后一行输出 JSON：{errors, checks}
import { createRequire } from 'node:module';
import fs from 'node:fs';
import path from 'node:path';

const require = createRequire(import.meta.url);
function loadChromium() {
  const tries = ['playwright-core', 'playwright'];
  const cache = path.join(process.env.HOME || '', '.bun/install/cache');
  if (fs.existsSync(cache)) for (const d of fs.readdirSync(cache).filter((x) => /^playwright(-core)?@/.test(x)).sort().reverse()) tries.push(path.join(cache, d));
  for (const t of tries) { try { return require(t).chromium; } catch { /* 下一个 */ } }
  throw new Error('找不到 playwright-core');
}
const [, , BASE, SHOTS] = process.argv;
const CHROME = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
const b = await loadChromium().launch({ executablePath: fs.existsSync(CHROME) ? CHROME : undefined });
const errors = []; const checks = {};
const ctx = await b.newContext({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
const p = await ctx.newPage();
p.on('pageerror', (e) => errors.push(String(e).slice(0, 240)));
let searchRequests = 0;
p.on('request', (r) => { if (r.url().includes('/api/music/online/search')) searchRequests++; });
const shot = async (name) => { if (SHOTS) { fs.mkdirSync(SHOTS, { recursive: true }); await p.screenshot({ path: path.join(SHOTS, `${name}.png`) }); } };
const text = (sel) => p.evaluate((s) => document.querySelector(s)?.innerText || '', sel);
const clickText = (sel, re) => p.evaluate(([s, r]) => {
  const x = [...document.querySelectorAll(s)].find((y) => new RegExp(r).test(y.textContent));
  const ae = document.activeElement;
  if (x && ae && ae !== x && ae.matches?.('input, textarea') && !x.contains(ae)) ae.blur();
  x?.click(); return Boolean(x);
}, [sel, re]);
const rows = () => p.evaluate(() => [...document.querySelectorAll('.spm-search-page .spm-tr[data-song-id]')].map((r) => ({
  id: r.getAttribute('data-song-id'), title: r.querySelector('.spm-t')?.innerText.trim() || '', sub: r.querySelector('.spm-sub')?.innerText.replace(/\s+/g, ' ').trim() || '',
})));

await p.goto(`${BASE}/#/space`); await p.waitForTimeout(2500);
await p.keyboard.press('2'); await p.waitForTimeout(1200);
await clickText('.sp-vinyl-pod .sp-chip-btn', '^曲库$'); await p.waitForTimeout(1500);

// ---- 搜索：第一次被网关限流 ----
await p.fill('.spm-search input', 'アイドル'); await p.waitForTimeout(1600);
checks.searchOpened = /搜「アイドル」/.test(await text('.spm-page'));
const afterThrottle = await text('.spm-search-page');
checks.throttledOffersRetry = /重试/.test(afterThrottle) && /搜得太勤/.test(afterThrottle) && !/没有找到/.test(afterThrottle);
await shot('1-throttled');
await clickText('.spm-search-problem .sp-chip-btn', '重试'); await p.waitForTimeout(1200);

// ---- 结果：同曲合并、歌名独占一行、标签在第二行（假曲库对任何词都交回 1 首，所以比在线的多 1 行） ----
let list = await rows();
checks.merged = list.length === 4 && /3 源/.test(list.find((r) => r.title === 'アイドル')?.sub || '');
checks.titleOwnsItsLine = await p.evaluate(() => {
  const row = [...document.querySelectorAll('.spm-search-page .spm-tr[data-song-id]')].find((r) => /特別に長い/.test(r.textContent));
  if (!row) return false;
  const t = row.querySelector('.spm-t'); const tt = row.querySelector('.spm-tt');
  return !t.querySelector('.spm-src-pill') && Boolean(row.querySelector('.spm-sub .spm-src-pill'))
    && t.getBoundingClientRect().width >= tt.getBoundingClientRect().width - 1        // 歌名用满这一格的宽度
    && tt.getBoundingClientRect().width > row.getBoundingClientRect().width * 0.6;     // 这一格占了一行的大半
});
// 页签只列有结果的音源，带各有几首
const tabs = await p.evaluate(() => [...document.querySelectorAll('.spm-src-tab:not(.spm-merge)')].map((x) => x.innerText.replace(/\s+/g, ' ').trim()));
checks.tabsOnlyWithResults = tabs.includes('全部') && tabs.some((t) => /^网易 2$/.test(t)) && tabs.some((t) => /^酷我 1$/.test(t))
  && !tabs.some((t) => /YouTube|JOOX|千千|酷狗/.test(t)) && tabs.length <= 6;
await shot('2-results');

// ---- 切音源、开关合并：只在已有结果里筛，不再请求 ----
const before = searchRequests;
await clickText('.spm-src-tab', '^酷我'); await p.waitForTimeout(300);
list = await rows();
checks.filterBySource = list.length === 1 && list[0].id === 'online:kuwo:268650423';
await clickText('.spm-src-tab', '^全部'); await p.waitForTimeout(200);
await clickText('.spm-src-tab.spm-merge', '合并同曲'); await p.waitForTimeout(300);
checks.unmerged = (await rows()).length >= 5;
await clickText('.spm-src-tab.spm-merge', '合并同曲'); await p.waitForTimeout(300);
checks.noRefetchOnFilter = searchRequests === before;

// ---- 加载更多：追加的同曲并进已有那一条 ----
await clickText('.spm-more .sp-chip-btn', '加载更多'); await p.waitForTimeout(1200);
list = await rows();
checks.moreMerges = list.length === 5 && /4 源/.test(list.find((r) => r.title === 'アイドル')?.sub || '') && !(await text('.spm-search-page .spm-more'));
await shot('3-more');

// ---- 同一个词再搜一次：用缓存，不再请求 ----
const cached = searchRequests;
await p.fill('.spm-search input', ''); await p.waitForTimeout(700);
await p.fill('.spm-search input', 'アイドル'); await p.waitForTimeout(900);
checks.cachedRevisit = searchRequests === cached && (await rows()).length >= 3;

// ---- 网上搜到的歌直接「加入歌单」（功能缺口 F01）：菜单里先要真有这一项；曲库里没有的送去入库、记下歌单，歌单页列在「等入库」里 ----
const submits = [];
p.on('request', (r) => { if (r.url().includes('/api/music/ingest/submit') && r.method() === 'POST') submits.push(r.postDataJSON?.() || {}); });
await p.evaluate(() => document.querySelector('.spm-search-page .spm-tr[data-song-id="online:qq:q7"] [aria-label="更多操作"]')?.click());
await p.waitForTimeout(300);
const menuItems = await p.evaluate(() => [...document.querySelectorAll('.spm-menu [role="menuitem"]')].map((b) => b.textContent.trim()));
checks.onlineMenuHasAddToPlaylist = menuItems.includes('加入歌单…');
await clickText('.spm-menu [role="menuitem"]', '^加入歌单'); await p.waitForTimeout(300);
await clickText('.spm-menu [role="menuitem"]', '^夜里听$'); await p.waitForTimeout(1200);
checks.onlineAddSubmitsIngestWithPlaylist = submits.some((b) => b.ref === 'online:qq:q7' && b.playlist_id === 'pl1');
checks.onlineAddSaysItWillLand = await p.evaluate(() => [...document.querySelectorAll('#toast-host *, .toast, [role="status"]')].some((x) => /在入库，入好了自动加进「夜里听」/.test(x.textContent)));
await clickText('.spm-side button, .spm-side a', '夜里听'); await p.waitForTimeout(1500);
checks.playlistListsWaiting = await p.evaluate(() => {
  const sect = document.querySelector('.spm-waits');
  return Boolean(sect) && /群青/.test(sect.textContent) && /正在入库/.test(sect.textContent) && /1 首在等入库/.test(document.querySelector('.spm-head')?.textContent || '');
});
await shot('4-playlist-waiting');
await clickText('.spm-waits .sp-chip-btn', '^不加了$'); await p.waitForTimeout(1200);
checks.cancelWaitingClears = await p.evaluate(() => !document.querySelector('.spm-waits'));

// ---- 云端发现：一行货架有「全部」，点进去看全、还能接着取 ----
await clickText('.spm-side button, .spm-side a', '云端发现'); await p.waitForTimeout(1500);
checks.homeShelfHasAll = await p.evaluate(() => [...document.querySelectorAll('.spm-sect h2')].some((h) => /精选歌单/.test(h.textContent) && h.querySelector('.spm-all')));
await shot('5-cloud-home');
await p.evaluate(() => [...document.querySelectorAll('.spm-sect h2')].find((h) => /精选歌单/.test(h.textContent))?.querySelector('.spm-all')?.click()); await p.waitForTimeout(1200);
checks.shelfShowsAll = /精选歌单/.test(await text('.spm-head')) && await p.evaluate(() => document.querySelectorAll('.spm-shelf:not(.is-one-row) .spm-card').length === 30);
await clickText('.spm-more .sp-chip-btn', '再往下'); await p.waitForTimeout(1000);
checks.shelfLoadsMore = await p.evaluate(() => document.querySelectorAll('.spm-shelf .spm-card').length === 60) && !(await text('.spm-more'));
await shot('6-shelf');

// ---- 手机宽度（另开一页，从头进来）：行不横向溢出，歌名还在 ----
const pctx = await b.newContext({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, reducedMotion: 'reduce' });
const m = await pctx.newPage();
m.on('pageerror', (e) => errors.push(`phone: ${String(e).slice(0, 220)}`));
await m.goto(`${BASE}/#/space`); await m.waitForTimeout(2500);
await m.keyboard.press('2'); await m.waitForTimeout(1500);
await m.evaluate(() => [...document.querySelectorAll('.sp-vinyl-pod .sp-chip-btn, button')].find((x) => /^曲库$/.test(x.textContent.trim()))?.click()); await m.waitForTimeout(1500);
await m.evaluate(() => { const i = document.querySelector('.spm-search input'); if (i) { i.value = 'アイドル'; i.dispatchEvent(new Event('input', { bubbles: true })); } }); await m.waitForTimeout(1800);
checks.phoneNoOverflow = await m.evaluate(() => {
  const pg = document.querySelector('.spm-page'); const row = document.querySelector('.spm-search-page .spm-tr[data-song-id]');
  if (!pg || !row) return false;
  const t = row.querySelector('.spm-t').getBoundingClientRect();
  const artist = row.querySelector('.spm-sub .spm-a');
  return pg.scrollWidth <= pg.clientWidth + 1 && t.width > 150 && t.right <= window.innerWidth
    && Boolean(artist && artist.getClientRects().length);      // 歌手还看得到
});
if (SHOTS) await m.screenshot({ path: path.join(SHOTS, '7-phone.png') });

await b.close();
console.log(JSON.stringify({ errors, checks }));
