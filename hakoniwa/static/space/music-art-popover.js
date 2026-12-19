import { formEditor, formLabel, selection, extraFeedback } from './music-art-forms.js';
// 听歌曲绘 · 唱机舱左对齐轻量抽屉（music-art-popover.js）
// 2026-11-27 重做（基于用户实测与 Astra 审查减法）：
// 1. 位置贴合左下角唱机舱正上方左对齐掀起（不挡舞台中右主画面）；
// 2. 砍掉 22 张邮票小样片图与多选绕脑开关，改用清爽文字胶囊，点画风只决定「下一张怎么画」、零高度跳变、零整棵 DOM 重建；
// 3. 服务端真源「生图队列条」：正在画时主按钮永远可点继续追加排队、可单条取消、关窗/切页再开绝不丢进度。

import { createLineupShelf } from './music-art-lineups.js';
import { createArtQueueStrip } from './music-art-queue-strip.js';
import { el, toast } from '../lib.js';
import { spIcon } from './space-icons.js';
export { openArtIdeaMenu } from './music-art-idea-popover.js';
import { STORY_DIALOGUE_MODES, STORY_MODES } from './music-art-story.js';
import {
  SUBJECT_MODES, CAST_COUNTS, STYLE_FAMILIES, DEFAULT_FAVORITE_STYLES, BATCH_MAX_TOTAL, REPAIR_QUICK_CHIPS,
  POSITIVE_TASTE_TAGS, NEGATIVE_TASTE_TAGS, DEFECT_QUICK_TAGS,
} from './music-song-art.js';
import { closeSongMenu, mountManagedMenu } from './music-parts.js';
import {
  CAST_RECENT_KEY, MAX_TRIAL_SIZE, MIN_TRIAL_SIZE, castForLineup, changedMemberSelection,
  drawCastTrial, isMemberPicked, readCastCache, resolveLineup, roleKey as trialRoleKey,
  roleRef, trialWorkGroups,
} from './music-art-casts.js';
import {
  computeFixedPopoverPosition,
  createImeTracker,
  getFixedContainingBlockOffset,
  isImeProtected,
  readVisualViewport,
} from './overlay-primitives.js';

const SUBJECT_LABELS = new Map(SUBJECT_MODES);
const REF_CAPABLE_SUBJECTS = new Set(['song', 'character', 'nijika_cast']);
function attachImgFallback(imgEl, fullUrl) {
  if (!fullUrl) return;
  imgEl.addEventListener('error', () => {
    if (!imgEl.dataset.fb) {
      imgEl.dataset.fb = '1';
      imgEl.src = fullUrl;
    }
  });
}

function placeArtPopover(popEl, anchor, castOpen) {
  if (!popEl?.isConnected) return;
  const vv = readVisualViewport();
  const vw = vv.width;
  const edgePad = vw <= 560 ? 8 : 12;
  const ar = anchor.getBoundingClientRect();
  const pod = anchor.closest?.('.sp-vinyl-pod');
  const bar = anchor.closest?.('.spm-bar');
  const hostRect = (pod || bar || anchor).getBoundingClientRect();
  const navBottom = anchor.closest?.('.hk-space-root')?.querySelector('.sp-topbar')?.getBoundingClientRect().bottom ?? 0;
  const minTop = Math.max(edgePad, navBottom > 0 ? Math.ceil(navBottom) + 8 : 52);

  const centered = popEl.dataset.mode === 'see' && vw > 560;   // 看图条居中；画图面板开在「画」那一侧
  if (pod && vw > 560) popEl.style.width = `${Math.min(centered ? 830 : 506, vw - edgePad * 2)}px`;
  else popEl.style.removeProperty('width');
  const w = popEl.offsetWidth || Math.min(468, vw - edgePad * 2);

  // 铺着曲绘时控件是贴底的一整条：面板开在点它的那颗按钮这一侧
  const nearRight = Boolean(pod) && pod.getBoundingClientRect().width > vw * 0.8 && ar.left > vw / 2;
  popEl.dataset.side = centered ? 'center' : (nearRight ? 'right' : 'left');
  const align = (vw <= 560 || centered) ? 'center' : (nearRight ? 'end' : (pod ? 'start' : 'end'));
  const pos = computeFixedPopoverPosition({
    anchorRect: ar,
    hostRect,
    popWidth: w,
    popHeight: 640,
    preferredSide: 'top',
    align,
    centerX: vw <= 560 || centered,
    offset: 8,
    edgePad,
    minTop,
    maxHeight: castOpen && vw <= 560 ? Math.max(414, vv.height * 0.49)
      : castOpen ? Math.min(670, vv.height) : 640,
    fillHeight: castOpen,
    viewport: vv,
    containingBlockOffset: getFixedContainingBlockOffset(popEl),
  });

  if (pos.width > 0) popEl.style.width = `${pos.width}px`;
  // 清爽舞台上面板无底色，撑满高度、内容贴底；曲库播放条上有实底，按内容收高并贴住按钮，免得上方空出一大块黑底
  const fitContent = Boolean(bar) && !pod && !castOpen;
  popEl.style.height = fitContent ? 'auto' : `${pos.maxHeight}px`;
  popEl.style.maxHeight = `${pos.maxHeight}px`;
  popEl.style.left = `${pos.left}px`;
  const h = fitContent ? Math.min(popEl.offsetHeight, pos.maxHeight) : pos.maxHeight;
  popEl.style.top = `${fitContent && pos.side === 'top' ? pos.top + pos.maxHeight - h : pos.top}px`;
  popEl.style.transformOrigin = `${pod && vw > 560 ? 'left' : 'right'} ${pos.side === 'top' ? 'bottom' : 'top'}`;
}

const RATINGS = [[1, '很差'], [2, '不好'], [3, '普通'], [4, '好'], [5, '很好']];

// 两种形态各管一件事（2026-11-28 用户「拆开」）：see 只管看已画的图，draw 只管画新的
export function openSongArtMenu(anchor, render, { mode = 'draw', inheritedStyle = null } = {}) {
  closeSongMenu();
  const seeing = mode === 'see';
  const popEl = el('div', {
    class: 'spm-menu spm-art-menu spm-art-popover',
    role: 'dialog',
    'aria-label': seeing ? '本曲曲绘' : inheritedStyle ? '沿用画风' : '画曲绘',
    'data-mode': mode,
  });

  let closed = false;
  let livePaintFrame = null;
  let livePaintDirty = false;
  let rulesOpen = false;
  let stylesExpanded = false;
  let lookTab = '预设';
  let appliedInitialTab = false;
  let section = '';        // 画图：当前展开的选项
  let castTrial = [], trialSize = MIN_TRIAL_SIZE;
  let trialCatalog, trialGroups = [];
  let castRecent = seeing ? [] : readCastCache(CAST_RECENT_KEY).filter(roleRef).slice(0, 4);
  let castRecentOpen = false;
  let moreOpen = false;    // 看图：「更多」那一行
  let repairOpen = false;  // 看图：「局部无痕修补」浮字行
  let angleBusy = false;
  let tasteOpen = false;   // 看图：「正负向快标」浮层行
  let repairBusy = false;
  let dnaData = null;
  let dnaRatedCount = 0;
  let dnaLoading = false;
  let dnaSaving = false;
  let dnaAnalyzing = false;
  let dnaLoadedOnce = false;
  let dnaDirty = false;
  let dnaSummaryDraft = '';
  let dnaNoteDraft = '';
  let presetsData = null;
  let variationBaseLook = null;
  let lookDraftRevision = 0;
  let presetsLoading = false;
  let presetsLoadedOnce = false;
  let presetsSaving = false;
  let presetNameDraft = '';
  let presetNaming = false;
  let lookNoteDraft = null;   // 正在改、还没交给服务器的一句补充；null 表示跟着服务器
  const repairDrafts = new Map();
  let repairInputImage = 0;
  let drawCount = 1;
  let drawMode = 'diff';
  let drawKind = 'single';
  let onceForm = '', pendingForm = '', savingForm = false;
  const savedForm = () => selection(latestCtx.currentForm, latestCtx.currentRotation);
  const activeForm = () => onceForm || savedForm();
  const isSavedForm = () => JSON.stringify(pendingForm) === JSON.stringify(savedForm());
  let storyMode = 'auto';
  let storyDialogue = 'none';
  let storyCount = 6;
  let variationSubject = '';
  let submittingCount = 0;
  let draftNote = '';
  let draftNoteRevision = 0;
  let draftEscArmed = false;
  const ime = createImeTracker(popEl);

  let deckData = null;
  let deckLoading = false;
  let deckSaving = false;
  let deckSearching = false;
  let deckName = '';
  // 一个角色可以挑几套形象（几张立绘），出图时轮流用；键为 id:编号 或 url:地址。
  let deckPicked = new Map();
  let deckDataUrl = '';
  let deckCustomUrl = '';
  let deckLoadedOnce = false;

  let imagesInitStarted = false;
  let remoteImages = null;
  let remoteCoverId = 0;
  let remoteArchivedCount = 0;
  let unsubLive = null;
  let lastThumbsSig = '';
  let lastCompactKeysSig = '';
  let lastExpandedSig = '';

  // ---------- 持久 DOM 骨架（一次挂载，局部改状态，绝不反复拆树丢焦点） ----------
  const titleEl = el('strong', { class: 'spm-pop-title' }, '曲绘');
  const headActsEl = el('div', { class: 'spm-pop-head-acts' });
  const headHost = el('div', { class: 'spm-pop-head' },
    el('div', { class: 'spm-pop-title-wrap' }, titleEl),
    headActsEl);

  const rulesHost = el('div', { class: 'spm-pop-body', hidden: true });
  const carryNoteEl = el('div', { class: 'spm-pop-carry-bar', hidden: true });
  const thumbsWrapEl = el('div', { class: 'spm-pop-thumbs-wrap', hidden: true });
  const artQueue = createArtQueueStrip(
    () => { if (!closed) paint(); },
    () => (goBtn.disabled ? footControlsHost : goBtn),
  );
  const styleSecEl = el('div', { class: 'spm-pop-sec' });
  const compactStyleRow = el('div', { class: 'spm-art-chips spm-style-quick-row', role: 'group', 'aria-label': '快捷画风' });
  const expandedStyleTray = el('div', { class: 'spm-style-tray', role: 'group', 'aria-label': '精选画风', hidden: true });
  const firstDrawRules = el('button', { type: 'button', class: 'spm-pop-link', hidden: true,
    onclick: () => { rulesOpen = true; paint(); } }, '默认规则');
  styleSecEl.append(expandedStyleTray, compactStyleRow, firstDrawRules);   // 展开的画风往上长，点的那一行不挪

  const storyShelfEl = el('div', { class: 'spm-story-shelf', hidden: true });
  const storyOptsEl = el('div', { class: 'spm-story-opts', hidden: true });
  const storyModeBtns = new Map(STORY_MODES.map(([id, label]) => [id, el('button', {
    type: 'button',
    onclick: () => {
      storyMode = id;
      if (id === 'comic4') { storyCount = 4; storyDialogue = 'minimal'; }
      else if (id === 'film' || id === 'montage') { storyCount = 6; storyDialogue = 'none'; }
      paint();
    },
  }, label)]));
  const storyDialBtns = new Map(STORY_DIALOGUE_MODES.map(([id, label]) => [id, el('button', {
    type: 'button',
    onclick: () => { storyDialogue = id; paint(); },
  }, label)]));
  const storyCntBtns = new Map([4, 6].map((cnt) => [cnt, el('button', {
    type: 'button',
    onclick: () => { storyCount = cnt; paint(); },
  }, `${cnt} 幕`)]));
  storyOptsEl.append(
    el('div', { class: 'spm-art-row' }, el('span', { class: 'spm-menu-label' }, '形态'), el('div', { class: 'spm-art-chips' }, ...storyModeBtns.values())),
    el('div', { class: 'spm-art-row' }, el('span', { class: 'spm-menu-label' }, '呈现'), el('div', { class: 'spm-art-chips' }, ...storyDialBtns.values(), ...storyCntBtns.values())),
  );

  const bodyHost = el('div', { class: 'spm-pop-body' },
    carryNoteEl, thumbsWrapEl, storyShelfEl, storyOptsEl, styleSecEl);

  const noteInput = el('input', {
    type: 'text',
    class: 'spm-menu-input spm-art-note',
    value: '',
    placeholder: '画面想法（可空）',
    'aria-label': '画面想法',
    maxlength: '180',
  });
  const countGroupEl = el('div', { class: 'spm-pop-counts', role: 'group', 'aria-label': '张数' });
  const goBtnIcon = spIcon('pencil');
  const goBtnText = el('span', {}, '画 1 张');
  const goBtn = el('button', { type: 'button', class: 'spm-art-go-btn' }, goBtnIcon, goBtnText);
  // 画图底栏：输入框、一行收起来的选项、队列一句话和主按钮
  const presetPanelEl = el('div', { class: 'spm-preset-panel', role: 'group', 'aria-label': '自由画面参数与预设', hidden: true });
  const presetNameInput = el('input', {
    type: 'text',
    class: 'spm-menu-input spm-preset-name-input',
    maxlength: '24',
    placeholder: '存为新预设名（如：私服赤足坐姿）',
    'aria-label': '自定义预设名称',
  });
  presetNameInput.addEventListener('compositionend', () => { presetNameDraft = presetNameInput.value; });
  presetNameInput.addEventListener('input', () => { presetNameDraft = presetNameInput.value; });
  presetNameInput.addEventListener('keydown', (e) => {
    e.stopPropagation();
    if (isImeProtected(e, ime)) {
      if (e.key === 'Escape' || e.key === 'Enter') e.preventDefault();
      return;
    }
    if (e.key === 'Escape') {
      e.preventDefault();
      presetNameInput.blur();
    }
  });

  const lookNoteInput = el('input', {
    type: 'text',
    class: 'spm-menu-input spm-look-note-input',
    maxlength: '80',
    placeholder: '发型、表情、动作…（跟着造型保存）',
    'aria-label': '造型补充',
  });
  const commitLookNote = () => {
    if (lookNoteDraft === null) return;
    const next = lookNoteDraft.trim();
    lookNoteDraft = null;
    if (next === String(presetsData?.effective_note || '')) return;
    void mutatePresets({ action: 'update_draft', params: presetsData?.effective_params || {}, note: next });
  };
  lookNoteInput.addEventListener('input', () => {
    lookNoteDraft = lookNoteInput.value;
    if (inheritedStyle) lookDraftRevision++;
  });
  lookNoteInput.addEventListener('blur', commitLookNote);
  lookNoteInput.addEventListener('keydown', (e) => {
    e.stopPropagation();
    if (isImeProtected(e, ime)) {
      if (e.key === 'Escape' || e.key === 'Enter') e.preventDefault();
      return;
    }
    if (e.key === 'Enter') { e.preventDefault(); lookNoteInput.blur(); }
    if (e.key === 'Escape') { e.preventDefault(); lookNoteDraft = null; lookNoteInput.value = presetsData?.effective_note || ''; lookNoteInput.blur(); }
  });

  const choicesEl = el('div', { class: 'spm-pop-choices', role: 'group', 'aria-label': '画图选项' });
  const editor = formEditor(next => { pendingForm = next; syncCastAndFoot(); });
  const formList = editor.root;
  const choiceLabels = { form: '模式', cast: '角色', style: '画风', lens: '造型' };
  const choiceBtns = new Map(Object.entries(choiceLabels).map(([k, label]) => [k, el('button', {
    type: 'button', 'data-choice': k, 'aria-expanded': 'false',
    onclick: () => {
      if (k === 'form') { pendingForm = activeForm(); editor.reset(); }
      section = k;
      popEl.dataset.section = k;
      if (section === 'cast') {
        castSearch.value = '';
        openTeam = '';
        castScroll.scrollTop = 0;
        if (REF_CAPABLE_SUBJECTS.has(latestCtx.currentSubject)) ensureDeckLoaded();
        paint();
        castBack.focus();
        return;
      }
      if (section === 'lens') ensurePresetsLoaded();
      stylesExpanded = section === 'style';
      paint();
      bodyHost.scrollTop = 0;
      sectionBack.focus({ preventScroll: true });
    },
  }, el('span', {}, label), el('strong', {}), spIcon('chevronRight'))]));
  function leaveSection() {
    const key = section;
    section = '';
    paint();
    choiceBtns.get(key)?.focus({ preventScroll: true });
  }
  const sectionBack = el('button', { type: 'button', class: 'spm-pop-link', 'aria-label': '返回画图', onclick: leaveSection }, spIcon('chevronLeft'));
  const sectionValue = el('span', { class: 'spm-cast-summary' });
  const sectionTitle = el('strong', {});
  const selectLook = id => {
    lookNoteDraft = null;
    void mutatePresets({ action: 'select', preset_id: id });
  };
  const restoreLook = el('button', { type: 'button', class: 'spm-pop-link',
    onclick: () => selectLook('preset_auto') }, '恢复默认');
  const saveForm = el('button', { type: 'button', class: 'spm-pop-link', hidden: true,
    onclick: async () => {
      const next = pendingForm;
      savingForm = true;
      syncCastAndFoot();
      const ok = await latestCtx.onSaveForm(next);
      savingForm = false;
      if (ok) {
        onceForm = '';
        toast(latestCtx.autoDrawing ? '已设为常用 · 收藏自动画也跟随' : '已设为常用');
      }
      if (!closed) paint();
    },
  });
  const sectionTop = el('div', { class: 'spm-cast-head', hidden: true }, sectionBack, sectionTitle, restoreLook, saveForm);
  // 仅预览本曲已有缩略图。不切换舞台，不请求原图，也不提交新画。
  const sample = el('img', { class: 'spm-style-sample', alt: '', hidden: true, decoding: 'async' });
  let sampleKey = '';
  const previewStyle = (key) => {
    sampleKey = key || '';
    const image = styleImages.get(sampleKey);
    if (image && sample.getAttribute('src') === image.thumb_url) return;
    sample.hidden = true;
    if (!image) { sample.removeAttribute('src'); return; }
    sample.alt = image.style_label || image.label || '';
    sample.src = image.thumb_url;
  };
  sample.onload = () => { sample.hidden = !sample.hasAttribute('src'); };
  sample.onerror = () => { sample.hidden = true; };
  const styleImages = new Map();
  const confirmSection = el('button', { type: 'button', class: 'spm-art-go-btn', onclick: () => {
    if (section === 'form') onceForm = isSavedForm() ? '' : pendingForm;
    leaveSection();
  } }, '确定');
  const sectionFoot = el('div', { class: 'spm-pop-foot spm-section-foot', hidden: true }, sample, sectionValue, confirmSection);
  choicesEl.append(...choiceBtns.values());
  const inheritedHint = inheritedStyle ? el('div', { class: 'spm-pop-carry-bar' },
    `沿用画风：${inheritedStyle.label}。将新画 1 张，不复制原图角色。`) : null;
  const varianceChoices = inheritedStyle ? new Map([
    ['', '当前选角'], ['character', '原作角色'], ['scenery', '只画风景'],
  ].map(([key, label]) => [key, el('button', { type: 'button', 'aria-pressed': String(!key),
    onclick: () => {
      if (submittingCount) return;
      variationSubject = key;
      for (const [id, btn] of varianceChoices) btn.setAttribute('aria-pressed', String(id === key));
    },
  }, label)])) : null;
  const varianceRow = varianceChoices ? el('div', {
    class: 'spm-art-chips', role: 'group', 'aria-label': '这次画什么',
  }, ...varianceChoices.values()) : null;
  const cancelVariation = inheritedStyle ? el('button', { type: 'button', class: 'spm-pop-link',
    onclick: closeSongMenu }, '取消草稿') : null;
  const drawKindSeg = !seeing && !inheritedStyle ? el('div', {
    class: 'spm-pop-kind-seg', role: 'group', 'aria-label': '创作形式', hidden: true,
  },
  el('button', { type: 'button', 'aria-pressed': 'true', onclick: () => { drawKind = 'single'; paint(); } }, '单张'),
  el('button', { type: 'button', 'aria-pressed': 'false', onclick: () => { drawKind = 'story'; paint(); } }, '连续故事')) : null;
  const footControlsHost = el('div', { class: 'spm-pop-foot', role: 'group', 'aria-label': '创作操作', tabindex: -1 },
    countGroupEl, cancelVariation, goBtn);
  const drawHead = el('div', { class: 'spm-draw-head' },
    el('strong', {}, '画曲绘'), drawKindSeg,
    el('button', { type: 'button', class: 'spm-pop-link', 'aria-label': '收起画图', onclick: closeSongMenu }, spIcon('close')));
  const footDock = el('div', { class: 'spm-pop-foot-dock' },
    drawHead, inheritedHint, varianceRow,
    el('div', { class: 'spm-pop-compose' }, noteInput), choicesEl,
    artQueue.root, footControlsHost);
  const seeActsEl = el('div', { class: 'spm-see-acts' });
  const repairInput = el('input', {
    type: 'text',
    class: 'spm-menu-input spm-see-repair-input',
    value: '',
    placeholder: '哪里画歪了？例：删掉长椅上多余的手',
    'aria-label': '局部修补说明',
    maxlength: '260',
  });
  const rememberRepairDraft = () => {
    if (repairInputImage) repairDrafts.set(repairInputImage, { value: repairInput.value });
  };
  repairInput.addEventListener('compositionstart', rememberRepairDraft);
  repairInput.addEventListener('compositionend', rememberRepairDraft);
  repairInput.addEventListener('input', rememberRepairDraft);
  const syncRepairControls = () => {
    const bar = seeActsEl.querySelector('.spm-see-repair');
    for (const button of bar?.querySelectorAll('button') || []) button.disabled = repairBusy;
    const submit = bar?.querySelector('.spm-see-repair-bar button');
    if (submit) submit.textContent = repairBusy ? '提交中…' : '修补';
  };

  const leaveCast = () => {
    castTrial = [];
    leaveSection();
  };
  const castBack = el('button', { type: 'button', class: 'spm-pop-link', 'aria-label': '返回画图', onclick: leaveCast },
    spIcon('chevronLeft'));
  const castClear = el('button', {
    type: 'button', class: 'spm-pop-link', onclick: () => pickCast({}, 'song'),
  }, '清空');
  const modeBtns = new Map(SUBJECT_MODES.filter(([key]) => key !== 'nijika_cast').map(([key, label]) => [key, el('button', {
    type: 'button', 'aria-pressed': 'false',
    onclick: () => {
      if (key === 'mix') {
        const hasCast = Object.keys(latestCtx.cast || {}).length > 0;
        const nextSubj = (latestCtx.currentSubject === 'mix' && hasCast) ? 'cast' : 'mix';
        saveCast({ subject: nextSubj, cast: { ...latestCtx.cast } });
        return;
      }
      pickCast({}, key);
    },
  }, label)]));
  const castModes = el('div', { class: 'spm-art-chips spm-cast-modes', role: 'group', 'aria-label': '主角模式' }, ...modeBtns.values());
  const castDeck = el('div', { class: 'spm-cast-deck', role: 'group', 'aria-label': '角色参考立绘' });
  const deckDetails = el('details', { class: 'spm-cast-ref', hidden: true },
    el('summary', { class: 'spm-cast-category' }, '角色参考立绘'), castDeck);
  const castSearch = el('input', {
    type: 'search', class: 'spm-menu-input spm-cast-search', placeholder: '搜团或角色',
    'aria-label': '搜团或角色', 'aria-description': '唯一匹配时回车选中；若该团已全选则移除此角色',
  });
  const castRoll = el('button', { type: 'button', class: 'spm-pop-link', onclick: () => rollCastTrial() }, '试搭一组');
  const castTools = el('div', { class: 'spm-cast-searchbar' }, castSearch, castRoll);
  const trialHint = el('p', { class: 'spm-cast-trial-hint', 'aria-live': 'polite' });
  const trialBtns = Array.from({ length: MAX_TRIAL_SIZE }, (_, i) => el('button', {
    type: 'button', hidden: true, 'aria-pressed': 'false', onclick: () => {
      if (!castTrial[i]) return;
      castTrial[i].locked = !castTrial[i].locked;
      paintCastTrial();
    },
  }));
  const useTrial = el('button', { type: 'button', class: 'spm-art-go-btn spm-cast-trial-use', onclick: () => {
    if (castTrial.length < MIN_TRIAL_SIZE) return;
    const roles = resolveLineup(castTrial, castTrialGroups());
    if (!roles) {
      castTrial = [];
      paintCastTrial();
      toast('角色名单更新了，再试搭一组');
      castRoll.focus({ preventScroll: true });
      return;
    }
    const cast = castForLineup(roles);
    rememberCastRoles(castTrial);
    castTrial = [];
    saveCast({ subject: Object.keys(cast).length > 1 ? 'mix' : 'cast', cast, castCount: 'all' });
    leaveCast();
  } }, '用这组');
  const bookmarkTrial = el('button', {
    type: 'button', class: 'spm-pop-link', 'aria-pressed': 'false', onclick: () => lineupShelf.save(castTrial),
  }, '收藏这组');
  const removeLocalTrial = el('button', {
    type: 'button', class: 'spm-pop-link', hidden: true, onclick: () => {
      if (lineupShelf.forget(castTrial)) paintCastTrial();
    },
  }, '移出本机收藏');
  const trialSizes = new Map([2, 3, 4].map(n => [n, el('button', {
    type: 'button', 'aria-pressed': 'false', onclick: () => { if (trialSize !== n) rollCastTrial(n); },
  }, `${n} 人`)]));
  const trialSizesRow = el('div', { class: 'spm-art-chips', role: 'group', 'aria-label': '试搭人数' }, ...trialSizes.values());
  const castTrialEl = el('div', { class: 'spm-cast-trial', role: 'group', 'aria-label': '试搭阵容', hidden: true },
    trialHint, trialSizesRow,
    el('div', { class: 'spm-art-chips' }, ...trialBtns, bookmarkTrial, removeLocalTrial,
      el('button', { type: 'button', class: 'spm-pop-link', onclick: () => {
        castTrial = [];
        paint();
        castRoll.focus({ preventScroll: true });
      } }, '取消试搭')));
  const castWall = el('div', { class: 'spm-cast-wall' });
  const favoritesChips = el('div', { class: 'spm-art-chips' });
  const favoritesRow = castRow('我的推', favoritesChips);
  const castRecentToggle = el('button', {
    type: 'button', class: 'spm-pop-link', hidden: true, 'aria-expanded': 'false', 'aria-controls': 'spm-cast-recent',
    onclick: () => { castRecentOpen = !castRecentOpen; paintCastRecent(castTrialGroups()); },
  }, '最近');
  favoritesChips.append(castRecentToggle);
  const castRecentChips = el('div', { class: 'spm-art-chips' });
  const castRecentRow = castRow('最近选过', castRecentChips);
  castRecentRow.id = 'spm-cast-recent';
  castRecentRow.hidden = true;
  const castCountBtns = new Map(CAST_COUNTS.map(([key, label]) => [key, el('button', {
    type: 'button', 'aria-pressed': 'false', onclick: () => saveCast({ castCount: key }),
  }, label)]));
  const castFindPartner = el('button', { type: 'button', class: 'spm-pop-link', hidden: true, onclick: () => {
    const groups = castTrialGroups();
    const lead = selectedTrialLead(groups);
    if (!lead || groups.length < MIN_TRIAL_SIZE) return;
    castTrial = [{ ...lead, locked: true }];
    rollCastTrial(Math.min(trialSize, groups.length));
    trialBtns[0].focus({ preventScroll: true });
  } }, '找跨作搭档');
  const lineupShelf = createLineupShelf({
    enabled: !seeing, getGroups: castTrialGroups,
    refresh: () => { if (!closed && section === 'cast') paintCastTrial(); },
    onPick: (pair) => {
      castTrial = pair.map(role => ({ ...role, locked: false }));
      trialSize = pair.length;
      paintCastTrial();
      trialBtns[0].focus({ preventScroll: true });
    },
  });
  const saveSelectedLineup = el('button', {
    type: 'button', class: 'spm-pop-link', hidden: true, onclick: () => {
      const roles = selectedRoster();
      if (roles) lineupShelf.save(roles, { onlyAdd: true });
    },
  }, '收藏已选阵容');
  const castScroll = el('div', { class: 'spm-cast-scroll' },
    castFindPartner, saveSelectedLineup, castTrialEl, lineupShelf.root, favoritesRow, castRecentRow, deckDetails, castWall);
  const castSummaryEl = el('div', { class: 'spm-cast-summary', 'aria-live': 'polite' });
  const castMixFlip = el('button', {
    type: 'button', class: 'spm-pop-link', hidden: true,
    onclick: () => saveCast({
      subject: latestCtx.currentSubject === 'mix' ? 'cast' : 'mix',
      cast: { ...latestCtx.cast },
    }),
  }, '改混搭同框');
  const castDone = el('button', { type: 'button', class: 'spm-art-go-btn', onclick: leaveCast }, '确定');
  const pickedNames = el('div', { class: 'spm-art-chips spm-picked-names', hidden: true });
  const castPage = el('section', { class: 'spm-cast-page', hidden: true, 'aria-label': '画谁' },
    el('div', { class: 'spm-cast-head' }, castBack, el('strong', {}, '画谁'), castClear),
    castModes, castTools, castScroll,
    castRow('画几个人', el('div', { class: 'spm-art-chips' }, ...castCountBtns.values())),
    pickedNames,
    el('div', { class: 'spm-pop-foot' }, castSummaryEl, castMixFlip, useTrial, castDone));
  popEl.append(headHost, rulesHost, sectionTop, bodyHost, sectionFoot, footDock, castPage);
  deckDetails.addEventListener('toggle', () => {
    if (deckDetails.open) { ensureDeckLoaded(); renderCastDeck(); }
  });
  castSearch.addEventListener('compositionend', () => { renderCastWall(); });
  castSearch.addEventListener('input', () => renderCastWall());
  castSearch.addEventListener('keydown', (e) => {
    e.stopPropagation();
    if (isImeProtected(e, ime)) {
      if (e.key === 'Escape' || e.key === 'Enter') e.preventDefault();
      return;
    }
    if (e.key === 'Enter') {
      e.preventDefault();
      if (e.repeat || !castSearch.value.trim()) return;
      renderCastWall();
      if (searchRoleHits.length !== 1) return;
      const [key, { name }] = searchRoleHits[0];
      const names = latestCtx.cast?.[key];
      if (names === null || !names?.includes(name)) toggleMember(key, name);
      return;
    }
    if (e.key === 'Escape') {
      e.preventDefault();
      if (castSearch.value) { castSearch.value = ''; renderCastWall(); }
      else leaveCast();
    }
  });
  bodyHost.replaceChildren(...(seeing
    ? [carryNoteEl, thumbsWrapEl, storyShelfEl, seeActsEl]
    : inheritedStyle ? [presetPanelEl] : [carryNoteEl, storyShelfEl, storyOptsEl, formList, styleSecEl, presetPanelEl]));
  if (inheritedStyle) choicesEl.replaceChildren(choiceBtns.get('lens'));

  // 连抽张数胶囊（挂载一次，点击仅改 aria-checked，零图片节点拆卸）
  const countBtns = new Map();
  for (const n of [1, 3, 6, BATCH_MAX_TOTAL]) {
    const b = el('button', {
      type: 'button',
      role: 'menuitemradio', 'aria-label': `${n} 张`,
      'aria-checked': String(drawCount === n),
      onclick: () => {
        drawCount = n;
        void latestCtx.onPickCount?.(n);   // 记住这次选的，下次打开还是它
        readCtx();
        syncCountControls();
      },
    }, String(n));
    countBtns.set(n, b);
    countGroupEl.append(b);
  }
  const modeFlipBtn = el('button', {
    type: 'button',
    class: 'spm-pop-mode-flip',
    hidden: true,
    onclick: () => {
      drawMode = drawMode === 'diff' ? 'same' : 'diff';
      syncCountControls();
    },
  }, '不同脑洞');
  footDock.insertBefore(modeFlipBtn, footControlsHost);

  // 画风胶囊缓存池：相同画风列表绝不销毁重建，仅原地切换选中属性（根除点画风跳变与失焦）
  const showSample = e => {
    const btn = e.target.closest?.('button');
    if (btn) previewStyle(btn.dataset.sample);
  };
  styleSecEl.addEventListener('pointerover', showSample);
  styleSecEl.addEventListener('focusin', showSample);
  styleSecEl.addEventListener('click', showSample);
  styleSecEl.addEventListener('pointerleave', e => {
    if (e.pointerType === 'mouse') previewStyle(latestCtx.currentStyle === 'preset' ? latestCtx.currentStyleFixed : '');
  });
  const quickStyleBtns = new Map();
  const trayStyleBtns = new Map();
  let quickExpandBtn = null;

  let latestCtx = {};
  const readCtx = () => {
    latestCtx = render() || {};
    if (!inheritedStyle) drawCount = latestCtx.drawCount || drawCount;
    return latestCtx;
  };

  // 矮屏幕放不下时，滚到底，让刚点的那一行和它上面刚展开的内容留在眼前
  const keepBottomInView = () => { bodyHost.scrollTop = bodyHost.scrollHeight; };

  const syncStyleSelectionAttrs = () => {
    const { currentStyle = 'auto', currentStyleFixed = 'film', stylePool = [], stylesCatalog = [] } = latestCtx;
    const isRot = currentStyle === 'rotate' || currentStyle === 'limited';
    for (const [key, btn] of quickStyleBtns) {
      let on = false;
      if (key === '__mode_auto') on = currentStyle === 'auto';
      else if (key === '__mode_rotate') on = isRot;
      else on = currentStyle === 'preset' && currentStyleFixed === key;
      btn.setAttribute('aria-checked', String(on));
      btn.classList.toggle('is-selected', on);
    }
    const poolCount = isRot
      ? (stylePool.length ? stylesCatalog.filter(([k]) => stylePool.includes(k)).length : stylesCatalog.length)
      : stylesCatalog.length;
    if (quickExpandBtn) {
      quickExpandBtn.textContent = isRot
        ? `${poolCount}/${stylesCatalog.length} ${stylesExpanded ? '收起 ▴' : '款 ▾'}`
        : (stylesExpanded ? '收起 ▴' : `${stylesCatalog.length} 款 ▾`);
      quickExpandBtn.setAttribute('aria-expanded', String(stylesExpanded));
    }
    expandedStyleTray.hidden = !stylesExpanded;
    if (stylesExpanded) {
      for (const [key, btn] of trayStyleBtns) {
        if (isRot) {
          const inPool = !stylePool.length || stylePool.includes(key);
          btn.setAttribute('role', 'menuitemcheckbox');
          btn.setAttribute('aria-checked', String(inPool));
          btn.classList.toggle('is-selected', false);
          btn.classList.toggle('is-in-pool', inPool);
          btn.classList.toggle('is-muted', !inPool);
        } else {
          const on = currentStyle === 'preset' && currentStyleFixed === key;
          btn.setAttribute('role', 'menuitemradio');
          btn.setAttribute('aria-checked', String(on));
          btn.classList.toggle('is-selected', on);
          btn.classList.toggle('is-in-pool', false);
          btn.classList.toggle('is-muted', false);
        }
      }
    }
  };

  const ensureStyleNodes = () => {
    const {
      stylesCatalog = [], legacyStyleLabels = {}, favoriteStyles = DEFAULT_FAVORITE_STYLES,
      currentStyle = 'auto', currentStyleFixed = 'film',
      onPickStyleMode = null, onPickStyleFixed = null, onTogglePoolStyle = null,
    } = latestCtx;
    if (!stylesCatalog.length || !onPickStyleMode || !onPickStyleFixed) {
      styleSecEl.hidden = true;
      return;
    }
    styleSecEl.hidden = section !== 'style';
    const catalogMap = new Map(stylesCatalog);
    const baseFavs = [];
    for (const fk of (favoriteStyles || DEFAULT_FAVORITE_STYLES)) {
      if (catalogMap.has(fk) && !baseFavs.includes(fk)) baseFavs.push(fk);
      if (baseFavs.length >= 3) break;
    }
    for (const [k] of stylesCatalog) {
      if (baseFavs.length >= 3) break;
      if (!baseFavs.includes(k)) baseFavs.push(k);
    }
    const favPicks = (currentStyle === 'preset' && currentStyleFixed && catalogMap.has(currentStyleFixed) && !baseFavs.includes(currentStyleFixed))
      ? [...baseFavs.slice(0, 2), currentStyleFixed]
      : baseFavs;
    const quickSig = favPicks.join(',');
    if (quickSig !== lastCompactKeysSig) {
      lastCompactKeysSig = quickSig;
      quickStyleBtns.clear();
      const autoBtn = el('button', {
        type: 'button', role: 'menuitemradio',
        onclick: async () => { await onPickStyleMode('auto'); readCtx(); syncStyleSelectionAttrs(); syncCastAndFoot(); },
      }, '智能配歌');
      const rotBtn = el('button', {
        type: 'button', role: 'menuitemradio',
        onclick: async () => { await onPickStyleMode('rotate'); readCtx(); syncStyleSelectionAttrs(); syncCastAndFoot(); },
      }, '随心轮换');
      quickStyleBtns.set('__mode_auto', autoBtn);
      quickStyleBtns.set('__mode_rotate', rotBtn);
      const favNodes = favPicks.map((k) => {
        const b = el('button', {
          type: 'button', role: 'menuitemradio',
          onclick: async () => {
            // 点画风只决定下一张怎么画，绝不自动炸开 22 款面板，也不打断当前画面
            await onPickStyleFixed(k);
            readCtx();
            syncStyleSelectionAttrs();
            syncCastAndFoot();
          },
        }, catalogMap.get(k) || k);
        b.dataset.sample = k;
        quickStyleBtns.set(k, b);
        return b;
      });
      quickExpandBtn = el('button', {
        type: 'button', class: 'spm-pop-expand-btn',
        onclick: () => { stylesExpanded = !stylesExpanded; ensureStyleNodes(); syncStyleSelectionAttrs(); keepBottomInView(); },
      }, `${stylesCatalog.length} 款 ▾`);
      compactStyleRow.replaceChildren(autoBtn, rotBtn, ...favNodes, quickExpandBtn);
    }

    if (stylesExpanded) {
      const expSig = `${stylesCatalog.length}:${currentStyle === 'preset' && !catalogMap.has(currentStyleFixed) ? currentStyleFixed : ''}`;
      if (expSig !== lastExpandedSig) {
        lastExpandedSig = expSig;
        trayStyleBtns.clear();
        const used = new Set();
        const groups = STYLE_FAMILIES.map((fam) => {
          const keys = fam.keys.filter((k) => catalogMap.has(k));
          keys.forEach((k) => used.add(k));
          if (!keys.length) return null;
          const pills = keys.map((k) => {
            const b = el('button', {
              type: 'button', role: 'menuitemradio',
              onclick: async () => {
                const isRotNow = latestCtx.currentStyle === 'rotate' || latestCtx.currentStyle === 'limited';
                if (isRotNow && onTogglePoolStyle) await onTogglePoolStyle(k);
                else await onPickStyleFixed(k);
                readCtx();
                ensureStyleNodes();
                syncStyleSelectionAttrs();
                syncCastAndFoot();
              },
            }, catalogMap.get(k));
            b.dataset.sample = k;
            trayStyleBtns.set(k, b);
            return b;
          });
          const shortFam = fam.label
            .replace('胶片与动画', '胶片动画')
            .replace('纸本与绘本', '纸本绘本')
            .replace('版画与东方', '版画东方')
            .replace('油彩与色粉', '油彩色粉')
            .replace('速写与点彩', '速写点彩');
          return el('div', { class: 'spm-art-row spm-style-fam-row' },
            el('span', { class: 'spm-menu-label' }, shortFam),
            el('div', { class: 'spm-art-chips' }, ...pills));
        }).filter(Boolean);

        const extra = stylesCatalog.filter(([k]) => !used.has(k));
        if (currentStyle === 'preset' && currentStyleFixed && !catalogMap.has(currentStyleFixed)) {
          extra.push([currentStyleFixed, legacyStyleLabels[currentStyleFixed] || currentStyleFixed]);
        }
        if (extra.length) {
          const pills = extra.map(([k, n]) => {
            const b = el('button', {
              type: 'button', role: 'menuitemradio',
              onclick: async () => { await onPickStyleFixed(k); readCtx(); ensureStyleNodes(); syncStyleSelectionAttrs(); syncCastAndFoot(); },
            }, n);
            b.dataset.sample = k;
            trayStyleBtns.set(k, b);
            return b;
          });
          groups.push(el('div', { class: 'spm-art-row spm-style-fam-row' },
            el('span', { class: 'spm-menu-label' }, '历史画风'),
            el('div', { class: 'spm-art-chips' }, ...pills)));
        }
        expandedStyleTray.replaceChildren(...groups);
      }
    }
    syncStyleSelectionAttrs();
  };
  const deckNameIn = el('input', {
    type: 'text',
    class: 'spm-menu-input spm-art-note',
    value: '',
    placeholder: '角色或歌手日文/中文名（如：喜多郁代 / 初音ミク）',
    'aria-label': '指定角色或歌手名',
    maxlength: '120',
  });
  deckNameIn.addEventListener('compositionend', () => { deckName = deckNameIn.value; });
  deckNameIn.addEventListener('input', () => { deckName = deckNameIn.value; });
  deckNameIn.addEventListener('keydown', (e) => {
    if (isImeProtected(e, ime)) {
      if (e.key === 'Escape' || e.key === 'Enter') e.preventDefault();
      e.stopPropagation();
      return;
    }
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      deckNameIn.blur();
      return;
    }
    e.stopPropagation();
  });

  const deckUrlIn = el('input', {
    type: 'url',
    class: 'spm-menu-input spm-art-note',
    value: '',
    placeholder: '粘贴参考立绘 https 链接，或直接 Ctrl+V 贴图',
    'aria-label': '参考图链接',
  });
  deckUrlIn.addEventListener('input', () => {
    deckCustomUrl = deckUrlIn.value;
    if (deckCustomUrl.trim()) deckDataUrl = '';
  });
  deckUrlIn.addEventListener('keydown', (e) => {
    if (isImeProtected(e, ime)) {
      if (e.key === 'Escape' || e.key === 'Enter') e.preventDefault();
      e.stopPropagation();
      return;
    }
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      deckUrlIn.blur();
      return;
    }
    e.stopPropagation();
  });

  const fileToDataUrl = (file) => new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ''));
    reader.onerror = () => reject(new Error('读取图片失败'));
    reader.readAsDataURL(file);
  });

  const dnaSummaryInput = el('textarea', {
    class: 'spm-menu-input spm-dna-textarea',
    rows: '3',
    maxlength: '420',
    placeholder: '光色、穿搭、鞋袜与互动偏好…',
    'aria-label': '私人美学 DNA 摘要',
  });
  const dnaNoteInput = el('input', {
    type: 'text',
    class: 'spm-menu-input spm-dna-note',
    maxlength: '240',
    placeholder: '亲笔补充（最高优先，可空）',
    'aria-label': '私人美学亲笔补充',
  });
  const syncDnaDraft = () => {
    dnaSummaryDraft = dnaSummaryInput.value;
    dnaNoteDraft = dnaNoteInput.value;
    dnaDirty = true;
  };
  for (const field of [dnaSummaryInput, dnaNoteInput]) {
    field.addEventListener('compositionend', syncDnaDraft);
    field.addEventListener('input', syncDnaDraft);
    field.addEventListener('keydown', (e) => {
      e.stopPropagation();
      if (isImeProtected(e, ime)) {
        if (e.key === 'Escape' || e.key === 'Enter') e.preventDefault();
        return;
      }
      if (e.key === 'Escape') {
        e.preventDefault();
        field.blur();
      }
    });
  }

  const isEditingField = () => {
    const ae = document.activeElement;
    return ime.isActive() || ae === deckNameIn || ae === deckUrlIn || ae === repairInput || ae === dnaSummaryInput || ae === dnaNoteInput || ae === presetNameInput || ae === lookNoteInput;
  };

  const ensurePresetsLoaded = () => {
    const { onFetchPresets = null } = latestCtx;
    if (presetsLoadedOnce || presetsLoading || !onFetchPresets) return;
    presetsLoadedOnce = true;
    presetsLoading = true;
    void Promise.resolve(onFetchPresets()).then((res) => {
      presetsLoading = false;
      if (closed) return;
      if (res?.ok) {
        presetsData = res;
        if (inheritedStyle) variationBaseLook = res;
      }
      if (!isEditingField()) paint();
    }).catch(() => { presetsLoading = false; });
  };

  const mutatePresets = async (payload, okMsg = '') => {
    if (inheritedStyle) {
      if (!presetsData) return;
      if (payload.action === 'select') {
        const preset = [...(presetsData.builtins || []), ...(presetsData.state?.custom || [])]
          .find(item => item.id === payload.preset_id);
        if (!preset) return;
        presetsData = { ...presetsData, state: { ...presetsData.state, active_id: preset.id },
          effective_params: { ...preset.params }, effective_note: preset.note || '', summary: preset.name };
      } else if (payload.action === 'update_draft') {
        presetsData = { ...presetsData, state: { ...presetsData.state, active_id: 'custom_draft' },
          effective_params: { ...payload.params }, effective_note: payload.note ?? presetsData.effective_note,
          summary: '本次调整' };
      } else return;
      lookDraftRevision++;
      paint();
      return;
    }
    const { onMutatePresets = null } = latestCtx;
    if (!onMutatePresets || presetsSaving) return;
    presetsSaving = true;
    paint();
    try {
      const res = await onMutatePresets(payload);
      if (!closed && res?.ok) {
        presetsData = res;
        if (okMsg) toast(okMsg);
      }
    } finally {
      presetsSaving = false;
      if (!closed) paint();
    }
  };

  // 造型面板：最上面一排造型，下面「穿什么 / 镜头 / 身形 / 补充」；改了就是这套的未存版本，可以存回或另存
  const renderPresetPanel = () => {
    const { onFetchPresets = null, onMutatePresets = null } = latestCtx;
    const available = Boolean(!seeing && (onFetchPresets || onMutatePresets));
    presetPanelEl.hidden = !available || section !== 'lens';
    if (presetPanelEl.hidden) return;
    if (!presetsData) {
      ensurePresetsLoaded();
      presetPanelEl.replaceChildren(el('div', { class: 'spm-dna-meta' }, presetsLoading ? '正在读取造型…' : '暂无可用造型'));
      return;
    }
    const isStoryMode = drawKind === 'story';
    const builtins = Array.isArray(presetsData.builtins) ? presetsData.builtins : [];
    const custom = Array.isArray(presetsData.state?.custom) ? presetsData.state.custom : [];
    const activeId = presetsData.state?.active_id || 'preset_auto';
    const basedOn = custom.find((pr) => pr.id === presetsData.state?.based_on) || null;
    const eff = presetsData.effective_params || {};
    const catalog = Array.isArray(presetsData.catalog) ? presetsData.catalog : [];
    const shots = Array.isArray(presetsData.shots) ? presetsData.shots : [];
    const dirty = activeId === 'custom_draft';
    const busy = presetsSaving || null;
    const setParams = (patch) => void mutatePresets({ action: 'update_draft', params: { ...eff, ...patch } });

    const lookChip = (pr) => {
      const btn = el('button', {
        type: 'button', class: 'spm-look-chip', 'aria-pressed': String(activeId === pr.id), disabled: busy,
        onclick: () => selectLook(pr.id),
      }, pr.id === 'preset_auto' ? '按歌' : pr.name);
      if (pr.builtin || inheritedStyle) return btn;
      return el('span', { class: 'spm-look-custom' }, btn, el('button', {
        type: 'button', class: 'spm-preset-del', 'aria-label': `删除造型 ${pr.name}`, disabled: busy,
        onclick: () => void mutatePresets({ action: 'delete_custom', preset_id: pr.id }, '已删除造型'),
      }, '×'));
    };
    const shelf = el('div', { class: 'spm-look-shelf', role: 'group', 'aria-label': '造型' },
      ...[...builtins, ...custom].map(lookChip),
      dirty ? el('span', { class: 'spm-look-chip is-draft', 'aria-current': 'true' },
        inheritedStyle ? '本次调整' : basedOn ? `${basedOn.name}（改）` : '未保存') : null);

    const saveNamed = async () => {
      const clean = presetNameInput.value.trim();
      if (!clean) { presetNameInput.focus(); return; }
      await mutatePresets({ action: 'save_custom', name: clean, params: eff }, `已存造型：${clean}`);
      presetNameDraft = '';
      presetNameInput.value = '';
      presetNaming = false;
      if (!closed) paint();
    };
    let saveBar = null;
    if (inheritedStyle && variationBaseLook && presetsData !== variationBaseLook) {
      saveBar = el('div', { class: 'spm-look-save' },
        el('button', { type: 'button', class: 'spm-pop-link', onclick: () => {
          lookNoteDraft = null;
          presetsData = variationBaseLook;
          lookDraftRevision++;
          paint();
        } }, '还原本次造型'));
    } else if (!inheritedStyle && presetNaming) {
      if (document.activeElement !== presetNameInput && presetNameInput.value !== presetNameDraft) presetNameInput.value = presetNameDraft;
      presetNameInput.onkeydown = (e) => { if (e.key === 'Enter' && !isImeProtected(e, ime)) { e.preventDefault(); void saveNamed(); } };
      saveBar = el('div', { class: 'spm-look-save' }, presetNameInput,
        el('button', { type: 'button', class: 'spm-pop-link is-strong', disabled: busy, onclick: () => void saveNamed() }, '存'),
        el('button', { type: 'button', class: 'spm-pop-link', onclick: () => { presetNaming = false; paint(); } }, '取消'));
      queueMicrotask(() => { if (!closed && presetNaming && document.activeElement !== presetNameInput) presetNameInput.focus(); });
    } else if (!inheritedStyle && dirty) {
      saveBar = el('div', { class: 'spm-look-save' },
        basedOn ? el('button', {
          type: 'button', class: 'spm-pop-link is-strong', disabled: busy,
          onclick: () => void mutatePresets({ action: 'save_custom', preset_id: basedOn.id, name: basedOn.name, params: eff }, `已存回：${basedOn.name}`),
        }, `存回「${basedOn.name}」`) : null,
        el('button', { type: 'button', class: `spm-pop-link${basedOn ? '' : ' is-strong'}`, onclick: () => { presetNaming = true; paint(); } }, '存成新造型'),
        el('button', {
          type: 'button', class: 'spm-pop-link', disabled: busy,
          onclick: () => selectLook(basedOn?.id || 'preset_auto'),
        }, '还原'));
    }

    const dimByKey = new Map(catalog.map((d) => [d.key, d]));
    const radioRow = (label, items, isOn, onPick) => el('div', { class: 'spm-art-row spm-look-row' },
      el('span', { class: 'spm-menu-label' }, label),
      el('div', { class: 'spm-art-chips', role: 'radiogroup', 'aria-label': label },
        ...items.map((it) => el('button', {
          type: 'button', role: 'radio', 'aria-checked': String(isOn(it)), disabled: busy, onclick: () => onPick(it),
        }, it.label))));
    const dimRow = (key, label, keepAutoLabel = false) => {
      const dim = dimByKey.get(key);
      if (!dim) return null;
      const opts = (dim.options || []).map((o) => (o.key === 'auto' && !keepAutoLabel ? { ...o, label: '自动' } : o));
      return radioRow(label, opts, (o) => (eff[key] || 'auto') === o.key, (o) => setParams({ [key]: o.key }));
    };
    const sameShot = (sh) => ['framing', 'angle', 'focus'].every((k) => (eff[k] || 'auto') === (sh.params?.[k] || 'auto'));
    const shotMatched = shots.some(sameShot);
    const shotItems = shotMatched ? shots : [...shots, { key: '_mixed', label: '自定', params: null }];
    const shotRow = isStoryMode ? null : radioRow('镜头', shotItems,
      (sh) => (sh.params ? sameShot(sh) : true),
      (sh) => { if (sh.params) setParams(sh.params); });

    if (lookNoteDraft === null && document.activeElement !== lookNoteInput) lookNoteInput.value = presetsData.effective_note || '';
    const noteRow = el('div', { class: 'spm-art-row spm-look-row' }, el('span', { class: 'spm-menu-label' }, '补充'), lookNoteInput);

    const groups = {
      '预设': [shelf],
      '穿搭': [dimRow('outfit', '服装'), dimRow('socks', '袜子'), dimRow('shoes', '鞋子')],
      ...(!isStoryMode ? { '镜头': [shotRow] } : {}),
      '其他': [dimRow('proportion', '头身'), dimRow('ref_mode', '参考', true), noteRow],
    };
    if (!groups[lookTab]) lookTab = '预设';
    const tabs = el('div', { class: 'spm-look-tabs', role: 'group', 'aria-label': '造型分类' },
      ...Object.keys(groups).map(label => el('button', {
        type: 'button', class: 'spm-pop-link', 'aria-pressed': String(label === lookTab),
        onclick: () => {
          lookTab = label;
          renderPresetPanel();
          bodyHost.scrollTop = 0;
          presetPanelEl.querySelector('.spm-look-tabs [aria-pressed="true"]')?.focus({ preventScroll: true });
        },
      }, label)));
    presetPanelEl.replaceChildren(...[
      inheritedStyle ? el('div', { class: 'spm-dna-meta' }, '仅用于这次变奏，不改默认造型。') : null,
      tabs, ...groups[lookTab], saveBar,
    ].filter(Boolean));
  };

  popEl.addEventListener('paste', async (e) => {
    if (section !== 'cast' || deckDetails.hidden || !deckDetails.open) return;
    const items = e.clipboardData?.items || [];
    for (const it of items) {
      if (it.kind === 'file' && /^image\/(png|jpeg|webp)$/i.test(it.type)) {
        const f = it.getAsFile();
        if (!f) continue;
        e.preventDefault();
        try {
          deckDataUrl = await fileToDataUrl(f);
          deckCustomUrl = '';
          toast('已贴入本地参考图，点「锁给本曲」或「记住歌手」生效');
          paint();
        } catch {
          toast('贴图读取失败', 'error');
        }
        return;
      }
    }
  });

  const syncDeckStateFromActive = (act) => {
    const isLocked = act?.scope === 'song' || act?.scope === 'artist';
    deckName = isLocked ? String(act?.character_name || '') : '';
    deckPicked = new Map(isLocked ? (act?.image_ids || []).map((id) => [`id:${id}`, { image_id: Number(id) }]) : []);
  };

  const ensureDeckLoaded = () => {
    const { onLoadDeck = null, canRedraw = false } = latestCtx;
    if (deckLoadedOnce || deckLoading || !onLoadDeck || !canRedraw) return;
    deckLoadedOnce = true;
    deckLoading = true;
    void Promise.resolve(onLoadDeck()).then((res) => {
      deckLoading = false;
      if (closed) return;
      if (res && res.ok) {
        deckData = res;
        if (!isEditingField()) syncDeckStateFromActive(res.active);
      }
      if (!isEditingField()) paint();
    }).catch(() => { deckLoading = false; });
  };

  const currentJobLabel = () => {
    const { currentStyle = 'auto', currentStyleFixed = 'film', stylesCatalog = [] } = latestCtx;
    const subjLbl = castSelectionLabel();
    const styMap = new Map(stylesCatalog);
    const styLbl = inheritedStyle?.label || (currentStyle === 'preset'
      ? (styMap.get(currentStyleFixed) || currentStyleFixed)
      : (currentStyle === 'rotate' || currentStyle === 'limited' ? '随心轮换' : '智能配歌'));
    return !inheritedStyle && (activeForm().formRotation.enabled || activeForm().artForm !== 'classic') ? `${formLabel(activeForm())} · ${styLbl}` : `${subjLbl} · ${styLbl}`;
  };

  const syncCountControls = () => {
    for (const [n, btn] of countBtns) {
      btn.setAttribute('aria-checked', String(drawCount === n));
    }
    modeFlipBtn.hidden = drawCount <= 1 || drawKind === 'story';
    if (!modeFlipBtn.hidden) {
      modeFlipBtn.textContent = drawMode === 'diff' ? '不同脑洞' : '同画面';
      modeFlipBtn.title = drawMode === 'diff'
        ? '整批一起想，每张一个设想（点一下切同画面）'
        : '当前：同份分镜抽不同成片（点一下切不同脑洞）';
    }
    syncCastAndFoot();
  };

  const triggerEnqueue = async () => {
    if (submittingCount) return;
    const { canRedraw, onEnqueue, onCreateStory } = readCtx();
    if (!seeing && !inheritedStyle && drawKind === 'story' && onCreateStory) {
      const submittedText = noteInput.value;
      const submittedRevision = draftNoteRevision;
      const storySpec = { narrativeMode: storyMode, dialogueMode: storyDialogue, sceneCount: storyCount };
      const note = submittedText.trim();
      submittingCount = 1;
      syncCastAndFoot();
      try {
        const out = await onCreateStory({ ...storySpec, note });
        if (out && out.ok !== false) {
          const ownsDraft = !closed && draftNoteRevision === submittedRevision && noteInput.value === submittedText && !ime.isComposing()
            && drawKind === 'story' && storyMode === storySpec.narrativeMode
            && storyDialogue === storySpec.dialogueMode && storyCount === storySpec.sceneCount;
          if (ownsDraft) {
            noteInput.value = '';
            draftNote = '';
          }
          toast('已开始构思连续故事，首幕完成即刻开播');
          if (ownsDraft) closeSongMenu();
        }
      } catch (err) {
        toast(err?.message || '连续故事没排上', 'error');
      } finally {
        submittingCount = 0;
        if (!closed) paint();
      }
      return;
    }
    if (!canRedraw || !onEnqueue) return;
    const submittedText = noteInput.value;
    const submittedRevision = draftNoteRevision;
    const submittedLookRevision = lookDraftRevision;
    const lookSnapshot = inheritedStyle && presetsData?.effective_params ? {
      params: { ...presetsData.effective_params },
      note: (lookNoteDraft ?? presetsData.effective_note ?? '').trim(),
    } : null;
    const note = submittedText.trim();
    const chips = [];
    const submission = activeForm();
    const label = currentJobLabel();
    submittingCount = drawCount;
    syncCastAndFoot();
    try {
      const out = await onEnqueue({ ...submission, count: submittingCount, mode: drawMode, note, chips, label, variationSubject, lookSnapshot });
      if (!closed && out && out.ok !== false && out.mode !== 'canceled') {
        const ownsDraft = draftNoteRevision === submittedRevision && noteInput.value === submittedText && !ime.isComposing()
          && (!inheritedStyle || lookDraftRevision === submittedLookRevision);
        if (ownsDraft) {
          if (inheritedStyle) { closeSongMenu(); return; }
          if (onceForm === submission) onceForm = '';
          noteInput.value = '';
          draftNote = '';
        }
      }
    } finally {
      submittingCount = 0;
      if (!closed) paint();
    }
  };

  const updateDraftNote = () => {
    draftNoteRevision++;
    draftNote = noteInput.value;
    draftEscArmed = false;
  };
  noteInput.addEventListener('compositionstart', () => { draftNoteRevision++; });
  noteInput.addEventListener('compositionend', updateDraftNote);
  noteInput.addEventListener('input', updateDraftNote);
  noteInput.addEventListener('keydown', (e) => {
    if (isImeProtected(e, ime)) {
      if (e.key === 'Escape' || e.key === 'Enter') e.preventDefault();
      e.stopPropagation();
      return;
    }
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      if (!noteInput.value.trim()) {
        closeSongMenu();
      } else {
        draftEscArmed = true;
        noteInput.blur();
      }
      return;
    }
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      if (!inheritedStyle) void triggerEnqueue();
    }
    e.stopPropagation();
  });
  goBtn.onclick = () => { void triggerEnqueue(); };

  function castSelectionLabel({ full = false } = {}) {
    const { currentSubject = 'song', cast = {}, castCount = 'auto', castCatalog } = latestCtx;
    if (currentSubject !== 'cast' && currentSubject !== 'mix') return SUBJECT_LABELS.get(currentSubject);
    if (!castCatalog) return currentSubject === 'mix' ? '角色混搭' : '角色名单读不到';
    const teams = castCatalog.flatMap((work) => work.units).filter(({ key }) => Object.hasOwn(cast, key));
    const labels = teams.map(({ key, label }) => {
      const names = cast[key];
      if (names === null) return label;
      return names.length <= 2 ? names.join('、') : `${label} · ${names.length} 人`;
    });
    if (currentSubject === 'mix') {
      if (!teams.length) {
        if (!full) return SUBJECT_LABELS.get('mix');
        const freeRule = castCount === 'few' ? '跨团挑 2 人同框'
          : castCount === 'all' ? '跨团挑 4～5 人同框' : '按歌跨团挑 2～4 人同框';
        return `全部作品混搭 · ${freeRule}`;
      }
      if (teams.length === 1) {
        return full ? `${labels[0]} × 其他作品角色混搭同框` : `${labels[0]} × 混搭`;
      }
      if (!full) return labels.length <= 2 ? labels.join(' × ') : `${labels[0]} 等 ${labels.length} 组混搭`;
      const total = teams.reduce((s, t) => s + (cast[t.key]?.length ?? t.members.length), 0);
      const fullGroup = (castCount === 'auto' && total <= 5) || (castCount === 'all' && total <= 6);
      const mixRule = fullGroup ? `${total} 人全员同框`
        : castCount === 'all' ? '跨组挑 5 人同框'
          : castCount === 'few' ? '跨组挑 2 人同框' : '按歌跨组挑 2～4 人';
      return `${teams.length} 组混搭同框 · ${mixRule}`;
    }
    if (!full) return labels.length <= 2 ? labels.join('、') : `${labels[0]} 等 ${labels.length} 组`;
    if (teams.length > 1) {
      const rule = castCount === 'auto' ? '小团全员，大团按歌挑' : new Map(CAST_COUNTS).get(castCount);
      return `${teams.length} 组轮着画 · ${rule}`;
    }
    const team = teams[0];
    if (!team) return SUBJECT_LABELS.get('song');
    const n = cast[team.key]?.length ?? team.members.length;
    const all = castCount === 'all' || (castCount === 'auto' && n <= 5);
    const rule = n === 1 ? '画 1 人' : all ? `${n} 人全画${n > 6 ? '（会比较挤）' : ''}`
      : castCount === 'few' ? '画一两人' : '按歌挑';
    return `${labels[0]} · ${rule}`;
  }

  function saveCast(patch) {
    castTrial = [];
    latestCtx.onPickCast?.(patch);
    readCtx();
    if (!REF_CAPABLE_SUBJECTS.has(latestCtx.currentSubject)) deckDetails.open = false;
    else ensureDeckLoaded();
    paint();
  }

  function pickCast(cast, subject) {
    const nextSubject = subject ?? (
      latestCtx.currentSubject === 'mix' ? 'mix' : (Object.keys(cast).length ? 'cast' : 'song')
    );
    saveCast({ subject: nextSubject, cast });
  }

  function pickTeam(key, names) {
    const cast = { ...latestCtx.cast };
    if (names === undefined || names?.length === 0) delete cast[key];
    else cast[key] = names;
    pickCast(cast);
  }

  function toggleMember(key, name) {
    const unit = (latestCtx.castCatalog || []).flatMap(work => work.units).find(item => item.key === key);
    const change = changedMemberSelection(latestCtx.cast, unit, name);
    if (!change) return;
    if (change.added) rememberCastRoles([{ team: key, name }]);
    pickTeam(key, change.names);
  }

  function castRow(label, ...children) {
    return el('div', { class: 'spm-cast-row', role: 'group', 'aria-label': label },
      el('span', { class: 'spm-cast-category' }, label), ...children);
  }

  function memberChips(people) {
    return el('div', { class: 'spm-art-chips spm-cast-members' }, people.map(([key, role]) => {
      const select = el('button', {
        type: 'button', 'aria-pressed': 'false',
        'data-member-team': key, 'data-member-name': role.name, onclick: () => toggleMember(key, role.name),
      }, role.name);
      const favorite = el('button', {
        type: 'button', class: 'spm-cast-heart', 'aria-pressed': 'false', 'data-cast-heart': role.name,
        onclick: () => {
          const names = latestCtx.castFavorites || [];
          saveCast({ castFavorites: names.includes(role.name) ? names.filter((n) => n !== role.name) : [...names, role.name] });
        },
      });
      return el('span', { class: 'spm-cast-item' }, select, favorite);
    }));
  }

  function castTrialGroups() {
    if (trialCatalog !== latestCtx.castCatalog) {
      trialCatalog = latestCtx.castCatalog;
      trialGroups = trialWorkGroups(trialCatalog);
    }
    return trialGroups;
  }

  function selectedTrialLead(groups) {
    const entries = Object.entries(latestCtx.cast || {});
    if (!['cast', 'mix'].includes(latestCtx.currentSubject) || entries.length !== 1) return null;
    const [[team, names]] = entries;
    if (names?.length !== 1) return null;
    return groups.flatMap(({ roles }) => roles).find((role) => role.team === team && role.name === names[0]) || null;
  }

  function selectedRoster() {
    if (!['cast', 'mix'].includes(latestCtx.currentSubject)) return null;
    const cast = Object.entries(latestCtx.cast || {});
    if (cast.some(([, members]) => !Array.isArray(members))) return null; // Whole teams are pools, not fixed rosters.
    const refs = cast.flatMap(([team, members]) => members.map((name) => ({ team, name })));
    return refs.length >= MIN_TRIAL_SIZE && refs.length <= MAX_TRIAL_SIZE ? resolveLineup(refs, castTrialGroups()) : null;
  }

  function rollCastTrial(size = trialSize) {
    const next = drawCastTrial({
      groups: castTrialGroups(), current: castTrial, size,
      images: [...(latestCtx.images || []), ...(remoteImages || []), ...lineupShelf.history()],
    });
    if (!next) return;
    castTrial = next;
    trialSize = size;
    paintCastTrial();
    castScroll.scrollTop = 0;
  }

  function paintCastTrial() {
    const showing = castTrial.length >= MIN_TRIAL_SIZE;
    castTrialEl.hidden = !showing;
    castDone.hidden = showing;
    useTrial.hidden = !showing;
    pickedNames.hidden = showing || !pickedNames.childElementCount;
    if (showing) castMixFlip.hidden = true;
    castRoll.textContent = showing ? '换一组' : '试搭一组';
    const groups = castTrialGroups();
    const lead = selectedTrialLead(groups);
    lineupShelf.paint();
    paintCastRecent(groups);
    castFindPartner.hidden = !lead || groups.length < MIN_TRIAL_SIZE || showing;
    if (lead) castFindPartner.textContent = `给 ${lead.name} 找跨作搭档`;
    const roster = selectedRoster();
    const alreadySaved = roster && lineupShelf.hasSaved(roster);
    saveSelectedLineup.hidden = !roster || showing;
    saveSelectedLineup.disabled = lineupShelf.busy() || Boolean(alreadySaved);
    saveSelectedLineup.textContent = alreadySaved ? '已收藏此阵容' : '收藏已选阵容';
    const crossWork = new Set(castTrial.map(role => role.work)).size === castTrial.length;
    const nLocked = castTrial.filter(role => role.locked).length;
    trialSizesRow.hidden = !crossWork;
    castRoll.disabled = groups.length < trialSize || (showing && nLocked === trialSize);
    for (const [size, button] of trialSizes) {
      button.disabled = size > groups.length || size < nLocked;
      button.setAttribute('aria-pressed', String(size === trialSize));
    }
    for (const [i, button] of trialBtns.entries()) {
      button.hidden = !castTrial[i];
      button.disabled = !crossWork;
      button.classList.toggle('spm-cast-trial-role', !button.hidden);
    }
    if (!showing) return;
    const saved = lineupShelf.hasSaved(castTrial);
    const local = lineupShelf.hasLocal(castTrial);
    bookmarkTrial.disabled = lineupShelf.busy();
    bookmarkTrial.textContent = saved ? '移出收藏' : local ? '同步此本机收藏' : '收藏这组';
    removeLocalTrial.hidden = !local || saved;
    removeLocalTrial.disabled = lineupShelf.busy();
    bookmarkTrial.setAttribute('aria-pressed', String(saved));
    trialHint.textContent = !crossWork ? '收藏阵容 · 用这组保留原成员，换一组开始跨作品试搭' : nLocked === trialSize ? '全员已锁 · 解锁一位再换' : '跨作品试搭 · 点名字锁住，换组只换没锁的';
    for (const [i, role] of castTrial.entries()) {
      const button = trialBtns[i];
      button.textContent = role.name + ' · ' + role.unit;
      button.title = role.unit;
      button.setAttribute('data-trial-role', role.name);
      button.setAttribute('data-trial-work', role.work);
      button.setAttribute('aria-label', (role.locked ? '解锁 ' : '锁住 ') + role.name + '（' + role.unit + '）');
      button.setAttribute('aria-pressed', String(role.locked));
    }
  }

  function rememberCastRoles(roles) {
    const next = roles.map(({ team, name }) => ({ team, name }));
    const keys = new Set(next.map(trialRoleKey));
    castRecent = [...next, ...castRecent.filter(role => !keys.has(trialRoleKey(role)))].slice(0, 4);
    try { localStorage.setItem(CAST_RECENT_KEY, JSON.stringify(castRecent)); } catch { /* the current drawer can still use it */ }
  }

  function paintCastRecent(groups) {
    const index = new Map(groups.flatMap(({ roles }) => roles).map(role => [trialRoleKey(role), role]));
    const roles = castRecent.map(role => index.get(trialRoleKey(role))).filter(Boolean);
    castRecentToggle.hidden = !roles.length;
    castRecentToggle.setAttribute('aria-expanded', String(castRecentOpen && !!roles.length));
    castRecentRow.hidden = !castRecentOpen || !roles.length;
    if (castRecentRow.hidden) return;
    const currentCast = latestCtx.cast || {};
    const existing = new Map([...castRecentChips.children].map(button => [button.dataset.recentRole, button]));
    const focused = castRecentChips.contains(document.activeElement) ? document.activeElement : null;
    roles.forEach((role, i) => {
      const { team, name, unit } = role;
      const key = trialRoleKey(role);
      const button = existing.get(key) || el('button', {
        type: 'button', 'data-recent-role': key, onclick: () => toggleMember(team, name),
      }, name);
      existing.delete(key);
      const picked = String(isMemberPicked(currentCast, team, name));
      if (button.getAttribute('aria-pressed') !== picked) button.setAttribute('aria-pressed', picked);
      if (button.title !== unit) button.title = unit;
      const at = castRecentChips.children[i] ?? null;
      if (at !== button) castRecentChips.insertBefore(button, at);
    });
    for (const button of existing.values()) button.remove();
    // Reordering or removing an established chip can move browser focus to body.
    if (focused && document.activeElement !== focused) {
      (focused.isConnected ? focused : castRecentChips.firstElementChild)?.focus({ preventScroll: true });
    }
  }

  const isSubunitPicked = (cast, key, names) => cast[key]?.length === names.length && names.every((name) => cast[key].includes(name));
  let openTeam = '';
  let wallCatalog, wallQuery, wallLoading, renderedOpen, favoriteSignature;
  let unitButtons = [], workRows = [], searchRoleHits = [];

  function renderCastWall() {
    if (ime.isComposing()) return;
    lineupShelf.ensure();
    paintCastTrial();
    const { cast = {}, castCatalog, castLoading, castFavorites = [] } = latestCtx;
    const fold = (value) => value.normalize('NFKC').toLowerCase().replace(/\s+/g, '');
    const query = fold(castSearch.value);
    const hits = (values) => values.some((name) => fold(name).includes(query));
    if (wallCatalog !== castCatalog || wallQuery !== query || wallLoading !== castLoading) {
      wallCatalog = castCatalog;
      wallQuery = query;
      wallLoading = castLoading;
      unitButtons = [];
      workRows = [];
      renderedOpen = undefined;
      favoriteSignature = undefined;
      const roleHits = [];
      for (const work of castCatalog || []) {
        const units = work.units.filter((unit) => {
          if (query) {
            for (const role of unit.members) {
              if (hits([role.name, ...role.aliases])) roleHits.push([unit.key, role]);
            }
          }
          return hits([work.label, unit.label, unit.key, ...unit.aliases]);
        });
        if (!units.length) continue;
        const details = el('div', { id: `spm-cast-details-${units[0].key}`, class: 'spm-cast-details', hidden: true });
        const chips = units.map(({ key, label }) => {
          const part = el('small', { hidden: true });
          const pill = el('button', {
            type: 'button', 'data-cast-key': key, 'aria-pressed': 'false',
            onclick: (event) => {
              if (event.detail <= 1) pickTeam(key, Object.hasOwn(latestCtx.cast || {}, key) ? undefined : null);
            },
            ondblclick: () => pickCast({ [key]: null }),
          }, label, part);
          const arrow = el('button', {
            type: 'button', class: 'spm-cast-expand', 'aria-label': `展开 ${label} 成员`,
            'aria-expanded': 'false', 'aria-controls': details.id, 'data-cast-expand': key,
            onclick: () => {
              const top = wrapper.getBoundingClientRect().top;
              openTeam = openTeam === key ? '' : key;
              renderCastWall();
              castScroll.scrollTop += wrapper.getBoundingClientRect().top - top;
              if (openTeam) {
                const viewport = castScroll.getBoundingClientRect();
                const first = wrapper.getBoundingClientRect();
                const below = Math.max(0, details.getBoundingClientRect().bottom - viewport.bottom + 3);
                // 尽量露出整个展开区，同时保留点开的团胶囊。
                castScroll.scrollTop += Math.min(below, first.top - viewport.top - 3);
              }
            },
          }, spIcon('chevronRight'));
          const wrapper = el('span', { class: 'spm-cast-item' }, pill, arrow);
          unitButtons.push({ key, label, part, pill, arrow });
          return wrapper;
        });
        workRows.push({
          units, details,
          row: el('div', {}, castRow(work.label, el('div', { class: 'spm-art-chips' }, chips)), details),
        });
      }
      searchRoleHits = roleHits;
      const rows = [...(roleHits.length ? [memberChips(roleHits)] : []), ...workRows.map(({ row }) => row)];
      castWall.replaceChildren(...(rows.length ? rows : [el('div', { class: 'spm-cast-empty', role: 'status' },
        castLoading ? '正在读取角色名单…' : castCatalog ? '没有找到团或角色' : '角色名单读不到')]));
    }

    if (renderedOpen !== openTeam) {
      renderedOpen = openTeam;
      for (const { units, details } of workRows) {
        const team = units.find(({ key }) => key === openTeam);
        details.hidden = !team;
        details.replaceChildren(...(team ? [
          ...(team.subunits.length ? [castRow('小分队', el('div', { class: 'spm-art-chips' }, team.subunits.map(({ label, members }, i) =>
            el('button', {
              type: 'button', 'aria-pressed': 'false', 'data-cast-subunit': i,
              onclick: () => pickTeam(team.key, isSubunitPicked(latestCtx.cast || {}, team.key, members) ? undefined : members),
            }, label))))] : []),
          memberChips(team.members.map((role) => [team.key, role])),
        ] : []));
      }
    }

    const signature = JSON.stringify(castFavorites);
    favoritesRow.hidden = !castCatalog?.length;
    if (favoriteSignature !== signature) {
      favoriteSignature = signature;
      const units = castCatalog?.flatMap((work) => work.units) || [];
      const buttons = castFavorites.flatMap((name) => {
        const team = units.find(({ members }) => members.some((role) => role.name === name));
        return team ? [el('button', {
          type: 'button', 'aria-pressed': 'false', 'data-favorite-team': team.key, 'data-favorite-name': name,
          onclick: () => toggleMember(team.key, name),
        }, name)] : [];
      });
      favoritesChips.replaceChildren(...(buttons.length ? buttons : [
        el('span', { class: 'spm-cast-empty' }, '点名字旁的心收进来'),
      ]), castRecentToggle);
    }

    for (const { key, label, part, pill, arrow } of unitButtons) {
      const on = Object.hasOwn(cast, key);
      pill.setAttribute('aria-pressed', String(on));
      part.hidden = !cast[key];
      if (!part.hidden) part.textContent = `${cast[key].length} 人`;
      arrow.setAttribute('aria-expanded', String(key === openTeam));
      arrow.setAttribute('aria-label', `${key === openTeam ? '收起' : '展开'} ${label} 成员`);
    }
    for (const button of castWall.querySelectorAll('[data-member-name]')) {
      const { memberTeam, memberName } = button.dataset;
      button.setAttribute('aria-pressed', String(isMemberPicked(cast, memberTeam, memberName)));
    }
    for (const button of castWall.querySelectorAll('[data-cast-heart]')) {
      const name = button.dataset.castHeart;
      const favorite = castFavorites.includes(name);
      button.textContent = favorite ? '♥' : '♡';
      button.setAttribute('aria-pressed', String(favorite));
      button.setAttribute('aria-label', `${favorite ? '从我的推移出' : '收进我的推'} ${name}`);
    }
    for (const button of favoritesChips.querySelectorAll('[data-favorite-name]')) {
      const { favoriteTeam, favoriteName } = button.dataset;
      button.setAttribute('aria-pressed', String(isMemberPicked(cast, favoriteTeam, favoriteName)));
    }
    const team = workRows.flatMap(({ units }) => units).find(({ key }) => key === openTeam);
    for (const button of castWall.querySelectorAll('[data-cast-subunit]')) {
      button.setAttribute('aria-pressed', String(isSubunitPicked(cast, team.key, team.subunits[button.dataset.castSubunit].members)));
    }
  }

  function syncCastAndFoot() {
    const {
      currentSubject = 'song', canRedraw = false,
    } = latestCtx;
    const actDeck = deckData?.active || null;
    const isDeckLocked = actDeck?.scope === 'song' || actDeck?.scope === 'artist';
    const refCapable = REF_CAPABLE_SUBJECTS.has(currentSubject);
    const activeChar = refCapable ? String(actDeck?.character_name || '').trim() : '';

    let castSummary = castSelectionLabel();
    if (currentSubject === 'nijika_cast' && activeChar) castSummary = `虹夏 × ${activeChar}`;
    else if (refCapable && activeChar) castSummary = isDeckLocked ? activeChar : `${castSummary} · ${activeChar}`;

    const { currentStyle = 'auto', currentStyleFixed = 'film', stylesCatalog = [] } = latestCtx;
    const styleLabel = currentStyle === 'preset'
      ? (new Map(stylesCatalog).get(currentStyleFixed) || currentStyleFixed)
      : (currentStyle === 'rotate' || currentStyle === 'limited' ? '随心轮换' : '智能画风');
    const lookName = presetsData?.summary && presetsData.summary !== '默认自动' ? presetsData.summary : '';
    const labels = { form: formLabel(activeForm()) + (onceForm ? ' · 本次' : ''), style: styleLabel, cast: castSummary, lens: lookName || '按歌挑' };
    for (const [k, b] of choiceBtns) {
      const value = b.querySelector('strong');
      if (value.textContent !== labels[k]) value.textContent = labels[k];
      b.title = labels[k];
      b.setAttribute('aria-expanded', String(section === k));
      b.setAttribute('aria-label', `${choiceLabels[k]}：${labels[k]}`);
    }
    const choosing = section === 'form';
    const isDefault = isSavedForm();
    saveForm.hidden = !choosing;
    formList.hidden = !choosing;
    if (choosing) {
      const empty = pendingForm.formRotation.enabled && !pendingForm.formRotation.pool.length;
      saveForm.disabled = empty || isDefault || savingForm;
      saveForm.textContent = savingForm ? '保存中…' : isDefault ? '已设为常用' : '设为常用';
      editor.sync(pendingForm, savedForm(), savingForm);
      confirmSection.disabled = empty || savingForm;
    } else confirmSection.disabled = false;
    confirmSection.textContent = choosing && !isDefault ? '仅本次' : '确定';
    sectionValue.textContent = choosing ? '常用 · ' + formLabel(savedForm()) : labels[section] || '';
    const isStoryMode = !seeing && !inheritedStyle && drawKind === 'story' && typeof latestCtx.onCreateStory === 'function';
    choiceBtns.get('form').hidden = isStoryMode || Boolean(inheritedStyle);
    if (drawKindSeg) {
      drawKindSeg.hidden = !(typeof latestCtx.onCreateStory === 'function' && canRedraw);
      const btns = drawKindSeg.querySelectorAll('button');
      btns[0]?.setAttribute('aria-pressed', String(!isStoryMode));
      btns[1]?.setAttribute('aria-pressed', String(isStoryMode));
    }
    storyOptsEl.hidden = !isStoryMode || Boolean(section);
    if (isStoryMode) {
      for (const [id, b] of storyModeBtns) b.setAttribute('aria-pressed', String(storyMode === id));
      for (const [id, b] of storyDialBtns) b.setAttribute('aria-pressed', String(storyDialogue === id));
      for (const [cnt, b] of storyCntBtns) b.setAttribute('aria-pressed', String(storyCount === cnt));
    }
    const wantPlace = isStoryMode ? '故事方向或分叉想法（可空）' : '画面想法（可空）';
    if (noteInput.placeholder !== wantPlace) noteInput.placeholder = wantPlace;

    countGroupEl.hidden = isStoryMode || Boolean(inheritedStyle);
    const showDock = Boolean(!seeing && canRedraw && !rulesOpen && !section);
    footDock.hidden = !showDock;
    if (showDock) {
      if (document.activeElement !== noteInput && !ime.isActive() && noteInput.value !== draftNote) {
        noteInput.value = draftNote;
      }
      const ctaText = submittingCount
        ? (isStoryMode ? '构思中…' : `提交 ${submittingCount} 张…`)
        : isStoryMode ? '创作故事'
        : inheritedStyle ? '按此画风画 1 张'
        : `画 ${drawCount} 张`;
      choiceBtns.get('style').hidden = false;
      choiceBtns.get('lens').hidden = false;
      if (goBtnText.textContent !== ctaText) goBtnText.textContent = ctaText;
      goBtn.disabled = submittingCount > 0;
      if (cancelVariation) cancelVariation.disabled = submittingCount > 0;
      if (varianceChoices) for (const btn of varianceChoices.values()) btn.disabled = submittingCount > 0;
    }
  }

  function renderCastDeck() {
    const { currentSubject = 'song', onSaveDeck = null, onSearchDeck = null } = latestCtx;
    const actDeck = deckData?.active || null;
    const isDeckLocked = actDeck?.scope === 'song' || actDeck?.scope === 'artist';
    deckDetails.hidden = !(REF_CAPABLE_SUBJECTS.has(currentSubject) && onSaveDeck && latestCtx.canRedraw);
    if (deckDetails.hidden || !deckDetails.open) return;
    const castNodes = [];
    if (document.activeElement !== deckNameIn && deckNameIn.value !== deckName) deckNameIn.value = deckName;
    if (document.activeElement !== deckUrlIn && deckUrlIn.value !== deckCustomUrl) deckUrlIn.value = deckCustomUrl;
    const doSearch = async () => {
      if (!onSearchDeck || deckSearching) return;
      deckSearching = true; renderCastDeck();
      const res = await onSearchDeck(deckName.trim());
      deckSearching = false;
      if (closed) return;
      if (res?.ok && Array.isArray(res.candidates)) {
        const prev = Array.isArray(deckData?.candidates) ? deckData.candidates : [];
        const seen = new Set(res.candidates.map((c) => c.source_url || c.url));
        deckData = { ...(deckData || {}), ok: true, candidates: [...res.candidates, ...prev.filter((c) => !seen.has(c.source_url || c.url))].slice(0, 12) };
        if (!res.candidates.length) toast('没搜到公开立绘，可直接传图或贴图');
      } else if (res?.error) toast(res.error, 'error');
      renderCastDeck();
    };
    deckNameIn.onkeydown = (e) => {
      if (isImeProtected(e, ime)) {
        if (e.key === 'Enter' || e.key === 'Escape') e.preventDefault();
        e.stopPropagation();
        return;
      }
      if (e.key === 'Enter') { e.preventDefault(); void doSearch(); }
      e.stopPropagation();
    };
    castNodes.push(el('div', { class: 'spm-deck-search-row' },
      deckNameIn,
      onSearchDeck ? el('button', {
        type: 'button', class: 'spm-pop-mini-tog', disabled: deckSearching || null,
        onclick: () => void doSearch(),
      }, spIcon('search'), deckSearching ? '搜…' : '搜立绘') : null));

    const cands = Array.isArray(deckData?.candidates) ? deckData.candidates : [];
    if (deckLoading && !deckData) {
      castNodes.push(el('div', { class: 'spm-deck-empty' }, '正在读取角色参考立绘…'));
    } else if (cands.length || deckDataUrl) {
      const candBtns = [];
      if (deckDataUrl) {
        candBtns.push(el('button', {
          type: 'button', class: 'spm-deck-cand is-picked',
          onclick: () => { deckDataUrl = ''; renderCastDeck(); },
        }, el('img', { src: deckDataUrl, alt: '自选图' }), el('span', {}, '已贴本地图')));
      }
      for (const c of cands) {
        const candUrl = String(c.source_url || c.url || '');
        const candKey = c.image_id ? `id:${Number(c.image_id)}` : `url:${candUrl}`;
        const picked = deckPicked.has(candKey);
        candBtns.push(el('button', {
          type: 'button', class: `spm-deck-cand${picked ? ' is-picked' : ''}`,
          onclick: () => {
            if (picked) deckPicked.delete(candKey);
            else {
              deckPicked.set(candKey, c.image_id ? { image_id: Number(c.image_id) } : { url: candUrl });
              if (!deckName && c.label && c.label !== '当前锁定参考图') deckName = c.label;
            }
            renderCastDeck();
          },
        }, el('img', { src: c.thumb_url || c.url, alt: c.label || '' }), c.label ? el('span', {}, c.label) : null));
      }
      castNodes.push(el('div', { class: 'spm-deck-cands' }, ...candBtns));
    }

    const fileIn = el('input', { type: 'file', accept: 'image/png,image/jpeg,image/webp', hidden: true });
    fileIn.addEventListener('change', async () => {
      const f = fileIn.files?.[0];
      if (!f) return;
      try { deckDataUrl = await fileToDataUrl(f); deckCustomUrl = ''; renderCastDeck(); }
      catch { toast('图片读取失败', 'error'); }
    });
    const doCommitDeck = async (scope) => {
      if (deckSaving) return;
      deckSaving = true; renderCastDeck();
      const out = await onSaveDeck({
        scope,
        character_name: deckName.trim(),
        image_ids: [...deckPicked.values()].filter((v) => v.image_id).map((v) => v.image_id),
        image_urls: [...[...deckPicked.values()].filter((v) => v.url).map((v) => v.url), deckCustomUrl.trim()].filter(Boolean),
        data_url: deckDataUrl,
      });
      deckSaving = false;
      if (closed) return;
      if (!out || out.ok === false) { toast((out && out.error) || '保存角色参考失败', 'error'); renderCastDeck(); return; }
      deckData = out; syncDeckStateFromActive(out.active); deckDataUrl = ''; deckCustomUrl = '';
      const looks = out.active?.image_ids?.length || 0;
      toast(`${scope === 'artist' ? '已记住这位歌手的角色参考' : '已锁定本曲的角色参考'}${looks > 1 ? `，${looks} 套形象轮流画` : ''}`);
      leaveCast();
    };
    const looksTag = deckPicked.size > 1 ? ` · ${deckPicked.size} 套` : '';
    castNodes.push(
      el('div', { class: 'spm-deck-search-row' },
        el('button', { type: 'button', class: 'spm-pop-mini-tog', onclick: () => fileIn.click() }, spIcon('clip'), '传图'),
        fileIn, deckUrlIn),
      el('div', { class: 'spm-deck-foot' },
        el('button', { type: 'button', class: 'spm-pop-mini-tog is-strong', disabled: deckSaving || null, onclick: () => void doCommitDeck('song') }, spIcon('lock'), `锁给本曲${looksTag}`),
        deckData?.can_lock_artist !== false ? el('button', { type: 'button', class: 'spm-pop-mini-tog', disabled: deckSaving || null, onclick: () => void doCommitDeck('artist') }, `记住歌手${looksTag}`) : null,
        isDeckLocked ? el('button', {
          type: 'button', class: 'spm-pop-mini-tog',
          onclick: async () => {
            const out = await onSaveDeck({ scope: 'clear', clear_artist: actDeck?.scope === 'artist' });
            if (out?.ok && !closed) { deckData = out; syncDeckStateFromActive(out.active); toast('已恢复自动识别'); leaveCast(); }
          },
        }, '恢复自动') : null),
    );
    castDeck.replaceChildren(...castNodes);
  }
  const thumbCardEls = new Map();

  function syncThumbsSelection(drawnList, shown, imageId, effCoverId) {
    let curIdx = imageId ? drawnList.findIndex((im) => Number(im.image_id) === Number(imageId)) : -1;
    if (curIdx < 0 && effCoverId) curIdx = drawnList.findIndex((im) => Number(im.image_id) === effCoverId);
    if (curIdx < 0) curIdx = 0;

    drawnList.forEach((im, idx) => {
      const iid = Number(im.image_id);
      const entry = thumbCardEls.get(iid);
      if (!entry) return;
      const isNow = shown && (imageId ? iid === Number(imageId) : idx === curIdx);
      const isCov = effCoverId > 0 && iid === effCoverId;
      entry.card.classList.toggle('is-shown', isNow);
      entry.card.querySelector('button').setAttribute('aria-pressed', String(isNow));
      entry.card.classList.toggle('is-cover', isCov);
      if (entry.badge) {
        if (isCov) {
          entry.badge.className = 'spm-art-thumb-badge is-cover';
          entry.badge.replaceChildren(spIcon('pin'), '封面');
          entry.badge.hidden = false;
        } else if (im.style_label || im.label) {
          entry.badge.className = 'spm-art-thumb-badge is-hover-only';
          entry.badge.replaceChildren(im.style_label || String(im.label).split(' · ').pop());
          entry.badge.hidden = false;
        } else {
          entry.badge.hidden = true;
        }
      }
    });
  }

  // Preference writes also emit a status pulse. A local click may already
  // paint synchronously; absorb its scheduled pulse instead of repainting twice.
  function queueLivePaint() {
    if (closed) return;
    livePaintDirty = true;
    if (livePaintFrame !== null || (isEditingField() && section !== 'cast')) return;
    livePaintFrame = requestAnimationFrame(() => {
      livePaintFrame = null;
      if (!(isEditingField() && section !== 'cast')) paint();
    });
  }

  function paint() {
    if (closed) return;
    livePaintDirty = false;
    if (livePaintFrame !== null) {
      cancelAnimationFrame(livePaintFrame);
      livePaintFrame = null;
    }
    const {
      initialTab = '', shown = false, stageHasAnyArt = false, carryingPrevSong = false,
      images: liveImages = [], queue = [], coverImageId = 0, recentError = '',
      ruleSections = [], canRedraw = false, workId = 0, onOpenAtelier = null,
      count = 0, archivedCount = 0, imageId = 0, rating = 0, tasteTags = [], defectTags = [],
      onRate = null, onSaveTasteTags = null, onFetchTasteDna = null, onSaveTasteDna = null, onAnalyzeTasteDna = null,
      onRepair = null, onSetCover = null, onSelectImage = null, onHideArt = null,
      onLoadImages = null, onCancelQueueItem = null, subscribeLive = null,
      onOpenLightbox = null, onOpenStarred = null, onInheritStyle = null, expectCount = 0,
    } = readCtx();

    if (initialTab === 'create' && !appliedInitialTab) {
      appliedInitialTab = true;
      section = 'style';
      stylesExpanded = true;
    }

    if (!unsubLive && subscribeLive && !closed) {
      unsubLive = subscribeLive(queueLivePaint);
    }

    if (!imagesInitStarted && onLoadImages && canRedraw) {
      imagesInitStarted = true;
      // 重开面板时强制向服务端对账最新图片与正在跑的生图队列，确保关窗/切页再进绝不丢进度
      void Promise.resolve(onLoadImages({ force: true })).then((res) => {
        if (closed) return;
        if (res && res.ok) {
          remoteImages = Array.isArray(res.images) ? res.images : [];
          remoteCoverId = Number(res.coverImageId) || 0;
          remoteArchivedCount = Number(res.archivedCount) || 0;
        }
        queueLivePaint();
      }).catch(() => {});
    }

    const drawnList = (Array.isArray(liveImages) && liveImages.length)
      ? liveImages
      : (Array.isArray(remoteImages) ? remoteImages : []);
    styleImages.clear();
    for (const im of drawnList) {
      if (!im.archived && im.style_key && im.thumb_url && !styleImages.has(im.style_key)) styleImages.set(im.style_key, im);
    }
    previewStyle(section === 'style' ? sampleKey : '');
    const effCoverId = Number(coverImageId) || remoteCoverId || 0;
    const effArchivedCount = Math.max(Number(archivedCount) || 0, remoteArchivedCount || 0);
    firstDrawRules.hidden = seeing || !ruleSections.length || drawnList.length > 0;
    const liveQueue = Array.isArray(queue) ? queue : [];

    popEl.dataset.section = rulesOpen ? 'rules' : section;
    const editing = !rulesOpen && (section === 'style' || section === 'lens' || section === 'form');
    sectionTop.hidden = sectionFoot.hidden = !editing;
    if (editing) sectionTitle.textContent = section === 'form' ? '曲绘模式' : choiceLabels[section];
    restoreLook.hidden = section !== 'lens';
    restoreLook.disabled = presetsSaving || !presetsData || presetsData.state?.active_id === 'preset_auto';
    const castOpen = section === 'cast';
    if (castPage.hidden === castOpen) {
      castPage.hidden = !castOpen;
      placePopover();
    }
    if (castOpen) {
      bodyHost.hidden = true;
      footDock.hidden = true;
      rulesHost.hidden = true;
      headHost.hidden = true;
      castClear.disabled = latestCtx.currentSubject === 'song';
      for (const [key, button] of castCountBtns) {
        button.setAttribute('aria-pressed', String(key === (latestCtx.castCount || 'auto')));
      }
      for (const [key, button] of modeBtns) {
        button.setAttribute('aria-pressed', String(key === latestCtx.currentSubject));
      }
      const selected = Object.entries(latestCtx.cast || {}).flatMap(([team, names]) =>
        (names || []).map(name => [team, name]));
      if (pickedNames.dataset.selection !== JSON.stringify(selected)) {
        pickedNames.dataset.selection = JSON.stringify(selected);
        pickedNames.replaceChildren(...selected.map(([team, name]) => el('button', {
          type: 'button', 'aria-label': `移除 ${name}`, onclick: () => toggleMember(team, name),
        }, name, spIcon('close'))));
      }
      castSummaryEl.textContent = castSelectionLabel({ full: true });
      const multiCast = Object.keys(latestCtx.cast || {}).length > 1;
      castMixFlip.hidden = !multiCast;
      if (multiCast) {
        castMixFlip.textContent = latestCtx.currentSubject === 'mix' ? '改轮着画' : '改混搭同框';
      }
      if (!isEditingField()) renderCastDeck();
      renderCastWall();
      return;
    }

    // 二级「默认规则」页
    if (rulesOpen) {
      bodyHost.hidden = true;
      footDock.hidden = true;
      headHost.hidden = false;
      rulesHost.hidden = false;
      titleEl.textContent = '曲绘默认规则';
      headActsEl.replaceChildren(el('button', {
        type: 'button', class: 'spm-pop-link is-back',
        onclick: () => { rulesOpen = false; paint(); },
      }, spIcon('chevronLeft'), '返回'));
      const ruleRows = ruleSections.map((sec) => {
        const btns = sec.multi
          ? sec.items.map((t) => el('button', {
              type: 'button', role: 'menuitemcheckbox', 'aria-checked': String(Boolean(t.on)),
              onclick: async () => { await t.flip(); paint(); },
            }, t.label))
          : sec.options.map(([id, name]) => el('button', {
              type: 'button', role: 'menuitemradio', 'aria-checked': String(sec.value === id),
              onclick: async () => { await sec.pick(id); paint(); },
            }, name));
        return el('div', { class: 'spm-art-row' },
          el('span', { class: 'spm-menu-label' }, sec.label),
          el('div', { class: 'spm-art-chips' }, ...btns));
      });
      if (onFetchTasteDna && !dnaLoadedOnce && !dnaLoading) {
        dnaLoadedOnce = true;
        dnaLoading = true;
        void Promise.resolve(onFetchTasteDna()).then((res) => {
          dnaLoading = false;
          if (closed) return;
          if (res?.ok && res.dna) {
            dnaData = res.dna;
            dnaRatedCount = Number(res.rated_count) || 0;
            if (!dnaDirty) {
              dnaSummaryDraft = String(res.dna.summary || '');
              dnaNoteDraft = String(res.dna.user_note || '');
            }
          }
          if (rulesOpen && !isEditingField()) paint();
        }).catch(() => { dnaLoading = false; });
      }
      let dnaNode = null;
      if (onFetchTasteDna || onSaveTasteDna) {
        const enabled = dnaData ? Boolean(dnaData.enabled) : true;
        if (document.activeElement !== dnaSummaryInput && dnaSummaryInput.value !== dnaSummaryDraft) {
          dnaSummaryInput.value = dnaSummaryDraft;
        }
        if (document.activeElement !== dnaNoteInput && dnaNoteInput.value !== dnaNoteDraft) {
          dnaNoteInput.value = dnaNoteDraft;
        }
        const srcLbl = dnaData?.source === 'vision' ? '看实图归纳' : dnaData?.source === 'manual' ? '已手动编辑' : '默认种子';
        const metaParts = [srcLbl];
        if (dnaData?.analyzed_count > 0) metaParts.push(`已看 ${dnaData.sample_ids?.length || 0} 张实图`);
        if (dnaRatedCount > 0) metaParts.push(`累计 ${dnaRatedCount} 张反馈`);
        const doSaveDna = async (patch, okMsg) => {
          if (!onSaveTasteDna || dnaSaving) return;
          dnaSaving = true;
          paint();
          try {
            const out = await onSaveTasteDna(patch);
            if (!closed && out?.ok && out.dna) {
              dnaData = out.dna;
              dnaSummaryDraft = String(out.dna.summary || '');
              dnaNoteDraft = String(out.dna.user_note || '');
              dnaDirty = false;
              if (okMsg) toast(okMsg);
            }
          } finally {
            dnaSaving = false;
            if (!closed) paint();
          }
        };
        const doAnalyzeDna = async () => {
          if (!onAnalyzeTasteDna || dnaAnalyzing) return;
          dnaAnalyzing = true;
          paint();
          try {
            const out = await onAnalyzeTasteDna();
            if (!closed && out?.ok && out.dna) {
              dnaData = out.dna;
              dnaSummaryDraft = String(out.dna.summary || '');
              dnaNoteDraft = String(out.dna.user_note || '');
              dnaDirty = false;
              toast(`已看 ${out.seen_images || 0} 张实图更新美学 DNA`);
            }
          } finally {
            dnaAnalyzing = false;
            if (!closed) paint();
          }
        };
        dnaNode = el('div', { class: 'spm-dna-sec' },
          el('div', { class: 'spm-dna-head' },
            el('span', { class: 'spm-menu-label' }, '美学 DNA'),
            el('div', { class: 'spm-dna-acts' },
              el('button', {
                type: 'button',
                class: 'spm-pop-link',
                role: 'switch',
                'aria-checked': String(enabled),
                disabled: dnaSaving || null,
                onclick: () => void doSaveDna({ enabled: !enabled }),
              }, enabled ? '生效中' : '已停用'),
              onAnalyzeTasteDna ? el('button', {
                type: 'button',
                class: 'spm-pop-link',
                disabled: dnaAnalyzing || dnaSaving || null,
                onclick: () => void doAnalyzeDna(),
              }, dnaAnalyzing ? '看图中…' : '看图进化') : null,
              onSaveTasteDna ? el('button', {
                type: 'button',
                class: 'spm-pop-link is-strong',
                disabled: dnaSaving || null,
                onclick: () => {
                  const nextSum = dnaSummaryInput.value;
                  const sumChanged = nextSum.trim() !== String(dnaData?.summary || '').trim();
                  const patch = sumChanged
                    ? { summary: nextSum, user_note: dnaNoteInput.value }
                    : { user_note: dnaNoteInput.value };
                  void doSaveDna(patch, '已保存美学 DNA');
                },
              }, dnaSaving ? '保存中…' : '保存') : null)),
          dnaSummaryInput,
          dnaNoteInput,
          el('div', { class: 'spm-dna-meta' }, dnaLoading ? '正在读取…' : metaParts.join(' · ')));
      }
      rulesHost.replaceChildren(...ruleRows, ...(dnaNode ? [dnaNode] : []));
      return;
    }

    rulesHost.hidden = true;
    bodyHost.hidden = false;
    headHost.hidden = true;

    // 1) 看图那一排动作：打分、封面、修补、大图、撤下；用得少的收进「更多」
    if (seeing) {
      const curId = Number(imageId) || Number(drawnList[0]?.image_id) || 0;
      const link = (text, run, extra = {}) => el('button', { type: 'button', class: 'spm-pop-link', onclick: run, ...extra }, text);
      const submitRepair = async () => {
        if (repairBusy || !curId || !onRepair || repairInputImage !== curId || ime.isActive()) return;
        const text = repairInput.value.trim();
        if (!text) {
          repairInput.focus();
          return;
        }
        rememberRepairDraft();
        const submitted = repairDrafts.get(curId);
        repairBusy = true;
        syncRepairControls();
        let closeSubmitted = false;
        try {
          const out = await onRepair(curId, text);
          if (!closed && out?.ok !== false && repairDrafts.get(curId) === submitted) {
            repairDrafts.delete(curId);
            if (repairInputImage === curId && Number(readCtx().imageId || curId) === curId) {
              repairInput.value = '';
              closeSubmitted = repairOpen;
            }
          }
        } finally {
          repairBusy = false;
          if (!closed && closeSubmitted) { repairOpen = false; paint(); }
          else if (!closed) syncRepairControls();
        }
      };
      repairInput.onkeydown = (e) => {
        e.stopPropagation();
        if (isImeProtected(e, ime)) {
          if (e.key === 'Escape' || e.key === 'Enter') e.preventDefault();
          return;
        }
        if (e.key === 'Escape') {
          e.preventDefault();
          repairOpen = false;
          paint();
          return;
        }
        if (e.key === 'Enter' && !e.shiftKey) {
          e.preventDefault();
          void submitRepair();
        }
      };
      const main = [], secondary = [];
      if (shown && curId && onRate) {
        main.push(el('span', { class: 'spm-see-rate', role: 'group', 'aria-label': '给这张曲绘打分' },
          ...RATINGS.map(([value, label]) => el('button', {
            type: 'button', 'data-rating': String(value), 'aria-pressed': String(Number(rating) === value),
            onclick: async () => { await onRate(value); if (!closed) paint(); },
          }, label))));
      }
      if (shown && curId && onSetCover) {
        const isCov = effCoverId === curId;
        main.push(link(isCov ? '取消封面' : '设为封面', async () => {
          const out = await onSetCover(isCov ? 0 : curId);
          if (out?.ok) remoteCoverId = Number(out.cover_image_id) || 0;
          if (!closed) paint();
        }));
      }
      const curItem = shown && curId
        ? drawnList.find((im) => Number(im.image_id) === curId)
        : null;
      const activeTaste = Array.isArray(curItem?.taste_tags) ? curItem.taste_tags : (Array.isArray(tasteTags) ? tasteTags : []);
      const activeDefects = Array.isArray(curItem?.defect_tags) ? curItem.defect_tags : (Array.isArray(defectTags) ? defectTags : []);
      const tagCount = activeTaste.length + activeDefects.length;
      if (shown && curId && onSaveTasteTags) {
        secondary.push(link(tagCount > 0 ? `标感觉 · ${tagCount}` : '标感觉', () => {
          tasteOpen = !tasteOpen;
          if (tasteOpen) repairOpen = false;
          paint();
        }, { 'aria-expanded': String(tasteOpen), 'data-taste': '1' }));
      }
      if (shown && curId && onRepair) {
        secondary.push(link('修补', () => {
          repairOpen = !repairOpen;
          if (repairOpen) tasteOpen = false;
          paint();
          if (repairOpen) repairInput.focus();
        }, { 'aria-expanded': String(repairOpen), 'data-repair': '1' }));
      }
      const source = shown && imageId
        ? drawnList.find((im) => Number(im.image_id) === Number(imageId))
        : null;
      if (source?.style_key && onInheritStyle) {
        const key = source.style_key;
        const label = new Map(latestCtx.stylesCatalog || []).get(key)
          || (Object.hasOwn(latestCtx.legacyStyleLabels || {}, key) && latestCtx.legacyStyleLabels[key]);
        if (label) main.push(link('沿用画风', () => onInheritStyle({ key, label })));
      }
      if (source?.style_key && onInheritStyle && latestCtx.onEnqueue && !source.archived && !source.reprise?.unavailable) {
        secondary.push(link('换个角度画 1 张', async e => {
          if (angleBusy) return;
          angleBusy = true;
          e.currentTarget.disabled = true;
          try { await latestCtx.onEnqueue({ angle: source }); }
          finally { angleBusy = false; if (!closed) paint(); }
        }, { disabled: angleBusy || null }));
      }
      const ideaCast = source?.idea_cast;
      const drawnNames = ideaCast ? Object.values(ideaCast).flat().filter(Boolean).join(' × ') : '';
      if (drawnNames && latestCtx.onReplayIdea) {
        secondary.push(link('用这组再演', () => latestCtx.onReplayIdea(source), { title: `本次抽到：${drawnNames}` }));
      }
      if ((drawnList.length > 0 || effArchivedCount > 0) && onOpenLightbox) main.push(link('大图', () => { closeSongMenu(); onOpenLightbox(); }));
      if (stageHasAnyArt && onHideArt) secondary.push(link('撤下', () => { onHideArt(); closeSongMenu(); }));
      main.push(link('更多', () => {
        moreOpen = !moreOpen;
        repairOpen = false; tasteOpen = false;
        paint();
      }, { 'aria-expanded': String(moreOpen), 'data-more': '1' }));
      let tasteBox = null;
      if (tasteOpen && shown && curId && onSaveTasteTags) {
        const flipTaste = async (tag) => {
          const next = activeTaste.includes(tag) ? activeTaste.filter((t) => t !== tag) : [...activeTaste, tag];
          await onSaveTasteTags(curId, { tasteTags: next });
          if (!closed) paint();
        };
        const flipDefect = async (tag) => {
          const next = activeDefects.includes(tag) ? activeDefects.filter((t) => t !== tag) : [...activeDefects, tag];
          await onSaveTasteTags(curId, { defectTags: next });
          if (!closed) paint();
        };
        tasteBox = el('div', { class: 'spm-see-taste', role: 'group', 'aria-label': '标感觉快标' },
          el('div', { class: 'spm-taste-row' },
            ...POSITIVE_TASTE_TAGS.map((tag) => el('button', {
              type: 'button',
              class: 'spm-taste-chip is-pos',
              'aria-pressed': String(activeTaste.includes(tag)),
              onclick: () => void flipTaste(tag),
            }, tag))),
          el('div', { class: 'spm-taste-row' },
            ...NEGATIVE_TASTE_TAGS.map((tag) => el('button', {
              type: 'button',
              class: 'spm-taste-chip is-neg',
              'aria-pressed': String(activeTaste.includes(tag)),
              onclick: () => void flipTaste(tag),
            }, tag)),
            ...DEFECT_QUICK_TAGS.map((tag) => el('button', {
              type: 'button',
              class: 'spm-taste-chip is-neg',
              'aria-pressed': String(activeDefects.includes(tag)),
              onclick: () => void flipDefect(tag),
            }, tag))), extraFeedback(activeTaste, flipTaste));
      }
      let repairBox = null;
      if (repairOpen && shown && curId && onRepair) {
        if (repairInputImage !== curId) {
          repairInputImage = curId;
          repairInput.value = repairDrafts.get(curId)?.value || '';
        }
        repairBox = el('div', { class: 'spm-see-repair', role: 'group', 'aria-label': '局部无痕修补' },
          el('div', { class: 'spm-see-repair-chips' },
            ...REPAIR_QUICK_CHIPS.map(([promptText, shortLabel]) => el('button', {
              type: 'button',
              class: 'spm-pop-link',
              disabled: repairBusy || null,
              onclick: () => {
                repairInput.value = promptText;
                rememberRepairDraft();
                repairInput.focus();
              },
            }, shortLabel))),
          el('div', { class: 'spm-see-repair-bar' },
            repairInput,
            el('button', {
              type: 'button',
              class: 'spm-art-go-btn is-compact',
              disabled: repairBusy || null,
              onclick: () => { void submitRepair(); },
            }, repairBusy ? '提交中…' : '修补')));
      }
      const more = moreOpen ? [
        ...secondary,
        workId && onOpenAtelier ? link('微调', () => { closeSongMenu(); onOpenAtelier(workId); }) : null,
        onOpenStarred ? link('画册', () => { closeSongMenu(); onOpenStarred(); }) : null,
        ruleSections.length ? link('默认规则', () => { rulesOpen = true; paint(); }, { 'data-rules': '1' }) : null,
        effArchivedCount > 0 && onOpenLightbox ? link(`已隐藏 ${effArchivedCount}`, () => { closeSongMenu(); onOpenLightbox(true); }) : null,
      ].filter(Boolean) : [];
      seeActsEl.replaceChildren(...[
        moreOpen && source?.form_label ? el('div', { class: 'spm-idea-readback' },
          [source.form_label, source.style_label].filter(Boolean).join(' · ')) : null,
        tasteBox,
        repairBox,
        more.length ? el('div', { class: 'spm-see-row' }, ...more) : null,
        drawnNames ? el('div', { class:'spm-idea-readback', title:drawnNames }, `本次抽到 · ${drawnNames}`) : null,
        el('div', { class: 'spm-see-row' }, ...main),
      ].filter(Boolean));
    }

    // 2) 跨歌暂留提示条 / 归档找回条
    if (!section && carryingPrevSong && drawnList.length === 0) {
      carryNoteEl.hidden = false;
      carryNoteEl.textContent = '本曲暂无曲绘 · 舞台暂留上一首，仍可 ‹ › 切图';
    } else if (!section && drawnList.length === 0 && effArchivedCount > 0) {
      carryNoteEl.hidden = false;
      carryNoteEl.replaceChildren(...[
        el('span', {}, `有 ${effArchivedCount} 张曲绘已隐藏`),
        onOpenLightbox ? el('button', {
          type: 'button', class: 'spm-pop-link',
          onclick: () => { closeSongMenu(); onOpenLightbox(); },
        }, '找回') : null,
      ].filter(Boolean));
    } else {
      carryNoteEl.hidden = true;
    }

    const songStories = Array.isArray(latestCtx.stories) ? latestCtx.stories : [];
    if (!section && songStories.length > 0 && latestCtx.onPlayStory) {
      storyShelfEl.hidden = false;
      const stSig = `${latestCtx.activeStoryId || 0}|${songStories.map((s) => `${s.id}:${s.status}:${s.ready_count}:${s.story_title}`).join(',')}`;
      if (storyShelfEl.dataset.sig !== stSig) {
        storyShelfEl.dataset.sig = stSig;
        storyShelfEl.replaceChildren(
          el('span', { class: 'spm-story-shelf-label' }, '连续故事'),
          ...songStories.slice(0, 4).map((stObj) => el('button', {
            type: 'button',
            class: `spm-pop-link${Number(latestCtx.activeStoryId) === Number(stObj.id) ? ' is-selected' : ''}`,
            'aria-pressed': String(Number(latestCtx.activeStoryId) === Number(stObj.id)),
            onclick: () => latestCtx.onPlayStory(stObj),
          }, `${stObj.story_title || '连续故事'} · ${stObj.ready_count ?? 0}/${stObj.scene_count}`)),
          latestCtx.onOpenStoryboard ? el('button', {
            type: 'button',
            class: 'spm-pop-link',
            onclick: () => latestCtx.onOpenStoryboard(songStories[0]),
          }, '故事板') : null,
        );
      }
    } else {
      storyShelfEl.hidden = true;
      delete storyShelfEl.dataset.sig;
    }

    // 3) 本曲缩略图横条（仅当图片 ID 列表变化时才重建 img 节点；点击选图仅原地切换边框）
    if (seeing && drawnList.length > 0) {
      thumbsWrapEl.hidden = false;
      const idsSig = drawnList.map((im) => `${im.image_id}:${im.thumb_url || im.url}:${im.width}x${im.height}`).join('|');
      if (idsSig !== lastThumbsSig) {
        lastThumbsSig = idsSig;
        thumbCardEls.clear();
        const cards = drawnList.map((im, idx) => {
          const iid = Number(im.image_id);
          const imgNode = el('img', {
            src: im.thumb_url || im.url,
            alt: im.label || `第 ${idx + 1} 张`,
            loading: 'lazy',
            decoding: 'async',
          });
          attachImgFallback(imgNode, im.url);
          const mainBtn = el('button', {
            type: 'button',
            class: 'spm-art-thumb-main',
            'aria-label': `${im.label || `第 ${idx + 1} 张`}（单击铺上舞台）`,
            onclick: async () => {
              if (onSelectImage) await onSelectImage(iid);
              if (!closed) paint();
            },
          }, imgNode);
          const badge = el('span', { class: 'spm-art-thumb-badge', hidden: true });
          const card = el('div', { class: 'spm-art-thumb-card' }, mainBtn, badge);
          if (im.width > 0 && im.height > 0) {
            card.style.setProperty('--art-ratio', String(im.width / im.height));
          }
          thumbCardEls.set(iid, { card, badge });
          return card;
        });
        const colsCls = drawnList.length <= 3 ? ' is-trio' : (drawnList.length >= 5 ? ' is-strip' : '');
        const gridNode = el('div', {
          class: `spm-art-drawn-grid${colsCls}`,
          role: 'group',
          'aria-label': '本曲已画曲绘（单击铺上舞台）',
        }, ...cards);
        thumbsWrapEl.replaceChildren(gridNode);
        if (drawnList.length >= 5) {
          requestAnimationFrame(() => {
            const activeCard = gridNode.querySelector('.spm-art-thumb-card.is-shown');
            activeCard?.scrollIntoView?.({ inline: 'nearest', block: 'nearest' });
          });
        }
      }
      syncThumbsSelection(drawnList, shown, imageId, effCoverId);
    } else {
      // 知道有图、还在取列表时先把这一条的位置占住，图到了不把下面的画风和角色往下顶
      thumbsWrapEl.hidden = !(Number(expectCount) > 0 && remoteImages === null && onLoadImages && canRedraw);
      if (lastThumbsSig) thumbsWrapEl.replaceChildren();
      lastThumbsSig = '';
    }

    if (!seeing) artQueue.update(liveQueue, recentError, onCancelQueueItem);

    // 5) 画风文字胶囊 + 画面预设 + 主角底牌 + 底部投单栏
    if (!seeing && latestCtx.onFetchPresets) ensurePresetsLoaded();
    if (!inheritedStyle) ensureStyleNodes();
    renderPresetPanel();
    syncCountControls();
  }

  popEl.addEventListener('focusout', () => {
    if (livePaintDirty) queueMicrotask(() => { if (livePaintDirty) queueLivePaint(); });
  });
  const placePopover = () => placeArtPopover(popEl, anchor, section === 'cast');
  paint();
  mountManagedMenu(popEl, anchor, {
    placeFn: placePopover,
    imeTracker: ime,
    onEscape: (e) => {
      if (isImeProtected(e, ime)) return 'pass';
      if (tasteOpen) { tasteOpen = false; paint(); return true; }
      if (repairOpen) { repairOpen = false; paint(); return true; }
      if (section === 'cast') {
        if (e.target === deckNameIn || e.target === deckUrlIn) { e.target.blur(); return true; }
        if (castSearch.value) { castSearch.value = ''; renderCastWall(); return true; }
        leaveCast();
        return true;
      }
      if (rulesOpen) { rulesOpen = false; paint(); return true; }
      if (section) { leaveSection(); return true; }
      if (moreOpen) { moreOpen = false; paint(); return true; }
      if (noteInput.value.trim() && !draftEscArmed) {
        draftEscArmed = true;
        if (document.activeElement === noteInput) noteInput.blur();
        else noteInput.focus({ preventScroll: true });
        return true;
      }
      return false;
    },
    onCleanup: () => {
      closed = true;
      if (livePaintFrame !== null) cancelAnimationFrame(livePaintFrame);
      livePaintFrame = null;
      ime.destroy();
      unsubLive?.();
      unsubLive = null;
    },
  });
  cancelVariation?.focus({ preventScroll: true });
}
