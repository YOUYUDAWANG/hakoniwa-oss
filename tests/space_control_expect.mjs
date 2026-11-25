#!/usr/bin/env node
/**
 * 期望 vs 实际：模拟页面 controller + 助手指令路径（不占线上 Hermes、不起浏览器）。
 * 用法：node tests/space_control_expect.mjs
 */
import assert from 'node:assert/strict';

function mockGallery() {
  let revision = 0;
  let viewing = false;
  let index = 0;
  const items = ['a', 'b', 'c'];
  const bump = () => { revision += 1; };
  const snapshot = () => ({ revision, surface: 'gallery', viewing, index, item_id: items[index], name: items[index] });
  return {
    snapshot,
    invalidate: bump,
    async command(action, args = {}, opts = {}) {
      if (opts.expectedRevision != null && opts.expectedRevision !== revision) {
        return { ok: false, reason: 'superseded', state: snapshot() };
      }
      if (action === 'open') {
        index = Number.isInteger(args.index) ? args.index : items.indexOf(args.item_id);
        if (index < 0) return { ok: false, reason: '没有这张', state: snapshot() };
        viewing = true; bump();
      } else if (action === 'next') {
        if (!viewing) { viewing = true; index = 0; }
        else index = (index + 1) % items.length;
        bump();
      } else if (action === 'previous') {
        if (!viewing) { viewing = true; index = 0; }
        else index = (index - 1 + items.length) % items.length;
        bump();
      } else if (action === 'close') {
        if (viewing) { viewing = false; bump(); }
      } else {
        return { ok: false, reason: `不支持 ${action}`, state: snapshot() };
      }
      return { ok: true, state: snapshot() };
    },
  };
}

function mockCinema() {
  let revision = 0;
  let playing = false;
  let paused = false;
  let id = '';
  let pos = 0;
  let sub = 0;
  let audio = 0;
  const bump = () => { revision += 1; };
  const snapshot = () => ({
    revision, surface: 'cinema', playing, paused, item_id: id, title: id, pos, sub, audio,
  });
  return {
    snapshot,
    invalidate: bump,
    async command(action, args = {}, opts = {}) {
      if (opts.expectedRevision != null && opts.expectedRevision !== revision) {
        return { ok: false, reason: 'superseded', state: snapshot() };
      }
      if (action === 'open' || action === 'play') {
        id = String(args.item_id || '');
        if (!id) return { ok: false, reason: '要说放哪一集', state: snapshot() };
        playing = true; paused = false; pos = 0; bump();
      } else if (action === 'pause') {
        if (!playing) return { ok: false, reason: '没在放', state: snapshot() };
        if (!paused) { paused = true; bump(); }
      } else if (action === 'resume') {
        if (!playing) return { ok: false, reason: '没在放', state: snapshot() };
        if (paused) { paused = false; bump(); }
      } else if (action === 'seek') {
        if (!playing) return { ok: false, reason: '没在放', state: snapshot() };
        const sec = Number(args.seconds ?? args.pos);
        if (!Number.isFinite(sec)) return { ok: false, reason: '进度无效', state: snapshot() };
        pos = Math.max(0, sec); bump();
      } else if (action === 'cycle_sub') {
        if (!playing) return { ok: false, reason: '没在放', state: snapshot() };
        sub = (sub + 1) % 3; bump();
      } else if (action === 'cycle_audio') {
        if (!playing) return { ok: false, reason: '没在放', state: snapshot() };
        audio = (audio + 1) % 2; bump();
      } else if (action === 'close') {
        if (playing) { playing = false; paused = false; id = ''; pos = 0; bump(); }
      } else {
        return { ok: false, reason: `不支持 ${action}`, state: snapshot() };
      }
      return { ok: true, state: snapshot() };
    },
  };
}

/** 对齐 space-session：收到指令 → 校验 revision → command → 回执 */
async function applyCommand(controller, cmd) {
  const snap = controller.snapshot();
  if (snap.revision !== cmd.expected_revision) {
    return { status: 'superseded', revision: snap.revision, reason: 'superseded' };
  }
  const result = await controller.command(cmd.action, cmd.args || {}, { expectedRevision: cmd.expected_revision, by: 'nijika' });
  return {
    status: result.reason === 'superseded' ? 'superseded' : result.ok ? 'applied' : 'failed',
    revision: result.state.revision,
    reason: result.reason || '',
    state: result.state,
  };
}

async function main() {
  // 1) 人先打开 → 助手 next → 实际 index+1
  const gal = mockGallery();
  let r = await gal.command('open', { index: 0 });
  assert.equal(r.state.viewing, true);
  assert.equal(r.state.index, 0);
  const rev = r.state.revision;
  let ack = await applyCommand(gal, { action: 'next', expected_revision: rev, args: {} });
  assert.equal(ack.status, 'applied');
  assert.equal(ack.state.index, 1);
  assert.ok(ack.state.revision > rev);

  // 2) 用户自己又翻了 → 旧指令作废
  const afterUser = await gal.command('next', {});
  ack = await applyCommand(gal, { action: 'previous', expected_revision: rev, args: {} });
  assert.equal(ack.status, 'superseded');
  assert.equal(gal.snapshot().index, afterUser.state.index);

  // 3) 放映厅：开播 → 暂停 → 接着放
  const cin = mockCinema();
  r = await cin.command('play', { item_id: 'ep1' });
  assert.equal(r.state.playing, true);
  assert.equal(r.state.paused, false);
  ack = await applyCommand(cin, { action: 'pause', expected_revision: r.state.revision, args: {} });
  assert.equal(ack.status, 'applied');
  assert.equal(ack.state.paused, true);
  ack = await applyCommand(cin, { action: 'resume', expected_revision: ack.revision, args: {} });
  assert.equal(ack.status, 'applied');
  assert.equal(ack.state.paused, false);

  // 4) 看图页不接受 pause
  ack = await applyCommand(gal, { action: 'pause', expected_revision: gal.snapshot().revision, args: {} });
  assert.equal(ack.status, 'failed');

  // 5) seek + 字幕/音轨（网页/mpv 真机另验；这里验约定动作能 applied）
  ack = await applyCommand(cin, { action: 'seek', expected_revision: cin.snapshot().revision, args: { seconds: 42 } });
  assert.equal(ack.status, 'applied');
  assert.equal(ack.state.pos, 42);
  ack = await applyCommand(cin, { action: 'cycle_sub', expected_revision: ack.revision, args: {} });
  assert.equal(ack.status, 'applied');
  assert.equal(ack.state.sub, 1);
  ack = await applyCommand(cin, { action: 'cycle_audio', expected_revision: ack.revision, args: {} });
  assert.equal(ack.status, 'applied');
  assert.equal(ack.state.audio, 1);

  // 6) 原生外壳 postMessage 约定（不启 mpv；真机另验）
  const posts = [];
  const nativePlayer = {
    posts,
    pause() { posts.push({ cinema: { action: 'pause' } }); },
    resume() { posts.push({ cinema: { action: 'resume' } }); },
    seek(pos) { posts.push({ cinema: { action: 'seek', pos } }); },
    cycleSub() { posts.push({ cinema: { action: 'cycle_sub' } }); },
    cycleAudio() { posts.push({ cinema: { action: 'cycle_audio' } }); },
  };
  nativePlayer.pause();
  nativePlayer.seek(12.5);
  nativePlayer.cycleSub();
  nativePlayer.cycleAudio();
  nativePlayer.resume();
  assert.deepEqual(posts.map((p) => p.cinema.action), ['pause', 'seek', 'cycle_sub', 'cycle_audio', 'resume']);
  assert.equal(posts[1].cinema.pos, 12.5);

  console.log('OK space_control_expect: gallery next/stale + cinema pause/resume/seek/cycle + native postMessage shape');
}

main().catch((e) => { console.error(e); process.exit(1); });
