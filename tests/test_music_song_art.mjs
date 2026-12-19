import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createMusicEngine } from '../hakoniwa/static/views/music-engine.js';
import {
  createSongArt, applySongArtPrefs, songArtPrefs, songArtState, songArtMeta, songArtQueue,
  toggleSongArt, hideSongArt, toggleSongArtStar, cancelSongArtQueueItem,
  redrawSongArt, batchDrawSongArt, suspendSongArt, syncSongArtCleared, cycleSongArt, AUTO_AFTER_SECONDS,
  parkSongArt, unparkSongArt, bindAtelierSongArt, repairSongArtImage, REPAIR_QUICK_CHIPS, resolveSongArtOrientation,
} from '../hakoniwa/static/space/music-song-art.js';

class Audio extends EventTarget {
  paused = true;
  currentTime = 0;
  duration = 300;
  volume = 1;
  src = '';
  async play() { this.paused = false; this.dispatchEvent(new Event('playing')); }
  pause() { this.paused = true; this.dispatchEvent(new Event('pause')); }
  load() {}
  removeAttribute() { this.src = ''; }
}

const storage = { value: null, getItem() { return this.value; }, setItem(_k, v) { this.value = v; } };
const audio = new Audio();
const engine = createMusicEngine({ audio, storage, uid: () => 'play-1' });
const song = (id, albumId) => ({ id, title: `歌${id}`, artist: '结束乐队', album: '光', albumId, coverArt: `al-${albumId}`, duration: 300 });
const target = new EventTarget();
const changed = () => target.dispatchEvent(new Event('nijika-music-change'));

assert.equal(songArtState(), 'idle');
assert.equal(songArtPrefs().moment, false, '跟着此刻走默认关闭');
assert.equal((await toggleSongArt()).ok, false);

await engine.command('play', { songs: [song('a', 'al1'), song('b', 'al1'), song('locked', 'al2'), song('slow', 'al3'), song('c', 'al4')] });

const posts = [];
const gets = [];
const paints = [];
const castCatalog = [{ label: '测试作品', units: [
  { key: 'kessoku', members: [{ name: '伊地知虹夏', solo_variant: 'nijika' }] },
  ...['mygo', 'aqours', 'gakumas'].map((key) => ({ key, members: [] })),
] }];
const resolvedVariant = () => {
  const { subject, cast, style } = songArtPrefs();
  const [key, names] = Object.entries(cast).at(-1) || [];
  return `${subject === 'cast' ? (key === 'kessoku' && names?.length === 1 ? 'nijika' : key) : subject}-${style}`;
};
let statusReply = null;
let releaseWait = null;
const imagesReply = {};

const art = createSongArt({
  getSnap: () => engine.snapshot(),
  post: async (_path, body) => {
    posts.push(body);
    if (body.song_id === 'locked') return { ok: true, mode: 'hold', reason: 'locked' };
    if (body.song_id === 'slow') return { ok: true, mode: 'wait', reason: 'pending', variant: resolvedVariant() };
    const variant = resolvedVariant();
    if (body.redraw) {
      statusReply = { ok: true, mode: 'art', variant, atelier_work_id: 88, url: `/api/music/song-art/${body.song_id}/image?v=${variant}&t=2` };
      return { ok: true, mode: 'wait', reason: 'pending', variant };
    }
    return { ok: true, mode: 'art', variant, atelier_work_id: 77, url: `/api/music/song-art/${body.song_id}/image?v=${variant}`, generated: false };
  },
  get: async (url) => {
    gets.push(url);
    const m = url.match(/song-art\/([^/]+)\/images(?:\?|$)/);
    if (m) return { ok: true, images: imagesReply[decodeURIComponent(m[1])] || [] };
    if (url.includes('slow')) {
      await new Promise((r) => { releaseWait = r; });
      return { ok: true, mode: 'art', variant: 'song-auto', url: '/api/music/song-art/slow/image?v=song-auto' };
    }
    return statusReply;
  },
  showArt: (src) => paints.push(['art', src]),
  restore: () => paints.push(['restore']),
  loadSettings: async () => ({ ok: true, album_reuse: false, subject: 'song', style: 'auto', cast_catalog: castCatalog }),
  target,
  sleep: async () => {},
});

// 不点就不画
for (let t = 1; t <= 120; t += 1) { audio.currentTime = t; audio.dispatchEvent(new Event('timeupdate')); }
changed();
assert.equal(posts.length, 0);

// 点一下：带上 cover_id 并展示
const first = await toggleSongArt();
assert.equal(first.mode, 'art');
assert.equal(posts[0].cover_id, 'al-al1');
assert.equal(songArtState(), 'shown');
assert.equal(songArtMeta().workId, 77);

// 单选在请求前就能算出变体，当前画面只在主动重画后切换。
applySongArtPrefs({ subject: 'cast', cast: { kessoku: ['伊地知虹夏'] }, style: 'preset' });
assert.equal(songArtMeta().variant, 'nijika-preset');
assert.deepEqual(paints.at(-1), ['art', '/api/music/song-art/a/image?v=song-auto']);

// 重画这一张：走 POST redraw -> GET /status 轮询
const redone = await redrawSongArt('换成清晨');
assert.equal(posts.at(-1).redraw, true);
assert.equal(posts.at(-1).note, '换成清晨');
assert.ok(gets.filter((u) => u.includes('/status')).at(-1).includes('/api/music/song-art/a/status?v=nijika-preset'));
assert.equal(redone.atelier_work_id, 88);
assert.deepEqual(paints.at(-1), ['art', '/api/music/song-art/a/image?v=nijika-preset&t=2']);

// 离开听歌页 suspendSongArt：收起并还原壁纸
suspendSongArt();
assert.equal(paints.at(-1)[0], 'restore');
assert.equal(songArtState(), 'idle');

// 切卡带外部清掉背景 syncSongArtCleared：按钮恢复 idle（不触发 restore）
await toggleSongArt();
assert.equal(songArtState(), 'shown');
const nPaints = paints.length;
syncSongArtCleared();
assert.equal(paints.length, nPaints);
assert.equal(songArtState(), 'idle');

// 2026-11-27 用户决定：开启曲绘听歌切到下一首时，若下一首暂无现成曲绘，保留上一首曲绘且允许继续点左右换图，绝不卡死；若主动收起才还原壁纸
imagesReply.a = [
  { image_id: 11, url: '/api/atelier/images/11/image', variant: 'nijika-preset' },
  { image_id: 12, url: '/api/atelier/images/12/image', variant: 'song-auto' },
];
await toggleSongArt();
const paintCountBeforeNext = paints.length;
await engine.command('next'); // 切到暂无现成曲绘的 b
changed();
await new Promise((r) => setTimeout(r, 0));
assert.equal(paints.length, paintCountBeforeNext, '下一首无现成曲绘时不粗暴关掉曲绘');
assert.equal(songArtMeta().shown, true);
assert.equal(songArtMeta().carryingPrevSong, true);
const carryCycled = await cycleSongArt(1);
assert.equal(carryCycled.ok, true, '暂留上一首曲绘时点左右换图顺畅生效、绝不报错锁死');
assert.equal(paints.at(-1)[1], '/api/atelier/images/12/image');
hideSongArt();
assert.equal(paints.at(-1)[0], 'restore');
delete imagesReply.a;

// 锁定提示
await engine.command('next');
changed();
const locked = await toggleSongArt();
assert.equal(locked.ok, false);
assert.match(locked.error, /锁定/);

// 画着的时候切歌：晚到不盖错
await engine.command('next');
changed();
const pending = toggleSongArt();
await Promise.resolve();
assert.equal(songArtState(), 'busy');
await engine.command('next');
changed();
releaseWait();
const late = await pending;
assert.equal(late.stale, true);
assert.equal(songArtState(), 'idle');

// ---- 2026-11-16 用户点选的新设置（ref）----
// 设置：画风范围只认目录里的，空的不收；跟着此刻走、收藏自动画能开关
applySongArtPrefs({ subject: 'cast', cast: { mygo: null, aqours: null, gakumas: null }, castCount: 'few', castFavorites: ['伊地知虹夏'], style: 'limited', stylePool: ['rella', 'nope', 'film'], moment: false, autoFav: true });
assert.deepEqual(songArtPrefs().stylePool, ['film', 'rella']);
assert.deepEqual(songArtPrefs().cast, { mygo: null, aqours: null, gakumas: null });
assert.equal(songArtPrefs().castCount, 'few');
assert.deepEqual(songArtPrefs().castFavorites, ['伊地知虹夏']);
assert.equal(songArtPrefs().subject, 'cast');
const multi = await redrawSongArt();
assert.equal(multi.variant, 'gakumas-limited');
assert.ok(gets.some((url) => url.includes('/status?v=gakumas-limited')), '多选按服务端挑出的 variant 轮询');
assert.equal(songArtMeta().variant, 'gakumas-limited');
applySongArtPrefs({ cast: {} });
assert.deepEqual(songArtPrefs().cast, {});
assert.equal(songArtPrefs().subject, 'song');
assert.equal(songArtPrefs().moment, false);
applySongArtPrefs({ stylePool: [] });
assert.deepEqual(songArtPrefs().stylePool, ['film', 'rella'], '画风范围不能清空');
applySongArtPrefs({ subject: 'song', style: 'auto', moment: true });

// 收藏的歌自动画：放满 AUTO_AFTER_SECONDS 秒才请求，带 auto；收起后这次播放不再自动盖
const fav = { ...song('fav', 'al5'), starred: true };
await engine.command('play', { songs: [fav, song('plain', 'al6')] });
audio.currentTime = 0; audio.dispatchEvent(new Event('timeupdate'));
changed();
const before = posts.length;
for (let t = 1; t < AUTO_AFTER_SECONDS; t += 1) { audio.currentTime = t; audio.dispatchEvent(new Event('timeupdate')); }
changed();
assert.equal(posts.length, before, '没放满不自动画');
for (let t = AUTO_AFTER_SECONDS; t <= AUTO_AFTER_SECONDS + 2; t += 1) { audio.currentTime = t; audio.dispatchEvent(new Event('timeupdate')); }
changed();
await new Promise((r) => setTimeout(r, 0));
assert.equal(posts.length, before + 1);
assert.equal(posts.at(-1).auto, true);
assert.equal(posts.at(-1).song_id, 'fav');
assert.equal(songArtState(), 'shown');
changed();
assert.equal(posts.length, before + 1, '同一次播放只自动请求一次');
await toggleSongArt();                         // 用户收起
assert.equal(songArtState(), 'idle');
changed();
assert.equal(posts.length, before + 1, '收起后不再自动盖');
// 没收藏的不自动画
await engine.command('next');
audio.currentTime = 0; audio.dispatchEvent(new Event('timeupdate'));
for (let t = 1; t <= AUTO_AFTER_SECONDS + 5; t += 1) { audio.currentTime = t; audio.dispatchEvent(new Event('timeupdate')); }
changed();
assert.equal(posts.length, before + 1);
// 关掉「收藏的歌自动画」：收藏的也不自动
applySongArtPrefs({ autoFav: false });
await engine.command('play', { songs: [{ ...song('fav2', 'al7'), starred: true }] });
for (let t = 1; t <= AUTO_AFTER_SECONDS + 5; t += 1) { audio.currentTime = t; audio.dispatchEvent(new Event('timeupdate')); }
changed();
assert.equal(posts.length, before + 1);
applySongArtPrefs({ autoFav: true });
// 听满几秒可调：调成 30 秒，默认秒数到了还不画，满 30 秒才画；乱填的不收
assert.equal(songArtPrefs().autoAfter, AUTO_AFTER_SECONDS);
applySongArtPrefs({ autoAfter: -5 }); applySongArtPrefs({ autoAfter: 9999 }); applySongArtPrefs({ autoAfter: '30' });
assert.equal(songArtPrefs().autoAfter, AUTO_AFTER_SECONDS);
applySongArtPrefs({ autoAfter: 30 });
await engine.command('play', { songs: [{ ...song('fav3', 'al8'), starred: true }] });
audio.currentTime = 0; audio.dispatchEvent(new Event('timeupdate'));
for (let t = 1; t <= AUTO_AFTER_SECONDS + 5; t += 1) { audio.currentTime = t; audio.dispatchEvent(new Event('timeupdate')); }
changed();
assert.equal(posts.length, before + 1, '调成 30 秒后，10 来秒不画');
for (let t = AUTO_AFTER_SECONDS + 6; t <= 32; t += 1) { audio.currentTime = t; audio.dispatchEvent(new Event('timeupdate')); }
changed();
await new Promise((r) => setTimeout(r, 0));
assert.equal(posts.length, before + 2);
assert.equal(posts.at(-1).song_id, 'fav3');
await toggleSongArt();
applySongArtPrefs({ autoAfter: AUTO_AFTER_SECONDS });
await engine.command('play', { songs: [{ ...song('fav2', 'al7'), starred: true }] });   // 回到上一段留下的那首，后面接着用

// 一首歌多张可切换：盖上后取这首的全部曲绘，「换一张」轮着换
// 回归（11-16 线上）：盖着的那张地址是 /song-art/…/image，列表里是画桌地址；按设置认出它是第 1 张，
// 第一次「换一张」就要换到别的，不能换到同一张
imagesReply.fav2 = [
  { image_id: 3, url: '/api/atelier/images/3/image', variant: 'song-auto' },
  { image_id: 2, url: '/api/atelier/images/2/image', variant: 'nijika-preset' },
];
await toggleSongArt();
await new Promise((r) => setTimeout(r, 0));
assert.equal(songArtMeta().count, 2);
assert.equal(songArtMeta().index, 0, '盖着的是这种设置最新那张');
const c1 = await cycleSongArt();
assert.equal(c1.ok, true);
assert.equal(paints.at(-1)[1], '/api/atelier/images/2/image', '第一次就换到另一张');
assert.equal(songArtMeta().index, 1);
await cycleSongArt(-1);
assert.equal(paints.at(-1)[1], '/api/atelier/images/3/image', 'step=-1 可反向切回上一张');
assert.equal(songArtMeta().index, 0);
await cycleSongArt();
assert.equal(paints.at(-1)[1], '/api/atelier/images/2/image');
await cycleSongArt();
assert.equal(paints.at(-1)[1], '/api/atelier/images/3/image');
assert.equal(songArtMeta().index, 0);
imagesReply.fav = [{ image_id: 9, url: '/api/atelier/images/9/image' }];

// 2026-11-18 用户「加一个自动曲绘开关 打开后就可以一直自动生成曲绘」：开着时没收藏的歌也自动画，带 auto: 'all'；关着不画
applySongArtPrefs({ autoAll: true, autoFav: false });
assert.equal(songArtPrefs().autoAll, true);
await engine.command('play', { songs: [song('plain2', 'al8'), song('plain3', 'al9')] });
audio.currentTime = 0; audio.dispatchEvent(new Event('timeupdate'));
changed();
const beforeAll = posts.length;
for (let t = 1; t <= AUTO_AFTER_SECONDS + 2; t += 1) { audio.currentTime = t; audio.dispatchEvent(new Event('timeupdate')); }
changed();
await new Promise((r) => setTimeout(r, 0));
assert.equal(posts.length, beforeAll + 1, '自动曲绘开着：没收藏的歌也画');
assert.equal(posts.at(-1).auto, 'all');
assert.equal(posts.at(-1).song_id, 'plain2');
assert.equal(songArtState(), 'shown');
applySongArtPrefs({ autoAll: false });
await engine.command('next');
audio.currentTime = 0; audio.dispatchEvent(new Event('timeupdate'));
for (let t = 1; t <= AUTO_AFTER_SECONDS + 5; t += 1) { audio.currentTime = t; audio.dispatchEvent(new Event('timeupdate')); }
changed();
assert.equal(posts.length, beforeAll + 1, '自动曲绘关着：没收藏的不画');
applySongArtPrefs({ autoFav: true });

// 2026-11-18 用户「可以选择 曲绘是否一直代替桌面」：收到幕后时淡回原壁纸、记着那张；幕后画好的不往背景上画；回来再盖上
await toggleSongArt();
assert.equal(songArtState(), 'shown');
const shownSrc = paints.at(-1)[1];
parkSongArt();
assert.equal(paints.at(-1)[0], 'restore', '离开听歌页先淡回原壁纸');
assert.equal(songArtState(), 'shown', '还记着这首盖的是哪张');
const nPark = paints.length;
parkSongArt();
assert.equal(paints.length, nPark, '重复收起不再动背景');
unparkSongArt();
assert.deepEqual(paints.at(-1), ['art', shownSrc], '回到听歌页把同一张盖回去');
parkSongArt();
await toggleSongArt();                 // 幕后收起
await toggleSongArt();                 // 幕后再盖：只记着，不画到背景上
assert.equal(paints.at(-1)[0], 'restore');
unparkSongArt();
assert.equal(paints.at(-1)[0], 'art');

// 固定一种画风：换成别的画风就是另一种设置组合（各存一张）；固定胶片还叫 xxx-preset
applySongArtPrefs({ subject: 'song', style: 'preset', styleFixed: 'pencil' });
assert.equal(songArtMeta().variant, 'song-preset.pencil');
applySongArtPrefs({ styleFixed: 'nope' });
assert.equal(songArtPrefs().styleFixed, 'pencil', '不认识的画风不收');
applySongArtPrefs({ styleFixed: 'film' });
assert.equal(songArtMeta().variant, 'song-preset');
applySongArtPrefs({ style: 'auto' });

// ---- 「曲绘留作桌面」：换歌、放完都不变回去，直到下一张盖上，或用户自己换壁纸 ----
applySongArtPrefs({ keep: true, autoAll: false, autoFav: false });
await engine.command('play', { songs: [song('k1', 'ak1'), song('k2', 'ak2'), song('k3', 'ak3')] });
audio.currentTime = 0; audio.dispatchEvent(new Event('timeupdate'));
changed();
if (songArtState() === 'shown') await toggleSongArt();
const pinsBefore = posts.filter((p) => 'url' in p).length;
await toggleSongArt();
const k1Src = paints.at(-1)[1];
assert.equal(paints.at(-1)[0], 'art');
const pinPost = posts.filter((p) => 'url' in p).at(-1);
assert.equal(posts.filter((p) => 'url' in p).length, pinsBefore + 1, '盖上就记下是哪张');
assert.equal(pinPost.song_id, 'k1');
assert.equal(pinPost.url, k1Src);
const nKeep = paints.length;
await engine.command('next');
audio.currentTime = 0; audio.dispatchEvent(new Event('timeupdate'));
changed();
assert.equal(paints.length, nKeep, '换歌不变回原壁纸');
assert.equal(songArtState(), 'idle', '按钮对新这首是没盖着');
// 不是用户换的背景（主题切换、启动套壁纸）：把曲绘盖回去
syncSongArtCleared({ byUser: false });
await Promise.resolve(); await Promise.resolve();
assert.deepEqual(paints.at(-1), ['art', k1Src]);
// 下一张盖上才换
await toggleSongArt();
assert.equal(paints.at(-1)[0], 'art');
assert.notEqual(paints.at(-1)[1], k1Src);
assert.equal(posts.filter((p) => 'url' in p).at(-1).song_id, 'k2');
// 自动曲绘开着时，下一首放满也会自动换上（不因为上一首的还盖着就不画）
applySongArtPrefs({ autoAll: true });
await engine.command('next');
audio.currentTime = 0; audio.dispatchEvent(new Event('timeupdate'));
for (let t = 1; t <= AUTO_AFTER_SECONDS + 2; t += 1) { audio.currentTime = t; audio.dispatchEvent(new Event('timeupdate')); }
changed();
await new Promise((r) => setTimeout(r, 0));
assert.equal(posts.filter((p) => p.auto === 'all').at(-1).song_id, 'k3');
assert.ok(paints.at(-1)[1].includes('/k3/'));
applySongArtPrefs({ autoAll: false });
// 用户自己换壁纸：取消，清掉记着的那张
const nUser = paints.length;
syncSongArtCleared({ byUser: true });
await Promise.resolve(); await Promise.resolve();
assert.equal(paints.length, nUser, '用户换了壁纸就不再盖回去');
assert.equal(posts.filter((p) => 'url' in p).at(-1).url, '');
// 关掉开关：盖着的不是正在放的这首就收回去
await engine.command('play', { songs: [song('k4', 'ak4'), song('k5', 'ak5')] });
audio.currentTime = 0; audio.dispatchEvent(new Event('timeupdate'));
changed();
await toggleSongArt();
await engine.command('next');
audio.currentTime = 0; audio.dispatchEvent(new Event('timeupdate'));
changed();
assert.equal(paints.at(-1)[0], 'art');
applySongArtPrefs({ keep: false });
assert.equal(paints.at(-1)[0], 'restore');
applySongArtPrefs({ autoFav: true });

art.dispose();

// 刷新页面：上次留着的那张接着当桌面
{
  const shown = [];
  const sides = [];
  const again = createSongArt({
    getSnap: () => ({}),
    post: async () => ({ ok: true }),
    get: async () => ({ ok: true, images: [{ image_id: 9, url: '/api/atelier/images/9/image', width: 1586, height: 992, lyric_side: 'right' }] }),
    onArtSide: (side) => sides.push(side),
    showArt: (src) => shown.push(src),
    restore: () => shown.push('restore'),
    loadSettings: async () => ({ keep: true, pinned: { song_id: 'k9', variant: 'song-auto', url: '/api/atelier/images/9/image' } }),
    target: new EventTarget(),
    sleep: async () => {},
  });
  await new Promise((r) => setTimeout(r, 0));
  assert.deepEqual(shown, ['/api/atelier/images/9/image']);
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(sides.at(-1), 'right', '刷新恢复的曲绘也要拿到歌词贴哪边');
  again.dispose();
  applySongArtPrefs({ keep: false });
}

// 2026-11-28 批量多版本并行画 & 连抽多张：发出 /batch 请求，出第一张立刻盖上背景；全部完成后静默更新张数，不再弹右下角提示
{
  const bPosts = [];
  const bShown = [];
  const readyEvents = [];
  let pollStep = 0;
  const bTarget = new EventTarget();
  bTarget.addEventListener('hk-song-art-batch-ready', (ev) => readyEvents.push(ev.detail));
  const bArt = createSongArt({
    getSnap: () => ({ song: song('batch1', 'ab1'), listened: 0 }),
    post: async (path, body) => {
      bPosts.push({ path, body });
      return { ok: true, mode: 'wait', total: 2, started: 2, variants: ['character-preset', 'nijika-preset'] };
    },
    get: async (url) => {
      if (url.includes('/images')) {
        pollStep += 1;
        if (pollStep === 1) return { ok: true, images: [], active_jobs: 2 }; // existing check before start
        if (pollStep === 2) {
          return {
            ok: true,
            images: [{ image_id: 501, work_id: 90, url: '/api/atelier/images/501/image', variant: 'character-preset', starred: false }],
            active_jobs: 1,
          };
        }
        return {
          ok: true,
          images: [
            { image_id: 502, work_id: 91, url: '/api/atelier/images/502/image', variant: 'nijika-preset', starred: false },
            { image_id: 501, work_id: 90, url: '/api/atelier/images/501/image', variant: 'character-preset', starred: false },
          ],
          active_jobs: 0,
        };
      }
      return { ok: true };
    },
    showArt: (src) => bShown.push(src),
    restore: () => bShown.push('restore'),
    target: bTarget,
    sleep: async () => {},
  });
  const subjects = { kessoku: ['伊地知虹夏'], aqours: null };
  const res = await batchDrawSongArt({ subjects, styles: ['film'], count: 1, mode: 'diff', note: '海风' });
  assert.equal(res.ok, true);
  assert.equal(bPosts[0].path, '/api/music/song-art/batch');
  assert.deepEqual(bPosts[0].body.subjects, subjects);
  assert.deepEqual(bPosts[0].body.styles, ['film']);
  assert.equal(bPosts[0].body.mode, 'diff');
  await new Promise((r) => setTimeout(r, 20));
  assert.deepEqual(bShown, ['/api/atelier/images/501/image'], '第一张画好就立刻盖上，第二张不抢当前画面');
  assert.equal(songArtMeta().count, 2);
  assert.equal(songArtMeta().pendingCount, 0);
  assert.equal(readyEvents.length, 0, '画完后不再派发右下角弹窗事件');

  // 审查回归 1：未开启舞台曲绘或查看别曲画册时取消收藏（knownStarred=true）发 { on: false } 而非 { on: true }
  bPosts.length = 0;
  const unstarRes = await toggleSongArtStar(999, true);
  assert.equal(unstarRes.ok, true);
  assert.equal(bPosts[0].path, '/api/atelier/images/999/star');
  assert.equal(bPosts[0].body.on, false, 'knownStarred=true 应触发取消收藏 on:false');

  // 审查回归 2：画匣开着期间切歌，传入 targetSong 锚定，未开 keep 时拦截串台，开 keep 时仍画在原 targetSong 上
  bPosts.length = 0;
  const blockedCross = await redrawSongArt('锁定给目标曲', { song: song('pinned-menu-song', 'ab9') });
  assert.equal(blockedCross.ok, false, '切歌后拒绝对新歌误发旧画匣备注');
  assert.equal(bPosts.length, 0);
  applySongArtPrefs({ keep: true });
  bPosts.length = 0;
  await redrawSongArt('锁定给目标曲', { song: song('pinned-menu-song', 'ab9') });
  assert.equal(bPosts[0].body.song_id, 'pinned-menu-song', '开启留作桌面时显式锚定 menuSong');
  applySongArtPrefs({ keep: false });

  // 审查回归 3：生图进行中连续追加第二单 + 单条取消队列
  bPosts.length = 0;
  pollStep = 0;
  await batchDrawSongArt({ styles: ['film'], count: 1, note: '第一单', label: '胶片水彩' });
  await batchDrawSongArt({ styles: ['pencil'], count: 1, note: '第二单', label: '彩铅绘本' });
  assert.equal(bPosts.filter((p) => p.path === '/api/music/song-art/batch').length, 2, '正在画时可继续追加新单入队列');
  await cancelSongArtQueueItem('sb-99', 'batch1');
  assert.equal(bPosts.at(-1).path, '/api/music/song-art/queue/cancel');
  assert.deepEqual(bPosts.at(-1).body, { id: 'sb-99' });
  assert.ok(Array.isArray(songArtQueue('batch1')));
  bArt.dispose();
}

// 2026-11-28 深度审查回归：
// 1) 同为 character-auto 的多张曲绘按精确 image_id 循环切换，绝不因同 variant 卡回第 1 张；
// 2) 乐观队列 opt-* 点取消立即向服务端发取消且响应返回后绝不复活；
// 3) 三连抽中途点收起（hideSongArt）后，后续画完的第 2/3 张只入库绝不强行盖回背景；
// 4) 胶囊 queueCount 与抽屉 pendingCount 统一按实际进行中张数对齐。
{
  const rPosts = [];
  const rShown = [];
  const errors = [];
  let batchResolve = null;
  let cancelOffline = true;
  let threeDrawStep = 0;
  const rTarget = new EventTarget();
  const rArt = createSongArt({
    getSnap: () => ({ song: song('reg1', 'ar1'), listened: 0 }),
    post: async (path, body) => {
      rPosts.push({ path, body });
      if (path.endsWith('/queue/cancel') && cancelOffline) throw new Error('网络断开');
      if (path === '/api/music/song-art/batch' && body.note === '测试乐观取消') {
        return await new Promise((r) => { batchResolve = r; });
      }
      if (path === '/api/music/song-art/batch') {
        threeDrawStep = 1;
        return { ok: true, mode: 'wait', total: 3, started: 3, variants: ['character-auto'] };
      }
      if (path === '/api/music/song-art') {
        return { ok: true, mode: 'art', variant: 'character-auto', image_id: 701, url: '/api/atelier/images/701/image', generated: false };
      }
      return { ok: true };
    },
    get: async (url) => {
      if (url.includes('/images')) {
        if (threeDrawStep === 0) {
          return {
            ok: true,
            images: [
              { image_id: 701, work_id: 30, url: '/api/atelier/images/701/image', variant: 'character-auto' },
              { image_id: 702, work_id: 30, url: '/api/atelier/images/702/image', variant: 'character-auto' },
              { image_id: 703, work_id: 30, url: '/api/atelier/images/703/image', variant: 'character-auto' },
            ],
            active_jobs: 0,
            queue: [],
          };
        }
        threeDrawStep += 1;
        if (threeDrawStep === 2) {
          return {
            ok: true,
            images: [
              { image_id: 701, work_id: 30, url: '/api/atelier/images/701/image', variant: 'character-auto' },
              { image_id: 702, work_id: 30, url: '/api/atelier/images/702/image', variant: 'character-auto' },
              { image_id: 703, work_id: 30, url: '/api/atelier/images/703/image', variant: 'character-auto' },
            ],
            active_jobs: 2,
            queue: [{ id: 'sb-77', count: 2, state: 'running' }],
          };
        }
        return {
          ok: true,
          images: [
            { image_id: 704, work_id: 30, url: '/api/atelier/images/704/image', variant: 'character-auto' },
            { image_id: 701, work_id: 30, url: '/api/atelier/images/701/image', variant: 'character-auto' },
            { image_id: 702, work_id: 30, url: '/api/atelier/images/702/image', variant: 'character-auto' },
            { image_id: 703, work_id: 30, url: '/api/atelier/images/703/image', variant: 'character-auto' },
          ],
          active_jobs: 0,
          queue: [],
        };
      }
      return { ok: true };
    },
    showArt: (src) => rShown.push(['art', src]),
    restore: () => rShown.push(['restore']),
    target: rTarget,
    onQueueError: (error) => errors.push(error),
    sleep: async () => {},
  });

  await toggleSongArt();
  assert.equal(songArtMeta().imageId, 701);
  await cycleSongArt(1);
  assert.equal(songArtMeta().imageId, 702, '同 variant 多图第 1 次切到 702');
  await cycleSongArt(1);
  assert.equal(songArtMeta().imageId, 703, '同 variant 多图第 2 次切到 703（不跳回 701）');

  // 九张体现在请求和乐观队列里，取消后不复活。
  const inflight = batchDrawSongArt({ count: 9, note: '测试乐观取消', label: '测试' });
  await Promise.resolve();
  const qNow = songArtQueue('reg1');
  assert.equal(qNow.length, 1);
  assert.ok(qNow[0].id.startsWith('opt-'));
  assert.equal(songArtMeta().queueCount, 9);
  assert.equal(rPosts.at(-1).body.count, 9);
  assert.equal((await cancelSongArtQueueItem(qNow[0].id, 'reg1')).ok, false);
  assert.equal(songArtQueue('reg1')[0].id, qNow[0].id);
  cancelOffline = false;
  await cancelSongArtQueueItem(qNow[0].id, 'reg1');
  assert.equal(songArtQueue('reg1').length, 0);
  assert.equal(rPosts.at(-1).path, '/api/music/song-art/queue/cancel');
  batchResolve({ ok: true, mode: 'wait', total: 9, started: 9 });
  const canceledRes = await inflight;
  assert.equal(canceledRes.mode, 'canceled', '已取消的 opt-* 请求返回后绝不复活轮询');
  assert.equal(songArtQueue('reg1').length, 0);

  // 三连抽中途收起后，后续出图不强行盖回桌面
  hideSongArt();
  assert.equal(rShown.at(-1)[0], 'restore');
  const shownLenAfterHide = rShown.length;
  const draw3 = batchDrawSongArt({ count: 3, note: '三连测试' });
  hideSongArt(); // 用户在出图前主动收起曲绘
  await draw3;
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(rShown.filter((x) => x[0] === 'art').length,
    rShown.slice(0, shownLenAfterHide).filter((x) => x[0] === 'art').length,
    '用户主动收起后，后台连抽完的新图不得强行重铺桌面');
  rTarget.dispatchEvent(new CustomEvent('hakoniwa:resource-changed', { detail: {
    collection: 'song_art', song_id: 'reg1', error: '整批构思没完成',
  } }));
  assert.deepEqual(errors, ['整批构思没完成']);

  rArt.dispose();
}

// 画桌「设为曲绘」直绑回归：即便本地标签页未加载曲绘（甚至由后端从活跃会话解析歌曲），绑定后立即刷新舞台背景与曲绘状态
{
  const bindPosts = [];
  const bindShown = [];
  const bindTarget = new EventTarget();
  const bindArt = createSongArt({
    getSnap: () => ({ song: { id: 'aqua-ao', title: '未だ、青い', artist: '湊あくあ', album: '未だ、青い', albumId: 'alb-aqua' }, listened: 12 }),
    post: async (path, body) => {
      bindPosts.push({ path, body });
      if (path === '/api/music/song-art/bind') {
        return {
          ok: true,
          song_id: 'aqua-ao',
          title: '未だ、青い',
          artist: '湊あくあ',
          cover_image_id: 1928,
          work_id: 1140,
          variant: 'bound.1928',
          url: '/api/atelier/images/1928/image',
        };
      }
      return { ok: true };
    },
    get: async (url) => {
      if (url.includes('/api/music/song-art/aqua-ao/images')) {
        return {
          ok: true,
          cover_image_id: 1928,
          archived_count: 0,
          active_jobs: 0,
          queue: [],
          images: [
            { image_id: 1928, work_id: 1140, url: '/api/atelier/images/1928/image', variant: 'bound.1928', is_cover: true, starred: true },
          ],
        };
      }
      return { ok: true };
    },
    showArt: (src) => bindShown.push(src),
    restore: () => {},
    target: bindTarget,
  });

  const out = await bindAtelierSongArt(1928);
  assert.equal(out.ok, true);
  assert.equal(bindPosts[0].path, '/api/music/song-art/bind');
  assert.equal(bindPosts[0].body.image_id, 1928);
  assert.equal(bindPosts[0].body.song_id, 'aqua-ao');
  assert.deepEqual(bindShown, ['/api/atelier/images/1928/image'], '画桌直绑后立刻铺上曲绘背景');
  assert.equal(songArtState(), 'shown');
  assert.equal(songArtMeta().imageId, 1928);
  assert.equal(songArtMeta().isCover, true);
  bindArt.dispose();
}

const shell = readFileSync(new URL('../hakoniwa/static/space/space-shell.js', import.meta.url), 'utf8');
const wiring = shell.slice(shell.indexOf('createSongArt({'), shell.indexOf('});', shell.indexOf('createSongArt({')));
assert.ok(wiring.includes('getSnap'));
assert.ok(!/savedWallpaper|getManual/.test(wiring));

// 2026-11-16 用户「曲绘可以暂时改变所有壁纸」：离开听歌页不收曲绘（开 MV 才收）
const stage = readFileSync(new URL('../hakoniwa/static/space/music-stage-view.js', import.meta.url), 'utf8');
const conceal = stage.slice(stage.indexOf('    conceal() {'), stage.indexOf('    },', stage.indexOf('    conceal() {')));
assert.ok(conceal.includes('mv.hide()') && !conceal.includes('suspendSongArt()'), '离开听歌页不再收起曲绘');
assert.ok(conceal.includes('if (!songArtPrefs().everywhere && !songArtPrefs().keep) parkSongArt()'), '关了「也盖住其他页面」、又没开「留作桌面」才收到幕后');
const reveal = stage.slice(stage.indexOf('    reveal() {'), stage.indexOf('    },', stage.indexOf('    reveal() {')));
assert.ok(reveal.includes('unparkSongArt()'), '回到听歌页盖回去');

// 2026-11-29 角色混搭：支持全库混搭（空 cast 保持 mix）与已勾选跨作品名单一键在轮着画 / 混搭同框间切换且不丢名单
applySongArtPrefs({ subject: 'mix', cast: {}, style: 'auto' });
assert.equal(songArtPrefs().subject, 'mix');
assert.deepEqual(songArtPrefs().cast, {});
assert.equal(songArtMeta().variant, 'mix-auto');
applySongArtPrefs({ subject: 'cast', cast: { kessoku: ['伊地知虹夏'], mygo: ['高松燈'] } });
assert.equal(songArtPrefs().subject, 'cast');
applySongArtPrefs({ subject: 'mix' });
assert.equal(songArtPrefs().subject, 'mix');
assert.deepEqual(songArtPrefs().cast, { kessoku: ['伊地知虹夏'], mygo: ['高松燈'] }, '切到角色混搭保留已勾名单');
assert.equal(songArtMeta().variant, 'mix-auto');
applySongArtPrefs({ cast: {} });
assert.equal(songArtPrefs().subject, 'mix', '混搭模式下取消单团勾选回到全库混搭');
applySongArtPrefs({ subject: 'song', cast: {} });
assert.equal(songArtPrefs().subject, 'song');

// 2026-12-01 MacBook 听歌横竖屏彻底隔离回归：
// 1. Mac 壳窄窗口与桌面浏览器窄窗口始终保持 landscape，仅真实移动竖屏切 portrait
assert.equal(resolveSongArtOrientation({ __hkShell: true, innerWidth: 420, innerHeight: 900 }), 'landscape', 'Mac 壳窄窗口仍是桌面');
assert.equal(resolveSongArtOrientation({
  innerWidth: 500, innerHeight: 920,
  navigator: { userAgent: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15' },
  matchMedia: () => ({ matches: false }),
}), 'landscape', 'Mac 桌面浏览器窄窗口仍是桌面');
assert.equal(resolveSongArtOrientation({
  innerWidth: 390, innerHeight: 844,
  navigator: { userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148' },
  matchMedia: () => ({ matches: true }),
}), 'portrait', 'iPhone 竖屏仍为 portrait');

// 2. 桌面端：窄窗口 resize、混存曲轮播、切到只有竖图的曲（上一曲保留）、刷新 pinned 竖图、bindAtelierImage 竖图、status 返回竖图全路径隔离
{
  const deskTarget = new EventTarget();
  deskTarget.__hkShell = true;
  deskTarget.innerWidth = 480;
  deskTarget.innerHeight = 920;
  const deskShown = [];
  const deskGets = [];
  let curSong = { id: 'mix-1', title: '混存曲', artist: '歌手', album: '专辑', albumId: 'al-mix' };
  const deskArt = createSongArt({
    getSnap: () => ({ song: curSong, listened: 0 }),
    post: async (path, body) => {
      if (path === '/api/music/song-art/bind') {
        return { ok: true, song_id: curSong.id, cover_image_id: body.image_id, work_id: 900, orientation: 'portrait', url: `/api/atelier/images/${body.image_id}/image` };
      }
      if (body.song_id === 'port-only') {
        return { ok: true, mode: 'art', orientation: 'portrait', image_id: 801, url: '/api/atelier/images/801/image', generated: false };
      }
      return { ok: true, mode: 'art', orientation: 'landscape', image_id: 701, url: '/api/atelier/images/701/image', generated: false };
    },
    get: async (url) => {
      deskGets.push(url);
      if (url.includes('/mix-1/images')) {
        return {
          ok: true,
          cover_image_id: 701,
          images: [
            { image_id: 701, work_id: 70, url: '/api/atelier/images/701/image', width: 1586, height: 992, orientation: 'landscape', is_cover: true },
            { image_id: 702, work_id: 70, url: '/api/atelier/images/702/image', width: 1536, height: 1024, orientation: 'landscape' },
            { image_id: 703, work_id: 70, url: '/api/atelier/images/703/image', width: 1024, height: 1536, orientation: 'portrait' },
          ],
        };
      }
      if (url.includes('/port-only/images')) {
        return {
          ok: true,
          cover_image_id: 0,
          images: [
            { image_id: 801, work_id: 80, url: '/api/atelier/images/801/image', width: 941, height: 1672, orientation: 'portrait' },
          ],
        };
      }
      return { ok: true, mode: 'none' };
    },
    showArt: (src) => deskShown.push(src),
    restore: () => deskShown.push('restore'),
    loadSettings: async () => ({
      ok: true, keep: true,
      pinned: { song_id: 'port-only', variant: 'song-auto', url: '/api/atelier/images/801/image', orientation: 'portrait' },
    }),
    target: deskTarget,
    preloadCachedCount: true,
    sleep: async () => {},
  });
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(deskShown.length, 0, '刷新时 pinned 为竖图不得铺到桌面背景');

  // 触发窄窗口 resize，仍请求 orientation=landscape
  deskTarget.innerWidth = 420;
  deskTarget.innerHeight = 960;
  deskTarget.dispatchEvent(new Event('resize'));
  await toggleSongArt();
  await new Promise((r) => setTimeout(r, 10));
  assert.ok(deskGets.some((u) => u.includes('orientation=landscape')), '窄窗口下仍固定请求 landscape');
  assert.ok(!deskGets.some((u) => u.includes('orientation=portrait')), 'Mac 壳绝不请求 portrait');
  assert.equal(songArtMeta().count, 2, '混存曲列表仅保留 2 张横图，竖图 703 被隔离');
  assert.equal(deskShown.at(-1), '/api/atelier/images/701/image');
  await cycleSongArt(1);
  assert.equal(deskShown.at(-1), '/api/atelier/images/702/image');
  await cycleSongArt(1);
  assert.equal(deskShown.at(-1), '/api/atelier/images/701/image', '手动轮播只在横图间循环，绝不切到竖图 703');

  // 从有横图的歌切到只有竖图的歌：沿用上一曲合法横图
  curSong = { id: 'port-only', title: '仅竖图曲', artist: '歌手', album: '专辑', albumId: 'al-p' };
  deskTarget.dispatchEvent(new Event('nijika-music-change'));
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(songArtMeta().shown, true);
  assert.equal(songArtMeta().carryingPrevSong, true);
  assert.equal(deskShown.at(-1), '/api/atelier/images/701/image', '切到只有竖图的歌时沿用上一曲合法横图，不显示竖图 801');
  assert.equal(songArtMeta().cachedCount, 0, '只有竖图的歌对桌面 cachedCount 为 0');

  // 画桌绑竖图给歌曲：只存竖屏主封面，绝不铺上桌面背景
  const bindPort = await bindAtelierSongArt(801);
  assert.equal(bindPort.ok, true);
  assert.equal(bindPort.isolated, true);
  assert.equal(deskShown.at(-1), '/api/atelier/images/701/image');

  // 收起曲绘后，对只有竖图的歌点「曲绘」，即使接口意外返回 portrait 也不得铺上
  hideSongArt();
  const portTry = await toggleSongArt();
  assert.equal(portTry.mode, 'none');
  assert.ok(!deskShown.includes('/api/atelier/images/801/image'), '全流程从未将任何竖屏图 801 或 703 传入 showArt');
  assert.ok(!deskShown.includes('/api/atelier/images/703/image'));
  deskArt.dispose();
  applySongArtPrefs({ keep: false });
}

// 2026-12-01 局部无痕修补：发起 /images/{id}/repair，自动监听队列，修补出新图后自动铺上舞台
{
  assert.ok(Array.isArray(REPAIR_QUICK_CHIPS) && REPAIR_QUICK_CHIPS.length === 5);
  const rPosts = [];
  const rShown = [];
  let rPoll = 0;
  const rTarget = new EventTarget();
  const rArt = createSongArt({
    getSnap: () => ({ current: { id: 'rep-1', title: '修补曲', artist: '歌手', album: '专辑', albumId: 'al-r' } }),
    post: async (url, body) => {
      rPosts.push([url, body]);
      if (url === '/api/music/song-art/images/901/repair') {
        return { ok: true, mode: 'wait', song_id: 'rep-1', variant: 'song-auto', repair_of: 901 };
      }
      return { ok: true, mode: 'art', url: '/api/atelier/images/901/image', image_id: 901, variant: 'song-auto' };
    },
    get: async (url) => {
      if (url.includes('/rep-1/images')) {
        rPoll += 1;
        if (rPoll <= 2) {
          return {
            ok: true,
            active_jobs: 1,
            queue: [{ id: 'job-901', state: 'running', note: '局部修补：删掉多余手臂' }],
            images: [{ image_id: 901, work_id: 90, url: '/api/atelier/images/901/image', width: 1536, height: 1024 }],
          };
        }
        return {
          ok: true,
          active_jobs: 0,
          queue: [],
          images: [
            { image_id: 902, work_id: 90, url: '/api/atelier/images/902/image', width: 1536, height: 1024 },
            { image_id: 901, work_id: 90, url: '/api/atelier/images/901/image', width: 1536, height: 1024 },
          ],
        };
      }
      return { ok: true };
    },
    showArt: (src) => rShown.push(src),
    restore: () => rShown.push('restore'),
    loadSettings: async () => ({ ok: true }),
    target: rTarget,
    sleep: async () => {},
  });
  await new Promise((r) => setTimeout(r, 10));
  const emptyErr = await repairSongArtImage(901, '   ', 'rep-1');
  assert.equal(emptyErr.ok, false, '空修补说明拒绝提交');
  const repRes = await repairSongArtImage(901, '删掉长椅上多余的第三只手', 'rep-1');
  assert.equal(repRes.ok, true);
  assert.equal(rPosts.at(-1)[0], '/api/music/song-art/images/901/repair');
  assert.equal(rPosts.at(-1)[1].note, '删掉长椅上多余的第三只手');
  for (let i = 0; i < 10 && rShown.at(-1) !== '/api/atelier/images/902/image'; i += 1) {
    await new Promise((r) => setTimeout(r, 10));
  }
  assert.equal(rShown.at(-1), '/api/atelier/images/902/image', '局部修补出新图后自动铺上舞台');
  rArt.dispose();
}

// 回归（2026-12-04「为什么生图总是自己就结束了」）：
// 1. 刚提交瞬时空窗 + 网络瞬断不提前结束，连续 2 张长任务有进度不被 waitTries 截断；
// 2. 服务端失败后 recent_error 明确上报 onQueueError 且暴露在 songArtMeta().recentError，不再静默消失；
// 3. 前后台切换（visibilitychange -> visible）恢复在途任务跟踪与已完成任务状态。
{
  const docTarget = new EventTarget();
  docTarget.visibilityState = 'visible';
  const lifeTarget = new EventTarget();
  lifeTarget.document = docTarget;
  const lifeErrors = [];
  const lifeShown = [];
  let phase = 'gap';
  let pollStep = 0;
  let bgPolls = 0;

  const lifeArt = createSongArt({
    getSnap: () => ({ song: { id: 'life-1', title: '水星', artist: 'A', album: '', albumId: '' }, listened: 20 }),
    post: async (path) => {
      if (path === '/api/music/song-art/batch') {
        return { ok: true, mode: 'wait', total: 2, started: 2, variants: ['mygo-auto'] };
      }
      return { ok: true };
    },
    get: async (path) => {
      if (!path.includes('/images')) return { ok: true };
      pollStep += 1;
      if (phase === 'gap') {
        // 第 1 次刚提交瞬间空窗，第 2 次网络抖动，第 3 次服务端进入 2 张在途，第 4 次出 1 张剩 1 张，第 5 次全完成
        if (pollStep === 1) return { ok: true, active_jobs: 0, queue: [], images: [], recent_error: '' };
        if (pollStep === 2) throw new Error('transient offline');
        if (pollStep === 3) {
          return {
            ok: true, active_jobs: 2,
            queue: [{ id: 'job-1', state: 'running', count: 1 }, { id: 'job-2', state: 'queued', count: 1 }],
            images: [], recent_error: '',
          };
        }
        if (pollStep === 4) {
          return {
            ok: true, active_jobs: 1,
            queue: [{ id: 'job-2', state: 'running', count: 1 }],
            images: [{ image_id: 8001, work_id: 80, url: '/api/atelier/images/8001/image', width: 1536, height: 1024 }],
            recent_error: '',
          };
        }
        return {
          ok: true, active_jobs: 0, queue: [],
          images: [
            { image_id: 8002, work_id: 80, url: '/api/atelier/images/8002/image', width: 1536, height: 1024 },
            { image_id: 8001, work_id: 80, url: '/api/atelier/images/8001/image', width: 1536, height: 1024 },
          ],
          recent_error: '',
        };
      }
      if (phase === 'fail') {
        return {
          ok: true, active_jobs: 0, queue: [],
          images: [
            { image_id: 8002, work_id: 80, url: '/api/atelier/images/8002/image', width: 1536, height: 1024 },
            { image_id: 8001, work_id: 80, url: '/api/atelier/images/8001/image', width: 1536, height: 1024 },
          ],
          recent_error: '整批构思没完成：文字模型没接上（网关忙：503）',
        };
      }
      if (phase === 'bg-running') {
        bgPolls += 1;
        if (bgPolls <= 2) {
          return {
            ok: true, active_jobs: 1,
            queue: [{ id: 'job-bg', state: 'running', count: 1 }],
            images: [
              { image_id: 8002, work_id: 80, url: '/api/atelier/images/8002/image', width: 1536, height: 1024 },
            ],
            recent_error: '',
          };
        }
        phase = 'bg-done';
      }
      return {
        ok: true, active_jobs: 0, queue: [],
        images: [
          { image_id: 8003, work_id: 80, url: '/api/atelier/images/8003/image', width: 1536, height: 1024 },
          { image_id: 8002, work_id: 80, url: '/api/atelier/images/8002/image', width: 1536, height: 1024 },
        ],
        recent_error: '',
      };
    },
    showArt: (src) => lifeShown.push(src),
    restore: () => lifeShown.push('restore'),
    loadSettings: async () => ({ ok: true }),
    onQueueError: (err) => lifeErrors.push(err),
    target: lifeTarget,
    sleep: async () => {},
    waitTries: 4,
  });

  // 1) 瞬时空窗 + 网络瞬断 + 连续 2 张完整收口（且有进展不被 waitTries=4 提前截断）
  await batchDrawSongArt({ count: 2, label: '连续两张' });
  for (let i = 0; i < 20 && lifeArt.images().length < 2; i += 1) {
    await new Promise((r) => setTimeout(r, 10));
  }
  assert.equal(lifeArt.images().length, 2, '瞬时空窗与网络波动后仍须跟完连续 2 张成图');
  assert.equal(songArtMeta().queueCount, 0, '2 张全完成后队列准确归零');
  assert.equal(lifeErrors.length, 0, '正常完成不得误报错');

  // 2) 后端失败：不静默消失，明确触发 onQueueError 且暴露 recentError
  phase = 'fail';
  await batchDrawSongArt({ count: 3, label: '触发503' });
  for (let i = 0; i < 20 && lifeErrors.length === 0; i += 1) {
    await new Promise((r) => setTimeout(r, 10));
  }
  assert.equal(lifeErrors.length, 1, '后端构思 503 失败必须显性通知用户而非静默消失');
  assert.match(lifeErrors[0], /503/);
  assert.match(songArtMeta().recentError, /503/, '面板可通过 songArtMeta().recentError 展示最近失败原因');

  // 3) 前后台切换恢复：切回前台时若服务端仍有在途任务，立刻恢复生成中跟踪并在完成后准确收口
  phase = 'bg-running';
  bgPolls = 0;
  docTarget.visibilityState = 'hidden';
  docTarget.dispatchEvent(new Event('visibilitychange'));
  docTarget.visibilityState = 'visible';
  docTarget.dispatchEvent(new Event('visibilitychange'));
  for (let i = 0; i < 20 && !lifeArt.images().some((im) => im.image_id === 8003); i += 1) {
    await new Promise((r) => setTimeout(r, 10));
  }
  assert.equal(bgPolls >= 2, true, '切回前台发现服务端仍在生成，必须恢复轮询直至完成');
  assert.equal(songArtMeta().queueCount, 0, '后台续接的任务完成后准确收口');
  assert.equal(lifeArt.images().some((im) => im.image_id === 8003), true, '切回前台后新成图必须同步进列表');

  // 4) 已完成任务切回前台不重复触发或误报错
  const errsBefore = lifeErrors.length;
  docTarget.visibilityState = 'hidden';
  docTarget.dispatchEvent(new Event('visibilitychange'));
  docTarget.visibilityState = 'visible';
  docTarget.dispatchEvent(new Event('visibilitychange'));
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(songArtMeta().queueCount, 0);
  assert.equal(lifeErrors.length, errsBefore);

  lifeArt.dispose();

  // 5) P1-1 回归：连续网络异常导致轮询退出后，切回前台收到已完成/失败必须彻底摘掉转圈并呈现失败原因
  let netPhase = 'offline';
  let netFailCalls = 0;
  const doc2 = new EventTarget();
  doc2.visibilityState = 'visible';
  const target2 = new EventTarget();
  target2.document = doc2;
  const errs2 = [];
  const art2 = createSongArt({
    getSnap: () => ({ song: { id: 'life-2', title: '长任务', artist: 'B', album: '', albumId: '' }, listened: 20 }),
    post: async () => ({ ok: true, mode: 'wait', total: 1, started: 1, variants: ['mygo-auto'] }),
    get: async () => {
      netFailCalls += 1;
      if (netPhase === 'offline' && netFailCalls <= 5) throw new Error('offline');
      return { ok: true, active_jobs: 0, queue: [], images: [], recent_error: '生图超时未完成' };
    },
    showArt: () => {},
    restore: () => {},
    loadSettings: async () => ({ ok: true }),
    onQueueError: (e) => errs2.push(e),
    target: target2,
    sleep: async () => {},
    waitTries: 3,
  });
  await batchDrawSongArt({ count: 1, label: '断网恢复' });
  await new Promise((r) => setTimeout(r, 30));
  // 退出当时就必须清掉本地队列与转圈并给出网络错误，绝不留僵尸转圈
  assert.equal(songArtMeta().queueCount, 0, '连续断网放弃轮询当时必须立刻清转圈，绝不闩死');
  assert.equal(songArtMeta().recentError, '连不上，没对上这轮生成结果');
  assert.deepEqual(errs2, ['连不上，没对上这轮生成结果']);
  netPhase = 'recovered-fail';
  doc2.visibilityState = 'hidden';
  doc2.dispatchEvent(new Event('visibilitychange'));
  doc2.visibilityState = 'visible';
  doc2.dispatchEvent(new Event('visibilitychange'));
  await new Promise((r) => setTimeout(r, 30));
  assert.equal(songArtMeta().queueCount, 0, '断网超时后回前台收到 0 在途保持干净收口');
  assert.equal(songArtMeta().recentError, '生图超时未完成');
  assert.deepEqual(errs2, ['连不上，没对上这轮生成结果', '生图超时未完成']);
  art2.dispose();
}

console.log('song art v2 player: tools/status poll, redraw, cast variants, mix crossover, suspend, syncCleared, lock, stale, auto favorites, auto all, cycle, global wallpaper, park and keep-as-wallpaper passed');
