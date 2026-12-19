// 云音乐入库工作台（2026-11-17）：单曲/专辑/YouTube链接入库、曲库查重、阶段耗时看板、暂停/继续/撤回与标签修订重试。
import { el, api, post, toast, confirmDialog, sheet } from '../lib.js';
import { spIcon } from './space-icons.js';
import { musicPlayer } from '../views/os-music.js';
import { chip } from './music-parts.js';

export const INGEST_STATUS = {
  queued: '排队中',
  downloading: '抓取音频',
  preparing: '写标签与转码',
  uploading: '上传云盘',
  cloud_verified: '等待扫描',
  waiting_for_index: '等待扫描',
  indexing: '扫描进库',
  retrying: '重试排队',
  paused: '已暂停',
  needs_metadata: '需核对标签',
  failed: '失败',
  complete: '已入库',
  excluded: '已撤回',
};

const STAGE_LABEL = { download: '抓取', prepare: '整理', upload: '上传', index: '扫描' };

function fieldRow(label, inputEl) {
  return el('label', { class: 'spm-field' }, el('span', {}, label), inputEl);
}

async function submitIngestPayload(payload, { navigate, onSubmitted } = {}) {
  let res = await post('/api/music/ingest/submit', payload);
  if (res?.duplicate) {
    const go = await confirmDialog('曲库里已经有这首歌', {
      detail: res.detail || '同歌名和歌手已在曲库中，确定再入库一个版本吗？',
      confirm: '仍然入库',
      cancel: '取消',
    });
    if (!go) return null;
    res = await post('/api/music/ingest/submit', { ...payload, force: true });
  }
  const title = payload.labels?.title || payload.title || '曲目';
  toast(
    res?.skipped ? `《${title}》已在入库队列` : `《${title}》已送入入库队列`,
    'ok',
    navigate ? { action: { label: '看进度', run: () => navigate('ingest', null, { user: true }) } } : {},
  );
  if (onSubmitted) await onSubmitted(res);
  return res;
}

export async function ingestTrackAction(song, { withEditor = false, navigate = null, onSubmitted = null } = {}) {
  if (!song || !String(song.id || '').startsWith('online:')) return;
  if (!withEditor) {
    try {
      await submitIngestPayload({
        kind: 'track',
        ref: song.id,
        title: song.title || '',
        artist: song.artist || '',
      }, { navigate, onSubmitted });
    } catch (e) {
      toast(e?.message || '提交入库失败', 'error');
    }
    return;
  }
  const inTitle = el('input', { type: 'text', class: 'sp-search-input is-compact', value: song.title || '', maxlength: '200' });
  const inArtist = el('input', { type: 'text', class: 'sp-search-input is-compact', value: song.artist || '', maxlength: '200' });
  const inAlbum = el('input', { type: 'text', class: 'sp-search-input is-compact', value: song.album || '', maxlength: '200' });
  const inVer = el('input', { type: 'text', class: 'sp-search-input is-compact', value: '', placeholder: '如：翻唱 / 原唱姓名', maxlength: '120' });
  let closed = false;
  const submitBtn = el('button', { type: 'button', class: 'btn' }, '提交入库');
  const form = el('form', { class: 'spm-sheet-form' },
    fieldRow('歌名', inTitle),
    fieldRow('歌手 / 演唱者', inArtist),
    fieldRow('专辑', inAlbum),
    fieldRow('版本 / 备注（可选）', inVer));
  const dlg = sheet(`核对标签并入库 · ${song.sourceLabel || '云端'}`, form, {
    actions: [submitBtn],
    onClose: () => { closed = true; },
  });
  const doSubmit = async (e) => {
    e?.preventDefault?.();
    submitBtn.disabled = true;
    try {
      await submitIngestPayload({
        kind: 'track',
        ref: song.id,
        labels: {
          title: inTitle.value.trim(),
          artist: inArtist.value.trim(),
          album: inAlbum.value.trim(),
          version: inVer.value.trim(),
        },
      }, { navigate, onSubmitted });
      if (!closed) dlg.close();
    } catch (err) {
      toast(err?.message || '提交失败', 'error');
      submitBtn.disabled = false;
    }
  };
  form.addEventListener('submit', doSubmit);
  submitBtn.addEventListener('click', doSubmit);
  inTitle.focus();
}

export async function ingestAlbumAction(album, { navigate = null, onSubmitted = null } = {}) {
  if (!album?.id) return;
  const prov = album.provider || (String(album.id).startsWith('qq:') ? 'qq' : 'netease');
  const cleanId = String(album.id).replace(/^qq:/, '');
  const yes = await confirmDialog(`把整张专辑送入曲库？`, {
    detail: `《${album.title || album.name || '专辑'}》整张加进曲库。`,
    confirm: '整张入库',
  });
  if (!yes) return;
  try {
    const res = await post('/api/music/ingest/submit', {
      kind: 'album',
      album_id: cleanId,
      provider: prov,
    });
    toast(
      `已提交专辑《${res.title || album.title || ''}》（新排队 ${res.queued ?? 0} 首）`,
      'ok',
      navigate ? { action: { label: '看进度', run: () => navigate('ingest', null, { user: true }) } } : {},
    );
    if (onSubmitted) await onSubmitted(res);
  } catch (err) {
    toast(err?.message || '整张入库失败', 'error');
  }
}

const ACTIVE_JOB_STATUSES = new Set(['queued', 'retrying', 'downloading', 'preparing', 'uploading', 'cloud_verified', 'waiting_for_index', 'indexing']);

function hasActiveJobs(data) {
  if (!data?.available) return false;
  if ((data.summary?.active || 0) > 0) return true;
  return Array.isArray(data.jobs) && data.jobs.some((j) => ACTIVE_JOB_STATUSES.has(j.status));
}

export function createIngestController({ onBadgeChange = () => {} } = {}) {
  let summary = {};
  let timer = null;

  function badgeCount(s = summary) {
    return (s.active || 0) + (s.attention || 0);
  }

  async function refreshSummary({ limit = 30 } = {}) {
    try {
      const r = await api(`/api/music/ingest/jobs?limit=${Math.max(1, Math.min(500, Number(limit) || 30))}`);
      summary = r.summary || {};
      onBadgeChange(badgeCount(), r);
      return r;
    } catch {
      return null;
    }
  }

  function stopPoll() {
    if (timer) { clearInterval(timer); timer = null; }
  }

  function startPoll(fn, ms = 8000) {
    stopPoll();
    timer = setInterval(fn, ms);
  }

  return {
    summary: () => summary,
    badgeCount: () => badgeCount(),
    refreshSummary,
    startPoll,
    stopPoll,
    dispose() { stopPoll(); },
  };
}
function stageTimingText(j) {
  const parts = [];
  for (const [k, label] of Object.entries(STAGE_LABEL)) {
    const s = j.stages?.[k];
    if (s != null) parts.push(`${label} ${s}s`);
  }
  return parts.join(' · ');
}

function statusKind(st) {
  if (st === 'complete') return 'is-ok';
  if (st === 'needs_metadata' || st === 'failed') return 'is-warn';
  if (st === 'paused' || st === 'excluded') return 'is-muted';
  return 'is-run';
}

export async function ingestWorkbenchPage({ controller, navigate, isActiveView }) {
  let filter = 'all';
  let shownJobs = 100;
  let data = null;
  let ytPreview = null;
  let ytPreviewSeq = 0;
  let ytBusy = false;

  const head = (summary = {}) => {
    const bits = [];
    if (summary.active) bits.push(`进行中 ${summary.active}`);
    if (summary.attention) bits.push(`待核对 ${summary.attention}`);
    if (summary.paused) bits.push(`已暂停 ${summary.paused}`);
    if (summary.complete) bits.push(`已入库 ${summary.complete}`);
    return el('div', { class: 'spm-head' },
      el('div', {}, el('h1', {}, '入库任务'), el('p', {}, bits.length ? bits.join(' · ') : '单曲、整张专辑和 YouTube 链接都在这里追踪')),
      el('div', { class: 'spm-row' }, chip('刷新', 'refresh', () => reload())));
  };

  const root = el('div', { class: 'spm-ingest-wrap' });
  const ytInput = el('input', { type: 'url', class: 'sp-search-input is-compact', placeholder: '粘贴 YouTube / YouTube Music 链接入库…', 'aria-label': 'YouTube 链接' });
  const ytPlanHost = el('div', { class: 'spm-ingest-plan', hidden: true });
  const listHost = el('div', { class: 'spm-ingest-list' });

  async function parseYoutube(e) {
    e?.preventDefault?.();
    const url = ytInput.value.trim();
    if (!url || ytBusy) return;
    const seq = ++ytPreviewSeq;
    const current = () => seq === ytPreviewSeq && ytInput.value.trim() === url;
    ytPreview = null;
    ytBusy = true;
    renderYtPlan();
    renderYtBar();
    try {
      const r = await api(`/api/music/ingest/youtube-plan?url=${encodeURIComponent(url)}`);
      if (!current()) return;
      if (r.plan) ytPreview = { url, plan: r.plan, duplicate: Boolean(r.alreadyInLibrary) };
      renderYtPlan();
    } catch (err) {
      if (current()) toast(err?.message || '解析链接失败', 'error');
    } finally {
      if (seq === ytPreviewSeq) {
        ytBusy = false;
        renderYtBar();
      }
    }
  }

  const parseBtn = el('button', { type: 'submit', class: 'sp-chip-btn spm-chip-primary' }, spIcon('link'), el('span', {}, '解析链接'));
  const ytForm = el('form', { class: 'spm-ingest-bar', onsubmit: parseYoutube }, ytInput, parseBtn);

  ytInput.addEventListener('input', () => {
    ++ytPreviewSeq;
    ytPreview = null;
    ytBusy = false;
    renderYtPlan();
    renderYtBar();
  });

  function renderYtBar() {
    parseBtn.disabled = ytBusy;
    parseBtn.lastChild.textContent = ytBusy ? '解析中…' : '解析链接';
  }

  function renderYtPlan() {
    const preview = ytPreview;
    if (!preview) { ytPlanHost.hidden = true; ytPlanHost.replaceChildren(); return; }
    const { url, plan: ytPlan, duplicate: ytDup } = preview;
    const current = () => ytPreview === preview && ytInput.value.trim() === url;
    ytPlanHost.hidden = false;
    const fTitle = el('input', { type: 'text', class: 'sp-search-input is-compact', value: ytPlan.name || '', 'aria-label': '歌名' });
    const fArtist = el('input', { type: 'text', class: 'sp-search-input is-compact', value: ytPlan.artist || '', 'aria-label': '歌手' });
    const fAlbum = el('input', { type: 'text', class: 'sp-search-input is-compact', value: ytPlan.album || '', 'aria-label': '专辑' });
    const fVer = el('input', { type: 'text', class: 'sp-search-input is-compact', value: ytPlan.version || '', placeholder: '版本 / 备注（可选）', 'aria-label': '版本' });
    const subBtn = el('button', { type: 'submit', class: 'sp-chip-btn spm-chip-primary' }, spIcon('download'), el('span', {}, ytDup ? '曲库已有 · 仍提交入库' : '提交入库'));
    const planForm = el('form', {
      class: 'spm-job-edit',
      onsubmit: async (ev) => {
        ev.preventDefault();
        if (!current() || subBtn.disabled) return;
        subBtn.disabled = true;
        try {
          const ok = await submitIngestPayload({
            kind: 'youtube',
            youtube_url: url,
            force: ytDup,
            labels: { title: fTitle.value.trim(), artist: fArtist.value.trim(), album: fAlbum.value.trim(), version: fVer.value.trim() },
          }, { onSubmitted: async () => {
            if (current()) { ytPreview = null; ytInput.value = ''; renderYtPlan(); }
            await reload();
          } });
          if (!ok) subBtn.disabled = false;
        } catch (err) {
          toast(err?.message || '提交入库失败', 'error');
          subBtn.disabled = false;
        }
      },
    },
      el('div', { class: 'spm-edit-grid' }, fieldRow('歌名', fTitle), fieldRow('歌手', fArtist), fieldRow('专辑', fAlbum), fieldRow('版本', fVer)),
      el('div', { class: 'spm-row' },
        subBtn,
        chip('收起', null, () => { ytPreview = null; renderYtPlan(); }),
        ytDup ? el('span', { class: 'spm-src-pill is-warn' }, '曲库已有同名曲目') : null));
    ytPlanHost.replaceChildren(planForm);
  }

  async function runCtrl(j, action) {
    if (action === 'exclude') {
      const yes = await confirmDialog(`撤回《${j.title}》？`, { detail: '不再下载，也不再显示；已经存下的文件会留着。', confirm: '撤回', destructive: true });
      if (!yes) return;
    }
    try {
      await post('/api/music/ingest/control', { job_id: j.jobId, action });
      toast(action === 'pause' ? '已暂停' : action === 'resume' ? '已继续' : '已撤回');
      await reload();
    } catch (e) { toast(e?.message || '操作失败', 'error'); }
  }

  function renderJob(j) {
    const canPlay = j.status === 'complete' && j.libraryId;
    const isPaused = j.status === 'paused';
    const isRunning = ['queued', 'retrying', 'downloading', 'preparing', 'uploading', 'cloud_verified', 'waiting_for_index', 'indexing'].includes(j.status);
    const editHost = el('div', { hidden: filter !== 'attention' });

    if (j.canRetry) {
      const mTitle = el('input', { type: 'text', class: 'sp-search-input is-compact', value: j.title || '', 'aria-label': '修订歌名' });
      const mArtist = el('input', { type: 'text', class: 'sp-search-input is-compact', value: j.artist || '', 'aria-label': '修订歌手' });
      const mAlbum = el('input', { type: 'text', class: 'sp-search-input is-compact', value: j.album || '', 'aria-label': '修订专辑' });
      const mDate = el('input', { type: 'text', class: 'sp-search-input is-compact', value: j.release_date || '', placeholder: 'YYYY-MM-DD', 'aria-label': '发行日期' });
      const resetChk = el('input', { type: 'checkbox', checked: j.sourceMutated || null });
      const retryBtn = el('button', { type: 'submit', class: 'sp-chip-btn spm-chip-primary' }, spIcon('refresh'), el('span', {}, '保存并重试'));
      const form = el('form', {
        class: 'spm-job-edit',
        onsubmit: async (ev) => {
          ev.preventDefault();
          retryBtn.disabled = true;
          try {
            await post('/api/music/ingest/retry', {
              job_id: j.jobId,
              reset_source: resetChk.checked,
              metadata: { title: mTitle.value.trim(), artist: mArtist.value.trim(), album: mAlbum.value.trim(), release_date: mDate.value.trim() },
            });
            toast('已提交修订并重新排队');
            await reload();
          } catch (err) {
            toast(err?.message || '重试提交失败', 'error');
            retryBtn.disabled = false;
          }
        },
      },
        el('div', { class: 'spm-edit-grid' }, fieldRow('歌名', mTitle), fieldRow('歌手', mArtist), fieldRow('专辑', mAlbum), fieldRow('发行日', mDate)),
        el('div', { class: 'spm-row' },
          el('label', { class: 'spm-check-line' }, resetChk, el('span', {}, `重置回初始音源重抓${j.originalSource ? `（${j.originalSource}）` : ''}`)),
          retryBtn));
      editHost.append(form);
    }

    const metaBits = [j.artist || '未知歌手', j.album || ''].filter(Boolean).join(' · ');
    const timings = stageTimingText(j);
    const noteText = j.error || j.controlReason || (j.sourceMutated ? `当前音源已切换（初始 ${j.originalSource} → ${j.sourceLabel}）` : '');

    return el('div', { class: 'spm-job' },
      el('div', { class: 'spm-job-top' },
        el('div', { class: 'spm-job-main' },
          el('div', { class: 'spm-job-title' },
            el('strong', {}, j.title || '未命名'),
            j.sourceLabel ? el('span', { class: 'spm-src-pill' }, j.sourceLabel) : null,
            el('span', { class: `spm-src-pill ${statusKind(j.status)}` }, INGEST_STATUS[j.status] || j.status)),
          el('div', { class: 'spm-job-sub' },
            metaBits ? el('span', {}, metaBits) : null,
            timings ? el('span', { class: 'num' }, timings) : null),
          noteText ? el('div', { class: 'spm-job-note' }, noteText) : null),
        el('div', { class: 'spm-row spm-job-acts' },
          canPlay ? chip('播放', 'play', () => musicPlayer.play([{ id: j.libraryId, title: j.title, artist: j.artist, album: j.album, coverArt: `mf-${j.libraryId}`, duration: j.prepared?.duration || 0 }], 0), 'spm-chip-primary') : null,
          j.canRetry ? chip('改标签 / 重试', 'edit', () => { editHost.hidden = !editHost.hidden; }) : null,
          isPaused ? chip('继续', 'play', () => runCtrl(j, 'resume')) : (isRunning ? chip('暂停', 'pause', () => runCtrl(j, 'pause')) : null),
          j.status !== 'excluded' ? chip('撤回', 'ban', () => runCtrl(j, 'exclude')) : null)),
      editHost);
  }

  const FILTERS = [['all', '全部'], ['attention', '待核对 · 失败'], ['active', '进行中'], ['complete', '已入库']];
  function matchesFilter(j) {
    if (filter === 'all') return j.status !== 'excluded';
    if (filter === 'attention') return j.status === 'needs_metadata' || j.status === 'failed';
    if (filter === 'complete') return j.status === 'complete';
    return !['complete', 'excluded', 'needs_metadata', 'failed'].includes(j.status);
  }

  function paint() {
    if (!data) { listHost.replaceChildren(el('p', { class: 'spm-note' }, '读取入库队列…')); return; }
    if (!data.available) {
      root.replaceChildren(head({}), el('p', { class: 'spm-note' }, '入库服务这会儿连不上，稍后再试。'));
      return;
    }
    const jobs = (data.jobs || []).filter(matchesFilter);
    const pills = el('div', { class: 'spm-row', style: 'margin:12px 0' },
      ...FILTERS.map(([k, label]) => chip(label, null, () => { filter = k; shownJobs = 100; paint(); }, filter === k ? 'is-active' : '')));
    const visible = jobs.slice(0, shownJobs);
    const rest = jobs.length - visible.length;
    listHost.replaceChildren(...[
      pills,
      visible.length ? el('div', { class: 'spm-jobs' }, ...visible.map(renderJob)) : el('p', { class: 'spm-note' }, '这一栏里没有任务。'),
      rest > 0 ? el('div', { class: 'spm-row spm-more' }, chip(`显示更多（还有 ${rest} 条）`, null, () => { shownJobs += 100; paint(); })) : null,
    ].filter(Boolean));
    root.replaceChildren(head(data.summary || {}), ytForm, ytPlanHost, listHost);
  }

  let lastSig = '';
  const dataSig = (d) => (!d ? '' : JSON.stringify([d.available, d.summary, (d.jobs || []).map((j) => [j.jobId, j.status, j.error || '', j.controlReason || '', j.stages || null])]));

  function syncPolling() {
    if (isActiveView() && hasActiveJobs(data)) {
      controller.startPoll(() => {
        if (!isActiveView()) { controller.stopPoll(); return; }
        void reload(true);
      }, 8000);
    } else {
      controller.stopPoll();
    }
  }

  async function reload(silent = false) {
    if (silent && root.querySelector('input:focus, textarea:focus')) return;
    const r = await controller.refreshSummary({ limit: Math.max(100, shownJobs) });
    if (!isActiveView()) { controller.stopPoll(); return; }
    if (r) {
      const sig = dataSig(r);
      data = r;
      if (!silent || sig !== lastSig) {
        lastSig = sig;
        paint();
      }
    }
    syncPolling();
  }

  data = await controller.refreshSummary({ limit: 100 }) || { available: false, jobs: [], summary: {} };
  lastSig = dataSig(data);
  paint();
  syncPolling();
  return [root];
}
