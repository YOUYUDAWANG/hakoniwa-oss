// 快捷键：源码与纯函数约定（不启浏览器）
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const src = fs.readFileSync(path.join(ROOT, 'hakoniwa/static/space/space-shortcuts.js'), 'utf8');
assert.match(src, /想要有一个快捷键的设置功能/);
assert.match(src, /posture\.mail/);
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

console.log('ok space shortcuts logic');
