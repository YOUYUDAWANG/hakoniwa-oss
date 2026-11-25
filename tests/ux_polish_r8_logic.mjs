// 第八轮 UX 打磨：源码约定（不启浏览器）
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { chooseBackStep } from '../hakoniwa/static/space/space-back.js';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const read = (p) => fs.readFileSync(path.join(ROOT, p), 'utf8');

const mailbox = read('hakoniwa/mailbox.py');
assert.match(mailbox, /AGGREGATE_SEARCH_BATCH/);
assert.match(mailbox, /search_truncated/);
assert.match(mailbox, /search_scanned/);
assert.match(mailbox, /m\.received_at < \$\{len\(args\)\}/);

const auto = read('hakoniwa/static/views/music-auto.js');
assert.match(auto, /if \(!result\) show\(null, '这会儿挑不出别的了'\)/);
assert.match(auto, /连不上 ≠ 没歌|这会儿没接上/);
assert.match(auto, /err\?\.message/);

const mv = read('hakoniwa/static/space/music-mv.js');
assert.match(mv, /不能把 409 说成「没找到 MV」|r\.detail \|\| r\.error/);
assert.match(mv, /入库服务可能没连上/);

const mailView = read('hakoniwa/static/space/mail-view.js');
assert.match(mailView, /search_truncated/);
assert.match(mailView, /更旧的还没扫到|更旧的可能还有/);

const omni = read('hakoniwa/static/space/omni-converse.js');
assert.match(omni, /Esc 停止回答/);
assert.match(omni, /if \(sending\)/);

// R5 Esc 约定仍在
const shell = read('hakoniwa/static/space/space-shell.js');
assert.match(shell, /omni\.isSending/);
assert.match(shell, /omni\.stopSending/);
assert.equal(chooseBackStep({
  stack: ['desk'], current: 'music', drawer: true, speak: true, typing: true,
}), 'drawer');

const tests = read('tests/test_mailbox.py');
assert.match(tests, /test_aggregate_search_continues_past_first_batch_and_flags_truncated/);

console.log('ok ux polish r8 logic');
