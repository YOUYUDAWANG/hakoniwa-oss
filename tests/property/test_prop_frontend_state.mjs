/**
 * 属性测试族 6（前端 JS 状态机）：对箱庭前端核心 ES 模块做随机序列 Property-Based Testing。
 *
 * 靶点：
 * 1. converse-core.js: visiblePath（会话分支树：无环、无重复节点、每轮出现 <= 1 次）
 * 2. music-segment-controller.js: createSegmentController（A-B 段落循环状态机：
 *    切歌/清空/异常后必停 rAF、区间恒满足 a + 0.5 <= b <= dur - 0.35、
 *    无 seeked 丢失卡死 ownSeek、随机事件序列不越界）
 */

import assert from 'node:assert/strict';
import { visiblePath, ownerThreads } from '../../hakoniwa/static/space/converse-core.js';
import { createSegmentController } from '../../hakoniwa/static/space/music-segment-controller.js';

// 确定性 PRNG（mulberry32），便于复现与收缩反例
function makeRng(seed) {
  let a = seed >>> 0;
  return () => {
    a |= 0;
    a = (a + 0x6D2B79F5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

const failures = [];
let passed = 0;

function runProp(name, fn) {
  try {
    fn();
    passed += 1;
    console.log(`PASS ${name}`);
  } catch (err) {
    failures.push({ name, error: err.message });
    console.log(`FAIL ${name}\n  -> ${err.message}`);
  }
}

// ---------- 属性 1：visiblePath 对任意父指针/局部乐观消息必须无重复渲染（DAG 不变量） ----------
runProp('prop_visiblePath_never_repeats_turns_or_loops', () => {
  const rng = makeRng(20261206);
  for (let trial = 0; trial < 300; trial += 1) {
    const n = 2 + Math.floor(rng() * 8);
    const turns = [];
    for (let i = 0; i < n; i += 1) {
      const hasId = rng() > 0.25;
      const id = hasId ? i + 1 : undefined;
      // 随机父指针（含可能乱序、自指或缺失的脏数据）
      const parentChoice = rng();
      let parentId = null;
      if (parentChoice < 0.5 && i > 0) parentId = 1 + Math.floor(rng() * n);
      else if (parentChoice < 0.7 && hasId) parentId = id; // 自指
      turns.push({
        id,
        parentId,
        at: hasId ? `2026-12-06T00:00:0${i}Z` : '2026-12-06T00:00:00Z', // 并发乐观消息同时间戳
        said: `msg-${i}`,
      });
    }
    const { turns: path } = visiblePath(turns, { rootId: turns[0].id ?? null });
    const seen = new Set();
    for (const item of path) {
      if (seen.has(item)) {
        throw new Error(
          `trial=${trial}: visiblePath 产生重复节点/死循环渲染！path.length=${path.length}, input=${JSON.stringify(turns)}`
        );
      }
      seen.add(item);
    }
    assert.ok(path.length <= turns.length, `path.length=${path.length} 超过输入轮数 ${turns.length}`);
  }
});

// ---------- 属性 2：createSegmentController 随机事件序列状态机 ----------
runProp('prop_segment_controller_state_machine_invariants', () => {
  const rng = makeRng(20261207);
  for (let trial = 0; trial < 300; trial += 1) {
    const listeners = new Map();
    let rev = 'song-1';
    let dur = 180;
    let activeFrames = new Map();
    let nextFrameId = 1;
    const audio = {
      currentTime: 0,
      paused: false,
      seeking: false,
      readyState: 4,
      addEventListener(ev, fn) {
        if (!listeners.has(ev)) listeners.set(ev, new Set());
        listeners.get(ev).add(fn);
      },
      removeEventListener(ev, fn) {
        listeners.get(ev)?.delete(fn);
      },
      emit(ev) {
        for (const fn of [...(listeners.get(ev) || [])]) fn();
      },
    };
    const ctrl = createSegmentController({
      audio,
      revision: () => rev,
      duration: () => dur,
      frame: (cb) => {
        const id = nextFrameId++;
        activeFrames.set(id, cb);
        return id;
      },
      cancelFrame: (id) => {
        activeFrames.delete(id);
      },
    });

    const ops = [];
    for (let step = 0; step < 30; step += 1) {
      const action = Math.floor(rng() * 10);
      if (action === 0) {
        audio.currentTime = Math.round(rng() * (dur + 5) * 10) / 10;
        const ok = ctrl.markA();
        ops.push(`markA(t=${audio.currentTime})->${ok}`);
      } else if (action === 1) {
        audio.currentTime = Math.round(rng() * (dur + 5) * 10) / 10;
        const ok = ctrl.markB();
        ops.push(`markB(t=${audio.currentTime})->${ok}`);
      } else if (action === 2) {
        audio.currentTime = Math.round(rng() * dur * 10) / 10;
        audio.emit('timeupdate');
        ops.push(`timeupdate(t=${audio.currentTime})`);
      } else if (action === 3) {
        audio.paused = !audio.paused;
        audio.emit(audio.paused ? 'pause' : 'playing');
        ops.push(audio.paused ? 'pause' : 'playing');
      } else if (action === 4) {
        audio.currentTime = Math.round(rng() * dur * 10) / 10;
        audio.emit('seeking');
        if (rng() > 0.2) audio.emit('seeked');
        ops.push(`seek(t=${audio.currentTime})`);
      } else if (action === 5) {
        rev = `song-${1 + Math.floor(rng() * 3)}`;
        ops.push(`switchRev(${rev})`);
      } else if (action === 6) {
        // 触发一帧 rAF
        for (const [id, cb] of [...activeFrames.entries()]) {
          activeFrames.delete(id);
          cb();
        }
        ops.push('raf');
      } else if (action === 7) {
        audio.emit('ended');
        ops.push('ended');
      } else if (action === 8) {
        ctrl.clear();
        ops.push('clear');
      } else {
        // 如果已设完整 [a, b] 且正在播放，推动时间越过 b，再推进一次 timeupdate 验证循环生效
        const st = ctrl.state;
        if (st && st.b !== null && !audio.paused && !audio.seeking) {
          audio.currentTime = st.b + 0.1;
          audio.emit('timeupdate');
          // 模拟真实播放器立即回跳并 seeked
          audio.emit('seeked');
          if (ctrl.state && audio.currentTime >= st.b) {
            throw new Error(`trial=${trial}: 越过终点 b=${st.b} 后未回跳到 a=${st.a}！ops=${ops.join(' -> ')}`);
          }
        }
      }

      // 普遍不变量检查
      const s = ctrl.state;
      if (s !== null) {
        assert.ok(Number.isFinite(s.a) && s.a >= 0, `非法起点 a=${s.a}`);
        if (s.b !== null) {
          assert.ok(s.b - s.a >= 0.5 - 1e-9, `段落过短: a=${s.a}, b=${s.b}`);
          assert.ok(s.b <= dur - 0.35 + 1e-9, `段落终点越界: b=${s.b}, dur=${dur}`);
        }
      } else {
        assert.equal(activeFrames.size, 0, `trial=${trial}: state=null 但 rAF 未取消！ops=${ops.join(' -> ')}`);
      }
    }
    ctrl.dispose();
    assert.equal(activeFrames.size, 0, 'dispose 后仍残留活跃 rAF');
  }
});

// ---------- 属性 3：ownerThreads 排序与 rootLimit 有界性 ----------
runProp('prop_ownerThreads_monotonic_order_and_bound', () => {
  const rng = makeRng(20261208);
  for (let trial = 0; trial < 200; trial += 1) {
    const n = Math.floor(rng() * 25);
    const limit = 1 + Math.floor(rng() * 10);
    const rawTurns = [];
    for (let i = 1; i <= n; i += 1) {
      const root = 1 + Math.floor(rng() * Math.max(1, i));
      rawTurns.push({
        id: i,
        root_id: root,
        kind: 'chat',
        input: `你好 ${i}`,
        status: 'done',
        answer: `回答 ${i}`,
        created_at: `2026-12-06T00:00:${String(i % 60).padStart(2, '0')}Z`,
      });
    }
    const threads = ownerThreads(rawTurns, { rootLimit: limit });
    assert.ok(threads.length <= limit, `threads.length=${threads.length} 超过 limit=${limit}`);
    for (let i = 1; i < threads.length; i += 1) {
      assert.ok(threads[i - 1].lastId >= threads[i].lastId, '会话列表未按 lastId 降序排列');
    }
  }
});

console.log(`\nJS Property Tests Summary: ${passed} passed, ${failures.length} failed`);
if (failures.length > 0) {
  process.exit(1);
}
