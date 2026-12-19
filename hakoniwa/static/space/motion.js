// 新空间里用 JS 起的动画都走这里。曲线和时长只从 ui/tokens.css 读；减弱动态在这里统一处理。
const FALLBACK_EASE = 'cubic-bezier(0.22, 1, 0.36, 1)';

export const reduced = () => typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion: reduce)').matches;

const toMs = (v, fallback) => {
  const s = String(v || '').trim();
  const n = s.endsWith('ms') ? parseFloat(s) : parseFloat(s) * 1000;
  return Number.isFinite(n) ? n : fallback;
};

// getComputedStyle 很贵：同一次样式周期里多次进场只读一次变量。
let curveCache = null;
let curveCacheAt = 0;
function readCurves() {
  const now = performance.now();
  if (curveCache && now - curveCacheAt < 1000) return curveCache;
  const cs = getComputedStyle(document.documentElement);
  const pick = (name, fallback) => cs.getPropertyValue(name).trim() || fallback;
  curveCache = {
    spring: {
      smooth: { duration: toMs(pick('--dur-spring-smooth', '420ms'), 420), easing: pick('--spring-smooth', FALLBACK_EASE) },
      snappy: { duration: toMs(pick('--dur-spring-snappy', '380ms'), 380), easing: pick('--spring-snappy', FALLBACK_EASE) },
      bouncy: { duration: toMs(pick('--dur-spring-bouncy', '560ms'), 560), easing: pick('--spring-bouncy', FALLBACK_EASE) },
    },
    ease: {
      out: pick('--ease-out', FALLBACK_EASE),
      in: pick('--ease-in', FALLBACK_EASE),
      'in-out': pick('--ease-in-out', FALLBACK_EASE),
    },
    dur: {
      1: toMs(pick('--dur-1', '140ms'), 140),
      2: toMs(pick('--dur-2', '220ms'), 220),
      3: toMs(pick('--dur-3', '320ms'), 320),
      4: toMs(pick('--dur-4', '560ms'), 560),
    },
  };
  curveCacheAt = now;
  return curveCache;
}

/** 取一组曲线。弹簧：'smooth' | 'snappy' | 'bouncy'（时长跟着曲线走）；缓动：'out' | 'in' | 'in-out'，配时长档 1–4。 */
export function curve(name = 'smooth', dur = 2) {
  const bag = readCurves();
  if (bag.spring[name]) return { ...bag.spring[name] };
  return {
    duration: bag.dur[dur] || bag.dur[2],
    easing: bag.ease[name] || FALLBACK_EASE,
  };
}

function play(node, keyframes, timing, id = '') {
  if (!node || typeof node.animate !== 'function') return null;
  let anim;
  try { anim = node.animate(keyframes, timing); }
  catch { anim = node.animate(keyframes, { ...timing, easing: FALLBACK_EASE }); }   // 浏览器不认 linear() 时
  anim.id = id;
  return anim;
}

function clearEnterInline(node) {
  node.style.opacity = '';
  node.style.transform = '';
}

/** 自定义关键帧。曲线仍从变量取；只有现有特殊路径（歌词卷动）需要自己写关键帧时用。 */
export function run(node, keyframes, { spring, ease = 'out', dur = 2, delay = 0, fill, id = 'hk-run', duration } = {}) {
  if (!node || reduced() || typeof node.animate !== 'function') return null;
  const timing = { ...(spring ? curve(spring) : curve(ease, dur)), delay, fill };
  if (duration != null) timing.duration = duration;
  return play(node, keyframes, timing, id);
}

const OFF = {
  rise: (d) => ({ opacity: 0, transform: `translateY(${d}px)` }),
  drop: (d) => ({ opacity: 0, transform: `translateY(${-d}px)` }),
  left: (d) => ({ opacity: 0, transform: `translateX(${-d}px)` }),
  right: (d) => ({ opacity: 0, transform: `translateX(${d}px)` }),
  pop: () => ({ opacity: 0, transform: 'scale(0.94)' }),
  fade: () => ({ opacity: 0 }),
  growX: () => ({ transform: 'scaleX(0)' }),   // 进度条、柱子：样式里要写 transform-origin: left
};

/**
 * 进场。先同步写上起点（同一次脚本里挂上节点时，第一帧就不会闪出终点态），再播到本来的样子。
 * afterPaint：第一次挂上的大块内容，等浏览器布局完再动（仍保持透明，不会先闪一下）。
 */
export function enter(node, { from = 'rise', dist = 8, spring = 'smooth', delay = 0, afterPaint = false } = {}) {
  if (!node || reduced()) return;
  node.getAnimations?.().forEach((a) => { if (a.id === 'hk-leave' || a.id === 'hk-enter') a.cancel(); });
  const start = OFF[from]?.(dist) || OFF.rise(dist);
  const end = { opacity: 1, transform: 'none' };
  // 同步藏到起点：replaceChildren 之后、下一次绘制之前就把终点态盖住
  if (start.opacity != null) node.style.opacity = String(start.opacity);
  if (start.transform != null) node.style.transform = start.transform;

  const go = () => {
    if (!node.isConnected) { clearEnterInline(node); return; }
    const anim = play(
      node,
      [start, end],
      { ...curve(spring), delay, fill: 'forwards' },
      'hk-enter',
    );
    if (!anim) { clearEnterInline(node); return; }
    const done = () => { clearEnterInline(node); try { anim.cancel(); } catch { /* */ } };
    anim.finished.then(done, done);
  };

  if (!afterPaint) { go(); return; }
  requestAnimationFrame(() => requestAnimationFrame(go));
}

/** 退场。返回 Promise<boolean>：true 表示退完了，调用方这时再藏起来或移除；false 表示中途又被打开了，什么都别做。 */
export function leave(node, { to = 'fade', dist = 6 } = {}) {
  if (!node || reduced() || typeof node.animate !== 'function') return Promise.resolve(true);
  const anim = play(node, [{ offset: 1, ...OFF[to](dist) }], { ...curve('in', 1), fill: 'forwards' }, 'hk-leave');
  return anim.finished.then(
    () => { queueMicrotask(() => anim.cancel()); return true; },
    () => false,
  );
}

/** 一组元素依次进场。超过 max 个的和第 max 个一起出来，总时长不会被长列表拖长。 */
export function stagger(nodes, { step = 24, max = 8, ...opts } = {}) {
  [...nodes].forEach((n, i) => enter(n, { ...opts, delay: Math.min(i, max) * step }));
}

const indicatorRuns = new WeakMap();

/** 选中底从上一个位置滑到 target。indicator 是和 target 同一个定位容器里的绝对定位元素（left:0; top:0; transform-origin:0 0）。
 *  from：重画会把节点拆掉再装回的地方，重画前先量 indicator.getBoundingClientRect()，重画后传进来。
 *  instant：窗口变宽变窄时只挪位置，不滑。
 *  underline：复盘那种底边 2px 线；underlineGap 是线相对 target 底边再往下挪多少（对应旧 ::after 的 inset-block-end）。 */
export function slideIndicator(indicator, target, { from = null, instant = false, underline = false, underlineGap = 0 } = {}) {
  if (!indicator || !target) return;
  const w = target.offsetWidth;
  const h = underline ? 2 : target.offsetHeight;
  const y = underline ? target.offsetTop + target.offsetHeight + underlineGap - h : target.offsetTop;
  const base = `translate(${target.offsetLeft}px, ${y}px)`;
  const state = { key: `${w}:${h}:${base}` };
  const settleNow = instant || reduced();
  const last = indicatorRuns.get(indicator);
  if (last?.key === state.key && (!settleNow || indicator.style.transform === base)) return;
  const prev = !settleNow && (from || (indicator.isConnected ? indicator.getBoundingClientRect() : null));
  indicatorRuns.set(indicator, state);
  indicator.getAnimations?.().forEach((a) => { if (a.id === 'hk-slide') a.cancel(); });
  Object.assign(indicator.style, { width: `${w}px`, height: `${h}px`, transform: base });
  if (!prev?.width) return;
  const now = indicator.getBoundingClientRect();
  const dx = prev.left - now.left, dy = prev.top - now.top, sx = prev.width / (now.width || 1);
  if (Math.abs(dx) < 0.5 && Math.abs(dy) < 0.5 && Math.abs(sx - 1) < 0.01) return;
  // 先落到旧视觉位置再滑过去，避免先闪一帧终点再倒回去
  const fromTf = `translate(${dx}px, ${dy}px) ${base} scaleX(${sx})`;
  indicator.style.transform = fromTf;
  const anim = play(indicator, [{ transform: fromTf }, { transform: base }], curve('out', 1), 'hk-slide');
  if (!anim) { indicator.style.transform = base; return; }
  const settle = () => {
    // 取消旧动画会异步回调；只允许最新一次写回终点。
    if (indicatorRuns.get(indicator) === state) indicator.style.transform = base;
  };
  anim.finished.then(settle, settle);
}

const FLAT = { height: '0px', paddingTop: '0px', paddingBottom: '0px', marginTop: '0px', marginBottom: '0px', opacity: 0 };

/** 一行收拢着消失（定完的卡、归档的信、移出队列的歌）。返回 Promise<boolean>，true 时调用方再移除节点。只给短列表里的单行用。 */
export function collapse(node) {
  if (!node || reduced() || typeof node.animate !== 'function') return Promise.resolve(true);
  const h = `${node.getBoundingClientRect().height}px`;
  node.style.overflow = 'clip';
  const anim = play(node, [{ height: h }, { ...FLAT }], { ...curve('in-out', 2), fill: 'forwards' }, 'hk-leave');
  return anim.finished.then(
    () => { queueMicrotask(() => anim.cancel()); return true; },
    () => { node.style.overflow = ''; return false; },
  );
}

/** 新加的一行撑开着出现。节点已经在页面里了再调。 */
export function expand(node) {
  if (!node || reduced() || typeof node.animate !== 'function') return;
  const h = `${node.getBoundingClientRect().height}px`;
  node.style.overflow = 'clip';
  const anim = play(node, [{ ...FLAT }, { height: h }], curve('out', 2), 'hk-enter');
  const done = () => { node.style.overflow = ''; };
  anim.finished.then(done, done);
}

/** 数字从 from 滚到 to（先快后慢）。数据到了再调；格式化函数自己负责千分位和货币符号。 */
export function countTo(node, to, { from = 0, format = (n) => String(Math.round(n)), dur = 4 } = {}) {
  if (!node) return;
  if (reduced() || from === to) { node.textContent = format(to); return; }
  const { duration } = curve('out', dur);
  const t0 = performance.now();
  const tick = (now) => {
    const p = Math.min(1, (now - t0) / duration);
    node.textContent = format(from + (to - from) * (1 - (1 - p) ** 4));
    if (p < 1 && node.isConnected) requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
}

/**
 * Apple Music / AMLL 同款解析解物理弹簧（Mass-Spring-Damper + 延迟目标入队 queuePosition）。
 * 与普通延时冻结不同：delay 倒计时期间弹簧继续沿上一句的速度曲线平滑滑行，到点瞬间以当前位置和瞬时速度无缝转向新目标。
 */
function solveAnalyticSpring(from, velocity, to, params = {}) {
  const stiffness = params.stiffness ?? 170;
  const damping = params.damping ?? 28;
  const mass = params.mass ?? 1;
  const delta = to - from;
  if (Math.abs(delta) < 1e-5 && Math.abs(velocity) < 1e-4) {
    return { pos: () => to, vel: () => 0 };
  }
  const critRatio = damping / (2 * Math.sqrt(stiffness * mass));
  if (params.soft || critRatio >= 1) {
    // AMLL / pushkine 软着陆临界阻尼解：不产生双指数过阻尼拖尾，收尾绵密顺滑
    const w0 = Math.sqrt(stiffness / mass);
    const b = w0 * delta - velocity;
    return {
      pos: (t) => to - (delta + b * t) * Math.exp(-w0 * t),
      vel: (t) => Math.exp(-w0 * t) * (velocity + w0 * b * t),
    };
  }
  const wd = Math.sqrt(4 * mass * stiffness - damping * damping) / (2 * mass);
  const alpha = damping / (2 * mass);
  const b = (alpha * delta - velocity) / wd;
  return {
    pos: (t) => to - Math.exp(-alpha * t) * (delta * Math.cos(wd * t) + b * Math.sin(wd * t)),
    vel: (t) => {
      const e = Math.exp(-alpha * t);
      const c = Math.cos(wd * t);
      const s = Math.sin(wd * t);
      return e * ((alpha * delta - wd * b) * c + (alpha * b + wd * delta) * s);
    },
  };
}

class AnalyticSpring {
  constructor(initial = 0, params = { stiffness: 170, damping: 28, mass: 1 }) {
    this.cur = initial;
    this.target = initial;
    this.t = 0;
    this.params = { ...params };
    this.solver = { pos: () => this.target, vel: () => 0 };
    this.queuedTarget = null;
    this.queuedParams = null;
  }

  rebind() {
    const v = this.solver.vel(this.t);
    this.t = 0;
    this.solver = solveAnalyticSpring(this.cur, v, this.target, this.params);
  }

  setPosition(val) {
    this.cur = val;
    this.target = val;
    this.t = 0;
    this.queuedTarget = null;
    this.queuedParams = null;
    this.solver = { pos: () => val, vel: () => 0 };
  }

  setParams(params, delaySec = 0) {
    if (delaySec > 0) {
      this.queuedParams = { params, time: delaySec };
      return;
    }
    this.queuedParams = null;
    this.params = { ...this.params, ...params };
    this.rebind();
  }

  setTarget(val, delaySec = 0) {
    if (delaySec <= 0 && Math.abs(this.target - val) < 0.01 && !this.queuedTarget) return;
    if (delaySec > 0) {
      this.queuedTarget = { val, time: delaySec };
      return;
    }
    this.queuedTarget = null;
    this.target = val;
    this.rebind();
  }

  arrived(eps = 0.08) {
    return (
      !this.queuedTarget
      && !this.queuedParams
      && Math.abs(this.target - this.cur) < eps
      && Math.abs(this.solver.vel(this.t)) < eps * 4
    );
  }

  step(dt) {
    if (this.queuedTarget && dt >= this.queuedTarget.time) {
      const tBefore = Math.max(0, this.queuedTarget.time);
      const tAfter = dt - tBefore;
      this.t += tBefore;
      this.cur = this.solver.pos(this.t);
      if (this.queuedParams && this.queuedParams.time <= tBefore + 1e-6) {
        this.params = { ...this.params, ...this.queuedParams.params };
        this.queuedParams = null;
      } else if (this.queuedParams) {
        this.queuedParams.time -= tBefore;
      }
      const nextVal = this.queuedTarget.val;
      this.queuedTarget = null;
      this.target = nextVal;
      this.rebind();
      if (tAfter > 0) {
        this.t = tAfter;
        this.cur = this.solver.pos(this.t);
      }
    } else {
      this.t += dt;
      this.cur = this.solver.pos(this.t);
      if (this.queuedTarget) this.queuedTarget.time -= dt;
      if (this.queuedParams) {
        this.queuedParams.time -= dt;
        if (this.queuedParams.time <= 0) {
          const p = this.queuedParams.params;
          this.queuedParams = null;
          this.setParams(p, 0);
        }
      }
    }
    if (this.arrived()) {
      this.cur = this.target;
      this.solver = { pos: () => this.target, vel: () => 0 };
    }
  }
}

/**
 * 歌词舞台多行物理弹簧调度器：
 * 每行同时维护纵向屏幕坐标弹簧 posY（AMLL 刚度策略 + 视口顶起 50ms 级联入队）与焦点缩放弹簧 scale（96.5 <-> 100）。
 */
export function createSpringPool() {
  const entries = new Map();
  let raf = 0;
  let lastAt = 0;

  function ensure(node, initialY = 0, initialScale = 90) {
    let e = entries.get(node);
    if (!e) {
      e = {
        posY: new AnalyticSpring(initialY, { stiffness: 170, damping: 28.7, mass: 1 }),
        scale: new AnalyticSpring(initialScale, { stiffness: 135, damping: 21, mass: 1 }),
        restY: initialY,
        scaleNode: node.querySelector?.('.sp-lyric-text-btn') || null,
        active: false,
      };
      entries.set(node, e);
    }
    return e;
  }

  function applyDom(node, e) {
    const dy = e.posY.cur - e.restY;
    node.style.translate = Math.abs(dy) < 0.08 ? '' : `0px ${dy.toFixed(2)}px`;
    if (e.scaleNode) {
      const s = e.scale.cur / 100;
      e.scaleNode.style.scale = Math.abs(s - 1) < 0.0015 ? '1' : s.toFixed(4);
    }
  }

  function frame(now) {
    raf = 0;
    const rawDt = lastAt ? (now - lastAt) / 1000 : 1 / 60;
    lastAt = now;
    const dt = Math.min(0.1, Math.max(0.001, rawDt));
    let stillMoving = false;
    for (const [node, e] of entries) {
      if (!node.isConnected) {
        entries.delete(node);
        continue;
      }
      if (!e.active) continue;
      e.posY.step(dt);
      e.scale.step(dt);
      applyDom(node, e);
      if (e.posY.arrived(0.08) && e.scale.arrived(0.04)) {
        e.active = false;
        node.style.translate = '';
      } else {
        stillMoving = true;
      }
    }
    if (stillMoving) {
      raf = requestAnimationFrame(frame);
    } else {
      lastAt = 0;
    }
  }

  function kick() {
    if (!raf && typeof requestAnimationFrame === 'function') {
      lastAt = 0;
      raf = requestAnimationFrame(frame);
    }
  }

  return {
    /** 同步定位到静止屏幕坐标 restY（初始化、窗口尺寸变化、手动浏览同步）。 */
    snapRow(node, restY, isCurrent = false, inactiveScale = 96.5) {
      if (!node) return;
      const targetScale = isCurrent ? 100 : inactiveScale;
      const e = ensure(node, restY, targetScale);
      e.restY = restY;
      e.posY.setPosition(restY);
      e.scale.setPosition(targetScale);
      e.active = false;
      node.style.translate = '';
      if (e.scaleNode) e.scaleNode.style.scale = isCurrent ? '1' : (inactiveScale / 100).toFixed(4);
    },
    /** 按 Apple Music 阶梯延迟排队更新目标屏幕坐标 restY 与焦点缩放。 */
    targetRow(
      node,
      restY,
      {
        fromY = null,
        isCurrent = false,
        wasCurrent = false,
        forceFrom = false,
        inactiveScale = 96.5,
        delayMs = 0,
        posPolicy = null,
      } = {},
    ) {
      if (!node) return;
      if (reduced() || typeof requestAnimationFrame !== 'function') {
        this.snapRow(node, restY, isCurrent, inactiveScale);
        return;
      }
      const startY = fromY != null ? fromY : restY;
      const startScale = wasCurrent ? 100 : inactiveScale;
      const targetScale = isCurrent ? 100 : inactiveScale;
      const existed = entries.has(node);
      const e = ensure(node, startY, startScale);
      if (!existed || !e.active || forceFrom) {
        if (fromY != null) e.posY.setPosition(fromY);
        if (!existed || forceFrom) e.scale.setPosition(startScale);
      }
      const delaySec = Math.max(0, delayMs) / 1000;
      const paramDelay = e.active && !forceFrom ? delaySec : 0;
      e.restY = restY;
      if (posPolicy) e.posY.setParams(posPolicy, paramDelay);
      e.posY.setTarget(restY, delaySec);
      e.scale.setTarget(targetScale, delaySec);
      e.active = true;
      applyDom(node, e);
      kick();
    },
    currentY(node) {
      const e = entries.get(node);
      return e ? e.posY.cur : null;
    },
    clear(node) {
      const e = entries.get(node);
      if (e) {
        e.active = false;
        e.posY.setPosition(e.restY);
      }
      if (node?.style) node.style.translate = '';
    },
    cancelAll() {
      if (raf) { cancelAnimationFrame(raf); raf = 0; }
      lastAt = 0;
      for (const [node, e] of entries) {
        e.active = false;
        if (node?.style) node.style.translate = '';
      }
      entries.clear();
    },
    activeCount() {
      let n = 0;
      for (const e of entries.values()) if (e.active) n++;
      return n;
    },
  };
}
