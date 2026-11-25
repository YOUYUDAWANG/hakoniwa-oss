// 第六轮 UX 打磨：源码约定（不启浏览器）
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const read = (p) => fs.readFileSync(path.join(ROOT, p), 'utf8');

// 聚合带 q：不再 `aggregate and not q` 才进本地库
const server = read('hakoniwa/server.py');
assert.match(server, /有没有搜词都走聚合本地库/);
assert.doesNotMatch(server, /if aggregate and not q\.get\("q"\):/);
assert.match(server, /q=query\)/);

const mailbox = read('hakoniwa/mailbox.py');
assert.match(mailbox, /q: str = ""/);
assert.match(mailbox, /q_clean/);
assert.match(mailbox, /effective_filt = "all" if q_clean else filt/);

// 听歌接歌：200+空+reason 照实说
const auto = read('hakoniwa/static/views/music-auto.js');
assert.match(auto, /r\.reason/);
assert.match(auto, /String\(r\.reason\)\.slice\(0, 80\)/);

// R5 Esc 停答约定仍在（不回退）
const shell = read('hakoniwa/static/space/space-shell.js');
assert.match(shell, /omni\.isSending/);
assert.match(shell, /omni\.stopSending/);

const testPy = read('tests/test_mailbox.py');
assert.match(testPy, /test_aggregate_search_stays_on_local_inbox_not_primary_listing/);

console.log('ok ux polish r6 logic');
