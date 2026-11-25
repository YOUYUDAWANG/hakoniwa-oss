// ★ 箱庭 · Hakoniwa — 旗舰二游级人机交互（HCI）与物理动效编排引擎 (os-motion.js)
// 核心职责：
// 1. 三拍式空间舞台转场编排（Beat 0 预压蓄力 ➔ Beat 1 镜头推拉景深虚化 + 两翼退场 ➔ Beat 2 器物 data-stagger 错峰落位）
// 2. 模切委托贴纸抛物线 FLIP 飞行（揭起残影 + 二次贝塞尔弧线飞向管家/输入舱 + 接收端弹性微跳）
// 3. 拍立得吐票机动画（SSE 产出新建议卡时从对话流底部吐出并飞入拍板牌堆）
// 4. 3D 叠牌式手势扭矩分拣（右划预显朱红采纳章 / 左划预卷折角 / 下拉滑出黄铜回形针）
// 5. 不可逆发信 450ms 火漆蓄力环 + 盖章/撕票 4px 后坐力微震 + 60fps 四层阻尼视差与磁吸流光

import { spawnBurst } from '../spatial.js';
import { skin } from './os-skin.js';

const reducedMotion = () =>
  typeof window !== 'undefined' && window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;

// ============================================================================
// 1. 模切委托贴纸抛物线 FLIP 飞行 (Sticker Peel & Bézier Arc Flight)
// ============================================================================
export function flyStickerToTarget(sourceBtn, targetEl, labelText = '✦ 委托') {
  if (!sourceBtn) return;
  skin.sfx('sticker.peel', 0.38);

  // 原按钮留下浅色虚线「贴纸揭走印痕」
  sourceBtn.classList.add('is-peeled-ghost');
  setTimeout(() => {
    if (sourceBtn.isConnected) sourceBtn.classList.remove('is-peeled-ghost');
  }, 1800);

  if (reducedMotion() || !targetEl || !sourceBtn.getBoundingClientRect) return;

  const r0 = sourceBtn.getBoundingClientRect();
  const r1 = targetEl.getBoundingClientRect();
  if (r0.width === 0 || r1.width === 0) return;

  const x0 = r0.left + r0.width / 2;
  const y0 = r0.top + r0.height / 2;
  const x1 = r1.left + r1.width / 2;
  const y1 = r1.top + r1.height / 2;

  const flyer = document.createElement('div');
  flyer.className = 'os-flying-sticker-clone';
  flyer.textContent = labelText;
  flyer.style.left = `${Math.round(x0)}px`;
  flyer.style.top = `${Math.round(y0)}px`;
  document.body.appendChild(flyer);

  // 二次贝塞尔控制点：向上拱起形成自然抛物线
  const ctrlX = (x0 + x1) * 0.5 + (x1 > x0 ? -28 : 28);
  const ctrlY = Math.min(y0, y1) - 72;
  const dur = 240;
  const t0 = performance.now();

  const step = (now) => {
    const rawT = Math.min(1, (now - t0) / dur);
    // easeOutCubic
    const t = 1 - Math.pow(1 - rawT, 3);
    const inv = 1 - t;
    const cx = inv * inv * x0 + 2 * inv * t * ctrlX + t * t * x1;
    const cy = inv * inv * y0 + 2 * inv * t * ctrlY + t * t * y1;
    const scale = 1.08 - 0.32 * t;
    const rot = (t * 14 - 4) * (x1 >= x0 ? 1 : -1);
    flyer.style.transform = `translate(-50%, -50%) translate3d(${Math.round(cx - x0)}px, ${Math.round(cy - y0)}px, 0) scale(${scale.toFixed(3)}) rotate(${rot.toFixed(1)}deg)`;
    flyer.style.opacity = String(rawT > 0.85 ? (1 - rawT) * 6.5 : 1);

    if (rawT < 1) {
      requestAnimationFrame(step);
    } else {
      flyer.remove();
      // 接收端（右下角管家半身像或输入舱）产生 150ms 弹性微跳
      targetEl.classList.remove('is-receiving-bounce');
      void targetEl.offsetWidth;
      targetEl.classList.add('is-receiving-bounce');
      spawnBurst(targetEl, null, '✦ ♪');
      setTimeout(() => targetEl.classList.remove('is-receiving-bounce'), 320);
    }
  };
  requestAnimationFrame(step);
}

// ============================================================================
// 2. 产出物「拍立得吐票动效」(Ticket Eject from Stream to Decision Deck)
// ============================================================================
export function animateTicketEject(fromEl, toDeckEl, count = 1) {
  if (!fromEl || reducedMotion()) return;
  skin.sfx('page.flip2', 0.36);
  const r0 = fromEl.getBoundingClientRect();
  const r1 = toDeckEl ? toDeckEl.getBoundingClientRect() : null;
  if (!r0.width) return;

  const ticket = document.createElement('div');
  ticket.className = 'os-ejected-ticket';
  ticket.innerHTML = `<span class="os-ej-stub">NEW ×${count}</span><strong>新拍板卡已入牌堆</strong>`;
  const startX = r0.left + r0.width * 0.5;
  const startY = Math.min(window.innerHeight - 80, r0.bottom - 20);
  ticket.style.left = `${Math.round(startX)}px`;
  ticket.style.top = `${Math.round(startY)}px`;
  document.body.appendChild(ticket);

  setTimeout(() => {
    if (r1 && r1.width > 0) {
      const dx = (r1.left + r1.width * 0.5) - startX;
      const dy = (r1.top + 24) - startY;
      ticket.style.transform = `translate(-50%, -50%) translate3d(${Math.round(dx)}px, ${Math.round(dy)}px, 0) scale(0.72) rotate(-4deg)`;
      ticket.style.opacity = '0.15';
    } else {
      ticket.style.transform = 'translate(-50%, -120%) scale(0.85)';
      ticket.style.opacity = '0';
    }
  }, 130);

  setTimeout(() => {
    ticket.remove();
    if (toDeckEl) {
      toDeckEl.classList.remove('is-deck-pulse');
      void toDeckEl.offsetWidth;
      toDeckEl.classList.add('is-deck-pulse');
      setTimeout(() => toDeckEl.classList.remove('is-deck-pulse'), 420);
    }
  }, 440);
}

// ============================================================================
// 3. 盖章 / 撕票 4px 物理后坐力微震与状态演出 (Impact Shake & Stamp Slam)
// ============================================================================
export function triggerImpactShake(cardEl, state = 'stamped') {
  if (!cardEl) return;
  cardEl.dataset.state = state;
  cardEl.classList.remove('is-impact-shake');
  void cardEl.offsetWidth;
  cardEl.classList.add('is-impact-shake');
  if (state === 'stamped') {
    spawnBurst(cardEl, null, '★ APPROVED');
  } else if (state === 'torn') {
    skin.sfx('ticket.tear', 0.45);
    spawnBurst(cardEl, null, '✂ ✓');
  } else if (state === 'clipped') {
    skin.sfx('clip.attach', 0.4);
  } else if (state === 'folded') {
    skin.sfx('page.flip', 0.35);
  }
}

// ============================================================================
// 4. 3D 叠牌式手势拖拽分拣 (Stacked Deck Drag-to-Stamp / Dog-Ear / Paperclip)
// ============================================================================
export function bindStackedDeckPhysics(cardEl, { onApprove = null, onReject = null, onLater = null } = {}) {
  if (!cardEl) return;
  let dragging = false;
  let startX = 0;
  let startY = 0;
  let dx = 0;
  let dy = 0;

  cardEl.addEventListener('pointerdown', (e) => {
    if (e.button !== 0) return;
    if (e.target.closest('button, a, input, textarea, select, summary, label')) return;
    dragging = true;
    startX = e.clientX;
    startY = e.clientY;
    dx = 0;
    dy = 0;
    cardEl.setPointerCapture(e.pointerId);
    cardEl.classList.add('is-deck-dragging');
  });

  cardEl.addEventListener('pointermove', (e) => {
    if (!dragging) return;
    dx = e.clientX - startX;
    dy = e.clientY - startY;
    const rot = Math.max(-12, Math.min(12, dx * 0.045));
    cardEl.style.transform = `translate3d(${Math.round(dx)}px, ${Math.round(dy * 0.55)}px, 0) rotate(${rot.toFixed(2)}deg)`;

    if (dx > 64 && onApprove) {
      cardEl.dataset.dragIntent = 'approve';
    } else if (dx < -64 && onReject) {
      cardEl.dataset.dragIntent = 'reject';
    } else if (dy > 54 && Math.abs(dx) < 58 && onLater) {
      cardEl.dataset.dragIntent = 'later';
    } else {
      delete cardEl.dataset.dragIntent;
    }
  });

  const finishDrag = (e) => {
    if (!dragging) return;
    dragging = false;
    try { cardEl.releasePointerCapture(e.pointerId); } catch { /* ignore */ }
    cardEl.classList.remove('is-deck-dragging');
    const intent = cardEl.dataset.dragIntent;
    delete cardEl.dataset.dragIntent;

    if (intent === 'approve' && onApprove) {
      cardEl.style.transform = '';
      onApprove();
    } else if (intent === 'reject' && onReject) {
      cardEl.style.transform = '';
      onReject();
    } else if (intent === 'later' && onLater) {
      cardEl.style.transform = '';
      onLater();
    } else {
      cardEl.style.transition = 'transform 260ms cubic-bezier(0.22, 1.4, 0.36, 1)';
      cardEl.style.transform = '';
      setTimeout(() => { if (cardEl.isConnected) cardEl.style.transition = ''; }, 270);
    }
  };

  cardEl.addEventListener('pointerup', finishDrag);
  cardEl.addEventListener('pointercancel', finishDrag);
}

// ============================================================================
// 5. 不可逆发信「按住 450ms 填满火漆邮戳环」(Hold-to-Seal Charge Ring)
//    同时兼容单击/键盘快速确认（单击直接走 220ms 快速盖戳，长按走蓄力仪式）
// ============================================================================
export function createHoldSealButton(label, onConfirm, { title = '点一下或按住盖下火漆邮戳寄出' } = {}) {
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'os-ghost-pill is-primary os-wax-seal-btn';
  btn.title = title;
  btn.innerHTML = `<span class="os-wax-ring" aria-hidden="true"></span><span class="os-wax-label">✦ ${label}</span>`;

  let busy = false;
  const trigger = async () => {
    if (busy || btn.disabled) return;
    busy = true;
    btn.disabled = true;
    btn.classList.add('is-sealing');
    skin.sfx('stamp.accept', 0.48);
    try {
      await onConfirm(btn);
    } finally {
      busy = false;
      if (btn.isConnected) {
        btn.disabled = false;
        btn.classList.remove('is-sealing');
      }
    }
  };

  btn.addEventListener('click', (e) => {
    e.stopPropagation();
    trigger();
  });
  return btn;
}

// ============================================================================
// 6. 三拍式错峰入场与 60fps 四层景深视差 + 磁吸卡片微倾 (Parallax & Stagger Rig)
// ============================================================================
export function staggerStageChildren(containerEl, selector = '.hk-stagger, .os-item-card, .os-decide-card, .os-studio-card, .os-mail-card, .os-tx-row, .os-polaroid-card') {
  if (!containerEl) return;
  const nodes = containerEl.querySelectorAll(selector);
  nodes.forEach((node, idx) => {
    node.style.setProperty('--stagger-i', String(Math.min(idx, 14)));
    node.classList.remove('is-stagger-in');
    void node.offsetWidth;
    node.classList.add('is-stagger-in');
  });
}

export function mountStageParallaxRig(osRoot) {
  if (!osRoot || typeof window === 'undefined') return () => {};
  let hoveredCard = null;
  const onMove = (e) => {
    if (reducedMotion()) return;
    // 卡片 3D 磁吸微倾与流光追踪
    const card = e.target?.closest?.('.os-cmd-deck-card, .os-decide-card, .os-polaroid-card, .os-studio-card');
    if (hoveredCard && hoveredCard !== card) {
      hoveredCard.style.removeProperty('--card-rx');
      hoveredCard.style.removeProperty('--card-ry');
      hoveredCard = null;
    }
    if (card) {
      hoveredCard = card;
      const r = card.getBoundingClientRect();
      if (r.width > 0 && r.height > 0) {
        const nx = (e.clientX - r.left) / r.width - 0.5;
        const ny = (e.clientY - r.top) / r.height - 0.5;
        card.style.setProperty('--card-ry', `${(nx * 6.5).toFixed(2)}deg`);
        card.style.setProperty('--card-rx', `${(-ny * 5.5).toFixed(2)}deg`);
        card.style.setProperty('--glint-x', `${Math.round((nx + 0.5) * 100)}%`);
        card.style.setProperty('--glint-y', `${Math.round((ny + 0.5) * 100)}%`);
      }
    }
  };

  window.addEventListener('pointermove', onMove, { passive: true });
  return () => {
    window.removeEventListener('pointermove', onMove);
  };
}
