// 第五轮 UX 打磨：源码约定（不启浏览器）
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { chooseBackStep } from '../hakoniwa/static/space/space-back.js';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const read = (p) => fs.readFileSync(path.join(ROOT, p), 'utf8');

// Esc：回答中优先于收抽屉（壳 capture 会先碰到 drawer/speak）
const shell = read('hakoniwa/static/space/space-shell.js');
assert.match(shell, /omni\.isSending/);
assert.match(shell, /omni\.stopSending/);
assert.match(shell, /step === 'drawer' \|\| step === 'speak'/);

const omni = read('hakoniwa/static/space/omni-converse.js');
assert.match(omni, /isSending\(\)/);
assert.match(omni, /stopSending\(\)/);
assert.match(omni, /sp-omni-idle-hint/);

// 说话栏开着时 Esc 仍收栏（哪怕焦点在输入框）
assert.equal(chooseBackStep({
  stack: ['desk'], current: 'music', speak: true, typing: true, musicLayer: true,
}), 'speak');
assert.equal(chooseBackStep({
  stack: ['desk'], current: 'music', drawer: true, speak: true, typing: true,
}), 'drawer');

// 邮件：软失败（error + 空列表）不写成「没搜到」
const mailSpace = read('hakoniwa/static/space/mail-view.js');
assert.match(mailSpace, /信搜不到：\$\{trouble\}/);
assert.match(mailSpace, /没搜到和「\$\{query\}」有关的信/);
assert.doesNotMatch(mailSpace, /query\s*\?\s*'没搜到。'/);

const mailClassic = read('hakoniwa/static/views/mailbox.js');
assert.match(mailClassic, /信搜不到：\$\{box\.error\}/);
assert.match(mailClassic, /box\.error \|\| box\.needs_reauth \? null/);
assert.match(mailClassic, /没搜到和「\$\{q\}」有关的信/);

// 听歌搜框角标跟快捷键设置
const musicLib = read('hakoniwa/static/space/music-library.js');
assert.match(musicLib, /spm-search-kbd/);
assert.match(musicLib, /hk-shortcuts-change/);
assert.match(musicLib, /getBinding\('global\.search'/);
assert.match(musicLib, /dispose\(\)/);

const musicStage = read('hakoniwa/static/space/music-stage-view.js');
assert.match(musicStage, /library\.dispose/);

const musicCss = read('hakoniwa/static/space/space-music.css');
assert.match(musicCss, /\.spm-search-kbd/);

console.log('ok ux polish r5 logic');
