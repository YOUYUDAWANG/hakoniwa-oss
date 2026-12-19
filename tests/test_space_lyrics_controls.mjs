import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, mkdtempSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

// 和既有歌词测试共用同一小 DOM 桩；运行真实组件，只替换播放内核、HTTP 和图标依赖。
const fixture = readFileSync(new URL('./test_music_lyrics.mjs', import.meta.url), 'utf8');
const fake = fixture.slice(fixture.indexOf('class FakeNode'), fixture.indexOf('const { createLyricsView }'));
const dir = mkdtempSync(join(tmpdir(), 'space-lyrics-'));
const lib = new URL('../hakoniwa/static/lib.js', import.meta.url).href;
const model = new URL('../hakoniwa/static/space/music-lyric-model.js', import.meta.url).href;
const overlay = new URL('../hakoniwa/static/space/overlay-primitives.js', import.meta.url).href;
writeFileSync(join(dir, 'stub.mjs'), `${fake}
FakeNode.prototype.removeAttribute = function(k) { delete this.attributes[k]; };
FakeNode.prototype.toggleAttribute = function(k, force) { const on = force === undefined ? !(k in this.attributes) : Boolean(force); if (on) this.attributes[k] = ''; else delete this.attributes[k]; return on; };
FakeNode.prototype.focus = function() {};
FakeNode.prototype.querySelectorAll = function() { return []; };
FakeNode.prototype.style = { setProperty() {}, removeProperty() {} };
globalThis.localStorage = { data: {}, getItem(k) { return this.data[k] || null; }, setItem(k,v) { this.data[k]=v; } };
const winListeners = new Map();
export const winEvents = [];
globalThis.CustomEvent = class CustomEvent { constructor(type, init = {}) { this.type = type; this.detail = init.detail; } };
globalThis.window = {
  addEventListener(type, fn) { if (!winListeners.has(type)) winListeners.set(type, []); winListeners.get(type).push(fn); },
  removeEventListener(type, fn) { winListeners.set(type, (winListeners.get(type) || []).filter((f) => f !== fn)); },
  dispatchEvent(ev) { winEvents.push(ev); for (const fn of winListeners.get(ev.type) || []) fn(ev); },
};
globalThis.matchMedia = () => ({matches:true});
export { el } from '${lib}';
export const spIcon = () => new FakeNode('svg');
export const toast = () => {};
export const coverUrl = () => '';
export const isKaraokeOrInstTrack = () => false;
export const isNonSongTrack = () => false;
export const filterPlayableList = (tracks) => tracks;
export const mmss = () => '';
export const songTalkContext = () => ({});
export const musicAuto = {};
export const musicSegment = {};
export const musicRadio = { state: () => ({ active: false }), dislikeCurrent: async () => {} };
export const commands = [];
export const musicPlayer = { has: () => true, command: (op,args) => commands.push([op,args]) };
export const documents = new Map();
export const apiCalls = [];
export const api = (url) => { apiCalls.push(url); return Promise.resolve(documents.get(url.split('/').pop().split('?')[0])); };
export const post = async () => ({});
export const reduced = () => true;
export const run = () => null;
export const slideIndicator = () => {};
export const enter = () => {};
export const leave = () => Promise.resolve(true);
export const collapse = () => Promise.resolve(true);
export const createSpringPool = () => ({ snapRow() {}, targetRow() {}, currentY: () => 0, clear() {}, cancelAll() {}, activeCount: () => 0 });
`);
const src = readFileSync(new URL('../hakoniwa/static/space/music-parts.js', import.meta.url), 'utf8');
writeFileSync(join(dir, 'parts.mjs'), src.replace(/from '[^']+'/g, (match) => match.includes('music-lyric-model') ? `from '${model}'` : match.includes('overlay-primitives') ? `from '${overlay}'` : "from './stub.mjs'"));
const parts = await import(pathToFileURL(join(dir, 'parts.mjs')));
const { documents, commands, apiCalls, winEvents } = await import(pathToFileURL(join(dir, 'stub.mjs')));
const walk = (node) => [node, ...node.children.flatMap(walk)];
const button = (view, text) => walk(view.root).find(n => n.tagName === 'BUTTON' && n.textContent === text);
const synced = {synced:true, lines:[{t:0,text:'第一句'}, {t:10000,text:'第二句'}, {t:20000,text:'第三句'}]};

test('主歌词就地粗调、细调、按歌保存和复位；点歌词用校准后的时间', async () => {
  documents.set('a', synced); documents.set('b', synced);
  const v = parts.createLyrics();
  await v.setSong({id:'a'}); v.sync(5, true, false);
  button(v, '校准').click();
  assert.equal(v.isCalibrating(), true);
  v.root.dispatch('keydown', {key:'Escape',stopPropagation(){}});
  assert.equal(v.isCalibrating(), false);
  button(v, '校准').click();
  button(v, '提前 5 秒').click(); button(v, '提前 0.5 秒').click();
  assert.equal(parts.lyricOffset('a'), 5500);
  button(v, '第二句').click();
  assert.deepEqual(commands.pop(), ['seek', {seconds:4.5}]);
  button(v, '延后 0.5 秒').click();
  assert.equal(parts.lyricOffset('a'), 5000);
  await v.setSong({id:'b'});
  assert.equal(v.isCalibrating(), false);
  assert.equal(parts.lyricOffset('b'), 0);
  await v.setSong({id:'a'});
  assert.equal(parts.lyricOffset('a'), 5000);
  button(v, '复位').click(); assert.equal(parts.lyricOffset('a'), 0);
  parts.setLyricOffset('a', -5000); button(v, '第二句').click();
  assert.deepEqual(commands.pop(), ['seek', {seconds:15}]);
});

test('无时间轴不提供校准；切歌加载中立即清掉上一首词', async () => {
  documents.set('plain', {synced:false, lines:[{t:null,text:'纯文本'}]});
  const v = parts.createLyrics(); await v.setSong({id:'a'});
  await v.setSong({id:'plain'});
  assert.equal(v.isSynced(), false); assert.equal(button(v,'校准').hidden, true);
  let resolve; documents.set('slow', new Promise(r => { resolve=r; }));
  const pending = v.setSong({id:'slow'});
  assert.equal(walk(v.root).some(n => n.textContent === '纯文本'), false);
  await v.setSong({id:'b'}); resolve({synced:true,lines:[{t:0,text:'晚到的旧歌'}]}); await pending;
  assert.equal(walk(v.root).some(n => n.textContent === '晚到的旧歌'), false);
});

test('隐藏响应不留词行、校准或自动重找入口，保留恢复', async () => {
  documents.set('hidden', {hidden:true, synced:false, lines:[]});
  const v = parts.createLyrics(); await v.setSong({id:'hidden'});
  assert.equal(v.isSynced(),false);
  assert.equal(button(v,'恢复歌词').hidden,false);
  assert.equal(button(v,'歌词选项').hidden,true);
  assert.equal(button(v,'校准').hidden,true);
  assert.equal(walk(v.root).filter(n=>n.classList.contains('sp-lyric-row')).length,0);
});

test('手动滚轮进入浏览态露出「回到当前句」胶囊，点一下或点歌词立即归位并乐观聚焦', async () => {
  documents.set('browse', synced);
  const v = parts.createLyrics();
  await v.setSong({ id: 'browse' });
  v.sync(0.5, true, true);
  const scroller = walk(v.root).find(n => n.classList.contains('sp-lyrics-scroller'));
  const pill = button(v, '回到当前句');
  assert.equal(pill.hidden, true);
  scroller.dispatch('wheel', {});
  assert.equal(scroller.classList.contains('is-browsing'), true);
  assert.equal(pill.hidden, false);
  pill.click();
  assert.equal(scroller.classList.contains('is-browsing'), false);
  // 再次滚轮进入浏览后，点第三句歌词应不等播放器回调立即把第三句标成 is-current 并退出浏览态
  scroller.dispatch('wheel', {});
  assert.equal(scroller.classList.contains('is-browsing'), true);
  button(v, '第三句').click();
  assert.equal(scroller.classList.contains('is-browsing'), false);
  const cur = walk(v.root).find(n => n.classList.contains('is-current'));
  assert.ok(cur && cur.textContent.includes('第三句'), '点击歌词当帧立即乐观高亮当前句');
});

test('收到 music_lyrics 的 resource-changed 时立即失效 5 分钟缓存、原地热更新歌词并通知顶栏/浮层', async () => {
  documents.set('live-song', { synced: false, cid: 'old-cid', lines: [{ t: null, text: '作词：小濑村晶' }] });
  const v = parts.createLyrics();
  await v.setSong({ id: 'live-song', title: 'はじまりの記憶' });
  assert.equal(v.isSynced(), false);
  assert.equal(walk(v.root).some((n) => n.textContent.includes('作词：小濑村晶')), true);

  // 服务端写入了新的同步歌词并通过 SSE 推送 resource_changed
  documents.set('live-song', {
    synced: true,
    cid: 'new-cid',
    lines: [{ t: 33340, text: '風なびく黄金の羽' }, { t: 38770, text: '軽やかに躍る樣' }],
  });
  winEvents.length = 0;
  const callsBefore = apiCalls.length;
  window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed', {
    detail: { collection: 'music_lyrics', song_id: 'live-song', source: 'nijika', cid: 'new-cid', hidden: false },
  }));
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(apiCalls.length, callsBefore + 1, '应失效旧缓存并重新拉取一次歌词');
  assert.equal(v.isSynced(), true);
  assert.equal(walk(v.root).some((n) => n.textContent.includes('風なびく黄金の羽')), true);
  assert.equal(winEvents.some((e) => e.type === 'hk-lyrics-change' && e.detail?.id === 'live-song'), true, '应派发 hk-lyrics-change 通知顶栏与迷你浮层');

  // 同 cid 重复回声不重复请求
  const callsAfter = apiCalls.length;
  window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed', {
    detail: { collection: 'music_lyrics', song_id: 'live-song', source: 'nijika', cid: 'new-cid', hidden: false },
  }));
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(apiCalls.length, callsAfter, '已命中同 cid 时不应重复请求');
  v.dispose();
});

test('没歌词和纯音乐直接不显示歌词或歌曲卡；纯音乐连歌词工具条一并收起', async () => {
  documents.set('no-lyrics', { synced: false, lines: [], note: '' });
  documents.set('inst-placeholder', { synced: true, lines: [{ t: 0, text: '作曲：小瀬村晶' }, { t: 2000, text: '纯音乐，请欣赏' }], note: '' });
  documents.set('inst-note', { synced: false, lines: [], note: '纯音乐，无歌词' });
  const v = parts.createLyrics();
  const scroller = walk(v.root).find((n) => n.classList.contains('sp-lyrics-scroller'));
  const tools = walk(v.root).find((n) => n.classList.contains('spm-lyric-tools'));

  await v.setSong({ id: 'no-lyrics', title: '未知插曲', artist: '某人' });
  assert.equal(scroller.children.length, 0, '没歌词时不渲染歌曲卡或「没找到」');
  assert.equal(v.root.attributes['data-empty'], '', '无歌词标记 data-empty');

  await v.setSong({ id: 'inst-placeholder', title: '夕焼けピアノ', artist: 'OST' });
  assert.equal(scroller.children.length, 0, '只有署名和「纯音乐，请欣赏」占位词时不显示歌词');
  assert.equal(tools.hidden, true, '纯音乐不露出歌词工具条');

  await v.setSong({ id: 'inst-note', title: 'Opening', artist: 'OST' });
  assert.equal(scroller.children.length, 0, '纯音乐说明时不显示歌词');
  assert.equal(tools.hidden, true, '纯音乐说明时收起歌词工具条');
  v.dispose();
});

test('支持 0.1 秒精调、本机全局提前量、服务端自动对齐展示与 SSE 热更新', async () => {
  documents.set('auto-song', {
    synced: true,
    cid: 'auto-cid',
    offset_ms: 600,
    offset_source: 'auto',
    offset_confidence: 0.92,
    lines: [{ t: 1000, text: '第一句' }, { t: 10000, text: '第二句' }],
  });
  const v = parts.createLyrics();
  await v.setSong({ id: 'auto-song' });
  v.sync(2, true, false);
  assert.equal(parts.lyricOffset('auto-song'), 600, '读取服务端自动对齐偏移');
  button(v, '校准').click();
  const statusEl = walk(v.root).find((n) => n.attributes?.role === 'status' && n.classList.contains('spm-offset-value'));
  assert.equal(statusEl.textContent, '自动校准：提前 0.6 秒');

  const pushAuto = (cid, offset_ms) => window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed', {
    detail: { collection: 'music_lyrics_offset', song_id: 'auto-song', offset_ms, offset_source: 'auto', cid },
  }));
  pushAuto('previous-version', -8000);
  assert.equal(parts.lyricOffset('auto-song'), 600);
  pushAuto('auto-cid', 300);
  assert.equal(parts.lyricOffset('auto-song'), 300);
  pushAuto('auto-cid', 600);
  // 0.1 秒精调与本机全局提前量叠加
  button(v, '提前 0.1 秒').click();
  assert.equal(parts.lyricOffset('auto-song'), 700);
  button(v, '全局提前 0.1 秒').click();
  button(v, '全局提前 0.1 秒').click();
  assert.equal(parts.globalLyricOffset(), 200);
  assert.equal(parts.effectiveLyricOffset('auto-song'), 900);
  button(v, '第二句').click();
  assert.deepEqual(commands.pop(), ['seek', { seconds: 9.1 }], '点歌词应扣除单曲+全局偏移');

  pushAuto('auto-cid', -300);
  assert.equal(parts.lyricOffset('auto-song'), 700, '迟到的自动校准不能覆盖人工调整');
  // 另一台设备上的人工校准仍会同步
  window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed', {
    detail: { collection: 'music_lyrics_offset', song_id: 'auto-song', offset_ms: -300, offset_source: 'user', cid: 'auto-cid' },
  }));
  assert.equal(parts.lyricOffset('auto-song'), -300);
  assert.equal(parts.effectiveLyricOffset('auto-song'), -100);
  button(v, '归零').click();
  assert.equal(parts.globalLyricOffset(), 0);
  v.dispose();
});

test('异步加载歌词返回后立即按服务端 offset_ms 重算当前句（消除首帧漏偏移竞态）', async () => {
  documents.set('race-offset-song', {
    synced: true,
    cid: 'race-cid',
    offset_ms: 800,
    offset_source: 'auto',
    offset_confidence: 0.9,
    lines: [{ t: 0, text: '第一句' }, { t: 10000, text: '第二句' }],
  });
  const states = [];
  const v = parts.createLyrics({ onStateChange: (s) => states.push(s) });
  // 真实播放启动顺序：先 sync(9.5s) 再等待 fetchLyrics 返回 offset_ms=+800ms（9.5s + 0.8s = 10.3s 应立即命中第二句）
  v.sync(9.5, true, false);
  await v.setSong({ id: 'race-offset-song' });
  const last = states.at(-1);
  assert.equal(last.active, 1, `异步取回 +800ms 偏移后应立即对齐到第二句：${JSON.stringify(last)}`);
  v.dispose();
});

test.after(() => rmSync(dir, {recursive:true, force:true}));
