// 整页对话：她回复里的单个换行按换行显示（frontend/src/soft-breaks.js）。
// 2026-11-16 线上：她把清单写成「两个空格 + 一项」一行一项，Markdown 把单个换行当空格，整段清单挤成一行连写。
import assert from 'node:assert/strict';
import { remarkSoftBreaks } from '../frontend/src/soft-breaks.js';

const run = (tree) => { remarkSoftBreaks()(tree); return tree; };
const show = (nodes) => nodes.map((n) => (n.type === 'text' ? n.value : n.type === 'break' ? '<br>' : `<${n.type}>`));

// 解析器给的段落：一行一项的清单在一个 text 节点里，用 \n 隔开
const para = run({ type: 'root', children: [{ type: 'paragraph', children: [
  { type: 'text', value: '我照角色曲的新规矩来：\n  作品名和角色名都写日文原名\n  前四个人的官方立绘一起当参考图  \n胶片颗粒照旧' },
] }] });
assert.deepEqual(show(para.children[0].children),
  ['我照角色曲的新规矩来：', '<br>', '作品名和角色名都写日文原名', '<br>', '前四个人的官方立绘一起当参考图', '<br>', '胶片颗粒照旧']);

// 粗体后面换行、行内代码夹在中间：只拆 text，行内代码原样
const mixed = run({ type: 'root', children: [{ type: 'paragraph', children: [
  { type: 'strong', children: [{ type: 'text', value: '粗体' }] },
  { type: 'text', value: '\n下一行 ' },
  { type: 'inlineCode', value: 'a\nb' },
  { type: 'text', value: ' 尾巴' },
] }] });
assert.deepEqual(show(mixed.children[0].children), ['<strong>', '<br>', '下一行 ', '<inlineCode>', ' 尾巴']);
assert.equal(mixed.children[0].children[3].value, 'a\nb');

// 代码块不是 text 节点：里面的换行不动
const code = run({ type: 'root', children: [{ type: 'code', lang: 'py', value: 'a = 1\nb = 2' }] });
assert.equal(code.children[0].value, 'a = 1\nb = 2');

// 没有换行的文字原样
const plain = run({ type: 'root', children: [{ type: 'paragraph', children: [{ type: 'text', value: '一句话' }] }] });
assert.deepEqual(show(plain.children[0].children), ['一句话']);

console.log('ok');
