// 一次性情境器物 · 三件非传统形态工厂（纯原生 HTML/CSS/JS，零外链，严格遵循自留地零信任 CSP）
// 每件器物内嵌 <script type="application/json" id="hk-instrument-spec">，供宿主原地调整结构与退回上一版，
// 同时将用户操作状态独立存在隔离 KV（gravity_state / ribbon_state / tray_state），结构演化绝不丢用户数据。

export const TEMPLATE_META = {
  gravity: {
    kind: 'gravity',
    name: '空间重力天平',
    short: '重力天平',
    kvKey: 'gravity_state',
    brief: '二维感性引力场，拖放候选、显现劣势阴影线与一票否决',
    presets: [
      {
        label: '东京租房比较',
        title: '东京租房 · 四套房源重力天平',
        situation: '下周末前从 4 套里收束出 2 套预约实地看房',
        config: {
          xLeft: '安静通勤',
          xRight: '下北泽生活气息',
          yBottom: '预算松弛',
          yTop: '空间采光',
          items: [
            { id: 'g1', name: '下北泽南口 · 1K', detail: '步行 6 分 · 8.6 万', x: 76, y: 66 },
            { id: 'g2', name: '代代木上原 · 阁楼', detail: '朝南大窗 · 9.4 万', x: 54, y: 82 },
            { id: 'g3', name: '三轩茶屋 · 木造', detail: '7.4 万 · 略临巷口', x: 64, y: 42 },
            { id: 'g4', name: '中目黑沿河 · 2F', detail: '通勤直达 · 9.8 万', x: 34, y: 58 },
          ],
        },
      },
      {
        label: '挑研究方向',
        title: '下学期研究方向 · 感性天平',
        situation: '在论文稳妥度与个人兴奋度之间挑定一个主攻方向',
        config: {
          xLeft: '可复用工程沉淀',
          xRight: '前沿新颖感',
          yBottom: '周期可控',
          yTop: '长期直觉兴奋',
          items: [
            { id: 'r1', name: '交互式沙盒推理', detail: '已有原型底座', x: 78, y: 80 },
            { id: 'r2', name: '低延迟局部微调', detail: '基线清晰易发', x: 42, y: 52 },
            { id: 'r3', name: '多模态记忆压缩', detail: '算力需求偏高', x: 70, y: 46 },
            { id: 'r4', name: '工具调用形式验证', detail: '严谨但偏冷门', x: 36, y: 74 },
          ],
        },
      },
    ],
  },
  ribbon: {
    kind: 'ribbon',
    name: '呼吸光弦',
    short: '呼吸光弦',
    kvKey: 'ribbon_state',
    brief: '横贯画面的液态琥珀光带，拖节点调节奏、过渡浮追问、空格插卡壳钉',
    presets: [
      {
        label: '15 分钟及川研发表彩排',
        title: '15 分钟及川研发表 · 呼吸光弦',
        situation: '周五组会 15 分钟全流程演练，标记容易卡壳的转折句',
        config: {
          totalMinutes: 15,
          chapters: [
            { id: 'c1', title: '问题与切口', weight: 18, question: '现有方案已经能跑通，为什么非要多这一层？' },
            { id: 'c2', title: '结构与取舍', weight: 38, question: '删掉旧状态机后，极端边界下怎么保证不回弹？' },
            { id: 'c3', title: '实测与反例', weight: 28, question: '数据量放大十倍后，延迟还是线性吗？' },
            { id: 'c4', title: '边界与下一步', weight: 16, question: '哪一块这周就能上线，哪一块还要等前提？' },
          ],
        },
      },
      {
        label: '10 分钟设计评审走查',
        title: '10 分钟设计评审 · 呼吸光弦',
        situation: '控制开场背景不超过两分钟，把时间留给核心交互演示',
        config: {
          totalMinutes: 10,
          chapters: [
            { id: 'd1', title: '现状卡点', weight: 20, question: '这个痛点是高频发生还是偶发个案？' },
            { id: 'd2', title: '现场实操演示', weight: 45, question: '在手机窄屏和弱网下，这个动作还顺手吗？' },
            { id: 'd3', title: '取舍与回退', weight: 35, question: '如果不做这套改动，最小的替代解法是什么？' },
          ],
        },
      },
    ],
  },
  tray: {
    kind: 'tray',
    name: '暗房二选一淘汰盘',
    short: '暗房淘汰盘',
    kvKey: 'tray_state',
    brief: '不打星不填表，两张并置直觉二选一，记下犹豫时长收束真选',
    presets: [
      {
        label: '本月只收 1 张黑胶',
        title: '本月预算只收 1 张初回黑胶',
        situation: '涉谷唱片行看中 6 张盘，用直觉收束到今晚带走的那一张',
        config: {
          prompt: '如果本月只能带走一张，留哪张？',
          items: [
            { id: 'v1', name: 'Nujabes — Modal Soul', detail: '2005 初版 2LP · ¥7,800', note: '雨夜窗边的萨克斯采样', tone: 0 },
            { id: 'v2', name: '山下达郎 — For You', detail: '1982 带侧标 · ¥9,200', note: '海风与透明清脆吉他声场', tone: 1 },
            { id: 'v3', name: 'Lamp — ゆめ', detail: '限量彩胶再版 · ¥6,400', note: '傍晚微甜的室内爵士流行', tone: 2 },
            { id: 'v4', name: '青叶市子 — Windswept Adan', detail: '双黑胶原封 · ¥7,100', note: '潮汐与古典吉他的空气感', tone: 3 },
            { id: 'v5', name: '坂本龙一 — 1996', detail: '日版初回盘 · ¥8,600', note: '三重奏琴弦触键的呼吸', tone: 4 },
            { id: 'v6', name: 'Fishmans — Long Season', detail: '复刻重量盘 · ¥8,900', note: '35 分钟绵延的午后长梦', tone: 5 },
          ],
        },
      },
      {
        label: '挑 1 张本趟旅行底片',
        title: '挑出最想冲印的 1 张东京底片',
        situation: '把一卷 Portra 400 里最舍不得的一格挑出来装进桌面小画框',
        config: {
          prompt: '如果只能冲印装框这一格，留哪张？',
          items: [
            { id: 'p1', name: '下北泽黄昏电车', detail: 'Portra 400 · #14', note: '橘色逆光掠过铁道护栏', tone: 1 },
            { id: 'p2', name: '雨后井之头池', detail: 'Portra 400 · #21', note: '水面浮着湿润杉树倒影', tone: 3 },
            { id: 'p3', name: '谷中银座猫与台阶', detail: 'Portra 400 · #28', note: '长影子把石阶切成暖金色', tone: 0 },
            { id: 'p4', name: '深夜神保町书店窗', detail: 'Portra 400 · #33', note: '微黄钨丝灯下堆叠的旧书脊', tone: 4 },
          ],
        },
      },
    ],
  },
};

export function defaultConfig(kind, presetIndex = 0) {
  const meta = TEMPLATE_META[kind] || TEMPLATE_META.gravity;
  const preset = meta.presets[presetIndex] || meta.presets[0];
  return JSON.parse(JSON.stringify(preset.config));
}

export function getPreset(kind, presetIndex = 0) {
  const meta = TEMPLATE_META[kind] || TEMPLATE_META.gravity;
  return meta.presets[presetIndex] || meta.presets[0];
}

function escapeJsonForScript(obj) {
  return JSON.stringify(obj)
    .replace(/</g, '\\u003c')
    .replace(/>/g, '\\u003e')
    .replace(/&/g, '\\u0026')
    .replace(/\u2028/g, '\\u2028')
    .replace(/\u2029/g, '\\u2029');
}

export function extractSpecFromHtml(codeHtml = '') {
  const match = String(codeHtml || '').match(
    /<script[^>]*id=["']hk-instrument-spec["'][^>]*>([\s\S]*?)<\/script>/i,
  );
  if (!match) return null;
  try {
    const parsed = JSON.parse(match[1]);
    if (parsed && typeof parsed === 'object' && TEMPLATE_META[parsed.templateKind]) {
      return parsed;
    }
  } catch { /* ignore malformed spec */ }
  return null;
}

export function summarizeKvState(templateKind, config, kvMap = {}) {
  const parseJson = (key) => {
    const raw = kvMap?.[key];
    if (!raw) return null;
    if (typeof raw === 'object') return raw;
    try { return JSON.parse(raw); } catch { return null; }
  };

  if (templateKind === 'gravity') {
    const st = parseJson('gravity_state');
    const items = Array.isArray(config?.items) ? config.items : [];
    const pts = items.map((it) => {
      const saved = st?.points?.[it.id] || {};
      return {
        name: it.name,
        x: Number.isFinite(saved.x) ? saved.x : (Number.isFinite(it.x) ? it.x : 50),
        y: Number.isFinite(saved.y) ? saved.y : (Number.isFinite(it.y) ? it.y : 50),
        vetoed: Boolean(saved.vetoed),
      };
    });
    const alive = pts.filter((p) => !p.vetoed);
    const vetoedCount = pts.length - alive.length;
    alive.sort((a, b) => (b.x + b.y) - (a.x + a.y));
    const top = alive[0]?.name || '未选定';
    return vetoedCount > 0
      ? `天平收束：${top} 居首，一票否决 ${vetoedCount} 项`
      : `天平收束：${top} 居前（共 ${pts.length} 项）`;
  }

  if (templateKind === 'ribbon') {
    const st = parseJson('ribbon_state');
    const pins = Array.isArray(st?.pins) ? st.pins : [];
    const mins = Number(config?.totalMinutes || st?.totalMinutes || 15);
    const segs = Array.isArray(config?.chapters) ? config.chapters.length : 0;
    const notes = pins.map((p) => p.note).filter(Boolean).slice(0, 2);
    return pins.length
      ? `${mins} 分钟 ${segs} 段 · 标记 ${pins.length} 枚卡壳钉${notes.length ? `（${notes.join(' / ')}）` : ''}`
      : `${mins} 分钟 ${segs} 段彩排已完成节奏编排`;
  }

  if (templateKind === 'tray') {
    const st = parseJson('tray_state');
    const items = Array.isArray(config?.items) ? config.items : [];
    const byId = new Map(items.map((it) => [it.id, it.name]));
    const hist = Array.isArray(st?.history) ? st.history : [];
    if (st?.championId && byId.has(st.championId)) {
      const slowest = hist.reduce((m, h) => (h.ms > (m?.ms || 0) ? h : m), null);
      const sec = slowest ? ` · 最纠结 ${(slowest.ms / 1000).toFixed(1)}s` : '';
      return `真选收束：${byId.get(st.championId)}（${hist.length} 轮二选一${sec}）`;
    }
    return hist.length
      ? `暗房二选一进行至第 ${hist.length} 轮`
      : `暗房候选 ${items.length} 张待挑选`;
  }
  return '';
}

const SHARED_SANDBOX_BASE_CSS = `
*{box-sizing:border-box}
[hidden]{display:none!important}
html,body{margin:0;padding:0;width:100%;height:100%;background:transparent;color:var(--hk-text);font:14px/1.5 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;overflow-x:clip}
button,input{font:inherit;color:inherit}
button{appearance:none;border:0;background:transparent;cursor:default;touch-action:manipulation}
:focus-visible{outline:2px solid var(--hk-accent);outline-offset:2px}
.num{font-variant-numeric:tabular-nums}
.pill{display:inline-flex;align-items:center;justify-content:center;gap:6px;min-height:32px;padding:0 12px;border-radius:999px;background:var(--hk-surface);color:var(--hk-text);font-size:12.5px;font-weight:580;white-space:nowrap;transition:background-color .14s ease,opacity .14s ease}
.pill:hover:not(:disabled){background:var(--hk-line)}
.pill:disabled{opacity:.42}
.pill.is-accent{background:var(--hk-accent);color:var(--hk-on-accent);font-weight:650}
.pill.is-soft{background:color-mix(in srgb,var(--hk-accent) 16%,transparent);color:var(--hk-accent)}
.ro-tag{display:none;align-items:center;gap:5px;font-size:11.5px;font-weight:600;color:var(--hk-accent);padding:3px 9px;border-radius:999px;background:color-mix(in srgb,var(--hk-accent) 14%,transparent)}
html[data-hk-readonly="1"] .ro-tag{display:inline-flex}
@media(prefers-reduced-motion:reduce){*,*::before,*::after{animation:none!important;transition:none!important}}
`;

const SHARED_BRIDGE_JS = `
const SPEC = JSON.parse(document.getElementById('hk-instrument-spec').textContent);
const bridge = (() => {
  let seq = 0;
  const pending = new Map();
  let readonly = document.documentElement.dataset.hkReadonly === '1';
  const modeCbs = new Set();
  window.addEventListener('message', (e) => {
    if (e.source !== window.parent || !e.data || typeof e.data !== 'object') return;
    const d = e.data;
    if (d.type === 'hk-ephemeral-mode') {
      readonly = Boolean(d.readonly);
      document.documentElement.dataset.hkReadonly = readonly ? '1' : '0';
      modeCbs.forEach((fn) => fn({ readonly }));
      return;
    }
    if (d.reqId && pending.has(d.reqId)) {
      const { resolve } = pending.get(d.reqId);
      pending.delete(d.reqId);
      resolve(d);
    }
  });
  function call(type, payload) {
    return new Promise((resolve) => {
      const reqId = 'm_' + (++seq) + '_' + Math.random().toString(36).slice(2, 6);
      pending.set(reqId, { resolve });
      setTimeout(() => {
        if (pending.has(reqId)) {
          pending.delete(reqId);
          resolve({ ok: false, timeout: true });
        }
      }, 4500);
      parent.postMessage(Object.assign({ type, reqId }, payload || {}), '*');
    });
  }
  return {
    get: (key) => call('kv.get', { key }),
    set: (key, val) => {
      if (readonly) return Promise.resolve({ ok: false, error: 'archived_readonly' });
      return call('kv.set', { key, value: typeof val === 'string' ? val : JSON.stringify(val) });
    },
    context: () => call('context.read_safe'),
    tell: (text) => parent.postMessage({ type: 'talk.tell_nijika', text: String(text || '') }, '*'),
    isReadonly: () => readonly,
    onMode: (fn) => { modeCbs.add(fn); },
  };
})();
`;

function buildGravityHtml(rawConfig) {
  const cfg = {
    xLeft: String(rawConfig?.xLeft || '安静通勤').slice(0, 24),
    xRight: String(rawConfig?.xRight || '下北泽生活气息').slice(0, 24),
    yBottom: String(rawConfig?.yBottom || '预算松弛').slice(0, 24),
    yTop: String(rawConfig?.yTop || '空间采光').slice(0, 24),
    items: (Array.isArray(rawConfig?.items) ? rawConfig.items : defaultConfig('gravity').items)
      .slice(0, 12)
      .map((it, idx) => ({
        id: String(it.id || `g${idx + 1}`),
        name: String(it.name || `候选 ${idx + 1}`).slice(0, 32),
        detail: String(it.detail || '').slice(0, 48),
        x: Number.isFinite(Number(it.x)) ? Math.max(8, Math.min(92, Number(it.x))) : 28 + ((idx * 19) % 52),
        y: Number.isFinite(Number(it.y)) ? Math.max(10, Math.min(90, Number(it.y))) : 30 + ((idx * 23) % 50),
      })),
  };
  const specJson = escapeJsonForScript({ templateKind: 'gravity', config: cfg });
  return `<style>
${SHARED_SANDBOX_BASE_CSS}
.g-app{height:100%;min-height:100%;display:grid;grid-template-rows:auto minmax(280px,1fr) auto;padding:12px 18px 14px;gap:10px}
.g-top{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap}
.g-lead{display:flex;align-items:center;gap:8px;flex-wrap:wrap;font-size:12.5px;color:var(--hk-muted)}
.g-lead strong{color:var(--hk-text);font-weight:620}
.g-field{position:relative;width:100%;height:100%;min-height:300px;border-radius:16px;overflow:hidden;background:radial-gradient(circle at 92% 8%,color-mix(in srgb,var(--hk-accent) 16%,transparent) 0%,color-mix(in srgb,var(--hk-accent) 5%,transparent) 34%,transparent 68%),var(--hk-surface);touch-action:none;user-select:none}
.g-svg{position:absolute;inset:0;width:100%;height:100%;pointer-events:none}
.g-axis{position:absolute;font-size:11.5px;font-weight:580;color:var(--hk-muted);letter-spacing:.01em;pointer-events:none;max-width:44%;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.g-ax-top{top:10px;left:50%;transform:translateX(-50%)}
.g-ax-bottom{bottom:10px;left:50%;transform:translateX(-50%)}
.g-ax-left{left:12px;top:50%;transform:translateY(-50%)}
.g-ax-right{right:12px;top:50%;transform:translateY(-50%);text-align:right;color:var(--hk-text)}
.g-pole{position:absolute;top:10px;right:12px;font-size:11px;color:var(--hk-accent);opacity:.85;pointer-events:none}
.g-dot{position:absolute;transform:translate(-50%,-50%);display:flex;align-items:center;gap:7px;padding:6px 11px 6px 8px;border-radius:999px;background:var(--hk-field);border:1px solid var(--hk-line);color:var(--hk-text);max-width:210px;cursor:grab;transition:opacity .16s ease,border-color .16s ease,box-shadow .16s ease}
.g-dot:active{cursor:grabbing}
html[data-hk-readonly="1"] .g-dot{cursor:default}
.g-orb{width:11px;height:11px;border-radius:50%;flex:none;background:var(--hk-text);opacity:.86;position:relative;transition:transform .14s ease,background-color .14s ease}
.g-dot.is-front .g-orb{background:var(--hk-accent);box-shadow:0 0 0 4px color-mix(in srgb,var(--hk-accent) 24%,transparent)}
.g-dot.is-dominated{opacity:.56}
.g-dot.is-dominated .g-orb{opacity:.55}
.g-dot.is-selected{border-color:var(--hk-accent);box-shadow:0 6px 22px rgba(0,0,0,.22);z-index:5}
.g-dot.is-vetoed{opacity:.44;border-style:dashed}
.g-dot.is-vetoed .g-orb{background:transparent;border:1.5px dashed var(--hk-muted);box-shadow:none}
.g-dot.is-vetoed .g-name{text-decoration:line-through;color:var(--hk-muted)}
.g-name{font-size:12.5px;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.g-foot{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;padding-top:8px;border-top:1px solid var(--hk-line)}
.g-sel-info{display:flex;align-items:center;gap:8px;flex-wrap:wrap;min-width:0;flex:1 1 240px}
.g-sel-title{font-weight:640;font-size:13.5px}
.g-sel-meta{font-size:12px;color:var(--hk-muted)}
.g-note{flex:1 1 160px;min-width:130px;max-width:300px;min-height:32px;padding:4px 10px;border-radius:999px;border:1px solid var(--hk-line);background:var(--hk-field);font-size:12.5px}
.g-note[readonly]{opacity:.72}
.g-acts{display:flex;align-items:center;gap:6px;flex-wrap:wrap}
@media(max-width:640px){
  .g-app{padding:10px 10px 12px}
  .g-dot{padding:5px 9px 5px 7px;max-width:160px}
  .g-name{font-size:12px}
  .g-note{max-width:none;width:100%}
}
</style>
<div class="g-app">
  <div class="g-top">
    <div class="g-lead" id="g-lead">拖动圆点定位手感 · 双击或按 V 一票否决</div>
    <div style="display:flex;align-items:center;gap:6px">
      <span class="ro-tag">只读封存</span>
      <button id="g-tell" class="pill" type="button">带给虹夏</button>
    </div>
  </div>
  <div id="g-field" class="g-field" role="application" aria-label="空间重力天平二维画布">
    <svg id="g-svg" class="g-svg" viewBox="0 0 1000 600" preserveAspectRatio="none" aria-hidden="true"></svg>
    <span class="g-axis g-ax-top" id="ax-top"></span>
    <span class="g-axis g-ax-bottom" id="ax-bottom"></span>
    <span class="g-axis g-ax-left" id="ax-left"></span>
    <span class="g-axis g-ax-right" id="ax-right"></span>
    <span class="g-pole">理想引力极 ↗</span>
    <div id="g-nodes"></div>
  </div>
  <div class="g-foot">
    <div class="g-sel-info">
      <span id="g-sel-title" class="g-sel-title"></span>
      <span id="g-sel-meta" class="g-sel-meta num"></span>
      <input id="g-note" class="g-note" type="text" maxlength="60" placeholder="记一句直觉或一票否决理由">
    </div>
    <div class="g-acts">
      <button id="g-veto" class="pill" type="button">一票否决</button>
    </div>
  </div>
</div>
<script type="application/json" id="hk-instrument-spec">${specJson}</script>
<script>
${SHARED_BRIDGE_JS}
(() => {
  const cfg = SPEC.config;
  const field = document.getElementById('g-field');
  const svg = document.getElementById('g-svg');
  const nodesWrap = document.getElementById('g-nodes');
  const leadEl = document.getElementById('g-lead');
  const selTitle = document.getElementById('g-sel-title');
  const selMeta = document.getElementById('g-sel-meta');
  const noteInput = document.getElementById('g-note');
  const vetoBtn = document.getElementById('g-veto');
  const tellBtn = document.getElementById('g-tell');

  document.getElementById('ax-top').textContent = cfg.yTop;
  document.getElementById('ax-bottom').textContent = cfg.yBottom;
  document.getElementById('ax-left').textContent = cfg.xLeft;
  document.getElementById('ax-right').textContent = cfg.xRight;

  const state = { points: {}, selectedId: cfg.items[0]?.id || '' };
  for (const it of cfg.items) {
    state.points[it.id] = { x: it.x, y: it.y, vetoed: false, note: '' };
  }

  let saveTimer = 0;
  function persist(immediate = false) {
    if (bridge.isReadonly()) return;
    clearTimeout(saveTimer);
    const payload = { points: state.points, selectedId: state.selectedId, updatedAt: Date.now() };
    if (immediate) bridge.set('gravity_state', payload);
    else saveTimer = setTimeout(() => bridge.set('gravity_state', payload), 220);
  }

  function analyze() {
    const alive = cfg.items.filter((it) => !state.points[it.id]?.vetoed);
    const dominatedBy = new Map();
    const edges = [];
    for (const a of alive) {
      const pa = state.points[a.id];
      for (const b of alive) {
        if (a.id === b.id) continue;
        const pb = state.points[b.id];
        if (pa.x >= pb.x && pa.y >= pb.y && (pa.x > pb.x || pa.y > pb.y)) {
          edges.push({ from: a.id, to: b.id });
          if (!dominatedBy.has(b.id)) dominatedBy.set(b.id, a.id);
        }
      }
    }
    const front = alive.filter((it) => !dominatedBy.has(it.id))
      .sort((a, b) => state.points[a.id].x - state.points[b.id].x);
    return { alive, dominatedBy, edges, front };
  }

  function renderSvg(info) {
    const W = 1000, H = 600;
    const px = (x) => (x / 100) * W;
    const py = (y) => ((100 - y) / 100) * H;
    let out = '';
    out += '<line x1="500" y1="34" x2="500" y2="566" stroke="currentColor" stroke-opacity="0.09" stroke-width="1"/>';
    out += '<line x1="34" y1="300" x2="966" y2="300" stroke="currentColor" stroke-opacity="0.09" stroke-width="1"/>';
    const rings = [170, 320, 480, 650];
    rings.forEach((r, idx) => {
      out += '<circle cx="940" cy="48" r="' + r + '" fill="none" stroke="var(--hk-accent)" stroke-opacity="' + (0.17 - idx * 0.032).toFixed(3) + '" stroke-width="1.2"/>';
    });
    if (info.front.length >= 2) {
      const pts = info.front.map((it) => px(state.points[it.id].x).toFixed(1) + ',' + py(state.points[it.id].y).toFixed(1)).join(' ');
      out += '<polyline points="' + pts + '" fill="none" stroke="var(--hk-accent)" stroke-opacity="0.34" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>';
    }
    for (const edge of info.edges) {
      const a = state.points[edge.from], b = state.points[edge.to];
      const x1 = px(a.x), y1 = py(a.y), x2 = px(b.x), y2 = py(b.y);
      const cx = (x1 + x2) / 2 + (y2 - y1) * 0.14;
      const cy = (y1 + y2) / 2 - (x2 - x1) * 0.14;
      out += '<path d="M ' + x1.toFixed(1) + ' ' + y1.toFixed(1) + ' Q ' + cx.toFixed(1) + ' ' + cy.toFixed(1) + ' ' + x2.toFixed(1) + ' ' + y2.toFixed(1) + '" fill="none" stroke="currentColor" stroke-opacity="0.22" stroke-width="1.4" stroke-dasharray="5 5"/>';
    }
    svg.innerHTML = out;
  }

  const nodeEls = new Map();
  let noteFor = null;
  function syncInspector(info) {
    const it = cfg.items.find((x) => x.id === state.selectedId) || cfg.items[0];
    if (!it) return;
    state.selectedId = it.id;
    const p = state.points[it.id];
    const ro = bridge.isReadonly();
    selTitle.textContent = it.name;
    const status = p.vetoed ? '已一票否决' : (info.dominatedBy.has(it.id) ? '处于劣势阴影' : '非劣前沿');
    selMeta.textContent = (it.detail ? it.detail + ' · ' : '') + cfg.xRight + ' ' + Math.round(p.x) + ' / ' + cfg.yTop + ' ' + Math.round(p.y) + ' · ' + status;
    if (noteFor !== it.id || document.activeElement !== noteInput) noteInput.value = p.note || '';
    noteFor = it.id;
    noteInput.readOnly = ro;
    vetoBtn.disabled = ro;
    vetoBtn.textContent = p.vetoed ? '撤销一票否决' : '一票否决';
    vetoBtn.className = p.vetoed ? 'pill is-soft' : 'pill';

    const frontNames = info.front.map((x) => x.name).slice(0, 2);
    const vetoCount = cfg.items.length - info.alive.length;
    if (frontNames.length) {
      leadEl.textContent = '';
      const strong = document.createElement('strong');
      strong.textContent = frontNames.join(' / ');
      leadEl.append(
        document.createTextNode('当前前沿：'),
        strong,
        document.createTextNode(vetoCount ? ' · 已否决 ' + vetoCount + ' 项' : ''),
      );
    } else {
      leadEl.textContent = '全部候选已否决，可点击某项撤销';
    }
  }

  function renderAll() {
    const info = analyze();
    renderSvg(info);
    for (const it of cfg.items) {
      const el = nodeEls.get(it.id);
      if (!el) continue;
      const p = state.points[it.id];
      el.style.left = p.x.toFixed(2) + '%';
      el.style.top = (100 - p.y).toFixed(2) + '%';
      el.classList.toggle('is-selected', it.id === state.selectedId);
      el.setAttribute('aria-pressed', String(it.id === state.selectedId));
      el.classList.toggle('is-vetoed', Boolean(p.vetoed));
      el.classList.toggle('is-dominated', !p.vetoed && info.dominatedBy.has(it.id));
      el.classList.toggle('is-front', !p.vetoed && !info.dominatedBy.has(it.id));
    }
    syncInspector(info);
  }

  function buildNodes() {
    nodesWrap.replaceChildren();
    nodeEls.clear();
    for (const it of cfg.items) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'g-dot';
      btn.setAttribute('aria-label', it.name + '，方向键微调，按 V 切换一票否决');
      const orb = document.createElement('span');
      orb.className = 'g-orb';
      const label = document.createElement('span');
      label.className = 'g-name';
      label.textContent = it.name;
      btn.append(orb, label);

      let dragging = false;
      let moved = false;
      let pointerId = null;

      const select = () => {
        if (state.selectedId === it.id) return;
        state.selectedId = it.id;
        renderAll();
      };
      btn.addEventListener('click', select);
      btn.addEventListener('pointerdown', (ev) => {
        select();
        if (bridge.isReadonly()) return;
        dragging = true;
        moved = false;
        pointerId = ev.pointerId;
        btn.setPointerCapture(pointerId);
      });

      btn.addEventListener('pointermove', (ev) => {
        if (!dragging || ev.pointerId !== pointerId || bridge.isReadonly()) return;
        const rect = field.getBoundingClientRect();
        if (!rect.width || !rect.height) return;
        const nx = Math.max(6, Math.min(94, ((ev.clientX - rect.left) / rect.width) * 100));
        const ny = Math.max(8, Math.min(92, (1 - (ev.clientY - rect.top) / rect.height) * 100));
        state.points[it.id].x = Math.round(nx * 10) / 10;
        state.points[it.id].y = Math.round(ny * 10) / 10;
        moved = true;
        renderAll();
        persist(false);
      });

      const endDrag = (ev) => {
        if (!dragging || ev.pointerId !== pointerId) return;
        dragging = false;
        try { btn.releasePointerCapture(pointerId); } catch {}
        pointerId = null;
        if (moved) persist(true);
      };
      btn.addEventListener('pointerup', endDrag);
      btn.addEventListener('pointercancel', endDrag);

      btn.addEventListener('dblclick', () => {
        if (bridge.isReadonly()) return;
        state.points[it.id].vetoed = !state.points[it.id].vetoed;
        renderAll();
        persist(true);
      });

      btn.addEventListener('keydown', (ev) => {
        if (bridge.isReadonly() || !['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'v', 'V'].includes(ev.key)) return;
        state.selectedId = it.id;
        const step = ev.shiftKey ? 8 : 3;
        const p = state.points[it.id];
        if (ev.key === 'ArrowLeft') { ev.preventDefault(); p.x = Math.max(6, p.x - step); renderAll(); persist(true); }
        else if (ev.key === 'ArrowRight') { ev.preventDefault(); p.x = Math.min(94, p.x + step); renderAll(); persist(true); }
        else if (ev.key === 'ArrowUp') { ev.preventDefault(); p.y = Math.min(92, p.y + step); renderAll(); persist(true); }
        else if (ev.key === 'ArrowDown') { ev.preventDefault(); p.y = Math.max(8, p.y - step); renderAll(); persist(true); }
        else if (ev.key === 'v' || ev.key === 'V') { ev.preventDefault(); p.vetoed = !p.vetoed; renderAll(); persist(true); }
      });

      nodesWrap.append(btn);
      nodeEls.set(it.id, btn);
    }
  }

  noteInput.addEventListener('input', () => {
    if (bridge.isReadonly() || !state.selectedId) return;
    state.points[state.selectedId].note = noteInput.value.slice(0, 60);
    persist(false);
  });

  vetoBtn.addEventListener('click', () => {
    if (bridge.isReadonly() || !state.selectedId) return;
    state.points[state.selectedId].vetoed = !state.points[state.selectedId].vetoed;
    renderAll();
    persist(true);
  });

  tellBtn.addEventListener('click', () => {
    const info = analyze();
    const top = info.front.map((x) => x.name).join('、') || '暂无';
    const vetoed = cfg.items.filter((x) => state.points[x.id]?.vetoed).map((x) => x.name);
    bridge.tell('我在空间重力天平里收束了这几个选项：前沿是 ' + top + (vetoed.length ? '，已一票否决 ' + vetoed.join('、') : '') + '。');
  });

  bridge.onMode(() => renderAll());
  buildNodes();
  renderAll();

  Promise.all([bridge.get('gravity_state'), bridge.context()]).then(([kvRes, ctxRes]) => {
    if (ctxRes?.context?.readonly) {
      document.documentElement.dataset.hkReadonly = '1';
    }
    if (kvRes?.ok && kvRes.value) {
      try {
        const saved = JSON.parse(kvRes.value);
        if (saved?.points && typeof saved.points === 'object') {
          for (const it of cfg.items) {
            const sp = saved.points[it.id];
            if (!sp) continue;
            if (Number.isFinite(Number(sp.x))) state.points[it.id].x = Math.max(6, Math.min(94, Number(sp.x)));
            if (Number.isFinite(Number(sp.y))) state.points[it.id].y = Math.max(8, Math.min(92, Number(sp.y)));
            state.points[it.id].vetoed = Boolean(sp.vetoed);
            if (typeof sp.note === 'string') state.points[it.id].note = sp.note.slice(0, 60);
          }
        }
        if (saved?.selectedId && state.points[saved.selectedId]) state.selectedId = saved.selectedId;
      } catch {}
    }
    renderAll();
  });
})();
</script>`;
}

function buildRibbonHtml(rawConfig) {
  const totalMinutes = Math.max(2, Math.min(90, Number(rawConfig?.totalMinutes || 15)));
  const rawChapters = Array.isArray(rawConfig?.chapters) && rawConfig.chapters.length >= 2
    ? rawConfig.chapters
    : defaultConfig('ribbon').chapters;
  const sumW = rawChapters.reduce((acc, c) => acc + Math.max(5, Number(c.weight || 25)), 0) || 100;
  const chapters = rawChapters.slice(0, 8).map((c, idx) => ({
    id: String(c.id || `c${idx + 1}`),
    title: String(c.title || `第 ${idx + 1} 段`).slice(0, 28),
    weight: Math.round((Math.max(5, Number(c.weight || 25)) / sumW) * 1000) / 10,
    question: String(c.question || '这一段如果只能保留一个结论，是什么？').slice(0, 90),
  }));
  const cfg = { totalMinutes, chapters };
  const specJson = escapeJsonForScript({ templateKind: 'ribbon', config: cfg });

  return `<style>
${SHARED_SANDBOX_BASE_CSS}
.r-app{height:100%;min-height:100%;display:grid;grid-template-rows:auto minmax(0,1fr) auto;padding:16px 20px 14px;gap:14px}
.r-top{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap}
.r-clock{display:flex;align-items:baseline;gap:10px}
.r-elapsed{font-size:28px;font-weight:680;letter-spacing:-.03em;line-height:1}
.r-total{font-size:13px;color:var(--hk-muted)}
.r-controls{display:flex;align-items:center;gap:6px;flex-wrap:wrap}
.r-center{display:flex;flex-direction:column;justify-content:center;gap:18px;min-height:220px}
.r-segs-head{position:relative;height:40px;width:100%}
.r-seg-btn{position:absolute;top:0;bottom:0;text-align:left;padding:0 8px 0 4px;display:flex;flex-direction:column;justify-content:flex-end;gap:1px;overflow:hidden;border-left:1px solid var(--hk-line);opacity:.66;transition:opacity .16s ease}
.r-seg-btn:first-child{border-left:0}
.r-seg-btn.is-now{opacity:1}
.r-seg-btn strong{font-size:12.5px;font-weight:620;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.r-seg-btn.is-now strong{color:var(--hk-accent)}
.r-seg-btn span{font-size:11px;color:var(--hk-muted)}
.r-track-wrap{position:relative;height:112px;width:100%;user-select:none;touch-action:none}
.r-svg{width:100%;height:100%;display:block;overflow:visible}
.r-breath{transform-origin:center;animation:rPulse 4.2s ease-in-out infinite}
.r-track-wrap:not(.is-playing) .r-breath{animation-play-state:paused}
@keyframes rPulse{0%,100%{opacity:.82}50%{opacity:1}}
.r-divider{position:absolute;top:14px;bottom:14px;width:24px;margin-left:-12px;display:flex;align-items:center;justify-content:center;cursor:ew-resize;z-index:4}
html[data-hk-readonly="1"] .r-divider{cursor:default}
.r-divider::after{content:"";width:2px;height:44px;border-radius:999px;background:var(--hk-line);transition:background-color .14s ease,height .14s ease}
.r-divider:hover::after,.r-divider:focus-visible::after{background:var(--hk-accent);height:56px}
.r-pin-dot{position:absolute;top:16px;width:22px;height:80px;margin-left:-11px;z-index:5;display:flex;flex-direction:column;align-items:center}
.r-pin-head{width:9px;height:9px;border-radius:50%;background:var(--hk-accent);box-shadow:0 0 0 3px color-mix(in srgb,var(--hk-accent) 24%,transparent)}
.r-pin-stem{width:1.5px;flex:1;background:linear-gradient(to bottom,var(--hk-accent),transparent)}
.r-pin-dot.is-sel .r-pin-head{transform:scale(1.35)}
.r-question{min-height:54px;padding:12px 16px;border-radius:14px;background:var(--hk-surface);display:flex;flex-direction:column;gap:4px;transition:opacity .28s ease}
.r-question.is-dim{opacity:.52}
.r-q-kicker{font-size:11px;color:var(--hk-accent);font-weight:620;letter-spacing:.02em}
.r-q-text{font-size:15px;font-weight:560;line-height:1.45}
.r-pin-editor{display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding:8px 12px;border-radius:12px;background:var(--hk-surface)}
.r-pin-editor input{flex:1 1 180px;min-height:34px;padding:4px 10px;border-radius:999px;border:1px solid var(--hk-line);background:var(--hk-field);font-size:13px}
.r-pins-strip{display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding-top:10px;border-top:1px solid var(--hk-line);min-height:42px}
.r-pin-chip{display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border-radius:999px;background:var(--hk-surface);font-size:12px}
.r-pin-chip.is-sel{background:color-mix(in srgb,var(--hk-accent) 18%,transparent);color:var(--hk-accent)}
.r-hint{font-size:12px;color:var(--hk-muted)}
@media(max-width:640px){
  .r-app{padding:12px 12px 14px}
  .r-elapsed{font-size:24px}
  .r-seg-btn strong{font-size:11.5px}
  .r-q-text{font-size:14px}
}
</style>
<div class="r-app">
  <div class="r-top">
    <div class="r-clock">
      <span id="r-elapsed" class="r-elapsed num">00:00</span>
      <span id="r-total" class="r-total num"></span>
      <span class="ro-tag">只读封存</span>
    </div>
    <div class="r-controls">
      <button id="r-play" class="pill is-accent" type="button">开讲</button>
      <button id="r-pin-btn" class="pill is-soft" type="button">插卡壳钉 · 空格</button>
      <button id="r-speed" class="pill" type="button">1× 实速</button>
      <button id="r-reset" class="pill" type="button">归零</button>
      <button id="r-tell" class="pill" type="button">带给虹夏</button>
    </div>
  </div>

  <div class="r-center">
    <div>
      <div id="r-segs-head" class="r-segs-head"></div>
      <div id="r-track" class="r-track-wrap" role="slider" tabindex="0" aria-label="呼吸光弦演练进度" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0">
        <svg id="r-svg" class="r-svg" viewBox="0 0 1000 112" preserveAspectRatio="none" aria-hidden="true"></svg>
        <div id="r-handles"></div>
        <div id="r-pin-markers"></div>
      </div>
    </div>

    <div id="r-question" class="r-question is-dim">
      <span id="r-q-kicker" class="r-q-kicker">过渡追问</span>
      <span id="r-q-text" class="r-q-text"></span>
    </div>

    <div id="r-pin-editor" class="r-pin-editor" hidden>
      <span id="r-pin-time" class="num" style="font-size:12px;color:var(--hk-accent);font-weight:620"></span>
      <input id="r-pin-input" type="text" maxlength="16" placeholder="8 字短记卡在哪（回车落钉）">
      <button id="r-pin-del" class="pill" type="button">拔掉这枚钉</button>
    </div>
  </div>

  <div id="r-pins-strip" class="r-pins-strip"></div>
</div>
<script type="application/json" id="hk-instrument-spec">${specJson}</script>
<script>
${SHARED_BRIDGE_JS}
(() => {
  const cfg = SPEC.config;
  const elapsedEl = document.getElementById('r-elapsed');
  const totalEl = document.getElementById('r-total');
  const playBtn = document.getElementById('r-play');
  const pinBtn = document.getElementById('r-pin-btn');
  const speedBtn = document.getElementById('r-speed');
  const resetBtn = document.getElementById('r-reset');
  const tellBtn = document.getElementById('r-tell');
  const segsHead = document.getElementById('r-segs-head');
  const trackWrap = document.getElementById('r-track');
  const svg = document.getElementById('r-svg');
  const handlesWrap = document.getElementById('r-handles');
  const markersWrap = document.getElementById('r-pin-markers');
  const qBox = document.getElementById('r-question');
  const qKicker = document.getElementById('r-q-kicker');
  const qText = document.getElementById('r-q-text');
  const pinEditor = document.getElementById('r-pin-editor');
  const pinTime = document.getElementById('r-pin-time');
  const pinInput = document.getElementById('r-pin-input');
  const pinDel = document.getElementById('r-pin-del');
  const pinsStrip = document.getElementById('r-pins-strip');

  const totalSec = cfg.totalMinutes * 60;
  totalEl.textContent = '/ ' + cfg.totalMinutes + ' 分钟';

  const state = {
    weights: Object.fromEntries(cfg.chapters.map((c) => [c.id, c.weight])),
    pins: [],
    progress: 0,
    selectedPinId: '',
    playing: false,
    speed: 1,
  };

  let saveTimer = 0;
  function persist(immediate = false) {
    if (bridge.isReadonly()) return;
    clearTimeout(saveTimer);
    const payload = {
      weights: state.weights,
      pins: state.pins,
      progress: Math.round(state.progress * 10000) / 10000,
      totalMinutes: cfg.totalMinutes,
      updatedAt: Date.now(),
    };
    if (immediate) bridge.set('ribbon_state', payload);
    else saveTimer = setTimeout(() => bridge.set('ribbon_state', payload), 250);
  }

  function fmtTime(sec) {
    const s = Math.max(0, Math.round(sec));
    const m = Math.floor(s / 60);
    const r = s % 60;
    return String(m).padStart(2, '0') + ':' + String(r).padStart(2, '0');
  }

  function layoutSegments() {
    const raw = cfg.chapters.map((c) => Math.max(8, Number(state.weights[c.id] ?? c.weight) || 10));
    const sum = raw.reduce((a, b) => a + b, 0) || 100;
    let cursor = 0;
    return cfg.chapters.map((c, idx) => {
      const ratio = raw[idx] / sum;
      const start = cursor;
      cursor += ratio;
      const end = idx === cfg.chapters.length - 1 ? 1 : cursor;
      return { ...c, ratio, start, end, minutes: (ratio * cfg.totalMinutes) };
    });
  }

  function activeSegment(segs, t) {
    for (const seg of segs) {
      if (t <= seg.end + 1e-6) return seg;
    }
    return segs[segs.length - 1];
  }

  function renderSvg(segs) {
    const W = 1000, H = 112, mid = 56;
    const xPos = Math.max(0, Math.min(W, state.progress * W));
    const wave = 'M 0 ' + mid + ' Q 125 ' + (mid - 7) + ' 250 ' + mid + ' T 500 ' + mid + ' T 750 ' + mid + ' T 1000 ' + mid;
    let out = '<defs>';
    out += '<linearGradient id="amberFlow" x1="0%" y1="0%" x2="100%" y2="0%">';
    out += '<stop offset="0%" stop-color="var(--hk-accent)" stop-opacity="0.32"/>';
    out += '<stop offset="78%" stop-color="var(--hk-accent)" stop-opacity="0.92"/>';
    out += '<stop offset="100%" stop-color="var(--hk-accent)" stop-opacity="1"/>';
    out += '</linearGradient>';
    out += '<clipPath id="progClip"><rect x="0" y="0" width="' + xPos.toFixed(1) + '" height="' + H + '"/></clipPath>';
    out += '</defs>';
    // 柔暗基底弦
    out += '<path d="' + wave + '" fill="none" stroke="var(--hk-line)" stroke-width="14" stroke-linecap="round"/>';
    out += '<path d="' + wave + '" fill="none" stroke="var(--hk-line)" stroke-width="2" stroke-linecap="round"/>';
    // 流过的液态琥珀光带
    out += '<g clip-path="url(#progClip)" class="r-breath">';
    out += '<path d="' + wave + '" fill="none" stroke="var(--hk-accent)" stroke-opacity="0.22" stroke-width="26" stroke-linecap="round"/>';
    out += '<path d="' + wave + '" fill="none" stroke="url(#amberFlow)" stroke-width="8" stroke-linecap="round"/>';
    out += '</g>';
    // 章节过渡刻度微光
    for (let i = 1; i < segs.length; i++) {
      const bx = (segs[i].start * W).toFixed(1);
      out += '<line x1="' + bx + '" y1="30" x2="' + bx + '" y2="82" stroke="var(--hk-text)" stroke-opacity="0.18" stroke-width="1.2" stroke-dasharray="3 4"/>';
    }
    // 当前光晕节点
    out += '<circle cx="' + xPos.toFixed(1) + '" cy="' + mid + '" r="15" fill="var(--hk-accent)" fill-opacity="0.18"/>';
    out += '<circle cx="' + xPos.toFixed(1) + '" cy="' + mid + '" r="5.5" fill="var(--hk-accent)"/>';
    svg.innerHTML = out;
  }

  const handleEls = [];
  function buildHandles() {
    handlesWrap.replaceChildren();
    handleEls.length = 0;
    for (let i = 1; i < cfg.chapters.length; i++) {
      const idx = i;
      const div = document.createElement('button');
      div.type = 'button';
      div.className = 'r-divider';
      let dragging = false, pid = null, dragBounds = null;
      div.addEventListener('pointerdown', (ev) => {
        if (bridge.isReadonly()) return;
        ev.stopPropagation();
        const segsNow = layoutSegments();
        const leftSeg = segsNow[idx - 1], rightSeg = segsNow[idx];
        dragBounds = {
          leftId: leftSeg.id,
          rightId: rightSeg.id,
          start: leftSeg.start,
          end: rightSeg.end,
          pairSum: (Number(state.weights[leftSeg.id]) || leftSeg.weight) + (Number(state.weights[rightSeg.id]) || rightSeg.weight),
        };
        dragging = true;
        pid = ev.pointerId;
        div.setPointerCapture(pid);
      });
      div.addEventListener('pointermove', (ev) => {
        if (!dragging || ev.pointerId !== pid || !dragBounds || bridge.isReadonly()) return;
        const rect = trackWrap.getBoundingClientRect();
        if (!rect.width) return;
        const span = dragBounds.end - dragBounds.start;
        if (span <= 0.16) return;
        const minGap = Math.min(0.08, span * 0.25);
        const t = Math.max(dragBounds.start + minGap, Math.min(dragBounds.end - minGap, (ev.clientX - rect.left) / rect.width));
        const leftFrac = (t - dragBounds.start) / span;
        state.weights[dragBounds.leftId] = Math.round(dragBounds.pairSum * leftFrac * 10) / 10;
        state.weights[dragBounds.rightId] = Math.round(dragBounds.pairSum * (1 - leftFrac) * 10) / 10;
        renderAll();
        persist(false);
      });
      const finish = (ev) => {
        if (!dragging || ev.pointerId !== pid) return;
        dragging = false;
        dragBounds = null;
        try { div.releasePointerCapture(pid); } catch {}
        pid = null;
        persist(true);
      };
      div.addEventListener('pointerup', finish);
      div.addEventListener('pointercancel', finish);
      div.addEventListener('keydown', (ev) => {
        if (bridge.isReadonly()) return;
        const delta = ev.key === 'ArrowLeft' ? -2.5 : (ev.key === 'ArrowRight' ? 2.5 : 0);
        if (!delta) return;
        ev.preventDefault();
        const leftId = cfg.chapters[idx - 1].id, rightId = cfg.chapters[idx].id;
        const lw = Number(state.weights[leftId] || 20);
        const rw = Number(state.weights[rightId] || 20);
        if (lw + delta < 8 || rw - delta < 8) return;
        state.weights[leftId] = Math.round((lw + delta) * 10) / 10;
        state.weights[rightId] = Math.round((rw - delta) * 10) / 10;
        renderAll();
        persist(true);
      });
      handlesWrap.append(div);
      handleEls.push(div);
    }
  }

  function renderAll() {
    const segs = layoutSegments();
    const cur = activeSegment(segs, state.progress);
    const ro = bridge.isReadonly();
    trackWrap.classList.toggle('is-playing', state.playing);
    trackWrap.setAttribute('aria-valuenow', String(Math.round(state.progress * 100)));
    elapsedEl.textContent = fmtTime(state.progress * totalSec);
    playBtn.textContent = state.playing ? '停一下' : (state.progress > 0.995 ? '再走一遍' : '开讲');
    pinBtn.disabled = ro;
    speedBtn.textContent = state.speed === 1 ? '1× 实速' : '6× 速览';

    // 章节头
    segsHead.replaceChildren(...segs.map((seg) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'r-seg-btn' + (cur && cur.id === seg.id ? ' is-now' : '');
      btn.style.left = (seg.start * 100).toFixed(2) + '%';
      btn.style.width = (seg.ratio * 100).toFixed(2) + '%';
      const st = document.createElement('strong');
      st.textContent = seg.title;
      const sp = document.createElement('span');
      sp.className = 'num';
      sp.textContent = seg.minutes.toFixed(1) + ' 分';
      btn.append(st, sp);
      btn.addEventListener('click', () => {
        state.progress = seg.start;
        renderAll();
        persist(true);
      });
      return btn;
    }));

    // 过渡追问：临近段尾或刚过过渡点亮起
    const segFrac = cur && cur.ratio > 0 ? (state.progress - cur.start) / cur.ratio : 0;
    const nearTransition = segFrac >= 0.72 || segFrac <= 0.14;
    qBox.classList.toggle('is-dim', !nearTransition && state.playing);
    qKicker.textContent = nearTransition
      ? '过渡追问 · ' + cur.title
      : '本段台下可能追问 · ' + cur.title;
    qText.textContent = cur ? cur.question : '';

    // 仅更新分隔节点位置，绝不重建 DOM 节点以保护 pointer capture
    for (let i = 1; i < segs.length; i++) {
      const div = handleEls[i - 1];
      if (!div) continue;
      div.style.left = (segs[i].start * 100).toFixed(2) + '%';
      div.setAttribute('aria-label', '拖动调整「' + segs[i - 1].title + '」与「' + segs[i].title + '」的比例');
      div.disabled = ro;
    }

    // 弦上卡壳钉
    markersWrap.replaceChildren(...state.pins.map((pin) => {
      const m = document.createElement('button');
      m.type = 'button';
      m.className = 'r-pin-dot' + (pin.id === state.selectedPinId ? ' is-sel' : '');
      m.style.left = (pin.t * 100).toFixed(2) + '%';
      m.setAttribute('aria-label', '卡壳钉 ' + fmtTime(pin.t * totalSec) + ' ' + (pin.note || '未填短记'));
      m.innerHTML = '<span class="r-pin-head"></span><span class="r-pin-stem"></span>';
      m.addEventListener('click', (ev) => {
        ev.stopPropagation();
        state.selectedPinId = pin.id;
        state.progress = pin.t;
        renderAll();
        if (!ro) pinInput.focus();
      });
      return m;
    }));

    // 选中卡壳钉编辑条
    const selPin = state.pins.find((p) => p.id === state.selectedPinId);
    if (selPin) {
      pinEditor.hidden = false;
      pinTime.textContent = '卡壳钉 · ' + fmtTime(selPin.t * totalSec);
      if (document.activeElement !== pinInput) pinInput.value = selPin.note || '';
      pinInput.readOnly = ro;
      pinDel.hidden = ro;
    } else {
      pinEditor.hidden = true;
    }

    // 底部卡壳钉列表
    if (!state.pins.length) {
      pinsStrip.innerHTML = '<span class="r-hint">演练中随时按空格或点「插卡壳钉」，把卡顿处钉在光弦上。</span>';
    } else {
      const sorted = [...state.pins].sort((a, b) => a.t - b.t);
      pinsStrip.replaceChildren(...sorted.map((pin) => {
        const chip = document.createElement('button');
        chip.type = 'button';
        chip.className = 'r-pin-chip num' + (pin.id === state.selectedPinId ? ' is-sel' : '');
        chip.textContent = fmtTime(pin.t * totalSec) + ' · ' + (pin.note || '待补 8 字短记');
        chip.addEventListener('click', () => {
          state.selectedPinId = pin.id;
          state.progress = pin.t;
          renderAll();
          if (!ro) pinInput.focus();
        });
        return chip;
      }));
    }

    renderSvg(segs);
  }

  function dropPin() {
    if (bridge.isReadonly()) return;
    const segs = layoutSegments();
    const cur = activeSegment(segs, state.progress);
    const pin = {
      id: 'p_' + Date.now().toString(36) + Math.random().toString(36).slice(2, 5),
      t: Math.max(0.01, Math.min(0.99, state.progress)),
      chapterId: cur?.id || '',
      note: '',
    };
    state.pins.push(pin);
    state.selectedPinId = pin.id;
    renderAll();
    persist(true);
    pinInput.focus();
  }

  // 点击光弦跳转进度
  trackWrap.addEventListener('pointerdown', (ev) => {
    if (ev.target.closest('.r-divider,.r-pin-dot')) return;
    const rect = trackWrap.getBoundingClientRect();
    if (!rect.width) return;
    state.progress = Math.max(0, Math.min(1, (ev.clientX - rect.left) / rect.width));
    renderAll();
    persist(true);
  });

  // 光晕平滑流动循环
  let lastTick = 0;
  function tick(ts) {
    if (state.playing) {
      if (lastTick) {
        const dtSec = Math.min(0.25, (ts - lastTick) / 1000) * state.speed;
        state.progress = Math.min(1, state.progress + dtSec / totalSec);
        if (state.progress >= 1) {
          state.playing = false;
          persist(true);
        }
        renderAll();
      }
      lastTick = ts;
      requestAnimationFrame(tick);
    } else {
      lastTick = 0;
    }
  }

  playBtn.addEventListener('click', () => {
    if (state.progress >= 0.995) state.progress = 0;
    state.playing = !state.playing;
    renderAll();
    if (state.playing) requestAnimationFrame(tick);
    else persist(true);
  });

  pinBtn.addEventListener('click', dropPin);
  speedBtn.addEventListener('click', () => {
    state.speed = state.speed === 1 ? 6 : 1;
    renderAll();
  });
  resetBtn.addEventListener('click', () => {
    state.playing = false;
    state.progress = 0;
    renderAll();
    persist(true);
  });

  pinInput.addEventListener('input', () => {
    if (bridge.isReadonly()) return;
    const pin = state.pins.find((p) => p.id === state.selectedPinId);
    if (!pin) return;
    pin.note = pinInput.value.slice(0, 16);
    renderAll();
    persist(false);
  });
  pinInput.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter') {
      ev.preventDefault();
      persist(true);
      pinInput.blur();
    }
  });
  pinDel.addEventListener('click', () => {
    if (bridge.isReadonly()) return;
    state.pins = state.pins.filter((p) => p.id !== state.selectedPinId);
    state.selectedPinId = '';
    renderAll();
    persist(true);
  });

  tellBtn.addEventListener('click', () => {
    const notes = state.pins.map((p) => fmtTime(p.t * totalSec) + ' ' + (p.note || '卡顿')).join('；');
    bridge.tell('刚走了一遍 ' + cfg.totalMinutes + ' 分钟彩排光弦，插了 ' + state.pins.length + ' 枚卡壳钉' + (notes ? '：' + notes : '，节奏很顺') + '。');
  });

  window.addEventListener('keydown', (ev) => {
    if (ev.target && (ev.target.tagName === 'INPUT' || ev.target.tagName === 'TEXTAREA')) return;
    if (ev.code === 'Space') {
      ev.preventDefault();
      dropPin();
    }
  });

  bridge.onMode(() => renderAll());
  buildHandles();
  renderAll();

  Promise.all([bridge.get('ribbon_state'), bridge.context()]).then(([kvRes, ctxRes]) => {
    if (ctxRes?.context?.readonly) document.documentElement.dataset.hkReadonly = '1';
    if (kvRes?.ok && kvRes.value) {
      try {
        const saved = JSON.parse(kvRes.value);
        if (saved?.weights && typeof saved.weights === 'object') {
          for (const c of cfg.chapters) {
            if (Number.isFinite(Number(saved.weights[c.id]))) state.weights[c.id] = Math.max(8, Number(saved.weights[c.id]));
          }
        }
        if (Array.isArray(saved?.pins)) {
          state.pins = saved.pins.filter((p) => p && Number.isFinite(Number(p.t))).map((p) => ({
            id: String(p.id || Math.random().toString(36).slice(2)),
            t: Math.max(0, Math.min(1, Number(p.t))),
            chapterId: String(p.chapterId || ''),
            note: String(p.note || '').slice(0, 16),
          }));
        }
        if (Number.isFinite(Number(saved?.progress))) state.progress = Math.max(0, Math.min(1, Number(saved.progress)));
      } catch {}
    }
    renderAll();
  });
})();
</script>`;
}

function buildTrayHtml(rawConfig) {
  const promptText = String(rawConfig?.prompt || '如果只能留一张，留哪张？').slice(0, 60);
  const rawItems = Array.isArray(rawConfig?.items) && rawConfig.items.length >= 2
    ? rawConfig.items
    : defaultConfig('tray').items;
  const items = rawItems.slice(0, 12).map((it, idx) => ({
    id: String(it.id || `t${idx + 1}`),
    name: String(it.name || `候选 ${idx + 1}`).slice(0, 44),
    detail: String(it.detail || '').slice(0, 56),
    note: String(it.note || '').slice(0, 64),
    tone: Number.isFinite(Number(it.tone)) ? Number(it.tone) % 6 : idx % 6,
  }));
  const cfg = { prompt: promptText, items };
  const specJson = escapeJsonForScript({ templateKind: 'tray', config: cfg });

  return `<style>
${SHARED_SANDBOX_BASE_CSS}
.t-app{height:100%;min-height:100%;display:grid;grid-template-rows:auto minmax(0,1fr) auto;padding:14px 20px 14px;gap:12px}
.t-top{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap}
.t-prompt{margin:0;font-size:18px;font-weight:640;letter-spacing:-.02em}
.t-top-right{display:flex;align-items:center;gap:6px;flex-wrap:wrap}
.t-round{font-size:12.5px;color:var(--hk-muted)}
.t-stage{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:18px;align-items:center;align-content:center;min-height:0}
.t-plate{position:relative;display:flex;flex-direction:column;text-align:left;padding:0;border-radius:16px;overflow:hidden;background:var(--hk-surface);border:1px solid var(--hk-line);transition:border-color .16s ease,transform .16s ease,opacity .16s ease;min-width:0}
.t-plate:hover:not(:disabled){border-color:var(--hk-accent);transform:translateY(-2px)}
.t-plate:disabled{opacity:.94}
html[data-hk-readonly="1"] .t-plate:hover{transform:none;border-color:var(--hk-line)}
.t-art{width:100%;aspect-ratio:16/10;overflow:hidden;flex:none;position:relative}
.t-art svg{width:100%;height:100%;display:block}
.t-key{position:absolute;top:10px;left:10px;padding:3px 9px;border-radius:999px;background:rgba(18,17,16,.62);color:#f5efe5;font-size:11.5px;font-weight:600;backdrop-filter:blur(6px)}
.t-body{padding:14px 16px 16px;display:flex;flex-direction:column;gap:4px}
.t-name{font-size:16px;font-weight:650;letter-spacing:-.015em;line-height:1.3}
.t-detail{font-size:12.5px;color:var(--hk-accent);font-weight:560}
.t-note{font-size:13px;color:var(--hk-muted);line-height:1.45}
.t-result{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.05fr);gap:24px;align-items:start;align-content:center;min-height:0;overflow-y:auto}
.t-winner{border-radius:16px;overflow:hidden;background:var(--hk-surface);border:1px solid color-mix(in srgb,var(--hk-accent) 45%,var(--hk-line))}
.t-winner .t-art{aspect-ratio:16/10}
.t-winner-kicker{font-size:11.5px;font-weight:640;color:var(--hk-accent);margin-bottom:2px}
.t-path{display:flex;flex-direction:column;gap:8px;min-width:0}
.t-path h3{margin:0;font-size:13px;color:var(--hk-muted);font-weight:600}
.t-stats{display:flex;gap:14px;flex-wrap:wrap;font-size:12.5px;color:var(--hk-muted);padding-bottom:6px;border-bottom:1px solid var(--hk-line)}
.t-stats strong{color:var(--hk-text);font-weight:620}
.t-hist-row{display:flex;align-items:baseline;justify-content:space-between;gap:10px;padding:7px 0;border-bottom:1px solid var(--hk-line);font-size:13px}
.t-hist-row .lose{color:var(--hk-muted);text-decoration:line-through;opacity:.76}
.t-hist-ms{font-size:12px;color:var(--hk-muted);white-space:nowrap}
.t-hist-ms.is-slow{color:var(--hk-accent);font-weight:620}
.t-foot{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;padding-top:8px;border-top:1px solid var(--hk-line);font-size:12.5px;color:var(--hk-muted)}
.t-foot-acts{display:flex;align-items:center;gap:6px;flex-wrap:wrap}
@media(max-width:720px){
  .t-app{padding:10px 12px 12px}
  .t-prompt{font-size:16px}
  .t-stage,.t-result{grid-template-columns:minmax(0,1fr);gap:10px;align-content:start;overflow-y:auto;padding-bottom:4px}
  .t-art{aspect-ratio:16/8;max-height:112px}
  .t-body{padding:10px 12px 11px}
}
</style>
<div class="t-app">
  <div class="t-top">
    <h2 id="t-prompt" class="t-prompt"></h2>
    <div class="t-top-right">
      <span id="t-round" class="t-round num"></span>
      <span class="ro-tag">只读封存</span>
    </div>
  </div>
  <div id="t-stage" class="t-stage"></div>
  <div id="t-result" class="t-result" hidden></div>
  <div class="t-foot">
    <span id="t-pulse" class="num">按 ← / → 或点击直接留下一张</span>
    <div class="t-foot-acts">
      <button id="t-undo" class="pill" type="button" disabled>悔棋一步</button>
      <button id="t-restart" class="pill" type="button">重新来一轮</button>
      <button id="t-tell" class="pill" type="button">带给虹夏</button>
    </div>
  </div>
</div>
<script type="application/json" id="hk-instrument-spec">${specJson}</script>
<script>
${SHARED_BRIDGE_JS}
(() => {
  const cfg = SPEC.config;
  const promptEl = document.getElementById('t-prompt');
  const roundEl = document.getElementById('t-round');
  const stageEl = document.getElementById('t-stage');
  const resultEl = document.getElementById('t-result');
  const pulseEl = document.getElementById('t-pulse');
  const undoBtn = document.getElementById('t-undo');
  const restartBtn = document.getElementById('t-restart');
  const tellBtn = document.getElementById('t-tell');

  const PALETTES = [
    ['#1d2433', '#52627b', '#dfae6a', '#2b3446'],
    ['#2a201b', '#7b523c', '#ebb777', '#3f2e25'],
    ['#1e2a26', '#4c6d63', '#d7c797', '#2b3c36'],
    ['#252130', '#6a5b7b', '#e5b89a', '#352f44'],
    ['#29241e', '#6f6250', '#e4bf7c', '#3c342b'],
    ['#1e2528', '#4d656c', '#d8b786', '#2b3539'],
  ];

  function artSvg(item, index) {
    const p = PALETTES[(item.tone + index) % PALETTES.length];
    const cx = 190 + ((index * 73) % 240);
    const cy = 96 + ((index * 37) % 80);
    const r = 46 + ((index * 17) % 34);
    const ridgeY = 232 + ((index * 19) % 44);
    return '<svg viewBox="0 0 640 400" preserveAspectRatio="xMidYMid slice" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">'
      + '<rect width="640" height="400" fill="' + p[0] + '"/>'
      + '<circle cx="' + cx + '" cy="' + cy + '" r="' + (r * 1.9) + '" fill="' + p[2] + '" fill-opacity="0.11"/>'
      + '<circle cx="' + cx + '" cy="' + cy + '" r="' + r + '" fill="' + p[2] + '" fill-opacity="0.86"/>'
      + '<circle cx="' + cx + '" cy="' + cy + '" r="' + Math.round(r * 0.24) + '" fill="' + p[0] + '" fill-opacity="0.72"/>'
      + '<path d="M0 ' + ridgeY + ' Q 180 ' + (ridgeY - 58) + ' 360 ' + (ridgeY - 12) + ' T 640 ' + (ridgeY - 30) + ' V 400 H 0 Z" fill="' + p[1] + '" fill-opacity="0.62"/>'
      + '<path d="M0 ' + (ridgeY + 42) + ' Q 240 ' + (ridgeY + 12) + ' 460 ' + (ridgeY + 50) + ' T 640 ' + (ridgeY + 26) + ' V 400 H 0 Z" fill="' + p[3] + '"/>'
      + '<rect x="18" y="18" width="604" height="364" rx="10" fill="none" stroke="' + p[2] + '" stroke-opacity="0.16" stroke-width="1"/>'
      + '</svg>';
  }

  const byId = new Map(cfg.items.map((it, idx) => [it.id, { ...it, idx }]));
  let state = {
    leftId: cfg.items[0]?.id || '',
    rightId: cfg.items[1]?.id || '',
    queue: cfg.items.slice(2).map((x) => x.id),
    championId: cfg.items.length === 1 ? cfg.items[0].id : '',
    history: [],
  };
  let pairShownAt = Date.now();

  function persist() {
    if (bridge.isReadonly()) return;
    bridge.set('tray_state', { ...state, updatedAt: Date.now() });
  }

  function paceLabel(ms) {
    if (ms < 2200) return '干脆';
    if (ms < 4600) return '掂量';
    return '纠结';
  }

  function pick(side) {
    if (bridge.isReadonly() || state.championId || !state.leftId || !state.rightId) return;
    const ms = Math.max(180, Math.min(120000, Date.now() - pairShownAt));
    const winnerId = side === 'left' ? state.leftId : state.rightId;
    const loserId = side === 'left' ? state.rightId : state.leftId;
    state.history.push({
      round: state.history.length + 1,
      leftId: state.leftId,
      rightId: state.rightId,
      winnerId,
      loserId,
      ms,
    });
    if (state.queue.length > 0) {
      const nextId = state.queue.shift();
      state.leftId = winnerId;
      state.rightId = nextId;
      pairShownAt = Date.now();
    } else {
      state.championId = winnerId;
      state.leftId = '';
      state.rightId = '';
    }
    const wName = byId.get(winnerId)?.name || '';
    pulseEl.textContent = '上轮留了「' + wName + '」· ' + (ms / 1000).toFixed(1) + 's ' + paceLabel(ms);
    renderAll();
    persist();
  }

  function undo() {
    if (bridge.isReadonly() || !state.history.length) return;
    const last = state.history.pop();
    if (!state.championId && state.rightId) {
      state.queue.unshift(state.rightId);
    }
    state.championId = '';
    state.leftId = last.leftId;
    state.rightId = last.rightId;
    pairShownAt = Date.now();
    pulseEl.textContent = '退回第 ' + (state.history.length + 1) + ' 轮';
    renderAll();
    persist();
  }

  function restart() {
    if (bridge.isReadonly()) return;
    state = {
      leftId: cfg.items[0]?.id || '',
      rightId: cfg.items[1]?.id || '',
      queue: cfg.items.slice(2).map((x) => x.id),
      championId: cfg.items.length === 1 ? cfg.items[0].id : '',
      history: [],
    };
    pairShownAt = Date.now();
    pulseEl.textContent = '已重排暗房看片台';
    renderAll();
    persist();
  }

  function renderPlate(item, keyHint, side, disabled) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 't-plate';
    btn.disabled = disabled;
    btn.setAttribute('aria-label', '留下 ' + item.name + '（快捷键 ' + keyHint + '）');
    const art = document.createElement('div');
    art.className = 't-art';
    art.innerHTML = artSvg(item, item.idx) + (disabled ? '' : '<span class="t-key">' + keyHint + '</span>');
    const body = document.createElement('div');
    body.className = 't-body';
    const name = document.createElement('span');
    name.className = 't-name';
    name.textContent = item.name;
    body.append(name);
    if (item.detail) {
      const dt = document.createElement('span');
      dt.className = 't-detail';
      dt.textContent = item.detail;
      body.append(dt);
    }
    if (item.note) {
      const nt = document.createElement('span');
      nt.className = 't-note';
      nt.textContent = item.note;
      body.append(nt);
    }
    btn.append(art, body);
    btn.addEventListener('click', () => pick(side));
    return btn;
  }

  function renderAll() {
    const ro = bridge.isReadonly();
    const totalRounds = Math.max(1, cfg.items.length - 1);
    undoBtn.disabled = ro || !state.history.length;
    restartBtn.disabled = ro;
    promptEl.textContent = state.championId ? '最终真选已收束' : cfg.prompt;

    if (state.championId && byId.has(state.championId)) {
      const champ = byId.get(state.championId);
      roundEl.textContent = '历经 ' + state.history.length + ' 轮直觉二选一';
      stageEl.hidden = true;
      resultEl.hidden = false;

      const winCard = document.createElement('div');
      winCard.className = 't-winner';
      winCard.innerHTML = '<div class="t-art">' + artSvg(champ, champ.idx) + '</div>'
        + '<div class="t-body"><span class="t-winner-kicker">真选留驻</span>'
        + '<span class="t-name"></span>'
        + (champ.detail ? '<span class="t-detail"></span>' : '')
        + (champ.note ? '<span class="t-note"></span>' : '')
        + '</div>';
      winCard.querySelector('.t-name').textContent = champ.name;
      if (champ.detail) winCard.querySelector('.t-detail').textContent = champ.detail;
      if (champ.note) winCard.querySelector('.t-note').textContent = champ.note;

      const pathBox = document.createElement('div');
      pathBox.className = 't-path';
      const fastest = state.history.reduce((m, h) => (!m || h.ms < m.ms ? h : m), null);
      const slowest = state.history.reduce((m, h) => (!m || h.ms > m.ms ? h : m), null);
      const head = document.createElement('h3');
      head.textContent = '直觉胜出路径';
      pathBox.append(head);
      if (fastest && slowest) {
        const stats = document.createElement('div');
        stats.className = 't-stats num';
        stats.innerHTML = '<span>最干脆 <strong>' + (fastest.ms / 1000).toFixed(1) + 's</strong></span>'
          + '<span>最纠结 <strong>' + (slowest.ms / 1000).toFixed(1) + 's</strong></span>';
        pathBox.append(stats);
      }
      for (const h of state.history) {
        const row = document.createElement('div');
        row.className = 't-hist-row';
        const left = document.createElement('span');
        const wn = byId.get(h.winnerId)?.name || h.winnerId;
        const ln = byId.get(h.loserId)?.name || h.loserId;
        const strong = document.createElement('strong');
        strong.textContent = wn;
        const vs = document.createTextNode('  ›  ');
        const lose = document.createElement('span');
        lose.className = 'lose';
        lose.textContent = ln;
        left.append(strong, vs, lose);
        const msEl = document.createElement('span');
        msEl.className = 't-hist-ms num' + (slowest && h === slowest ? ' is-slow' : '');
        msEl.textContent = (h.ms / 1000).toFixed(1) + 's · ' + paceLabel(h.ms);
        row.append(left, msEl);
        pathBox.append(row);
      }
      resultEl.replaceChildren(winCard, pathBox);
    } else {
      stageEl.hidden = false;
      resultEl.hidden = true;
      roundEl.textContent = '第 ' + Math.min(totalRounds, state.history.length + 1) + ' / ' + totalRounds + ' 轮';
      const leftItem = byId.get(state.leftId);
      const rightItem = byId.get(state.rightId);
      stageEl.replaceChildren(
        ...(leftItem ? [renderPlate(leftItem, '← 留左', 'left', ro)] : []),
        ...(rightItem ? [renderPlate(rightItem, '留右 →', 'right', ro)] : []),
      );
    }
  }

  undoBtn.addEventListener('click', undo);
  restartBtn.addEventListener('click', restart);
  tellBtn.addEventListener('click', () => {
    if (state.championId && byId.has(state.championId)) {
      const champ = byId.get(state.championId);
      const slowest = state.history.reduce((m, h) => (!m || h.ms > m.ms ? h : m), null);
      const extra = slowest ? '（最纠结的一轮犹豫了 ' + (slowest.ms / 1000).toFixed(1) + ' 秒）' : '';
      bridge.tell('暗房二选一最后留下了「' + champ.name + '」' + extra + '。');
    } else {
      bridge.tell('正在暗房看片台做二选一，已经走过 ' + state.history.length + ' 轮。');
    }
  });

  window.addEventListener('keydown', (ev) => {
    if (bridge.isReadonly()) return;
    if (ev.key === 'ArrowLeft') { ev.preventDefault(); pick('left'); }
    else if (ev.key === 'ArrowRight') { ev.preventDefault(); pick('right'); }
    else if (ev.key === 'Backspace' && !ev.target?.matches?.('input,textarea')) { ev.preventDefault(); undo(); }
  });

  function reconcileSaved(saved) {
    if (!saved || typeof saved !== 'object') return;
    const validIds = new Set(cfg.items.map((x) => x.id));
    const hist = Array.isArray(saved.history)
      ? saved.history.filter((h) => h && validIds.has(h.winnerId) && validIds.has(h.loserId))
      : [];
    const seen = new Set();
    hist.forEach((h) => { seen.add(h.winnerId); seen.add(h.loserId); });
    const unseen = cfg.items.map((x) => x.id).filter((id) => !seen.has(id));

    if (saved.championId && validIds.has(saved.championId)) {
      if (unseen.length > 0) {
        // 结构新增了候选：让新候选无缝挑战当前冠军，保留所有历史对决
        state = { leftId: saved.championId, rightId: unseen[0], queue: unseen.slice(1), championId: '', history: hist };
      } else {
        state = { leftId: '', rightId: '', queue: [], championId: saved.championId, history: hist };
      }
      return;
    }
    if (validIds.has(saved.leftId) && validIds.has(saved.rightId) && saved.leftId !== saved.rightId) {
      const qSaved = Array.isArray(saved.queue) ? saved.queue.filter((id) => validIds.has(id) && id !== saved.leftId && id !== saved.rightId) : [];
      const qSet = new Set([saved.leftId, saved.rightId, ...qSaved]);
      const extra = unseen.filter((id) => !qSet.has(id));
      state = { leftId: saved.leftId, rightId: saved.rightId, queue: [...qSaved, ...extra], championId: '', history: hist };
    }
  }

  bridge.onMode(() => renderAll());
  renderAll();

  Promise.all([bridge.get('tray_state'), bridge.context()]).then(([kvRes, ctxRes]) => {
    if (ctxRes?.context?.readonly) document.documentElement.dataset.hkReadonly = '1';
    if (kvRes?.ok && kvRes.value) {
      try { reconcileSaved(JSON.parse(kvRes.value)); } catch {}
    }
    pairShownAt = Date.now();
    renderAll();
  });
})();
</script>`;
}

export function buildInstrumentHtml(templateKind, config) {
  if (templateKind === 'ribbon') return buildRibbonHtml(config);
  if (templateKind === 'tray') return buildTrayHtml(config);
  return buildGravityHtml(config);
}
