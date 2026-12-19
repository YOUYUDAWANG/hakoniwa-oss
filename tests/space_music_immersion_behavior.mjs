// 画室听歌沉浸体验端到端回归（2026-12-11）：
// 1) 亮/暗调曲绘均保持舒适暖白字（不翻刺眼黑字），撤掉原 0.56 浓灰脏块改为画作同色系柔护底（<= 0.34）；
// 2) 画风匹配字体 + 严格中日文衬线栈分离：中文译文与中文歌主词一律优先宋体（绝不混入缺字日文明朝导致忽大忽小），日文主词配明朝；
// 3) 静息隐退（H 键 / 空白处双击 / 播放闲置 3.5s）：顶栏、底栏、上下暗边淡出，静息唱片落款与 2px 贴底进度丝出现；
// 4) 分区域边缘显露（ref）：画作中央移动不唤醒；顶沿只唤醒顶栏且收起落款；底沿只唤醒底栏且收起进度丝；鼠标点击按钮后移开正常退隐；Tab 聚焦仅唤醒对应栏；
// 5) 宽屏三档版式（V 键与底栏版式钮：侧栏 / 连续滑动纵排诗笺 / 暗房展廊纯赏）：
//    - 纵排诗笺渲染整首持久诗列（5+ 列可见、大字号存在感、景深虚化），点击诗行原地平滑滑动轨道（不重建 DOM 闪跳）；
//    - 展廊纯赏零裁切装裱 + 暗房墙底 + 暖白铭牌轻字幕，刷新后记忆版式；
// 6) 窄屏安全退回与离开听歌页清理全部沉浸属性。
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const SHOTS_DIR = process.argv[2] ? path.resolve(process.argv[2]) : '';
const BRIGHT_ART_FILE = process.env.IMMERSION_BRIGHT_ART || '';
const BRIGHT_ART_SIDE = process.env.IMMERSION_ART_SIDE || 'left';

const HTML = `<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>画室听歌沉浸回归</title>
<link rel="stylesheet" href="/static/ui/tokens.css">
<link rel="stylesheet" href="/static/ui/components.css">
<link rel="stylesheet" href="/static/app.css">
<style>html,body{margin:0;background:#141210}</style>
<div id="toast-host" popover="manual"></div>
<div id="host"></div>
<script type="module">
  import spaceView from '/static/space/space-shell.js';
  await spaceView(document.getElementById('host'));
  document.documentElement.dataset.spaceReady = '1';
</script>`;

const TYPES = {
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.webp': 'image/webp',
  '.woff2': 'font/woff2',
};

const brightArtSvg = () => `<svg xmlns="http://www.w3.org/2000/svg" width="1536" height="1024" viewBox="0 0 1536 1024">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#8ab4e6"/>
      <stop offset="52%" stop-color="#c9dcf0"/>
      <stop offset="100%" stop-color="#e5e8ee"/>
    </linearGradient>
    <radialGradient id="sun" cx="28%" cy="32%" r="55%">
      <stop offset="0%" stop-color="#fffdf6" stop-opacity="0.72"/>
      <stop offset="100%" stop-color="#92b8e4" stop-opacity="0.08"/>
    </radialGradient>
  </defs>
  <rect width="1536" height="1024" fill="url(#bg)"/>
  <rect width="1536" height="1024" fill="url(#sun)"/>
  <circle cx="1090" cy="480" r="240" fill="#7094c4" fill-opacity="0.45"/>
  <circle cx="1060" cy="430" r="145" fill="#f3ebe4" fill-opacity="0.72"/>
</svg>`;

const darkArtSvg = () => `<svg xmlns="http://www.w3.org/2000/svg" width="1536" height="1024" viewBox="0 0 1536 1024">
  <defs>
    <linearGradient id="dbg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#111827"/>
      <stop offset="55%" stop-color="#1e2438"/>
      <stop offset="100%" stop-color="#2b1e2d"/>
    </linearGradient>
  </defs>
  <rect width="1536" height="1024" fill="url(#dbg)"/>
  <circle cx="1080" cy="460" r="210" fill="#e6a756" fill-opacity="0.22"/>
</svg>`;

const WAV = (() => {
  const sr = 8000;
  const samples = sr * 40;
  const bytes = Buffer.alloc(44 + samples, 128);
  bytes.write('RIFF', 0); bytes.writeUInt32LE(36 + samples, 4);
  bytes.write('WAVEfmt ', 8); bytes.writeUInt32LE(16, 16);
  bytes.writeUInt16LE(1, 20); bytes.writeUInt16LE(1, 22);
  bytes.writeUInt32LE(sr, 24); bytes.writeUInt32LE(sr, 28);
  bytes.writeUInt16LE(1, 32); bytes.writeUInt16LE(8, 34);
  bytes.write('data', 36); bytes.writeUInt32LE(samples, 40);
  // 写入柔和 180Hz 低中频正弦波供 AnalyserNode 实测真实音频脉冲（无爆音）
  for (let i = 0; i < samples; i++) {
    bytes[44 + i] = Math.round(128 + 52 * Math.sin((2 * Math.PI * 180 * i) / sr));
  }
  return bytes;
})();

const SONGS = [
  { id: 'anemone', title: 'いつものピースサイン', artist: 'Liella!', album: 'Bubble Rise / Special Color', albumId: 'al1', artistId: 'ar1', duration: 212, starred: true, coverArt: 'c1' },
  { id: 'sunny-zh', title: '晴天', artist: '周杰伦', album: '叶惠美', albumId: 'al2', artistId: 'ar2', duration: 269, starred: true, coverArt: 'c2' },
  { id: 'ai-zokusei', title: '愛属性', artist: 'ヰ世界情緒', album: '愛属性 (Cover)', albumId: 'al3', artistId: 'ar3', duration: 182, starred: true, coverArt: 'c3' },
];

const ART_IMAGES_JA = [
  {
    image_id: 101, work_id: 11, variant: 'character-impasto',
    style_key: 'impasto', style_label: '印象阔笔油画', label: '原作角色 · 印象阔笔油画',
    width: 1536, height: 1024, starred: true, is_cover: true, lyric_side: BRIGHT_ART_SIDE,
    song_title: SONGS[0].title, song_artist: SONGS[0].artist,
    url: '/api/atelier/images/101/image', thumb_url: '/api/atelier/images/101/image?thumb=1',
    archived: false, created_at: '2026-12-11T01:00:00Z',
  },
  {
    image_id: 102, work_id: 11, variant: 'character-film',
    style_key: 'film', style_label: '胶片水彩', label: '原作角色 · 胶片水彩',
    width: 1536, height: 1024, starred: false, is_cover: false, lyric_side: 'left',
    song_title: SONGS[0].title, song_artist: SONGS[0].artist,
    url: '/api/atelier/images/102/image', thumb_url: '/api/atelier/images/102/image?thumb=1',
    archived: false, created_at: '2026-12-11T02:00:00Z',
  },
];

const ART_IMAGES_ZH = [
  {
    image_id: 201, work_id: 12, variant: 'character-oil',
    style_key: 'oil', style_label: '古典油画', label: '原作角色 · 古典油画',
    width: 1536, height: 1024, starred: true, is_cover: true, lyric_side: 'left',
    song_title: SONGS[1].title, song_artist: SONGS[1].artist,
    url: '/api/atelier/images/101/image', thumb_url: '/api/atelier/images/101/image?thumb=1',
    archived: false, created_at: '2026-12-11T03:00:00Z',
  },
];

const ART_IMAGES_AI = [
  {
    image_id: 301, work_id: 13, variant: 'character-watercolor',
    style_key: 'watercolor', style_label: '透明水彩', label: '原作角色 · 透明水彩',
    width: 1536, height: 1024, starred: true, is_cover: true, lyric_side: 'left',
    song_title: SONGS[2].title, song_artist: SONGS[2].artist,
    url: '/api/atelier/images/101/image', thumb_url: '/api/atelier/images/101/image?thumb=1',
    archived: false, created_at: '2026-12-13T01:00:00Z',
  },
  { ...ART_IMAGES_JA[1], image_id: 302, work_id: 13, song_title: SONGS[2].title, song_artist: SONGS[2].artist },
];

const makeW = (chunks, stepMs = 450) => chunks.map((text, i) => [i * stepMs, Math.round(stepMs * 0.92), text]);

const LYRICS_AI = {
  synced: true,
  lines: [
    {
      t: 0,
      text: 'ラブラブソードで敵も味方もぶった斬ってしまうわ，',
      sub: '挥动爱之剑 将敌友统统斩尽杀绝',
    },
    {
      t: 4000,
      text: 'そうなら良かったのにな，',
      sub: '若能如此该有多好 稍有一毫米的偏差便会化作剧毒',
    },
    {
      t: 8000,
      text: '愛属性，',
      sub: '稍有一毫米的偏差 便会化作剧毒\n可我却视作宝物怀揣在心',
      w: makeW(['愛', '属', '性', '，'], 380),
    },
    {
      t: 12000,
      text: '1mmのズレで毒になるそれを，',
      sub: '稍有一毫米的偏差 便会化作剧毒',
    },
  ],
};

const LYRICS_JA = {
  synced: true,
  lines: [
    {
      t: 0,
      text: '離れてても いつものピースサイン',
      sub: '即便相隔万里 依然是熟悉的剪刀手',
      w: makeW(['離れ', 'てて', 'も ', 'いつ', 'もの', 'ピース', 'サイン'], 480),
    },
    {
      t: 4000,
      text: 'No void, No distance...',
      sub: '没有空白 也没有距离',
      w: makeW(['No ', 'void, ', 'No ', 'distance...'], 720),
    },
    {
      t: 8000,
      text: 'ほら大空に伸びる 白い何本ものライン',
      sub: '看啊 伸向晴空的 那一道道白色航迹',
      w: makeW(['ほら', '大空', 'に', '伸びる ', '白い', '何本', 'もの', 'ライン'], 450),
      bg: [
        {
          t: 8200,
          d: 2600,
          text: '(ずっと遠くまで)',
          sub: '（一直延伸到远方）',
          w: makeW(['(', 'ずっと', '遠く', 'まで', ')'], 420),
        },
      ],
    },
    { t: 12000, text: '風に揺れる 制服の裾を押さえて', sub: '迎着微风 轻轻按住摇曳的裙摆' },
    { t: 16000, text: '笑った顔が まぶしくて目を細めた', sub: '你的笑容太过耀眼 让我微微眯起双眼' },
    { t: 20000, text: '名前のない 朝がそっと始まる', sub: '无名的清晨正悄悄拉开序幕' },
    { t: 24000, text: 'また明日も ここで待ち合わせよう', sub: '明天也要在这里 不见不散吧' },
  ],
};

const LYRICS_ZH = {
  synced: true,
  lines: [
    { t: 0, text: '故事的小黄花 从出生那年就飘着', sub: '' },
    { t: 5000, text: '童年的荡秋千 随记忆一直晃到现在', sub: '' },
    { t: 10000, text: '刮风这天 我试过握着你手', sub: '' },
    { t: 15000, text: '但偏偏 雨渐渐 大到我看你不见', sub: '' },
    { t: 20000, text: '还要多久 我才能在你身边', sub: '' },
  ],
};

const server = http.createServer((req, res) => {
  const u = new URL(req.url, 'http://127.0.0.1');
  const json = (obj) => { res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' }); res.end(JSON.stringify(obj)); };

  if (u.pathname === '/') { res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' }); return res.end(HTML); }
  if (u.pathname.startsWith('/api/music/stream/')) {
    const range = req.headers.range;
    if (range) {
      const m = /bytes=(\d+)-(\d*)/.exec(range);
      const start = m ? Number(m[1]) : 0;
      const end = m && m[2] ? Math.min(WAV.length - 1, Number(m[2])) : WAV.length - 1;
      const slice = WAV.subarray(start, end + 1);
      res.writeHead(206, {
        'Content-Type': 'audio/wav',
        'Accept-Ranges': 'bytes',
        'Content-Range': `bytes ${start}-${end}/${WAV.length}`,
        'Content-Length': slice.length,
      });
      return res.end(slice);
    }
    res.writeHead(200, { 'Content-Type': 'audio/wav', 'Accept-Ranges': 'bytes', 'Content-Length': WAV.length });
    return res.end(WAV);
  }
  if (u.pathname.startsWith('/api/music/cover/')) {
    res.writeHead(200, { 'Content-Type': 'image/svg+xml' });
    return res.end(darkArtSvg());
  }
  if (u.pathname === '/api/atelier/images/101/image') {
    if (BRIGHT_ART_FILE && fs.existsSync(BRIGHT_ART_FILE)) {
      const ext = path.extname(BRIGHT_ART_FILE).toLowerCase();
      res.writeHead(200, { 'Content-Type': ext === '.png' ? 'image/png' : 'image/jpeg' });
      return res.end(fs.readFileSync(BRIGHT_ART_FILE));
    }
    res.writeHead(200, { 'Content-Type': 'image/svg+xml' });
    return res.end(brightArtSvg());
  }
  if (u.pathname === '/api/atelier/images/102/image') {
    res.writeHead(200, { 'Content-Type': 'image/svg+xml' });
    return res.end(darkArtSvg());
  }
  if (u.pathname === '/api/music/song-art/settings') {
    return json({ ok: true, album_reuse: false, subject: 'character', cast: {}, count: 'auto', favorites: [], style: 'auto', style_pool: ['impasto', 'film', 'oil'], favorite_styles: ['impasto', 'film'], moment: false, auto_favorites: false, auto_all: false, everywhere: true, keep: false, style_fixed: 'impasto', auto_after: 10 });
  }
  if (u.pathname === '/api/music/song-art/anemone/images') {
    return json({ ok: true, images: ART_IMAGES_JA, cover_image_id: 101, archived_count: 0, queue: [], active_jobs: 0 });
  }
  if (u.pathname === '/api/music/song-art/sunny-zh/images') {
    return json({ ok: true, images: ART_IMAGES_ZH, cover_image_id: 201, archived_count: 0, queue: [], active_jobs: 0 });
  }
  if (u.pathname === '/api/music/song-art/ai-zokusei/images') {
    return json({ ok: true, images: ART_IMAGES_AI, cover_image_id: 301, archived_count: 0, queue: [], active_jobs: 0 });
  }
  if (u.pathname === '/api/music/song-art' && req.method === 'POST') {
    return json({ ok: true, mode: 'art', variant: ART_IMAGES_JA[0].variant, atelier_work_id: 11, image_id: 101, starred: true, url: ART_IMAGES_JA[0].url, generated: false });
  }
  if (u.pathname === '/api/music/song-art/stories') return json({ ok: true, stories: [] });
  if (u.pathname === '/api/music/lyrics/anemone') return json(LYRICS_JA);
  if (u.pathname === '/api/music/lyrics/sunny-zh') return json(LYRICS_ZH);
  if (u.pathname === '/api/music/lyrics/ai-zokusei') return json(LYRICS_AI);
  if (u.pathname.startsWith('/api/music/mv/')) return json({ ok: true, available: false });
  if (u.pathname === '/api/music/config') return json({ ok: true, configured: true, mode: 'internal' });
  if (u.pathname === '/api/music/home') return json({ ok: true, configured: true, recent: [], newest: [], random: SONGS, playlists: [] });
  if (u.pathname === '/api/music/auto') return json({ ok: true, enabled: false });
  if (u.pathname === '/api/music/offers') return json({ ok: true, offer: null });
  if (u.pathname === '/api/space/desk') return json({ ok: true, empty: true, cards: [], summary: '' });
  if (u.pathname === '/api/space/wallpaper') return json({ ok: true, src: '' });
  if (u.pathname === '/api/butler/items') return json({ ok: true, items: [] });
  if (u.pathname === '/api/butler/runs') return json({ ok: true, runs: [] });
  if (u.pathname === '/api/chat/threads') return json({ ok: true, threads: [] });
  if (u.pathname === '/api/music/scrobble' || u.pathname === '/api/music/report' || u.pathname === '/api/music/session') return json({ ok: true });
  if (u.pathname.startsWith('/api/')) return json({ ok: true });

  if (u.pathname.startsWith('/static/')) {
    const file = path.join(STATIC, u.pathname.slice('/static/'.length));
    if (fs.existsSync(file) && fs.statSync(file).isFile()) {
      res.writeHead(200, { 'Content-Type': TYPES[path.extname(file)] || 'application/octet-stream' });
      return fs.createReadStream(file).pipe(res);
    }
  }
  res.writeHead(404); res.end('not found');
});

await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
const base = `http://127.0.0.1:${server.address().port}`;
const browser = await launchChromium();

try {
  if (SHOTS_DIR) fs.mkdirSync(SHOTS_DIR, { recursive: true });
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', (e) => errors.push(String(e)));

  await page.addInitScript((songs) => {
    localStorage.setItem('hk.space.music.mode', 'clean');
    localStorage.removeItem('hk.space.music.stageLayout');
    localStorage.removeItem('hk.space.music.hideSub');
    localStorage.setItem('hakoniwa.music.v1', JSON.stringify({
      queue: songs, idx: 0, volume: 0.7, repeat: 'off', shuffled: false,
    }));
  }, SONGS);

  await page.goto(`${base}/#/space/music`);
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady === '1');
  await page.waitForSelector('.sp-vinyl-pod .spm-song-art');
  await page.waitForTimeout(250);

  // 1. 打开亮调印象派曲绘（101 impasto）：保持暖白字 + 柔护底 + 严格中日文衬线栈分离
  await page.click('.sp-vinyl-pod .spm-song-art');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.getAttribute('data-song-art') === 'on');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.getAttribute('data-art-tone') === 'bright', null, { timeout: 4000 });
  await page.waitForSelector('.sp-lyrics-scroller .sp-lyric-row');
  await page.waitForTimeout(350);

  const brightState = await page.evaluate(() => {
    const sr = document.querySelector('.hk-space-root');
    const jp = document.querySelector('.sp-lyrics-scroller .sp-lyric-jp');
    const zh = document.querySelector('.sp-lyrics-scroller .sp-lyric-zh');
    return {
      artTone: sr.getAttribute('data-art-tone'),
      artInk: sr.getAttribute('data-art-ink'),
      artFont: sr.getAttribute('data-art-font'),
      lyricLang: sr.getAttribute('data-lyric-lang'),
      stageLayout: sr.getAttribute('data-stage-layout'),
      scrimA: Number(getComputedStyle(sr).getPropertyValue('--sp-art-scrim-a')),
      jpColor: getComputedStyle(jp).color,
      jpAfterColor: jp.querySelector('.sp-lyric-w') ? getComputedStyle(jp.querySelector('.sp-lyric-w'), '::after').color : '',
      jpFont: getComputedStyle(jp).fontFamily,
      zhFont: getComputedStyle(zh).fontFamily,
      zhLang: zh.getAttribute('lang'),
    };
  });
  assert.equal(brightState.artTone, 'bright', `应识别亮调晴空/油画：${JSON.stringify(brightState)}`);
  assert.equal(brightState.artInk, 'light', '亮画保持舒适暖白字不翻黑');
  assert.equal(brightState.artFont, 'serif', '印象油画配衬线体');
  assert.equal(brightState.lyricLang, 'ja', '含假名歌曲识别为日文');
  assert.ok(brightState.scrimA >= 0.14 && brightState.scrimA <= 0.36, `柔护底应轻于原 0.56：${brightState.scrimA}`);
  assert.ok(brightState.jpColor.includes('255, 252, 246') || brightState.jpColor.includes('255, 253, 248'), `亮画歌词保持暖白：${brightState.jpColor}`);
  assert.ok(brightState.jpAfterColor.includes('255, 253, 248'), `侧栏逐字高亮层为纯暖白：${brightState.jpAfterColor}`);
  assert.ok(/Hiragino Mincho|Noto Serif CJK JP/i.test(brightState.jpFont), `日文主词用日文明朝：${brightState.jpFont}`);
  assert.ok(/^"?Songti SC/i.test(brightState.zhFont) && !/Hiragino Mincho/i.test(brightState.zhFont), `中文译文必须优先宋体、不得混日文明朝：${brightState.zhFont}`);
  assert.equal(brightState.zhLang, 'zh-Hans');
  if (SHOTS_DIR) await page.screenshot({ path: path.join(SHOTS_DIR, '01-side-bright-controls.png') });

  // 1b. 验证 Ken Burns 呼吸漂移（暂停定格）+ 电影交叉转场时长 + T 键显隐译文
  const canvasPaused = await page.evaluate(() => {
    const img = document.querySelector('.sp-bg-img.is-active');
    const cs = getComputedStyle(img);
    return {
      animName: cs.animationName,
      playState: cs.animationPlayState,
      transProp: cs.transitionProperty,
    };
  });
  assert.equal(canvasPaused.animName, 'spm-living-canvas', `满屏曲绘应挂呼吸漂移动画：${JSON.stringify(canvasPaused)}`);
  assert.equal(canvasPaused.playState, 'paused', '暂停时画作定格在当前帧不晃动');
  assert.ok(canvasPaused.transProp.includes('opacity') && canvasPaused.transProp.includes('transform'), `电影级交叉转场含 opacity+transform：${canvasPaused.transProp}`);

  // T 键切换译文显隐（持久化 localStorage）
  await page.keyboard.press('t');
  await page.waitForTimeout(120);
  assert.equal(await page.evaluate(() => getComputedStyle(document.querySelector('.sp-lyrics-scroller .sp-lyric-zh')).display), 'none', '按 T 隐藏侧栏译文');
  assert.equal(await page.evaluate(() => localStorage.getItem('hk.space.music.hideSub')), '1');
  await page.keyboard.press('t');
  await page.waitForTimeout(120);
  assert.notEqual(await page.evaluate(() => getComputedStyle(document.querySelector('.sp-lyrics-scroller .sp-lyric-zh')).display), 'none', '再按 T 恢复显示译文');
  assert.equal(await page.evaluate(() => localStorage.getItem('hk.space.music.hideSub')), null);

  // S 键手动切换歌词左右侧，切回原侧验证不干扰后续断言
  const sideInit = await page.evaluate(() => document.querySelector('.hk-space-root')?.getAttribute('data-art-side'));
  await page.keyboard.press('s');
  await page.waitForTimeout(140);
  const sideFlipped = await page.evaluate(() => ({
    side: document.querySelector('.hk-space-root')?.getAttribute('data-art-side'),
    lock: document.querySelector('.hk-space-root')?.getAttribute('data-art-side-lock'),
  }));
  assert.notEqual(sideFlipped.side, sideInit, `按 S 应翻转歌词侧：${sideInit} -> ${JSON.stringify(sideFlipped)}`);
  assert.equal(sideFlipped.lock, sideFlipped.side);
  await page.keyboard.press('s');
  await page.waitForTimeout(140);
  assert.equal(await page.evaluate(() => document.querySelector('.hk-space-root')?.getAttribute('data-art-side')), sideInit, '再按 S 切回原侧');

  // 2. 按 H 进入静息纯享 + 边缘显露验证（ref）
  await page.mouse.move(720, 450);
  await page.keyboard.press('h');
  await page.waitForTimeout(500);
  const zenState = await page.evaluate(() => {
    const sr = document.querySelector('.hk-space-root');
    return {
      immersed: sr.hasAttribute('data-music-immersed'),
      topOp: Number(getComputedStyle(document.querySelector('.sp-topbar')).opacity),
      podOp: Number(getComputedStyle(document.querySelector('.sp-vinyl-pod')).opacity),
      coloOp: Number(getComputedStyle(document.querySelector('.spm-colophon')).opacity),
      coloColor: getComputedStyle(document.querySelector('.spm-colophon')).color,
      coloTitle: document.querySelector('.spm-colophon-title')?.textContent,
      barOp: Number(getComputedStyle(document.querySelector('.spm-immersed-bar')).opacity),
    };
  });
  assert.equal(zenState.immersed, true);
  assert.equal(zenState.topOp, 0);
  assert.equal(zenState.podOp, 0);
  assert.equal(zenState.coloOp, 1);
  assert.ok(zenState.coloColor.includes('255, 253, 248'), `落款保持暖白：${zenState.coloColor}`);
  assert.equal(zenState.coloTitle, SONGS[0].title);
  assert.ok(zenState.barOp > 0.5);
  if (SHOTS_DIR) await page.screenshot({ path: path.join(SHOTS_DIR, '02-side-bright-immersed.png') });

  // 画作中央移动：不唤醒任何栏
  await page.mouse.move(680, 420);
  await page.mouse.move(760, 480);
  await page.waitForTimeout(150);
  assert.deepEqual(await page.evaluate(() => ({
    topOp: Number(getComputedStyle(document.querySelector('.sp-topbar')).opacity),
    podOp: Number(getComputedStyle(document.querySelector('.sp-vinyl-pod')).opacity),
  })), { topOp: 0, podOp: 0 });

  // 顶沿唤醒顶栏
  await page.mouse.move(720, 22);
  await page.waitForFunction(() => Number(getComputedStyle(document.querySelector('.sp-topbar')).opacity) > 0.98, null, { timeout: 2500 });
  assert.equal(await page.evaluate(() => Number(getComputedStyle(document.querySelector('.sp-vinyl-pod')).opacity)), 0);
  assert.ok(await page.evaluate(() => Number(getComputedStyle(document.querySelector('.spm-colophon')).opacity) < 0.02));

  // 底沿唤醒底栏
  await page.mouse.move(720, 870);
  await page.waitForFunction(() => Number(getComputedStyle(document.querySelector('.sp-topbar')).opacity) < 0.02
    && Number(getComputedStyle(document.querySelector('.sp-vinyl-pod')).opacity) > 0.98, null, { timeout: 2500 });
  assert.ok(await page.evaluate(() => Number(getComputedStyle(document.querySelector('.spm-immersed-bar')).opacity) < 0.02));

  // 键盘 Tab 聚焦顶栏仅唤醒顶栏
  await page.mouse.move(720, 450);
  await page.waitForFunction(() => Number(getComputedStyle(document.querySelector('.sp-vinyl-pod')).opacity) < 0.02, null, { timeout: 2500 });
  await page.locator('.sp-topbar .sp-settings-link').focus();
  await page.waitForFunction(() => Number(getComputedStyle(document.querySelector('.sp-topbar')).opacity) > 0.98, null, { timeout: 2500 });
  assert.ok(await page.evaluate(() => Number(getComputedStyle(document.querySelector('.sp-vinyl-pod')).opacity) < 0.02));
  await page.evaluate(() => document.activeElement?.blur());
  await page.waitForFunction(() => Number(getComputedStyle(document.querySelector('.sp-topbar')).opacity) < 0.02, null, { timeout: 2500 });

  // 3. 按 V 切到连续滑动逐字纵排诗笺：5+ 列持久轨道、无竖线、真逐字自上而下扫光、滚轮浏览、点击平滑滑动
  await page.mouse.move(720, 450);
  await page.keyboard.press('v');
  await page.waitForTimeout(480);
  const vertBefore = await page.evaluate(() => {
    const sr = document.querySelector('.hk-space-root');
    const stage = document.querySelector('.spm-poem-stage');
    const track = document.querySelector('.spm-poem-track');
    const sub = document.querySelector('.spm-poem-sub');
    const cols = [...document.querySelectorAll('.spm-poem-col')];
    const cur = document.querySelector('.spm-poem-col[data-d="0"]');
    const next = document.querySelector('.spm-poem-col[data-d="1"]');
    const far2 = document.querySelector('.spm-poem-col[data-d="2"]');
    const curBox = cur?.getBoundingClientRect();
    const nextBox = next?.getBoundingClientRect();
    const firstW = cur?.querySelector('.sp-lyric-w');
    cols.forEach((n, i) => { n.__hkPersistentId = i; });
    return {
      layout: sr.getAttribute('data-stage-layout'),
      stageWidth: Math.round(stage.getBoundingClientRect().width),
      colCount: cols.length,
      writingMode: cur ? getComputedStyle(cur).writingMode : '',
      afterContent: cur ? getComputedStyle(cur, '::after').content : '',
      hasWords: Boolean(cur?.classList.contains('has-words')),
      wordCount: cur ? cur.querySelectorAll('.sp-lyric-w').length : 0,
      wordMask: firstW ? getComputedStyle(firstW, '::after').maskImage : '',
      curFontSize: cur ? parseFloat(getComputedStyle(cur).fontSize) : 0,
      curWidth: curBox ? Math.round(curBox.width) : 0,
      curX: curBox ? Math.round(curBox.x) : 0,
      nextX: nextBox ? Math.round(nextBox.x) : 0,
      curFilter: cur ? getComputedStyle(cur).filter : '',
      nextFilter: next ? getComputedStyle(next).filter : '',
      far2Op: far2 ? Number(getComputedStyle(far2).opacity) : 0,
      trackX: track.style.getPropertyValue('--poem-x'),
      trackTransition: getComputedStyle(track).transitionProperty,
      subFont: getComputedStyle(sub).fontFamily,
      subText: sub.textContent.trim(),
    };
  });
  assert.equal(vertBefore.layout, 'vertical');
  assert.ok(vertBefore.colCount === 7, `纵排轨道应持有整首全部诗列：${vertBefore.colCount}`);
  assert.ok(vertBefore.stageWidth >= 420, `纵排舞台应有足够视觉存在感：${vertBefore.stageWidth}`);
  assert.equal(vertBefore.writingMode, 'vertical-rl');
  assert.equal(vertBefore.afterContent, 'none', `纵排当前句不得再画多余竖线：${vertBefore.afterContent}`);
  assert.equal(vertBefore.hasWords, true, '纵排支持真实逐字歌词');
  assert.ok(vertBefore.wordCount >= 5, `纵排当前句应拆出逐字 span：${vertBefore.wordCount}`);
  assert.ok(/^linear-gradient\(/.test(vertBefore.wordMask) && !/90deg|to right/i.test(vertBefore.wordMask), `纵排逐字扫光应自上而下 180deg（CSSOM 默认省去 180deg）：${vertBefore.wordMask}`);
  assert.ok(vertBefore.curFontSize >= 26, `纵排焦点句字号应够大：${vertBefore.curFontSize}`);
  assert.ok(vertBefore.curWidth > 24 && vertBefore.curWidth < 80, `纵排单句挺拔成列不乱折行：${vertBefore.curWidth}`);
  assert.ok(vertBefore.nextX < vertBefore.curX, `从右向左排布：${JSON.stringify(vertBefore)}`);
  assert.ok(/blur\(0px\)|none/.test(vertBefore.curFilter), `焦点句清晰无虚化：${vertBefore.curFilter}`);
  assert.ok(/blur\(/.test(vertBefore.nextFilter) && !/blur\(0px\)/.test(vertBefore.nextFilter), `邻句带景深柔虚化：${vertBefore.nextFilter}`);
  assert.ok(vertBefore.far2Op > 0.2, `远两列仍可见形成多列诗卷：${vertBefore.far2Op}`);
  assert.ok(vertBefore.trackTransition.includes('transform'), `纵排轨道带平滑位移动画：${vertBefore.trackTransition}`);
  assert.ok(/^"?Songti SC/i.test(vertBefore.subFont) && !/Hiragino Mincho/i.test(vertBefore.subFont), `纵排中文译文优先宋体：${vertBefore.subFont}`);
  if (SHOTS_DIR) await page.screenshot({ path: path.join(SHOTS_DIR, '03-vertical-bright-line0.png') });

  // 滚轮在纵排诗卷上轻翻浏览：立刻去模糊并滑动预览，点选后自动恢复跟唱
  await page.evaluate(() => {
    const vp = document.querySelector('.spm-poem-viewport');
    vp.dispatchEvent(new WheelEvent('wheel', { deltaY: 80, bubbles: true, cancelable: true }));
  });
  await page.waitForFunction(() => {
    const f = getComputedStyle(document.querySelector('.spm-poem-col[data-idx="2"]')).filter;
    return f === 'none' || f === 'blur(0px)';
  }, null, { timeout: 1500 });
  const browseCheck = await page.evaluate(() => ({
    browsing: document.querySelector('.spm-poem-stage')?.classList.contains('is-browsing'),
    nextBlur: getComputedStyle(document.querySelector('.spm-poem-col[data-idx="2"]')).filter,
  }));
  assert.equal(browseCheck.browsing, true, '纵排滚轮应进入浏览态');
  assert.ok(/blur\(0px\)|none/.test(browseCheck.nextBlur), `浏览态邻列去糊清晰：${browseCheck.nextBlur}`);

  // 点击第 3 列（data-idx="2"）并播放 ~1.6s 验证真实逐字自上而下扫光 + 背景和声 x-bg 逐字 + 呼吸漂移运行 + 音频微光脉冲 + 持久 DOM 节点零重建
  await page.click('.spm-poem-col[data-idx="2"]');
  await page.keyboard.press(' '); // 开始播放驱动 60fps 逐字扫光、呼吸漂移与音频脉冲
  await page.waitForTimeout(1650);
  const vertAfter = await page.evaluate(() => {
    const sr = document.querySelector('.hk-space-root');
    const track = document.querySelector('.spm-poem-track');
    const cur = document.querySelector('.spm-poem-col[data-d="0"]');
    const bgLine = cur?.querySelector('.spm-poem-bg-line');
    const ps = [...(cur?.querySelectorAll('.spm-poem-main .sp-lyric-w') || [])].map((w) => Number(w.style.getPropertyValue('--p') || 0));
    const bgPs = [...(bgLine?.querySelectorAll('.sp-lyric-w') || [])].map((w) => Number(w.style.getPropertyValue('--p') || 0));
    const imgCs = getComputedStyle(document.querySelector('.sp-bg-img.is-active'));
    return {
      persistentId: cur?.__hkPersistentId,
      curText: cur?.querySelector('.spm-poem-main')?.textContent?.trim(),
      curWidth: cur ? Math.round(cur.getBoundingClientRect().width) : 0,
      hasBg: Boolean(cur?.classList.contains('has-bg')),
      bgActive: Boolean(bgLine?.classList.contains('is-bg-active')),
      bgFontSize: bgLine ? parseFloat(getComputedStyle(bgLine).fontSize) : 0,
      bgPs,
      playingAttr: sr.hasAttribute('data-music-playing'),
      canvasPlayState: imgCs.animationPlayState,
      barGlowAnim: getComputedStyle(document.querySelector('.spm-immersed-bar-fill')).animationName,
      trackX: track.style.getPropertyValue('--poem-x'),
      subText: document.querySelector('.spm-poem-sub')?.textContent?.trim(),
      ps,
    };
  });
  assert.equal(vertAfter.persistentId, 2, `切句必须复用持久 DOM 节点以触发平滑动画，而非重建：${JSON.stringify(vertAfter)}`);
  assert.ok(vertAfter.curText?.includes('大空に伸びる'), `当前句应切至第 3 句：${vertAfter.curText}`);
  assert.ok(vertAfter.curWidth > 24 && vertAfter.curWidth < 118, `含和声列纵排宽度紧凑不乱折行：${vertAfter.curWidth}`);
  assert.equal(vertAfter.hasBg, true, '纵排应渲染 AMLL x-bg 背景和声列');
  assert.equal(vertAfter.bgActive, true, `播放中和声列应同步点亮：${JSON.stringify(vertAfter)}`);
  assert.ok(vertAfter.bgFontSize >= 13 && vertAfter.bgFontSize <= 20, `和声字号应轻小于主列：${vertAfter.bgFontSize}`);
  assert.ok(vertAfter.bgPs.some((p) => p > 0.5), `和声列应同步逐字扫光：${JSON.stringify(vertAfter.bgPs)}`);
  assert.equal(vertAfter.playingAttr, true, '播放中应挂 data-music-playing');
  assert.equal(vertAfter.canvasPlayState, 'running', '播放中画作呼吸漂移应启动');
  assert.equal(vertAfter.barGlowAnim, 'spm-ambient-glow', `播放中进度丝带纯 CSS 柔光呼吸（不劫持 audio）：${vertAfter.barGlowAnim}`);
  assert.notEqual(vertAfter.trackX, vertBefore.trackX, `轨道应沿横轴平滑滑行：${vertBefore.trackX} -> ${vertAfter.trackX}`);
  assert.ok(vertAfter.subText?.includes('航迹'), `中文译文同步切换：${vertAfter.subText}`);
  assert.ok(vertAfter.ps[0] > 0.8 && vertAfter.ps[vertAfter.ps.length - 1] < 0.8, `纵排应有真实逐字进度分化（前字已亮、后字未完）：${JSON.stringify(vertAfter.ps)}`);
  if (SHOTS_DIR) await page.screenshot({ path: path.join(SHOTS_DIR, '03b-vertical-bright-glided.png') });
  await page.keyboard.press(' '); // 暂停以便稳定检验展廊与双指/双击交互
  await page.waitForTimeout(160);
  assert.equal(await page.evaluate(() => document.querySelector('.hk-space-root')?.hasAttribute('data-music-playing')), false, '暂停后移除 data-music-playing');

  // 4. 再按 V 切到暗房展廊纯赏（Gallery Mat）：零裁切 + 暗房墙底 + 暖白铭牌
  await page.keyboard.press('v');
  await page.waitForTimeout(450);
  const galState = await page.evaluate(() => {
    const sr = document.querySelector('.hk-space-root');
    const img = document.querySelector('.sp-bg-img.is-active');
    const placard = document.querySelector('.spm-gallery-placard');
    return {
      layout: sr.getAttribute('data-stage-layout'),
      objectFit: getComputedStyle(img).objectFit,
      galAnimName: getComputedStyle(img).animationName,
      imgBox: img.getBoundingClientRect(),
      placardOp: Number(getComputedStyle(placard).opacity),
      placardColor: getComputedStyle(placard).color,
      galTitle: document.querySelector('.spm-gal-title')?.textContent?.trim(),
      galStyle: document.querySelector('.spm-gal-style')?.textContent?.trim(),
      galLyric: document.querySelector('.spm-gal-lyric-main')?.textContent?.trim(),
      galHasWords: document.querySelector('.spm-gal-lyric-main')?.classList.contains('has-words'),
      galWordPs: [...document.querySelectorAll('.spm-gal-lyric-main .sp-lyric-w')].map((w) => Number(w.style.getPropertyValue('--p') || 0)),
      galSubFont: getComputedStyle(document.querySelector('.spm-gal-lyric-sub')).fontFamily,
    };
  });
  assert.equal(galState.layout, 'gallery');
  assert.equal(galState.objectFit, 'contain');
  assert.equal(galState.galAnimName, 'none', '展廊纯赏装裱模式应保持静态不漂移');
  assert.ok(galState.imgBox.top >= 45 && galState.imgBox.bottom <= 900 - 110);
  assert.equal(galState.placardOp, 1);
  assert.ok(galState.placardColor.includes('255, 253, 248'), `展廊铭牌保持暖白：${galState.placardColor}`);
  assert.equal(galState.galTitle, SONGS[0].title);
  assert.equal(galState.galStyle, '印象阔笔油画');
  assert.ok(galState.galLyric?.includes('大空に伸びる'));
  assert.equal(galState.galHasWords, true, '展廊轻字幕也支持逐字扫光');
  assert.ok(galState.galWordPs[0] > 0.8 && galState.galWordPs[galState.galWordPs.length - 1] < 0.8, `切到展廊首帧即复现当前逐字进度：${JSON.stringify(galState.galWordPs)}`);
  assert.ok(/^"?Songti SC/i.test(galState.galSubFont) && !/Hiragino Mincho/i.test(galState.galSubFont));
  assert.equal(await page.evaluate(() => localStorage.getItem('hk.space.music.stageLayout')), 'gallery');
  if (SHOTS_DIR) await page.screenshot({ path: path.join(SHOTS_DIR, '04-gallery-immersed.png') });

  // 双击画面空白处退出静息，再双击回到静息
  await page.mouse.dblclick(720, 420);
  await page.waitForTimeout(480);
  assert.equal(await page.evaluate(() => document.querySelector('.hk-space-root')?.hasAttribute('data-music-immersed')), false);
  await page.mouse.dblclick(720, 420);
  await page.waitForTimeout(480);
  assert.equal(await page.evaluate(() => document.querySelector('.hk-space-root')?.hasAttribute('data-music-immersed')), true);

  // 切第 2 张胶片曲绘（102 film）：验证无衬线体切回
  await page.keyboard.press('.');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.getAttribute('data-art-font') === 'sans', null, { timeout: 4000 });
  await page.waitForTimeout(400);
  if (SHOTS_DIR) await page.screenshot({ path: path.join(SHOTS_DIR, '05-gallery-dark-immersed.png') });

  // 鼠标点底栏版式钮回侧栏，再移回画中央：底栏必须正常淡出（不因点击聚焦卡死）
  await page.mouse.move(720, 870);
  await page.waitForFunction(() => Number(getComputedStyle(document.querySelector('.sp-vinyl-pod')).opacity) > 0.98, null, { timeout: 2500 });
  await page.click('.sp-vinyl-pod .spm-act-layout');
  await page.mouse.move(720, 450);
  await page.waitForFunction(() => Number(getComputedStyle(document.querySelector('.sp-vinyl-pod')).opacity) < 0.02, null, { timeout: 2500 });
  assert.equal(await page.evaluate(() => document.querySelector('.hk-space-root')?.getAttribute('data-stage-layout')), 'side');
  if (SHOTS_DIR) await page.screenshot({ path: path.join(SHOTS_DIR, '06-side-dark-immersed.png') });

  // 5. 切到中文歌《晴天》（sunny-zh，古典油画）：主歌词也必须优先中文宋体，绝不混日文明朝
  await page.mouse.move(720, 870);
  await page.waitForFunction(() => Number(getComputedStyle(document.querySelector('.sp-vinyl-pod')).opacity) > 0.98, null, { timeout: 2500 });
  await page.click('.sp-vinyl-pod button[aria-label="下一首"]');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.getAttribute('data-lyric-lang') === 'zh', null, { timeout: 4000 });
  await page.waitForFunction(() => document.querySelector('.sp-lyrics-scroller .sp-lyric-jp')?.textContent?.includes('小黄花'), null, { timeout: 4000 });
  const zhSongState = await page.evaluate(() => {
    const sr = document.querySelector('.hk-space-root');
    const jp = document.querySelector('.sp-lyrics-scroller .sp-lyric-jp');
    return {
      artFont: sr.getAttribute('data-art-font'),
      lyricLang: sr.getAttribute('data-lyric-lang'),
      mainFont: getComputedStyle(jp).fontFamily,
    };
  });
  assert.equal(zhSongState.artFont, 'serif');
  assert.equal(zhSongState.lyricLang, 'zh');
  assert.ok(/^"?Songti SC/i.test(zhSongState.mainFont) && !/Hiragino Mincho/i.test(zhSongState.mainFont), `中文歌主词也必须优先宋体：${JSON.stringify(zhSongState)}`);

  // 6. 播放中无操作 3.5s 自动进入静息（暂停收回）
  await page.mouse.dblclick(720, 420);
  await page.waitForFunction(() => !document.querySelector('.hk-space-root')?.hasAttribute('data-music-immersed'), null, { timeout: 2000 });
  await page.mouse.move(720, 450);
  // 切下一首时已在播放；若未播放则点播放
  const playing = await page.evaluate(() => document.querySelector('.sp-vinyl-pod .sp-play-fab')?.getAttribute('aria-label') === '暂停');
  if (!playing) await page.click('.sp-vinyl-pod .sp-play-fab');
  await page.mouse.move(720, 450);
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.hasAttribute('data-music-immersed'), null, { timeout: 5500 });
  await page.keyboard.press(' ');
  await page.waitForFunction(() => !document.querySelector('.hk-space-root')?.hasAttribute('data-music-immersed'), null, { timeout: 2000 });

  // 6b. 回归用户截图同款 1305×844 视口 + 24 字超长句 + 短句「愛属性，」+ 双行译文，纵排首字上下零裁切
  await page.setViewportSize({ width: 1305, height: 844 });
  await page.mouse.move(650, 810);
  await page.waitForFunction(() => Number(getComputedStyle(document.querySelector('.sp-vinyl-pod')).opacity) > 0.98, null, { timeout: 2500 });
  await page.click('.sp-vinyl-pod button[aria-label="下一首"]');
  await page.waitForFunction(() => document.querySelector('.spm-poem-col[data-idx="2"]')?.textContent?.includes('愛属性'), null, { timeout: 4000 });
  await page.keyboard.press('v');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.getAttribute('data-stage-layout') === 'vertical', null, { timeout: 2500 });
  await page.click('.spm-poem-col[data-idx="2"]');
  await page.waitForTimeout(480);
  const clipCheck = await page.evaluate(() => {
    const vp = document.querySelector('.spm-poem-viewport');
    const track = document.querySelector('.spm-poem-track');
    const longCol = document.querySelector('.spm-poem-col[data-idx="0"]');
    const cur = document.querySelector('.spm-poem-col[data-d="0"]');
    const firstW = cur?.querySelector('.sp-lyric-w');
    const mainNode = cur?.querySelector('.spm-poem-main');
    let firstGlyphTop = null;
    if (firstW) {
      firstGlyphTop = firstW.getBoundingClientRect().top;
    } else if (mainNode?.firstChild) {
      const r = document.createRange();
      r.selectNodeContents(mainNode.firstChild);
      firstGlyphTop = r.getBoundingClientRect().top;
    }
    const vpBox = vp.getBoundingClientRect();
    const trackBox = track.getBoundingClientRect();
    const curBox = cur.getBoundingClientRect();
    const longBox = longCol.getBoundingClientRect();
    return {
      curText: cur?.textContent?.trim(),
      vpTop: Math.round(vpBox.top),
      vpBottom: Math.round(vpBox.bottom),
      trackTop: Math.round(trackBox.top),
      trackBottom: Math.round(trackBox.bottom),
      curTop: Math.round(curBox.top),
      curBottom: Math.round(curBox.bottom),
      firstGlyphTop: firstGlyphTop == null ? null : Math.round(firstGlyphTop),
      longWidth: Math.round(longBox.width),
      longBottom: Math.round(longBox.bottom),
      hasTopSwitch: document.querySelector('.spm-view-switch') !== null,
      toCleanHiddenInClean: document.querySelector('.spm-to-clean')?.offsetParent === null,
    };
  });
  assert.equal(clipCheck.hasTopSwitch, false, '听歌舞台顶部不再常驻 .spm-view-switch 标签栏');
  assert.equal(clipCheck.toCleanHiddenInClean, true, '清爽模式下曲库页头 .spm-to-clean 保持隐藏');
  assert.ok(clipCheck.curText?.includes('愛属性'), `当前句应切至愛属性：${JSON.stringify(clipCheck)}`);
  assert.ok(clipCheck.trackTop >= clipCheck.vpTop - 1 && clipCheck.trackBottom <= clipCheck.vpBottom + 1, `轨道高度必须严丝合缝留在 viewport 内：${JSON.stringify(clipCheck)}`);
  assert.ok(clipCheck.curTop >= clipCheck.vpTop + 18 && clipCheck.firstGlyphTop >= clipCheck.vpTop + 18, `当前句首字顶部必须有 >=18px 呼吸留白，严禁削头：${JSON.stringify(clipCheck)}`);
  assert.ok(clipCheck.curBottom <= clipCheck.vpBottom - 12 && clipCheck.longBottom <= clipCheck.vpBottom + 2, `纵排文字底部不得溢出 viewport：${JSON.stringify(clipCheck)}`);
  assert.ok(clipCheck.longWidth >= 50 && clipCheck.longWidth <= 140, `24 字超长句应在安全高度内自然向左折成双短列：${JSON.stringify(clipCheck)}`);
  if (SHOTS_DIR) await page.screenshot({ path: path.join(SHOTS_DIR, '07-vertical-1305x844-no-clip.png') });
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.waitForTimeout(200);

  // 鼠标点击切图后再以 V 换版，浏览器会将已聚焦的按钮变成 :focus-visible。
  await page.mouse.move(720, 870);
  await page.waitForTimeout(480);
  const arrow = page.locator('.sp-vinyl-pod .spm-song-art-next');
  await arrow.click({ timeout: 3500 });
  await page.mouse.move(705, 420);
  await page.waitForTimeout(800);
  if (!await page.locator('.hk-space-root[data-music-immersed]').count()) await page.keyboard.press('h');
  await page.keyboard.press('v');
  await page.waitForTimeout(750);
  assert.equal(await page.locator('.hk-space-root').getAttribute('data-stage-layout'), 'gallery');
  const bottomLayers = await page.evaluate(() => ['.sp-vinyl-pod', '.spm-gallery-placard'].map(sel =>
    Number(getComputedStyle(document.querySelector(sel)).opacity)));
  assert.deepEqual([...bottomLayers].sort(), [0, 1], '切图后键盘进展廊只能显示一套底部信息');

  // 7. 窄屏安全退回与离页清理
  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForTimeout(200);
  assert.deepEqual(await page.evaluate(() => ({
    immersed: document.querySelector('.hk-space-root')?.hasAttribute('data-music-immersed'),
    layoutBtnDisplay: getComputedStyle(document.querySelector('.sp-vinyl-pod .spm-act-layout')).display,
  })), { immersed: false, layoutBtnDisplay: 'none' });
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.waitForTimeout(150);

  await page.keyboard.press('1');
  await page.waitForFunction(() => document.querySelector('.hk-space-root')?.getAttribute('data-posture') === 'desk');
  assert.deepEqual(await page.evaluate(() => {
    const sr = document.querySelector('.hk-space-root');
    return {
      immersed: sr.hasAttribute('data-music-immersed'),
      layout: sr.hasAttribute('data-stage-layout'),
      font: sr.hasAttribute('data-art-font'),
      lang: sr.hasAttribute('data-lyric-lang'),
      playing: sr.hasAttribute('data-music-playing'),
      sideLock: sr.hasAttribute('data-art-side-lock'),
      topOp: Number(getComputedStyle(document.querySelector('.sp-topbar')).opacity),
    };
  }), { immersed: false, layout: false, font: false, lang: false, playing: false, sideLock: false, topOp: 1 });
  assert.deepEqual(errors, [], `零运行时报错：${errors.join('; ')}`);

  console.log('space_music_immersion_behavior OK');
  await context.close();
} finally {
  await browser.close();
  server.close();
}
