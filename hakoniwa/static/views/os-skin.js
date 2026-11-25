// Hakoniwa — Persona × Layout Paradigm × Skin & Synth SFX decoupling hub.
// All UI components access assistant name, icons, lines, and feedback through this module.

import { getActiveSkin, setActiveSkin, resolveSkinCapabilities } from '../spatial.js';
import { sfx as synthSfx, isSfxEnabled } from './os-audio.js';

export const PARADIGMS = {
  'scrapbook-studio': {
    id: 'scrapbook-studio',
    name: '箱庭书案舞台',
    sub: '暖纸书案 · 光学玻璃卡片与流畅空间切换',
    badge: '默认舞台',
  },
  'tactical-terminal': {
    id: 'tactical-terminal',
    name: '精密终端工作台',
    sub: '深色高对比网格 · 清晰状态仪表',
    badge: '终端',
  },
  'stage-planner': {
    id: 'stage-planner',
    name: '明快日程看板',
    sub: '暖色卡片 · 清晰日程与待办聚焦',
    badge: '日程板',
  },
  'macos-desktop': {
    id: 'macos-desktop',
    name: '玻璃多窗桌面',
    sub: '半透明多窗口 · 底部快捷栏',
    badge: '多窗',
  },
};

export const ALL_PARADIGM_IDS = ['scrapbook-studio', 'tactical-terminal', 'stage-planner', 'macos-desktop'];
export const PARADIGM_ORDER = ['scrapbook-studio'];

const DEFAULT_ICON = '/static/icon.svg';

const NEUTRAL_ASSETS = {
  'avatar.smile': DEFAULT_ICON,
  'avatar.thinking': DEFAULT_ICON,
  'bust.idle': DEFAULT_ICON,
  'bust.listening': DEFAULT_ICON,
  'bust.thinking': DEFAULT_ICON,
  'bust.working.read': DEFAULT_ICON,
  'bust.working.write': DEFAULT_ICON,
  'bust.awaiting': DEFAULT_ICON,
  'bust.celebrating': DEFAULT_ICON,
  'bust.sleepy': DEFAULT_ICON,
  'bust.error': DEFAULT_ICON,
  'perch.chat': DEFAULT_ICON,
  'perch.today': DEFAULT_ICON,
  'perch.default': DEFAULT_ICON,
  'empty.tea': DEFAULT_ICON,
  'empty.vibe': DEFAULT_ICON,
  'empty.cheer': DEFAULT_ICON,
  'empty.camera': DEFAULT_ICON,
  'empty.note': DEFAULT_ICON,
  'empty.mail': DEFAULT_ICON,
  'empty.cozy': DEFAULT_ICON,
  'empty.wink': DEFAULT_ICON,
};

const PERSONAS = {
  assistant: {
    id: 'assistant',
    name: '箱庭助手',
    fullName: '箱庭个人助手',
    title: 'Hakoniwa · 个人生活与记录助手',
    enName: 'HAKONIWA ASSISTANT',
    assets: NEUTRAL_ASSETS,
  },
  butler: {
    id: 'butler',
    name: '管家',
    fullName: '箱庭管家',
    title: 'Hakoniwa · 个人智能中枢',
    enName: 'HAKONIWA BUTLER',
    assets: NEUTRAL_ASSETS,
  },
  terminal: {
    id: 'terminal',
    name: '中枢',
    fullName: '系统总控中枢',
    title: 'Hakoniwa · Tactical Console',
    enName: 'SYSTEM CORE',
    assets: NEUTRAL_ASSETS,
  },
  planner: {
    id: 'planner',
    name: '日程助理',
    fullName: '日程规划助理',
    title: 'Hakoniwa · Schedule Planner',
    enName: 'SCHEDULE PLANNER',
    assets: NEUTRAL_ASSETS,
  },
};

const SKIN_META = {
  default: { persona: 'assistant', defaultParadigm: 'scrapbook-studio', unpackedAssets: {} },
  original: { persona: 'butler', defaultParadigm: 'scrapbook-studio', unpackedAssets: {} },
  washi: { persona: 'butler', defaultParadigm: 'scrapbook-studio', unpackedAssets: {} },
  studio: { persona: 'assistant', defaultParadigm: 'scrapbook-studio', unpackedAssets: {} },
  terminal: { persona: 'terminal', defaultParadigm: 'tactical-terminal', unpackedAssets: {} },
  planner: { persona: 'planner', defaultParadigm: 'stage-planner', unpackedAssets: {} },
  macos: { persona: 'assistant', defaultParadigm: 'macos-desktop', unpackedAssets: {} },
};

const LINES = {
  'busy.again': '{name}还在处理上一件事，请稍候或点击停止。',
  'delegate.title': '交给{name}：将在对话流中调用工具处理，重要操作等待你确认',
  'delegate.default': '替我处理这件事',
  'greet.intro': '{greeting}，我是{name}',
  'greet.ready': '{summary}。想先处理哪一件？',
  'greet.offline': '还没有连接模型网关，请先在设置中配置模型地址与密钥。',
  'stamp.accepted': '已确认，交给{name}继续推进。',
  'stamp.combo': '已连续确认 ×{count} 项。',
  'celebrate.decision': '已确认，剩下的交给{name}。',
  'celebrate.mail': '邮件已发送。',
  'celebrate.todo': '已完成一项待办。',
  'celebrate.goal': '已记录目标进展。',
  'celebrate.film': '已保存到时间线。',
  'celebrate.contact': '已记录这次往来。',
  'celebrate.ledger': '余额已校准。',
  'mail.sent': '邮件已发出。',
  'mail.done': '这封邮件已处理完毕。',
  'step.done': '已完成这一步。',
  'stage.back': '返回箱庭主舞台',
  'companion.idle': '随时可以在下方输入，把琐事交给{name}。',
  'companion.listening': '正在倾听，直接回车即可发送。',
  'companion.thinking': '{name}正在整理相关记录…',
  'companion.working.read': '正在查阅记忆与相关脉络…',
  'companion.working.write': '正在写入记录与草稿…',
  'companion.awaiting': '已整理好建议卡片，等待你确认。',
  'companion.celebrating': '推进顺利，已完成这一步。',
  'companion.sleepy': '夜深了，剩下的安排可以留到明天处理。',
  'companion.error': '刚才连接出现波动，请稍后再试。',
};

const SFX_COOLDOWN_MS = {
  'pen.write': 1250,
  'type.key': 75,
  'page.flip': 160,
  'stage.open': 220,
  'stage.close': 220,
  'ticket.tear': 150,
  'clip.attach': 120,
  'stamp.accept': 110,
};

const sfxLastPlayed = new Map();

function fallbackSynth(event) {
  if (event === 'stamp.accept' || event === 'celebrate') synthSfx.done();
  else if (event === 'stage.open') synthSfx.open();
  else if (event === 'stage.close') synthSfx.minimize();
  else if (event === 'sticker.peel' || event === 'ticket.tear') synthSfx.sticker();
  else if (event === 'clip.attach' || event === 'btn.terminal') synthSfx.snap();
  else synthSfx.click();
}

function playSampleOrSynth(event) {
  if (!isSfxEnabled()) return;
  const now = performance.now();
  const cd = SFX_COOLDOWN_MS[event] || 45;
  if (now - (sfxLastPlayed.get(event) || 0) < cd) return;
  sfxLastPlayed.set(event, now);
  fallbackSynth(event);
}

let comboCount = 0;
let comboTimer = null;
let companionState = 'idle';
const companionListeners = new Set();

function resolvePersona() {
  const skinId = getActiveSkin();
  const meta = SKIN_META[skinId] || SKIN_META.default;
  const cap = resolveSkinCapabilities(skinId);
  if (!cap.companion && meta.persona === 'assistant') return PERSONAS.butler;
  return PERSONAS[meta.persona] || PERSONAS.assistant;
}

export function getActiveParadigm() {
  try {
    const saved = localStorage.getItem('hk-paradigm');
    if (saved && PARADIGM_ORDER.includes(saved)) return saved;
  } catch { /* ignore */ }
  return PARADIGM_ORDER[0];
}

export function setActiveParadigm(paradigmId) {
  const target = PARADIGM_ORDER.includes(paradigmId) ? paradigmId : PARADIGM_ORDER[0];
  try { localStorage.setItem('hk-paradigm', target); } catch { /* ignore */ }
  document.documentElement.dataset.paradigm = target;
  if (document.body) document.body.dataset.paradigm = target;
  window.dispatchEvent(new CustomEvent('hk-paradigm-change', { detail: { paradigm: target } }));
}

export const skin = {
  get id() {
    return getActiveSkin();
  },
  setSkin(skinId, { syncParadigm = true } = {}) {
    setActiveSkin(skinId);
    if (syncParadigm && SKIN_META[skinId]?.defaultParadigm) {
      setActiveParadigm(SKIN_META[skinId].defaultParadigm);
    }
  },
  paradigm() {
    return getActiveParadigm();
  },
  setParadigm(paradigmId) {
    setActiveParadigm(paradigmId);
  },
  persona() {
    return resolvePersona();
  },
  name() {
    return resolvePersona().name;
  },
  fullName() {
    return resolvePersona().fullName;
  },
  title() {
    return resolvePersona().title;
  },
  enName() {
    return resolvePersona().enName;
  },
  can(capKey) {
    const cap = resolveSkinCapabilities(getActiveSkin());
    if (capKey === 'sfx') return isSfxEnabled();
    if (capKey === 'stickers') return cap.companion || getActiveSkin() !== 'original';
    if (capKey === 'motion') return !window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    return Boolean(cap[capKey]);
  },
  asset(slot, fallback = null) {
    const SLOT_ALIASES = {
      'perch.sleepy': 'perch.chat',
      'perch.arms': 'perch.today',
      'card.spiral': 'card.focus',
      'empty.running': 'empty.vibe',
      'empty.goals': 'empty.cheer',
      'empty.film': 'empty.camera',
      'empty.timeline': 'empty.note',
      'empty.people': 'empty.cozy',
      'empty.ledger': 'empty.wink',
    };
    const key = SLOT_ALIASES[slot] || slot;
    const sId = getActiveSkin();
    const meta = SKIN_META[sId] || SKIN_META.default;
    if (meta.unpackedAssets && meta.unpackedAssets[key]) {
      return meta.unpackedAssets[key];
    }
    const p = resolvePersona();
    if (p.assets && p.assets[key]) {
      return p.assets[key];
    }
    return fallback || DEFAULT_ICON;
  },
  chibiAsset() {
    return DEFAULT_ICON;
  },
  line(key, vars = {}) {
    const tpl = LINES[key] || key;
    const allVars = { name: this.name(), fullName: this.fullName(), ...vars };
    return tpl.replace(/\{(\w+)\}/g, (_, k) => (allVars[k] != null ? String(allVars[k]) : ''));
  },
  sfx(event, volume = 0.42) {
    playSampleOrSynth(event, volume);
  },
  celebrate(onFlush, singleText = null) {
    comboCount += 1;
    this.sfx('stamp.accept', 0.45);
    if (comboTimer) clearTimeout(comboTimer);
    const currentCombo = comboCount;
    const msg = currentCombo > 1
      ? this.line('stamp.combo', { count: currentCombo })
      : (singleText || this.line('stamp.accepted'));
    this.setCompanionState('celebrating', { bubble: msg, autoResetMs: 2600 });
    comboTimer = setTimeout(() => {
      if (onFlush) onFlush(msg, currentCombo);
      comboCount = 0;
      comboTimer = null;
    }, currentCombo === 1 ? 180 : 650);
  },
  getCompanionState() {
    return companionState;
  },
  setCompanionState(nextState, { bubble = null, autoResetMs = 0 } = {}) {
    const prev = companionState;
    companionState = nextState || 'idle';
    const bustAsset = this.asset(`bust.${companionState}`) || this.asset('bust.idle');
    const defaultLine = bubble || (prev !== companionState ? this.line(`companion.${companionState}`) : null);
    for (const fn of companionListeners) {
      try { fn({ state: companionState, prev, bustAsset, bubble: defaultLine }); } catch { /* ignore */ }
    }
    if (autoResetMs > 0) {
      setTimeout(() => {
        if (companionState === nextState) {
          this.setCompanionState('idle');
        }
      }, autoResetMs);
    }
  },
  onCompanionChange(fn) {
    companionListeners.add(fn);
    return () => companionListeners.delete(fn);
  },
  onChange(fn) {
    const h = () => fn({ skin: this.id, paradigm: this.paradigm(), persona: this.persona() });
    window.addEventListener('hk-skin-change', h);
    window.addEventListener('hk-paradigm-change', h);
    return () => {
      window.removeEventListener('hk-skin-change', h);
      window.removeEventListener('hk-paradigm-change', h);
    };
  },
  classifyTool(toolName = '', label = '') {
    const raw = `${toolName} ${label}`.toLowerCase();
    if (/write|add|update|create|save|close|retire|mute|delete|import|记|写|增|改|存|结案/.test(raw)) {
      return { kind: 'write', icon: '✒️', verb: '记录更新', sfx: 'pen.write' };
    }
    if (/draft|mail|send|reply|outbox|信|草稿|拟稿/.test(raw)) {
      return { kind: 'draft', icon: '✉️', verb: '起草信件', sfx: 'page.flip2' };
    }
    if (/dispatch|run|agent|schedule|派活|委托/.test(raw)) {
      return { kind: 'dispatch', icon: '📎', verb: '派发任务', sfx: 'clip.attach' };
    }
    return { kind: 'read', icon: '📖', verb: '查阅记录', sfx: null };
  },
};

if (typeof document !== 'undefined') {
  const initP = getActiveParadigm();
  document.documentElement.dataset.paradigm = initP;
}

export default skin;
