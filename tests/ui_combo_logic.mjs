// 能打字的下拉（static/ui/combo.js）：候选怎么排、怎么筛。只测纯函数，不启浏览器。
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
// combo.js 顶上引了页面用的 lib.js（要 document）：这里只取纯函数那一段来跑
const src = fs.readFileSync(path.join(ROOT, 'hakoniwa/static/ui/combo.js'), 'utf8');
const start = src.indexOf('export function comboRows');
const end = src.indexOf('let seq = 0;');
assert.ok(start > 0 && end > start, '找不到 comboRows');
const { comboRows } = await import(`data:text/javascript,${encodeURIComponent(src.slice(start, end))}`);

const names = ['gpt-5.5', 'claude-fable-5-2', 'grok-5', 'gpt-image-2.6'];
const values = (r) => r.rows.filter((x) => x.kind === 'item').map((x) => x.value);

// 没筛选：全列出来，「留空」那一项在最前，已选的那行打标
let r = comboRows([{ items: names }], { value: 'grok-5', emptyLabel: '用她自己的挡位' });
assert.deepEqual(values(r), ['', ...names]);
assert.equal(r.rows[0].text, '用她自己的挡位');
assert.deepEqual(r.rows.filter((x) => x.current).map((x) => x.value), ['grok-5']);

// 什么都没填：打标的是「留空」那一项
r = comboRows([{ items: names }], { value: '', emptyLabel: '未选择' });
assert.deepEqual(r.rows.filter((x) => x.current).map((x) => x.value), ['']);

// 打字就筛（不分大小写），筛的时候不摆「留空」
r = comboRows([{ items: names }], { filter: 'GPT', value: 'grok-5', emptyLabel: '未选择' });
assert.deepEqual(values(r), ['gpt-5.5', 'gpt-image-2.6']);
assert.equal(r.matched, true);

// 筛不到：没有可选的行，调用方据此提示「照你填的用」
r = comboRows([{ items: names }], { filter: 'my-own-model', value: 'my-own-model' });
assert.deepEqual(values(r), []);
assert.equal(r.matched, false);
assert.equal(r.total, 4);

// 已存的名字不在这次取到的列表里：也列出来并打标，不让它消失
r = comboRows([{ items: names }], { value: 'old-model' });
assert.deepEqual(values(r), ['old-model', ...names]);
assert.equal(r.rows[0].current, true);

// 列表还没取到
r = comboRows([], { value: '' });
assert.equal(r.total, 0);
assert.deepEqual(r.rows, []);

// 分组：两组都有东西才出组名；空组不出；重名和空白去掉
r = comboRows([{ label: '生图模型', items: ['gpt-image-2.6', ' gpt-image-2.6 ', ''] }, { label: '其他模型', items: ['gpt-5.5'] }], {});
assert.deepEqual(r.rows.map((x) => `${x.kind}:${x.text}`), ['group:生图模型', 'item:gpt-image-2.6', 'group:其他模型', 'item:gpt-5.5']);
r = comboRows([{ label: '生图模型', items: [] }, { label: '其他模型', items: ['gpt-5.5'] }], {});
assert.deepEqual(r.rows.map((x) => `${x.kind}:${x.text}`), ['item:gpt-5.5']);

// 设置页模型框都接在这个下拉上
const settings = fs.readFileSync(path.join(ROOT, 'hakoniwa/static/space/settings-models.js'), 'utf8');
for (const name of ['deepPick', 'fastPick', 'chatPick', 'reviewPick', 'songArtPick', 'imagePick']) assert.match(settings, new RegExp(`const ${name} = combo\\(`));
console.log('ui combo logic ok');
