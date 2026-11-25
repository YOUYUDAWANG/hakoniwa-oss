import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createMusicEngine } from '../hakoniwa/static/views/music-engine.js';
import {
  createSongArt, applySongArtPrefs, songArtPrefs, songArtState, songArtMeta,
  toggleSongArt, redrawSongArt, switchSongArtVariant, suspendSongArt, syncSongArtCleared, cycleSongArt, AUTO_AFTER_SECONDS,
  parkSongArt, unparkSongArt,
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
const song = (id, albumId) => ({ id, title: `歌${id}`, artist: '示例乐队', album: '光', albumId, coverArt: `al-${albumId}`, duration: 300 });
const target = new EventTarget();
const changed = () => target.dispatchEvent(new Event('nijika-music-change'));

assert.equal(songArtState(), 'idle');
assert.equal(songArtPrefs().moment, false, '跟着此刻走默认关闭');
assert.equal((await toggleSongArt()).ok, false);

await engine.command('play', { songs: [song('a', 'al1'), song('b', 'al1'), song('locked', 'al2'), song('slow', 'al3'), song('c', 'al4')] });

const posts = [];
const gets = [];
const paints = [];
let statusReply = null;
let releaseWait = null;
const imagesReply = {};

const art = createSongArt({
  getSnap: () => engine.snapshot(),
  post: async (_path, body) => {
    posts.push(body);
    if (body.song_id === 'locked') return { ok: true, mode: 'hold', reason: 'locked' };
    if (body.song_id === 'slow') return { ok: true, mode: 'wait', reason: 'pending', variant: `${songArtPrefs().subject}-${songArtPrefs().style}` };
    const variant = `${songArtPrefs().subject}-${songArtPrefs().style}`;
    if (body.redraw) {
      statusReply = { ok: true, mode: 'art', variant, atelier_work_id: 88, url: `/api/music/song-art/${body.song_id}/image?v=${variant}&t=2` };
      return { ok: true, mode: 'wait', reason: 'pending', variant };
    }
    return { ok: true, mode: 'art', variant, atelier_work_id: 77, url: `/api/music/song-art/${body.song_id}/image?v=${variant}`, generated: false };
  },
  get: async (url) => {
    gets.push(url);
    const m = url.match(/song-art\/([^/]+)\/images$/);
    if (m) return { ok: true, images: imagesReply[decodeURIComponent(m[1])] || [] };
    if (url.includes('slow')) {
      await new Promise((r) => { releaseWait = r; });
      return { ok: true, mode: 'art', variant: 'song-auto', url: '/api/music/song-art/slow/image?v=song-auto' };
    }
    return statusReply;
  },
  showArt: (src) => paints.push(['art', src]),
  restore: () => paints.push(['restore']),
  loadSettings: async () => ({ album_reuse: false, subject: 'song', style: 'auto' }),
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

// 切设置时可平滑切换到新变体
applySongArtPrefs({ subject: 'nijika', style: 'preset' });
await switchSongArtVariant();
assert.deepEqual(paints.at(-1), ['art', '/api/music/song-art/a/image?v=nijika-preset']);
assert.equal(songArtState(), 'shown');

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

// 切歌自动收起
await toggleSongArt();
await engine.command('next');
changed();
assert.equal(paints.at(-1)[0], 'restore');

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

// ---- 2026-11-16 用户点选的新设置（）----
// 设置：画风范围只认目录里的，空的不收；跟着此刻走、收藏自动画能开关
applySongArtPrefs({ subject: 'example_band', style: 'limited', stylePool: ['rella', 'nope', 'film'], moment: false, autoFav: true });
assert.deepEqual(songArtPrefs().stylePool, ['film', 'rella']);
assert.equal(songArtPrefs().subject, 'example_band');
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
  const again = createSongArt({
    getSnap: () => ({}),
    post: async () => ({ ok: true }),
    get: async () => ({ ok: true, images: [] }),
    showArt: (src) => shown.push(src),
    restore: () => shown.push('restore'),
    loadSettings: async () => ({ keep: true, pinned: { song_id: 'k9', variant: 'song-auto', url: '/api/atelier/images/9/image' } }),
    target: new EventTarget(),
    sleep: async () => {},
  });
  await new Promise((r) => setTimeout(r, 0));
  assert.deepEqual(shown, ['/api/atelier/images/9/image']);
  again.dispose();
  applySongArtPrefs({ keep: false });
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

console.log('song art v2 player: tools/status poll, redraw, switchVariant, suspend, syncCleared, lock, stale, auto favorites, auto all, cycle, global wallpaper, park and keep-as-wallpaper passed');
