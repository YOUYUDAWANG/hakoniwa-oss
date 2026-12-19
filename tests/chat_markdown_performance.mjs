import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { renderChatBody } from '../hakoniwa/static/views/chat-core.js';
import { marked } from '../hakoniwa/static/vendor/marked.esm.js';

function askPreprocessor() {
  // 直接执行 TSX 里传给 Markdown 组件的预处理函数，隔离与本回归无关的图片改写。
  const source = readFileSync(new URL('../frontend/src/ask-markdown.tsx', import.meta.url), 'utf8');
  const definition = source.match(/^const preprocessMarkdown = [\s\S]*?;\n\n/m)?.[0];
  assert.ok(definition, '找不到整页对话的 Markdown 预处理函数');
  return new Function('normalizeOwnMediaMarkdown', `${definition.replace('(text: string)', '(text)')}return preprocessMarkdown;`)(text => text);
}

function bubblePreprocessor() {
  // 从真实气泡渲染入口取出传给 marked 的文本，无须浏览器或完整 DOM。
  globalThis.document = { createElement: () => ({ append() {} }), createTextNode: text => text };
  let cleaned;
  marked.parse = text => { cleaned = text; return ''; };
  return text => { renderChatBody(text); return cleaned; };
}

const entry = process.argv[2];
assert.ok(entry === 'ask' || entry === 'bubble');
const preprocess = entry === 'ask' ? askPreprocessor() : bubblePreprocessor();
const url = `https://example.com/${'a'.repeat(512)}(v2)`;
const complete = `[资料](${url}) 后面还有字`;
const unfinished = `[去看看](hakoniwa://space/cinema?bring=${'b'.repeat(512)}(2025)`;
const deepLink = '[去看看](hakoniwa://space/cinema?bring=作品%20(2025)) 后面还有字';
const scheme = entry === 'ask' ? 'hakoniwa://' : '#hk-deep:';

const start = performance.now();
assert.equal(preprocess(complete), complete);
assert.equal(preprocess(unfinished), entry === 'ask' ? '去看看' : unfinished);
assert.equal(preprocess(deepLink), `[去看看](${scheme}space/cinema?bring=%E4%BD%9C%E5%93%81%20%282025%29) 后面还有字`);
const elapsed = performance.now() - start;
assert.ok(elapsed < 500, `${entry} Markdown 预处理耗时 ${elapsed.toFixed(1)} ms`);
console.log(`${entry}: ${elapsed.toFixed(2)} ms`);
