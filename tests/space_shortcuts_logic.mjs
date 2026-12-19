// 快捷键：源码与纯函数约定（不启浏览器）
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const src = fs.readFileSync(path.join(ROOT, 'hakoniwa/static/space/space-shortcuts.js'), 'utf8');
assert.match(src, /想要有一个快捷键的设置功能/);
assert.match(src, /global\.chat/);
assert.match(src, /id: 'global\.cellar'/);
assert.match(src, /defaultChord: 'mod\+\/'/);
assert.match(src, /id: 'global\.back'/);
assert.match(src, /回到上一层/);
assert.match(src, /label: '回到上一层'/);
assert.match(src, /defaultChord: 'Escape'/);
assert.match(src, /chord === 'Escape'\) return 'Esc'/);
assert.match(src, /hk\.space\.shortcuts\.v1/);
assert.match(src, /renderShortcutsPanel/);

const settings = fs.readFileSync(path.join(ROOT, 'hakoniwa/static/space/space-settings.js'), 'utf8');
assert.match(settings, /renderShortcutsPanel/);
assert.match(settings, /key: 'shortcuts'/);

const shell = fs.readFileSync(path.join(ROOT, 'hakoniwa/static/space/space-shell.js'), 'utf8');
assert.match(shell, /postureChord/);
assert.match(shell, /hk-shortcuts-change/);
assert.match(shell, /eventMatchesChord/);
assert.match(shell, /getBinding\('global\.cellar'/);
assert.match(shell, /hk-music-search/);
assert.match(shell, /getBinding\('global\.back'\)/);
assert.match(shell, /chooseBackStep/);
assert.match(shell, /dismissBackLayer/);
// 打字 / IME 时快捷键让路，且须在 ⌘K、数字切页之前
assert.match(shell, /keysShouldYieldToTyping/);
{
  const onKey = shell.split('const onKeyDown = (e) => {', 1)[1] || shell.split('const onKeyDown = (e) => {')[1];
  const body = onKey.split('\n  };', 1)[0];
  const yieldAt = body.indexOf('keysShouldYieldToTyping(e)');
  const chatAt = body.indexOf("getBinding('global.chat')");
  const postureAt = body.indexOf('switchPosture(byKey[0])');
  assert.ok(yieldAt >= 0 && chatAt > yieldAt && postureAt > yieldAt, 'typing yield before chat/posture shortcuts');
}

const css = fs.readFileSync(path.join(ROOT, 'hakoniwa/static/space/space-settings.css'), 'utf8');
assert.match(css, /\.sp-hk-panel/);
assert.match(css, /\.sp-hk-chord/);

function formatChord(chord, isMac = true) {
  if (chord == null || chord === '') return '未设置';
  if (chord === ' ') return '空格';
  if (chord === 'ArrowLeft') return '←';
  if (chord === 'ArrowRight') return '→';
  if (chord.startsWith('mod+')) {
    const key = chord.slice(4);
    const shown = key.length === 1 ? key.toUpperCase() : key;
    return `${isMac ? '⌘' : 'Ctrl+'}${shown}`;
  }
  if (chord.length === 1 && /[a-z]/i.test(chord)) return chord.toUpperCase();
  return chord;
}

assert.equal(formatChord('mod+k'), '⌘K');
assert.equal(formatChord('mod+k', false), 'Ctrl+K');
assert.equal(formatChord(' '), '空格');
assert.equal(formatChord(''), '未设置');
assert.equal(formatChord('1'), '1');

function chordFromEvent(e) {
  if (!e || e.key === 'Escape') return null;
  if (e.key === 'Meta' || e.key === 'Control' || e.key === 'Alt' || e.key === 'Shift') return null;
  if (e.metaKey || e.ctrlKey) {
    const k = String(e.key || '').toLowerCase();
    if (!k || k === 'meta' || k === 'control') return null;
    return `mod+${k}`;
  }
  if (e.altKey) return null;
  if (e.key === ' ') return ' ';
  if (e.key.length === 1) return e.key.toLowerCase();
  return e.key;
}

assert.equal(chordFromEvent({ key: 'k', metaKey: true }), 'mod+k');
assert.equal(chordFromEvent({ key: 'Escape' }), null);
assert.equal(chordFromEvent({ key: 'M' }), 'm');
assert.equal(chordFromEvent({ key: 'ArrowRight' }), 'ArrowRight');

// 快捷键温润圆木音效（space-sfx.js）：默认开启、立体声预渲染无 NaN/削波、放歌时自动降音量、开关可关停
{
  const store = new Map();
  globalThis.localStorage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
  };
  const played = [];
  class FakeAudioContext {
    constructor() { this.sampleRate = 48000; this.state = 'running'; this.destination = {}; }
    resume() { return Promise.resolve(); }
    createBuffer(ch, len, sr) {
      const data = Array.from({ length: ch }, () => new Float32Array(len));
      return { numberOfChannels: ch, length: len, sampleRate: sr, getChannelData: (i) => data[i] };
    }
    createGain() { return { gain: { value: 1 }, connect() {} }; }
    createBufferSource() {
      const node = { buffer: null, _gain: null, connect(g) { this._gain = g; }, start() { played.push({ buf: this.buffer, gain: this._gain.gain.value }); } };
      return node;
    }
  }
  globalThis.window = { AudioContext: FakeAudioContext };
  globalThis.document = { querySelectorAll: () => [] };
  const origNav = globalThis.navigator;
  Object.defineProperty(globalThis, 'navigator', { configurable: true, value: { mediaSession: { playbackState: 'paused' } } });

  const sfx = await import('../hakoniwa/static/space/space-sfx.js');
  assert.equal(sfx.isShortcutSfxEnabled(), true);
  assert.equal(sfx.playShortcutSfx('tab', { index: 2, force: true }), true);
  assert.equal(sfx.playShortcutSfx('back', { force: true }), true);
  assert.equal(sfx.playShortcutSfx('open', { force: true }), true);
  assert.equal(sfx.playShortcutSfx('tap', { force: true }), true);
  assert.equal(played.length, 4);
  for (const item of played) {
    assert.equal(item.buf.numberOfChannels, 2);
    assert.equal(item.gain, 1.0);
    let peak = 0;
    for (let c = 0; c < 2; c += 1) {
      const arr = item.buf.getChannelData(c);
      for (let i = 0; i < arr.length; i += 1) {
        assert.equal(Number.isFinite(arr[i]), true);
        if (Math.abs(arr[i]) > peak) peak = Math.abs(arr[i]);
      }
    }
    assert.ok(peak > 0.2 && peak <= 0.26, `unexpected sfx peak=${peak}`);
  }

  const { NAV_POSTURES } = await import('../hakoniwa/static/space/space-postures.js');
  const { getBinding } = await import('../hakoniwa/static/space/space-shortcuts.js');
  assert.equal(getBinding('posture.projects'), '6');
  assert.equal(getBinding('posture.atelier'), '8');
  assert.equal(getBinding('posture.fleet'), '9');
  assert.equal(getBinding('posture.growth'), '');
  assert.equal(getBinding('posture.mail'), '');
  store.set('hk.space.shortcuts.v1', JSON.stringify({ 'posture.fleet': '6', 'posture.atelier': 'b' }));
  assert.equal(getBinding('posture.fleet'), '6');
  assert.equal(getBinding('posture.projects'), '');
  assert.equal(getBinding('posture.atelier'), 'b');
  store.delete('hk.space.shortcuts.v1');
  assert.equal(getBinding('posture.projects'), '6');
  assert.equal(getBinding('posture.atelier'), '8');
  assert.equal(getBinding('posture.fleet'), '9');
  const pageCount = NAV_POSTURES.length;
  const sfxSource = fs.readFileSync(path.join(ROOT, 'hakoniwa/static/space/space-sfx.js'), 'utf8');
  const noteCount = sfxSource.match(/const NOTES = \[([^\]]+)\]/)[1].split(',').filter((note) => note.trim()).length;
  const playTab = (index) => {
    assert.equal(sfx.playShortcutSfx('tab', { index, force: true }), true);
    return played.at(-1).buf;
  };
  const pageBuffers = Array.from({ length: pageCount }, (_, index) => playTab(index));
  assert.equal(new Set(pageBuffers).size, pageCount, '每个顶栏页面有自己的音效缓冲');
  for (const [index, buffer] of pageBuffers.entries()) {
    assert.equal(playTab(index), buffer, '同一页面重复切入复用同一份缓冲');
  }
  assert.equal(playTab(-1), pageBuffers[0], '负序号用最低音');
  assert.equal(playTab(noteCount), playTab(noteCount - 1), '超过音高表的序号用最高音');

  // 放歌时自动柔化一档
  globalThis.navigator.mediaSession.playbackState = 'playing';
  assert.equal(sfx.playShortcutSfx('tab', { index: 1, force: true }), true);
  assert.equal(played[played.length - 1].gain, 0.58);

  // 关闭后不再出声
  sfx.setShortcutSfxEnabled(false);
  assert.equal(sfx.isShortcutSfxEnabled(), false);
  assert.equal(sfx.playShortcutSfx('tab', { index: 0 }), false);

  // Mac 外壳提供原生低延迟通道时优先走原生桥，不再经过 WebAudio
  sfx.setShortcutSfxEnabled(true);
  const nativeCalls = [];
  globalThis.window.__hkShell = { playSfx: (kind, index, duck) => nativeCalls.push({ kind, index, duck }) };
  const webBefore = played.length;
  assert.equal(sfx.playShortcutSfx('tab', { index: 3, force: true }), true);
  assert.equal(played.length, webBefore, '有原生外壳音效通道时不该走 WebAudio');
  assert.deepEqual(nativeCalls, [{ kind: 'tab', index: 3, duck: true }]);

  Object.defineProperty(globalThis, 'navigator', { configurable: true, value: origNav });
}

console.log('ok space shortcuts logic');
