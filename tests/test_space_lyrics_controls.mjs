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
writeFileSync(join(dir, 'stub.mjs'), `${fake}
FakeNode.prototype.removeAttribute = function(k) { delete this.attributes[k]; };
FakeNode.prototype.focus = function() {};
FakeNode.prototype.style = { setProperty() {}, removeProperty() {} };
globalThis.localStorage = { data: {}, getItem(k) { return this.data[k] || null; }, setItem(k,v) { this.data[k]=v; } };
globalThis.window = { dispatchEvent() {} };
globalThis.matchMedia = () => ({matches:true});
export { el } from '${lib}';
export const spIcon = () => new FakeNode('svg');
export const toast = () => {};
export const coverUrl = () => '';
export const mmss = () => '';
export const songTalkContext = () => ({});
export const musicAuto = {};
export const commands = [];
export const musicPlayer = { has: () => true, command: (op,args) => commands.push([op,args]) };
export const documents = new Map();
export const api = (url) => Promise.resolve(documents.get(url.split('/').pop().split('?')[0]));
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
writeFileSync(join(dir, 'parts.mjs'), src.replace(/from '[^']+'/g, (match) => match.includes('music-lyric-model') ? `from '${model}'` : "from './stub.mjs'"));
const parts = await import(pathToFileURL(join(dir, 'parts.mjs')));
const { documents, commands } = await import(pathToFileURL(join(dir, 'stub.mjs')));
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

test.after(() => rmSync(dir, {recursive:true, force:true}));
