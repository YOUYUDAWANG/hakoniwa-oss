// 第三轮 UX 打磨：源码约定（不启浏览器）
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const read = (p) => fs.readFileSync(path.join(ROOT, p), 'utf8');

const api = read('hakoniwa/static/space/space-api.js');
assert.match(api, /unavailable:\s*true,\s*items:\s*\[\]/);
assert.doesNotMatch(api, /\/api\/search\?q=/);   // 失败时不再回落伪装

const cellar = read('hakoniwa/static/space/cellar-dialog.js');
assert.match(cellar, /got\?\.unavailable/);
assert.match(cellar, /底册暂时读不到/);

const askSrc = read('frontend/src/ask.tsx');
assert.match(askSrc, /e\.key === 'Escape' && running/);
assert.match(askSrc, /store\.stop\(\)/);
assert.match(askSrc, /停下这一轮（Esc）/);
assert.match(askSrc, /ask-hello-hint/);
assert.match(askSrc, /Esc 停[下止]/);

const askBundle = read('hakoniwa/static/agent-ui/ask.js');
// esbuild 把中文压成 \uXXXX，解开再查
const askPlain = askBundle.replace(/\\u([0-9a-fA-F]{4})/g, (_, h) => String.fromCharCode(parseInt(h, 16)));
assert.match(askPlain, /停[下止]这一轮（Esc）|Esc 停[下止]/);
assert.match(askPlain, /Esc 停[下止]/);
assert.match(askBundle, /ask-hello-hint/);

const askCss = read('hakoniwa/static/agent-ui/ask.css');
assert.match(askCss, /ask-hello-hint/);
assert.match(askCss, /data-posture=talk/);   // 构建不能冲掉壳布局

const gallery = read('hakoniwa/static/space/wallpaper-picker.js');
assert.match(gallery, /formatChord\(getBinding\('global\.search'/);
assert.match(gallery, /hk-shortcuts-change/);
assert.match(gallery, /封存底册按/);

const shortcuts = read('hakoniwa/static/space/space-shortcuts.js');
assert.match(shortcuts, /id: 'global\.cellar'/);
assert.match(shortcuts, /label: '本页搜索'/);   // 2026-11-17 起叫「本页搜索」（docs/ux-ledger.md U27）

console.log('ok ux polish r3 logic');
