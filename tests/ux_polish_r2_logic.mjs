// 第二轮 UX 打磨：源码约定（不启浏览器）
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const read = (p) => fs.readFileSync(path.join(ROOT, p), 'utf8');

const server = read('hakoniwa/butler_http.py');
assert.match(server, /"sampled_at": sampled/);
assert.match(server, /api_space_decide/);

const decide = read('hakoniwa/static/space/decide-sheet.js');
assert.match(decide, /formatRelativeSyncTime/);
assert.match(decide, /itemArrivedAt/);
assert.match(decide, /received_at/);
assert.doesNotMatch(decide, /sampledAt/);
assert.match(decide, /is-stale/);
assert.match(decide, /刚才没取到最新的/);

const shell = read('hakoniwa/static/space/space-shell.js');
assert.match(shell, /global\.cellar/);
assert.match(shell, /本页搜歌按/);
assert.match(shell, /本页搜图按/);

const shortcuts = read('hakoniwa/static/space/space-shortcuts.js');
assert.match(shortcuts, /id: 'global\.cellar'/);
assert.match(shortcuts, /defaultChord: 'mod\+\/'/);
assert.match(shortcuts, /label: '本页搜索'/);   // 2026-11-17 起叫「本页搜索」（docs/ux-ledger.md U27）

const draft = read('hakoniwa/static/space/conversation-draft.js');
assert.match(draft, /onStop/);
assert.match(draft, /is-stop/);
assert.match(draft, /停下这一轮/);

const omni = read('hakoniwa/static/space/omni-converse.js');
assert.match(omni, /stopCurrent/);
assert.match(omni, /\/api\/chat\/messages\/\$\{mid\}\/stop/);
assert.match(omni, /activeAssistantId/);
assert.match(omni, /onStop:/);

const icons = read('hakoniwa/static/space/space-icons.js');
assert.match(icons, /\bstop:\s*'<rect/);

console.log('ok ux polish r2 logic');
