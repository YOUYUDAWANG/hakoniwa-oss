// 听歌曲绘重做端到端交互与性能回归（2026-11-27 用户痛点 + Astra 审查全量覆盖）：
// 1) 唱机舱正上方左对齐掀起（不再悬空割裂），彻底移除 22 张邮票小图，点画风零高度跳变、零拆图片节点；
// 2) 独立 ‹ / › 按钮：鼠标点右严格 +1、点左严格 -1（修复双击监听导致点右跳 2 张、点左不动）；
// 3) 跨歌连贯切图：切到有现成曲绘的歌无缝换图；切到无现成曲绘的歌保留上一首曲绘且仍可点 ‹ / › 顺畅切图；
// 4) 实时生图队列：正在画时主按钮永远可点追加新单、不强关面板、切走再回来队列绝不丢失、可单条取消；
// 5) 看大图直入清晰大图预览，曲绘画册搜索打字不失焦不吞字，深色/浅色/手机视口全验收。
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { execFileSync } from 'node:child_process';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { launchChromium } from './_playwright_helper.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = path.join(ROOT, 'hakoniwa', 'static');
const VARIATION_ONLY = process.env.HCI_ART_VARIATION_ONLY === '1';
const DRAFT_ONLY = process.env.HCI_ART_DRAFT_ONLY === '1';
const IDEA_ONLY = process.env.HCI_ART_IDEA_ONLY === '1';
const SYNC_ONLY = process.env.HCI_ART_SYNC_ONLY === '1';
const SHOTS_DIR = process.argv[2] ? path.resolve(process.argv[2]) : '';

const HTML = `<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>听歌曲绘 HCI 回归</title>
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
  '.webp': 'image/webp',
  '.woff2': 'font/woff2',
};

const artSvg = (id, c1, c2, title, w = 1536, h = 1024) => `<svg xmlns="http://www.w3.org/2000/svg" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}">
  <defs><linearGradient id="g${id}" x1="0" y1="0" x2="1" y2="1"><stop offset="0%" stop-color="${c1}"/><stop offset="100%" stop-color="${c2}"/></linearGradient></defs>
  <rect width="${w}" height="${h}" fill="url(#g${id})"/>
  <circle cx="${Math.round(w * 0.64)}" cy="${Math.round(h * 0.45)}" r="${Math.round(Math.min(w, h) * 0.22)}" fill="#fffdf8" fill-opacity="0.20"/>
  <text x="${Math.round(w * 0.64)}" y="${Math.round(h * 0.48)}" text-anchor="middle" font-size="48" font-weight="700" fill="#fffdf8">${title}</text>
</svg>`;

const ART_ITEMS_S1 = [
  { image_id: 101, work_id: 11, variant: 'character-auto', style_key: 'film', style_label: '胶片水彩', label: '原作角色 · 胶片水彩', width: 1536, height: 1024, starred: true, is_cover: true, colors: ['#182940', '#48749e'] },
  { image_id: 102, work_id: 11, variant: 'character-auto', style_key: 'cel90s', style_label: '90年代赛璐珞', label: '原作角色 · 90年代赛璐珞', width: 1536, height: 1024, starred: false, is_cover: false, colors: ['#2d3250', '#f6b17a'] },
  { image_id: 103, work_id: 11, variant: 'character-auto', style_key: 'papercut', style_label: '90年代赛璐珞', label: '原作角色 · 90年代赛璐珞', width: 1024, height: 1024, starred: true, is_cover: false, colors: ['#2b2a29', '#b08968'] },
  { image_id: 104, work_id: 11, variant: 'character-auto', style_key: 'cyanotype', style_label: '蓝晒金泥手稿', label: '原作角色 · 蓝晒金泥手稿', width: 1536, height: 1024, starred: false, is_cover: false, colors: ['#14284b', '#8ab6d6'] },
  { image_id: 105, work_id: 11, variant: 'character-auto', style_key: 'pencil', style_label: '彩铅水粉绘本', label: '原作角色 · 彩铅水粉绘本', width: 1536, height: 1024, starred: false, is_cover: false, colors: ['#3a4f50', '#a5c9ca'] },
  { image_id: 106, work_id: 11, variant: 'character-auto', style_key: 'bonnard', style_label: '色粉斑驳点彩', label: '原作角色 · 色粉斑驳点彩', width: 1536, height: 1024, starred: false, is_cover: false, colors: ['#3b2f4a', '#d49a89'] },
].map((it) => ({
  ...it,
  song_title: '星座になれたら',
  song_artist: '結束バンド',
  url: `/api/atelier/images/${it.image_id}/image`,
  thumb_url: `/api/atelier/images/${it.image_id}/image?thumb=1`,
  archived: false,
  created_at: `2026-11-27T0${it.image_id - 100}:00:00Z`,
}));


ART_ITEMS_S1[0].lyric_side = 'right';   // 服务端看成图判的歌词贴哪边
ART_ITEMS_S1[1].lyric_side = 'left';

const ART_ITEMS_S3 = [
  { image_id: 201, work_id: 21, variant: 'character-preset', style_key: 'film', style_label: '胶片水彩', label: '原作角色 · 胶片水彩', width: 1536, height: 1024, starred: false, is_cover: true, colors: ['#2b1e3d', '#8e629b'] },
  { image_id: 202, work_id: 21, variant: 'character-preset.movie', style_key: 'movie', style_label: '清透剧场美术', label: '原作角色 · 清透剧场美术', width: 1536, height: 1024, starred: true, is_cover: false, colors: ['#1d3c45', '#d2601a'] },
].map((it) => ({
  ...it,
  song_title: 'あのバンド',
  song_artist: '結束バンド',
  url: `/api/atelier/images/${it.image_id}/image`,
  thumb_url: `/api/atelier/images/${it.image_id}/image?thumb=1`,
  archived: false,
  created_at: `2026-11-27T0${it.image_id - 200}:00:00Z`,
}));

const ART_ITEMS_S4 = [
  { image_id: 301, work_id: 31, variant: 'character-auto', style_key: 'cel90s', style_label: '90年代赛璐珞', label: '原作角色 · 90年代赛璐珞', width: 1536, height: 1024, starred: false, is_cover: true, colors: ['#1f3a52', '#e08f62'],
    song_title: 'カラカラ', song_artist: '結束バンド', url: '/api/atelier/images/301/image', thumb_url: '/api/atelier/images/301/image?thumb=1', archived: false, created_at: '2026-11-27T08:00:00Z' },
];

const songs = [
  { id: 's1', title: '星座になれたら', artist: '結束バンド', album: '結束バンド', albumId: 'a1', artistId: 'ar1', duration: 258, starred: true, by: 'user', coverArt: 'c1' },
  { id: 's2', title: 'ギターと孤独と蒼い惑星', artist: '結束バンド', album: '結束バンド', albumId: 'a1', artistId: 'ar1', duration: 228, starred: false, by: 'user', coverArt: 'c1' },
  { id: 's3', title: 'あのバンド', artist: '結束バンド', album: '結束バンド', albumId: 'a1', artistId: 'ar1', duration: 213, starred: true, by: 'user', coverArt: 'c1' },
  { id: 's4', title: 'カラカラ', artist: '結束バンド', album: '結束バンド', albumId: 'a1', artistId: 'ar1', duration: 245, starred: false, by: 'user', coverArt: 'c1' },
];
const lyricsPayload = {
  synced: true,
  lines: [
    { t: 0, text: 'もうすぐ時計の針が重なる', sub: '时针与分针马上就要重合' },
    { t: 6, text: '君に会いたいな 星空の下で', sub: '好想在星空下见到你' },
    { t: 12, text: '星座になれたら いいのにね', sub: '要是能化作星座就好了呢' },
  ],
};

const python = fs.existsSync(path.join(ROOT, '.venv/bin/python')) ? path.join(ROOT, '.venv/bin/python') : 'python3';
const styleCount = Number(execFileSync(python, ['-c', 'from hakoniwa import music_art_catalog as c; print(len(c.STYLE_CATALOG))'], { cwd: ROOT, encoding: 'utf8' }).trim());
const castCatalog = JSON.parse(execFileSync(python, ['-c', `
import json
from hakoniwa import music_cast_catalog as catalog
catalog.CAST_CATALOG["fixture"] = catalog.Work(
    "テスト作品", "", (), (catalog.Role("試奏花", ("Shiso Hana",), "蓝色短发", "#678abc"),),
    label="测试乐队", group="测试作品", unit_ja="テストバンド",
)
print(json.dumps(catalog.cast_catalog()))`,
], { cwd: ROOT, encoding: 'utf8' }));
let currentPrefs = {
  ok: true, album_reuse: false, subject: 'character', cast: {}, count: 'auto', favorites: [], cast_catalog: castCatalog, style: 'auto',
  style_pool: ['film', 'pencil', 'cel90s', 'papercut', 'cyanotype', 'pastel'],
  favorite_styles: ['film', 'cel90s', 'papercut', 'pencil'],
  moment: false, auto_favorites: false, auto_all: false, everywhere: true, keep: false, style_fixed: 'film', auto_after: 10,
};
let qSeq = 0;
const submittedTokens = [];
const submittedBodies = [];
const variationArtPosts = [];
let accountLineups = [];
const lineupKey = (roles) => JSON.stringify(roles.map(({ team, name }) => JSON.stringify([team, name])).sort());
if (VARIATION_ONLY) {
  currentPrefs.keep = true;  // stale-song protection must not depend on this preference
  currentPrefs.draw_count = 3;
  if (VARIATION_ONLY) delete ART_ITEMS_S1[0].style_key;
  ART_ITEMS_S1[1].reprise = {subject:'cast',cast:{kessoku:['伊地知虹夏']},castCount:'all'};
  ART_ITEMS_S1[1].form_label = '轮换 → 时间叠影';
  ART_ITEMS_S1[2].reprise = { unavailable: true };
}
const serverQueues = { s1: [], s2: [], s3: [] };
const fullSizeImageHits = [];
const slowFull = new Set();   // 这些图的原图故意慢给（模拟 3–4MB 原图走慢网）
const ratings = [];
// 造型面板：初始数据取后端真实的目录和镜头搭配，改动只在内存里模拟
let looks = JSON.parse(execFileSync(python, ['-c', 'import json; from hakoniwa import music_art_presets as p; print(json.dumps(p.format_api_response(p._default_state()), ensure_ascii=False))'], { cwd: ROOT, encoding: 'utf8' }));
const lookPosts = [];

// The idea screenshots exercise a real playing media element, without a network track or user audio.
const IDEA_WAV = IDEA_ONLY ? (() => {
  const samples = 8000 * 48;
  const bytes = Buffer.alloc(44 + samples, 128);
  bytes.write('RIFF', 0); bytes.writeUInt32LE(36 + samples, 4);
  bytes.write('WAVEfmt ', 8); bytes.writeUInt32LE(16, 16);
  bytes.writeUInt16LE(1, 20); bytes.writeUInt16LE(1, 22);
  bytes.writeUInt32LE(8000, 24); bytes.writeUInt32LE(8000, 28);
  bytes.writeUInt16LE(1, 32); bytes.writeUInt16LE(8, 34);
  bytes.write('data', 36); bytes.writeUInt32LE(samples, 40);
  return bytes;
})() : null;
const server = http.createServer(async (req, res) => {
  const u = new URL(req.url, 'http://127.0.0.1');
  if (VARIATION_ONLY && req.method === 'POST' && u.pathname.startsWith('/api/music/song-art')) variationArtPosts.push(u.pathname);
  if (u.pathname === '/') { res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' }); return res.end(HTML); }
  if (IDEA_WAV && u.pathname.startsWith('/api/music/stream/')) {
    res.writeHead(200, { 'Content-Type': 'audio/wav', 'Content-Length': IDEA_WAV.length });
    return res.end(IDEA_WAV);
  }
  if (u.pathname === '/mock/wallpaper.svg' || u.pathname.startsWith('/api/music/cover/')) {
    res.writeHead(200, { 'Content-Type': 'image/svg+xml' });
    return res.end(artSvg(0, '#1e2433', '#3b3248', 'WALL'));
  }
  const artMatch = u.pathname.match(/^\/api\/atelier\/images\/(\d+)\/image$/);
  if (artMatch) {
    const id = Number(artMatch[1]);
    const isThumb = u.searchParams.get('thumb') === '1';
    if (!isThumb) fullSizeImageHits.push(u.pathname + u.search);
    if (!isThumb && slowFull.has(id)) await new Promise((r) => setTimeout(r, 1500));
    const all = [...ART_ITEMS_S1, ...ART_ITEMS_S3, ...ART_ITEMS_S4];
    const hit = all.find((x) => x.image_id === id) || ART_ITEMS_S1[0];
    const w = isThumb ? 640 : (hit.width || 1536);
    const h = isThumb ? Math.round(640 * ((hit.height || 1024) / (hit.width || 1536))) : (hit.height || 1024);
    // 本地看效果时可以换成一张真曲绘：HCI_ART_FILE=xx.jpg node tests/space_music_song_art_hci.mjs 截图目录
    if (process.env.HCI_ART_FILE) { res.writeHead(200, { 'Content-Type': 'image/jpeg' }); return res.end(fs.readFileSync(process.env.HCI_ART_FILE)); }
    res.writeHead(200, { 'Content-Type': 'image/svg+xml', 'Cache-Control': 'private, max-age=604800, immutable' });
    return res.end(artSvg(id, hit.colors[0], hit.colors[1], `ART ${id}`, w, h));
  }
  const imgsMatch = u.pathname.match(/^\/api\/music\/song-art\/([^/]+)\/images$/);
  if (imgsMatch) {
    const sid = decodeURIComponent(imgsMatch[1]);
    const list = sid === 's1' ? ART_ITEMS_S1 : sid === 's3' ? ART_ITEMS_S3 : sid === 's4' ? ART_ITEMS_S4 : [];
    const q = serverQueues[sid] || [];
    res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
    return res.end(JSON.stringify({
      ok: true, images: list, cover_image_id: list[0]?.image_id || 0, archived_count: 0,
      queue: q.map(item => item.client_token?.startsWith('opt-blind-idea-') ? { ...item, label: '命运盲盒', note: '' }
        : item.client_token?.startsWith('opt-blind-') ? { ...item, label: '画风盲盒' } : item),
      active_jobs: q.reduce((s, item) => s + (item.count || 1), 0),
    }));
  }
  if (u.pathname === '/api/music/song-art/presets') {
    if (req.method === 'POST') {
      let raw = '';
      for await (const c of req) raw += c;
      const body = JSON.parse(raw || '{}');
      lookPosts.push(body);
      const hit = looks.builtins.find((b) => b.id === body.preset_id);
      if (body.action === 'select' && hit) {
        looks = { ...looks, state: { ...looks.state, active_id: hit.id, draft: hit.params, draft_note: '' },
          effective_params: hit.params, effective_note: '', summary: hit.name };
      } else if (body.action === 'update_draft') {
        const note = 'note' in body ? body.note : looks.effective_note;
        looks = { ...looks, state: { ...looks.state, active_id: 'custom_draft', draft: body.params, draft_note: note },
          effective_params: body.params, effective_note: note, summary: '脚边低机位' };
      }
    }
    res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
    return res.end(JSON.stringify(looks));
  }
  if (u.pathname === '/api/music/song-art/batch' && req.method === 'POST') {
    let raw = '';
    for await (const c of req) raw += c;
    const body = JSON.parse(raw || '{}');
    submittedTokens.push(body.client_token);
    submittedBodies.push(body);
    const sid = String(body.song_id || 's1');
    const ST_ZH = { film: '胶片水彩', cel90s: '90年代赛璐珞', papercut: '90年代赛璐珞', pencil: '彩铅水粉绘本', auto: '智能配歌' };
    const stKey = (body.styles && body.styles[0]) || 'auto';
    const item = {
      id: `sb-${++qSeq}`,
      ...(IDEA_ONLY ? { client_token: body.client_token } : {}),
      kind: 'storyboarding',
      song_id: sid,
      variant: `character-${stKey}`,
      label: `原作角色 · ${ST_ZH[stKey] || stKey}`,
      count: Number(body.count) || 1,
      note: String(body.note || ''),
      state: qSeq === 1 ? 'running' : 'queued',
    };
    serverQueues[sid] = [...(serverQueues[sid] || []), item];
    res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
    return res.end(JSON.stringify({ ok: true, mode: 'wait', song_id: sid, total: item.count, started: item.count }));
  }
  const rateMatch = u.pathname.match(/^\/api\/music\/song-art\/images\/(\d+)\/rate$/);
  if (rateMatch && req.method === 'POST') {
    let raw = '';
    for await (const c of req) raw += c;
    ratings.push([Number(rateMatch[1]), JSON.parse(raw).rating]);
    res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
    return res.end(JSON.stringify({ ok: true }));
  }
  if (u.pathname === '/api/music/song-art/queue/cancel' && req.method === 'POST') {
    let raw = '';
    for await (const c of req) raw += c;
    const body = JSON.parse(raw || '{}');
    let hitSid = '';
    for (const sid of Object.keys(serverQueues)) {
      const before = serverQueues[sid].length;
      serverQueues[sid] = serverQueues[sid].filter((q) => q.id !== body.id);
      if (serverQueues[sid].length !== before) hitSid = sid;
    }
    res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
    return res.end(JSON.stringify({ ok: true, canceled: body.id, song_id: hitSid }));
  }

  if (u.pathname === '/api/music/song-art/gallery') {
    const q = (u.searchParams.get('q') || '').trim();
    const allItems = [...ART_ITEMS_S1.map((it) => ({
      ...it, song_id: 's1', title: '星座になれたら', artist: '結束バンド', album: '結束バンド', album_id: 'a1', album_key: 'a1',
      style_key: 'cel90s', style_label: it.label.split(' · ').pop(), song_image_count: 5, width: 1536, height: 1024,
    })), ...ART_ITEMS_S3.map((it) => ({
      ...it, song_id: 's3', title: 'あのバンド', artist: '結束バンド', album: '結束バンド', album_id: 'a1', album_key: 'a1',
      style_key: 'film', style_label: it.label.split(' · ').pop(), song_image_count: 2, width: 1536, height: 1024,
    }))];
    const filtered = q ? allItems.filter((it) => it.title.includes(q) || it.label.includes(q)) : allItems;
    res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
    return res.end(JSON.stringify({
      ok: true, items: filtered, total: filtered.length, next_offset: null,
      facets: {
        counts: { all: allItems.length, starred: 3, archived: 0 },
        albums: [{ album_id: 'a1', album_key: 'a1', album: '結束バンド', artist: '結束バンド', count: 7, cover_thumb: ART_ITEMS_S1[0].thumb_url, style_key: 'cel90s', style_label: '90年代赛璐珞' }],
        artists: [{ artist: '結束バンド', count: 7 }],
        styles: [{ style_key: 'cel90s', style_label: '90年代赛璐珞', count: 2 }],
      },
    }));
  }
  if (u.pathname === '/api/music/song-art' && req.method === 'POST') {
    let raw = '';
    for await (const c of req) raw += c;
    const body = JSON.parse(raw || '{}');
    const sid = String(body.song_id || 's1');
    const hit = sid === 's3' ? ART_ITEMS_S3[0] : sid === 's4' ? ART_ITEMS_S4[0] : ART_ITEMS_S1[0];
    res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
    return res.end(JSON.stringify({
      ok: true, mode: 'art', variant: hit.variant, atelier_work_id: hit.work_id, image_id: hit.image_id,
      starred: hit.starred, url: hit.url, generated: false,
    }));
  }
  if (u.pathname.match(/^\/api\/music\/song-art\/[^/]+\/deck$/)) {
    res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
    return res.end(JSON.stringify({
      ok: true,
      active: { scope: 'auto', character_name: '喜多郁代', image_ids: [101], images: [], source_url: '' },
      candidates: [
        { image_id: 101, url: '/api/atelier/images/101/image', thumb_url: '/api/atelier/images/101/image?thumb=1', label: '喜多郁代 官方立绘' },
        { image_id: 102, url: '/api/atelier/images/102/image', thumb_url: '/api/atelier/images/102/image?thumb=1', label: '喜多郁代 私服立绘' },
      ],
      can_lock_artist: true,
    }));
  }
  if (u.pathname === '/api/music/song-art/lineups') {
    if (req.method === 'POST') {
      let raw = '';
      for await (const c of req) raw += c;
      const { operation, roles } = JSON.parse(raw);
      const key = lineupKey(roles);
      accountLineups = accountLineups.filter(item => lineupKey(item) !== key);
      if (operation === 'add') accountLineups.unshift(roles);
    }
    res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
    return res.end(JSON.stringify({ ok: true, lineups: accountLineups }));
  }
  if (u.pathname === '/api/music/song-art/settings') {
    if (req.method === 'POST') {
      let raw = '';
      for await (const c of req) raw += c;
      const body = JSON.parse(raw || '{}');
      currentPrefs = { ...currentPrefs, ...body };
    }
    res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
    return res.end(JSON.stringify(currentPrefs));
  }
  if (u.pathname === '/api/space/stream') {
    res.writeHead(200, { 'Content-Type': 'text/event-stream; charset=utf-8', 'Cache-Control': 'no-cache' });
    return res.end(': synthetic idle stream\n\n');
  }
  if (u.pathname === '/api/music') {
    res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
    return res.end(JSON.stringify({ configured: true, now: songs[0], queue: songs, home: { recent: [], newest: [], frequent: [], playlists: [] }, recent: songs, liked: songs, albums: [], playlists: [], artists: [], brought: [], status: { ok: true } }));
  }
  if (u.pathname.startsWith('/api/music/lyrics/')) { res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' }); return res.end(JSON.stringify(lyricsPayload)); }
  if (u.pathname.startsWith('/api/music/mv/')) {
    const sid = decodeURIComponent(u.pathname.slice('/api/music/mv/'.length));
    const hasMv = sid === 's2' || sid === 's4';
    res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
    return res.end(JSON.stringify(hasMv ? { available: true, video: { id: 'dQw4w9WgXcQ', title: 'Mock MV' }, candidates: [] } : { available: false }));
  }
  if (u.pathname === '/api/space/wallpaper') { res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' }); return res.end(JSON.stringify({ url: '/mock/wallpaper.svg', revision: 'w1' })); }
  if (u.pathname === '/api/space/snapshot') { res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' }); return res.end(JSON.stringify({ desk: { empty: true }, unread: 0, music: { now: songs[0] } })); }
  if (u.pathname.startsWith('/static/')) {
    const file = path.resolve(STATIC, u.pathname.slice('/static/'.length));
    if (!file.startsWith(STATIC + path.sep) || !fs.existsSync(file)) { res.writeHead(404); return res.end('404'); }
    res.writeHead(200, { 'Content-Type': TYPES[path.extname(file)] || 'application/octet-stream' });
    return fs.createReadStream(file).pipe(res);
  }
  res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
  res.end(JSON.stringify({ ok: true }));
});

await new Promise((r) => server.listen(0, '127.0.0.1', r));
const base = `http://127.0.0.1:${server.address().port}`;
if (SHOTS_DIR) fs.mkdirSync(SHOTS_DIR, { recursive: true });

const browser = await launchChromium();
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const pageErrors = [];
  page.on('pageerror', (e) => pageErrors.push(e.message));
  const shot = async (name) => {
    if (!SHOTS_DIR) return;
    await page.screenshot({ path: path.join(SHOTS_DIR, `${name}.png`) });
  };
  await page.goto(`${base}/#/space/music`, { waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => document.documentElement.dataset.spaceReady === '1').catch(error => {
    assert.deepEqual(pageErrors, [], '页面初始化失败，不应有脚本报错');
    throw error;
  });
  await page.waitForSelector('.spm-root', { timeout: 8000 });
  await page.evaluate(async (list) => {
    const mod = await import('/static/views/os-music.js');
    await mod.musicPlayer.play(list, 0);
    for (let i = 0; i < 40 && !mod.musicPlayer.snapshot().song; i += 1) await new Promise((r) => setTimeout(r, 40));
    mod.musicPlayer.pause?.();
  }, songs);
  await page.waitForTimeout(300);

  const liveMeta = () => page.evaluate(async () => {
    const modUrl = performance.getEntriesByType('resource').map((e) => e.name).find((n) => /music-song-art\.js/.test(n)) || '/static/space/music-song-art.js';
    const mod = await import(modUrl);
    return { state: mod.songArtState(), meta: mod.songArtMeta() };
  });

  const openBig = async () => {
    await page.click('.sp-vinyl-pod .spm-song-art-pos');
    await page.click('.spm-art-popover[data-mode="see"] .spm-see-row button:text-is("大图")');
  };

  // 1) 未开启时透出已有张数；点击开启只下载 1 次原图（回归 Astra #2 重复下载 3MB 原图）
  const idleLabel = (await page.textContent('.sp-vinyl-pod .spm-song-art')).trim();
  assert.equal(idleLabel, '曲绘 · 6', `未开启时直接显示已有张数：${idleLabel}`);
  fullSizeImageHits.length = 0;
  await page.click('.sp-vinyl-pod .spm-song-art');
  await page.waitForTimeout(220);
  assert.equal((await liveMeta()).meta.imageId, 101, '开启曲绘直接铺上主封面 101');
  assert.deepEqual(fullSizeImageHits, ['/api/atelier/images/101/image'], `首次开启曲绘严禁下载两份原图：${JSON.stringify(fullSizeImageHits)}`);

  if (DRAFT_ONLY) {
    await page.click('.sp-vinyl-pod .spm-song-art-more');
    const panel = page.getByRole('dialog', {name:'画曲绘'});
    const field = panel.locator('.spm-art-note');
    const button = panel.getByRole('button', {name:'画 1 张', exact:true});

    const measurements = await page.evaluate(async () => {
      const { applySongArtPrefs } = await import('/static/space/music-song-art.js');
      const targeted = document.querySelector('.spm-art-popover[data-mode="draw"] [data-choice="style"]');
      const observer = new MutationObserver(() => {});
      observer.observe(targeted, {attributes:true,attributeFilter:['aria-expanded']});
      for (let i=0; i<8; i++) applySongArtPrefs({style:i%2?'auto':'rotate'});
      const synchronous = observer.takeRecords().length;
      observer.disconnect();
      let after = 0;
      const frames = new MutationObserver(rows => { after += rows.length; });
      frames.observe(targeted,{attributes:true,attributeFilter:['aria-expanded']});
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      frames.disconnect();
      return {synchronous,after};
    });
    console.log('drawer synchronous/frame updates for 8 notifications:', JSON.stringify(measurements));

    for (const edits of ['input','composition']) {
      await field.fill('原本要画的内容');
      const held = Promise.withResolvers();
      let posted;
      const waitStarted = Promise.withResolvers();
      const batchHandler = async route => {
        posted = route.request().postDataJSON();
        waitStarted.resolve();
        await held.promise;
        await route.continue();
      };
      await page.route('**/api/music/song-art/batch', batchHandler);
      try {
        await button.click();
        await waitStarted.promise;
        assert.equal(posted.note, '原本要画的内容');
        if (edits === 'composition') {
          await field.dispatchEvent('compositionstart', {data:''});
          await field.evaluate(node => { node.value = '正在组字的新稿'; });
        } else {
          await field.fill('我接下来要画的场景');
        }
        const response = page.waitForResponse(r => new URL(r.url()).pathname === '/api/music/song-art/batch');
        held.resolve();
        await response;
        await button.waitFor();
        const expected = edits === 'composition' ? '正在组字的新稿' : '我接下来要画的场景';
        assert.equal(await field.inputValue(), expected, '旧的生成完成不得清空新稿或组字');
        if (edits === 'composition') await field.dispatchEvent('compositionend', {data:expected});
      } finally {
        held.resolve();
        await page.unroute('**/api/music/song-art/batch', batchHandler);
      }
    }
    assert.equal(measurements.synchronous, 0, '订阅刷新不在同一任务同步重画');
    assert.equal(measurements.after, 1, '同帧一组通知合并到一次刷新');
    console.log('SONG ART DRAFT AND FRAME HCI PASSED');
  } else if (IDEA_ONLY) {
    assert.equal(await page.locator('.spm-stage-idea-entry').count(), 0);
    await page.click('.sp-vinyl-pod [title="更多操作"]');
    assert.equal(await page.getByRole('button', { name:'曲绘灵感', exact:true }).count(), 0);
    await page.keyboard.press('Escape');
    for (const width of [320, 375, 414, 430, 390]) {
      await page.setViewportSize({ width, height: 844 });
      const pos = page.locator('.sp-vinyl-pod .spm-song-art-pos');
      assert.ok(await page.locator('.sp-vinyl-pod .spm-song-art-more').evaluate(b => {
        const r = b.getBoundingClientRect();
        return r.width >= 44 && r.height >= 44 && b.contains(document.elementFromPoint(r.right - 2, r.y + r.height / 2));
      }), `${width}px 的画图按钮完整可点`);
      for (const [direction, expected] of [['next','2/6'], ['prev','1/6']]) {
        const arrow = page.locator('.sp-vinyl-pod .spm-song-art-' + direction);
        await arrow.click({timeout:2500});
        await page.waitForFunction(v => document.querySelector('.sp-vinyl-pod .spm-song-art-pos').textContent.trim() === v, expected, {timeout:2000});
        assert.equal(await page.locator('.spm-art-popover').count(), 0);
        assert.equal(await arrow.evaluate(b => {
          const r = b.getBoundingClientRect();
          return r.width >= 44 && r.height >= 44 && [2,r.width / 2,r.width - 2].every(dx => b.contains(document.elementFromPoint(r.left + dx,r.top + r.height / 2)));
        }), true, '箭头左中右都不能被画图按钮遮挡');
      }
      assert.equal((await pos.innerText()).trim(), '1/6');
    }
    await page.evaluate(() => {
      const names = [
        ['後藤ひとり', '高松燈'], ['喜多郁代', '高松燈'],
        ['山田リョウ', '高松燈'], ['伊地知虹夏', '高松燈'],
      ];
      localStorage.setItem('hk.space.music.cast-lineups.v1', JSON.stringify(names.map(([name, other]) =>
        [{ team:'kessoku', name }, { team:'mygo', name:other }])));
    });
    await page.click('.sp-vinyl-pod .spm-song-art-more');
    await page.locator('[data-choice="cast"]').click();
    const shelf = page.getByRole('group', { name:'收藏阵容', exact:true });
    assert.equal(await shelf.locator('#spm-lineup-shelf button').count(), 3);
    await shelf.getByRole('button', { name:'查看全部 4 组' }).click();
    assert.equal(await shelf.locator('#spm-lineup-shelf button').count(), 4);
    await shelf.getByRole('button', { name:'收起阵容' }).click();
    assert.equal(await shelf.locator('#spm-lineup-shelf button').count(), 3);
    console.log('SONG ART IDEAS HCI PASSED');
  } else if (SYNC_ONLY) {
    const stagePair = () => page.evaluate(() => ({
      src: document.querySelector('.sp-bg-img.is-active')?.getAttribute('src'),
      side: document.querySelector('.hk-space-root')?.dataset.artSide,
    }));
    await page.waitForFunction(() => document.querySelector('.sp-bg-img.is-active')?.getAttribute('src') === '/api/atelier/images/101/image');
    assert.deepEqual(await stagePair(), { src: '/api/atelier/images/101/image', side: 'right' });
    const arrival = Promise.withResolvers();
    await page.route('**/api/atelier/images/102/image', async route => {
      await arrival.promise;
      return route.continue();
    });
    try {
      await page.click('.sp-vinyl-pod .spm-song-art-next');
      await page.waitForFunction(async () => {
        const { songArtMeta } = await import('/static/space/music-song-art.js');
        return songArtMeta().imageId === 102;
      });
      assert.deepEqual(await stagePair(), { src: '/api/atelier/images/101/image', side: 'right' }, '原图还没到，旧图和它的歌词位置都不跳');
      await page.click('.sp-vinyl-pod .spm-song-art-prev');
      assert.deepEqual(await stagePair(), { src: '/api/atelier/images/101/image', side: 'right' });
      await page.click('.sp-vinyl-pod .spm-song-art-next');
    } finally { arrival.resolve(); }
    await page.waitForFunction(() => document.querySelector('.sp-bg-img.is-active')?.getAttribute('src') === '/api/atelier/images/102/image');
    assert.deepEqual(await stagePair(), { src: '/api/atelier/images/102/image', side: 'left' }, '新图与歌词位置在同一帧切换');
    console.log('SONG ART WALLPAPER AND LYRICS SYNC HCI PASSED');
  } else if (VARIATION_ONLY) {
    const see = page.getByRole('dialog', { name: '本曲曲绘' });
    const draft = page.getByRole('dialog', { name: '沿用画风' });
    const advance = () => page.evaluate(async () => {
      const { musicPlayer } = await import('/static/views/os-music.js');
      await musicPlayer.next();
      musicPlayer.pause?.();
    });
    const openSee = () => page.click('.sp-vinyl-pod .spm-song-art-pos');
    const reuse = () => see.getByRole('button', { name: '沿用画风' });
    await openSee();
    await see.locator('.spm-art-thumb-main').nth(0).waitFor();
    assert.equal(await reuse().count(), 0, '只知道标题/画风文字，没有实存 style_key 时不展示入口');
    await see.locator('.spm-art-thumb-main').nth(2).click();
    await reuse().waitFor();
    await see.locator('[data-more]').click();
    assert.equal(await see.getByRole('button', { name: '换个角度画 1 张' }).count(), 0,
      '旧作没有可复用的角色时仍能沿用画风，但不能随机换人');
    await see.locator('[data-more]').click();
    await see.locator('.spm-art-thumb-main').nth(1).click();
    await reuse().waitFor();
    assert.equal((await liveMeta()).meta.imageId, 102);
    const settingsBefore = JSON.stringify(currentPrefs);
    const lookBefore = JSON.stringify(looks);
    await see.locator('[data-more]').click();
    await see.getByText(/轮换 → 时间叠影/).waitFor();
    const angle = page.waitForRequest(r => r.url().endsWith('/api/music/song-art/batch'));
    await see.getByRole('button', {name:'换个角度画 1 张'}).click();
    const redraw = (await angle).postDataJSON();
    assert.equal(redraw.count,1);
    assert.equal(redraw.intent.art_form,'interpret');
    assert.deepEqual(redraw.intent.cast, {kessoku:['伊地知虹夏']});
    assert.deepEqual(redraw.styles,['cel90s']);
    assert.equal(JSON.stringify(currentPrefs), settingsBefore);
    await page.waitForTimeout(350);
    submittedBodies.length = 0;
    await see.locator('[data-more]').click();
    const editLook = () => draft.locator('[data-choice="lens"]').click();
    const lowShot = draft.getByRole('radio', { name: '脚边低机位', exact: true });
    const lookNote = draft.getByRole('textbox', { name: '造型补充' });
    variationArtPosts.length = 0;

    await reuse().click();
    await draft.getByText(/沿用画风：90年代赛璐珞/).waitFor();
    assert.equal((await liveMeta()).meta.imageId, 102, '开草稿不换图');
    const note = draft.getByRole('textbox', { name: '画面想法' });
    await note.fill('不该提交的草稿');
    await note.press('Enter');
    await editLook();
    await draft.getByRole('button', {name:'镜头',exact:true}).click();
    await lowShot.click();
    await draft.getByRole('button', {name:'其他',exact:true}).click();
    await lookNote.fill('这条造型补充也要取消');
    await lookNote.press('Enter');
    await draft.locator('.spm-section-foot button').click();
    await draft.getByRole('button', { name: '取消草稿' }).click();
    await draft.waitFor({ state: 'detached' });
    assert.deepEqual(variationArtPosts, [], '开草稿、输入、回车、取消都不会 POST');
    assert.deepEqual(lookPosts, [], '取消本次造型不写共享预设');
    assert.equal(JSON.stringify(looks), lookBefore);

    await openSee();
    await reuse().click();
    await note.fill('换成雨夜窗光');
    const choice = draft.getByRole('group', { name: '这次画什么' });
    assert.equal(await choice.getByRole('button', { name: '当前选角' }).getAttribute('aria-pressed'), 'true');
    await choice.getByRole('button', { name: '只画风景' }).click();
    assert.equal(await choice.getByRole('button', { name: '只画风景' }).getAttribute('aria-pressed'), 'true');
    await editLook();
    await draft.getByRole('button', {name:'镜头',exact:true}).click();
    assert.equal(await lowShot.getAttribute('aria-checked'), 'false', '重开不继承取消的镜头');
    await lowShot.click();
    await draft.getByRole('button', {name:'其他',exact:true}).click();
    await lookNote.fill('只用在这次的合成造型');
    await lookNote.press('Enter');
    await draft.locator('.spm-section-foot button').click();
    const inFlight = Promise.withResolvers(), resumeBatch = Promise.withResolvers();
    const holdVariation = async (route) => {
      inFlight.resolve();
      await resumeBatch.promise;
      await route.continue();
    };
    await page.route('**/api/music/song-art/batch', holdVariation);
    try {
      const response = page.waitForResponse((r) => new URL(r.url()).pathname === '/api/music/song-art/batch');
      await draft.getByRole('button', { name: '按此画风画 1 张' }).click();
      await inFlight.promise;
      await draft.locator('[data-choice="lens"]').click();
      await lookNote.fill('提交后才写的下一张造型');
      await lookNote.press('Enter');
      await draft.locator('.spm-section-foot button').click();
      resumeBatch.resolve();
      await response;
      await draft.getByRole('button', { name: '按此画风画 1 张' }).waitFor();
      await draft.locator('[data-choice="lens"]').click();
      assert.equal(await lookNote.inputValue(), '提交后才写的下一张造型', '旧回执不清掉后写的造型');
      await draft.locator('.spm-section-foot button').click();
    } finally {
      resumeBatch.resolve();
      await page.unroute('**/api/music/song-art/batch', holdVariation);
    }
    await draft.getByRole('button', { name: '取消草稿' }).click();
    await draft.waitFor({ state: 'detached' });
    assert.deepEqual(variationArtPosts, ['/api/music/song-art/batch']);
    assert.equal(submittedBodies.length, 1);
    assert.deepEqual(submittedBodies[0].styles, ['cel90s']);
    assert.deepEqual(submittedBodies[0].subjects, ['scenery'], '变奏主体只覆盖本次，不推断来源角色');
    assert.equal(submittedBodies[0].count, 1, '不继承默认多张');
    assert.equal(submittedBodies[0].song_id, 's1');
    assert.equal(submittedBodies[0].note, '换成雨夜窗光');
    assert.equal(submittedBodies[0].look_snapshot.params.focus, 'feet_shoes');
    assert.equal(submittedBodies[0].look_snapshot.note, '只用在这次的合成造型');
    assert.deepEqual(lookPosts, [], '选择和提交变奏都不写共享造型');
    assert.equal(JSON.stringify(looks), lookBefore);
    assert.equal(Object.hasOwn(submittedBodies[0], 'auto'), false);
    assert.equal(JSON.stringify(currentPrefs), settingsBefore, '不写用户偏好');

    await openSee();
    await reuse().click();
    await advance();
    // 刻意保持抽屉打开后点击旧草稿按钮：旧歌不能发送。
    await draft.getByRole('button', { name: '按此画风画 1 张' }).click();
    await page.getByText('歌曲已切换，请重新打开本曲曲绘').waitFor();
    assert.deepEqual(variationArtPosts, ['/api/music/song-art/batch'], '旧曲草稿在保留壁纸模式也不能 POST');
    await draft.getByRole('button', { name: '取消草稿' }).click();
    await draft.waitFor({ state: 'detached' });
    await openSee();
    await see.locator('.spm-art-thumb-main').nth(1).waitFor();
    assert.equal(await reuse().count(), 0, '跨歌保留的壁纸不提供沿用入口');
    console.log('SONG ART VARIATION HCI PASSED');
  } else {

  // 2) 独立 ‹ / › 按钮鼠标点击严格逐张切换（含同为 character-auto 的 6 张曲绘按 image_id 精准轮换）
  assert.equal((await page.textContent('.sp-vinyl-pod .spm-song-art-pos')).trim(), '1/6');
  await page.click('.sp-vinyl-pod .spm-song-art-next');
  await page.waitForTimeout(120);
  assert.equal((await page.textContent('.sp-vinyl-pod .spm-song-art-pos')).trim(), '2/6', '鼠标点 › 严格前进 1 张到 2/6');
  assert.equal((await liveMeta()).meta.imageId, 102);
  await page.click('.sp-vinyl-pod .spm-song-art-prev');
  await page.waitForTimeout(120);
  assert.equal((await page.textContent('.sp-vinyl-pod .spm-song-art-pos')).trim(), '1/6', '鼠标点 ‹ 严格后退 1 张回 1/6');
  assert.equal((await liveMeta()).meta.imageId, 101);

  // 3) 面板按用途拆开（2026-11-28 用户「拆开，红心去掉」）：点页码只看图，点「画」只画新的
  await page.click('.sp-vinyl-pod .spm-song-art-pos');
  await page.waitForSelector('.spm-art-popover[data-mode="see"] .spm-art-drawn-grid.is-strip');
  await page.waitForTimeout(200);
  await page.waitForTimeout(500);
  const square = await page.locator('.spm-art-thumb-card').nth(2).boundingBox();
  assert.ok(Math.abs(square.width - square.height) < 2, '方形缩略图不被横裁');
  assert.equal(await page.locator('.spm-art-thumb-main').first().getAttribute('aria-pressed'), 'true');
  await shot('01-see-strip-1440');
  const seeBox = await page.locator('.spm-art-popover').boundingBox();
  const podBox = await page.locator('.sp-vinyl-pod').boundingBox();
  assert.ok(Math.abs(seeBox.x + seeBox.width / 2 - 720) <= 6 && seeBox.y + seeBox.height <= podBox.y + 2, `看图条居中浮在控件上方：${JSON.stringify(seeBox)}`);
  assert.equal(await page.locator('.spm-art-popover .spm-pop-compose:visible, .spm-art-popover .spm-pop-choices:visible').count(), 0, '看图里没有画图的东西');
  assert.equal(await page.locator('.spm-art-popover .spm-art-thumb-mini').count(), 0, '缩略图上不再压红心和图钉');
  assert.equal(await page.locator('.sp-vinyl-pod .spm-song-art-star, .spm-art-rate').count(), 0, '曲绘红心和常驻打分都去掉了');
  assert.deepEqual(await page.locator('.spm-see-rate button').allTextContents(), ['很差', '不好', '普通', '好', '很好']);
  await page.locator('.spm-art-thumb-main').nth(1).click();
  await page.waitForTimeout(250);
  assert.equal((await liveMeta()).meta.imageId, 102, '点缩略图铺上舞台');
  await page.click('.spm-see-rate button[data-rating="5"]');
  await page.waitForTimeout(150);
  assert.equal(await page.getAttribute('.spm-see-rate button[data-rating="5"]', 'aria-pressed'), 'true');
  await page.locator('.spm-art-thumb-main').nth(0).click();
  await page.waitForTimeout(250);
  assert.equal(await page.locator('.spm-see-rate button[aria-pressed="true"]').count(), 0, '换一张后是那张自己的分');
  assert.deepEqual(ratings.map((r) => r), [[102, 5]]);
  assert.equal(await page.locator('.spm-art-popover [data-rules]').count(), 0, '默认规则收在「更多」里');
  await page.click('.spm-art-popover [data-more]');
  await page.click('.spm-art-popover [data-rules]');
  await page.waitForSelector('.spm-art-popover .spm-pop-body .spm-art-row');
  await page.click('.spm-art-popover .spm-pop-link.is-back');
  await page.keyboard.press('Escape');
  await page.waitForTimeout(150);

  await page.click('.sp-vinyl-pod .spm-song-art-more');
  await page.waitForSelector('.spm-art-popover[data-mode="draw"]');
  await page.waitForTimeout(220);
  await shot('02-draw-compact-1440');
  const popBox0 = await page.locator('.spm-art-popover').boundingBox();
  assert.ok(popBox0.x + popBox0.width > 1440 - 80 && popBox0.y + popBox0.height <= podBox.y + 2, `画图面板开在右下角「画」这一侧：${JSON.stringify(popBox0)}`);
  assert.equal(await page.locator('.spm-art-popover .spm-art-drawn-grid:visible, .spm-see-acts:visible').count(), 0, '画图里没有看图的东西');
  assert.equal(await page.locator('.spm-art-popover .spm-art-chips:visible').count(), 0, '平时选项全收着');
  assert.deepEqual(await page.locator('.spm-pop-choices button span:first-child').allTextContents(), ['模式','角色','画风','造型']);
  const applySection = () => page.locator('.spm-section-foot button').click();
  const still = () => page.evaluate(() => ['.spm-art-popover', '.sp-vinyl-pod', '.spm-pop-foot-dock .spm-art-go-btn', '.spm-pop-choices button']
    .map((s) => { const r = document.querySelector(s).getBoundingClientRect(); return [Math.round(r.x), Math.round(r.y), Math.round(r.height)].join(','); }));
  await page.waitForTimeout(500);
  const still0 = await still();
  const formChoice = page.locator('.spm-pop-choices [data-choice="form"]');
  await formChoice.click();
  await page.locator('[data-form="rotate"]').click();
  for (const key of ['cinema','time','detail','shadow']) await page.locator('[data-form="' + key + '"]').click();
  assert.ok(await page.locator('.spm-section-foot button').isDisabled());
  assert.ok(await page.getByRole('button', {name:'设为常用', exact:true}).isDisabled());
  await page.locator('[data-form="time"]').click();
  await page.locator('[data-star="time"]').click();
  await applySection();
  assert.match(await formChoice.innerText(), /轮换 · 1 种.*本次/);
  assert.ok(!currentPrefs.form_rotation);
  await formChoice.click();
  await page.locator('[data-form="fixed"]').click();
  for (const mode of ['poster','gesture','snapshot','mv','lyric']) {
    const button = page.locator('[data-form="' + mode + '"]');
    await button.click();
    assert.equal(await button.getAttribute('aria-pressed'), 'true');
  }
  await shot('02-graphic-forms');
  await page.locator('[data-form="place"]').click();
  await applySection();
  assert.match(await formChoice.innerText(), /场景叙事.*本次/);
  assert.ok(!currentPrefs.art_form, '本次模式不修改自动画');
  await formChoice.click();
  await page.locator('[data-form="interpret"]').click();
  await page.getByRole('button', {name:'设为常用', exact:true}).click();
  await page.getByRole('button', {name:'已设为常用'}).waitFor();
  assert.equal(currentPrefs.art_form, 'interpret');
  await applySection();
  await formChoice.click();
  await page.locator('[data-form="fixed"]').click();
  await page.locator('[data-form="classic"]').click();
  await page.getByRole('button', {name:'设为常用', exact:true}).click();
  await page.getByRole('button', {name:'已设为常用'}).waitFor();
  await applySection();
  await page.click('.spm-pop-choices [data-choice="style"]');

  await page.waitForSelector('.spm-art-popover .spm-style-tray:not([hidden])');
  assert.equal(await page.locator('.spm-art-popover .spm-style-tray .spm-art-chips button').count(), styleCount, `展开后完整呈现全部 ${styleCount} 款文字画风`);
  const styleSample = page.locator('.spm-art-popover .spm-style-sample');
  const beforePreview = (await liveMeta()).meta.imageId;
  const previewPosts = submittedBodies.length;
  await page.locator('.spm-style-tray [data-sample="film"]').hover();
  await styleSample.waitFor({ state: 'visible', timeout: 2500 });
  assert.match(await styleSample.getAttribute('src'), /101\/image\?thumb=1$/);
  assert.equal((await liveMeta()).meta.imageId, beforePreview, '画风预览不换舞台');
  assert.equal(submittedBodies.length, previewPosts, '看样图不提交新画');
  await shot('03-draw-styles');
  await applySection();
  assert.deepEqual(await still(), still0, '展开画风时输入行、按钮和控件条不挪');
  await page.click('.spm-pop-choices [data-choice="lens"]');
  assert.equal(await page.locator('.spm-art-popover .spm-style-quick-row:visible').count(), 0, '一次只展开一项');
  await page.waitForSelector('.spm-art-popover .spm-preset-panel:not([hidden])');
  // 造型：一排造型 + 穿什么 / 镜头 / 头身 / 补充；镜头一键给出景别、视角、聚焦的搭配，改动后显示「未保存」
  const look = page.locator('.spm-art-popover .spm-preset-panel');
  await look.getByRole('button', { name: '按歌', exact: true }).waitFor();
  assert.doesNotMatch(await look.textContent(), /null|undefined/, '没有改动时不显示空占位');
  const tab = name => look.getByRole('button', {name, exact:true}).click();
  await tab('穿搭');
  assert.equal(await look.getByRole('radiogroup').count(), 3);
  await shot('03b-draw-look');
  await tab('其他');
  assert.equal(await look.getByRole('radiogroup').count(), 2);
  assert.equal(await look.getByRole('radio', { name: '智能弱参考', exact: true }).getAttribute('aria-checked'), 'true');
  await look.getByRole('radio', { name: '不挂参考图', exact: true }).click();
  await look.locator('.spm-look-save').waitFor();
  assert.equal(lookPosts.at(-1).params.ref_mode, 'none');
  assert.equal(await look.getByRole('radio', { name: '不挂参考图', exact: true }).getAttribute('aria-checked'), 'true');
  await tab('镜头');
  assert.equal(await look.getByRole('radiogroup').count(), 1);
  await look.getByRole('radio', { name: '脚边低机位', exact: true }).click();
  await page.waitForFunction(() => document.querySelector('[role="radio"][aria-checked="true"]')?.textContent !== '');
  await page.waitForTimeout(60);
  await look.locator('.spm-look-save').waitFor();
  assert.equal(lookPosts.at(-1).params.focus, 'feet_shoes');
  assert.equal(await look.getByRole('radio', { name: '脚边低机位', exact: true }).getAttribute('aria-checked'), 'true');
  await tab('其他');
  await look.getByRole('textbox', { name: '造型补充' }).fill('双马尾');
  await look.getByRole('textbox', { name: '造型补充' }).press('Enter');
  await page.waitForFunction(() => document.querySelector('.spm-look-note-input')?.value === '双马尾');
  assert.equal(lookPosts.at(-1).note, '双马尾');
  await applySection();
  assert.match(await page.locator('[data-choice="lens"]').textContent(), /脚边低机位/);
  await page.click('.spm-pop-choices [data-choice="lens"]');
  await page.getByRole('button', {name:'恢复默认', exact:true}).click();
  await page.waitForFunction(() => document.querySelector('.spm-look-note-input')?.value === '');
  assert.equal(lookPosts.at(-1).preset_id, 'preset_auto');
  await applySection();
  assert.match(await page.locator('[data-choice="lens"]').textContent(), /按歌挑/);
  await page.click('.spm-pop-choices [data-choice="cast"]');
  await page.waitForSelector('.spm-cast-page:not([hidden])');
  assert.equal(await page.locator('.spm-pop-choices:visible, .spm-preset-panel:visible').count(), 0, '角色页替换整个画图内容');
  await page.getByRole('button', { name: '返回画图', exact: true }).click();
  await page.click('.spm-pop-choices [data-choice="style"]');
  await page.click('.spm-art-popover .spm-style-quick-row button:has-text("90年代赛璐珞")');
  await page.waitForTimeout(150);
  assert.ok((await page.textContent('.spm-pop-choices [data-choice="style"]')).includes('90年代赛璐珞'), '收起后选项上写着选了什么');
  await applySection();
  assert.deepEqual((await still()).slice(0, 3), still0.slice(0, 3));
  await page.keyboard.press('Escape');
  await page.waitForTimeout(150);

  // 控件贴底成一条、换图时不动
  const layout = () => page.evaluate(() => {
    const r = (s) => { const b = document.querySelector(s).getBoundingClientRect(); return [Math.round(b.x), Math.round(b.y), Math.round(b.width)]; };
    return { pod: r('.sp-vinyl-pod'), play: r('.sp-vinyl-pod .sp-play-fab') };
  });
  const a = await layout();
  assert.ok(a.pod[2] > 1440 * 0.9, `控件铺满贴底：${JSON.stringify(a)}`);
  await page.click('.sp-vinyl-pod .spm-song-art-next');
  await page.waitForTimeout(300);
  assert.deepEqual(await layout(), a, '换图时控件不动');
  await page.click('.sp-vinyl-pod .spm-song-art-prev');
  await page.waitForTimeout(250);

  // 回归：抽屉开着时直接点胶囊上的 1/6，旧抽屉必须自动收起（严禁叠在速览窗背后），且 640px 缩略图不得把速览大图卡缩成邮票大小！
  await openBig();
  await page.waitForSelector('.spm-lb .spm-lb-prev-stage');
  await page.waitForTimeout(200);
  await page.locator('.spm-art-popover').waitFor({ state: 'detached' });
  const overlapAndSize = await page.evaluate(() => {
    const pop = document.querySelector('.spm-art-popover');
    const stg = document.querySelector('.spm-lb .spm-lb-prev-stage');
    return { popOpen: Boolean(pop), stageRect: stg?.getBoundingClientRect() };
  });
  assert.equal(overlapAndSize.popOpen, false, '开大图时看图条必须收起，严禁两层弹窗叠压');
  assert.ok(overlapAndSize.stageRect.width >= 1050 && overlapAndSize.stageRect.height >= 680,
    `640px 缩略图垫底时速览大图仍须撑满视口（严禁缩成 640x427）：${JSON.stringify(overlapAndSize.stageRect)}`);
  // 切到第 3 张（1024x1024 方图）验证按真实 1:1 比例展示、零 3:2 强裁切
  await page.locator('.spm-lb .spm-lb-mini').nth(2).click();
  await page.waitForTimeout(140);
  const sqRect = await page.locator('.spm-lb .spm-lb-prev-stage').boundingBox();
  assert.ok(Math.abs(sqRect.width - sqRect.height) <= 4, `1024x1024 方图速览须保持 1:1 零裁切：${JSON.stringify(sqRect)}`);
  await page.locator('.spm-lb .spm-lb-mini').nth(0).click();
  await page.waitForTimeout(120);
  await page.keyboard.press('Escape');
  await page.waitForTimeout(180);
  await page.click('.sp-vinyl-pod .spm-song-art-more');
  await page.waitForSelector('.spm-art-popover');
  await page.waitForTimeout(120);

  await page.waitForTimeout(500);

  // 选中态用计算样式核对，防止浮字按钮的基础样式盖过它。
  async function assertSelectedStyle(selected, unselected) {
    const ink = (node) => { const { color, fontWeight } = getComputedStyle(node); return [color, Number(fontWeight)]; };
    const [on, off] = await Promise.all([selected.evaluate(ink), unselected.evaluate(ink)]);
    assert.notEqual(on[0], off[0], '选中与未选中文字颜色须不同');
    assert.ok(on[1] > off[1], '选中项须更粗');
  }
  const artPopover = page.locator('.spm-art-popover');
  const choice = (key) => artPopover.locator(`.spm-pop-choices [data-choice="${key}"]`);
  await choice('style').click();
  const quickStyles = page.locator('.spm-style-quick-row');
  await assertSelectedStyle(quickStyles.locator('[aria-checked="true"]').first(), quickStyles.locator('[aria-checked="false"]').first());
  await applySection();
  const counts = page.locator('.spm-pop-counts');
  const countOption = (n) => counts.getByRole('menuitemradio', { name: `${n} 张`, exact: true });
  const drawButton = artPopover.locator('.spm-pop-foot-dock .spm-art-go-btn');
  assert.deepEqual(await counts.getByRole('menuitemradio').allTextContents(), ['1', '3', '6', '9']);
  await assertSelectedStyle(countOption(1), countOption(3));
  for (const n of [3, 6, 9, 1]) {
    await countOption(n).click();
    assert.equal(await countOption(n).getAttribute('aria-checked'), 'true');
    assert.equal((await drawButton.textContent()).trim(), `画 ${n} 张`);
  }
  // 记住上次选的张数：关掉面板再开还是它，并且写到服务端
  await countOption(3).click();
  await page.keyboard.press('Escape');
  await page.waitForTimeout(150);
  await page.click('.sp-vinyl-pod .spm-song-art-more');
  await page.waitForSelector('.spm-art-popover[data-mode="draw"]');
  assert.equal((await drawButton.textContent()).trim(), '画 3 张', '重开面板沿用上次选的张数');
  assert.equal(currentPrefs.draw_count, 3);
  assert.equal(await countOption(3).getAttribute('aria-checked'), 'true');
  await countOption(1).click();
  await page.waitForTimeout(120);
  const beforeCast = await still();

  await choice('cast').click();
  const castPage = page.locator('.spm-cast-page');
  const pill = (key) => castPage.locator(`[data-cast-key="${key}"]`);
  const expand = (key) => castPage.locator(`[data-cast-expand="${key}"]`);
  const member = (name) => castPage.locator(`[data-member-name="${name}"]`);
  const mode = (name) => castPage.getByRole('button', { name, exact: true });
  const search = castPage.getByRole('searchbox', { name: '搜团或角色' });
  const summary = () => castPage.locator('.spm-cast-summary').textContent();
  const doneCast = () => mode('确定').click();
  const wall = castPage.locator('.spm-cast-scroll');
  const teamDetails = async (key) => castPage.locator(`#${await expand(key).getAttribute('aria-controls')}`);
  const assertCastBounds = async ({ wholeWall = false } = {}) => {
    const bounds = await castPage.evaluate((node) => {
      const scroll = node.querySelector('.spm-cast-scroll').getBoundingClientRect();
      const rows = [...node.querySelectorAll('.spm-cast-wall > div > .spm-cast-row')].map((row) => row.getBoundingClientRect());
      const player = [...document.querySelectorAll('.sp-vinyl-pod')]
        .find((bar) => bar.getClientRects().length && bar.querySelector('.spm-song-art-more')?.getClientRects().length);
      return {
        top: node.getBoundingClientRect().top,
        bottom: node.getBoundingClientRect().bottom,
        navBottom: document.querySelector('.sp-topbar').getBoundingClientRect().bottom,
        playerTop: player.getBoundingClientRect().top,
        searchHeight: node.querySelector('input[type="search"]').getBoundingClientRect().height,
        visibleWorkRows: rows.filter((row) => row.top >= scroll.top - 1 && row.bottom <= scroll.bottom + 1).length,
        workRows: rows.length,
      };
    });
    assert.ok(bounds.searchHeight > 0 && bounds.searchHeight < 48, `搜索框是单行：${JSON.stringify(bounds)}`);
    assert.ok(bounds.top >= bounds.navBottom - 1, `选角页避开顶栏：${JSON.stringify(bounds)}`);
    assert.ok(bounds.bottom <= bounds.playerTop + 1, `选角页在播放条上方：${JSON.stringify(bounds)}`);
    if (wholeWall) assert.ok(bounds.visibleWorkRows >= 7, `未展开时首屏至少露出 7 行作品：${JSON.stringify(bounds)}`);
  };
  const assertInWall = async (locator, message) => {
    const [scroll, rect] = await Promise.all([wall.boundingBox(), locator.boundingBox()]);
    assert.ok(rect && rect.y >= scroll.y - 1 && rect.y + rect.height <= scroll.y + scroll.height + 1,
      `${message}：${JSON.stringify({ scroll, rect })}`);
  };
  const assertMuseExpanded = async () => {
    const details = await teamDetails('muse');
    const names = await details.locator('button[data-member-name]').all();
    assert.equal(names.length, 9);
    assert.equal(await details.locator('img').count(), 0, '展开成员只显示名字');
    await assertInWall(expand('muse'), "μ's 胶囊在可视区");
    for (const name of names) await assertInWall(name, `μ's 成员 ${await name.textContent()} 完整可见`);
  };
  assert.deepEqual(await castPage.locator('.spm-cast-wall > div > .spm-cast-row > .spm-cast-category').allTextContents(),
    ['孤独摇滚', 'LoveLive!', 'BanG Dream!', '少女乐队', '偶像大师', '虚拟歌手', '游戏少女', '芳文与萌系', '青春与日常', '旅途与奇幻', '测试作品']);
  assert.deepEqual(await castPage.getByRole('group', { name: 'LoveLive!', exact: true }).locator('[data-cast-key]').allTextContents(),
    ["μ's", 'Aqours', '虹咲', 'Liella!', '蓮ノ空']);
  assert.equal(await pill('nijika').count(), 0);
  assert.equal(await pill('lovelive').count(), 0);
  await assertSelectedStyle(mode('原作角色'), mode('纯风景'));
  assert.equal(await mode('虹夏同框').count(), 0, '选角面板不给特定角色另设入口');

  const beforeTrial = await summary();
  const beforeTokens = submittedTokens.length;
  const beforeTrialPrefs = JSON.stringify(currentPrefs);
  const trial = castPage.getByRole('group', { name: '试搭阵容', exact: true });
  await mode('试搭一组').click();
  const trialRoles = trial.locator('.spm-cast-trial-role');
  assert.equal(await trialRoles.count(), 2);
  const firstWork = await trialRoles.nth(0).getAttribute('data-trial-work');
  assert.notEqual(await trialRoles.nth(1).getAttribute('data-trial-work'), firstWork);
  const firstName = await trialRoles.nth(0).getAttribute('data-trial-role');
  const secondName = await trialRoles.nth(1).getAttribute('data-trial-role');
  await trialRoles.nth(0).click();
  assert.equal(await trialRoles.nth(0).getAttribute('aria-pressed'), 'true');
  await mode('换一组').click();
  assert.equal(await trialRoles.nth(0).getAttribute('data-trial-role'), firstName, '锁住的成员换组时不动');
  assert.notEqual(await trialRoles.nth(1).getAttribute('data-trial-role'), secondName, '未锁成员换掉');
  assert.equal(await summary(), beforeTrial, '试搭不覆盖现有选择');
  assert.equal(JSON.stringify(currentPrefs), beforeTrialPrefs, '试搭和锁人都不保存设置');
  assert.equal(submittedTokens.length, beforeTokens, '试搭不提交生成');
  const trialSize = trial.getByRole('group', { name: '试搭人数' });
  await trialSize.getByRole('button', { name: '4 人', exact: true }).click();
  assert.equal(await trialRoles.count(), 4, '四人试搭不串团');
  assert.equal(new Set(await trialRoles.evaluateAll(nodes => nodes.map(n => n.dataset.trialWork))).size, 4);
  assert.equal(await trialRoles.nth(0).getAttribute('data-trial-role'), firstName, '扩编保留锁住的成员');
  await trialSize.getByRole('button', { name: '2 人', exact: true }).click();
  assert.equal(await trialRoles.count(), 2);
  assert.equal(await trialRoles.nth(0).getAttribute('data-trial-role'), firstName, '缩编仍保留锁住的成员');
  await shot('A-cast-trial-dark-1440');
  const chosen = await trialRoles.evaluateAll(nodes => nodes.map(n => n.dataset.trialRole));
  const shelf = castPage.getByRole('group', { name: '收藏阵容', exact: true });
  await mode('收藏这组').click();
  await shelf.getByRole('button').waitFor();
  assert.equal(JSON.stringify(currentPrefs), beforeTrialPrefs, '收藏阵容不修改全局生图偏好');
  assert.equal(accountLineups.length, 1);
  const fresh = await browser.newPage();
  fresh.on('pageerror', e => pageErrors.push(e.message));
  try {
    await fresh.goto(`${base}/#/space/music`, { waitUntil: 'domcontentloaded' });
    await fresh.waitForSelector('.spm-root');
    await fresh.evaluate(async (list) => {
      const { musicPlayer } = await import('/static/views/os-music.js');
      await musicPlayer.play(list, 0);
      musicPlayer.pause?.();
    }, songs);
    await fresh.click('.sp-vinyl-pod .spm-song-art-more');
    await fresh.locator('.spm-pop-choices [data-choice="cast"]').click();
    await fresh.getByRole('group', { name: '收藏阵容', exact: true }).getByRole('button').waitFor();
    assert.equal(await fresh.evaluate(() => localStorage.getItem('hk.space.music.cast-lineups.v1')), null,
      '独立浏览器上下文不靠本机存储加载账号收藏');
  } finally { await fresh.close(); }
  await mode('取消试搭').click();
  await doneCast();
  await page.keyboard.press('Escape');
  await page.locator('.spm-art-popover').waitFor({ state: 'detached' });
  await page.click('.sp-vinyl-pod .spm-song-art-more');
  await choice('cast').click();
  await shelf.getByRole('button').click();
  assert.deepEqual(await trialRoles.evaluateAll(nodes => nodes.map(n => n.dataset.trialRole)), chosen);
  assert.equal(JSON.stringify(currentPrefs), beforeTrialPrefs, '调出收藏也只预览');
  assert.equal(submittedTokens.length, beforeTokens);
  await mode('移出收藏').click();
  await shelf.waitFor({ state: 'hidden' });
  assert.equal(accountLineups.length, 0);
  const saveTrial = page.waitForResponse(r => r.url().endsWith('/api/music/song-art/settings') && r.request().method() === 'POST');
  assert.equal(await mode('确定').count(), 0, '试搭只有一个主动作');
  await mode('用这组').click();
  await choice('cast').waitFor();
  await choice('cast').click();
  await saveTrial;
  assert.equal(currentPrefs.subject, 'mix');
  assert.equal(currentPrefs.count, 'all');
  assert.deepEqual(Object.values(currentPrefs.cast).flat().sort(), [...chosen].sort());
  assert.equal(submittedTokens.length, beforeTokens, '确认阵容也不提交生成');
  await mode('原作角色').click();
  await search.fill('高松灯');
  const saveLead = page.waitForResponse(r => {
    const req = r.request();
    if (!r.url().endsWith('/api/music/song-art/settings') || req.method() !== 'POST') return false;
    const intent = req.postDataJSON();
    return intent.subject === 'cast' && intent.cast?.mygo?.includes('高松燈');
  });
  await member('高松燈').click();
  await saveLead;
  assert.deepEqual(currentPrefs.cast.mygo, ['高松燈']);
  const leadPrefs = JSON.stringify(currentPrefs);
  await mode('给 高松燈 找跨作搭档').click();
  assert.equal(await trialRoles.nth(0).getAttribute('data-trial-role'), '高松燈');
  assert.equal(await trialRoles.nth(0).getAttribute('aria-pressed'), 'true');
  assert.notEqual(await trialRoles.nth(0).getAttribute('data-trial-work'), await trialRoles.nth(1).getAttribute('data-trial-work'));
  await mode('换一组').click();
  assert.equal(await trialRoles.nth(0).getAttribute('data-trial-role'), '高松燈');
  assert.equal(JSON.stringify(currentPrefs), leadPrefs, '找搭档只是草稿');
  assert.equal(submittedTokens.length, beforeTokens);
  const savePair = page.waitForResponse(r => r.url().endsWith('/api/music/song-art/settings') && r.request().method() === 'POST');
  assert.equal(await mode('确定').count(), 0, '试搭只有一个主动作');
  await mode('用这组').click();
  await choice('cast').waitFor();
  await choice('cast').click();
  await savePair;
  assert.equal(Object.keys(currentPrefs.cast).length, 2);
  assert.ok(Object.values(currentPrefs.cast).flat().includes('高松燈'));
  await search.fill('');
  await mode('原作角色').click();
  const recent = castPage.getByRole('group', { name: '最近选过' });
  assert.equal(await recent.isVisible(), false);
  await mode('最近').click();
  const recentLead = recent.getByRole('button', { name: '高松燈', exact: true });
  await recentLead.click();
  assert.equal(await recentLead.getAttribute('aria-pressed'), 'true');
  assert.match(await summary(), /高松燈/);
  assert.equal(submittedTokens.length, beforeTokens);
  await mode('最近').click();
  await mode('原作角色').click();
  await mode('看团大小').click();

  // 角色底牌仍可直接查图、上传或锁定。
  await castPage.locator('summary').click();
  for (const label of ['搜立绘', '传图', '锁给本曲', '记住歌手']) {
    await castPage.getByRole('button', { name: label }).waitFor({ state: 'visible' });
  }
  // 同一角色可以挑几套形象：两张候选都点亮，锁定按钮报出套数（2026-12-06 用户：只用一套形象太死板）。
  const cands = castPage.locator('.spm-deck-cand');
  await cands.nth(0).click();
  await cands.nth(1).click();
  assert.equal(await castPage.locator('.spm-deck-cand.is-picked').count(), 2);
  await castPage.getByRole('button', { name: '锁给本曲 · 2 套' }).waitFor({ state: 'visible' });
  await cands.nth(1).click();
  await castPage.getByRole('button', { name: '锁给本曲', exact: true }).waitFor({ state: 'visible' });
  await castPage.locator('summary').click();
  await search.fill('BanG Dream');
  assert.deepEqual(await castPage.locator('[data-cast-key]').allTextContents(), ['MyGO!!!!!', 'Ave Mujica']);
  await search.fill('Liella');
  assert.deepEqual(await castPage.locator('[data-cast-key]').allTextContents(), ['Liella!']);
  await search.fill('高松灯');
  assert.equal(await member('高松燈').textContent(), '高松燈', '角色别名命中时直接列出可点的名字');
  assert.equal(await castPage.locator('.spm-cast-members img').count(), 0, '搜索结果只显示名字');
  await search.evaluate((node) => {
    node.dispatchEvent(new CompositionEvent('compositionstart', { bubbles: true }));
    for (const key of ['Enter', 'Escape']) node.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true }));
    node.dispatchEvent(new CompositionEvent('compositionend', { bubbles: true }));
  });
  assert.equal(await search.inputValue(), '高松灯');
  assert.equal(await member('高松燈').getAttribute('aria-pressed'), 'false', '输入法确认不会选角');
  await page.waitForTimeout(75); // 已有 40ms Safari 组字结束保护窗不可缩短。
  await search.press('Enter');
  assert.equal(await summary(), '高松燈 · 画 1 人', '唯一的别名结果可直接用回车选中');
  assert.equal(await search.evaluate(node => document.activeElement === node), true);
  await search.press('Enter');
  assert.equal(await summary(), '高松燈 · 画 1 人', '回车重复按不反选已经选中的角色');
  await search.fill('a');
  assert.ok(await castPage.locator('.spm-cast-wall [data-member-name]').count() > 1);
  await search.press('Enter');
  assert.equal(await summary(), '高松燈 · 画 1 人', '有多个匹配时不擅自替用户决定');
  await search.fill('Shiso Hana');
  await member('試奏花').click();
  assert.equal(await member('試奏花').getAttribute('aria-pressed'), 'true', '名单新增角色和团自动出现在前端');
  await mode('清空').click();
  await search.press('Escape');
  assert.equal(await search.inputValue(), '');

  await pill('kessoku').click();
  assert.equal(await summary(), '结束バンド · 4 人全画');
  await pill('mygo').click();
  assert.equal(await summary(), '2 组轮着画 · 小团全员，大团按歌挑');
  assert.equal(await castPage.locator('summary:visible').count(), 0);
  await assertSelectedStyle(pill('kessoku'), pill('aqours'));
  await assertCastBounds({ wholeWall: true });
  await shot('A-cast-wall-dark-1440');

  // 原地展开保持胶囊的位置，选角只更改这支团的候选池。
  const beforeExpand = await expand('kessoku').boundingBox();
  await expand('kessoku').focus();
  await page.keyboard.press('Enter');
  assert.deepEqual(await expand('kessoku').boundingBox(), beforeExpand);
  assert.equal(await expand('kessoku').getAttribute('aria-expanded'), 'true');
  assert.equal(await member('伊地知虹夏').getAttribute('aria-pressed'), 'true');
  const heart = castPage.getByRole('button', { name: '收进我的推 伊地知虹夏', exact: true });
  const memberPositions = async () => (await teamDetails('kessoku')).locator('button[data-member-name]').evaluateAll(
    (buttons) => buttons.map((button) => button.parentElement.getBoundingClientRect().toJSON()),
  );
  const heartOpacity = () => heart.evaluate((node) => getComputedStyle(node).opacity);
  await search.hover();
  assert.equal(await heartOpacity(), '0');
  const beforeHover = await memberPositions();
  await member('伊地知虹夏').hover();
  assert.equal(await heartOpacity(), '1');
  assert.deepEqual(await memberPositions(), beforeHover, '悬停显示收藏心时成员胶囊不挪位');
  await search.hover();
  assert.equal(await heartOpacity(), '0');
  assert.deepEqual(await memberPositions(), beforeHover, '移走指针隐藏收藏心时成员胶囊不挪位');
  await member('伊地知虹夏').focus();
  await page.keyboard.press('Tab');
  assert.ok(await heart.evaluate((node) => node === document.activeElement && getComputedStyle(node).opacity === '1'));
  await page.keyboard.press('Enter');
  await search.focus();
  assert.equal(await castPage.getByRole('button', { name: '从我的推移出 伊地知虹夏' }).evaluate((node) => getComputedStyle(node).opacity), '1');
  const myPick = castPage.getByRole('group', { name: '我的推' }).getByRole('button', { name: '伊地知虹夏' });
  assert.equal(await myPick.getAttribute('aria-pressed'), 'true', '全团状态下，我的推和团内列表都显示已选');
  await myPick.click();
  assert.equal(await pill('kessoku').locator('small').textContent(), '3 人');
  assert.equal(await myPick.getAttribute('aria-pressed'), 'false');
  assert.equal(await member('伊地知虹夏').getAttribute('aria-pressed'), 'false');
  assert.equal(await member('後藤ひとり').getAttribute('aria-pressed'), 'true', '反选一个人不得丢失其他团员');
  await myPick.click();
  assert.equal(await myPick.getAttribute('aria-pressed'), 'true');
  await pill('kessoku').click();
  await pill('kessoku').click();
  await search.fill('伊地知虹夏');
  assert.equal(await member('伊地知虹夏').getAttribute('aria-pressed'), 'true', '全团状态下搜索结果也显示已选');
  await search.press('Enter');
  assert.equal(await member('伊地知虹夏').getAttribute('aria-pressed'), 'false', '全团状态下 Enter 只反选匹配成员');
  await search.press('Escape');
  assert.equal(await pill('kessoku').locator('small').textContent(), '3 人');
  await member('後藤ひとり').click();
  await pill('mygo').click();
  await mode('收藏已选阵容').click();
  await shelf.getByRole('button').waitFor();
  assert.equal(accountLineups.length, 1);
  assert.deepEqual(accountLineups[0].map(role => role.team), ['kessoku', 'kessoku']);
  await shelf.getByRole('button').click();
  assert.equal(await trial.getByRole('group', { name:'试搭人数' }).isVisible(), false);
  const expectedManual = accountLineups[0].map(role => role.name).sort();
  const applyManual = page.waitForResponse(r => r.url().endsWith('/api/music/song-art/settings') && r.request().method() === 'POST');
  assert.equal(await mode('确定').count(), 0, '试搭只有一个主动作');
  await mode('用这组').click();
  await choice('cast').waitFor();
  await choice('cast').click();
  await applyManual;
  assert.equal(currentPrefs.subject, 'cast', '同团阵容恢复成同团，不切为跨组混搭');
  assert.deepEqual([...currentPrefs.cast.kessoku].sort(), expectedManual);
  await shelf.getByRole('button').click();
  await mode('移出收藏').click();
  await shelf.waitFor({ state:'hidden' });
  assert.equal(await mode('确定').count(), 0, '试搭只有一个主动作');
  await mode('用这组').click();
  await choice('cast').waitFor();
  await choice('cast').click();  // consume the preview before returning to the original fixture flow
  await pill('kessoku').click();
  assert.equal(await mode('按歌自由').getAttribute('aria-pressed'), 'true');

  await pill('kessoku').click();
  await expand('muse').click();
  assert.equal(await expand('kessoku').getAttribute('aria-expanded'), 'false');
  assert.ok(await member('高坂穂乃果').isVisible());
  assert.equal(await member('伊地知虹夏').count(), 0);
  await assertMuseExpanded();
  await shot('A-cast-expand-dark-1440');
  await mode('Printemps').click();
  assert.equal(await pill('muse').locator('small').textContent(), '3 人');
  assert.equal(await member('南ことり').getAttribute('aria-pressed'), 'true');
  assert.equal(await member('園田海未').getAttribute('aria-pressed'), 'false');
  await mode('Printemps').click();
  assert.equal(await pill('muse').getAttribute('aria-pressed'), 'false');

  // 矮窗口检查名字与团胶囊的位置，三支大团可以滚到最后一位。
  await page.setViewportSize({ width: 1440, height: 640 });
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  await assertCastBounds();
  await expand('muse').click();
  await expand('muse').click();
  await assertMuseExpanded();
  for (const [key, size] of [['liella', 11], ['hasunosora', 14], ['gakumas', 14]]) {
    await expand(key).click();
    await assertInWall(expand(key), `${key} 展开后团胶囊仍可见`);
    const names = (await teamDetails(key)).locator('button[data-member-name]');
    assert.equal(await names.count(), size);
    await names.last().scrollIntoViewIfNeeded();
    await assertInWall(names.last(), `${key} 能滚到最后一个名字`);
  }
  await expand('gakumas').click();
  await page.setViewportSize({ width: 1440, height: 900 });

  await pill('liella').dblclick();
  await mode('全员').click();
  assert.equal(await summary(), 'Liella! · 11 人全画（会比较挤）');
  await mode('按歌挑').click();
  assert.equal(await summary(), 'Liella! · 按歌挑');
  await mode('一两人').click();
  assert.equal(await summary(), 'Liella! · 画一两人');
  await mode('看团大小').click();
  assert.equal(await summary(), 'Liella! · 按歌挑');
  assert.equal(await pill('kessoku').getAttribute('aria-pressed'), 'false', '双击后只选这一个团');
  await myPick.click();
  assert.equal(await summary(), '2 组轮着画 · 小团全员，大团按歌挑');
  await mode('改混搭同框').click();
  assert.equal(await mode('角色混搭').getAttribute('aria-pressed'), 'true');
  assert.equal(await summary(), '2 组混搭同框 · 按歌跨组挑 2～4 人');
  await shot('A-cast-mix-dark-1440');
  await doneCast();
  assert.ok((await choice('cast').textContent()).includes('伊地知虹夏 × Liella!'));
  await choice('cast').click();
  await mode('改轮着画').click();
  assert.equal(await mode('角色混搭').getAttribute('aria-pressed'), 'false');
  assert.equal(await summary(), '2 组轮着画 · 小团全员，大团按歌挑');
  await doneCast();
  assert.ok((await choice('cast').textContent()).includes('伊地知虹夏、Liella!'));
  assert.deepEqual(await still(), beforeCast, '从角色页返回后画图布局复原');

  await choice('cast').click();
  await mode('清空').click();
  assert.equal(await castPage.locator('[data-cast-key][aria-pressed="true"]').count(), 0);
  await mode('角色混搭').click();
  assert.equal(await mode('角色混搭').getAttribute('aria-pressed'), 'true');
  assert.equal(await summary(), '全部作品混搭 · 按歌跨团挑 2～4 人同框');
  await mode('纯风景').click();
  assert.equal(await castPage.locator('summary:visible').count(), 0);
  await mode('原作角色').click();
  await doneCast();
  await page.waitForFunction(() => document.activeElement?.dataset.choice === 'cast');
  // 旧图标签仍可从本曲曲绘画册中显示，设置不再列旧团。

  // 4) 实时生图队列：边画边追加新单 + 关窗/切页再回来队列绝不丢 + 单条取消
  await page.fill('.spm-pop-compose .spm-art-note', '星空海堤');
  await page.getByRole('button', { name: /^画 \d+ 张$/ }).click();
  await page.waitForSelector('.spm-art-popover .spm-pop-queue:not([hidden])');
  await page.waitForSelector('.spm-pop-foot-dock .spm-art-go-btn:not([disabled])');
  assert.equal(await page.locator('.spm-art-popover .spm-pop-q-row').count(), 0, '队列平时只有一句话');
  assert.equal(await page.isVisible('.spm-art-popover'), true, '提交画图后抽屉保持打开，不强行关窗');
  assert.ok((await page.textContent('.spm-art-popover .spm-pop-q-head')).includes('正在画 1 张'));
  assert.equal((await page.textContent('.spm-pop-foot-dock .spm-art-go-btn')).trim(), '画 1 张', '正在画时主按钮仍写明追加张数且保持可点');
  assert.equal(await page.isDisabled('.spm-pop-foot-dock .spm-art-go-btn'), false);

  await countOption(9).click();
  assert.equal((await drawButton.textContent()).trim(), '画 9 张');
  await page.fill('.spm-pop-compose .spm-art-note', '雨夜街角');
  await page.getByRole('button', { name: /^画 \d+ 张$/ }).click();
  await page.waitForTimeout(160);
  assert.equal(serverQueues.s1.at(-1).count, 9, '一次提交选择的 9 张');
  assert.ok((await page.textContent('.spm-art-popover .spm-pop-q-head')).includes('正在画 10 张'));
  await page.click('.spm-art-popover .spm-pop-q-head');
  assert.equal(await page.locator('.spm-art-popover .spm-pop-q-row').count(), 2, '队列支持边画边追加第 2 单');
  await shot('03-live-drawing-queue-two-jobs');

  // 关掉抽屉 -> 切去「曲库」 -> 切回「清爽舞台」 -> 再点开曲绘抽屉：验证队列丝毫不丢！
  await page.keyboard.press('Escape');
  await page.waitForTimeout(120);
  assert.equal((await page.textContent('.sp-vinyl-pod .spm-song-art-qbadge')).trim(), '队列 10', '收起抽屉后胶囊透出「队列 10」');
  await page.click('.sp-vinyl-pod button:has-text("曲库")');
  await page.waitForSelector('.spm-side');
  await page.waitForTimeout(150);
  await page.click('.spm-to-clean');
  await page.waitForTimeout(150);
  await page.click('.sp-vinyl-pod .spm-song-art-qbadge');
  await page.waitForSelector('.spm-art-popover .spm-pop-queue:not([hidden])');
  await page.click('.spm-art-popover .spm-pop-q-head');
  assert.equal(await page.locator('.spm-art-popover .spm-pop-q-row').count(), 2, '切出再切回后 2 条生图队列完整保留，绝不自动取消');

  // 服务未接受取消，画面必须留住这行以便重试。
  await page.route('**/api/music/song-art/queue/cancel', route =>
    route.fulfill({status: 200, json: {ok: false, error: '暂时取消不了'}}), {times: 1});
  await page.locator('.spm-art-popover .spm-pop-q-cancel').nth(1).click();
  await page.getByText('暂时取消不了', {exact: true}).first().waitFor();
  assert.equal(await page.locator('.spm-art-popover .spm-pop-q-row').count(), 2);
  // 单条取消第 2 单
  await page.locator('.spm-art-popover .spm-pop-q-cancel').nth(1).click();
  await page.waitForTimeout(150);
  assert.equal(await page.locator('.spm-art-popover .spm-pop-q-row').count(), 1, '单条取消后剩 1 条进行中');
  await page.keyboard.press('Escape');
  await page.waitForTimeout(100);

  // 5) 跨歌连贯切图（2026-11-27 用户明确拍板：切到无现成曲绘的歌保留上一首曲绘且仍可点 ‹ / › 换图；切到有曲绘的歌无缝换新歌）
  await page.evaluate(async () => {
    const mod = await import('/static/views/os-music.js');
    await mod.musicPlayer.next(); // s1 -> s2（s2 无现成曲绘）
    mod.musicPlayer.pause?.();
  });
  await page.waitForTimeout(240);
  const s2State = await liveMeta();
  assert.equal(s2State.meta.carryingPrevSong, true, 's2 无现成曲绘时舞台平滑暂留 s1 的曲绘');
  assert.equal(s2State.meta.imageId, 101);
  assert.equal(await page.isVisible('.sp-vinyl-pod .spm-song-art-next'), true, '暂留上一首曲绘期间 ‹ / › 切图按钮保持可用');
  await page.click('.sp-vinyl-pod .spm-song-art-next');
  await page.waitForTimeout(140);
  assert.equal((await liveMeta()).meta.imageId, 102, '在无曲绘新歌上点 › 依然顺畅切换到上一首的第 2 张曲绘');
  assert.equal((await page.textContent('.sp-vinyl-pod .spm-song-art-pos')).trim(), '2/6');
  // 回归：未开「留到下一张」时，在跨歌暂留速览窗中点微缩图切换不报错，且透出原曲歌名《星座になれたら》
  await openBig();
  await page.waitForSelector('.spm-lb .spm-lb-prev-stage');
  await page.waitForTimeout(150);
  const carryMetaText = (await page.textContent('.spm-lb .spm-lb-prev-meta')).trim();
  assert.ok(carryMetaText.includes('星座になれたら') && carryMetaText.includes('90年代赛璐珞'),
    `跨歌暂留速览窗必须显示真实原曲名与成片画风：${carryMetaText}`);
  await page.locator('.spm-lb .spm-lb-mini').nth(3).click();
  await page.waitForTimeout(140);
  assert.equal((await liveMeta()).meta.imageId, 104, '未开 keep 时跨歌暂留速览窗点选第 4 张正常切换，绝不报「已切到别的歌」');
  await page.keyboard.press('Escape');
  await page.waitForTimeout(160);

  // 回归手机 390px 跨歌暂留多图态：说说这首/播放列表收束为清晰图标（严禁把 .sp-ico 一并隐藏成空点），且「曲库」与 ▾ 100% 落在卡片内零裁切
  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForTimeout(160);
  const mobilePodCheck = await page.evaluate(() => {
    const pod = document.querySelector('.sp-vinyl-pod').getBoundingClientRect();
    const libBtn = [...document.querySelectorAll('.sp-vinyl-pod .sp-music-actions button')].find((b) => b.textContent.includes('曲库'))?.getBoundingClientRect();
    const moreBtn = document.querySelector('.sp-vinyl-pod .spm-song-art-more')?.getBoundingClientRect();
    const aboutIco = document.querySelector('.sp-vinyl-pod .spm-act-about .sp-ico')?.getBoundingClientRect();
    const queueIco = document.querySelector('.sp-vinyl-pod .spm-act-queue .sp-ico')?.getBoundingClientRect();
    return {
      podRight: pod.right, libRight: libBtn?.right || 9999, moreRight: moreBtn?.right || 9999, moreW: moreBtn?.width || 0,
      aboutIcoW: aboutIco?.width || 0, queueIcoW: queueIco?.width || 0,
    };
  });
  assert.ok(
    mobilePodCheck.libRight <= mobilePodCheck.podRight + 1
      && mobilePodCheck.moreRight <= mobilePodCheck.podRight + 1
      && mobilePodCheck.moreW >= 22
      && mobilePodCheck.aboutIcoW >= 12
      && mobilePodCheck.queueIcoW >= 12,
    `390px 手机窄屏下图标须清晰可见且「曲库」与 ▾ 严禁溢出唱机舱右边界：${JSON.stringify(mobilePodCheck)}`,
  );
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.waitForTimeout(150);

  // 再切到 s3（已有 2 张现成曲绘 201/202）：无缝切换到 s3 的曲绘并可继续点 › 切图
  await page.evaluate(async () => {
    const mod = await import('/static/views/os-music.js');
    await mod.musicPlayer.next(); // s2 -> s3（s3 有 2 张现成曲绘）
    mod.musicPlayer.pause?.();
  });
  await page.waitForTimeout(260);
  const s3State = await liveMeta();
  assert.equal(s3State.meta.carryingPrevSong, false, 's3 有现成曲绘时自动无缝切到 s3');
  assert.equal(s3State.meta.imageId, 201);
  assert.equal((await page.textContent('.sp-vinyl-pod .spm-song-art-pos')).trim(), '1/2');
  await page.click('.sp-vinyl-pod .spm-song-art-next');
  await page.waitForTimeout(120);
  assert.equal((await liveMeta()).meta.imageId, 202, '切到 s3 后点 › 顺畅切到 202 (2/2)');

  // 6) 点 2/2 跳出唯一单层轻量速览（回归 2026-11-28 用户反馈：严禁两重套娃画廊，按 1 次 Escape 立即回舞台）
  await openBig();
  await page.waitForSelector('.spm-lb .spm-lb-prev-stage');
  await page.waitForTimeout(160);
  await shot('06-feather-light-quicklook-1440');
  const quickLookState = await page.evaluate(() => ({
    lbCount: document.querySelectorAll('.spm-lb:not(.is-leaving)').length,
    nestedPreview: document.querySelectorAll('.spm-lb-preview').length,
    heavyGrid: document.querySelectorAll('.spm-lb-grid, .spm-lb-head, .spm-lb-hint').length,
    miniThumbs: document.querySelectorAll('.spm-lb .spm-lb-mini').length,
  }));
  assert.deepEqual(quickLookState, { lbCount: 1, nestedPreview: 0, heavyGrid: 0, miniThumbs: 2 },
    `点击页码必须只有唯一单层轻量速览、零双重套娃：${JSON.stringify(quickLookState)}`);
  await page.locator('.spm-lb .spm-lb-mini').nth(0).click();
  await page.waitForTimeout(120);
  assert.equal((await liveMeta()).meta.imageId, 201, '底部微缩胶片条单击同步切换舞台曲绘');
  await page.keyboard.press('Escape');
  await page.waitForTimeout(180);
  assert.equal(await page.isVisible('.spm-lb'), false, '按 1 次 Escape 必须直接收起回到听歌舞台，绝不掉进第二层网格');

  // 回归：只有 1 张曲绘的歌（s4）胶囊仍透出 1/1 看大图入口（左右箭头隐藏），避免误触收起曲绘
  await page.evaluate(async () => {
    const mod = await import('/static/views/os-music.js');
    await mod.musicPlayer.next(); // s3 -> s4（仅 1 张曲绘 301）
    mod.musicPlayer.pause?.();
  });
  await page.waitForTimeout(240);
  assert.equal((await liveMeta()).meta.imageId, 301);
  assert.equal(await page.isVisible('.sp-vinyl-pod .spm-song-art-pos'), true, '单张曲绘歌曲胶囊上必须保留 1/1 大图入口');
  assert.equal((await page.textContent('.sp-vinyl-pod .spm-song-art-pos')).trim(), '1/1');
  assert.equal(await page.isVisible('.sp-vinyl-pod .spm-song-art-prev'), false, '单张曲绘时隐藏左切换箭头');
  assert.equal(await page.isVisible('.sp-vinyl-pod .spm-song-art-next'), false, '单张曲绘时隐藏右切换箭头');
  assert.equal(await page.locator('.spm-art-ready-card').count(), 0, '右下角不再弹出图画完的提示卡');

  // 回归（2026-11-28 切歌按钮零跳动）：在 1440px 与 1080px 下跨歌名长短、MV 显隐、曲绘 6/0(暂留)/2/1 张连续切歌，所有底部按钮 X/Y 坐标严禁前后乱跳
  const snapPodBtns = () => page.evaluate(() => {
    const pick = (sel) => {
      const el = document.querySelector(sel);
      if (!el || el.hidden || getComputedStyle(el).display === 'none') return null;
      const r = el.getBoundingClientRect();
      return [Math.round(r.x), Math.round(r.y)];
    };
    return {
      heart: pick('.sp-vinyl-pod .spm-heart'),
      dislike: pick('.sp-vinyl-pod .spm-dislike'),
      more: pick('.sp-vinyl-pod .spm-pod-more'),
      prev: pick('.sp-vinyl-pod button[aria-label="上一首"]'),
      play: pick('.sp-vinyl-pod .sp-play-fab'),
      next: pick('.sp-vinyl-pod button[aria-label="下一首"]'),
      about: pick('.sp-vinyl-pod .spm-act-about'),
      queue: pick('.sp-vinyl-pod .spm-act-queue'),
      library: pick('.sp-vinyl-pod .spm-act-library'),
      draw: pick('.sp-vinyl-pod .spm-song-art-more'),
    };
  });
  const switchTo = async (idx) => {
    await page.evaluate(async (i) => {
      const mod = await import('/static/views/os-music.js');
      await mod.musicPlayer.play(mod.musicPlayer.snapshot().queue, i);
      mod.musicPlayer.pause?.();
    }, idx);
    await page.waitForTimeout(260);
  };
  for (const vp of [{ width: 1440, height: 900 }, { width: 1080, height: 820 }]) {
    await page.setViewportSize(vp);
    await page.waitForTimeout(160);
    await switchTo(0); // s1: 6 art, no MV
    const basePts = await snapPodBtns();
    if (vp.width === 1440) await shot('07-stable-bar-s1-6art');
    for (const idx of [1, 2, 3, 0]) { // s2(长名+0图暂留+MV) -> s3(短名+2图) -> s4(短名+1图+MV) -> s1
      await switchTo(idx);
      const pts = await snapPodBtns();
      if (vp.width === 1440 && idx === 3) await shot('08-stable-bar-s4-1art-mv');
      for (const [k, bxy] of Object.entries(basePts)) {
        assert.ok(pts[k] !== undefined, `按钮 ${k} 状态应一致`);
        if (bxy && pts[k]) {
          assert.ok(
            Math.abs(pts[k][0] - bxy[0]) <= 1 && Math.abs(pts[k][1] - bxy[1]) <= 1,
            `${vp.width}px 切到第 ${idx + 1} 首时按钮 ${k} 不得跳动：基准 ${JSON.stringify(bxy)}，实际 ${JSON.stringify(pts[k])}`,
          );
        }
      }
    }
  }
  await switchTo(0);
  for (const width of [944, 1144, 1180, 1181, 1200, 1224, 1290, 1456]) {
    await page.setViewportSize({ width, height: 685 });
    const bounds = await page.evaluate(() => {
      const posture = document.querySelector('.sp-music-posture').getBoundingClientRect();
      const seekRow = document.querySelector('.sp-vinyl-pod .sp-seek-row');
      const seek = seekRow.getBoundingClientRect();
      const duration = seekRow.lastElementChild.getBoundingClientRect();
      const drawButton = document.querySelector('.sp-vinyl-pod .spm-song-art-more');
      const draw = drawButton.getBoundingClientRect();
      const hit = document.elementFromPoint(draw.x + draw.width / 2, draw.y + draw.height / 2);
      return { left: posture.left, right: posture.right, seekLeft: seek.left, seekRight: seek.right,
        durationRight: duration.right, drawRight: draw.right, drawClickable: drawButton.contains(hit) };
    });
    assert.ok(bounds.seekLeft >= bounds.left - 1 && bounds.seekRight <= bounds.right + 1
      && bounds.durationRight <= bounds.right + 1 && bounds.drawClickable && bounds.drawRight <= bounds.right + 1,
    `${width}×685 的进度条和「画」按钮必须完整可用：${JSON.stringify(bounds)}`);
  }
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.waitForTimeout(140);

  // 7) 曲绘画册搜索框连续输入不失焦不吞字（回归 Astra #6） + 曲库底栏切歌按钮稳定
  await page.click('.sp-vinyl-pod button:has-text("曲库")');
  await page.waitForSelector('.spm-side');
  await page.waitForTimeout(160);
  const snapBarBtns = () => page.evaluate(() => {
    const pick = (sel) => {
      const el = document.querySelector(sel);
      if (!el || el.hidden || getComputedStyle(el).display === 'none') return null;
      const r = el.getBoundingClientRect();
      return [Math.round(r.x), Math.round(r.y)];
    };
    return {
      heart: pick('.sp-vinyl-pod .spm-heart'),
      dislike: pick('.sp-vinyl-pod .spm-dislike'),
      prev: pick('.sp-vinyl-pod button[aria-label="上一首"]'),
      play: pick('.sp-vinyl-pod .sp-play-fab'),
      next: pick('.sp-vinyl-pod button[aria-label="下一首"]'),
      clean: pick('.spm-to-clean'),
      draw: pick('.sp-vinyl-pod .spm-song-art-more'),
    };
  });
  await switchTo(0);
  const barBase = await snapBarBtns();
  for (const idx of [1, 2, 3]) {
    await switchTo(idx);
    const pts = await snapBarBtns();
    for (const [k, bxy] of Object.entries(barBase)) {
      if (bxy && pts[k]) {
        assert.ok(
          Math.abs(pts[k][0] - bxy[0]) <= 1 && Math.abs(pts[k][1] - bxy[1]) <= 1,
          `曲库底栏切到第 ${idx + 1} 首时按钮 ${k} 不得跳动：基准 ${JSON.stringify(bxy)}，实际 ${JSON.stringify(pts[k])}`,
        );
      }
    }
  }
  await shot('09-stable-library-bar-1440');
  await page.click('.spm-side button:has-text("曲绘画册")');
  await page.waitForSelector('input[aria-label="筛选曲绘画册"]');
  await page.click('input[aria-label="筛选曲绘画册"]');
  await page.keyboard.type('星');
  await page.waitForTimeout(360); // 跨过 240ms 防抖与异步重绘
  await page.keyboard.type('座');
  await page.waitForTimeout(320);
  const searchCheck = await page.evaluate(() => {
    const inp = document.querySelector('input[aria-label="筛选曲绘画册"]');
    return { val: inp?.value || '', focused: document.activeElement === inp };
  });
  assert.equal(searchCheck.val, '星座', `画册搜索框防抖刷新后不得吞字：${JSON.stringify(searchCheck)}`);
  assert.equal(searchCheck.focused, true, '画册搜索框防抖刷新后必须保持焦点');

  const assertLibrarySurface = async () => {
    const { color, alpha } = await artPopover.evaluate((node) => {
      const color = getComputedStyle(node).backgroundColor;
      const canvas = document.createElement('canvas');
      const ctx = canvas.getContext('2d');
      ctx.fillStyle = color;
      ctx.fillRect(0, 0, 1, 1);
      return { color, alpha: ctx.getImageData(0, 0, 1, 1).data[3] };
    });
    assert.equal(alpha, 255, `曲库浮层背景必须不透明（${color}）`);
  };
  await page.click('.sp-vinyl-pod .spm-song-art-pos');
  const librarySee = page.locator('.spm-art-popover[data-mode="see"]');
  const libraryThumbs = librarySee.getByRole('group', { name: '本曲已画曲绘（单击铺上舞台）' });
  await libraryThumbs.waitFor({ state: 'visible' });
  assert.equal(await libraryThumbs.locator('.spm-art-thumb-card').count(), 1, '曲库当前歌曲只有一张曲绘');
  await assertLibrarySurface();
  await page.keyboard.press('Escape');
  await artPopover.waitFor({ state: 'detached' });
  await page.click('.sp-vinyl-pod .spm-song-art-more');
  await choice('cast').waitFor({ state: 'visible' });
  await assertLibrarySurface();
  await page.keyboard.press('Escape');
  await artPopover.waitFor({ state: 'detached' });

  // 8) 浅色模式（不靠手动塞 data-light-stage，真实模拟铺着曲绘时的浅色模式！）与手机 390x844 视口真渲染截图验收
  await page.click('.spm-to-clean');
  await page.waitForTimeout(180);
  await page.evaluate(() => {
    document.documentElement.dataset.spaceAppearance = 'light';
  });
  await page.click('.sp-vinyl-pod .spm-song-art-more');
  await page.waitForSelector('.spm-art-popover');
  await page.waitForTimeout(180);
  const lightPopInk = await page.evaluate(() => getComputedStyle(document.querySelector('.spm-art-popover')).color);
  assert.equal(lightPopInk, 'rgb(255, 252, 246)', '浅色模式下铺着曲绘时舞台仍是暗底，浮字面板保持浅色字');
  const panelBox = await page.evaluate(() => { const c = getComputedStyle(document.querySelector('.spm-art-popover')); return [c.backgroundImage, c.backgroundColor, c.borderTopWidth, c.backdropFilter]; });
  assert.deepEqual(panelBox, ['none', 'rgba(0, 0, 0, 0)', '0px', 'none'], '浮字面板没有底框、描边和毛玻璃');
  await shot('04-light-mode-docked-drawer');
  await page.keyboard.press('Escape');
  await artPopover.waitFor({ state: 'detached' });
  await page.evaluate(() => {
    delete document.documentElement.dataset.spaceAppearance;
  });

  if (SHOTS_DIR) {
    await page.evaluate(async () => {
      const { setSpaceAppearancePref } = await import('/static/space/space-appearance.js');
      setSpaceAppearancePref('light');
      const { hideSongArt } = await import('/static/space/music-song-art.js');
      hideSongArt();
    });
    await page.locator('.sp-vinyl-pod').getByRole('button', { name: '曲库', exact: true }).click();
    await page.waitForSelector('.hk-space-root[data-light-stage]');
    await page.click('.sp-vinyl-pod .spm-song-art-more');
    await artPopover.waitFor({ state: 'visible' });
    assert.equal(await artPopover.count(), 1, '旧抽屉退场后只挂载一个曲绘浮层');
    await choice('cast').click();
    await pill('kessoku').click();
    await assertLibrarySurface();
    assert.equal(await page.locator('.spm-art-popover').evaluate((node) => getComputedStyle(node).color), 'rgb(28, 27, 25)');
    await assertCastBounds({ wholeWall: true });
    await shot('A-cast-wall-light-1440');
    await expand('muse').click();
    await assertMuseExpanded();
    await shot('A-cast-expand-light-1440');
    await doneCast();
    await page.keyboard.press('Escape');
    await artPopover.waitFor({ state: 'detached' });
    await page.click('.spm-to-clean');
    await page.evaluate(async () => {
      const { setSpaceAppearancePref } = await import('/static/space/space-appearance.js');
      setSpaceAppearancePref('dark');
    });
  }

  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForTimeout(200);
  await page.click('.sp-vinyl-pod .spm-song-art-more');
  await page.waitForSelector('.spm-art-popover');
  await page.waitForTimeout(180);
  const mBox = await page.locator('.spm-art-popover').boundingBox();
  assert.ok(mBox.x >= 4 && mBox.x + mBox.width <= 386 && mBox.y >= 4 && mBox.y + mBox.height <= 840,
    `390x844 手机视口下抽屉完整落在视口内：${JSON.stringify(mBox)}`);
  await shot('05-mobile-390-drawer');
  await choice('cast').click();
  await shot('06-mobile-390-cast');
  await mode('试搭一组').click();
  await shot('06b-mobile-390-cast-trial');
  await assertCastBounds();
  assert.equal(await trialRoles.count(), 2);
  await expand('kessoku').click();
  const mobileHeart = castPage.getByRole('button', { name: '收进我的推 後藤ひとり', exact: true });
  assert.ok(await mobileHeart.evaluate((node) => Number(getComputedStyle(node).opacity) > 0), '窄屏无需悬停即可找到收藏心');
  await mobileHeart.click();
  assert.equal(await castPage.getByRole('button', { name: '从我的推移出 後藤ひとり' }).getAttribute('aria-pressed'), 'true');

  // 回归（2026-11-29 用户「图片不要先加载小图了，现在bug很多，小图不会自动变成大图」）：
  // 切曲绘时绝不把背景先换成 ?thumb=1 小图；原图未到时保持上一张清晰图，到位后直接切换为清晰原图，且提前预取邻居原图
  {
    const p = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    await p.goto(`${base}/#/space/music`, { waitUntil: 'domcontentloaded' });
    await p.waitForFunction(() => document.documentElement.dataset.spaceReady === '1');
    await p.waitForSelector('.spm-root');
    await p.evaluate(async (list) => { const mod = await import('/static/views/os-music.js'); await mod.musicPlayer.play(list, 0); await new Promise((r) => setTimeout(r, 300)); mod.musicPlayer.pause?.(); }, songs);
    await p.waitForTimeout(500);
    await p.click('.sp-vinyl-pod .spm-song-art');
    await p.waitForTimeout(700);
    const shown = () => p.getAttribute('.sp-bg-img.is-active', 'src');
    [102, 103].forEach((id) => slowFull.add(id));
    fullSizeImageHits.length = 0;
    await p.click('.sp-vinyl-pod .spm-song-art-next');
    await p.waitForTimeout(300);
    const midSrc = await shown();
    assert.ok(!String(midSrc || '').includes('thumb=1'), `绝不再先切到缩略图：${midSrc}`);
    assert.ok(fullSizeImageHits.includes('/api/atelier/images/103/image'), `下一张的原图提前取：${fullSizeImageHits}`);
    await p.waitForFunction(() => document.querySelector('.sp-bg-img.is-active')?.getAttribute('src') === '/api/atelier/images/102/image', null, { timeout: 5000 });
    await p.click('.sp-vinyl-pod .spm-song-art-next');
    await p.waitForTimeout(450);
    assert.equal(await shown(), '/api/atelier/images/103/image', '提前取好的下一张直接就是原图');
    slowFull.clear();
    await p.route('**/api/music/song-art/s1/images*', async route => {
      const all = new URL(route.request().url()).searchParams.has('include_archived');
      const images = ART_ITEMS_S1.map(item => ({...item, archived: item.image_id === 106}));
      await route.fulfill({json: {ok: true, images: all ? images : images.filter(im => !im.archived),
        archived_count: 1, cover_image_id: 101, queue: [], active_jobs: 0}});
    });
    await p.click('.sp-vinyl-pod .spm-song-art-pos');
    await p.locator('.spm-art-popover [data-more]').click();
    await p.getByRole('button', {name:'已隐藏 1', exact:true}).click();
    const viewer = p.locator('.spm-lb-quick');
    await viewer.getByRole('button', {name:'恢复', exact:true}).waitFor();
    assert.equal(await viewer.locator('.spm-lb-prev-full').getAttribute('src'), '/api/atelier/images/106/image');
    await viewer.getByRole('button', {name:/返回/}).click();
    const beforeKey = await viewer.locator('.spm-lb-prev-full').getAttribute('src');
    await viewer.getByRole('button', {name:'下一张'}).press('Enter');
    assert.notEqual(await viewer.locator('.spm-lb-prev-full').getAttribute('src'), beforeKey);
    await p.keyboard.press('Escape');
    await p.click('.sp-vinyl-pod button:has-text("曲库")');
    await p.route('**/api/music/song-art/gallery?**', route =>
      route.fulfill({status:503, json:{error:'fixture'}}), {times:1});
    await p.click('.spm-side button:has-text("曲绘画册")');
    await p.getByRole('button', {name:'重试',exact:true}).click();
    await p.locator('.spm-gal-pin').first().waitFor();
    await p.close();
  }

  // 新窗口的首单不能与第一个窗口的首单共用取消编号。
  const another = await browser.newPage({viewport: {width: 1440, height: 900}});
  await another.goto(base + '/#/space/music');
  await another.waitForSelector('.spm-root');
  await another.evaluate(async tracks => {
    const {musicPlayer} = await import('/static/views/os-music.js');
    await musicPlayer.play(tracks, 0);
    musicPlayer.pause?.();
  }, songs);
  await another.click('.sp-vinyl-pod .spm-song-art-more');
  await Promise.all([another.waitForResponse(r => new URL(r.url()).pathname === '/api/music/song-art/batch'),
    another.getByRole('button', {name: /^画 \d+ 张$/}).click()]);
  assert.ok(submittedTokens.length >= 2 && submittedTokens.every(Boolean));
  assert.equal(new Set(submittedTokens).size, submittedTokens.length);
  await another.close();

  console.log('ALL SONG ART REDESIGN HCI CHECKS PASSED');
  }
  assert.deepEqual(pageErrors, [], '所有场景均不许有页面脚本报错');
} finally {
  await browser.close();
  server.close();
}
