// 第七轮 UX 打磨：源码约定（不启浏览器）
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { chooseBackStep } from '../hakoniwa/static/space/space-back.js';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const read = (p) => fs.readFileSync(path.join(ROOT, p), 'utf8');

const mailbox = read('hakoniwa/mailbox.py');
assert.match(mailbox, /AGGREGATE_SEARCH_DAYS = 400/);
assert.match(mailbox, /AGGREGATE_SEARCH_FETCH_MAX = \d+/);
assert.match(mailbox, /window_days = AGGREGATE_SEARCH_DAYS if q_clean else AGGREGATE_DAYS/);
assert.match(mailbox, /search_window_days/);

const auto = read('hakoniwa/static/views/music-auto.js');
assert.match(auto, /trigger === 'about' && r\.reason/);
assert.match(auto, /这会儿没接上，再试一次/);

const lyrics = read('hakoniwa/static/space/music-parts.js');
assert.match(lyrics, /out\?\.reason/);
assert.match(lyrics, /文字模型没开|checked:false|checked: false|!out\?\.checked/);

// R5 Esc 约定仍在
const shell = read('hakoniwa/static/space/space-shell.js');
assert.match(shell, /omni\.isSending/);
assert.match(shell, /omni\.stopSending/);
assert.equal(chooseBackStep({
  stack: ['desk'], current: 'music', drawer: true, speak: true, typing: true,
}), 'drawer');

const tests = read('tests/test_mailbox.py');
assert.match(tests, /test_aggregate_search_finds_mail_older_than_browse_window/);

console.log('ok ux polish r7 logic');
