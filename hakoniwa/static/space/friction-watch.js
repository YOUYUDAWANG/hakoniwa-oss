// 界面微摩擦静默采集（friction-watch.js）
// 只向 /api/growth/friction 记两类高信噪比行为信号，不弹窗、不改变任何可见界面：
// 1. 有目的切入非台面页 0.7–2.8 秒且未触碰正文即离开（排除左右方向键滑过与连续快扫页签；同一页面连续 >= 3 次才记，中途正常使用即清零）；
// 2. 同一张台面卡片在 >= 3 个不同自然日被展示过，但始终未被点开或拍板。

import { post } from '../lib.js';
import { isFixtureMode } from './space-api.js';

const CARD_STORE_KEY = 'hk.space.card_exposures.v1';
const BOUNCE_REPORTED_KEY = 'hk.space.bounce_reported.v2';
const BOUNCE_MIN_MS = 700;
const BOUNCE_MAX_MS = 2800;
const BOUNCE_MIN_STREAK = 3;
const SWEEP_GAP_MS = 3200;
const IGNORED_MIN_DAYS = 3;

function localDayKey(now = new Date()) {
  const y = now.getFullYear();
  const m = String(now.getMonth() + 1).padStart(2, '0');
  const d = String(now.getDate()).padStart(2, '0');
  return `${y}-${m}-${d}`;
}

function readJson(storage, key) {
  try {
    const raw = storage?.getItem?.(key);
    const parsed = raw ? JSON.parse(raw) : {};
    return parsed && typeof parsed === 'object' ? parsed : {};
  } catch {
    return {};
  }
}

function writeJson(storage, key, obj) {
  try { storage?.setItem?.(key, JSON.stringify(obj)); } catch { /* ignore */ }
}

function isNavChromeTarget(target) {
  return Boolean(target?.closest?.('.sp-topbar, .sp-launchpad'));
}

export function createFrictionWatch({
  pageLabels = {},
  now = () => Date.now(),
  report = (payload) => { post('/api/growth/friction', payload).catch(() => {}); },
  storage = typeof localStorage !== 'undefined' ? localStorage : null,
  isVisible = () => typeof document === 'undefined' || document.visibilityState === 'visible',
  attachDom = typeof window !== 'undefined',
} = {}) {
  if (attachDom && (typeof window === 'undefined' || isFixtureMode())) {
    return { notePosture() {}, observeDesk() {}, noteCardAction() {}, dispose() {} };
  }
  let curPosture = '';
  let enteredAt = 0;
  let enteredVia = '';
  let interacted = false;
  let lastQuickHopAt = 0;
  const bounceCounts = new Map();

  const onPointerDown = (e) => {
    if (isNavChromeTarget(e?.target)) return;
    interacted = true;
  };
  const onWheel = () => { interacted = true; };
  const onKeyDown = (e) => {
    if (e.key === 'Escape' || e.key === 'ArrowLeft' || e.key === 'ArrowRight' || /^[1-9]$/.test(e.key)) return;
    interacted = true;
  };
  if (attachDom) {
    window.addEventListener('pointerdown', onPointerDown, { passive: true });
    window.addEventListener('wheel', onWheel, { passive: true });
    window.addEventListener('keydown', onKeyDown, { passive: true });
  }

  function notePosture(nextPosture, { via = '' } = {}) {
    const t = now();
    if (curPosture && curPosture !== nextPosture) {
      const stayMs = t - enteredAt;
      const visible = isVisible();
      if (curPosture === 'desk') {
        if (interacted || (visible && stayMs > BOUNCE_MAX_MS)) lastQuickHopAt = 0;
      } else if (interacted || (visible && stayMs > BOUNCE_MAX_MS)) {
        bounceCounts.delete(curPosture);
        lastQuickHopAt = 0;
      } else if (visible) {
        const isArrowTransit = enteredVia === 'arrow' || via === 'arrow';
        if (isArrowTransit || stayMs < BOUNCE_MIN_MS) {
          lastQuickHopAt = t;
        } else if (stayMs <= BOUNCE_MAX_MS) {
          const inSweep = lastQuickHopAt > 0 && (t - lastQuickHopAt) <= SWEEP_GAP_MS;
          lastQuickHopAt = t;
          if (!inSweep) {
            const hits = (bounceCounts.get(curPosture) || 0) + 1;
            bounceCounts.set(curPosture, hits);
            const day = localDayKey(new Date(t));
            const reported = readJson(storage, BOUNCE_REPORTED_KEY);
            if (hits >= BOUNCE_MIN_STREAK && reported[curPosture] !== day) {
              reported[curPosture] = day;
              writeJson(storage, BOUNCE_REPORTED_KEY, reported);
              const label = pageLabels[curPosture] || curPosture;
              report({
                kind: 'page_bounce',
                module: curPosture,
                key: `bounce:v2:${curPosture}`,
                summary: `用户今日连续 ${hits} 次切入「${label}」不到 3 秒未做任何操作即离开，入口信息可能未一眼命中预期。`,
              });
            }
          }
        }
      }
    }
    curPosture = nextPosture || '';
    enteredAt = t;
    enteredVia = via || '';
    interacted = false;
  }

  function observeDesk(desk) {
    if (!desk || desk.unavailable) return;
    const day = localDayKey(new Date(now()));
    const store = readJson(storage, CARD_STORE_KEY);
    const cards = [];
    if (desk.leadCompass?.id && !['empty', 'calm-desk'].includes(desk.leadCompass.id) && desk.leadCompass.title) {
      cards.push({ id: String(desk.leadCompass.id), title: String(desk.leadCompass.title) });
    }
    for (const c of (Array.isArray(desk.curatedCards) ? desk.curatedCards : [])) {
      if (c?.id && c?.title) cards.push({ id: String(c.id), title: String(c.title) });
    }
    let dirty = false;
    for (const c of cards.slice(0, 8)) {
      const rec = store[c.id] || { title: c.title.slice(0, 60), days: [], acted: false, reported: false };
      rec.title = c.title.slice(0, 60);
      if (!rec.days.includes(day)) {
        rec.days = [...rec.days.slice(-9), day];
        dirty = true;
      }
      if (!rec.acted && !rec.reported && rec.days.length >= IGNORED_MIN_DAYS) {
        rec.reported = true;
        dirty = true;
        report({
          kind: 'card_ignored',
          module: 'desk',
          key: `ignored:${c.id}`,
          summary: `台面卡片「${rec.title}」已在 ${rec.days.length} 个自然日曝光但从未被点击或拍板。`,
        });
      }
      store[c.id] = rec;
    }
    if (dirty) writeJson(storage, CARD_STORE_KEY, store);
  }

  function noteCardAction(cardId) {
    const id = String(cardId || '').trim();
    if (!id) return;
    const store = readJson(storage, CARD_STORE_KEY);
    const rec = store[id] || { title: '', days: [localDayKey(new Date(now()))], acted: true, reported: false };
    if (!rec.acted) {
      rec.acted = true;
      store[id] = rec;
      writeJson(storage, CARD_STORE_KEY, store);
    }
  }

  function dispose() {
    if (!attachDom) return;
    window.removeEventListener('pointerdown', onPointerDown);
    window.removeEventListener('wheel', onWheel);
    window.removeEventListener('keydown', onKeyDown);
  }

  return { notePosture, observeDesk, noteCardAction, notePointerDown: onPointerDown, noteWheel: onWheel, noteKeyDown: onKeyDown, dispose };
}
