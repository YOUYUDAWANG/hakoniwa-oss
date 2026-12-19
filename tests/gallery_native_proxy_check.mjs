// 原生看图的网页代理：快照、版本号、指令往返、挂壁纸。纯 node，不开浏览器。
import assert from 'node:assert/strict';
import { nativeGalleryOn, createNativeGalleryProxy } from '../hakoniwa/static/space/gallery-native-proxy.js';

function fakeWindow({ shell = true, on = true } = {}) {
  const sent = [];
  const win = {
    __hkShell: shell ? { gallery: 1 } : undefined,
    __hkShellState: { gallery: on },
    webkit: { messageHandlers: { hkShell: { postMessage: (m) => sent.push(m) } } },
  };
  return { win, sent };
}

// 只有外壳带原生看图、而且开关开着才算
assert.equal(nativeGalleryOn(fakeWindow().win), true);
assert.equal(nativeGalleryOn(fakeWindow({ on: false }).win), false);
assert.equal(nativeGalleryOn(fakeWindow({ shell: false }).win), false);
assert.equal(nativeGalleryOn({}), false);

const { win, sent } = fakeWindow();
const seen = { presence: [], revisions: 0, picked: [], remembered: [], notes: [] };
const proxy = createNativeGalleryProxy({
  win,
  makeRoot: () => ({ classList: { add() {} } }),
  onPresenceChange: (i) => seen.presence.push(i.label),
  onRevision: () => { seen.revisions += 1; },
  onPick: (src) => seen.picked.push(src),
  rememberWallpaper: (src) => seen.remembered.push(src),
  notify: (t) => seen.notes.push(t),
});

// 进这一页：叫外壳打开，并上报「看图」
proxy.reveal();
assert.deepEqual(sent[0], { gallery: { action: 'open' } });
assert.deepEqual(seen.presence, ['看图']);
assert.equal(proxy.snapshot().surface, 'gallery');
assert.equal(proxy.snapshot().revision, 0);

// 外壳报上来他在看哪张：快照跟着变、版本号加一、所在页面更新
win.__hkGalleryNative({ type: 'state', label: '看图 · 某张图', state: { viewing: true, index: 3, item_id: '123', name: '某张图', source: 'pixiv', columns: 5, faved: false } });
const snap = proxy.snapshot();
assert.equal(snap.revision, 1);
assert.equal(snap.viewing, true);
assert.equal(snap.item_id, '123');
assert.equal(snap.index, 3);
assert.equal(seen.revisions, 1);
assert.deepEqual(seen.presence, ['看图', '看图 · 某张图']);

// 她按旧版本号下的指令作废，不转给外壳
const before = sent.length;
const stale = await proxy.command('next', {}, { expectedRevision: 0 });
assert.equal(stale.ok, false);
assert.equal(stale.reason, 'superseded');
assert.equal(sent.length, before);

// 版本号对得上：转给外壳，等回执
const pending = proxy.command('next', {}, { expectedRevision: 1 });
const out = sent[sent.length - 1].gallery;
assert.equal(out.action, 'command');
assert.equal(out.name, 'next');
win.__hkGalleryNative({ type: 'result', id: out.id, ok: true });
const done = await pending;
assert.equal(done.ok, true);

// 外壳说没做成：原因带回去
const failing = proxy.command('open', { item_id: '999' });
const out2 = sent[sent.length - 1].gallery;
win.__hkGalleryNative({ type: 'result', id: out2.id, ok: false, reason: '当前网格里没有这张' });
const failed = await failing;
assert.equal(failed.ok, false);
assert.equal(failed.reason, '当前网格里没有这张');

// 外壳里点「设成壁纸」：和网页版一样记住并换上
win.__hkGalleryNative({ type: 'wallpaper', src: '/static/nijika/x.webp' });
assert.deepEqual(seen.picked, ['/static/nijika/x.webp']);
assert.deepEqual(seen.remembered, ['/static/nijika/x.webp']);
assert.deepEqual(seen.notes, ['已用作背景']);

// 切走这一页：conceal 通知外壳收起并停止上报所在页面
proxy.conceal();
assert.deepEqual(sent[sent.length - 1], { gallery: { action: 'close' } });
win.__hkGalleryNative({ type: 'state', label: '看图', state: {} });
assert.equal(seen.presence.length, 2);

// 离开这一页：叫外壳收起；之后的状态不再上报所在页面
proxy.destroy();
assert.deepEqual(sent[sent.length - 1], { gallery: { action: 'close' } });
win.__hkGalleryNative({ type: 'state', label: '看图', state: {} });
assert.equal(seen.presence.length, 2);

// 外壳没回执：到点算没做成，不声称执行了
const { win: win2 } = fakeWindow();
const quiet = createNativeGalleryProxy({ win: win2, makeRoot: () => ({ classList: { add() {} } }) });
const t0 = Date.now();
const timedOut = await quiet.command('next');
assert.equal(timedOut.ok, false);
assert.equal(timedOut.reason, '外壳没有回应');
assert.ok(Date.now() - t0 >= 3500);

console.log('ok');
