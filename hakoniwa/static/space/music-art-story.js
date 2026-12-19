// 箱庭曲绘 · 生成式音乐叙事（前端播放轨、分叉/重画、无边框故事板）

import { api, el, post, toast } from '../lib.js';
import { spIcon } from './space-icons.js';

export const STORY_MODES = [
  ['auto', '智能适配'],
  ['film', '短篇电影'],
  ['comic4', '四格漫画'],
  ['montage', '梦境蒙太奇'],
];

export const STORY_DIALOGUE_MODES = [
  ['none', '纯画面'],
  ['minimal', '极简气泡'],
];

export async function fetchSongStories(songId, { orientation = '', getFn = api } = {}) {
  if (!songId) return [];
  const qs = new URLSearchParams({ song_id: String(songId) });
  if (orientation) qs.set('orientation', String(orientation));
  const res = await getFn(`/api/music/song-art/stories?${qs.toString()}`);
  if (!Array.isArray(res?.stories)) throw new Error('故事进度暂时读不到');
  return res.stories;
}

export async function createSongStory(payload, { postFn = post } = {}) {
  const res = await postFn('/api/music/song-art/stories', payload);
  if (!res || res.ok === false || !res.story) {
    throw new Error(res?.error || '连续故事没排上');
  }
  return res.story;
}

export async function branchSongStory(storyId, { fromScene, note = '', postFn = post } = {}) {
  const res = await postFn(`/api/music/song-art/stories/${storyId}/branch`, {
    from_scene: Number(fromScene),
    note: String(note || ''),
  });
  if (!res || res.ok === false || !res.story) {
    throw new Error(res?.error || '没能分叉出新分支');
  }
  return res.story;
}

export async function redrawStoryScene(storyId, sceneNo, { note = '', postFn = post } = {}) {
  const res = await postFn(`/api/music/song-art/stories/${storyId}/scenes/${sceneNo}/redraw`, {
    note: String(note || ''),
  });
  if (!res || res.ok === false || !res.story) {
    throw new Error(res?.error || '这一幕重画没排上');
  }
  return res.story;
}

export async function deleteSongStory(storyId, { apiFn = api } = {}) {
  const res = await apiFn(`/api/music/song-art/stories/${storyId}`, { method: 'DELETE' });
  if (!res || res.ok === false) {
    throw new Error(res?.error || '没删掉这个故事');
  }
  return true;
}

export function formatStoryMs(ms) {
  const sec = Math.max(0, Math.round((Number(ms) || 0) / 1000));
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return `${m}:${String(s).padStart(2, '0')}`;
}

const BOARD_ORDER_PREFIX = 'hk.story.board.order.v1.';

/** 本地优先分镜拼贴排序：第 1 幕首幕锚点永远钉在首位，其余幕按浏览器本地偏好排列，不写后端不重画。 */
export function applyLocalBoardOrder(scenes, savedOrder) {
  const list = Array.isArray(scenes) ? scenes.slice() : [];
  if (list.length <= 2 || !Array.isArray(savedOrder) || !savedOrder.length) return list;
  const anchor = list.find((s) => Number(s?.scene_no) === 1) || list[0];
  const anchorNo = Number(anchor?.scene_no);
  const restByNo = new Map();
  for (const s of list) {
    const no = Number(s?.scene_no);
    if (no !== anchorNo) restByNo.set(no, s);
  }
  const ordered = [anchor];
  for (const raw of savedOrder) {
    const no = Number(raw);
    if (restByNo.has(no)) {
      ordered.push(restByNo.get(no));
      restByNo.delete(no);
    }
  }
  for (const leftover of restByNo.values()) ordered.push(leftover);
  return ordered;
}

/** 将非首幕分镜拖到另一非首幕位置（首幕锚点不可移出首位，也不可被覆盖）。 */
export function moveBoardScene(scenes, fromSceneNo, targetSceneNo) {
  const list = Array.isArray(scenes) ? scenes.slice() : [];
  const fromNo = Number(fromSceneNo);
  const toNo = Number(targetSceneNo);
  if (!fromNo || !toNo || fromNo === toNo || fromNo === 1 || toNo === 1) return list;
  const fromIdx = list.findIndex((s) => Number(s?.scene_no) === fromNo);
  const toIdx = list.findIndex((s) => Number(s?.scene_no) === toNo);
  if (fromIdx <= 0 || toIdx <= 0) return list;
  const [picked] = list.splice(fromIdx, 1);
  list.splice(toIdx, 0, picked);
  return list;
}

function readSavedBoardOrder(storyId) {
  if (!storyId || typeof localStorage === 'undefined') return null;
  try {
    const raw = localStorage.getItem(`${BOARD_ORDER_PREFIX}${storyId}`);
    if (!raw) return null;
    const arr = JSON.parse(raw);
    return Array.isArray(arr) ? arr.map(Number).filter((n) => Number.isFinite(n) && n > 1) : null;
  } catch { return null; }
}

function writeSavedBoardOrder(storyId, orderedScenes) {
  if (!storyId || typeof localStorage === 'undefined') return;
  try {
    const nos = (orderedScenes || []).map((s) => Number(s?.scene_no)).filter((n) => Number.isFinite(n) && n > 1);
    const isNatural = nos.every((n, idx) => idx === 0 || n > nos[idx - 1]);
    if (isNatural) localStorage.removeItem(`${BOARD_ORDER_PREFIX}${storyId}`);
    else localStorage.setItem(`${BOARD_ORDER_PREFIX}${storyId}`, JSON.stringify(nos));
  } catch { /* ignore quota */ }
}

function clearSavedBoardOrder(storyId) {
  if (!storyId || typeof localStorage === 'undefined') return;
  try { localStorage.removeItem(`${BOARD_ORDER_PREFIX}${storyId}`); } catch { /* ignore */ }
}

export function pickStoryFrameForTime(story, _timeMs = 0, preferredSceneNo = 0) {
  const scenes = Array.isArray(story?.scenes) ? story.scenes : [];
  if (!scenes.length) return { targetScene: null, displayScene: null, nextReadyUrl: '' };
  let targetIdx = 0;
  if (preferredSceneNo > 0) {
    const hit = scenes.findIndex((s) => Number(s.scene_no) === Number(preferredSceneNo));
    if (hit >= 0) targetIdx = hit;
  } else {
    const firstReady = scenes.findIndex((s) => s.status === 'ready' && s.url);
    if (firstReady >= 0) targetIdx = firstReady;
  }
  const target = scenes[targetIdx];
  let display = target.status === 'ready' && target.url ? target : null;
  if (!display) {
    for (let i = targetIdx - 1; i >= 0; i--) {
      if (scenes[i].status === 'ready' && scenes[i].url) { display = scenes[i]; break; }
    }
  }
  if (!display) {
    display = scenes.find((s) => s.status === 'ready' && s.url) || null;
  }
  let nextReadyUrl = '';
  for (let i = targetIdx + 1; i < scenes.length; i++) {
    if (scenes[i].status === 'ready' && scenes[i].url) { nextReadyUrl = scenes[i].url; break; }
  }
  return { targetScene: target, displayScene: display, nextReadyUrl };
}

function storyStatusHint(story) {
  if (!story) return '';
  if (story.status === 'planning') return '导演构思中…';
  const ready = story.ready_count ?? (story.scenes || []).filter((s) => s.status === 'ready').length;
  const total = story.scene_count || (story.scenes || []).length || 6;
  if (story.status === 'anchoring') return `确立首幕锚点 0/${total}`;
  if (story.status === 'generating') return `连画中 ${ready}/${total}`;
  if (story.status === 'failed') return story.error || '创作未完成';
  if (story.status === 'partial') return `部分完成 ${ready}/${total}`;
  return '';
}

export function createStoryPlayer({
  resolveOrient = () => 'landscape',
  onShowFrame = () => {},
  onExitStory = () => {},
  onSeek = () => {},
  onStoriesChanged = () => {},
  onSuggestIdeaNote = null,
} = {}) {
  let currentSongId = '';
  let stories = [];
  let activeStoryId = 0;
  let mvOpen = false;
  let lastProgressMs = 0;
  let lastShownUrl = '';
  let manualPinUntil = 0;
  let manualPinSceneNo = 0;
  let inlineMode = '';   // '' | 'branch' | 'redraw'
  let inlineSceneNo = 0;
  let inlineBusy = false;
  let retryBusy = false;
  let draftRevision = 0;
  let disposed = false;
  let fetchSeq = 0, songVisit = 0, viewRevision = 0, inlineRevision = 0;
  let comicStripView = false;
  let arrangingBoard = false;
  let deleteConfirmId = 0;
  const deletingStories = new Set();
  const preloaded = new Set();

  // 舞台底层悬浮叙事轨（保持稳定 DOM 避免打断输入焦点）
  const segsEl = el('div', { class: 'hk-story-segs', role: 'tablist', 'aria-label': '故事幕次进度' });
  const titleBadge = el('span', { class: 'hk-story-title' });
  const captionText = el('span', { class: 'hk-story-caption-txt' });
  const statusTag = el('span', { class: 'hk-story-status', hidden: true });
  const btnBranch = el('button', { type: 'button', class: 'hk-story-act', onclick: () => toggleInline('branch') }, '从此幕分叉');
  const btnRedraw = el('button', { type: 'button', class: 'hk-story-act', onclick: () => toggleInline('redraw') }, '重画此幕');
  const btnRetry = el('button', { type: 'button', class: 'hk-story-act is-retry', hidden: true, onclick: () => void retryFailedStory() }, '重试生成');
  const btnBoard = el('button', { type: 'button', class: 'hk-story-act', onclick: () => openStoryboard() }, '故事板');
  const btnExit = el('button', { type: 'button', class: 'hk-story-act is-exit', 'aria-label': '退出故事模式', onclick: () => stop() },
    spIcon('close'), el('span', {}, '退出'));

  const inlineInput = el('input', {
    type: 'text',
    class: 'hk-story-inline-input',
    maxlength: '180',
    placeholder: '',
    oninput: () => { draftRevision += 1; },
    oncompositionstart: () => { draftRevision += 1; },
  });
  const inlineIdea = onSuggestIdeaNote ? el('button', {
    type: 'button',
    class: 'hk-story-inline-cancel',
    title: '从曲绘灵感引擎摇一条跨作角色/画风导演指令填入',
    onclick: () => {
      if (inlineBusy) return;
      const st = activeStory();
      const sc = (st?.scenes || []).find((x) => Number(x.scene_no) === Number(inlineSceneNo)) || currentScenePair().targetScene;
      const note = onSuggestIdeaNote(sc, inlineMode || 'branch');
      if (note) {
        inlineInput.value = String(note).slice(0, 180);
        inlineInput.focus({ preventScroll: true });
      }
    },
  }, '摇灵感') : null;
  const inlineSubmit = el('button', { type: 'button', class: 'hk-story-inline-go', onclick: () => void submitInline() }, '确定');
  const inlineCancel = el('button', { type: 'button', class: 'hk-story-inline-cancel', onclick: () => closeInline() }, '取消');
  const inlineRow = el('div', { class: 'hk-story-inline', hidden: true }, inlineInput, inlineIdea, inlineSubmit, inlineCancel);

  const barEl = el('aside', { class: 'hk-story-bar', 'aria-label': '生成式故事进度轨', hidden: true },
    el('div', { class: 'hk-story-top' },
      el('div', { class: 'hk-story-meta' }, titleBadge, captionText, statusTag),
      el('div', { class: 'hk-story-acts' }, btnRetry, btnBranch, btnRedraw, btnBoard, btnExit)),
    segsEl,
    inlineRow);

  // 无边框原生 <dialog> 故事板阅读器
  const dlgHeadTitle = el('strong', { class: 'hk-sb-title' });
  const dlgHeadMeta = el('span', { class: 'hk-sb-meta' });
  const dlgBranches = el('div', { class: 'hk-sb-branches', hidden: true });
  const dlgComicToggle = el('button', {
    type: 'button', class: 'hk-sb-pill', hidden: true,
    onclick: () => { comicStripView = !comicStripView; renderDialog(); },
  }, '四格连读');
  const dlgOrderHint = el('p', { class: 'hk-sb-order-hint', role: 'status', hidden: true });
  const boardOrderHint = '仅调整这台设备的拼贴，首幕固定，不影响随歌播放。';
  const dlgOrderToggle = el('button', {
    type: 'button', class: 'hk-sb-pill', hidden: true, 'aria-pressed': 'false',
    onclick: () => {
      arrangingBoard = !arrangingBoard;
      dlgOrderHint.textContent = boardOrderHint;
      renderDialog();
    },
  }, '调整拼贴');
  const dlgResetOrderBtn = el('button', {
    type: 'button', class: 'hk-sb-pill', hidden: true,
    onclick: () => {
      const st = activeStory();
      if (!st) return;
      clearSavedBoardOrder(st.id);
      toast('已恢复导演原序');
      dlgOrderHint.textContent = boardOrderHint;
      renderDialog();
      (dlgOrderToggle.hidden ? dlgCloseBtn : dlgOrderToggle).focus({ preventScroll: true });
    },
  }, '恢复原序');
  const dlgDeleteBtn = el('button', {
    type: 'button', class: 'hk-sb-pill is-danger',
    onclick: () => void handleDeleteStory(),
  }, '删除');
  const dlgCloseBtn = el('button', {
    type: 'button', class: 'hk-sb-pill', 'aria-label': '关闭故事板',
    onclick: () => dialog.close(),
  }, '关闭');
  const dlgGrid = el('div', { class: 'hk-sb-grid' });
  const dlgLogline = el('p', { class: 'hk-sb-logline' });
  const dialog = el('dialog', { class: 'hk-story-board', 'aria-label': '连续故事分镜板' },
    el('div', { class: 'hk-sb-head' },
      el('div', { class: 'hk-sb-head-main' }, dlgHeadTitle, dlgHeadMeta),
      el('div', { class: 'hk-sb-head-acts' }, dlgOrderToggle, dlgResetOrderBtn, dlgComicToggle, dlgDeleteBtn, dlgCloseBtn)),
    dlgLogline,
    dlgBranches,
    dlgOrderHint,
    dlgGrid);
  dialog.addEventListener('click', (e) => { if (e.target === dialog) dialog.close(); });
  dialog.addEventListener('close', () => { deleteConfirmId = 0; arrangingBoard = false; });

  const activeStory = () => stories.find((s) => Number(s.id) === Number(activeStoryId)) || null;

  const preloadUrl = (url) => {
    if (!url || preloaded.has(url) || typeof Image !== 'function') return;
    preloaded.add(url);
    const img = new Image();
    img.src = url;
  };

  function currentScenePair() {
    const story = activeStory();
    if (!story) return { targetScene: null, displayScene: null, nextReadyUrl: '' };
    return pickStoryFrameForTime(story, 0, manualPinSceneNo);
  }

  function applyStageVisual(pair = currentScenePair()) {
    const story = activeStory();
    if (!story || mvOpen || disposed) return;
    const { displayScene, nextReadyUrl } = pair;
    if (nextReadyUrl) preloadUrl(nextReadyUrl);
    if (displayScene?.url && displayScene.url !== lastShownUrl) {
      lastShownUrl = displayScene.url;
      barEl.closest('.hk-space-root')?.setAttribute('data-story-transition', displayScene.transition || 'dissolve');
      onShowFrame(displayScene.url, displayScene.transition || 'dissolve');
    }
  }

  let lastSegSig = '', lastCurNo = 0, lastSegStoryId = 0;
  function renderBar(pair = currentScenePair()) {
    const story = activeStory();
    const visible = Boolean(story) && !mvOpen;
    barEl.hidden = !visible;
    if (!visible) { lastCurNo = 0; return; }

    const { targetScene } = pair;
    const curNo = Number(targetScene?.scene_no || 1);
    const total = Number(story.scene_count || (story.scenes || []).length || 1);
    titleBadge.textContent = `《${story.story_title || '连续故事'}》`;
    captionText.textContent = targetScene
      ? `${curNo}/${total} · ${targetScene.summary || ''}`
      : (story.logline || story.narrative_label || '');

    const stHint = pollFailures && isWorkingStory(story) ? '暂未核对到进度，稍后重试' : storyStatusHint(story);
    statusTag.hidden = !stHint;
    if (stHint) statusTag.textContent = stHint;

    const rawScenes = Array.isArray(story.scenes) ? story.scenes : [];
    const isEmptyFailed = story.status === 'failed' && rawScenes.length === 0;
    const placeholderStatus = isEmptyFailed ? 'failed' : 'pending';
    const scenes = rawScenes.length
      ? rawScenes
      : Array.from({ length: total }, (_, idx) => ({ scene_no: idx + 1, start_ms: idx * 30000, end_ms: (idx + 1) * 30000, status: placeholderStatus, summary: '' }));

    const curSceneReady = Boolean(targetScene && targetScene.status === 'ready' && targetScene.url);
    btnRetry.hidden = !isEmptyFailed;
    btnRetry.disabled = retryBusy;
    btnRetry.textContent = retryBusy ? '重试中…' : '重试生成';
    btnBranch.hidden = isEmptyFailed || !(curSceneReady && curNo < scenes.length);
    btnBranch.setAttribute('aria-expanded', String(inlineMode === 'branch'));
    btnRedraw.hidden = isEmptyFailed || !(targetScene && rawScenes.length > 0 && story.status !== 'planning' && !(story.status === 'anchoring' && curNo > 1));
    btnRedraw.setAttribute('aria-expanded', String(inlineMode === 'redraw'));

    const segSig = JSON.stringify([story.id, isEmptyFailed, scenes.map(s => [s.scene_no, s.status, s.summary])]);
    if (segSig !== lastSegSig) {
      const focusedNo = story.id === lastSegStoryId && segsEl.contains(document.activeElement)
        ? document.activeElement.dataset.sceneNo : null;
      lastSegSig = segSig;
      lastSegStoryId = story.id;
      segsEl.replaceChildren(...scenes.map((sc) => {
        const no = Number(sc.scene_no);
        const isAct = !isEmptyFailed && no === curNo;
        const fallbackLabel = sc.status === 'failed' ? '未生成' : '生成中';
        const btn = el('button', {
          type: 'button',
          role: 'tab',
          class: `hk-story-seg is-${sc.status || 'pending'}${isAct ? ' is-active' : ''}`,
          style: 'flex-grow:1',
          disabled: isEmptyFailed,
          'aria-selected': String(isAct),
          'data-scene-no': no,
          'aria-current': isAct ? 'step' : null,
          'aria-label': `第 ${no} 幕：${sc.summary || fallbackLabel}`,
          title: `第 ${no} 幕${sc.summary ? ` · ${sc.summary}` : (isEmptyFailed ? ' · 未生成' : '')}`,
          onclick: () => { if (!isEmptyFailed) jumpToScene(sc); },
        }, el('span', { class: 'hk-story-seg-fill' }));
        return btn;
      }));
      if (focusedNo) Array.from(segsEl.children).find(b => b.dataset.sceneNo === focusedNo)?.focus({ preventScroll: true });
    } else if (curNo !== lastCurNo) {
      for (const btn of segsEl.children) {
        const selected = !isEmptyFailed && Number(btn.dataset.sceneNo) === curNo;
        btn.classList.toggle('is-active', selected);
        btn.setAttribute('aria-selected', String(selected));
        if (selected) btn.setAttribute('aria-current', 'step');
        else btn.removeAttribute('aria-current');
      }
    }
    lastCurNo = curNo;

    inlineRow.hidden = !inlineMode;
    if (inlineMode) {
      inlineInput.placeholder = inlineMode === 'branch'
        ? `从第 ${inlineSceneNo} 幕分叉：想换个什么走向？（可空）`
        : `重画第 ${inlineSceneNo} 幕：微调要求？（可空）`;
      inlineSubmit.disabled = inlineBusy;
      if (inlineIdea) inlineIdea.disabled = inlineBusy;
      inlineSubmit.textContent = inlineBusy ? '提交中…' : (inlineMode === 'branch' ? '开始分叉' : '重画此幕');
    }
  }

  function jumpToScene(sc) {
    if (!sc) return;
    manualPinSceneNo = Number(sc.scene_no);
    applyStageVisual();
    renderBar();
  }

  function toggleInline(mode) {
    const story = activeStory();
    if (!story) return;
    const { targetScene } = currentScenePair();
    const no = Number(targetScene?.scene_no || 1);
    if (inlineMode === mode) { closeInline(); return; }
    inlineRevision += 1;
    inlineBusy = false;
    inlineMode = mode;
    inlineSceneNo = no;
    inlineInput.value = '';
    renderBar();
    inlineInput.focus({ preventScroll: true });
  }

  function clearInline() {
    inlineRevision += 1;
    inlineBusy = false;
    inlineMode = '';
    inlineSceneNo = 0;
    inlineInput.value = '';
  }

  function closeInline() {
    clearInline();
    renderBar();
  }

  async function submitInline() {
    const story = activeStory();
    if (!story || !inlineMode || inlineBusy) return;
    const note = inlineInput.value.trim();
    const mode = inlineMode;
    const draft = draftRevision;
    const no = inlineSceneNo || 1;
    const song = currentSongId, visit = songVisit, view = viewRevision, form = inlineRevision;
    const inSong = () => !disposed && visit === songVisit;
    const canApply = () => {
      if (inSong()) return true;
      // If we came back to this song, refresh its list without activating the old action.
      if (!disposed && song && song === currentSongId) void refreshStories(song);
      return false;
    };
    const ownsForm = () => inSong() && view === viewRevision && form === inlineRevision;
    // Receipt still belongs in the story list, but editing again reserves the current view and draft.
    const ownsDraft = () => ownsForm() && draft === draftRevision;
    inlineBusy = true;
    renderBar();
    try {
      if (mode === 'branch') {
        const next = await branchSongStory(story.id, { fromScene: no, note });
        if (!canApply()) return;
        fetchSeq += 1; // Do not let an older list response erase the acknowledged branch.
        stories = [next, ...stories.filter((s) => Number(s.id) !== Number(next.id))];
        if (ownsDraft()) {
          activeStoryId = Number(next.id);
          lastShownUrl = '';
          applyStageVisual();
          toast(`已从第 ${no} 幕开启平行分支`);
        } else if (ownsForm()) {
          toast('分支已加入故事列表，当前备注已保留');
        }
      } else {
        const updated = await redrawStoryScene(story.id, no, { note });
        if (!canApply()) return;
        fetchSeq += 1;
        stories = stories.map((s) => (Number(s.id) === Number(updated.id) ? updated : s));
        if (ownsForm()) toast(`第 ${no} 幕已加入重画队列`);
      }
      onStoriesChanged(stories);
      if (ownsDraft()) closeInline();
      else renderBar();
      schedulePoll();
    } catch (err) {
      if (ownsForm()) toast(err?.message || '操作失败，请重试', 'error');
    } finally {
      if (ownsForm()) {
        inlineBusy = false;
        renderBar();
      }
    }
  }

  inlineInput.addEventListener('keydown', (e) => {
    e.stopPropagation();
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === 'Escape') { e.preventDefault(); closeInline(); }
    else if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); void submitInline(); }
  });

  let branchSignature = '', gridSignature = '';
  function renderDialog() {
    const story = activeStory();
    if (!story) return;
    dialog.dataset.orientation = story.orientation === 'portrait' ? 'portrait' : 'landscape';
    dlgHeadTitle.textContent = `《${story.story_title || '连续故事'}》`;
    dlgHeadMeta.textContent = `${story.narrative_label || story.narrative_mode} · ${story.ready_count ?? 0}/${story.scene_count} 幕`;
    dlgLogline.textContent = story.logline || '';
    dlgLogline.hidden = !story.logline;
    const removing = deletingStories.has(Number(story.id));
    dlgDeleteBtn.disabled = removing;
    dlgDeleteBtn.textContent = removing ? '删除中…' : (deleteConfirmId === Number(story.id) ? '再点一次确认删除' : '删除');

    const isComic = story.narrative_mode === 'comic4';
    dlgComicToggle.hidden = !isComic;
    dlgComicToggle.setAttribute('aria-pressed', String(comicStripView));
    dlgComicToggle.textContent = comicStripView ? '网格预览' : '四格连读';
    dlgGrid.classList.toggle('is-comic-strip', Boolean(isComic && comicStripView));

    const branchName = (st) => `${st.story_title || '故事'} · ${st.branch_from_scene ? `分支@${st.branch_from_scene}幕` : '主线'}`;
    const branchSig = JSON.stringify([story.id, stories.map(st => [st.id, branchName(st)])]);
    const focusedBranch = dlgBranches.contains(document.activeElement) ? document.activeElement.dataset.storyBranch : '';
    if (branchSig !== branchSignature) {
      branchSignature = branchSig;
      dlgBranches.hidden = stories.length <= 1;
      if (stories.length > 1) {
        dlgBranches.replaceChildren(
          el('span', { class: 'hk-sb-branches-label' }, '故事线'),
          ...stories.map((st) => {
            const isCur = Number(st.id) === Number(story.id);
            return el('button', {
              type: 'button',
              class: `hk-sb-pill${isCur ? ' is-active' : ''}`,
              'aria-pressed': String(isCur),
              'data-story-branch': String(st.id),
              onclick: () => { playStory(Number(st.id)); dlgOrderHint.textContent = boardOrderHint; renderDialog(); },
            }, branchName(st));
          }),
        );
      } else {
        dlgBranches.replaceChildren();
      }
      if (focusedBranch) {
        const target = dlgBranches.querySelector(`[data-story-branch="${CSS.escape(focusedBranch)}"]`) || dlgCloseBtn;
        target.focus({ preventScroll: true });
      }
    }

    const { targetScene } = currentScenePair();
    const curNo = Number(targetScene?.scene_no || 0);
    const rawScenes = Array.isArray(story.scenes) ? story.scenes : [];
    const savedOrder = readSavedBoardOrder(story.id);
    const scenes = applyLocalBoardOrder(rawScenes, savedOrder);
    const hasCustomOrder = Boolean(savedOrder && savedOrder.length && scenes.some((s, idx) => Number(s.scene_no) !== Number(rawScenes[idx]?.scene_no)));
    dlgResetOrderBtn.hidden = !hasCustomOrder;
    dlgOrderToggle.hidden = scenes.length <= 2;
    if (dlgOrderToggle.hidden) arrangingBoard = false;
    dlgOrderToggle.setAttribute('aria-pressed', String(arrangingBoard));
    dlgOrderHint.hidden = !arrangingBoard;
    dlgDeleteBtn.hidden = arrangingBoard;
    const gridSig = JSON.stringify([story.id, story.status, story.error || '', retryBusy, curNo, arrangingBoard,
      scenes.map(sc => [sc.scene_no, sc.status, sc.start_ms, sc.end_ms, sc.url, sc.thumb_url, sc.summary, sc.shot_type, sc.dialogue_bubble])]);
    if (gridSig === gridSignature) return;
    gridSignature = gridSig;
    if (story.status === 'failed' && scenes.length === 0) {
      dlgGrid.replaceChildren(el('div', { class: 'hk-sb-failed' },
        el('p', { class: 'hk-sb-failed-msg' }, story.error || '连续故事生成未完成，可重新生成。'),
        el('button', {
          type: 'button',
          class: 'hk-sb-pill is-active',
          disabled: retryBusy,
          onclick: () => void retryFailedStory(story, { fromDialog: true }),
        }, retryBusy ? '重试中…' : '重试生成'),
      ));
      return;
    }
    const focused = document.activeElement;
    const focusedAction = dlgGrid.contains(focused) ? focused.dataset.boardAction : '';
    const actionScene = focusedAction ? focused.closest('[data-scene-no]')?.dataset.sceneNo : '';
    const moveDirection = dlgGrid.contains(focused) ? focused.dataset.boardMove : '';
    const moveScene = moveDirection ? focused.closest('[data-scene-no]')?.dataset.sceneNo : '';
    let draggingNo = 0;

    dlgGrid.replaceChildren(...scenes.map((sc, index) => {
      const no = Number(sc.scene_no);
      const isAnchor = no === 1;
      const isCur = no === curNo;
      const canReorder = !isAnchor && scenes.length > 2;
      const thumb = sc.thumb_url || sc.url
        ? el('img', { src: sc.url || sc.thumb_url, alt: `第 ${no} 幕：${sc.summary}`, loading: 'lazy', draggable: 'false' })
        : el('div', { class: 'hk-sb-placeholder' }, sc.status === 'failed' ? '绘制失败' : '绘制中…');
      const bubble = sc.dialogue_bubble ? el('span', { class: 'hk-sb-bubble' }, sc.dialogue_bubble) : null;
      const card = el('article', {
        class: `hk-sb-card is-${sc.status || 'pending'}${isCur ? ' is-active' : ''}${isAnchor ? ' is-anchor' : ''}`,
        'data-scene-no': String(no),
        draggable: canReorder ? 'true' : 'false',
        title: isAnchor ? '第 1 幕首幕锚点（钉住不移）' : (canReorder ? '拖拽可本地重排拼贴顺序，不影响后端原幕' : ''),
        onclick: () => {
          if (!arrangingBoard && sc.status === 'ready' && sc.url) { jumpToScene(sc); dialog.close(); }
        },
      },
      el('div', { class: 'hk-sb-media' },
        thumb,
        el('span', { class: `hk-sb-num num${isAnchor ? ' is-anchor' : ''}` }, isAnchor ? '第 1 幕 · 锚点' : `第 ${no} 幕`),
        bubble),
      el('div', { class: 'hk-sb-body' },
        sc.shot_type ? el('div', { class: 'hk-sb-time num' }, sc.shot_type) : null,
        el('div', { class: 'hk-sb-sum' }, sc.summary || `第 ${no} 幕`),
        arrangingBoard ? (canReorder ? el('div', { class: 'hk-sb-acts hk-sb-order-acts' },
          ...[-1, 1].map((shift) => {
            const toIndex = index + shift;
            const label = shift === -1 ? '前移' : '后移';
            const enabled = toIndex > 0 && toIndex < scenes.length;
            return el('button', {
              type: 'button', class: 'hk-sb-pill', disabled: !enabled,
              'aria-label': `第 ${no} 幕${label}`, 'data-board-move': String(shift),
              onclick: (e) => {
                e.stopPropagation();
                if (!enabled) return;
                const next = moveBoardScene(scenes, no, scenes[toIndex].scene_no);
                writeSavedBoardOrder(story.id, next);
                dlgOrderHint.textContent = `第 ${no} 幕现在排第 ${toIndex + 1} 张。 ${boardOrderHint}`;
                renderDialog();
                // 能放下就让刚挪的整幕继续可见；超高竖图至少保住操作条。
                const moved = dlgGrid.querySelector(`[data-scene-no="${no}"]`);
                const anchor = moved?.offsetHeight <= dlgGrid.clientHeight ? moved : moved?.querySelector('.hk-sb-order-acts');
                anchor?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
              },
            }, label);
          })) : null) : el('div', { class: 'hk-sb-acts' },
          sc.status === 'ready' && no < rawScenes.length ? el('button', {
            type: 'button', class: 'hk-sb-mini',
            'data-board-action': 'branch',
            onclick: (e) => { e.stopPropagation(); dialog.close(); manualPinSceneNo = no; toggleInline('branch'); },
          }, '从此幕分叉') : null,
          story.status !== 'planning' && !(story.status === 'anchoring' && no > 1) ? el('button', {
            type: 'button', class: 'hk-sb-mini',
            'data-board-action': 'redraw',
            onclick: (e) => { e.stopPropagation(); dialog.close(); manualPinSceneNo = no; toggleInline('redraw'); },
          }, sc.status === 'failed' ? '重试此幕' : '重画') : null)));

      if (canReorder) {
        card.addEventListener('dragstart', (ev) => {
          draggingNo = no;
          card.classList.add('is-dragging');
          ev.dataTransfer?.setData('text/plain', String(no));
          if (ev.dataTransfer) ev.dataTransfer.effectAllowed = 'move';
        });
        card.addEventListener('dragend', () => {
          draggingNo = 0;
          card.classList.remove('is-dragging');
          for (const n of dlgGrid.querySelectorAll('.is-drop-target')) n.classList.remove('is-drop-target');
        });
        card.addEventListener('dragover', (ev) => {
          if (!draggingNo || draggingNo === no) return;
          ev.preventDefault();
          card.classList.add('is-drop-target');
        });
        card.addEventListener('dragleave', () => card.classList.remove('is-drop-target'));
        card.addEventListener('drop', (ev) => {
          ev.preventDefault();
          card.classList.remove('is-drop-target');
          const srcNo = draggingNo || Number(ev.dataTransfer?.getData('text/plain') || 0);
          if (!srcNo || srcNo === no || srcNo === 1) return;
          const nextOrder = moveBoardScene(scenes, srcNo, no);
          writeSavedBoardOrder(story.id, nextOrder);
          renderDialog();
        });
      }
      return card;
    }));
    if (moveScene) {
      const row = dlgGrid.querySelector(`[data-scene-no="${CSS.escape(moveScene)}"]`);
      const target = row?.querySelector(`[data-board-move="${moveDirection}"]:not(:disabled)`)
        || row?.querySelector('[data-board-move]:not(:disabled)')
        || (dlgOrderToggle.hidden ? dlgCloseBtn : dlgOrderToggle);
      target.focus({ preventScroll: true });
    } else if (actionScene) {
      const row = dlgGrid.querySelector(`[data-scene-no="${CSS.escape(actionScene)}"]`);
      const target = row?.querySelector(`[data-board-action="${CSS.escape(focusedAction)}"]`)
        || row?.querySelector('[data-board-action]') || dlgCloseBtn;
      target.focus({ preventScroll: true });
    }
  }

  function openStoryboard(storyOpt = null) {
    if (storyOpt) playStory(storyOpt);
    if (!activeStory()) return;
    if (!dialog.isConnected) document.body.append(dialog);
    renderDialog();
    if (!dialog.open) {
      dialog.showModal();
      dlgCloseBtn.focus({ preventScroll: true });
    }
  }

  async function handleDeleteStory() {
    const story = activeStory();
    const id = Number(story?.id);
    if (!id || deletingStories.has(id)) return;
    if (deleteConfirmId !== id) {
      deleteConfirmId = id;
      renderDialog();
      return;
    }
    const song = currentSongId, visit = songVisit, view = viewRevision;
    const ownsView = () => !disposed && visit === songVisit && view === viewRevision;
    deleteConfirmId = 0;
    deletingStories.add(id);
    renderDialog();
    try {
      await deleteSongStory(id);
      if (disposed || currentSongId !== song) return;
      const showReceipt = ownsView();
      fetchSeq += 1;
      stories = stories.filter((s) => Number(s.id) !== id);
      onStoriesChanged(stories);
      if (activeStoryId === id) {
        if (dialog.open) dialog.close();
        stop();
      } else if (dialog.open) {
        renderDialog();
      }
      schedulePoll();
      if (showReceipt) toast('故事已删除');
    } catch (err) {
      if (ownsView()) toast(err?.message || '删除失败', 'error');
    } finally {
      deletingStories.delete(id);
      if (!disposed && dialog.open && activeStoryId === id) renderDialog();
    }
  }

  let pollTimer = 0, pollFailures = 0;
  const isWorkingStory = (story) => ['planning', 'anchoring', 'generating'].includes(story?.status);
  function schedulePoll() {
    clearTimeout(pollTimer);
    if (disposed || !currentSongId) return;
    // 初次列表未读到时尚无记录可判断，补一次核对；空列表不启动持续轮询。
    if (!stories.some(isWorkingStory) && pollFailures !== 1) return;
    const delay = Math.min(30_000, 4000 * 2 ** pollFailures);
    pollTimer = setTimeout(() => { if (!disposed && currentSongId) void refreshStories(currentSongId); }, delay);
  }

  async function refreshStories(songId) {
    const seq = ++fetchSeq;
    try {
      const list = await fetchSongStories(songId, { orientation: resolveOrient() });
      if (disposed || seq !== fetchSeq || String(songId) !== String(currentSongId)) return;
      pollFailures = 0;
      stories = list;
      if (activeStoryId && !list.some((s) => Number(s.id) === Number(activeStoryId))) {
        activeStoryId = 0;
        lastShownUrl = '';
      }
      onStoriesChanged(stories);
      applyStageVisual();
      renderBar();
      if (dialog.open) renderDialog();
      schedulePoll();
    } catch {
      if (disposed || seq !== fetchSeq || String(songId) !== String(currentSongId)) return;
      // Keep the last real frame, but neither pretend to be current nor abandon a known running story.
      pollFailures = Math.min(3, pollFailures + 1);
      renderBar();
      schedulePoll();
    }
  }

  function syncSong(song) {
    const nextId = song?.id ? String(song.id) : '';
    if (nextId === currentSongId) return;
    currentSongId = nextId;
    songVisit += 1;
    viewRevision += 1;
    clearInline();
    if (activeStoryId) {
      activeStoryId = 0;
      lastShownUrl = '';
      barEl.closest('.hk-space-root')?.removeAttribute('data-story-transition');
      onExitStory({ fromSongChange: true });
    }
    manualPinSceneNo = 0;
    stories = [];
    pollFailures = 0;
    lastProgressMs = 0;
    clearTimeout(pollTimer);
    if (dialog.open) dialog.close();
    renderBar();
    onStoriesChanged(stories);
    if (nextId) void refreshStories(nextId);
  }

  function playStory(storyOrId) {
    const target = typeof storyOrId === 'object' && storyOrId
      ? storyOrId
      : stories.find((s) => Number(s.id) === Number(storyOrId));
    if (!target) return null;
    if (!stories.some((s) => Number(s.id) === Number(target.id))) {
      stories = [target, ...stories];
      onStoriesChanged(stories);
    }
    if (Number(target.id) !== activeStoryId) {
      viewRevision += 1;
      manualPinSceneNo = 0;
      clearInline();
    }
    activeStoryId = Number(target.id);
    lastShownUrl = '';
    comicStripView = target.narrative_mode === 'comic4';
    applyStageVisual();
    renderBar();
    schedulePoll();
    return target;
  }

  async function startNewStory(payload) {
    const visit = songVisit, view = viewRevision;
    const story = await createSongStory({ ...payload, orientation: resolveOrient() });
    if (!disposed && String(story.song_id) === currentSongId) {
      if (visit !== songVisit) { void refreshStories(currentSongId); return story; }
      fetchSeq += 1;
      stories = [story, ...stories.filter((s) => Number(s.id) !== Number(story.id))];
      if (view === viewRevision) playStory(story);
      else schedulePoll();
      onStoriesChanged(stories);
    }
    return story;
  }

  async function retryFailedStory(storyOpt = null, { fromDialog = false } = {}) {
    const story = storyOpt || activeStory();
    if (!story || retryBusy) return null;
    retryBusy = true;
    renderBar();
    if (dialog.open) renderDialog();
    try {
      const created = await startNewStory({
        song_id: story.song_id || currentSongId,
        title: story.title || '',
        artist: story.artist || '',
        narrative_mode: story.narrative_mode || 'auto',
        scene_count: Number(story.scene_count) || 4,
        style_key: story.style_key || '',
        note: story.user_note || '',
      });
      toast('已重新发起连续故事生成');
      if (fromDialog && dialog.open) renderDialog();
      return created;
    } catch (err) {
      toast(err?.message || '重试生成失败，请稍后重试', 'error');
      return null;
    } finally {
      retryBusy = false;
      if (!disposed) {
        renderBar();
        if (dialog.open) renderDialog();
      }
    }
  }

  function stop({ silent = false } = {}) {
    if (!activeStoryId) return;
    activeStoryId = 0;
    manualPinSceneNo = 0;
    lastShownUrl = '';
    viewRevision += 1;
    clearInline();
    // 退出放映不等于取消出图：后台列表仍需跟到真实结局。
    barEl.closest('.hk-space-root')?.removeAttribute('data-story-transition');
    renderBar();
    if (!silent) onExitStory({ fromSongChange: false });
  }

  function onResourceChanged(ev) {
    const d = ev?.detail || {};
    if (d.collection !== 'song_art' || d.kind !== 'story') return;
    if (currentSongId && String(d.song_id || '') === String(currentSongId)) {
      void refreshStories(currentSongId);
    }
  }
  window.addEventListener('hakoniwa:resource-changed', onResourceChanged);

  return {
    root: barEl,
    isActive: () => Boolean(activeStoryId),
    stories: () => stories.slice(),
    activeStory,
    syncSong,
    syncProgress(_timeSec) {
      // 故事分幕与歌曲播放时间相互独立：不随播放进度强行切幕，避免听歌和看画互相绑架
    },
    setMvOpen(on) {
      mvOpen = Boolean(on);
      renderBar();
    },
    playStory,
    startNewStory,
    openStoryboard,
    stop,
    refresh: () => { if (currentSongId) return refreshStories(currentSongId); },
    dispose() {
      disposed = true;
      clearTimeout(pollTimer);
      window.removeEventListener('hakoniwa:resource-changed', onResourceChanged);
      if (dialog.open) dialog.close();
      dialog.remove();
      barEl.remove();
    },
  };
}
