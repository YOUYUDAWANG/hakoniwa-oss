// 编程手交回来的改动：点开看、然后定（workshop-drawer.js）
// 默认落在「看改动」：有实拍前后画面时先看前后对比，再看它做了哪几步、动了哪些文件、检查和复查的结果。
// 「试一试」只在预览真的开着时才出现（没有预览不留空页签；若预览已闲置收起，可在抽屉内一键重新唤起）。
// 最下面三个决定：让它重改、不要这份、采纳上线。
// 2026-11-12 用户看着交付卡说：「我都完全不知道他做了什么」。这里原来满是 cloning / test_gate 这类原始代号和
// 「工位执行脉络」「分支校验已就绪」之类的话，还画了一个假浏览器；现在只写查得到的事实，用平常话。

import { el, toast, api, confirmDialog } from '../lib.js';
import { spIcon } from './space-icons.js';
import { openInT3Workspace } from './t3-workspace-view.js';
import { mountModalDialog, closeTopLayerDialog } from './cellar-dialog.js';
import {
  fetchWorkshopCurtain,
  actOnDeliverable,
  cleanSpaceCopy,
  formatWhen,
  nameThen,
  isFixtureMode,
} from './space-api.js';
import { DELIVERABLE_ACTIONS, NO_REVIEW_WORDS, checksWords, reviewWords, describeRunStep, stateWords } from '../words.js';   // 上线、重改、不要这三个决定叫什么，只有这一张表

function groupShotPairs(rawShots) {
  const list = Array.isArray(rawShots) ? rawShots.filter((s) => s && s.url) : [];
  const byPage = new Map();
  const singles = [];

  for (const shot of list) {
    const lbl = String(shot.label || '').trim();
    const mBefore = lbl.match(/^改前(?:\s*[·:：-]\s*(.*))?$/);
    const mAfter = lbl.match(/^改后(?:\s*[·:：-]\s*(.*))?$/);
    if (mBefore) {
      const page = (mBefore[1] || '主画面').trim() || '主画面';
      const entry = byPage.get(page) || { name: page, before: null, after: null };
      if (!entry.before) entry.before = { label: lbl || '改前', url: shot.url };
      else singles.push({ label: lbl || '改前', url: shot.url });
      byPage.set(page, entry);
    } else if (mAfter) {
      const page = (mAfter[1] || '主画面').trim() || '主画面';
      const entry = byPage.get(page) || { name: page, before: null, after: null };
      if (!entry.after) entry.after = { label: lbl || '改后', url: shot.url };
      else singles.push({ label: lbl || '改后', url: shot.url });
      byPage.set(page, entry);
    } else {
      singles.push({ label: lbl || '实拍画面', url: shot.url });
    }
  }

  const pairs = [];
  const identicalNotes = [];
  for (const entry of byPage.values()) {
    if (entry.before && entry.after) {
      // 流水线拍空库墙纸时，改前改后常是同一张图；并排对比等于什么都没说
      if (entry.before.url === entry.after.url) {
        identicalNotes.push(entry.name);
        continue;
      }
      pairs.push(entry);
    } else if (entry.before) {
      singles.push(entry.before);
    } else if (entry.after) {
      singles.push(entry.after);
    }
  }
  return { pairs, singles, identicalNotes };
}

function openShotLightbox(shots, initialIndex = 0) {
  if (!Array.isArray(shots) || !shots.length) return;
  let idx = Math.max(0, Math.min(initialIndex, shots.length - 1));

  const captionNode = el('span', { class: 'sp-shot-lb-caption' }, '');
  const countNode = el('span', { class: 'sp-shot-lb-count num' }, '');
  const imgNode = el('img', { class: 'sp-shot-lb-img', alt: '' });

  const syncView = () => {
    const cur = shots[idx];
    imgNode.src = cur.url;
    imgNode.alt = cur.label || '实拍画面';
    captionNode.textContent = cur.label || '实拍画面';
    countNode.textContent = shots.length > 1 ? `${idx + 1} / ${shots.length}` : '';
  };

  const prevBtn = shots.length > 1 ? el('button', {
    type: 'button',
    class: 'sp-icon-btn sp-shot-lb-nav',
    'aria-label': '上一张画面',
    onclick: () => { idx = (idx - 1 + shots.length) % shots.length; syncView(); },
  }, spIcon('back')) : null;

  const nextBtn = shots.length > 1 ? el('button', {
    type: 'button',
    class: 'sp-icon-btn sp-shot-lb-nav',
    'aria-label': '下一张画面',
    onclick: () => { idx = (idx + 1) % shots.length; syncView(); },
  }, spIcon('chevronRight')) : null;

  const closeBtn = el('button', {
    type: 'button',
    class: 'sp-icon-btn',
    'aria-label': '关闭放大画面',
    onclick: () => closeTopLayerDialog(lb),
  }, spIcon('close'));

  const bar = el('div', { class: 'sp-shot-lb-bar' },
    el('div', { class: 'sp-shot-lb-meta' }, captionNode, countNode),
    el('div', { class: 'sp-shot-lb-tools' }, ...[prevBtn, nextBtn, closeBtn].filter(Boolean)),
  );

  const lb = el('dialog', {
    class: 'sp-shot-lightbox',
    closedby: 'any',
    'aria-label': '放大查看实拍画面',
  }, bar, el('div', { class: 'sp-shot-lb-stage' }, imgNode));

  if (typeof HTMLDialogElement !== 'undefined' && !('closedBy' in HTMLDialogElement.prototype)) {
    lb.addEventListener('click', (event) => {
      if (event.target !== lb) return;
      const rect = lb.getBoundingClientRect();
      const inside = (
        rect.top <= event.clientY &&
        event.clientY <= rect.top + rect.height &&
        rect.left <= event.clientX &&
        event.clientX <= rect.left + rect.width
      );
      if (!inside) closeTopLayerDialog(lb);
    });
  }

  lb.addEventListener('cancel', (event) => {
    event.preventDefault();
    event.stopPropagation();
    closeTopLayerDialog(lb);
  });

  const onLbKey = (event) => {
    if (shots.length > 1 && event.key === 'ArrowLeft') {
      event.preventDefault();
      idx = (idx - 1 + shots.length) % shots.length;
      syncView();
    } else if (shots.length > 1 && event.key === 'ArrowRight') {
      event.preventDefault();
      idx = (idx + 1) % shots.length;
      syncView();
    }
  };
  lb.addEventListener('keydown', onLbKey);
  lb.addEventListener('close', () => lb.remove());

  syncView();
  const hostRoot = document.querySelector('.hk-space-root') || document.body;
  hostRoot.append(lb);
  lb.showModal();
}

// onDismiss：没做决定就关掉（Esc、×、点外面）时调；从「等你定」点进来的，靠它退回那一层，而不是全关。
export function openWorkshopDrawer(item, { onUpdated = null, onAskNijika = null, onDismiss = null } = {}) {
  // 气泡说话栏开着时先收起，别和工房弹层叠两层（ref）
  try { window.dispatchEvent(new CustomEvent('hakoniwa:dismiss-speak-bar')); } catch { /* ignore */ }
  let curtainStream = null;
  let cachedSnap = null;
  let closed = false;
  let acted = false;   // 上线、让它改、不要了：做了决定再关，不算「退回上一层」
  let refreshTimer = null;
  let compareMode = 'split';
  let activePairIdx = 0;
  let splitPct = 50;

  const targetDelivId = Number(item.deliverableId || item.id || 0);
  const stageArea = el('div', { class: 'sp-ws-stage' });
  const reviseInput = el('input', {
    type: 'text',
    class: 'sp-ws-revise-input',
    placeholder: '想让它改哪里？直接说一句',
    'aria-label': '想让它改哪里',
  });

  const reviseBtn = el('button', {
    type: 'button',
    class: 'sp-btn sp-btn-secondary',
    onclick: async () => {
      const note = reviseInput.value.trim();
      if (!note) { reviseInput.focus(); return; }
      reviseBtn.disabled = true;
      try {
        if (item.deliverableId) {
          await actOnDeliverable(item.deliverableId, 'revise', { feedback: note, instruction: note });
          toast('已经让它接着改，改好会再交回来');
          acted = true;
          modal.close();
          if (onUpdated) onUpdated();
        } else if (onAskNijika) {
          acted = true;
          modal.close();
          onAskNijika({ area: item.project, title: item.title, prompt: `关于「${item.title}」，请帮我这样微调：${note}`, autoSend: true });
        }
      } catch (e) {
        toast(e.message || '这句话没发出去，请稍后再试', 'error');
      } finally {
        reviseBtn.disabled = false;
      }
    },
  }, DELIVERABLE_ACTIONS.revise);

  // 这件活叫什么：用当初派给它的那件事的名字；它自己起的标题常常看不懂
  const taskName = item.taskTitle || item.title;
  // 上线前照实说检查和复查的情况，每次随最新拉到的 deliverable 重算，不再停在打开瞬间的旧快照
  const getCheckFacts = (d = null) => {
    const src = d || cachedSnap?.deliverable || item;
    const passed = src.test_passed ?? src.testPassed ?? item.testPassed;
    const failed = src.test_failed ?? src.testFailed ?? item.testFailed;
    const revWords = src.review_words || src.reviewWords || item.reviewWords;
    const reviewed = src.reviewed ?? item.reviewed;
    return [
      checksWords(passed, failed),
      revWords || (reviewed ? '' : NO_REVIEW_WORDS),
    ].filter(Boolean).join('，');
  };

  // 不要这份：和「让它改」「上线」并列的第三个决定。原来新空间里只能上线或重改，重复的、不想要的交付没处放。
  const discardBtn = item.deliverableId ? el('button', {
    type: 'button',
    class: 'sp-ghost-link sp-ws-discard',
    onclick: async () => {
      discardBtn.disabled = true;
      try {
        await actOnDeliverable(item.deliverableId, 'discard', { reason: '在新空间里选了不要这份' });
        toast('这份改动不要了，没有上线');
        acted = true;
        modal.close();
        if (onUpdated) onUpdated();
      } catch (e) {
        toast(e.message || '没能丢掉这份改动，请稍后再试', 'error');
      } finally {
        discardBtn.disabled = false;
      }
    },
  }, DELIVERABLE_ACTIONS.discard) : null;

  const ACTIONABLE_DRAWER_STATES = new Set(['ready', 'ready_unreviewed', 'needs_fix', 'conflict_blocked', 'failed']);
  let currentMergeable = false;
  let currentBlockReason = '';
  let currentHeadSha = String(item.head_sha || item.headSha || '').trim();

  const mergeBlockNote = el('p', {
    class: 'sp-ws-merge-blocked',
    role: 'status',
    'data-merge-block-reason': '',
    hidden: true,
  });

  const requestReviewLabel = el('span', {}, '请求复查');
  const requestReviewBtn = el('button', {
    type: 'button',
    class: 'sp-btn sp-btn-tonal sp-ws-request-review',
    'data-action': 'request-review',
    hidden: true,
    onclick: async () => {
      if (requestReviewBtn.disabled) return;
      requestReviewBtn.disabled = true;
      try {
        if (item.deliverableId) {
          const res = await actOnDeliverable(item.deliverableId, 'request-review', {
            reason: currentBlockReason || '请求安排独立复查',
          });
          toast(res?.enqueued ? '已排审并通知小夏安排独立复查' : '已登记排审请求，等待独立复查');
          const fresh = res?.item
            ? { ...(cachedSnap || {}), deliverable: res.item }
            : await fetchWorkshopCurtain(item.deliverableId);
          cachedSnap = fresh;
          syncActions(fresh?.deliverable || item);
          renderCurtainMode();
          if (onUpdated) onUpdated();
        } else if (onAskNijika) {
          acted = true;
          modal.close();
          onAskNijika({
            area: item.project,
            title: taskName,
            prompt: `请为「${taskName}」安排一次独立复查（不要由原开发会话自审）。`,
            autoSend: true,
          });
        }
      } catch (e) {
        toast(e.message || '没能提交排审请求，请稍后再试', 'error');
      } finally {
        syncActions(cachedSnap?.deliverable || item);
      }
    },
  }, spIcon('sparkles'), requestReviewLabel);

  const mergeBtn = el('button', {
    type: 'button',
    class: 'sp-btn sp-btn-primary',
    'data-action': 'merge',
    onclick: async () => {
      if (mergeBtn.disabled || !currentMergeable) return;
      const ok = await confirmDialog(`采纳「${taskName}」并上线？`, {
        detail: `${item.project} · ${getCheckFacts()}。上线以后不合适可以撤回。`,
        confirm: DELIVERABLE_ACTIONS.merge,
      });
      if (!ok) return;
      if (!currentMergeable) {
        toast(currentBlockReason || '该交付单当前未通过审查门禁，暂不可采纳', 'error');
        return;
      }
      mergeBtn.disabled = true;
      try {
        const mergePayload = currentHeadSha ? { expected_head_sha: currentHeadSha } : {};
        await actOnDeliverable(item.deliverableId || item.id, 'merge', mergePayload);
        toast('正在上线');
        acted = true;
        modal.close();
        if (onUpdated) onUpdated();
      } catch (e) {
        toast(e.message || '没能上线，请稍后再试', 'error');
      } finally {
        mergeBtn.disabled = !currentMergeable;
      }
    },
  }, spIcon('check'), el('span', {}, DELIVERABLE_ACTIONS.merge));

  function syncActions(d) {
    const src = d || item;
    const state = String(src.state || item.state || '').trim();
    const actionable = ACTIONABLE_DRAWER_STATES.has(state);
    const hasExplicitMerge = typeof src.can_merge === 'boolean' || typeof src.canMerge === 'boolean';
    const mergeable = hasExplicitMerge ? Boolean(src.can_merge ?? src.canMerge) : state === 'ready';
    const hasExplicitRevise = typeof src.can_revise === 'boolean' || typeof src.canRevise === 'boolean';
    const revisable = hasExplicitRevise ? Boolean(src.can_revise ?? src.canRevise) : actionable;
    const hasExplicitDiscard = typeof src.can_discard === 'boolean' || typeof src.canDiscard === 'boolean';
    const discardable = hasExplicitDiscard
      ? Boolean(src.can_discard ?? src.canDiscard)
      : (actionable || state === 'queued_mac');
    const blockReason = cleanSpaceCopy(
      src.merge_block_reason ?? src.mergeBlockReason ?? src.status_reason ?? src.whyWaiting ?? ''
    ) || (state === 'ready_unreviewed' ? '尚未在当前提交完成独立审查，禁止跳过放行' : '');
    const hasExplicitReq = typeof src.can_request_review === 'boolean' || typeof src.canRequestReview === 'boolean';
    const canRequestReview = actionable && !mergeable && (
      hasExplicitReq
        ? Boolean(src.can_request_review ?? src.canRequestReview)
        : (state === 'ready_unreviewed' || state === 'needs_fix')
    );
    const requestedAt = String(src.review_requested_at ?? src.reviewRequestedAt ?? '').trim();

    currentMergeable = actionable && mergeable;
    currentBlockReason = blockReason;
    currentHeadSha = String(src.head_sha ?? src.headSha ?? item.head_sha ?? item.headSha ?? '').trim();

    mergeBtn.hidden = !actionable;
    mergeBtn.disabled = !currentMergeable;
    mergeBtn.setAttribute('aria-disabled', String(!currentMergeable));
    mergeBtn.classList.toggle('is-blocked', actionable && !currentMergeable);
    if (actionable && !currentMergeable && blockReason) {
      mergeBtn.title = blockReason;
    } else {
      mergeBtn.removeAttribute('title');
    }

    const showBlockNote = actionable && !currentMergeable && Boolean(blockReason);
    mergeBlockNote.hidden = !showBlockNote;
    mergeBlockNote.textContent = showBlockNote ? `暂不可采纳：${blockReason}` : '';
    mergeBlockNote.setAttribute('data-merge-block-reason', showBlockNote ? blockReason : '');

    requestReviewBtn.hidden = !canRequestReview;
    requestReviewBtn.disabled = !canRequestReview;
    requestReviewLabel.textContent = requestedAt ? '已排审 · 再次提醒' : '请求复查';

    reviseBtn.hidden = !revisable; reviseInput.hidden = !revisable;
    if (discardBtn) discardBtn.hidden = !discardable;
  }
  syncActions(item);

  function renderDiffCaption(changeNotes, { identical = false } = {}) {
    const lines = Array.isArray(changeNotes?.changed) ? changeNotes.changed.filter(Boolean) : [];
    const notice = String(changeNotes?.notice || '').trim();
    if (!lines.length && !notice && !identical) return null;
    const kids = [
      el('h3', { class: 'sp-sub-heading' }, '改前改后有什么区别'),
    ];
    if (identical) {
      kids.push(el('p', { class: 'sp-shots-identical-note' },
        '两张实拍画面一样，首屏看不出这次改动。'));
    }
    if (lines.length) {
      kids.push(el('ul', { class: 'sp-handoff-changes sp-shots-diff-list' },
        ...lines.map((t) => el('li', {}, cleanSpaceCopy(t)))));
    }
    if (notice) {
      kids.push(el('p', { class: 'sp-ws-notice' }, cleanSpaceCopy(notice)));
    }
    if (!lines.length && !notice && identical) {
      kids.push(el('p', { class: 'sp-muted-note' }, '看下面的说明，或打开预览自己试。'));
    }
    return el('div', { class: 'sp-shots-diff-caption', 'aria-label': '改前改后有什么区别' }, ...kids);
  }

  function renderShotsSection(rawShots, changeNotes = null) {
    const { pairs, singles, identicalNotes } = groupShotPairs(rawShots);
    if (!pairs.length && !singles.length && !(identicalNotes && identicalNotes.length) && !(changeNotes?.changed || []).length) {
      return null;
    }

    const section = el('section', { class: 'sp-shots-section', 'aria-label': '改前改后实拍画面' });
    const blocks = [];
    const identical = Boolean(identicalNotes && identicalNotes.length);
    const caption = renderDiffCaption(changeNotes, { identical });

    if (!pairs.length && identical) {
      blocks.push(el('h3', { class: 'sp-sub-heading' }, '改前与改后实拍'));
      if (caption) blocks.push(caption);
      else {
        blocks.push(el('p', { class: 'sp-shots-identical-note' },
          `改前改后画面一样（${identicalNotes.join('、')}），首屏看不出这次改动。看下面的说明，或打开预览自己试。`));
      }
    } else if (caption && !pairs.length) {
      blocks.push(caption);
    }

    if (pairs.length) {
      const safeIdx = Math.min(activePairIdx, pairs.length - 1);
      const curPair = pairs[safeIdx];
      const lightboxShots = [curPair.before, curPair.after, ...singles];

      const pagePills = pairs.length > 1
        ? el('div', { class: 'sp-shots-pages' },
            ...pairs.map((p, i) => el('button', {
              type: 'button',
              class: `sp-chip-btn${i === safeIdx ? ' is-active' : ''}`,
              onclick: () => { activePairIdx = i; renderCurtainMode(); },
            }, p.name)))
        : null;

      const head = el('div', { class: 'sp-shots-head' },
        el('div', { class: 'sp-shots-title-group' },
          el('h3', { class: 'sp-sub-heading' }, '改前与改后实拍'),
          pagePills,
        ),
        el('div', { class: 'sp-shots-tools' },
          el('div', { class: 'sp-seg sp-shots-mode-seg' },
            el('button', {
              type: 'button',
              class: `sp-seg-btn${compareMode === 'split' ? ' is-active' : ''}`,
              onclick: () => { compareMode = 'split'; renderCurtainMode(); },
            }, '滑杆叠比'),
            el('button', {
              type: 'button',
              class: `sp-seg-btn${compareMode === 'side' ? ' is-active' : ''}`,
              onclick: () => { compareMode = 'side'; renderCurtainMode(); },
            }, '左右并排'),
          ),
          el('button', {
            type: 'button',
            class: 'sp-chip-btn',
            onclick: () => openShotLightbox(lightboxShots, 1),
          }, spIcon('expand'), el('span', {}, '放大细看')),
        ),
      );
      blocks.push(head);
      if (caption) blocks.push(caption);

      if (compareMode === 'split') {
        const rangeId = `sp-shot-range-${targetDelivId || 'x'}`;
        const pctNode = el('span', { class: 'sp-shot-pct num' }, `改前 ${splitPct}% · 改后 ${100 - splitPct}%`);
        const stage = el('div', {
          class: 'sp-shot-compare',
          style: `--split-pct: ${splitPct}%`,
        },
          el('img', {
            class: 'sp-shot-img is-after',
            src: curPair.after.url,
            alt: `${curPair.name} 改后画面`,
            draggable: 'false',
          }),
          el('div', { class: 'sp-shot-before-clip' },
            el('img', {
              class: 'sp-shot-img is-before',
              src: curPair.before.url,
              alt: `${curPair.name} 改前画面`,
              draggable: 'false',
            }),
          ),
          el('div', { class: 'sp-shot-divider', 'aria-hidden': 'true' },
            el('span', { class: 'sp-shot-knob' }, spIcon('back'), spIcon('chevronRight')),
          ),
          el('span', { class: 'sp-shot-tag is-before' }, '改前'),
          el('span', { class: 'sp-shot-tag is-after' }, '改后'),
        );

        const slider = el('input', {
          id: rangeId,
          type: 'range',
          class: 'sp-shot-range',
          min: '0',
          max: '100',
          step: '1',
          value: String(splitPct),
          'aria-valuetext': `改前 ${splitPct}%，改后 ${100 - splitPct}%`,
        });

        const applyPct = (nextVal) => {
          const clamped = Math.max(0, Math.min(100, Math.round(Number(nextVal) || 0)));
          splitPct = clamped;
          slider.value = String(clamped);
          slider.setAttribute('aria-valuetext', `改前 ${clamped}%，改后 ${100 - clamped}%`);
          slider.style.setProperty('--attr-min', '0');
          slider.style.setProperty('--attr-max', '100');
          slider.style.setProperty('--control-value', String(clamped));
          stage.style.setProperty('--split-pct', `${clamped}%`);
          pctNode.textContent = `改前 ${clamped}% · 改后 ${100 - clamped}%`;
        };
        applyPct(splitPct);
        slider.addEventListener('input', () => applyPct(slider.value));

        let scrubbing = false;
        let moved = false;
        let downX = 0;
        const scrubAt = (clientX) => {
          const rect = stage.getBoundingClientRect();
          if (!rect.width) return;
          applyPct(((clientX - rect.left) / rect.width) * 100);
        };
        stage.addEventListener('pointerdown', (e) => {
          if (e.button && e.button !== 0) return;
          scrubbing = true;
          moved = false;
          downX = e.clientX;
          stage.setPointerCapture?.(e.pointerId);
        });
        stage.addEventListener('pointermove', (e) => {
          if (!scrubbing) return;
          if (Math.abs(e.clientX - downX) > 3) moved = true;
          if (moved) scrubAt(e.clientX);
        });
        stage.addEventListener('pointerup', (e) => {
          if (!scrubbing) return;
          scrubbing = false;
          if (!moved) {
            const rect = stage.getBoundingClientRect();
            const clickedBefore = rect.width > 0 && (e.clientX - rect.left) / rect.width < splitPct / 100;
            openShotLightbox(lightboxShots, clickedBefore ? 0 : 1);
          }
        });
        stage.addEventListener('pointercancel', () => { scrubbing = false; });

        blocks.push(
          stage,
          el('div', { class: 'sp-shot-slider-row' },
            el('label', { class: 'sp-shot-slider-label', for: rangeId }, '左右滑动对比'),
            slider,
            pctNode,
          ),
        );
      } else {
        blocks.push(
          el('div', { class: 'sp-shot-side-grid' },
            ...[
              [curPair.before, '改前', 0],
              [curPair.after, '改后', 1],
            ].map(([s, tag, lbIdx]) => el('button', {
              type: 'button',
              class: 'sp-shot-card',
              onclick: () => openShotLightbox(lightboxShots, lbIdx),
            },
              el('div', { class: 'sp-shot-card-media' },
                el('img', { src: s.url, alt: s.label, loading: 'lazy' }),
                el('span', { class: `sp-shot-tag ${lbIdx === 0 ? 'is-before' : 'is-after'}` }, tag),
              ),
              el('span', { class: 'sp-shot-card-caption' }, s.label),
            )),
          ),
        );
      }
    }

    if (singles.length) {
      if (!pairs.length) {
        blocks.push(el('h3', { class: 'sp-sub-heading' }, '实拍画面'));
      }
      blocks.push(
        el('div', { class: 'sp-shot-strip' },
          ...singles.map((s, idx) => el('button', {
            type: 'button',
            class: 'sp-shot-card is-compact',
            onclick: () => openShotLightbox(singles, idx),
          },
            el('div', { class: 'sp-shot-card-media' },
              el('img', { src: s.url, alt: s.label, loading: 'lazy' }),
            ),
            el('span', { class: 'sp-shot-card-caption' }, s.label),
          )),
        ),
      );
    }

    section.replaceChildren(...blocks.filter(Boolean));
    return section;
  }

  // 每一步怎么说只有一张表（static/words.js 的 describeRunStep）。这里用「做过什么」那一句；
  // 旧桌面的进度条用同一步的「现在在做什么」那一句。认不出的步骤照原样显示，不编。
  function stepWords(ev, reviewerName = '', again = false) {
    return cleanSpaceCopy(describeRunStep(ev, { hand: item.coderHand, reviewer: reviewerName, previewLive, again }).log);
  }

  // 「9 files changed, 110 insertions(+), 16 deletions(-)」说成平常话
  function diffWords(raw) {
    const m = String(raw || '').match(/(\d+)\s+files?\s+changed(?:,\s*(\d+)\s+insertions?\(\+\))?(?:,\s*(\d+)\s+deletions?\(-\))?/i);
    if (!m) return cleanSpaceCopy(raw || '');
    return [`动了 ${m[1]} 个文件`, m[2] ? `加了 ${m[2]} 行` : '', m[3] ? `删了 ${m[3]} 行` : ''].filter(Boolean).join('，');
  }

  // 逐行改动：默认折着，想看再点开。加上的、删掉的各一种底色；太长只显示前面一段。
  function diffFold(text) {
    const all = String(text).split('\n');
    const MAX = 500;
    const rows = all.slice(0, MAX).map((line) => {
      let cls = 'sp-diff-line';
      if (line.startsWith('diff --git ')) {
        const m = line.match(/ b\/(\S+)/);
        return el('div', { class: 'sp-diff-file' }, m ? m[1] : line);
      }
      if (line.startsWith('+++ ') || line.startsWith('--- ') || line.startsWith('index ')) return null;
      if (line.startsWith('@@')) cls += ' is-hunk';
      else if (line.startsWith('+')) cls += ' is-add';
      else if (line.startsWith('-')) cls += ' is-del';
      return el('div', { class: cls }, line || ' ');
    }).filter(Boolean);
    return el('details', { class: 'sp-diff-fold' },
      el('summary', {}, '逐行改动'),
      el('div', { class: 'sp-diff' }, ...rows,
        all.length > MAX ? el('div', { class: 'sp-diff-line is-hunk' }, `后面还有 ${all.length - MAX} 行没有显示`) : null),
    );
  }

  async function renderCurtainMode() {
    if (!cachedSnap) {
      stageArea.replaceChildren(el('p', { class: 'sp-muted-note' }, '正在读它的改动记录…'));
    }
    try {
      const snap = cachedSnap || await fetchWorkshopCurtain(item.deliverableId || item.id);
      cachedSnap = snap;
      if (closed) return;

      const deliv = snap?.deliverable || null;
      syncActions(deliv || item);
      const files = Array.isArray(deliv?.files_changed) ? deliv.files_changed : (item.filesChanged || []);
      const shots = (Array.isArray(deliv?.screenshots) && deliv.screenshots.length)
        ? deliv.screenshots
        : (item.screenshots || []);
      const diffText = String(snap?.diff || '').trim();
      const changed = el('div', { class: 'sp-ws-facts' },
        el('details', { class: 'sp-diff-fold' }, el('summary', {}, '检查详情'), el('p', { class: 'sp-ws-facts-said' }, `${[item.coderHand ? nameThen(item.coderHand, '改的') : '', deliv?.diff_stat ? diffWords(deliv.diff_stat) : '', getCheckFacts(deliv)].filter(Boolean).join('，')}。`)),
        files.length ? el('div', { class: 'sp-ws-files' }, ...files.map((f) => el('span', { class: 'sp-file-pill' }, f))) : null,
        diffText ? diffFold(diffText) : null,
      );

      const currentState = deliv?.state || item.state;
      const summaryText = cleanSpaceCopy(deliv?.summary || item.summary || '');
      const didWhat = summaryText
        ? el('div', { class: 'sp-ws-did-what', role: 'note' },
            el('h3', { class: 'sp-sub-heading' }, 'T3 改动说明'),
            el('p', { class: 'sp-ws-facts-said' }, summaryText))
        : null;
      const t3ThreadId = String(deliv?.t3_thread_id || item.t3_thread_id || item.t3ThreadId || '').trim();
      const openT3Btn = el('button', {
        type: 'button',
        class: 'sp-chip-btn is-accent',
        onclick: () => {
          acted = true;
          modal.close();
          openInT3Workspace({ threadId: t3ThreadId, project: deliv?.project || item.project || '' });
        },
      }, t3ThreadId ? '进工坊看原会话 / 接手' : '进工坊工作台');
      const reasonText = cleanSpaceCopy(deliv?.merge_block_reason || deliv?.status_reason || currentBlockReason || '');
      const status = el('div', { class: 'sp-ws-current', role: 'status' },
        el('div', { style: 'display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap' },
          el('strong', {}, deliv?.status_label || stateWords(currentState).label),
          openT3Btn,
        ),
        currentState === 'revising' ? el('p', {}, `已${DELIVERABLE_ACTIONS.revise}，T3 正在原会话继续修改。`) : null,
        !currentMergeable && reasonText
          ? el('p', { class: 'sp-ws-status-block' }, reasonText)
          : (reasonText ? el('details', { class: 'sp-diff-fold' }, el('summary', {}, '原因'), el('p', {}, reasonText)) : null));
      stageArea.replaceChildren(...[
        status,
        didWhat,
        renderShotsSection(shots, null),
        el('section', { class: 'sp-curtain-col' },
          el('h3', { class: 'sp-sub-heading' }, '改了哪些地方'),
          changed,
        ),
      ].filter(Boolean));
    } catch {
      stageArea.replaceChildren(el('p', { class: 'sp-muted-note' }, '没读到这份改动的记录，稍后再试。'));
    }
  }

  renderCurtainMode();

  async function refreshStatus() {
    if (closed || isFixtureMode()) return;
    try {
      const fresh = await fetchWorkshopCurtain(item.deliverableId || item.id);
      if (closed) return;
      const signature = snap => JSON.stringify([
        snap?.deliverable?.state,
        snap?.deliverable?.updated_at,
        snap?.deliverable?.can_merge,
        snap?.deliverable?.merge_block_reason,
        snap?.deliverable?.review_requested_at,
      ]);
      if (signature(fresh) !== signature(cachedSnap)) {
        cachedSnap = fresh;
        syncActions(fresh.deliverable || item);
        renderCurtainMode();
        onUpdated?.();
      }
    } catch { /* 保留上一份已知状态，下一次继续核对 */ }
    if (!closed) refreshTimer = setTimeout(refreshStatus, 8000);
  }
  if (!isFixtureMode()) refreshTimer = setTimeout(refreshStatus, 8000);

  const footer = el('div', { class: 'sp-ws-footer' },
    mergeBlockNote,
    el('div', { class: 'sp-ws-revise-row' }, reviseInput, reviseBtn),
    el('div', { class: 'sp-dialog-actions' }, discardBtn, requestReviewBtn, mergeBtn),
  );

  const modal = mountModalDialog({
    title: taskName,
    kicker: `${item.project} · ${nameThen(item.coderHand, '交回来的改动')}`,
    wide: true,
    bodyNode: el('div', { class: 'sp-ws-wrap' }, stageArea),
    footerNode: footer,
    onClose: () => {
      closed = true; clearTimeout(refreshTimer);
      // 关它是因为别的浮层要开（比如搜索）就不退回去；放到下一拍，等那一层先开出来再看
      if (!acted && onDismiss) {
        setTimeout(() => { if (!document.querySelector('dialog.sp-dialog[open], dialog.ui-alert[open]')) onDismiss(); }, 0);
      }
      if (curtainStream) { curtainStream.close(); curtainStream = null; }
    },
  });
  modal.dialog.classList.add('sp-workshop-dialog');
  return modal;
}
