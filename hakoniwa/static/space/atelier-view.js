// 新空间 · 画桌（2026-11-16）：用 GPT 生图的工作台。后端 /api/atelier/*（hakoniwa/atelier.py），计划 docs/archive/atelier-20261116.md。
// 设计说明：「我感觉这个生图工作台也很适合集成到我的箱庭里面来 只不过我用的是gpt」；计划末尾四件事答「都按建议」（年轮 ）：
// 叫画桌、他亲手点的不限量只显示今天几张、助手的画并进来、验收后进顶栏。
// 以下是 agent 定的做法：先挂在不进导航的 #/space/atelier。骨架照 NovelAI Prompt Studio 的「改了就生成，每一版都记着」：
// 左边版本栏（一版一行：小图 + 改了什么），中间是这一版的图，右边分段写提示词。样子照 user-taste：
// 新空间的字浮在壁纸上、不套卡片；一屏只有一个实心按钮「生成」（琥珀）；作品列表照 PinPix（图就是卡片）。
import { api, confirmDialog, el, post, toast } from '../lib.js';
import { spIcon } from './space-icons.js';
import { enter, stagger } from './motion.js';
import { orderVersions } from './atelier-tree.js';
import { planRefAdds, splitRefText } from './atelier-refs.js';
import { createCompare, createMaskPainter, createMaterialPicker } from './atelier-tools.js';

const VERSION = new URL(import.meta.url).search || '';
const CSS_HREF = `/static/space/space-atelier.css${VERSION}`;
const SEGMENTS = [
  ['subject', '主体', '画什么：谁、在做什么。写 {雨天|晴天} 一次画几张时每张各抽一个'],
  ['scene', '场景', '在哪、什么时候、周围有什么'],
  ['style', '画风', '比如 35mm 胶片水彩、透明水彩、干净的 2D 动画'],
  ['light', '光影镜头', '光从哪来、远近、角度'],
  ['avoid', '不要', '不想出现的东西'],
];
const SIZES = [['1536x1024', '横'], ['1024x1536', '竖'], ['1024x1024', '方']];
const QUALITIES = [['low', '低'], ['medium', '中'], ['high', '高']];
const POLL_MS = 2500;

function loadStyles() {
  let link = document.querySelector('link[data-hk-atelier-css]');
  if (link?.sheet) return Promise.resolve();
  const fresh = !link;
  if (fresh) link = el('link', { rel: 'stylesheet', href: CSS_HREF, 'data-hk-atelier-css': '1' });
  return new Promise((resolve) => {
    link.addEventListener('load', () => resolve(), { once: true });
    link.addEventListener('error', () => resolve(), { once: true });
    if (fresh) document.head.append(link);
  });
}

function hashParams() {
  const raw = String(location.hash || '');
  const q = raw.includes('?') ? raw.slice(raw.indexOf('?') + 1) : '';
  return new URLSearchParams(q);
}

function setHash(params) {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v) q.set(k, String(v));
  const h = `#/space/atelier${q.toString() ? `?${q}` : ''}`;
  try { if (location.hash !== h) history.replaceState({ ...(history.state || {}), hkPosture: 'atelier' }, '', h); } catch { /* ignore */ }
}

const ago = (iso) => {
  const s = Math.max(0, (Date.now() - Date.parse(iso)) / 1000);
  if (s < 60) return '刚刚';
  if (s < 3600) return `${Math.floor(s / 60)} 分钟前`;
  if (s < 86400) return `${Math.floor(s / 3600)} 小时前`;
  const d = new Date(iso);
  return `${d.getMonth() + 1}/${d.getDate()}`;
};

/** 从一张图开始一个新作品：把图传上去当底图（看图页「在画桌里接着改」用）。 */
export async function startFromImage(src, title = '') {
  const res = await fetch(src, { credentials: 'same-origin' });
  if (!res.ok) throw new Error('这张图取不到');
  const blob = await res.blob();
  const up = await api('/api/atelier/images', { method: 'POST', body: blob, headers: { 'Content-Type': blob.type || 'image/png' } });
  const made = await post('/api/atelier/works', {
    title: title || '从一张图开始',
    segments: { subject: '' },
    refs: [{ image_id: up.id, role: 'base' }],
  });
  return made.work.id;
}

export function createAtelierView({ onPresenceChange = null } = {}) {
  // ---------- 作品列表（没打开作品时） ----------
  let homeAuthor = '';
  // 「已删除」：删掉的作品放在这里（atelier_works.archived_at），点进去能恢复（docs/ux-ledger.md F16）
  const FILTERS = [['', '全部'], ['mine', '我画的'], ['nijika', '生成画作'], ['song_art', '曲绘'], ['__trash', '已删除']];
  const homeFilters = el('div', { class: 'atl-filters', role: 'tablist', 'aria-label': '按来源筛作品' },
    ...FILTERS.map(([id, label]) => el('button', {
      type: 'button', role: 'tab', class: 'atl-filter', 'data-author': id, 'aria-selected': String(id === homeAuthor),
      onclick: () => {
        if (homeAuthor === id) return;
        homeAuthor = id;
        for (const b of homeFilters.querySelectorAll('.atl-filter')) b.setAttribute('aria-selected', String(b.dataset.author === homeAuthor));
        void loadHome();
      },
    }, label)));
  const homeGrid = el('div', { class: 'atl-grid', role: 'list' });
  const homeToday = el('span', { class: 'atl-today num' });
  const homeSearch = el('input', { class: 'atl-search', type: 'search', placeholder: '按标题或提示词找', 'aria-label': '找作品' });
  const homeNew = el('button', { type: 'button', class: 'atl-primary', onclick: () => newWork() }, spIcon('plus'), el('span', {}, '新画一张'));
  // 导入：画桌导出过的 PNG 里带着提示词，拖回来还原成作品；别的图拿来当底图开一个新作品
  const importFile = el('input', { type: 'file', accept: 'image/png,image/jpeg,image/webp', hidden: true });
  const homeImport = el('button', { type: 'button', class: 'atl-ghost', title: '画桌导出过的图会还原提示词；别的图拿来当底图', onclick: () => importFile.click() }, '导入');
  const home = el('div', { class: 'atl-home' },
    el('header', { class: 'atl-home-head' }, el('h2', { class: 'atl-title' }, '画桌'), homeToday, homeFilters, el('span', { class: 'atl-grow' }), homeSearch, homeImport, importFile, homeNew),
    homeGrid);

  // ---------- 一个作品 ----------
  const railList = el('ol', { class: 'atl-rail-list' });
  const railBack = el('button', { type: 'button', class: 'atl-ghost atl-back', onclick: () => openHome() }, '‹ 作品');
  const workTitle = el('input', { class: 'atl-work-title', 'aria-label': '作品名', maxlength: '80' });
  const overviewBtn = el('button', { type: 'button', class: 'atl-ghost atl-overview-btn', onclick: () => openOverview() }, '分支总览');
  // 删掉这件作品：先问一句，删了进「已删除」，提示条上能撤销；已删除的作品这里变成「恢复」（docs/ux-ledger.md F16）
  const trashBtn = el('button', { type: 'button', class: 'atl-ghost atl-trash-btn', onclick: () => { void toggleArchived(); } }, '删掉');
  const rail = el('nav', { class: 'atl-rail', 'aria-label': '版本' }, el('div', { class: 'atl-rail-head' }, railBack, el('span', { class: 'atl-rail-acts' }, overviewBtn, trashBtn)), workTitle, railList);
  const overviewBody = el('div', { class: 'atl-ov-body' });
  const overview = el('div', { class: 'atl-overview', hidden: true, role: 'dialog', 'aria-label': '分支总览' },
    el('header', { class: 'atl-ov-head' }, el('b', {}, '分支总览'), el('span', { class: 'atl-ov-hint' }, '一行是一条分支，从第一版画到最后；点一张跳到那一版'),
      el('button', { type: 'button', class: 'atl-chip', onclick: () => closeOverview() }, '关上')),
    overviewBody);

  const stageImg = el('img', { class: 'atl-stage-img', alt: '' });
  const stageNote = el('p', { class: 'atl-stage-note', role: 'status' });
  const stageDots = el('div', { class: 'atl-dots' });
  const mountBtn = el('button', { type: 'button', class: 'atl-chip', onclick: () => mountCurrent() }, '挂成壁纸');
  const starBtn = el('button', { type: 'button', class: 'atl-chip atl-star', onclick: () => starCurrent() }, '收藏');
  const openBtn = el('a', { class: 'atl-chip', target: '_blank', rel: 'noopener' }, '原图');
  const exportBtn = el('a', { class: 'atl-chip', title: 'PNG 里带着提示词，拖回画桌能还原' }, '导出');
  const askNote = el('p', { class: 'atl-ask-note' });
  const askYes = el('button', { type: 'button', class: 'atl-primary', onclick: () => approveJob() }, '画');
  const askNo = el('button', { type: 'button', class: 'atl-chip', onclick: () => rejectJob() }, '不要');
  const askBar = el('div', { class: 'atl-ask', hidden: true }, askNote, el('div', { class: 'atl-tools' }, askYes, askNo));
  const baseBtn = el('button', { type: 'button', class: 'atl-chip', title: '拿这张当底图，写要怎么改再生成', onclick: () => useAsBase() }, '当底改');
  const paintBtn = el('button', { type: 'button', class: 'atl-chip', title: '涂出要重画的地方，只改那一块', onclick: () => startPaint() }, '涂改');
  const cmpBtn = el('button', { type: 'button', class: 'atl-chip', title: '和上一版比', onclick: () => startCompare() }, '对比');
  const stageTools = el('div', { class: 'atl-tools' }, baseBtn, paintBtn, cmpBtn, mountBtn, starBtn, exportBtn, openBtn);
  const painter = createMaskPainter();
  painter.canvas.hidden = true;
  const brush = el('input', { type: 'range', min: '12', max: '160', value: '48', class: 'atl-brush', 'aria-label': '画笔大小',
    oninput: (e) => painter.setSize(e.target.value) });
  const eraseBtn = el('button', { type: 'button', class: 'atl-chip', 'aria-pressed': 'false', onclick: () => toggleErase() }, '擦');
  const paintBar = el('div', { class: 'atl-tools atl-paintbar', hidden: true },
    el('label', { class: 'atl-brush-wrap' }, el('span', {}, '笔'), brush), eraseBtn,
    el('button', { type: 'button', class: 'atl-chip', onclick: () => painter.clear() }, '清空'),
    el('button', { type: 'button', class: 'atl-chip', onclick: () => stopPaint() }, '不涂了'));
  const stagePicks = el('p', { class: 'atl-picks', hidden: true });
  const compare = createCompare({ onClose: () => stopCompare() });
  const stageFrame = el('div', { class: 'atl-frame', role: 'button', tabindex: '0', 'aria-label': '全屏看',
    onclick: () => { if (!painting) openLightbox(); },
    onkeydown: (e) => { if (!painting && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); openLightbox(); } } }, stageImg, painter.canvas);
  const stage = el('section', { class: 'atl-stage' }, stageFrame, compare.root, stageNote, askBar, stagePicks, stageDots, stageTools, paintBar);

  const fields = {};
  const segRows = SEGMENTS.map(([key, label, hint]) => {
    const ta = el('textarea', { class: 'atl-seg', rows: key === 'subject' ? '3' : '1', placeholder: hint, 'aria-label': label, maxlength: '2000' });
    ta.addEventListener('input', () => { grow(ta); markDirty(); });
    fields[key] = ta;
    const matBtn = el('button', { type: 'button', class: 'atl-mat-btn', 'aria-label': `${label}的素材`,
      onclick: (e) => { e.preventDefault(); void picker.openFor(key, head, () => ta.value); } }, '素材');
    const head = el('span', { class: 'atl-seg-head' }, el('span', { class: 'atl-seg-label' }, label), matBtn);
    return el('div', { class: 'atl-seg-row' }, head, ta);
  });
  const picker = createMaterialPicker({
    onInsert: (key, body) => {
      const ta = fields[key];
      const now = ta.value.trim();
      ta.value = now ? `${now.replace(/[，,。\s]+$/, '')}，${body}` : body;
      grow(ta);
      markDirty();
      ta.focus();
    },
  });
  const sizeSeg = segmented(SIZES, 'size');
  const qualitySeg = segmented(QUALITIES, 'quality');
  const nOut = el('span', { class: 'atl-n num' }, '1');
  const nMinus = el('button', { type: 'button', class: 'atl-step', 'aria-label': '少画一张', onclick: () => setN(params.n - 1) }, '−');
  const nPlus = el('button', { type: 'button', class: 'atl-step', 'aria-label': '多画一张', onclick: () => setN(params.n + 1) }, '+');
  const refsBox = el('div', { class: 'atl-refs' });
  const refFile = el('input', { type: 'file', accept: 'image/png,image/jpeg,image/webp', multiple: true, hidden: true });
  const refAdd = el('button', { type: 'button', class: 'atl-ghost atl-ref-add', onclick: () => refFile.click() }, '+ 参考图');
  const refUrl = el('input', {
    class: 'atl-ref-url', type: 'text', inputmode: 'url', autocomplete: 'off', spellcheck: 'false',
    placeholder: '贴图片地址，多张用空格隔开',
    'aria-label': '参考图地址，一次可放 1 到 4 张',
  });
  const refUrlAdd = el('button', { type: 'button', class: 'atl-ghost', onclick: () => addRefUrls() }, '加上');
  const goBtn = el('button', { type: 'button', class: 'atl-primary atl-go', onclick: () => generate() }, '生成');
  const goNote = el('p', { class: 'atl-go-note num' });
  const editor = el('aside', { class: 'atl-editor', 'aria-label': '提示词' },
    el('div', { class: 'atl-segs' }, segRows),
    el('div', { class: 'atl-params' },
      el('div', { class: 'atl-param' }, el('span', { class: 'atl-seg-label' }, '尺寸'), sizeSeg.node),
      el('div', { class: 'atl-param' }, el('span', { class: 'atl-seg-label' }, '质量'), qualitySeg.node),
      el('div', { class: 'atl-param' }, el('span', { class: 'atl-seg-label' }, '张数'), el('span', { class: 'atl-stepper' }, nMinus, nOut, nPlus))),
    el('div', { class: 'atl-param atl-param-refs' },
      el('span', { class: 'atl-seg-label' }, '参考'),
      el('span', { class: 'atl-ref-hint' }, '一次可放 1 到 4 张：https 网上的图，或站里已有的图'),
      refsBox, refAdd, refFile, refUrl, refUrlAdd),
    el('div', { class: 'atl-go-row' }, goBtn, goNote));
  const desk = el('div', { class: 'atl-desk', hidden: true }, rail, stage, editor);

  const lbImg = el('img', { class: 'atl-lb-img', alt: '' });
  const lightbox = el('div', { class: 'atl-lightbox', hidden: true, role: 'dialog', 'aria-modal': 'true', 'aria-label': '全屏看',
    onclick: () => closeLightbox() }, lbImg);

  const root = el('section', { class: 'sp-atelier', 'aria-label': '画桌' }, home, desk, overview, lightbox);

  // ---------- 状态 ----------
  let works = [];
  let work = null;          // GET /api/atelier/works/{id} 的结果
  let currentId = 0;        // 选中的版本
  let imageIdx = 0;
  let params = { size: '1536x1024', quality: 'high', n: 1 };
  let refs = [];            // [{image_id, role, thumb_url}]
  let dirty = false;
  let busy = false;
  let pollTimer = 0;
  let searchTimer = 0;
  let loadedOnce = false;
  let painting = false;
  let comparing = 0;        // 对比时另一版的编号
  // 涂改中 / 提示词未提交时她想打开别的作品：先记着，放开后再开，别冲笔迹或草稿（ ）
  let pendingOpenWhilePaint = 0;

  function grow(ta) {
    ta.style.height = 'auto';
    ta.style.height = `${Math.min(ta.scrollHeight, 260)}px`;
  }

  function segmented(options, key) {
    const buttons = options.map(([value, label]) => el('button', {
      type: 'button', class: 'atl-segbtn', 'data-value': value, 'aria-pressed': 'false',
      onclick: () => { params = { ...params, [key]: value }; sync(); markDirty(); },
    }, label));
    const sync = () => buttons.forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.value === params[key])));
    return { node: el('span', { class: 'atl-segmented', role: 'group' }, buttons), sync };
  }

  function setN(n) {
    params = { ...params, n: Math.max(1, Math.min(4, n)) };
    nOut.textContent = String(params.n);
    nMinus.disabled = params.n <= 1;
    nPlus.disabled = params.n >= 4;
  }

  function markDirty() {
    dirty = true;
    syncGo();
  }

  const current = () => work?.versions.find((v) => v.id === currentId) || null;
  const isOpenJob = (v) => v?.job && (v.job.state === 'queued' || v.job.state === 'running');
  const isAwaiting = (v) => v?.job?.state === 'awaiting';

  function syncGo() {
    const v = current();
    const filled = SEGMENTS.some(([k]) => fields[k].value.trim());
    goBtn.disabled = busy || !filled || ((isOpenJob(v) || isAwaiting(v)) && !dirty);
    goBtn.hidden = isAwaiting(v) && !dirty;   // 等他点头时，「画」是这一屏唯一的实心按钮；改了提示词又会出来
    goBtn.textContent = busy ? '正在排…' : (isOpenJob(v) && !dirty ? '在画…' : (isAwaiting(v) && !dirty ? '等你点头' : (v?.images?.length && !dirty ? '再画一次' : '生成')));
    goNote.textContent = work ? `今天画了 ${work.today} 张` : '';
  }

  // ---------- 作品列表 ----------
  async function loadHome() {
    const q = homeSearch.value.trim();
    const qs = new URLSearchParams({ limit: '100' });
    if (q) qs.set('q', q);
    if (homeAuthor === '__trash') qs.set('archived', '1');
    else if (homeAuthor) qs.set('author', homeAuthor);
    try {
      const out = await api(`/api/atelier/works?${qs}`);
      works = out.works || [];
      homeToday.textContent = `今天画了 ${out.today ?? 0} 张`;
      paintHome();
    } catch (err) {
      homeGrid.replaceChildren(el('p', { class: 'atl-empty' }, `作品读不到：${err?.message || '连不上'}`));
    }
  }

  function paintHome() {
    if (!works.length) {
      homeGrid.replaceChildren(el('p', { class: 'atl-empty' }, homeSearch.value.trim() ? `没找到和「${homeSearch.value.trim()}」匹配的作品`
        : homeAuthor === '__trash' ? '「已删除」里是空的。' : '还没有作品。点「新画一张」开始。'));
      return;
    }
    const tiles = works.map((w) => {
      const verCount = Number(w.version_count ?? w.versions?.length ?? 0);
      const subText = [verCount > 0 ? `${verCount} 版` : '', w.updated_at ? ago(w.updated_at) : ''].filter(Boolean).join(' · ');
      return el('button', {
        type: 'button', class: 'atl-tile', role: 'listitem', 'data-blank': w.cover_url ? null : '1',
        onclick: () => openWork(w.id),
      },
        w.cover_url ? el('img', { src: w.cover_url, alt: '', loading: 'lazy', decoding: 'async' }) : el('span', { class: 'atl-tile-blank' }, '还没画'),
        w.awaiting ? el('span', { class: 'atl-badge is-ask' }, '待确认') : (w.author === 'nijika' ? el('span', { class: 'atl-badge' }, '生成画作') : w.author === 'song_art' ? el('span', { class: 'atl-badge' }, '曲绘') : null),
        el('span', { class: 'atl-tile-cap' }, el('b', {}, w.title || '未命名'), subText ? el('small', { class: 'num' }, subText) : null));
    });
    homeGrid.replaceChildren(...tiles);
    stagger(tiles.slice(0, 12), { step: 18 });
  }

  function openHome() {
    closeOverview();
    if (painting) stopPaint();
    else {
      dirty = false;
      flushPendingOpen();
    }
    if (comparing) stopCompare();
    picker.close();
    work = null;
    currentId = 0;
    stopPoll();
    desk.hidden = true;
    home.hidden = false;
    setHash({});
    onPresenceChange?.({ label: '画桌' });
    loadHome();
  }

  async function newWork() {
    if (busy) return;
    busy = true;
    try {
      const made = await post('/api/atelier/works', { segments: {}, params: { size: '1536x1024', quality: 'high', n: 1 } });
      await openWork(made.work.id, { data: made, focus: true });
    } catch (err) {
      toast(err?.message || '没建成', 'error');
    } finally {
      busy = false;
    }
  }

  // ---------- 一个作品 ----------
  async function openWork(id, { data = null, version = 0, focus = false } = {}) {
    try {
      work = data || await api(`/api/atelier/works/${id}`);
    } catch (err) {
      toast(err?.message || '这个作品读不到', 'error');
      openHome();
      return;
    }
    home.hidden = true;
    desk.hidden = false;
    const latest = [...work.versions].sort((a, b) => b.id - a.id)[0];
    selectVersion(version || data?.version_id || latest?.id || 0, { force: true });
    workTitle.value = work.work.title || '';
    trashBtn.textContent = work.work.archived ? '恢复' : '删掉';
    onPresenceChange?.({ label: `画桌 · ${work.work.title || '未命名'}` });
    enter(desk, { from: 'rise', dist: 8 });
    if (focus) fields.subject.focus();
    schedulePoll();
  }

  async function setArchived(id, archived) {
    await api(`/api/atelier/works/${id}`, { method: 'PATCH', body: JSON.stringify({ archived }), headers: { 'Content-Type': 'application/json' } });
  }

  async function toggleArchived() {
    if (!work?.work) return;
    const id = work.work.id;
    const name = work.work.title || '未命名';
    if (work.work.archived) {
      try {
        await setArchived(id, false);
        toast(`「${name}」恢复了`);
        await openWork(id);
      } catch (err) {
        toast(err?.message || '没恢复成，请稍后再试', 'error');
      }
      return;
    }
    try {
      await setArchived(id, true);
    } catch (err) {
      toast(err?.message || '没删掉，请稍后再试', 'error');
      return;
    }
    openHome();
    void loadHome();
    toast(`删掉了「${name}」`, 'ok', {
      action: {
        label: '撤销',
        run: async () => {
          try { await setArchived(id, false); void loadHome(); } catch (err) { toast(err?.message || '没撤销成', 'error'); }
        },
      },
    });
  }

  let pollFails = 0;
  async function refresh() {
    if (!work) return;
    // 涂改中别重拉：空应答会把 work 冲掉，笔迹态跟着崩（）
    if (painting) return;
    try {
      const next = await api(`/api/atelier/works/${work.work.id}`);
      if (!next?.work?.id || !Array.isArray(next.versions)) return;
      pollFails = 0;
      const before = current();
      work = next;
      const now = current();
      // 这一版刚画出新图：跳到最新那张
      if (before && now && now.images.length > before.images.length) imageIdx = now.images.length - 1;
      paintRail();
      paintStage();
      syncGo();
      schedulePoll();
    } catch (err) {
      pollFails += 1;
      if (pollFails >= 2) {
        goNote.textContent = `状态同步受阻（${err?.message || '网络波动'}），仍在重试…`;
      }
      schedulePoll();
    }
  }

  function schedulePoll() {
    stopPoll();
    if (work?.versions.some(isOpenJob)) pollTimer = setTimeout(refresh, POLL_MS);
  }

  function stopPoll() {
    clearTimeout(pollTimer);
    pollTimer = 0;
  }

  function selectVersion(id, { force = false } = {}) {
    if (!work) return;
    if (comparing && !force) {
      if (id !== currentId) { comparing = id; paintCompare(); paintRail(); }
      return;
    }
    if (!force && id === currentId) return;
    if (painting) stopPaint();
    const heldDirty = dirty;
    currentId = id;
    const v = current();
    imageIdx = Math.max(0, (v?.images?.length || 1) - 1);
    for (const [k] of SEGMENTS) {
      fields[k].value = v?.segments?.[k] || '';
      grow(fields[k]);
    }
    params = { size: v?.params?.size || '1536x1024', quality: v?.params?.quality || 'high', n: v?.params?.n || 1 };
    sizeSeg.sync();
    qualitySeg.sync();
    setN(params.n);
    refs = (v?.refs || []).map((r) => ({ image_id: r.image_id, role: r.role, thumb_url: r.thumb_url }));
    paintRefs();
    dirty = false;
    setHash({ work: work.work.id, v: id });
    paintRail();
    paintStage();
    syncGo();
    // 用户自己切版等于放弃未提交提示词：放开她寄存的切作品（）
    if (heldDirty) flushPendingOpen();
  }

  function railThumb(v) {
    const img = v.images[v.images.length - 1];
    if (img) return el('img', { class: 'atl-rail-thumb', src: img.thumb_url, alt: '', loading: 'lazy' });
    const state = v.job?.state;
    const word = state === 'queued' ? '排队' : state === 'running' ? '在画' : state === 'failed' ? '没画成' : state === 'awaiting' ? '等你点头' : '草稿';
    return el('span', { class: 'atl-rail-thumb is-empty', 'data-state': state || 'draft' }, word);
  }

  function paintRail() {
    if (!work) return;
    if (document.activeElement !== workTitle && workTitle.value !== (work.work.title || '')) workTitle.value = work.work.title || '';
    const ordered = orderVersions(work.versions).reverse();   // 新的在上
    railList.replaceChildren(...ordered.map(({ v, depth }) => el('li', {
      class: 'atl-rail-item', 'data-current': v.id === currentId ? '1' : null, 'data-other': v.id === comparing ? '1' : null,
      style: `--depth:${Math.min(depth, 4)}`,
    }, el('button', { type: 'button', class: 'atl-rail-btn', onclick: () => selectVersion(v.id), title: v.change },
      railThumb(v),
      el('span', { class: 'atl-rail-text' },
        el('span', { class: 'atl-rail-change' }, v.change || '第一版'),
        el('small', { class: 'atl-rail-meta num' }, `${v.images.length ? `${v.images.length} 张 · ` : ''}${ago(v.created_at)}`))))));
  }

  function paintStage() {
    const v = current();
    const imgs = v?.images || [];
    const img = imgs[Math.min(imageIdx, imgs.length - 1)];
    const base = refs.find((r) => r.role === 'base');
    stage.dataset.state = img ? 'image' : (v?.job?.state || 'draft');
    stage.dataset.base = !img && base ? '1' : '';
    stageFrame.hidden = !img && !base;
    if (!img && base) {
      // 还没画、拿一张图当底：先把底图淡淡地摆在中间，知道在改哪张
      const src = base.thumb_url.replace('?thumb=1', '');
      if (stageImg.getAttribute('src') !== src) stageImg.src = src;
      stageImg.removeAttribute('width');
      stageImg.removeAttribute('height');
    }
    if (img) {
      if (stageImg.getAttribute('src') !== img.url) stageImg.src = img.url;
      stageImg.width = img.width;
      stageImg.height = img.height;
      openBtn.href = img.url;
      exportBtn.href = `/api/atelier/images/${img.id}/export`;
      starBtn.classList.toggle('is-on', img.starred);
      starBtn.textContent = img.starred ? '已收藏' : '收藏';
    }
    stageTools.hidden = !img || painting;
    paintBar.hidden = !painting;
    cmpBtn.hidden = !work?.versions.some((x) => x.id !== v?.id && x.images.length);
    const picks = img?.picks || [];
    stagePicks.hidden = !picks.length;
    stagePicks.textContent = picks.length ? `这张抽到：${picks.map((p) => `${p.label} · ${p.chosen || '（空）'}`).join('；')}` : '';
    const job = v?.job;
    askBar.hidden = !isAwaiting(v);
    if (isAwaiting(v)) {
      const who = String(job.by || '').replace(/^key:/, '') || '别的 agent';
      askNote.textContent = `${who} 起草了这一版，想画 ${job.want} 张${job.note ? `：${job.note}` : ''}`;
    }
    let note = '';
    if (isOpenJob(v)) {
      const started = job.started_at ? Math.round((Date.now() - Date.parse(job.started_at)) / 1000) : 0;
      note = job.state === 'queued' ? '排队中，前面的画完就轮到它' : `在画第 ${job.done + 1} / ${job.want} 张${started ? ` · ${started} 秒` : ''}`;
    } else if (job?.state === 'failed' && !imgs.length) {
      note = `没画成：${job.error || '原因不明'}`;
    } else if (!imgs.length && base) {
      note = '拿这张当底：写要怎么改，点「生成」';
    } else if (painting) {
      note = '涂出要重画的地方，在提示词里写改成什么，点「生成」';
    } else if (!imgs.length) {
      note = '写好提示词，点「生成」';
    } else if (job?.state === 'failed') {
      note = `后面几张没画成：${job.error || '原因不明'}`;
    }
    stageNote.textContent = note;
    stageNote.hidden = !note;
    stageDots.replaceChildren(...(imgs.length > 1 ? imgs.map((im, i) => el('button', {
      type: 'button', class: 'atl-dot', 'aria-label': `第 ${i + 1} 张`, 'aria-current': i === imageIdx ? 'true' : null,
      onclick: () => { imageIdx = i; paintStage(); },
    }, el('img', { src: im.thumb_url, alt: '' }))) : []));
  }

  function refCount() {
    return refs.filter((r) => r.role !== 'mask').length;
  }

  function paintRefs() {
    refsBox.replaceChildren(...refs.filter((r) => r.role !== 'mask').map((r) => el('span', { class: 'atl-ref', title: r.role === 'base' ? '底图' : '参考图' },
      el('img', { src: r.thumb_url, alt: '' }),
      el('small', {}, r.role === 'base' ? '底图' : '参考'),
      el('button', { type: 'button', class: 'atl-ref-x', 'aria-label': '去掉这张', onclick: () => { refs = refs.filter((x) => x !== r && !(r.role === 'base' && x.role === 'mask')); paintRefs(); markDirty(); } }, '×'))));
    const full = refCount() >= 4;
    refAdd.hidden = full;
    refUrl.disabled = full;
    refUrlAdd.hidden = full;
  }

  function placeRefs(ups, { allRef }) {
    const hasBase = refs.some((r) => r.role === 'base');
    refs = [...refs, ...ups.map((up, i) => ({
      image_id: up.id,
      role: allRef || hasBase || i > 0 ? 'ref' : 'base',
      thumb_url: up.thumb_url,
    }))];
    paintRefs();
    paintStage();
    markDirty();
  }

  let refBusy = false;

  refFile.addEventListener('change', async () => {
    const files = [...(refFile.files || [])];
    refFile.value = '';
    if (!files.length || refBusy) return;
    const plan = planRefAdds(refCount(), files.length);
    if (!plan.ok) {
      if (plan.message) toast(plan.message, 'error');
      return;
    }
    refBusy = true;
    try {
      const ups = [];
      for (const file of files) {
        ups.push(await api('/api/atelier/images', { method: 'POST', body: file, headers: { 'Content-Type': file.type || 'image/png' } }));
      }
      // 一次选了多张：全部当参考图。只选一张时仍和原来一样，第一张没有底图就当底图。
      placeRefs(ups, { allRef: plan.allRef });
    } catch (err) {
      toast(err?.message || '没传上', 'error');
    } finally {
      refBusy = false;
    }
  });

  async function addRefUrls() {
    const items = splitRefText(refUrl.value);
    const plan = planRefAdds(refCount(), items.length);
    if (!plan.ok) {
      if (plan.message) toast(plan.message, 'error');
      return;
    }
    if (refBusy) return;
    refBusy = true;
    try {
      const out = await post('/api/atelier/images', items.length === 1 ? { url: items[0] } : { urls: items });
      const ups = out.images || [out];
      if (ups.length !== items.length) {
        toast('一次最多放 4 张，少放几张再试', 'error');
        return;
      }
      placeRefs(ups, { allRef: true });
      refUrl.value = '';
    } catch (err) {
      toast(err?.message || '这张图没放上', 'error');
    } finally {
      refBusy = false;
    }
  }

  refUrl.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter') { ev.preventDefault(); addRefUrls(); }
  });

  async function generate() {
    const v = current();
    if (!work || !v || busy) return;
    busy = true;
    syncGo();
    try {
      if (painting) {
        if (!painter.painted) { toast('还没涂要重画的地方', 'error'); return; }
        const blob = await painter.toBlob();
        const up = await api('/api/atelier/images', { method: 'POST', body: blob, headers: { 'Content-Type': 'image/png' } });
        refs = [...refs.filter((r) => r.role !== 'mask'), { image_id: up.id, role: 'mask', thumb_url: up.thumb_url }];
      }
      const segments = Object.fromEntries(SEGMENTS.map(([k]) => [k, fields[k].value]));
      const out = await post('/api/atelier/versions', {
        parent_id: v.id,
        segments,
        params,
        refs: refs.map(({ image_id, role }) => ({ image_id, role })),
        generate: true,
        in_place: true,     // 这一版还没画过：就地改它再画；画过了：后端在它下面新建一版
      });
      work = out;
      dirty = false;
      if (painting) stopPaint();
      else flushPendingOpen();
      selectVersion(out.version_id, { force: true });
      schedulePoll();
    } catch (err) {
      toast(err?.message || '没排上', 'error');
    } finally {
      busy = false;
      syncGo();
    }
  }

  async function saveTitle() {
    if (!work) return;
    const name = workTitle.value.trim();
    if (!name || name === work.work.title) return;
    try {
      work = await api(`/api/atelier/works/${work.work.id}`, { method: 'PATCH', body: JSON.stringify({ title: name }), headers: { 'Content-Type': 'application/json' } });
      onPresenceChange?.({ label: `画桌 · ${name}` });
    } catch (err) {
      toast(err?.message || '名字没改成', 'error');
    }
  }
  workTitle.addEventListener('change', saveTitle);
  workTitle.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); workTitle.blur(); } });

  const shownImage = () => current()?.images?.[imageIdx] || null;

  async function mountCurrent() {
    const img = shownImage();
    if (!img) return;
    mountBtn.disabled = true;
    try {
      await post(`/api/atelier/images/${img.id}/mount`, {});
      try { localStorage.removeItem('hk-space-wallpaper'); } catch { /* ignore */ }
      window.dispatchEvent(new CustomEvent('hakoniwa:wallpaper-changed'));
      toast('挂上了，上一张能在看图页退回');
    } catch (err) {
      toast(err?.message || '没挂上', 'error');
    } finally {
      mountBtn.disabled = false;
    }
  }

  async function starCurrent() {
    const img = shownImage();
    if (!img) return;
    try {
      const out = await post(`/api/atelier/images/${img.id}/star`, { on: !img.starred });
      img.starred = out.starred;
      paintStage();
    } catch (err) {
      toast(err?.message || '没收藏上', 'error');
    }
  }

  async function approveJob() {
    const job = current()?.job;
    if (!job) return;
    try {
      await post(`/api/atelier/jobs/${job.id}/approve`, {});
      await refresh();
    } catch (err) {
      toast(err?.message || '没排上', 'error');
    }
  }

  async function rejectJob() {
    const job = current()?.job;
    if (!job) return;
    try {
      await post(`/api/atelier/jobs/${job.id}/cancel`, {});
      await refresh();
    } catch (err) {
      toast(err?.message || '没取消掉', 'error');
    }
  }

  /** 分支总览：一行一条分支（第一版到某个最末一版），照参考项目把分支铺开看。 */
  function openOverview() {
    if (!work) return;
    const kids = new Map();
    for (const v of work.versions) {
      const key = v.parent_id ?? 0;
      if (!kids.has(key)) kids.set(key, []);
      kids.get(key).push(v);
    }
    const paths = [];
    const walk = (v, path) => {
      const next = [...path, v];
      const children = (kids.get(v.id) || []).sort((a, b) => a.id - b.id);
      if (!children.length) paths.push(next);
      for (const c of children) walk(c, next);
    };
    for (const root0 of (kids.get(0) || []).sort((a, b) => a.id - b.id)) walk(root0, []);
    const seen = new Set();
    overviewBody.replaceChildren(...paths.map((path) => el('div', { class: 'atl-ov-row' }, path.map((v, i) => {
      const img = v.images[v.images.length - 1];
      const shared = seen.has(v.id);   // 和上面那一行共用的前半段淡一点，分叉在哪一眼看得出来
      seen.add(v.id);
      return el('button', { type: 'button', class: 'atl-ov-node', 'data-shared': shared ? '1' : null, 'data-current': v.id === currentId ? '1' : null,
        title: v.change, onclick: () => { closeOverview(); selectVersion(v.id, { force: true }); } },
        i ? el('span', { class: 'atl-ov-arrow', 'aria-hidden': 'true' }, '›') : null,
        img ? el('img', { src: img.thumb_url, alt: '' }) : el('span', { class: 'atl-ov-empty' }, isAwaiting(v) ? '等你点头' : '没画'),
        el('small', {}, v.change || '第一版'));
    }))));
    overview.hidden = false;
  }

  function closeOverview() { overview.hidden = true; }

  importFile.addEventListener('change', async () => {
    const file = importFile.files?.[0];
    importFile.value = '';
    if (!file) return;
    try {
      const out = await api('/api/atelier/import', { method: 'POST', body: file, headers: { 'Content-Type': file.type || 'image/png' } });
      toast(out.restored ? '提示词还原回来了' : '这张图没带提示词，已当底图开了新作品');
      await openWork(out.work.id, { data: out });
    } catch (err) {
      toast(err?.message || '没导进来', 'error');
    }
  });

  function baseFromShown() {
    const img = shownImage();
    if (!img) return false;
    refs = [{ image_id: img.id, role: 'base', thumb_url: img.thumb_url }, ...refs.filter((r) => r.role === 'ref')];
    paintRefs();
    markDirty();
    return true;
  }

  function useAsBase() {
    if (!baseFromShown()) return;
    toast('拿这张当底了：在右边写要怎么改，点「生成」');
    fields.subject.focus();
  }

  function startPaint() {
    const img = shownImage();
    if (!img || !baseFromShown()) return;
    if (comparing) stopCompare();
    painting = true;
    painter.start(img.width, img.height);
    painter.setSize(brush.value);
    painter.setErase(false);
    eraseBtn.setAttribute('aria-pressed', 'false');
    painter.canvas.hidden = false;
    stage.dataset.painting = '1';
    paintStage();
    syncGo();
  }

  function clearPendingOpen() {
    pendingOpenWhilePaint = 0;
    if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
      window.__hkAtelierPendingOpen = 0;
    }
  }

  function flushPendingOpen() {
    const pending = pendingOpenWhilePaint;
    pendingOpenWhilePaint = 0;
    if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
      window.__hkAtelierPendingOpen = 0;
      if (pending) window.__hkAtelierFlushedOpen = pending;
    }
    if (pending) {
      queueMicrotask(() => { void openWork(pending); });
    }
  }

  /** 涂改/未提交提示词，或搜框/作品名/素材名/参考图地址/段文正在打字（ /  / ） */
  function holdingAtelierDraft() {
    if (painting || dirty) return true;
    const ae = typeof document !== 'undefined' ? document.activeElement : null;
    if (ae === homeSearch || ae === workTitle || ae === refUrl) return true;
    if (ae?.matches?.('textarea.atl-seg')) return true;
    if (ae?.matches?.('.atl-mat-name')) return true;
    if (picker.open) {
      const mat = root.querySelector?.('.atl-mat-name') || picker.pop?.querySelector?.('.atl-mat-name');
      if (mat && String(mat.value || '').trim()) return true;
    }
    return false;
  }

  function stopPaint() {
    painting = false;
    painter.canvas.hidden = true;
    painter.clear();
    stage.dataset.painting = '';
    refs = refs.filter((r) => r.role !== 'mask');
    paintRefs();
    paintStage();
    syncGo();
    flushPendingOpen();
  }

  /** 她 / 外壳要打开作品：涂改、未提交提示词、或搜框/作品名打字中则寄存（  / ） */
  function openGuarded(id, opts = {}) {
    const want = Number(id) || 0;
    if (!want) return false;
    if (holdingAtelierDraft()) {
      if (want === Number(work?.work?.id || 0)) return true;
      pendingOpenWhilePaint = want;
      if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
        window.__hkAtelierPendingOpen = want;
      }
      return false;
    }
    void openWork(want, opts);
    return true;
  }

  function toggleErase() {
    painter.setErase(!painter.erasing);
    eraseBtn.setAttribute('aria-pressed', String(painter.erasing));
  }

  function lastImage(v) {
    return v?.images?.[v.images.length - 1] || null;
  }

  function startCompare() {
    const v = current();
    if (!v || !shownImage()) return;
    if (painting) stopPaint();
    // 默认和父版本比；父版本没图就找最近一版有图的
    const parent = work.versions.find((x) => x.id === v.parent_id && x.images.length);
    const other = parent || [...work.versions].reverse().find((x) => x.id !== v.id && x.images.length);
    if (!other) return;
    comparing = other.id;
    stage.dataset.comparing = '1';
    paintCompare();
    paintRail();
  }

  function paintCompare() {
    const v = current();
    const other = work?.versions.find((x) => x.id === comparing);
    const a = shownImage();
    const b = lastImage(other);
    if (!v || !a || !b) { stopCompare(); return; }
    compare.show({ url: a.url, label: `这一版：${v.change || '第一版'}` }, { url: b.url, label: `另一版：${other.change || '第一版'}` });
  }

  function stopCompare() {
    comparing = 0;
    stage.dataset.comparing = '';
    compare.hide();
    paintRail();
  }

  function openLightbox() {
    const img = shownImage();
    if (!img) return;
    // 全屏看图：先收起说话栏，别压在画上（）
    try { window.dispatchEvent(new CustomEvent('hakoniwa:dismiss-speak-bar')); } catch { /* ignore */ }
    lbImg.src = img.url;
    lightbox.hidden = false;
  }

  function closeLightbox() {
    lightbox.hidden = true;
    lbImg.removeAttribute('src');
  }

  homeSearch.addEventListener('input', () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(loadHome, 250);
  });

  const onChanged = (ev) => {
    if (!root.isConnected) return;
    // 涂改中：不换作品、不重拉、不停笔（）
    if (painting) return;
    const d = ev?.detail;
    if (d?.collection && d.collection !== 'atelier') return;
    const changedWorkId = Number(d?.work_id || 0);
    if (work) {
      if (changedWorkId && changedWorkId !== work.work.id) return;
      refresh();
    } else {
      loadHome();
    }
  };
  window.addEventListener('hakoniwa:resource-changed', onChanged);

  return {
    root,
    reveal() {
      loadStyles();
      const p = hashParams();
      const wantWork = Number(p.get('work') || 0);
      const wantVersion = Number(p.get('v') || 0);
      if (wantWork && wantWork !== work?.work?.id) openWork(wantWork, { version: wantVersion });
      else if (!wantWork && (!loadedOnce || work)) openHome();
      else if (work && wantVersion && wantVersion !== currentId && work.versions.some((x) => x.id === wantVersion)) selectVersion(wantVersion, { force: true });
      else if (work) refresh();
      loadedOnce = true;
    },
    hasBackLayer: () => !lightbox.hidden || !overview.hidden || picker.open || Boolean(comparing) || painting || Boolean(work),
    dismissBackLayer() {
      if (!lightbox.hidden) { closeLightbox(); return true; }
      if (!overview.hidden) { closeOverview(); return true; }
      if (picker.open) { picker.close(); return true; }
      if (comparing) { stopCompare(); return true; }
      if (painting) { stopPaint(); return true; }
      if (work) { openHome(); return true; }
      return false;
    },
    isPainting: () => painting,
    key(e) {
      const v = current();
      if (!work || !v || (v.images?.length || 0) < 2) return false;
      if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') {
        const step = e.key === 'ArrowRight' ? 1 : -1;
        imageIdx = (imageIdx + step + v.images.length) % v.images.length;
        paintStage();
        if (!lightbox.hidden) lbImg.src = shownImage().url;
        return true;
      }
      return false;
    },
    open: (id, opts) => openGuarded(id, opts),
  };
}
