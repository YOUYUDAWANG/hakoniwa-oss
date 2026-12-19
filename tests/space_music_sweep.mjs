// 新空间听歌页带曲库点一遍（由 tests/test_space_music_ui.py 起一个接了假 Navidrome 的真服务后调用）。
// 2026-11-12 听歌页重做成两种待法：清爽（歌词 + 唱机舱）和曲库（左栏 + 内容 + 播放条），右栏歌词 / 接下来 / 虹夏。
// 用法：node tests/space_music_sweep.mjs <base> [截图目录]   最后一行输出 JSON：{errors, checks}
import fs from 'node:fs';
import path from 'node:path';
import { launchChromium } from './_playwright_helper.mjs';

const [, , BASE, SHOTS] = process.argv;
const b = await launchChromium();
const errors = []; const checks = {};
const ctx = await b.newContext({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
const p = await ctx.newPage();
p.on('pageerror', (e) => errors.push(String(e).slice(0, 240)));
const shot = async (name) => { if (SHOTS) { fs.mkdirSync(SHOTS, { recursive: true }); await p.screenshot({ path: path.join(SHOTS, `${name}.png`) }); } };
const text = (sel) => p.evaluate((s) => document.querySelector(s)?.innerText || '', sel);
// 真的用指针点一下别处，正在打字的框会先失焦；这里是脚本直接 click()，不会失焦，所以点之前自己放手。
// 不放手的话「框里有焦点时切页先寄存」（改名草稿、搜框、页内筛框）会把这一下当成别处来的切页扣住。
const clickText = (sel, re) => p.evaluate(([s, r]) => {
  const x = [...document.querySelectorAll(s)].find((y) => new RegExp(r).test(y.textContent));
  const ae = document.activeElement;
  if (x && ae && ae !== x && ae.matches?.('input, textarea') && !x.contains(ae)) ae.blur();
  x?.click(); return Boolean(x);
}, [sel, re]);
const mode = () => p.evaluate(() => document.querySelector('.spm-root')?.getAttribute('data-mode') || '');
const visible = (sel) => p.evaluate((s) => { const x = document.querySelector(s); return Boolean(x && !x.hidden && x.getClientRects().length); }, sel);

await p.goto(`${BASE}/#/space`); await p.waitForTimeout(2500);
await p.keyboard.press('2'); await p.waitForTimeout(1200);   // 听歌是顶部第 2 个入口（2026-11-13 用户：音乐放到 2）
checks.cleanFirst = (await mode()) === 'clean';                                   // 第一次进来是清爽
checks.podComplete = await p.evaluate(() => {
  const pod = document.querySelector('.sp-vinyl-pod'); if (!pod) return false;
  const labels = [...pod.querySelectorAll('button')].map((x) => x.getAttribute('aria-label') || x.textContent.trim());
  return ['喜欢', '随机播放：关', '上一首', '播放', '下一首', '说说这首', '播放列表', '曲库'].every((l) => labels.includes(l)) && Boolean(pod.querySelector('input[aria-label="音量"]'));
});
checks.spaceMarked = await p.evaluate(() => document.querySelector('.hk-space-root')?.getAttribute('data-music-mode') === 'clean');
await shot('1-clean-empty');

await clickText('.sp-vinyl-pod .sp-chip-btn', '^曲库$'); await p.waitForTimeout(1500);
checks.library = (await mode()) === 'library' && /现在听/.test(await text('.spm-page')) && /最近在听/.test(await text('.spm-page'));
checks.sidebar = /喜欢的歌/.test(await text('.spm-side')) && /库外新歌/.test(await text('.spm-side')) && /电台/.test(await text('.spm-side'));
checks.barVisible = await visible('.sp-vinyl-pod');
await shot('2-library-home');

// 只点专辑卡片：首页「为你」里也有同名歌手的歌曲卡片（title 是「播放《…》」），按字找会先点到它
await clickText('.spm-card[title="結束バンド"]', '結束バンド'); await p.waitForTimeout(1200);
checks.album = /专辑/.test(await text('.spm-hero')) && /青春コンプレックス/.test(await text('.spm-tracks'));
await clickText('.spm-tr[data-song-id]', '青春コンプレックス'); await p.waitForTimeout(1200);
checks.playing = /青春コンプレックス/.test(await text('.sp-vinyl-info')) && await p.evaluate(() => Boolean(document.querySelector('.spm-tr.is-now')));
await shot('3-album-playing');
// 播放条第二行：每位歌手、专辑各是一个入口（原来整行只去第一位歌手，多位歌手时点谁都去第一位）
checks.barMetaLinks = await p.evaluate(() => {
  const links = [...document.querySelectorAll('.sp-vinyl-pod .sp-vinyl-meta .spm-artist-link')];
  return links.length >= 2 && links.some((b) => /^去「/.test(b.title)) && links.some((b) => /^去专辑「/.test(b.title));
});

await p.evaluate(() => document.querySelector('.sp-vinyl-pod button[aria-label^="播放列表"]')?.click()); await p.waitForTimeout(500);
checks.queueTab = (await visible('.spm-right')) && /自动续播/.test(await text('.spm-right')) && /播放列表/.test(await text('.spm-right'));
// 切到下一首后，上一首必须保留在播放列表原序里，不被踢出列表，且当前曲原地高亮
checks.playlistRetainsPlayed = await p.evaluate(async () => {
  const beforeTitles = [...document.querySelectorAll('.spm-right .spm-q strong')].map((n) => n.textContent.replace(/^♪\s*/, '').trim());
  if (beforeTitles.length < 2) return false;
  document.querySelector('.sp-vinyl-pod button[aria-label="下一首"]')?.click();
  await new Promise((r) => setTimeout(r, 350));
  const afterRows = [...document.querySelectorAll('.spm-right .spm-q')];
  const afterTitles = afterRows.map((r) => r.querySelector('strong')?.textContent.replace(/^♪\s*/, '').trim());
  const okKeep = afterTitles.slice(0, beforeTitles.length).join('|') === beforeTitles.join('|')
    && afterRows[0]?.classList.contains('is-played')
    && afterRows[1]?.classList.contains('is-now');
  document.querySelector('.sp-vinyl-pod button[aria-label="上一首"]')?.click();
  await new Promise((r) => setTimeout(r, 350));
  return okKeep && document.querySelectorAll('.spm-right .spm-q')[0]?.classList.contains('is-now');
});
await clickText('.spm-tabs button', '^伴听$'); await p.waitForTimeout(400);
checks.herTab = /说说这首/.test(await text('.spm-right')) && /这首是你自己点的/.test(await text('.spm-right'));
await clickText('.spm-tabs button', '^歌词$'); await p.waitForTimeout(600);
checks.lyricsTab = await visible('.spm-pane-lyrics .sp-lyrics-scroller');
// 歌词提前 / 延后：带时间轴的歌词底下有；点一下记住，再点复位
await clickText('.spm-pane-lyrics button', '^校准$'); await p.waitForTimeout(100);
await clickText('.spm-pane-lyrics .spm-offset .spm-link', '^提前 0.5 秒$'); await p.waitForTimeout(300);
checks.lyricOffset = /已提前 0\.5 秒/.test(await text('.spm-pane-lyrics .spm-offset')) && await p.evaluate(() => Object.values(JSON.parse(localStorage.getItem('hk.music.lyric.offsets') || '{}')).includes(500));
await clickText('.spm-pane-lyrics .spm-offset .spm-link', '^复位$'); await p.waitForTimeout(300);
checks.lyricOffsetReset = /原始时间/.test(await text('.spm-pane-lyrics .spm-offset'));
await clickText('.spm-pane-lyrics button', '^完成校准$');
await shot('4-library-right');

await p.evaluate(() => document.querySelector('.spm-tr[data-song-id] button[aria-label="更多操作"]')?.click()); await p.waitForTimeout(300);
checks.menu = /下一首播放/.test(await text('.spm-menu')) && /加到队列最后/.test(await text('.spm-menu')) && /去这张专辑/.test(await text('.spm-menu'));
await p.keyboard.press('ArrowDown'); await p.waitForTimeout(80);
checks.menuRovingFocus = await p.evaluate(() => /加到队列最后/.test(document.activeElement?.textContent || ''));
await p.keyboard.press('Escape'); await p.waitForTimeout(200);
checks.menuCloses = !(await p.evaluate(() => Boolean(document.querySelector('.spm-menu'))));
// F02：歌曲行直接右键出同一份操作菜单，不必先找「⋯」
await p.locator('.spm-tr[data-song-id]').first().click({ button: 'right' }); await p.waitForTimeout(250);
checks.rowRightClickMenu = /下一首播放/.test(await text('.spm-menu'));
await p.keyboard.press('Escape'); await p.waitForTimeout(200);
// F03：搜索后留存最近搜过的词，搜框清空聚焦时展现可点胶囊与清空钮
await p.fill('.spm-search input', '青春'); await p.keyboard.press('Enter'); await p.waitForTimeout(700);
await p.fill('.spm-search input', ''); await p.locator('.spm-search input').focus(); await p.waitForTimeout(150);
checks.recentSearches = /最近搜过/.test(await text('.spm-recent-searches')) && /青春/.test(await text('.spm-recent-searches'));
await p.evaluate(() => document.querySelector('.spm-recent-clear')?.click()); await p.waitForTimeout(100);
checks.recentSearchesCleared = await p.evaluate(() => Boolean(document.querySelector('.spm-recent-searches')?.hidden));
await p.evaluate(() => document.querySelector('.spm-search input')?.blur()); await p.waitForTimeout(150);

for (const [key, label, expect] of [['liked', '喜欢的歌', '喜欢的歌'], ['playlists', '全部歌单', '歌单'], ['radio', '电台', '电台'], ['brought', '库外新歌', '库外新歌']]) {
  await clickText('.spm-nav', label); await p.waitForTimeout(900);
  checks[`page_${key}`] = key === 'liked'
    ? (await text('.spm-library-head strong')).trim() === expect && /\d+ 首/.test(await text('.spm-page'))
    : new RegExp(expect).test(await text('.spm-page'));
}
// 睡眠定时：点开选一个，按钮亮起来；再点开能取消
await p.evaluate(() => document.querySelector('.sp-vinyl-pod button[aria-label="睡眠定时"]')?.click()); await p.waitForTimeout(300);
checks.sleepMenu = /15 分钟后停/.test(await text('.spm-menu')) && /放完这首就停/.test(await text('.spm-menu'));
await clickText('.spm-menu button', '^30 分钟后停$'); await p.waitForTimeout(400);
checks.sleepSet = await p.evaluate(() => { const b = document.querySelector('.sp-vinyl-pod button[aria-label*="分钟后停"]'); return Boolean(b && b.classList.contains('is-active')); });
await p.evaluate(() => document.querySelector('.sp-vinyl-pod button[aria-label*="分钟后停"]')?.click()); await p.waitForTimeout(300);
await clickText('.spm-menu button', '^取消定时$'); await p.waitForTimeout(400);
checks.sleepCleared = await p.evaluate(() => Boolean(document.querySelector('.sp-vinyl-pod button[aria-label="睡眠定时"]')));

// 听歌足迹页；歌曲菜单里的「以后少放这首」记到「虹夏接着放」页，可以取消
await clickText('.spm-nav', '^听歌足迹$'); await p.waitForTimeout(1200);
checks.historyPage = /听歌足迹/.test(await text('.spm-head'));
await clickText('.spm-nav', '^喜欢的歌'); await p.waitForTimeout(900);
await p.evaluate(() => document.querySelector('.spm-tr[data-song-id] button[aria-label="更多操作"]')?.click()); await p.waitForTimeout(300);
checks.menuNewItems = /从此首起自动续播/.test(await text('.spm-menu')) && /以后少放这首/.test(await text('.spm-menu'));
await clickText('.spm-menu button', '以后少放这首'); await p.waitForTimeout(900);
await clickText('.spm-nav', '^电台$'); await p.waitForTimeout(1200);
await p.evaluate(() => { const d = document.querySelector('details.spm-radio-settings'); if (d) d.open = true; }); await p.waitForTimeout(150);
checks.avoidListed = /少放的歌/.test(await text('.spm-page')) && /青春コンプレックス/.test(await text('.spm-avoid'));
await clickText('.spm-avoid .spm-link', '^(取消|恢复)$'); await p.waitForTimeout(1200);
await p.evaluate(() => { const d = document.querySelector('details.spm-radio-settings'); if (d) d.open = true; }); await p.waitForTimeout(100);
checks.toastHasNoNull = !/null/.test(await text('#toast-host'));        // 提示条末尾曾经多出「null」
checks.avoidCleared = /还没有/.test(await text('.spm-page')) && !(await p.evaluate(() => Boolean(document.querySelector('.spm-avoid'))));

// 顶栏的音乐胶囊：在别的界面里出现，能暂停，点了回听歌页；在听歌页里不出现
checks.capsuleHiddenHere = !(await visible('.spm-capsule'));
await p.keyboard.press('1'); await p.waitForTimeout(1200);
// 2026-11-22：宽屏上播放、下一首并到左上角歌名后面，鼠标移上去才出来；右上角那一份让位
checks.capsuleRightHiddenOnWide = !(await visible('.spm-capsule'));
await p.hover('.sp-top-left'); await p.waitForTimeout(300);
checks.capsuleOnDesk = await p.evaluate(() => {
  const c = document.querySelector('.sp-top-left .spm-capsule-inline');
  const n = c?.querySelector('button[aria-label="下一首"]');
  return Boolean(c && !c.hidden && n && n.getBoundingClientRect().width > 20 && Number(getComputedStyle(c).opacity) > 0.9);
});
await p.mouse.move(700, 500); await p.waitForTimeout(300);
checks.capsuleFoldsBack = await p.evaluate(() => document.querySelector('.sp-top-left .spm-capsule-inline').getBoundingClientRect().width < 2);
await shot('7-capsule-on-desk');
// 左上角的顶栏歌词（2026-11-12）：歌名和歌手在这里，假曲库的词从 0 秒就有第一句，所以也有正在唱的那一句；点它回听歌页
checks.topLyric = await p.evaluate(() => {
  const x = document.querySelector('.spm-topline');
  if (!x || x.hidden || !x.getClientRects().length) return false;
  const r = x.getBoundingClientRect();
  return /青春コンプレックス · 結束バンド/.test(x.querySelector('.spm-tl-title').textContent) && x.classList.contains('has-line')
    && x.querySelector('.spm-tl-line').textContent === '一行' && r.left < 120 && r.top < 60 && !document.querySelector('.spm-capsule img');
});
await p.evaluate(() => document.querySelector('.spm-topline')?.click()); await p.waitForTimeout(400);
// 2026-11-14：点左上角应弹出悬浮小组件，不直接跳进听歌页
checks.toplineOpensPopover = await p.evaluate(() => {
  const pop = document.querySelector('.os-music-popover');
  return Boolean(pop && !pop.hidden) && document.querySelector('.hk-space-root')?.dataset.posture === 'desk';
});
// 2026-11-15：悬浮小组件对齐二级浮层（暗纱挡字、无毛玻璃、琥珀播放键）
checks.popoverAesthetics = await p.evaluate(() => {
  const pop = document.querySelector('.hk-space-root .os-music-popover');
  if (!pop || pop.hidden) return false;
  const cs = getComputedStyle(pop);
  const play = pop.querySelector('.omp-icon-btn.is-play');
  const playBg = play ? getComputedStyle(play).backgroundColor : '';
  const noBlur = (cs.backdropFilter === 'none' || cs.backdropFilter === '')
    && ((cs.webkitBackdropFilter || 'none') === 'none' || cs.webkitBackdropFilter === '');
  const denseVeil = /rgba?\(\s*1[26],\s*1[02],\s*(?:10|9),\s*0\.(?:8[6-9]|9[0-9])/.test(cs.backgroundImage)
    || /0\.9[0-4]/.test(cs.backgroundImage);
  const amberPlay = /rgb\(\s*232,\s*164,\s*90\s*\)/.test(playBg);
  return noBlur && denseVeil && amberPlay && cs.boxShadow === 'none';
});
await p.evaluate(() => document.querySelector('.os-music-popover .omp-open-lib')?.click()); await p.waitForTimeout(1200);
checks.capsuleOpensMusic = await p.evaluate(() => document.querySelector('.hk-space-root')?.dataset.posture === 'music');

// 整个曲库：专辑（换排序）、歌手（筛名字）、歌曲
await clickText('.spm-nav', '^专辑$'); await p.waitForTimeout(1200);
checks.albumsPage = /按名字/.test(await text('.spm-page')) && /結束バンド/.test(await text('.spm-shelf')) && /就这些，1 张/.test(await text('.spm-more'));
await clickText('.spm-page .sp-chip-btn', '^按名字$'); await p.waitForTimeout(900);
checks.albumsSort = await p.evaluate(() => [...document.querySelectorAll('.spm-page .sp-chip-btn.is-active')].some((x) => x.textContent.trim() === '按名字'));
await clickText('.spm-nav', '^歌手$'); await p.waitForTimeout(1000);
checks.artistsPage = /1 位/.test(await text('.spm-head')) && /結束バンド/.test(await text('.spm-shelf'));
await p.fill('.spm-page input[aria-label="筛歌手名"]', '没有这个人'); await p.waitForTimeout(300);
checks.artistsFilter = /没有这个名字的歌手/.test(await text('.spm-page'));
// 音乐人页（2026-11-18）：大照片 + 名字 + 播放；「歌曲 / 专辑」两栏；曲库里他的歌一首一行
await p.fill('.spm-page input[aria-label="筛歌手名"]', ''); await p.waitForTimeout(300);
await p.click('.spm-shelf .spm-card.is-round'); await p.waitForTimeout(1500);
checks.artistHero = /結束バンド/.test(await text('.spa-hero h1')) && /播放/.test(await text('.spa-hero')) && /曲库里 2 首/.test(await text('.spa-meta'))
  && !/null/.test(await text('.spa-page'));
checks.artistSongs = /歌曲\s*2/.test(await text('.spa-tabs')) && await p.evaluate(() => document.querySelectorAll('.spa-body .spm-tr[data-song-id]').length) === 2
  && /青春コンプレックス/.test(await text('.spa-body'));
await shot('artist-songs');
await clickText('.spa-tab', '^专辑'); await p.waitForTimeout(500);
checks.artistAlbums = await p.evaluate(() => document.querySelectorAll('.spa-body .spm-shelf .spm-card').length) === 1 && /曲库/.test(await text('.spa-body .spa-own'));
await shot('artist-albums');
await clickText('.spm-nav', '^歌曲$'); await p.waitForTimeout(1000);
const rowCount = () => p.evaluate(() => document.querySelectorAll('.spm-tr[data-song-id]').length);
const firstTitle = () => p.evaluate(() => document.querySelector('.spm-tr[data-song-id] .spm-t')?.innerText?.trim() || '');
const activeSort = () => p.evaluate(() => [...document.querySelectorAll('.spm-page .sp-chip-btn.is-active')].map((x) => x.textContent.trim()));
checks.songsRandom = /曲库共 250 首/.test(await text('.spm-head')) && /这一批是洗过的/.test(await text('.spm-head'))
  && /洗牌/.test(await text('.spm-tracks')) && /换一批/.test(await text('.spm-page')) && (await activeSort()).includes('随机');
const shuffled = await text('.spm-tracks');
await clickText('.spm-page .sp-chip-btn', '^换一批$'); await p.waitForTimeout(900);
checks.songsReshuffle = (await text('.spm-tracks')) !== shuffled && /洗牌/.test(await text('.spm-tracks')) && /这一批/.test(await text('.spm-more'));
await clickText('.spm-page .sp-chip-btn', '^按名称$'); await p.waitForTimeout(900);
checks.songsName = (await rowCount()) >= 100 && /曲库共 250 首/.test(await text('.spm-head')) && /按歌名排/.test(await text('.spm-head'))
  && /ギターと孤独と蒼い惑星/.test(await text('.spm-tracks')) && (await activeSort()).includes('按名称');
// 曲库按视口挂载歌曲行。分段翻到末页，按 ID 验证所有曲目都出现过，返回后第一首仍可用。
const mountedIds = () => p.locator('.spm-page .spm-tr[data-song-id]').evaluateAll(rows => rows.map(r => r.dataset.songId));
const initialIds = await mountedIds();
const seenIds = new Set(initialIds);
for (let i = 0; i < 8; i++) {
  await p.evaluate(() => document.querySelector('.spm-more')?.scrollIntoView({ block: 'end' }));
  await p.waitForTimeout(450);
  for (const id of await mountedIds()) seenIds.add(id);
  if (seenIds.size === 250 && /就这些，250 首/.test(await text('.spm-more'))) break;
}
checks.songsAll = seenIds.size === 250 && /就这些，250 首/.test(await text('.spm-more'));
await p.locator('.spm-page').evaluate(page => { page.scrollTop = 0; });
await p.waitForFunction(id => document.querySelector('.spm-page .spm-tr[data-song-id]')?.dataset.songId === id, initialIds[0]);
checks.songsReturn = (await mountedIds()).length < seenIds.size;
await clickText('.spm-page .sp-chip-btn', '^最近加入$'); await p.waitForTimeout(800);
checks.songsNewest = (await firstTitle()) === '新来的一首' && /最近加入的在前/.test(await text('.spm-head'));
await clickText('.spm-page .sp-chip-btn', '^常听$'); await p.waitForTimeout(800);
checks.songsFrequent = (await firstTitle()) === '常听的一首' && /听得最多的在前/.test(await text('.spm-head'));
await clickText('.spm-page .sp-chip-btn', '^按名称$'); await p.waitForTimeout(800);
checks.songsPage = /ギターと孤独と蒼い惑星/.test(await text('.spm-tracks'));
// 队列不设上限（2026-11-18）：页面上只取到前 100 首，点一首放，剩下的在后台接着取进队列，整个曲库 250 首都排上
await p.evaluate(() => document.querySelector('.spm-tr[data-song-id]')?.click());
for (let i = 0; i < 12; i++) {
  await p.waitForTimeout(400);
  if (await p.evaluate(async () => { const v = performance.getEntriesByType('resource').map((e) => e.name).find((n) => /os-music\.js/.test(n)); return (await import(v)).musicPlayer.snapshot().queue.length; }) >= 250) break;
}
checks.songsQueueWhole = await p.evaluate(async () => { const v = performance.getEntriesByType('resource').map((e) => e.name).find((n) => /os-music\.js/.test(n)); const s = (await import(v)).musicPlayer.snapshot(); return s.queue.length === 250 && new Set(s.queue.map((x) => x.id)).size === 250 && s.index === 0; });
// 撤销这一下，回到原来的队列：后面的检查按原来的队列写的
await p.evaluate(async () => { const v = performance.getEntriesByType('resource').map((e) => e.name).find((n) => /os-music\.js/.test(n)); await (await import(v)).musicPlayer.command('undo'); });
await p.waitForTimeout(400);

// ---------- 操作顺手（2026-11-12 晚，用户同意改的九条） ----------
const player = () => p.evaluate(async () => { const v = performance.getEntriesByType('resource').map((e) => e.name).find((n) => /os-music\.js/.test(n)); const s = (await import(v)).musicPlayer.snapshot(); return { index: s.index, ids: s.queue.map((x) => x.id), volume: s.volume, id: s.song?.id }; });
// 曲目行有「下一首播放」：单击一行照旧是马上放（预期这没问题），不想打断的点这个，排在正在放的后面
{
  const before = await player();
  await p.evaluate(() => [...document.querySelectorAll('.spm-tr[data-song-id]')].find((r) => /ギターと孤独/.test(r.textContent))?.querySelector('.spm-next-btn')?.click());
  await p.waitForTimeout(500);
  const after = await player();
  checks.rowPlayNext = after.id === before.id && after.ids[after.index + 1] === 'so2';
}
// 点过按钮以后空格还是播放/暂停，不会把那个按钮再按一次；顶栏的按钮不受影响
checks.spaceAlwaysToggles = await p.evaluate(() => {
  const fire = (node) => { const ev = new KeyboardEvent('keydown', { key: ' ', bubbles: true, cancelable: true }); node.dispatchEvent(ev); return ev.defaultPrevented; };
  const next = document.querySelector('.sp-vinyl-pod button[aria-label="下一首"]'); next.focus();
  const onButton = fire(next);
  const up = new KeyboardEvent('keyup', { key: ' ', bubbles: true, cancelable: true }); next.dispatchEvent(up);
  const onSlider = fire(document.querySelector('.sp-vinyl-pod .sp-seek-row input'));
  const onTopBar = fire(document.querySelector('.sp-chat-toggle'));
  const typing = fire(document.querySelector('.spm-search input'));
  return onButton && up.defaultPrevented && onSlider && !onTopBar && !typing;
});
await p.waitForTimeout(300);
// 喇叭能点：静音，再点恢复
{
  await p.evaluate(() => document.querySelector('.sp-vinyl-pod .spm-vol-btn')?.click()); await p.waitForTimeout(200);
  const muted = (await player()).volume === 0 && await p.evaluate(() => document.querySelector('.sp-vinyl-pod .spm-vol-btn').getAttribute('aria-label') === '取消静音');
  await p.evaluate(() => document.querySelector('.sp-vinyl-pod .spm-vol-btn')?.click()); await p.waitForTimeout(200);
  checks.muteToggle = muted && (await player()).volume > 0;
}
// 拖进度条：拖的时候只是预览（时间跟着变），松手才跳
checks.seekPreview = await p.evaluate(() => {
  const s = document.querySelector('.sp-vinyl-pod .sp-seek-row input'); const cur = document.querySelector('.sp-vinyl-pod .sp-seek-row .num');
  s.value = '500'; s.dispatchEvent(new Event('input', { bubbles: true }));
  const shown = cur.textContent;
  s.dispatchEvent(new Event('change', { bubbles: true }));
  return shown === '1:42';                         // 3:24 的一半
});
// 浏览器后退：曲库里往里翻了几页就能退几页，再退回到清爽界面；页面上的「返回」走的是同一条路
{
  await clickText('.spm-nav', '^专辑$'); await p.waitForTimeout(900);
  await clickText('.spm-card', '結束バンド'); await p.waitForTimeout(900);
  const inAlbum = /专辑/.test(await text('.spm-hero'));
  await p.goBack(); await p.waitForTimeout(700);
  const backToAlbums = /按名字/.test(await text('.spm-page')) && (await mode()) === 'library';
  await clickText('.spm-card', '結束バンド'); await p.waitForTimeout(900);
  await clickText('.spm-page .sp-chip-btn', '^返回$'); await p.waitForTimeout(700);
  checks.browserBack = inAlbum && backToAlbums && /按名字/.test(await text('.spm-page')) && new URL(p.url()).hash === '#/space/music';   // 11-15 起切页写进地址
}
// 切回歌词后，歌名仍能去这张专辑；清爽界面里也有「…」菜单
{
  await p.evaluate(() => document.querySelector('.spm-to-clean')?.click()); await p.waitForTimeout(800);
  const toClean = (await mode()) === 'clean';
  const podMenu = await p.evaluate(() => Boolean(document.querySelector('.sp-vinyl-pod .spm-pod-more')));
  await p.evaluate(() => document.querySelector('.sp-vinyl-title .spm-linkish')?.click()); await p.waitForTimeout(1000);
  checks.coverTitleLinks = toClean && podMenu && (await mode()) === 'library' && /专辑/.test(await text('.spm-hero')) && /結束バンド/.test(await text('.spm-hero'));
}
// Esc 一层层收：右栏 → 回清爽界面；从清爽界面进曲库后，浏览器后退也回清爽
{
  await p.evaluate(() => document.activeElement?.blur?.());
  if (!(await visible('.spm-right'))) { await p.evaluate(() => document.querySelector('.sp-vinyl-pod .spm-act-queue')?.click()); await p.waitForTimeout(300); }
  const rightOpen = await visible('.spm-right');
  await p.keyboard.press('Escape'); await p.waitForTimeout(300);
  const rightClosed = !(await visible('.spm-right')) && (await mode()) === 'library';
  await p.keyboard.press('Escape'); await p.waitForTimeout(600);
  const escClean = (await mode()) === 'clean';
  await clickText('.sp-vinyl-pod .sp-chip-btn', '^曲库$'); await p.waitForTimeout(800);
  await p.goBack(); await p.waitForTimeout(700);
  checks.escAndBackToClean = rightOpen && rightClosed && escClean && (await mode()) === 'clean' && new URL(p.url()).hash === '#/space/music';   // 11-15 起切页写进地址
}
// 在听歌页按 /：去搜歌（不是全站速查）
{
  await p.keyboard.press('/'); await p.waitForTimeout(700);
  checks.slashSearchesMusic = (await mode()) === 'library' && await p.evaluate(() => document.activeElement === document.querySelector('.spm-search input') && !document.querySelector('dialog[open]'));
  await p.evaluate(() => document.activeElement?.blur?.());
}
// 「跟她说话」和她在音乐里做的事用不同的图：唱机舱的「说说这首」是星标，顶栏的「说话」不能也是它
// （2026-11-13 顶栏「说话」从气泡换成她的头像，是图片不是矢量图：拿图片地址比）
checks.bubbleOnlyForChat = await p.evaluate(() => {
  const d = (node) => node?.querySelector('svg path')?.getAttribute('d') || node?.querySelector('img')?.getAttribute('src') || '';
  const chat = d(document.querySelector('.sp-chat-toggle'));
  const say = d([...document.querySelectorAll('.sp-vinyl-pod .sp-chip-btn')].find((x) => /说说这首/.test(x.textContent)));
  return Boolean(chat && say) && say !== chat;
});

// 回归（11-28）：唱机舱曲绘抽屉首屏精简，主动展开才出现全部现行画风。
const styleNames = await p.evaluate(async () => (await import('/static/space/music-song-art.js')).STYLE_CATALOG.map(([, name]) => name));
await p.evaluate(() => document.querySelector('.sp-vinyl-pod .spm-song-art-more')?.click()); await p.waitForTimeout(300);
await p.locator('.spm-pop-choices [data-choice="style"]').click();
checks.songArtMenu = /智能配歌/.test(await text('.spm-art-menu')) && /随心轮换/.test(await text('.spm-art-menu'))
  && await p.locator('.spm-art-menu .spm-style-tray').isVisible();
const listedStyles = (await p.locator('.spm-art-menu .spm-style-fam-row .spm-art-chips button').allTextContents()).map(s => s.trim());
checks.songArtAllStylesListed = JSON.stringify(listedStyles.sort()) === JSON.stringify(styleNames.sort());
await clickText('.spm-art-menu button', '^彩铅水粉绘本$'); await p.waitForTimeout(600);
checks.songArtFixedPicked = await p.evaluate(() => [...document.querySelectorAll('.spm-art-menu [role="menuitemradio"][aria-checked="true"]')].some((b) => b.textContent.trim() === '彩铅水粉绘本'));
checks.songArtStylePicked = checks.songArtFixedPicked;
await shot('art-menu-fixed');
// 切「随心轮换」时支持在展开的 22 款面板中圈选参与轮换的画风
await clickText('.spm-art-menu button', '^随心轮换$'); await p.waitForTimeout(600);
await shot('art-menu');
checks.songArtRangeRow = await p.evaluate(() => [...document.querySelectorAll('.spm-art-menu [role="menuitemradio"][aria-checked="true"]')].some((b) => b.textContent.trim() === '随心轮换'))
  && /色粉斑驳点彩/.test(await text('.spm-art-menu'));
checks.songArtMenuFits = await p.evaluate(() => { const r = document.querySelector('.spm-art-menu').getBoundingClientRect(); return r.top >= 0 && r.bottom <= innerHeight && r.left >= 0 && r.right <= innerWidth; });
// 点右上角齿轮「默认规则」进入低频全局设置：自动画 / 听满 / 当壁纸 / 其他
await p.getByRole('button', {name: '默认规则', exact: true}).click();
checks.songArtGroups = await p.evaluate(() => {
  const rows = [...document.querySelectorAll('.spm-art-menu .spm-art-row')].map((r) => r.querySelector('.spm-menu-label')?.textContent);
  const one = (label) => [...document.querySelectorAll('.spm-art-menu .spm-art-row')].find((r) => r.querySelector('.spm-menu-label')?.textContent === label)
    ?.querySelectorAll('[role="menuitemradio"][aria-checked="true"]').length === 1;
  return ['自动画', '当壁纸', '其他'].every((l) => rows.includes(l)) && one('自动画') && one('当壁纸');
});
const afterRow = () => p.evaluate(() => {
  const row = [...document.querySelectorAll('.spm-art-menu .spm-art-row')].find((r) => r.querySelector('.spm-menu-label')?.textContent === '听满');
  const radios = row ? [...row.querySelectorAll('[role="menuitemradio"]')] : [];
  return { n: radios.length, on: radios.filter((b) => b.getAttribute('aria-checked') === 'true').map((b) => b.textContent) };
});
const after0 = await afterRow();
await clickText('.spm-art-menu button', '^30 秒$'); await p.waitForTimeout(600);
const after1 = await afterRow();
await clickText('.spm-art-menu button', '^10 秒$'); await p.waitForTimeout(600);
checks.songArtAutoAfterRow = after0.n === 5 && after0.on.join() === '10 秒' && after1.on.join() === '30 秒' && (await afterRow()).on.join() === '10 秒';
checks.songArtMenuFitsWithAfter = await p.evaluate(() => { const r = document.querySelector('.spm-art-menu').getBoundingClientRect(); return r.top >= 0 && r.bottom <= innerHeight && r.left >= 0 && r.right <= innerWidth; });
await shot('art-menu-after');
await clickText('.spm-art-menu button', '返回'); await p.waitForTimeout(300);
await clickText('.spm-art-menu button', '^胶片水彩$'); await p.waitForTimeout(600);
await p.keyboard.press('Escape'); await p.evaluate(() => document.body.click()); await p.mouse.click(5, 5); await p.waitForTimeout(300);
checks.songArtButtonKeepsIcon = await p.evaluate(() => {
  const btns = [...document.querySelectorAll('.spm-song-art')];
  return btns.length >= 1 && btns.every((b) => b.querySelector('.sp-ico svg') && b.textContent.trim() === '曲绘');
});
// 歌单：新建 → 从歌曲菜单加进去 → 改名 → 移出 → 删除
await clickText('.spm-nav', '全部歌单'); await p.waitForTimeout(900);
await p.fill('.spm-page input[aria-label="新歌单的名字"]', '傍晚听'); await p.keyboard.press('Enter'); await p.waitForTimeout(1500);
checks.playlistCreated = /傍晚听/.test(await text('.spm-page')) && /傍晚听/.test(await text('.spm-side'));
await clickText('.spm-nav', '^歌曲$'); await p.waitForTimeout(800);
await clickText('.spm-page .sp-chip-btn', '^按名称$'); await p.waitForTimeout(800);   // 打开歌曲页先是洗过的一批，so2 在按名称里
await p.evaluate(() => document.querySelector('.spm-tr[data-song-id="so2"] button[aria-label="更多操作"]')?.click()); await p.waitForTimeout(300);
await clickText('.spm-menu button', '加入歌单'); await p.waitForTimeout(300);
checks.menuLists = /傍晚听/.test(await text('.spm-menu')) && /新建并加入/.test(await text('.spm-menu')) && !/夜里听.*夜里听/.test(await text('.spm-menu'));
await clickText('.spm-menu button', '^傍晚听$'); await p.waitForTimeout(1500);
await clickText('.spm-side .spm-nav', '傍晚听'); await p.waitForTimeout(1200);
checks.playlistHasSong = /ギターと孤独と蒼い惑星/.test(await text('.spm-tracks')) && /改名/.test(await text('.spm-head')) && /删除/.test(await text('.spm-head'));
await clickText('.spm-head .sp-chip-btn', '^改名$'); await p.waitForTimeout(200);
await p.fill('.spm-page input[aria-label="歌单的新名字"]', '夜里写东西'); await p.keyboard.press('Enter'); await p.waitForTimeout(1500);
checks.playlistRenamed = /夜里写东西/.test(await text('.spm-head')) && /夜里写东西/.test(await text('.spm-side'));
await p.evaluate(() => document.querySelector('.spm-tr[data-song-id] button[aria-label="更多操作"]')?.click()); await p.waitForTimeout(300);
await clickText('.spm-menu button', '从这张歌单移出'); await p.waitForTimeout(1500);
checks.playlistEmptied = /这张歌单还是空的/.test(await text('.spm-page'));
await clickText('.spm-head .sp-chip-btn', '^删除$'); await p.waitForTimeout(400);
checks.deleteAsks = /找不回来/.test(await text('dialog.ui-alert'));
await clickText('dialog.ui-alert button', '^删掉$'); await p.waitForTimeout(1500);
checks.playlistDeleted = !/夜里写东西/.test(await text('.spm-side')) && /歌单/.test(await text('.spm-head'));
// 曲库自动编的和她带歌用的歌单不给改名、删除
await clickText('.spm-side .spm-nav', '夜里听'); await p.waitForTimeout(900);
checks.ownListEditable = /改名/.test(await text('.spm-head'));

await p.fill('.spm-search input', '青春'); await p.waitForTimeout(1300);
checks.search = /搜「青春」/.test(await text('.spm-page'));
await shot('5-search');

checks.toCleanIsLabelled = await p.evaluate(() => /^歌词$/.test(document.querySelector('.spm-to-clean')?.textContent.trim()));      // 和清爽界面里的「曲库」对着，都带字
await p.evaluate(() => document.querySelector('.spm-to-clean')?.click()); await p.waitForTimeout(900);
checks.backToClean = (await mode()) === 'clean' && /青春コンプレックス/.test(await text('.sp-vinyl-pod')) && !(await visible('.spm-main'));
await clickText('.sp-vinyl-pod .sp-chip-btn', '^播放列表$'); await p.waitForTimeout(500);
checks.cleanDrawer = (await visible('.spm-right')) && (await mode()) === 'clean';
await shot('6-clean-queue');
// 播放列表里拖着调顺序
checks.queueDrag = await p.evaluate(async () => {
  const v = performance.getEntriesByType('resource').map((e) => e.name).find((n) => /os-music\.js/.test(n));
  const m = await import(v);
  await m.musicPlayer.command('enqueue', { song: { id: 'so1', title: '青春コンプレックス' } });
  await m.musicPlayer.command('enqueue', { song: { id: 'so-x', title: '拖我' } });
  await new Promise((r) => setTimeout(r, 300));
  const rows = [...document.querySelectorAll('.spm-right .spm-q')];
  const nowPos = rows.findIndex((r) => r.classList.contains('is-now'));
  const from = rows.find((r) => /拖我/.test(r.textContent));
  const to = rows[nowPos + 1];
  if (!from || !to || from === to || from.getAttribute('draggable') !== 'true') return false;
  const dt = new DataTransfer();
  from.dispatchEvent(new DragEvent('dragstart', { bubbles: true, dataTransfer: dt }));
  to.dispatchEvent(new DragEvent('dragover', { bubbles: true, cancelable: true, dataTransfer: dt }));
  to.dispatchEvent(new DragEvent('drop', { bubbles: true, cancelable: true, dataTransfer: dt }));
  await new Promise((r) => setTimeout(r, 300));
  const s = m.musicPlayer.snapshot();
  return s.queue[s.index + 1]?.id === 'so-x';
});
// 歌词（2026-11-12 重做）：这次重新打开时让歌词接口给一份带逐字时间的词，看定轨、逐字、间奏三样都画出来
await p.route('**/api/music/lyrics/**', (route) => route.fulfill({ contentType: 'application/json', body: JSON.stringify({ synced: true, source: 'netease', lines: [
  { t: 0, text: 'Do you remember', d: 2400, w: [[0, 600, 'Do '], [600, 600, 'you '], [1200, 1200, 'remember']], sub: '你还记得吗' },
  { t: 15000, text: '九月的那一夜', d: 3000, w: [[0, 1500, '九月的'], [1500, 1500, '那一夜']] },
  { t: 19000, text: '只有行时间的一句' },
] }) }));
// 从头开唱：前面拖进度条那一步把位置停在了一半（1:42），重开会接着那儿放，正在唱的是最后一句（没有逐字时间），下面等逐字就永远等不到
await p.evaluate(async () => {
  const v = performance.getEntriesByType('resource').map((e) => e.name).find((n) => /os-music\.js/.test(n));
  await (await import(v)).musicPlayer.command('seek', { seconds: 0 });
});
await p.waitForTimeout(300);
await p.reload();
await p.waitForSelector('.hk-space-root', { timeout: 20000 });
await p.keyboard.press('2');
await p.waitForFunction(() => {
  const w = document.querySelector('.sp-lyrics-stage .sp-lyric-row.is-current .sp-lyric-w');
  return Boolean(w && w.style.getPropertyValue('--p') !== '');
}, { timeout: 15000 });
checks.remembersMode = (await mode()) === 'clean';
checks.lyricsRail = await p.evaluate(() => {
  const sc = document.querySelector('.sp-lyrics-stage .sp-lyrics-scroller');
  const cur = sc?.querySelector('.sp-lyric-row.is-current');
  if (!sc || !cur || !sc.classList.contains('is-synced')) return false;
  // 正在唱的那一句停在容器四成高的地方（差不超过一行）
  const box = sc.getBoundingClientRect(), r = cur.getBoundingClientRect();
  const at = (r.top + r.height / 2 - box.top) / box.height;
  return cur.getAttribute('data-d') === '0' && Math.abs(at - 0.42) < 0.08 && Boolean(sc.querySelector('.sp-lyric-row[data-d="1"]'));
});
checks.lyricsWords = await p.evaluate(() => {
  const cur = document.querySelector('.sp-lyrics-stage .sp-lyric-row.is-current');
  const ws = [...(cur?.querySelectorAll('.sp-lyric-w') || [])];
  return ws.length === 3 && ws.map((w) => w.getAttribute('data-t')).join('|') === 'Do|you|remember'
    && cur.querySelector('.sp-lyric-jp').textContent === 'Do you remember' && ws[0].style.getPropertyValue('--p') !== ''
    && cur.querySelector('.sp-lyric-zh')?.textContent === '你还记得吗';
});
checks.lyricsGap = await p.evaluate(() => {
  const rows = [...document.querySelectorAll('.sp-lyrics-stage .sp-lyric-row')];
  // 第一句 2.4 秒唱完，下一句 15 秒才来：中间是间奏的三个点；没有逐字时间的那句不拆字
  return rows.length === 4 && rows[1].classList.contains('is-gap') && rows[1].querySelectorAll('.sp-lyric-dots i').length === 3
    && !rows[3].querySelector('.sp-lyric-w');
});
await shot('12-lyrics-words');

// 歌词跟着播放走：假装在放（假曲库放不出声），看逐字在两次播放位置之间自己往前推、间奏点出来、换句以后新的一句回到定轨上
checks.lyricsFollow = await p.evaluate(async () => {
  const v = performance.getEntriesByType('resource').map((e) => e.name).find((n) => /os-music\.js/.test(n));
  const m = await import(v);
  const a = m.musicPlayer.audio;
  let t0 = performance.now(), from = 0;
  Object.defineProperty(a, 'currentTime', { configurable: true, get: () => from + (performance.now() - t0) / 1000 });
  Object.defineProperty(a, 'paused', { configurable: true, get: () => false });
  a.dispatchEvent(new Event('playing'));
  window.__lyrTick = setInterval(() => a.dispatchEvent(new Event('timeupdate')), 250);
  window.__lyrJump = (s) => { from = s; t0 = performance.now(); a.dispatchEvent(new Event('timeupdate')); };
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const stage = document.querySelector('.sp-lyrics-stage');
  const pv = (i) => Number(stage.querySelectorAll('.sp-lyric-row.is-current .sp-lyric-w')[i]?.style.getPropertyValue('--p') || -1);
  // 机器忙时第一次跳到 1.3 秒可能还没画上逐字，再跳一次；一直没有 --p 仍然算失败
  let r1 = -1, r2 = -1, words = false;
  for (let i = 0; i < 4 && !words; i++) {
    window.__lyrJump(1.3);
    await wait(120);
    r1 = pv(2);
    await wait(130);                     // 这 130 毫秒里没有新的播放位置进来，全靠自己按时间推
    r2 = pv(2);
    words = pv(0) === 1 && pv(1) === 1 && r1 > 0 && r2 > r1 && r2 < 1;
    if (!words) await wait(200);
  }
  window.__lyrJump(6);
  await wait(500);
  const gap = Boolean(stage.querySelector('.sp-lyric-row.is-gap.is-current')) && Number(stage.querySelector('.sp-lyric-row.is-gap.is-current .sp-lyric-dots i').style.opacity) > 0.9;
  window.__lyrJump(15.2);
  await wait(1300);
  const cur = stage.querySelector('.sp-lyric-row.is-current');
  const sc = stage.querySelector('.sp-lyrics-scroller');
  const box = sc.getBoundingClientRect(), r = cur.getBoundingClientRect();
  const next = cur.textContent === '九月的那一夜' && Math.abs((r.top + r.height / 2 - box.top) / box.height - 0.42) < 0.08
    && stage.querySelectorAll('.sp-lyric-row.is-past').length === 2;
  return { words, gap, next, r1, r2 };
});
await shot('13-lyrics-following');
await p.evaluate(() => clearInterval(window.__lyrTick));
{
  const f = checks.lyricsFollow;
  checks.lyricsFollow = Boolean(f.words && f.gap && f.next);
  if (!checks.lyricsFollow) errors.push(`lyricsFollow ${JSON.stringify(f)}`);
}
await p.unroute('**/api/music/lyrics/**');
checks.noChatLineButton = !(await p.evaluate(() => Boolean(document.querySelector('.sp-lyric-chat-btn'))));     // 歌词行上的「聊这句」拿掉了

// 外壳（2026-11-12）：没有左上标识；导航只留图标；和虹夏说话的那一栏平时收着，⌘K 或顶栏按钮叫出来，Esc 收起
const fx = await ctx.newPage();
fx.on('pageerror', (e) => errors.push('fixture: ' + String(e).slice(0, 240)));
const fxVisible = (sel) => fx.evaluate((s) => { const x = document.querySelector(s); return Boolean(x && !x.hidden && x.getClientRects().length); }, sel);
const fxShot = async (name) => { if (SHOTS) await fx.screenshot({ path: path.join(SHOTS, `${name}.png`) }); };
await fx.goto(`${BASE}/#/space?fixture=1`); await fx.waitForTimeout(2800);
checks.noBrand = !(await fx.evaluate(() => Boolean(document.querySelector('.sp-brand-cluster'))));
checks.tabsIconOnly = await fx.evaluate(() => { const tabs = [...document.querySelectorAll('.sp-posture-tab')]; return tabs.length >= 4 && tabs.every((t) => { const l = t.querySelector('.sp-tab-label'); return (!l || getComputedStyle(l).display === 'none') && Boolean(t.getAttribute('aria-label')) && Boolean(t.querySelector('svg')); }); });
checks.chatHiddenByDefault = !(await fxVisible('.sp-omni-bar'));
const deskTop = () => fx.evaluate(() => Math.round(document.querySelector('.sp-stage-main > *')?.getBoundingClientRect().top ?? -1) + ':' + Math.round(document.querySelector('.sp-desk-column, .sp-stage-main > * > *')?.getBoundingClientRect().top ?? -1));
const topBefore = await deskTop();
await fxShot('8-desk');
await fx.keyboard.press('Control+k'); await fx.waitForTimeout(400);
checks.chatDoesNotShiftPage = (await deskTop()) === topBefore;          // 原来对话栏占一行，一叫出来整页内容往上跳一截
checks.chatSummonedByKey = (await fxVisible('.sp-omni-bar')) && await fx.evaluate(() => document.activeElement?.classList.contains('sp-omni-input'));
await fxShot('9-desk-chat');
await fx.keyboard.press('Escape'); await fx.waitForTimeout(300);
checks.chatDismissedByEsc = !(await fxVisible('.sp-omni-bar'));
await fx.evaluate(() => document.querySelector('.sp-chat-toggle')?.click()); await fx.waitForTimeout(300);
checks.chatSummonedByButton = (await fxVisible('.sp-omni-bar')) && await fx.evaluate(() => document.querySelector('.sp-chat-toggle')?.getAttribute('aria-pressed') === 'true');
await fx.evaluate(() => document.querySelector('.sp-chat-toggle')?.click()); await fx.waitForTimeout(300);
checks.chatToggledOff = !(await fxVisible('.sp-omni-bar'));
await fx.evaluate(() => { if (document.activeElement instanceof HTMLElement) document.activeElement.blur(); });
await fx.keyboard.press('6');   // 经济
await fx.waitForSelector('.hk-space-root[data-board="economy"] .sp-obs-column');
await fx.waitForTimeout(1500);
await fxShot('10-observatory');
await fx.locator('.sp-more-nav-btn').click();
await fx.locator('[data-launch="growth"]').click();
await fx.waitForSelector('.hk-space-root[data-posture="growth"] .sp-growth');
await fx.waitForTimeout(1500);
await fxShot('11-growth');
checks.otherPosturesOpen = await fx.evaluate(() => document.querySelector('.hk-space-root')?.dataset.posture === 'growth');
await ctx.close(); await b.close();
console.log(JSON.stringify({ errors, checks }));
