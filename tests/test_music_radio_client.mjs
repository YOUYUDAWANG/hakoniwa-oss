import assert from 'node:assert/strict';
import test from 'node:test';
import { createMusicEngine } from '../hakoniwa/static/views/music-engine.js';
import { createMusicAuto } from '../hakoniwa/static/views/music-auto.js';
import { createMusicRadio } from '../hakoniwa/static/space/music-radio.js';

function fakeAudio() {
  const listeners = new Map();
  return {
    src: '',
    paused: true,
    ended: false,
    volume: 1,
    currentTime: 0,
    duration: 200,
    addEventListener(ev, fn) { (listeners.get(ev) || listeners.set(ev, []).get(ev)).push(fn); },
    emit(ev) { for (const fn of listeners.get(ev) || []) fn(); },
    pause() { this.paused = true; this.emit('pause'); },
    load() {},
    removeAttribute() {},
    async play() { this.paused = false; this.emit('playing'); },
  };
}

test('music-engine clean preserves reasonTag and radioStation for radio cockpit', async () => {
  const eng = createMusicEngine({ audio: fakeAudio(), storage: null, saveDebounceMs: 0 });
  await eng.command('play', {
    songs: [
      { id: 's1', title: '食虫植物', artist: '理芽', duration: 210, reasonTag: '同频相关', radioStation: 'core' },
      { id: 's2', title: 'シリウスの心臓', artist: 'ヰ世界情緒', duration: 240, reasonTag: '久违红心', radioStation: 'core' },
    ],
    index: 0,
  });
  const snap = eng.snapshot();
  assert.equal(snap.queue.length, 2);
  assert.equal(snap.queue[0].reasonTag, '同频相关');
  assert.equal(snap.queue[0].radioStation, 'core');
  assert.equal(snap.queue[1].reasonTag, '久违红心');
});

test('musicRadio suppresses musicAuto during startFromSong/refreshUpcoming and forwards noteSkipped', async () => {
  const audio = fakeAudio();
  const autoCalls = [];
  const radioCalls = [];
  let radio = null;
  let auto = null;
  const eng = createMusicEngine({
    audio,
    storage: null,
    saveDebounceMs: 0,
    emit: () => { radio?.sync(); auto?.check(); },
    more: () => (radio?.state().active ? radio.refill(true) : auto?.more()),
  });
  auto = createMusicAuto({
    engine: eng,
    suspendContinue: () => {
      const rs = radio?.state();
      return Boolean(rs?.active || rs?.busy);
    },
    request: async (body) => {
      autoCalls.push(body);
      return { on: true, songs: [{ id: 'auto1', title: '自动续播曲', artist: '虹夏' }], offer: null };
    },
  });
  let batchNo = 0;
  radio = createMusicRadio({
    engine: eng,
    showToast: () => {},
    request: async (path, body) => {
      radioCalls.push({ path, body });
      batchNo += 1;
      return {
        station: { id: body.station || 'personal', title: '单曲电台', kind: 'song', tag: '' },
        style: 'explore',
        songs: [
          { id: `r${batchNo}_1`, title: `电台曲${batchNo}A`, artist: `歌手${batchNo}A`, duration: 200 },
          { id: `r${batchNo}_2`, title: `电台曲${batchNo}B`, artist: `歌手${batchNo}B`, duration: 200 },
          { id: `r${batchNo}_3`, title: `电台曲${batchNo}C`, artist: `歌手${batchNo}C`, duration: 200 },
          { id: `r${batchNo}_4`, title: `电台曲${batchNo}D`, artist: `歌手${batchNo}D`, duration: 200 },
          { id: `r${batchNo}_5`, title: `电台曲${batchNo}E`, artist: `歌手${batchNo}E`, duration: 200 },
          { id: `r${batchNo}_6`, title: `电台曲${batchNo}F`, artist: `歌手${batchNo}F`, duration: 200 },
        ],
      };
    },
  });

  await radio.startFromSong({ id: 'seed1', title: 'かいか', artist: '理芽', duration: 240 });
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(autoCalls.length, 0);
  assert.equal(eng.snapshot().queue.some((x) => x.by === 'nijika'), false);

  // 普通下一首切歌通过 noteSkipped 记入会话跳过（去重），后续 refreshUpcoming / refill 会带上
  radio.noteSkipped({ id: 'r1_1', title: '电台曲1A', artist: '歌手1A' });
  radio.noteSkipped({ id: 'r1_1', title: '电台曲1A', artist: '歌手1A' });
  await radio.refreshUpcoming();
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(autoCalls.length, 0);
  assert.equal(eng.snapshot().queue.some((x) => x.by === 'nijika'), false);
  const refreshReq = radioCalls.at(-1);
  assert.equal(refreshReq.path, '/api/music/radio/next');
  assert.deepEqual(refreshReq.body.session_skipped.map((x) => x.id), ['r1_1']);
});

test('musicRadio refill(true) awaits in-flight background refill instead of stalling at queue end', async () => {
  const audio = fakeAudio();
  let releaseRefill = null;
  let calls = 0;
  let radio = null;
  const eng = createMusicEngine({
    audio,
    storage: null,
    saveDebounceMs: 0,
    emit: () => radio?.sync(),
    more: () => (radio?.state().active ? radio.refill(true) : false),
  });
  radio = createMusicRadio({
    engine: eng,
    showToast: () => {},
    request: async () => {
      calls += 1;
      if (calls === 1) {
        return {
          station: { id: 'personal', title: '私人电台', kind: 'primary', tag: '' },
          style: 'balanced',
          songs: [
            { id: 's1', title: '一', artist: 'A', duration: 200 },
            { id: 's2', title: '二', artist: 'B', duration: 200 },
          ],
        };
      }
      return new Promise((resolve) => {
        releaseRefill = () => resolve({
          songs: [{ id: 's3', title: '三', artist: 'C', duration: 200 }],
        });
      });
    },
  });

  await radio.start('personal');
  assert.equal(calls, 1);
  await eng.command('next'); // 切到第 2 首（队尾），sync() 触发后台 refill(false)
  assert.equal(calls, 2);
  const going = eng.command('next'); // 队尾再按下一首 -> 触发 more() -> refill(true) 等待在途请求
  await new Promise((r) => setTimeout(r, 5));
  assert.equal(calls, 2); // 未重复发请求
  releaseRefill();
  await going;
  assert.equal(eng.current()?.id, 's3');
});

test('musicRadio disables repeat-all, restores active radio after reload, and deduplicates refilled songs', async () => {
  const audio = fakeAudio();
  const store = new Map();
  const storage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
  };
  const eng = createMusicEngine({ audio, storage, saveDebounceMs: 0 });
  // 用户之前听普通歌单时开着列表循环
  await eng.command('repeat', { mode: 'all' });
  assert.equal(eng.meta().repeat, 'all');

  const reqs = [];
  let callNo = 0;
  const makeRadio = (e) => createMusicRadio({
    engine: e,
    storage,
    showToast: () => {},
    request: async (path, body) => {
      reqs.push({ path, body });
      callNo += 1;
      if (callNo === 1) {
        return {
          station: { id: 'personal', title: '私人电台', kind: 'primary', tag: '' },
          style: 'balanced',
          songs: [
            { id: 's1', title: 'プレイス・オブ・ピリオド', artist: '諫山実生', duration: 200, radioStation: 'personal' },
            { id: 's2', title: 'summertime', artist: 'cinnamons', duration: 200, radioStation: 'personal' },
          ],
        };
      }
      // 模拟后端误返回重复 id + 同歌不同 id + 1 首真新歌
      return {
        songs: [
          { id: 's2', title: 'summertime', artist: 'cinnamons', duration: 200, radioStation: 'personal' },
          { id: 's1_dup', title: 'プレイス・オブ・ピリオド (Live)', artist: '諫山実生', duration: 200, radioStation: 'personal' },
          { id: 's3', title: '真新歌', artist: '花譜', duration: 210, radioStation: 'personal' },
        ],
      };
    },
  });

  const r1 = makeRadio(eng);
  await r1.start('personal');
  assert.equal(eng.meta().repeat, 'off'); // 开电台自动关闭循环，防止队尾回环

  // 模拟页面刷新：新建 engine（从 storage 恢复队列）+ 新建 musicRadio 实例
  const eng2 = createMusicEngine({ audio: fakeAudio(), storage, saveDebounceMs: 0 });
  const r2 = makeRadio(eng2);
  assert.equal(r2.restoreFromQueue(), true);
  assert.equal(r2.state().active, true);
  assert.equal(r2.state().station.id, 'personal');

  // 触发续流：应过滤掉重复 id(s2) 与同曲不同 id(s1_dup)，只追加真新歌 s3，且不传 refresh=true
  await r2.refill(true);
  assert.equal(reqs.at(-1).body.refresh, false);
  assert.deepEqual(eng2.snapshot().queue.map((x) => x.id), ['s1', 's2', 's3']);
});

test('musicRadio notify synchronously calling radio.sync() does not recursively storm /api/music/radio/next', async () => {
  const audio = fakeAudio();
  let radio = null;
  let nextCalls = 0;
  const eng = createMusicEngine({
    audio,
    storage: null,
    saveDebounceMs: 0,
    emit: () => radio?.sync(),
  });
  radio = createMusicRadio({
    engine: eng,
    showToast: () => {},
    // 复刻 os-music.js 真实接线：notify 派发 nijika-music-change 同步回调 musicRadio.sync()
    notify: () => radio?.sync(),
    request: async () => {
      nextCalls += 1;
      if (nextCalls === 1) {
        return {
          station: { id: 'personal', title: '私人电台', kind: 'primary', tag: '' },
          style: 'balanced',
          songs: [
            { id: 's1', title: '一', artist: 'A', duration: 200 },
            { id: 's2', title: '二', artist: 'B', duration: 200 },
          ],
        };
      }
      return {
        songs: [
          { id: 's3', title: '三', artist: 'C', duration: 200 },
          { id: 's4', title: '四', artist: 'D', duration: 200 },
          { id: 's5', title: '五', artist: 'E', duration: 200 },
          { id: 's6', title: '六', artist: 'F', duration: 200 },
          { id: 's7', title: '七', artist: 'G', duration: 200 },
        ],
      };
    },
  });

  await radio.start('personal');
  // start 播放 2 首歌（remaining=1 <= 4），终态 emit() -> sync() 最多触发 1 次后台 refill，绝不递归爆栈连发几百次
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(nextCalls, 2);
});
