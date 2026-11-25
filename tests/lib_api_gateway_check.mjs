// lib.js 的 api()：部署重启那一两秒 Cloudflare 替箱庭回 502/52x（正文英文）。由 tests/test_lib_api.py 调用。
// 起因（2026-11-15 体验审查）：日历页把「The origin web server returned an invalid or incomplete response to Cloudflare…」
// 原样弹成红条，日历空着。读数据要悄悄重试；写数据不重试（免得记两遍）；最后给人话，不给英文原文。
import assert from 'node:assert/strict';
import { api, GATEWAY_WORDS } from '../hakoniwa/static/lib.js';

globalThis.setTimeout = (f) => { f(); return 0; };   // 不真等
const cf = { status: 502, json: async () => ({ title: 'Error 502: Bad gateway', detail: 'The origin web server returned an invalid or incomplete response to Cloudflare.' }) };
const ok = (body) => ({ status: 200, ok: true, json: async () => body });
const queue = (list) => { const calls = []; globalThis.fetch = async (path, opts) => { calls.push(opts?.method || 'GET'); const r = list.shift(); if (r instanceof Error) throw r; return { ok: r.status < 400, ...r }; }; return calls; };

// 1. GET 撞上两次网关错误，第三次好了：拿到数据，不报错
let calls = queue([cf, cf, ok({ days: 3 })]);
assert.deepEqual(await api('/api/calendar'), { days: 3 });
assert.equal(calls.length, 3);

// 2. 连接直接被掐断（fetch 抛 TypeError）也算，重试
calls = queue([new TypeError('Failed to fetch'), ok({ fine: true })]);
assert.deepEqual(await api('/api/today'), { fine: true });

// 3. 一直不好：报中文，不带英文原文
calls = queue([cf, cf, cf, cf, cf, cf]);
await assert.rejects(api('/api/calendar'), (e) => e.message === GATEWAY_WORDS && e.gateway === true && !/Cloudflare|origin/i.test(e.message));
assert.equal(calls.length, 5);   // 第一次 + 重试四次

// 4. 写的请求不重试，只换成人话
calls = queue([cf, ok({})]);
await assert.rejects(api('/api/butler/run', { method: 'POST', body: '{}' }), (e) => e.message === GATEWAY_WORDS);
assert.equal(calls.length, 1);

// 5. 箱庭自己回的 502（带 error 字段）照原样报，不重试
calls = queue([{ status: 502, json: async () => ({ error: 'music', detail: '这首放不了（HTTP 404）' }) }, ok({})]);
await assert.rejects(api('/api/music/x'), (e) => e.message === '这首放不了（HTTP 404）' && !e.gateway);
assert.equal(calls.length, 1);

console.log('lib api gateway ok');
