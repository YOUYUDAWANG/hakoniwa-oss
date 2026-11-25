// ★ Hakoniwa OS 交付详情与编码进度组件 (os-preview-win.js)
// - 在 #/os 预览视图中展示改前/改后截图对比与改动依据，以及一键合并上线 / 退回重改 / 丢弃分支。
// - 提供 mountCurtainProgress()：展示当前派活任务进度。

import { el, api, cleanPreview } from '../lib.js';
import { sfx } from './os-audio.js';
import { skin } from './os-skin.js';
import { post, pill, act, toastOS } from './os-brain.js';
import { put, emitFocusContext } from './os-app-shared.js';
import { describeCurtainEvent, initialCurtainState } from './curtain-words.js';
import { handLabel, stateWords, checksWords, DELIVERABLE_ACTIONS, RUN_STAGE_SHORT, HANDOFF_VIEW_NAME } from '../words.js';

const SVG = {
  winIcon: '<span class="os-win-icon-badge" style="--badge-bg:linear-gradient(145deg,#EFF6FF,#DBEAFE);color:#2563EB;"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="3" width="20" height="14" rx="2.5"/><path d="M8 21h8M12 17v4"/><path d="m9.5 8.5-2 2 2 2M14.5 8.5l2 2-2 2"/></svg></span>',
  refresh: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 12a8 8 0 1 1-2.34-5.66M20 4v4h-4"/></svg>',
  close: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18"/></svg>',
  ext: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M7 17L17 7M9 7h8v8"/></svg>',
  play: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="2" y="3" width="20" height="14" rx="2.5"/><path d="m10 7.5 4.5 2.5-4.5 2.5z"/><path d="M8 21h8"/></svg>',
};

// 编程手的名字只有一张表（static/words.js，从 hakoniwa/words.py 生成）。这里原来有自己的一份，
// 同一只手这边叫「Codex CLI」，后端叫「Codex」，新空间叫「Codex 验证手」。
export function formatCoderLabel(raw) {
  return handLabel(raw);
}

// 标题栏元信息胶囊：项目名在最前，后面一颗是状态、编码手、复查。纯数据，渲染交给 renderToolbar。
// 状态放最前（等你点头 / 已上线……），和新空间卡片左上角是同一个词。
export function previewHeaderPills(d) {
  const project = cleanPreview(String(d?.project || '')).trim();
  const coder = d?.coder_label || formatCoderLabel(d?.coder_hand);
  const reviewer = d?.reviewer_label;
  const status = d?.status_short || (d?.state ? stateWords(d.state).short : '');
  const reviewPart = d?.review_words
    || (reviewer ? `${reviewer}复查` : ((d?.status_short || d?.state) ? '没有人复查过' : ''));
  const badgeText = [status, coder, reviewPart].filter(Boolean).join(' · ');
  return [
    project ? { text: project, cls: 'os-preview-project-pill' } : null,
    badgeText ? { text: badgeText, cls: 'os-preview-hand-pill' } : null,
  ].filter(Boolean);
}

export function isWorktreeDispatchItem(item) {
  const mode = String(item?.action?.mode || '');
  return item?.action?.type === 'dispatch' && (mode === 'worktree_dev' || mode === 'worktree_revise');
}

export function isActiveWorktreeItem(item) {
  if (!isWorktreeDispatchItem(item)) return false;
  if (item.status === 'undone' || item.status === 'rejected') return false;
  const execState = String(item?.exec?.state || '');
  if (['failed', 'cancelled'].includes(execState)) return false;
  const delivState = String(item?.exec?.deliverable_state || '').toLowerCase();
  if (item?.exec?.deliverable_id && ['ready', 'ready_unreviewed', 'deployed', 'auto_merged', 'discarded', 'reverted'].includes(delivState)) {
    return false;
  }
  if (item.status === 'done' && execState === 'done') return false;
  return true;
}

const CURTAIN_STAGES = [
  { key: 'cloning', match: ['dispatched', 'cloning'], label: RUN_STAGE_SHORT.cloning },
  { key: 'coding', match: ['coding'], label: RUN_STAGE_SHORT.coding },
  { key: 'test_gate', match: ['test_gate'], label: RUN_STAGE_SHORT.test_gate },
  { key: 'review', match: ['review'], label: RUN_STAGE_SHORT.review },
  { key: 'ready', match: ['preview_slot_ready', 'completed'], label: RUN_STAGE_SHORT.ready },
];

export function extractDeliverableShots(d) {
  const shots = [];
  if (!d) return shots;
  if (Array.isArray(d.screenshots)) {
    for (const s of d.screenshots.slice(0, 4)) {
      if (typeof s === 'string') shots.push({ label: '实机截图', url: s });
      else if (s && s.url) shots.push({ label: s.label || '实机截图', url: s.url });
    }
  } else if (d.screenshots && typeof d.screenshots === 'object') {
    if (d.screenshots.before) shots.push({ label: '改前', url: d.screenshots.before });
    if (d.screenshots.after) shots.push({ label: '改后', url: d.screenshots.after });
  } else {
    if (d.before_url || d.before_screenshot || d.before_screenshot_url) {
      shots.push({ label: '改前', url: d.before_url || d.before_screenshot || d.before_screenshot_url });
    }
    if (d.after_url || d.after_screenshot || d.after_screenshot_url) {
      shots.push({ label: '改后', url: d.after_url || d.after_screenshot || d.after_screenshot_url });
    }
  }
  return dropIdenticalShotPairs(shots);
}

/** 改前改后 URL 完全一样的页丢掉，并记下页名（空库墙纸对比常见）。 */
export function dropIdenticalShotPairs(rawShots) {
  const list = Array.isArray(rawShots) ? rawShots.filter((s) => s && s.url) : [];
  const beforeByPage = new Map();
  const identical = new Set();
  for (const s of list) {
    const lbl = String(s.label || '').trim();
    const mBefore = lbl.match(/^改前(?:\s*[·:：-]\s*(.*))?$/);
    const mAfter = lbl.match(/^改后(?:\s*[·:：-]\s*(.*))?$/);
    if (mBefore) beforeByPage.set((mBefore[1] || '主画面').trim() || '主画面', s.url);
    else if (mAfter) {
      const page = (mAfter[1] || '主画面').trim() || '主画面';
      if (beforeByPage.get(page) === s.url) identical.add(page);
    }
  }
  if (!identical.size) return list;
  return list.filter((s) => {
    const lbl = String(s.label || '').trim();
    const m = lbl.match(/^改(?:前|后)(?:\s*[·:：-]\s*(.*))?$/);
    if (!m) return true;
    const page = (m[1] || '主画面').trim() || '主画面';
    return !identical.has(page);
  });
}

export function identicalShotPages(rawShots) {
  const list = Array.isArray(rawShots) ? rawShots.filter((s) => s && s.url) : [];
  const beforeByPage = new Map();
  const pages = [];
  for (const s of list) {
    const lbl = String(s.label || '').trim();
    const mBefore = lbl.match(/^改前(?:\s*[·:：-]\s*(.*))?$/);
    const mAfter = lbl.match(/^改后(?:\s*[·:：-]\s*(.*))?$/);
    if (mBefore) beforeByPage.set((mBefore[1] || '主画面').trim() || '主画面', s.url);
    else if (mAfter) {
      const page = (mAfter[1] || '主画面').trim() || '主画面';
      if (beforeByPage.get(page) === s.url && !pages.includes(page)) pages.push(page);
    }
  }
  return pages;
}

export function mountCurtainProgress(item, { compact = false, onCompleted = null } = {}) {
  const itemId = item?.id;
  const coderRaw = item?.exec?.coder_hand || item?.action?.coder_hand || item?.action?.to || 'claude-cli';
  const coderName = formatCoderLabel(coderRaw) || '编程手';
  const project = item?.action?.project || '';
  const title = cleanPreview(item?.title || '正在独立分支实现改动');

  // 还没收到任何进度时只说知道的：已派出、没有回音、或者上次失败在哪（见 curtain-words.js）
  const first = initialCurtainState(item);
  const quiet = first.tone === 'failed' || first.tone === 'silent';
  const dotEl = el('span', { class: 'os-curtain-dot' + (quiet ? ' is-err' : ' is-live'), 'aria-hidden': 'true' });
  const statusPill = el('span', { class: 'os-soft-pill ' + (quiet ? 'is-hot' : 'is-due') }, first.pill);
  const detailEl = el('p', { class: 'os-curtain-detail' }, first.text);
  const actionsSlot = el('div', { class: 'os-curtain-acts' });

  const stepNodes = CURTAIN_STAGES.map((st) => {
    const node = el('span', { class: 'os-curtain-step', 'data-stage': st.key }, st.label);
    return { ...st, node };
  });

  const card = el('div', {
    class: 'os-curtain-card' + (compact ? ' is-compact' : ''),
    'data-item-id': itemId ?? '',
  },
  el('div', { class: 'os-curtain-head' },
    dotEl,
    pill(coderName),
    project ? pill(project) : null,
    el('strong', { class: 'os-curtain-title' }, title),
    statusPill),
  el('div', { class: 'os-curtain-steps', role: 'list' }, ...stepNodes.map((s) => s.node)),
  detailEl,
  actionsSlot);

  let currentIdx = 0;
  let knownDeliverableId = item?.exec?.deliverable_id || null;
  let finished = false;
  let es = null;

  const renderPreviewAction = () => {
    actionsSlot.replaceChildren();
    if (!knownDeliverableId) return;
    actionsSlot.append(
      el('button', {
        type: 'button',
        class: 'os-ghost-pill is-primary os-preview-open-btn',
        onclick: () => {
          sfx.click();
          window.__nijikaOpenPreview?.({ id: knownDeliverableId, title, project });
        },
      }, el('span', { class: 'os-btn-inline-ico', html: SVG.play }), '窗口实时预览'),
    );
  };

  // live=false：页面打开时回放的历史。历史里已经是「完成」的，只把卡片画成完成，不再叫 onCompleted——
  // onCompleted 会重画整页，重画又生成同一张卡、再回放到「完成」，2026-11-13 手机宽度的今天页因此每秒重画二十多次。
  const applyEvent = (ev, live = true) => {
    if (!ev || typeof ev !== 'object') return;
    const step = String(ev.step || '');
    const st = String(ev.status || 'running');
    const words = describeCurtainEvent(ev, coderName);
    detailEl.textContent = ev.summary ? String(ev.summary) : words.text;
    if (words.tone === 'running' || words.tone === 'waiting') {
      statusPill.textContent = words.pill;
      statusPill.className = 'os-soft-pill is-due';
      dotEl.classList.remove('is-err');
      dotEl.classList.add('is-live');
    }
    if (ev.meta?.deliverable_id) {
      knownDeliverableId = ev.meta.deliverable_id;
      renderPreviewAction();
    }
    const hitIdx = stepNodes.findIndex((s) => s.match.includes(step));
    if (hitIdx >= 0 && hitIdx >= currentIdx) currentIdx = hitIdx;

    stepNodes.forEach((s, idx) => {
      s.node.classList.toggle('is-done', idx < currentIdx || (step === 'completed' && idx <= currentIdx));
      s.node.classList.toggle('is-active', idx === currentIdx && step !== 'completed' && st !== 'failed');
      s.node.classList.toggle('is-failed', idx === currentIdx && (step === 'failed' || st === 'failed'));
    });

    if (step === 'failed' || st === 'failed') {
      finished = true;
      dotEl.classList.remove('is-live');
      dotEl.classList.add('is-err');
      statusPill.textContent = words.pill;
      statusPill.className = 'os-soft-pill is-hot';
      if (es) { es.close(); es = null; }
      return;
    }

    if (step === 'preview_slot_ready' || step === 'completed') {
      statusPill.textContent = '可预览验收';
      statusPill.className = 'os-soft-pill is-ok';
      renderPreviewAction();
    }

    if (step === 'completed') {
      finished = true;
      dotEl.classList.remove('is-live');
      dotEl.classList.add('is-done');
      if (es) { es.close(); es = null; }
      if (live && onCompleted) onCompleted(ev);
    }
  };

  if (knownDeliverableId) renderPreviewAction();

  return card;
}

export function buildPreviewApp({ wm, hub, nav, onDeliverableChanged }) {
  let current = null;
  let returnWinId = 'today';
  let mode = 'live';         // 'live' | 'shots' | 'basis'
  let viewport = 'fit';      // 'fit' | 'desktop' | 'mobile'
  let routeHash = '#/os';
  let slotStatus = { checking: false, active: false, reachable: false, branch: '' };
  let zoomedShotUrl = '';
  let resizeObs = null;

  const headerMetaEl = el('span', { class: 'os-preview-header-meta' });
  const toolbarEl = el('div', { class: 'os-preview-toolbar' });
  const reviseBarEl = el('div', { class: 'os-preview-revise-bar', hidden: true });
  const stageEl = el('div', { class: 'os-preview-stage' });
  const root = el('div', { class: 'os-preview-root' }, toolbarEl, reviseBarEl, stageEl);

  const cleanupObserver = () => {
    if (resizeObs) {
      resizeObs.disconnect();
      resizeObs = null;
    }
  };

  const leavePreview = () => {
    cleanupObserver();
    if (returnWinId === 'projects') nav.openProjects?.();
    else if (returnWinId === 'today') nav.openToday?.('do');
    else wm.close('preview');
  };

  const reloadActivePreview = () => {
    if (!current) return;
    sfx.click();
    probeAndRender({ forceReloadIframe: true });
  };

  const headerBtns = el('div', { class: 'os-titlebar-btn-row' },
    headerMetaEl,
    el('button', {
      type: 'button',
      class: 'os-ghost-pill os-title-pill',
      onclick: leavePreview,
    }, '← 返回列表'),
    el('button', {
      type: 'button',
      class: 'os-titlebar-icon-btn',
      title: '重新加载候选预览',
      'aria-label': '重新加载候选预览',
      html: SVG.refresh,
      onclick: reloadActivePreview,
    }),
    el('button', {
      type: 'button',
      class: 'os-titlebar-icon-btn',
      title: '关闭预览窗口 (⌘W)',
      'aria-label': '关闭预览窗口',
      html: SVG.close,
      onclick: () => wm.close('preview'),
    }));

  const winNode = wm.createWindow({
    id: 'preview',
    title: HANDOFF_VIEW_NAME,
    iconSvg: SVG.winIcon,
    posClass: 'pos-page',
    minWidth: 420,
    minHeight: 340,
    headerExtra: headerBtns,
    bodyNode: root,
    onClose: () => {
      cleanupObserver();
    },
  });

  const setWindowTitle = (text) => {
    const titleNode = winNode.querySelector('.os-win-title-text, .os-win-title strong, .os-win-title');
    if (titleNode && titleNode.childNodes.length) {
      for (const n of titleNode.childNodes) {
        if (n.nodeType === Node.TEXT_NODE && n.textContent.trim()) {
          n.textContent = text;
          return;
        }
      }
    }
  };

  const syncCompanionFocus = (d) => {
    if (!d) return;
    const subParts = [
      d.coder_label || formatCoderLabel(d.coder_hand),
      d.reviewer_label,
      (d.test_passed || d.test_failed) ? checksWords(d.test_passed, d.test_failed) : '',
    ].filter(Boolean);
    emitFocusContext({
      app: 'preview',
      app_id: 'preview',
      app_label: HANDOFF_VIEW_NAME,
      kind: 'deliverable',
      id: d.id,
      title: cleanPreview(d.title || '候选开发改动'),
      subtitle: subParts.join(' · '),
      summary: cleanPreview(d.summary || ''),
    });
  };

  const notifyChanged = async () => {
    if (onDeliverableChanged) await onDeliverableChanged();
    await hub.refresh(['today', 'butler', 'projects']);
  };

  const buildBasisSection = (d) => {
    const coder = d.coder_label || formatCoderLabel(d.coder_hand) || '本机编码手';
    const reviewer = d.reviewer_label || '';
    const passed = Number(d.test_passed || 0);
    const evidenceRows = Array.isArray(d.raw_evidence)
      ? d.raw_evidence.filter((e) => e && (e.label || e.text))
      : [];
    return el('section', { class: 'os-preview-basis-pane' },
      el('div', { class: 'os-preview-meta-grid' },
        el('div', { class: 'os-preview-stat-block' },
          el('span', { class: 'os-preview-stat-label' }, '编码实现'),
          el('strong', { class: 'os-preview-stat-val' }, coder)),
        el('div', { class: 'os-preview-stat-block' },
          el('span', { class: 'os-preview-stat-label' }, '复查'),
          el('strong', { class: 'os-preview-stat-val' }, d.review_words || reviewer || '没有人复查过')),
        el('div', { class: 'os-preview-stat-block' },
          el('span', { class: 'os-preview-stat-label' }, '零跳过测试门禁'),
          el('strong', { class: 'os-preview-stat-val num' }, (passed > 0 || Number(d.test_failed || 0) > 0) ? checksWords(passed, d.test_failed) : (d.status_label || stateWords(d.state).label)))),
      d.summary ? el('div', { class: 'os-preview-summary-card' },
        el('span', { class: 'os-preview-stat-label' }, '改动摘要'),
        el('p', {}, cleanPreview(d.summary))) : null,
      evidenceRows.length ? el('div', { class: 'os-preview-summary-card' },
        el('span', { class: 'os-preview-stat-label' }, '验证与文件明细'),
        el('div', { class: 'os-card-list' },
          ...evidenceRows.map((ev) => el('div', { class: 'os-done-row' },
            el('span', { class: 'os-soft-pill' }, String(ev.label || '依据')),
            el('div', { class: 'os-task-body' },
              el('small', { class: 'os-task-meta' }, String(ev.text || ''))))))) : null);
  };

  const buildShotsSection = (d) => {
    // extractDeliverableShots 已丢掉改前=改后的页；这里再算一次页名，用来写说明
    const identicalPages = identicalShotPages(Array.isArray(d?.screenshots) ? d.screenshots : []);
    const shots = extractDeliverableShots(d);
    if (!shots.length) {
      // 该拍却没拍成的，说为什么（流水线把原因记在依据里的「界面截图」一栏）；不涉及界面的改动本来就不拍
      const why = (Array.isArray(d.raw_evidence) ? d.raw_evidence : []).find((e) => e && e.label === '界面截图' && e.text);
      const same = identicalPages.length
        ? `改前改后画面一样（${identicalPages.join('、')}），首屏看不出这次改动`
        : '';
      return el('div', { class: 'os-preview-empty-box' },
        el('strong', {}, same || (why ? `这次的界面截图${String(why.text)}` : '本次改动没有附带静态截图')),
        el('p', { class: 'os-muted-count' }, '可以切到「实时交互」直接点开试，或在「改动依据」看检查和复查的明细。'));
    }
    if (zoomedShotUrl) {
      const hit = shots.find((s) => s.url === zoomedShotUrl) || shots[0];
      return el('div', { class: 'os-preview-shot-zoom' },
        el('div', { class: 'os-preview-shot-zoom-bar' },
          pill(hit.label),
          el('button', {
            type: 'button',
            class: 'os-ghost-pill',
            onclick: () => { zoomedShotUrl = ''; renderContent(); },
          }, '返回并排对比')),
        el('img', { src: hit.url, alt: hit.label }));
    }
    return el('div', { class: 'os-preview-shots-grid' },
      ...shots.map((s) => el('figure', {
        class: 'os-preview-shot-card',
        onclick: () => { zoomedShotUrl = s.url; renderContent(); },
      },
      el('div', { class: 'os-preview-shot-head' },
        pill(s.label),
        el('span', { class: 'os-muted-count' }, '点击放大')),
      el('img', { src: s.url, alt: s.label, loading: 'lazy' }))));
  };

  const renderToolbar = () => {
    if (!current) {
      toolbarEl.replaceChildren();
      reviseBarEl.replaceChildren();
      reviseBarEl.hidden = true;
      headerMetaEl.replaceChildren();
      return;
    }
    const d = current;
    const id = encodeURIComponent(String(d.id ?? ''));
    const title = cleanPreview(d.title || '候选开发改动');
    const state = String(d.state || d.status || 'ready').toLowerCase();
    const isDeployed = ['deployed', 'auto_merged', 'reverting'].includes(state);
    const canMerge = d.can_merge !== undefined ? Boolean(d.can_merge) : ['ready', 'ready_unreviewed', 'conflict_blocked', 'failed'].includes(state);
    const canRevise = d.can_revise !== undefined ? Boolean(d.can_revise) : ['ready', 'ready_unreviewed', 'needs_fix', 'conflict_blocked', 'failed'].includes(state);
    const canDiscard = d.can_discard !== undefined ? Boolean(d.can_discard) : !isDeployed;
    const shots = extractDeliverableShots(d);

    const metaPills = previewHeaderPills(d).map((p, i, all) => {
      const node = pill(p.text, p.cls);
      if (i < all.length - 1) node.style.marginInlineEnd = '6px';
      return node;
    });
    headerMetaEl.replaceChildren(...metaPills);

    const modeTabs = [
      { id: 'live', label: '实时交互' },
      { id: 'shots', label: shots.length ? `改前/改后 (${shots.length})` : '改前/改后' },
      { id: 'basis', label: '改动依据' },
    ];
    const modeSeg = el('div', { class: 'os-segmented-bar os-preview-seg' },
      ...modeTabs.map((t) => el('button', {
        type: 'button',
        class: 'os-seg-pill' + (mode === t.id ? ' is-active' : ''),
        onclick: () => {
          sfx.click();
          mode = t.id;
          zoomedShotUrl = '';
          renderToolbar();
          renderContent();
        },
      }, t.label)));

    const vpSeg = (mode === 'live' && slotStatus.reachable)
      ? el('div', { class: 'os-segmented-bar os-preview-seg os-preview-vp-seg' },
          ...[
            { id: 'fit', label: '自适应' },
            { id: 'desktop', label: '桌面' },
            { id: 'mobile', label: '手机' },
          ].map((vp) => el('button', {
            type: 'button',
            class: 'os-seg-pill' + (viewport === vp.id ? ' is-active' : ''),
            onclick: () => {
              sfx.click();
              viewport = vp.id;
              renderToolbar();
              renderContent({ preserveIframe: true });
            },
          }, vp.label)))
      : null;

    const reviseInput = el('input', {
      type: 'text',
      class: 'os-clean-input',
      placeholder: `告诉${skin.name()}哪里还要调（例如：间距再松一点、字号调小）`,
    });
    reviseBarEl.replaceChildren(
      reviseInput,
      act('发回重改', async () => {
        const reason = reviseInput.value.trim();
        if (!reason) { reviseInput.focus(); return; }
        await post(`/api/dev/deliverables/${id}/revise`, { feedback: reason, reason });
        toastOS(`已退回给${skin.name()}继续调整`);
        reviseBarEl.hidden = true;
        await notifyChanged();
        leavePreview();
      }, { primary: true }),
      el('button', {
        type: 'button',
        class: 'os-ghost-pill',
        onclick: () => { reviseBarEl.hidden = true; },
      }, '收起'),
    );

    let confirmDiscard = false;
    const discardBtn = canDiscard ? el('button', {
      type: 'button',
      class: 'os-ghost-pill os-preview-nowrap',
      onclick: async () => {
        if (!confirmDiscard) {
          confirmDiscard = true;
          discardBtn.textContent = '确认不要';
          discardBtn.classList.add('is-danger');
          setTimeout(() => {
            if (discardBtn.isConnected) {
              confirmDiscard = false;
              discardBtn.textContent = DELIVERABLE_ACTIONS.discard;
              discardBtn.classList.remove('is-danger');
            }
          }, 4000);
          return;
        }
        discardBtn.disabled = true;
        try {
          await post(`/api/dev/deliverables/${id}/discard`, {});
          toastOS(`「${title}」这份改动不要了`);
          await notifyChanged();
          leavePreview();
        } catch (err) {
          discardBtn.disabled = false;
          toastOS(err.message, true);
        }
      },
    }, DELIVERABLE_ACTIONS.discard) : null;

    const rightActs = el('div', { class: 'os-preview-toolbar-acts' },
      canRevise ? el('button', {
        type: 'button',
        class: 'os-ghost-pill os-preview-nowrap',
        onclick: () => {
          reviseBarEl.hidden = !reviseBarEl.hidden;
          if (!reviseBarEl.hidden) reviseInput.focus();
        },
      }, `${DELIVERABLE_ACTIONS.revise}…`) : null,
      discardBtn,
      canMerge ? act(DELIVERABLE_ACTIONS.merge, async () => {
        await post(`/api/dev/deliverables/${id}/merge`, {});
        wm.celebrateOnWindow('preview', skin.line('celebrate.todo'));
        toastOS(`「${title}」已上线 ✓`);
        await notifyChanged();
        setTimeout(leavePreview, 420);
      }, { primary: true }) : null);

    toolbarEl.replaceChildren(
      el('div', { class: 'os-preview-toolbar-left' }, modeSeg, vpSeg),
      rightActs,
    );
  };

  let liveIframeEl = null;
  let liveIframeSrc = '';

  const applyViewportScale = (frameWrap, iframe) => {
    cleanupObserver();
    if (!frameWrap || !iframe) return;
    frameWrap.dataset.viewport = viewport;
    if (viewport === 'desktop') {
      const syncScale = () => {
        const availW = frameWrap.clientWidth || 672;
        const availH = frameWrap.clientHeight || 520;
        const scale = Math.min(1, availW / 1280);
        iframe.style.width = '1280px';
        iframe.style.height = `${Math.max(720, Math.round(availH / scale))}px`;
        iframe.style.transform = `scale(${scale.toFixed(4)})`;
        iframe.style.transformOrigin = 'top left';
      };
      syncScale();
      if (typeof ResizeObserver === 'function') {
        resizeObs = new ResizeObserver(syncScale);
        resizeObs.observe(frameWrap);
      }
    } else if (viewport === 'mobile') {
      iframe.style.width = '390px';
      iframe.style.height = '100%';
      iframe.style.transform = 'none';
      iframe.style.transformOrigin = '';
    } else {
      iframe.style.width = '100%';
      iframe.style.height = '100%';
      iframe.style.transform = 'none';
      iframe.style.transformOrigin = '';
    }
  };

  const renderContent = ({ preserveIframe = false, forceReloadIframe = false } = {}) => {
    cleanupObserver();
    if (!current) {
      put(stageEl, el('div', { class: 'os-preview-empty-box' },
        el('p', { class: 'os-muted-count' }, '选一份交回来的改动，就能在这里点开试。')));
      return;
    }

    const d = current;
    if (mode === 'shots') {
      put(stageEl, buildShotsSection(d));
      return;
    }
    if (mode === 'basis') {
      put(stageEl, buildBasisSection(d));
      return;
    }

    // mode === 'live'
    if (slotStatus.checking) {
      put(stageEl, el('div', { class: 'os-preview-loading-box' },
        el('span', { class: 'os-curtain-dot is-live', 'aria-hidden': 'true' }),
        el('span', {}, '正在打开这份改动的预览…')));
      return;
    }

    const baseUrl = d.preview_url || '';
    const targetSrc = baseUrl ? `${baseUrl.endsWith('/') ? baseUrl : `${baseUrl}/`}${routeHash}` : '';

    if (!targetSrc || !slotStatus.reachable) {
      put(stageEl,
        el('div', { class: 'os-preview-offline-banner' },
          el('div', { class: 'os-preview-offline-text' },
            el('strong', {}, '候选预览实例当前未运行'),
            el('span', {}, '闲置超 20 分钟自动回收或本次为纯后端改动；以下为你展示改前/改后实机截图与验证依据。')),
          el('button', {
            type: 'button',
            class: 'os-ghost-pill os-preview-nowrap',
            onclick: () => probeAndRender({ forceReloadIframe: true }),
          }, '重新探测')),
        el('div', { class: 'os-preview-fallback-scroll' },
          extractDeliverableShots(d).length ? buildShotsSection(d) : null,
          buildBasisSection(d)));
      return;
    }

    if (!preserveIframe || !liveIframeEl || liveIframeSrc !== targetSrc || forceReloadIframe) {
      liveIframeSrc = targetSrc;
      liveIframeEl = el('iframe', {
        class: 'os-preview-iframe',
        src: forceReloadIframe ? `${targetSrc}${targetSrc.includes('?') ? '&' : '?'}_t=${Date.now()}` : targetSrc,
        title: cleanPreview(d.title || HANDOFF_VIEW_NAME),
      });
    }

    const frameWrap = el('div', { class: 'os-preview-frame-wrap', 'data-viewport': viewport }, liveIframeEl);
    const routeChips = [
      { hash: '#/os', label: '桌面 #/os' },
      { hash: '#/today', label: '列表 #/today' },
    ];
    const addressBar = el('div', { class: 'os-preview-address-bar' },
      el('div', { class: 'os-preview-address-left' },
        el('span', { class: 'os-preview-live-dot', 'aria-hidden': 'true' }),
        el('span', { class: 'os-preview-address-tag' }, '这份改动的预览 · 用的是单独的一份数据，不影响线上')),
      el('div', { class: 'os-preview-address-routes' },
        ...routeChips.map((rc) => el('button', {
          type: 'button',
          class: 'os-preview-route-chip' + (routeHash === rc.hash ? ' is-active' : ''),
          onclick: () => {
            if (routeHash === rc.hash) return;
            routeHash = rc.hash;
            renderContent({ forceReloadIframe: true });
          },
        }, rc.label)),
        el('a', {
          class: 'os-preview-ext-link',
          href: targetSrc,
          target: '_blank',
          rel: 'noopener noreferrer',
          title: '在独立浏览器标签页打开候选预览',
        }, '新标签 ', el('span', { html: SVG.ext }))));

    put(stageEl, el('div', { class: 'os-preview-browser-shell' }, addressBar, frameWrap));
    requestAnimationFrame(() => applyViewportScale(frameWrap, liveIframeEl));
  };

  async function probeAndRender({ forceReloadIframe = false } = {}) {
    if (!current?.id) return;
    slotStatus = { checking: false, active: Boolean(current?.preview_url), reachable: Boolean(current?.preview_url), branch: String(current?.branch || '') };
    renderToolbar();
    renderContent({ forceReloadIframe });
  }

  async function openPreview(deliverableOrId, opts = {}) {
    returnWinId = opts.fromWinId || 'today';
    mode = opts.initialMode || 'live';
    viewport = 'fit';
    routeHash = opts.routeHash || '#/os';
    zoomedShotUrl = '';
    reviseBarEl.hidden = true;

    let d = typeof deliverableOrId === 'object' && deliverableOrId !== null
      ? deliverableOrId
      : { id: deliverableOrId };

    nav.enterPreviewStage?.();
    if (!d.summary && d.id != null) {
      try {
        const listRes = await api('/api/dev/deliverables?backstage=1');
        const list = Array.isArray(listRes?.items) ? listRes.items : [];
        const hit = list.find((x) => String(x.id) === String(d.id));
        if (hit) d = hit;
      } catch { /* ignore */ }
    }

    current = d;
    setWindowTitle(cleanPreview(d.title || HANDOFF_VIEW_NAME));
    syncCompanionFocus(d);
    await probeAndRender({ forceReloadIframe: true });
  }

  if (typeof window !== 'undefined') {
    window.__nijikaOpenPreview = (deliverableOrId, opts) => openPreview(deliverableOrId, opts);
  }

  return {
    winNode,
    openPreview,
    ensure: () => {
      if (current) syncCompanionFocus(current);
    },
  };
}
