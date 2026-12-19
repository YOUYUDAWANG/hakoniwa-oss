// 目标档案、专属视觉锚点与人生章节（Wave 12）
// 复用现有 /api/c/goals, /api/goals/{id}/steps, /api/c/goal_logs, /api/c/life_events, /api/music/song-art/gallery
// 视觉锚点遵守 LyricStage #114：稳定不动、由用户自主选图或留白，绝不强加装饰图。

import { api, el, toast } from '../lib.js';
import { createJpClinicPanel, isJapaneseOrLearningGoal } from './jp-clinic-panel.js';
import { ensureCss } from './space-loader.js';

const ANCHOR_STORAGE_KEY = 'hk.goal.anchors.v1';
const goalStepWrites = new Map();

function ensureGoalStyles() {
  if (typeof document === 'undefined' || !document.head) return;
  void ensureCss('/static/space/space-goals.css', { marker: 'data-hk-goals-css' });
}

export function loadGoalAnchors() {
  try {
    const raw = typeof localStorage !== 'undefined' ? localStorage.getItem(ANCHOR_STORAGE_KEY) : null;
    const parsed = raw ? JSON.parse(raw) : {};
    return parsed && typeof parsed === 'object' ? parsed : {};
  } catch {
    return {};
  }
}

export function saveGoalAnchor(goalId, url) {
  const map = loadGoalAnchors();
  const key = String(goalId);
  const clean = String(url || '').trim();
  if (clean) map[key] = clean;
  else delete map[key];
  try {
    if (typeof localStorage !== 'undefined') localStorage.setItem(ANCHOR_STORAGE_KEY, JSON.stringify(map));
  } catch { /* ignore quota */ }
  return map;
}

function localIsoDate(now = new Date()) {
  const y = now.getFullYear();
  const m = String(now.getMonth() + 1).padStart(2, '0');
  const d = String(now.getDate()).padStart(2, '0');
  return `${y}-${m}-${d}`;
}

function isSafeImageUrl(url) {
  const u = String(url || '').trim();
  return Boolean(u && (u.startsWith('/') || /^https?:\/\//i.test(u)));
}

export function mergeGoalChapters(goal, logs = [], lifeEvents = [], excerpts = []) {
  const rows = [];
  for (const log of logs || []) {
    if (Number(log.goal_id) !== Number(goal.id)) continue;
    const rawNote = String(log.note || '').trim();
    const toneMatch = rawNote.match(/^【(转折点|顿悟|停下来想想)(?:·[^】]+)?】\s*/);
    const toneLabel = toneMatch ? toneMatch[1] : '';
    const amountTxt = log.amount != null && log.amount !== ''
      ? `${log.amount}${log.unit || ''}`
      : '';
    rows.push({
      date: String(log.on_date || '').slice(0, 10) || '—',
      kind: toneLabel || (amountTxt ? `进展 · ${amountTxt}` : '进展'),
      text: rawNote || amountTxt || '记录一次推进',
      isMilestone: Boolean(toneLabel),
    });
  }
  const areaHint = String(goal.area || '');
  const titleTokens = String(goal.title || '').split(/[\s/、，,]+/).filter((t) => t.length >= 2);
  for (const ev of lifeEvents || []) {
    const evBlob = `${ev.kind || ''} ${ev.title || ''} ${ev.detail || ''}`;
    const matched = (areaHint === '学习' && ev.kind === '学业')
      || (areaHint && ev.kind === areaHint)
      || titleTokens.some((tok) => evBlob.includes(tok));
    if (!matched) continue;
    rows.push({
      date: String(ev.on_date || '').slice(0, 10) || '—',
      kind: `人生章节 · ${ev.kind || '经历'}`,
      text: [ev.title, ev.place ? `（${ev.place}）` : '', ev.detail ? `\n${ev.detail}` : ''].join(''),
      isMilestone: true,
      isContext: true,
    });
  }
  let exAdded = 0;
  for (const ex of excerpts || []) {
    if (exAdded >= 3) break;
    const exBlob = `${ex.tags || ''} ${ex.source_ref || ''} ${ex.text || ''}`;
    const matched = (areaHint && exBlob.includes(areaHint))
      || titleTokens.some((tok) => exBlob.includes(tok));
    if (!matched) continue;
    exAdded += 1;
    const srcRef = ex.source_ref ? ` —— ${ex.source_ref}` : '';
    rows.push({
      date: String(ex.on_date || '').slice(0, 10) || '—',
      kind: '摘抄共振',
      text: `「${String(ex.text || '').trim().slice(0, 120)}」${srcRef}`,
      isMilestone: false,
      isContext: true,
    });
  }
  rows.sort((a, b) => String(b.date).localeCompare(String(a.date)));
  return rows;
}

export function createGoalsChaptersSection() {
  ensureGoalStyles();
  const root = el('section', { class: 'sp-glass-card sp-goals-card', 'aria-label': '目标档案与人生章节' });
  let goals = [];
  let goalLogs = [];
  let lifeEvents = [];
  let excerpts = [];
  let loaded = false;
  let loadError = '';
  let loading = false;
  let logsRead = null;
  let logStatus = 'idle';
  let refreshDossier = null;
  let openHeader = null;
  let headRevision = 0;

  function readGoalLogs() {
    if (logsRead) return logsRead;
    const priorIds = new Set(goalLogs.map(log => log.id));
    const statusBeforeRead = logStatus;
    logStatus = 'loading';
    logsRead = (async () => {
      try {
        const result = await api('/api/c/goal_logs?limit=120');
        if (!Array.isArray(result?.items)) throw new Error('目标章节读取未完成');
        const returnedIds = new Set(result.items.map(log => log.id));
        const justSaved = goalLogs.filter(log => log.id != null && !priorIds.has(log.id) && !returnedIds.has(log.id));
        goalLogs = [...justSaved, ...result.items];
        logStatus = 'ready';
      } catch (err) {
        if (err?.status === 401 || err?.status === 403) goalLogs = [];
        logStatus = 'error';
      } finally {
        logsRead = null;
        renderShelf();
        refreshDossier?.();
      }
    })();
    if (statusBeforeRead !== 'idle') refreshDossier?.();
    return logsRead;
  }

  async function readGoalContext() {
    const [events, quotes] = await Promise.all([
      api('/api/c/life_events?limit=60').catch(() => null),
      api('/api/c/excerpts?limit=40').catch(() => null),
    ]);
    if (Array.isArray(events?.items)) lifeEvents = events.items;
    if (Array.isArray(quotes?.items)) excerpts = quotes.items;
    refreshDossier?.();
  }

  // 观象台快照不含目标。跨端更新只重查这一架，不重复读经历、章节或步骤。
  async function refreshHeads() {
    const revision = ++headRevision;
    try {
      const result = await api('/api/c/goals?limit=40');
      if (revision !== headRevision) return;
      if (!Array.isArray(result?.items)) throw new Error('目标状态未核实');
      const changed = !loaded || loadError || JSON.stringify(result.items) !== JSON.stringify(goals);
      goals = result.items;
      loaded = true;
      loadError = '';
      if (changed) renderShelf();
    } catch (err) {
      if (revision !== headRevision) return;
      if (err?.status === 401 || err?.status === 403) {
        goals = [];
        openHeader?.close();
      }
      loadError = err?.message || '目标档案暂时读不到';
      renderShelf();
    }
    const header = openHeader;
    if (!header) return;
    const current = !loadError && goals.find(g => g.id === header.id);
    header.update(current);
    // 排出前 40 条不代表放弃。只有打开的档案缺席时才按原 id 补查。
    if (!loadError && !current) {
      try {
        const { item } = await api(`/api/c/goals/${header.id}`);
        if (revision === headRevision && header === openHeader && item?.id === header.id) header.update(item);
      } catch (err) {
        if (revision === headRevision && header === openHeader && [401, 403].includes(err?.status)) header.close();
      }
    }
  }

  async function refresh() {
    if (loading) return refreshHeads();
    loading = true;
    try {
      await Promise.all([refreshHeads(), readGoalLogs(), readGoalContext()]);
    } finally {
      loading = false;
    }
  }

  function renderShelf() {
    const focusedTile = document.activeElement?.closest('.sp-goal-tile');
    const focusedId = root.contains(focusedTile) ? focusedTile.dataset.goalId : '';
    const anchors = loadGoalAnchors();
    const activeGoals = goals.filter((g) => g.status !== '放弃');
    root.replaceChildren(
      el('div', { class: 'sp-card-head-compact' },
        el('h2', { class: 'sp-card-h2' }, '目标档案与人生章节'),
        el('span', { class: 'sp-card-caption' },
          loadError ? (activeGoals.length ? '上次内容 · 状态未核实' : '加载受阻') : (activeGoals.length ? `${activeGoals.length} 条长期主线` : (loaded ? '暂无目标' : '读取中…'))),
      ),
    );
    if (loadError) {
      root.appendChild(el('div', { class: 'sp-goal-inline-form' },
        el('p', { class: 'sp-muted-note', style: 'margin:0' }, loadError),
        el('button', { type: 'button', class: 'sp-goal-ghost-btn', onclick: () => void refreshHeads() }, '重试'),
      ));
      if (!activeGoals.length) return;
    }
    if (!activeGoals.length) {
      root.appendChild(el('p', { class: 'sp-muted-note' }, loaded ? '还没有立下长期目标。' : '正在翻开目标档案…'));
      return;
    }

    const grid = el('div', { class: 'sp-goals-grid' },
      ...activeGoals.map((g) => {
        const anchorUrl = anchors[String(g.id)] || '';
        const logsCount = goalLogs.filter((l) => Number(l.goal_id) === Number(g.id)).length;
        const pct = Math.max(0, Math.min(100, Number(g.progress) || 0));
        return el('button', {
          type: 'button',
          class: 'sp-goal-tile',
          'data-goal-id': String(g.id),
          onclick: () => void openGoalDossier(g),
        },
          isSafeImageUrl(anchorUrl)
            ? el('img', { class: 'sp-goal-thumb', src: anchorUrl, alt: '' })
            : null,
          el('div', { class: 'sp-goal-tile-body' },
            el('div', { class: 'sp-goal-tile-top' },
              el('span', { class: 'sp-goal-tile-title' }, g.title || `目标 #${g.id}`),
              el('span', { class: 'sp-goal-area' }, [g.area, g.status !== '进行中' ? g.status : ''].filter(Boolean).join(' · ')),
            ),
            g.why ? el('p', { class: 'sp-goal-why' }, g.why) : null,
            pct > 0 ? el('div', { class: 'sp-goal-progress-rail' },
              el('span', { class: 'sp-goal-progress-bar', style: `width:${pct}%` }),
            ) : null,
            el('div', { class: 'sp-goal-meta-row' },
              el('span', {}, logsCount ? `${logsCount} 条章节记录` : (g.measure || '点开查看章节')),
              isJapaneseOrLearningGoal(g) ? el('span', { style: 'color:var(--sp-accent,#d99b52)' }, '含表达诊所') : null,
            ),
          ),
        );
      }),
    );
    root.appendChild(grid);
    if (focusedId) [...grid.children].find(tile => tile.dataset.goalId === focusedId)?.focus({ preventScroll: true });
  }

  async function openGoalDossier(goal) {
    const dlg = el('dialog', { class: 'sp-dialog sp-goal-dialog', 'aria-label': `${goal.title} 目标档案` });
    const sheet = el('div', { class: 'sp-goal-sheet' });
    const anchorHost = el('div', { class: 'sp-goal-anchor' });
    const tabsHost = el('div', { class: 'sp-goal-tabs', role: 'tablist' });
    const bodyHost = el('div', { class: 'sp-goal-body' });
    const bodyContent = el('div', { style: 'display:contents' });

    let activeTab = 'chapters';
    let contextOpen = false;
    let keyMomentsOnly = false;
    let galleryState = 'idle';
    let steps = [];
    let stepState = 'idle';
    const stepControls = new Map();
    let noteTone = ''; // ''(普通推进) | '转折点' | '顿悟' | '停下来想想'
    let noteRevision = 0;
    let savingNote = false;
    let anchorUrl = loadGoalAnchors()[String(goal.id)] || '';
    const clinicNode = createJpClinicPanel({
      goal,
      goalLogs,
      onLogSaved: async () => {
        await refresh();
        if (dlg.open) renderTimeline();
      },
    });

    const updateDossier = (savedGoalId) => {
      if (dlg.open && (savedGoalId == null || Number(savedGoalId) === Number(goal.id))) renderTimeline();
    };
    function clearDossier() {
      if (refreshDossier === updateDossier) {
        refreshDossier = null;
        openHeader = null;
      }
      dlg.remove();
    }
    function closeDialog() {
      if (dlg.open) dlg.close();
      clearDossier();
    }

    dlg.addEventListener('click', (e) => {
      if (e.target === dlg) closeDialog();
    });
    dlg.addEventListener('cancel', () => {
      queueMicrotask(clearDossier);
    });

    function syncAnchorSelection() {
      for (const btn of galleryGrid.children) {
        const selected = btn.dataset.anchorUrl === anchorUrl;
        btn.classList.toggle('is-selected', selected);
        btn.setAttribute('aria-pressed', String(selected));
      }
    }

    const title = el('h3', { class: 'sp-goal-anchor-title' });
    const subtitle = el('p', { class: 'sp-goal-anchor-sub', role: 'status' });
    function updateHeader(current) {
      if (current) goal = current;
      const name = goal.title || '目标档案';
      if (title.textContent !== name) {
        title.textContent = name;
        dlg.setAttribute('aria-label', `${name} 目标档案`);
        const img = anchorHost.querySelector('img');
        if (img) img.alt = `${name} 视觉锚点`;
      }
      const label = current
        ? [goal.area, goal.status, goal.target_date ? `目标日 ${goal.target_date}` : ''].filter(Boolean).join(' · ')
        : '上次内容 · 状态未核实';
      if (subtitle.textContent !== label) subtitle.textContent = label;
    }
    updateHeader(!loadError && goal);
    let anchorToggle;
    function renderAnchor() {
      const hasImg = isSafeImageUrl(anchorUrl);
      syncAnchorSelection();
      anchorHost.className = `sp-goal-anchor${hasImg ? ' has-image' : ''}`;
      anchorToggle = el('button', {
        type: 'button', class: 'sp-goal-ghost-btn', 'aria-expanded': String(!pickerWrap.hidden),
        onclick: () => {
          pickerWrap.hidden = !pickerWrap.hidden;
          anchorToggle.setAttribute('aria-expanded', String(!pickerWrap.hidden));
          if (!pickerWrap.hidden) {
            urlInput.focus({ preventScroll: true });
            if (galleryState === 'idle') void loadGalleryChoices();
          }
        },
      }, hasImg ? '换视觉锚点' : '挑一张视觉锚点');
      anchorHost.replaceChildren(...[
        hasImg ? el('img', { class: 'sp-goal-anchor-img', src: anchorUrl, alt: `${goal.title} 视觉锚点` }) : null,
        hasImg ? el('div', { class: 'sp-goal-anchor-scrim', 'aria-hidden': 'true' }) : null,
        el('div', { class: 'sp-goal-anchor-head' },
          el('div', {}, title, subtitle),
          el('div', { class: 'sp-goal-head-actions' },
            anchorToggle,
            hasImg ? el('button', {
              type: 'button',
              class: 'sp-goal-ghost-btn',
              onclick: () => {
                anchorUrl = '';
                if (pickerWrap.hidden) urlInput.value = '';
                saveGoalAnchor(goal.id, '');
                renderAnchor();
                renderShelf();
              },
            }, '移除锚点') : null,
            el('button', {
              type: 'button',
              class: 'sp-goal-ghost-btn',
              'aria-label': '关闭档案',
              onclick: closeDialog,
            }, '关闭'),
          ),
        ),
      ].filter(Boolean));
    }

    async function loadGalleryChoices() {
      if (galleryState === 'loading' || galleryState === 'ready') return;
      galleryState = 'loading';
      retryGallery.setAttribute('aria-disabled', 'true');
      galleryStatus.textContent = '正在读取曲绘…';
      try {
        const res = await api('/api/music/song-art/gallery?limit=12', {}, { gatewayRetryMs: [600] });
        if (res?.ok === false) throw new Error('gallery_failed');
        const list = Array.isArray(res?.items) ? res.items : (Array.isArray(res) ? res : []);
        const choices = list.map((it) => ({
          url: it.image_url || it.url || (it.id ? `/api/music/song-art/image/${it.id}` : ''),
          thumb: isSafeImageUrl(it.thumb_url) ? it.thumb_url : '',
          title: it.title || it.label || '',
        })).filter((item) => isSafeImageUrl(item.url)).slice(0, 8);
        galleryState = 'ready';
        galleryStatus.textContent = choices.length ? '' : '还没有可选的曲绘，可以使用图片链接。';
        galleryGrid.replaceChildren(...choices.map(({ url, thumb, title }, i) => el('button', {
          type: 'button', class: 'sp-anchor-pick', 'data-anchor-url': url,
          'aria-label': `设为目标视觉锚点：${title || `曲绘 ${i + 1}`}`,
          onclick: () => applyAnchor(url),
        }, el('img', { src: thumb || url, alt: '', decoding: 'async' }))));
        syncAnchorSelection();
        const focusRetry = document.activeElement === retryGallery;
        retryGallery.hidden = true;
        if (focusRetry && !pickerWrap.hidden) (galleryGrid.firstElementChild || urlInput).focus({ preventScroll: true });
      } catch {
        galleryState = 'error';
        galleryStatus.textContent = '曲绘暂时读不到，仍可使用图片链接。';
        retryGallery.hidden = false;
      } finally {
        retryGallery.removeAttribute('aria-disabled');
      }
    }

    function renderTabs() {
      const showClinicHighlight = isJapaneseOrLearningGoal(goal);
      tabsHost.replaceChildren(
        el('button', {
          type: 'button',
          role: 'tab',
          class: `sp-goal-tab${activeTab === 'chapters' ? ' is-active' : ''}`,
          'aria-selected': String(activeTab === 'chapters'),
          onclick: () => { activeTab = 'chapters'; renderTabs(); renderBody(); },
        }, '人生章节与步骤'),
        el('button', {
          type: 'button',
          role: 'tab',
          class: `sp-goal-tab${activeTab === 'clinic' ? ' is-active' : ''}`,
          'aria-selected': String(activeTab === 'clinic'),
          onclick: () => { activeTab = 'clinic'; renderTabs(); renderBody(); },
        }, showClinicHighlight ? '日语表达换挡与迁移' : '日语表达诊所（试用）'),
      );
    }

    function applyAnchor(value = urlInput.value) {
      const next = value.trim();
      if (next && !isSafeImageUrl(next)) {
        toast('请输入站内路径或 http(s) 图片链接');
        return;
      }
      anchorUrl = next;
      urlInput.value = next;
      saveGoalAnchor(goal.id, next);
      pickerWrap.hidden = true;
      renderAnchor();
      renderShelf();
      anchorToggle.focus({ preventScroll: true });
    }

    const urlInput = el('input', {
      class: 'sp-goal-input', type: 'url', value: anchorUrl,
      'aria-label': '图片链接', placeholder: '粘贴图片链接',
    });
    const galleryGrid = el('div', { class: 'sp-anchor-gallery' });
    const galleryStatus = el('span', { role: 'status', class: 'sp-muted-note' });
    const retryGallery = el('button', {
      type: 'button', class: 'sp-goal-ghost-btn', hidden: true,
      onclick: () => void loadGalleryChoices(),
    }, '重试读取曲绘');
    const pickerWrap = el('div', { hidden: true }, el('div', { class: 'sp-anchor-picker' },
      el('p', { class: 'sp-goal-section-label', style: 'margin:0' }, '为这个目标挑一张图，也可以留白。'),
      el('div', { class: 'sp-anchor-url-row' },
        urlInput,
        el('button', { type: 'button', class: 'sp-goal-primary-btn', onclick: () => applyAnchor() }, '设为锚点'),
      ),
      el('div', { class: 'sp-goal-inline-form' }, galleryStatus, retryGallery),
      galleryGrid,
    ));

    const stepHeadingText = () => `当前步骤（${steps.filter((s) => s.done).length}/${steps.length}）`;

    function syncStep(st) {
      const controls = stepControls.get(st.id);
      const pending = goalStepWrites.get(st.id);
      if (controls) {
        controls.input.checked = pending?.done ?? Boolean(st.done);
        controls.row.classList.toggle('is-done', Boolean(st.done));
        controls.saving.hidden = !pending;
        controls.saving.textContent = pending ? '保存中…' : '';
      }
    }

    async function saveStep(st, done) {
      const previous = goalStepWrites.get(st.id);
      const write = async () => {
        const res = await api(`/api/goals/steps/${st.id}`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ done }),
        });
        if (res?.step?.id !== st.id || typeof res.step.done !== 'boolean') throw new Error('步骤状态没有确认，请重试');
        st.done = res.step.done;
      };
      const pending = { goalId: goal.id, done, settled: (previous?.settled.catch(() => {}) || Promise.resolve()).then(write) };
      goalStepWrites.set(st.id, pending);
      syncStep(st);
      try {
        await pending.settled;
      } catch (err) {
        if (dlg.open && goalStepWrites.get(st.id) === pending) toast(err?.message || '更新步骤失败', 'error');
      } finally {
        if (goalStepWrites.get(st.id) === pending) goalStepWrites.delete(st.id);
        if (dlg.open) {
          syncStep(st);
          stepHeading.textContent = stepHeadingText();
        }
      }
    }

    function renderBody() {
      const node = activeTab === 'clinic' ? clinicNode : chapterRoot;
      if (bodyContent.firstElementChild !== node) bodyContent.replaceChildren(node);
      if (activeTab === 'chapters') {
        renderSteps();
        renderTimeline();
      }
    }

    function renderSteps() {
      const retryHadFocus = document.activeElement === retrySteps;
      const ready = stepState === 'ready';
      const waiting = stepState === 'idle' || stepState === 'loading';
      stepHeading.textContent = ready ? stepHeadingText() : '当前步骤';
      stepNotice.hidden = ready;
      stepStatus.textContent = ready ? '' : (waiting ? '正在读取步骤…' : '步骤暂时读不到。');
      retrySteps.hidden = stepState !== 'error' && !(waiting && retryHadFocus);
      retrySteps.setAttribute('aria-disabled', String(waiting));
      stepControls.clear();
      stepList.replaceChildren(...(!ready ? [] : steps.length ? steps.map((st) => {
        const input = el('input', {
          type: 'checkbox', 'aria-label': st.title || '目标步骤',
          onchange: () => void saveStep(st, input.checked),
        });
        const saving = el('span', { class: 'sp-muted-note', role: 'status' });
        const row = el('label', { class: 'sp-goal-step-row' }, input, el('span', {}, st.title || ''), saving);
        stepControls.set(st.id, { row, input, saving });
        syncStep(st);
        return row;
      }) : [el('p', { class: 'sp-muted-note', style: 'margin:0' }, '还没有拆出子步骤。')]));
      if (ready && retryHadFocus) stepHeading.focus({ preventScroll: true });
    }

    async function readSteps() {
      if (!dlg.open || stepState === 'loading') return;
      stepState = 'loading';
      renderSteps();
      try {
        // A reopened dossier should read after its own outstanding saves settle.
        let pending;
        while ((pending = [...goalStepWrites.values()].filter((write) => write.goalId === goal.id)).length) {
          await Promise.allSettled(pending.map((write) => write.settled));
        }
        if (!dlg.open) return;
        const res = await api(`/api/goals/${goal.id}/steps`);
        if (!dlg.open) return;
        const items = Array.isArray(res?.items) ? res.items : res?.steps;
        if (!Array.isArray(items)) throw new Error('步骤未确认');
        steps = items;
        stepState = 'ready';
      } catch {
        stepState = 'error';
      }
      if (dlg.open && activeTab === 'chapters') renderSteps();
    }

    const newLogInput = el('input', {
      class: 'sp-goal-input', type: 'text', 'aria-label': '记录目标进展',
      placeholder: '随手记一笔这个目标的最新进展（不打卡、不计连胜）',
      oninput: () => { noteRevision += 1; },
    });
    const submitLog = el('button', {
      type: 'button', class: 'sp-goal-primary-btn', onclick: () => void addLog(),
    }, '记一笔');
    async function addLog() {
      const rawNote = newLogInput.value.trim();
      if (!rawNote || savingNote) return;
      const revision = noteRevision;
      const note = noteTone ? `【${noteTone}】${rawNote}` : rawNote;
      savingNote = true;
      submitLog.setAttribute('aria-disabled', 'true');
      submitLog.textContent = '保存中…';
      try {
        const r = await api('/api/c/goal_logs', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ goal_id: goal.id, on_date: localIsoDate(), note }),
        });
        const saved = r?.item;
        if (!saved?.id || Number(saved.goal_id) !== Number(goal.id)) throw new Error('没有收到保存确认，草稿已保留');
        goalLogs = [saved, ...goalLogs.filter((log) => log.id !== saved.id)];
        if (revision === noteRevision) {
          newLogInput.value = '';
          noteTone = '';
          syncToneButtons();
        }
        renderShelf();
        refreshDossier?.(goal.id);
        if (dlg.open) toast('已记进人生章节');
      } catch (err) {
        if (dlg.open) toast(err?.message || '记录失败', 'error');
      } finally {
        savingNote = false;
        submitLog.removeAttribute('aria-disabled');
        submitLog.textContent = '记一笔';
      }
    }

    const toneButtons = [];
    function syncToneButtons() {
      for (const { val, btn } of toneButtons) {
        const on = noteTone === val;
        btn.classList.toggle('is-active', on);
        btn.setAttribute('aria-pressed', String(on));
      }
    }
    const toneRow = el('div', { class: 'sp-clinic-seeds', style: 'margin-bottom:8px' },
      ...[['', '推进'], ['转折点', '转折点'], ['顿悟', '顿悟'], ['停下来想想', '停下来想想']].map(([val, lbl]) => {
        const btn = el('button', {
          type: 'button',
          class: `sp-clinic-seed${noteTone === val ? ' is-active' : ''}`,
          'aria-pressed': String(noteTone === val),
          onclick: () => {
            if (noteTone !== val) noteRevision += 1;
            noteTone = val;
            syncToneButtons();
          },
        }, lbl);
        toneButtons.push({ val, btn });
        return btn;
      }),
    );

    const stepHeading = el('p', { class: 'sp-goal-section-label', tabindex: '-1' }, '当前步骤');
    const stepStatus = el('span', { class: 'sp-muted-note', role: 'status' });
    const retrySteps = el('button', {
      type: 'button', class: 'sp-goal-ghost-btn', hidden: true, onclick: () => void readSteps(),
    }, '重试读取步骤');
    const stepNotice = el('div', { class: 'sp-goal-inline-form' }, stepStatus, retrySteps);
    const stepList = el('div', { class: 'sp-goal-step-list' });
    const chapterSteps = el('div', {}, stepHeading, stepNotice, stepList);
    const keyMomentsToggle = el('button', {
      type: 'button',
      class: 'sp-goal-ghost-btn sp-goal-key-moments',
      'aria-pressed': 'false',
      hidden: true,
      onclick: () => {
        keyMomentsOnly = !keyMomentsOnly;
        renderTimeline({ updateContext: false });
      },
    });
    const timelineStatus = el('span', { class: 'sp-muted-note', role: 'status' });
    const timelineToolbar = el('div', { class: 'sp-goal-timeline-toolbar', hidden: true }, keyMomentsToggle, timelineStatus);
    const logReadStatus = el('span', { class: 'sp-muted-note', role: 'status' });
    const retryLogs = el('button', {
      type: 'button', class: 'sp-goal-ghost-btn', hidden: true,
      onclick: () => void readGoalLogs(),
    }, '重试读取章节');
    const logReadPanel = el('div', { hidden: true }, el('div', { class: 'sp-goal-inline-form' }, logReadStatus, retryLogs));
    const progressHeading = el('p', { class: 'sp-goal-section-label', tabindex: '-1' }, '这个目标的进展记录');
    const timelineHost = el('div');
    const contextHost = el('div');
    const chapterRoot = el('div', { style: 'display:contents' },
      goal.why || goal.measure ? el('div', {},
        goal.why ? el('p', { class: 'sp-chapter-text' }, goal.why) : null,
        goal.measure ? el('p', { class: 'sp-muted-note', style: 'margin:6px 0 0' }, `怎么算做到：${goal.measure}`) : null,
      ) : null,
      chapterSteps,
      el('div', {},
        progressHeading,
        toneRow,
        el('div', { class: 'sp-goal-inline-form', style: 'margin-bottom:10px' }, newLogInput, submitLog),
        timelineToolbar,
        logReadPanel,
        timelineHost,
        contextHost,
      ),
    );

    function renderTimeline({ updateContext = true } = {}) {
      const chapters = mergeGoalChapters(goal, goalLogs, lifeEvents, excerpts);
      const recorded = chapters.filter((ch) => !ch.isContext);
      const keyMoments = recorded.filter((ch) => ch.isMilestone);
      const canFilter = keyMoments.length > 0 && keyMoments.length < recorded.length;
      timelineToolbar.hidden = !canFilter;
      keyMomentsToggle.hidden = !canFilter;
      if (!canFilter) keyMomentsOnly = false;
      keyMomentsToggle.setAttribute('aria-pressed', String(keyMomentsOnly));
      keyMomentsToggle.textContent = `只看关键节点（${keyMoments.length}）`;
      timelineStatus.textContent = keyMomentsOnly
        ? `显示 ${keyMoments.length} 条：转折点、顿悟与停下来想想`
        : `全部 ${recorded.length} 条已记录进展`;

      const timeline = (rows) => el('div', { class: 'sp-chapter-list' },
        ...rows.map((ch) => el('div', { class: `sp-chapter-item${ch.isMilestone ? ' is-milestone' : ''}` },
          el('span', { class: 'sp-chapter-date num' }, ch.date),
          el('p', { class: 'sp-chapter-text' }, el('span', { class: 'sp-chapter-tag' }, ch.kind), ch.text),
        )),
      );
      const retryHadFocus = document.activeElement === retryLogs;
      const waiting = logStatus === 'loading' || logStatus === 'idle';
      logReadPanel.hidden = !waiting && logStatus !== 'error';
      logReadStatus.textContent = waiting ? '正在读取历史章节…'
        : (logStatus === 'error' ? '历史章节暂时读不到。' : '');
      retryLogs.hidden = logStatus !== 'error' && !(waiting && retryHadFocus);
      retryLogs.setAttribute('aria-disabled', String(waiting));
      if (retryHadFocus && logReadPanel.hidden) progressHeading.focus({ preventScroll: true });
      const rows = recorded.length ? timeline(keyMomentsOnly ? keyMoments : recorded)
        : (logStatus === 'ready' ? el('p', { class: 'sp-muted-note', style: 'margin:0' }, '这个目标还没有历史章节记录。') : null);
      timelineHost.replaceChildren(...[rows].filter(Boolean));
      if (!updateContext) return;

      const suggested = chapters.filter((ch) => ch.isContext);
      const related = suggested.length ? el('details', {
        class: 'sp-goal-context', open: contextOpen || null,
        ontoggle: (e) => { if (e.currentTarget.isConnected) contextOpen = e.currentTarget.open; },
      }, el('summary', {}, `可能相关的经历与摘抄 · ${suggested.length} 条`), timeline(suggested)) : null;
      contextHost.replaceChildren(...[related].filter(Boolean));
    }

    bodyHost.append(pickerWrap, bodyContent);
    sheet.append(anchorHost, tabsHost, bodyHost);
    dlg.appendChild(sheet);
    document.body.appendChild(dlg);
    renderAnchor();
    renderTabs();
    renderBody();
    dlg.showModal();
    refreshDossier = updateDossier;
    openHeader = { id: goal.id, update: updateHeader, close: closeDialog };

    void readSteps();
  }

  renderShelf();
  return { root, refresh, refreshHeads };
}
