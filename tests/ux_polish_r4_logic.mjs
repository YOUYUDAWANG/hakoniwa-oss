// 第四轮 UX 打磨：源码约定（不启浏览器）
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const read = (p) => fs.readFileSync(path.join(ROOT, p), 'utf8');

const lyrics = read('hakoniwa/static/space/music-parts.js');
assert.match(lyrics, /歌词这会儿读不到/);
assert.match(lyrics, /failed:\s*true/);
assert.match(lyrics, /data == null && !override\?\.data/);
assert.doesNotMatch(
  lyrics.replace(/failed[\s\S]*?没找到这首的歌词/, ''),
  /data == null[\s\S]{0,200}没找到这首的歌词/,
);

const gallery = read('hakoniwa/static/space/wallpaper-picker.js');
assert.match(gallery, /相似图这会儿读不到/);
assert.match(gallery, /没找到相似的/); // 真空仍保留

const musicLib = read('hakoniwa/static/space/music-library.js');
assert.match(musicLib, /曲库这会儿搜不到|曲库搜不到/);
assert.match(musicLib, /库里没有搜到/);

const omni = read('hakoniwa/static/space/omni-converse.js');
assert.match(omni, /sp-omni-idle-hint/);
assert.match(omni, /syncIdleHint/);
assert.match(omni, /focusInput/);
assert.match(omni, /接着「\$\{chatTitle\}」/);
assert.match(omni, /prime\(\) \{ return ensureHistoryLoaded/);

const shell = read('hakoniwa/static/space/space-shell.js');
assert.match(shell, /Promise\.resolve\(primed\)\.finally\(refocus\)/);
assert.match(shell, /omni\.focusInput/);

const clearCss = read('hakoniwa/static/space/space-clear.css');
assert.match(clearCss, /\.sp-omni-idle-hint/);

const shortcuts = read('hakoniwa/static/space/space-shortcuts.js');
assert.match(shortcuts, /本页速查/);
assert.match(shortcuts, /底册速查/);
assert.match(shortcuts, /右上角放大镜也是/);
assert.match(shortcuts, /听歌 \/ 看图时「本页速查」/);
assert.match(shortcuts, /其它页面与「底册速查」相同/);

console.log('ok ux polish r4 logic');
