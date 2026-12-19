// 新空间 · 画桌（2026-11-16）：用 GPT 生图的工作台。后端 /api/atelier/*（hakoniwa/atelier.py），计划 docs/archive/atelier-20261116.md。
// 设计约定：「我感觉这个生图工作台也很适合集成到我的箱庭里面来 只不过我用的是gpt」；计划末尾四件事答「都按建议」（年轮 ref）：
// 叫画桌、他亲手点的不限量只显示今天几张、虹夏的画并进来、验收后进顶栏。
// 以下是 agent 定的做法：页面地址为 #/space/atelier。骨架照 NovelAI Prompt Studio 的「改了就生成，每一版都记着」：
// 左边版本栏（一版一行：小图 + 改了什么），中间是这一版的图，右边分段写提示词。样子照 user-taste：
// 新空间的字浮在壁纸上、不套卡片；一屏只有一个实心按钮「生成」（琥珀）；作品列表照 PinPix（图就是卡片）。
import { api, confirmDialog, el, post, toast } from '../lib.js';
import { spIcon } from './space-icons.js';
import { enter, stagger } from './motion.js';
import { orderVersions } from './atelier-tree.js';
import { planRefAdds, REF_MAX, splitRefText } from './atelier-refs.js';
import { createCompare, createMaskPainter, createMaterialPicker } from './atelier-tools.js';
import { bindAtelierSongArt } from './music-song-art.js';
import { attachFocusTrapGuard, captureFocusReturn, registerDismissableLayer } from './overlay-primitives.js';

const VERSION = new URL(import.meta.url).search || '';
const CSS_HREF = `/static/space/space-atelier.css${VERSION}`;
const SEGMENTS = [
  ['subject', '主体', '画什么：谁、在做什么。写 {雨天|晴天} 一次画几张时每张各抽一个'],
  ['scene', '场景', '在哪、什么时候、周围有什么'],
  ['style', '画风', '比如 35mm 胶片、XilmO 水彩、干净的日系动画'],
  ['light', '光影镜头', '光从哪来、远近、角度'],
  ['avoid', '不要', '不想出现的东西'],
];
const SIZES = [['1536x1024', '横'], ['1024x1536', '竖'], ['1024x1024', '方']];
const QUALITIES = [['low', '低'], ['medium', '中'], ['high', '高']];
const POLL_MS = 2500;
const ATELIER_HASH = '#/space/atelier';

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
  const h = `${ATELIER_HASH}${q.toString() ? `?${q}` : ''}`;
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

export function createAtelierView({ onPresenceChange = null, onAskNijika = null, onBackToGallery = null } = {}) {
  // ---------- 作品列表（没打开作品时） ----------
  let homeAuthor = '';
  // 「已收藏」按 atelier_images.starred_at 筛选（与听歌曲绘收藏同一套真源）；「已删除」放归档作品（docs/ux-ledger.md F16）
  const FILTERS = [['', '全部'], ['mine', '我画的'], ['nijika', '生成画作'], ['song_art', '曲绘'], ['__starred', '已收藏'], ['__trash', '已删除']];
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
  const homeRetry = el('button', { type: 'button', class: 'atl-ghost', onclick: () => void loadHome() }, '重试');
  const homeStale = el('div', { class: 'atl-home-stale', hidden: true },
    el('span', { role: 'status' }, '列表暂未更新，仍显示上次结果'), homeRetry);
  let homeRetryReturn = null;
  const home = el('div', { class: 'atl-home' },
    el('header', { class: 'atl-home-head' }, el('h2', { class: 'atl-title' }, '画桌'), homeToday, homeFilters, el('span', { class: 'atl-grow' }), homeSearch, homeImport, importFile, homeNew),
    homeGrid, homeStale);

  // ---------- 一个作品 ----------
  const railList = el('ol', { class: 'atl-rail-list' });
  const railBack = el('button', { type: 'button', class: 'atl-ghost atl-back', 'aria-label': '返回作品列表', onclick: () => openHome() }, spIcon('chevronLeft'), '作品');
  const workTitle = el('input', { class: 'atl-work-title', 'aria-label': '作品名', maxlength: '80' });
  const overviewBtn = el('button', { type: 'button', class: 'atl-ghost atl-overview-btn', onclick: () => openOverview() }, '分支总览');
  // 删掉这件作品：先问一句，删了进「已删除」，提示条上能撤销；已删除的作品这里变成「恢复」（docs/ux-ledger.md F16）
  const trashBtn = el('button', { type: 'button', class: 'atl-ghost atl-trash-btn', onclick: () => { void toggleArchived(); } }, '删掉');
  const rail = el('nav', { class: 'atl-rail', 'aria-label': '版本' }, el('div', { class: 'atl-rail-head' }, railBack, el('span', { class: 'atl-rail-acts' }, overviewBtn, trashBtn)), workTitle, railList);
  const overviewBody = el('div', { class: 'atl-ov-body' });
  const overview = el('div', { class: 'atl-overview', hidden: true, role: 'dialog', 'aria-modal': 'true', 'aria-label': '分支总览' },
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
  const songArtBtn = el('button', {
    type: 'button',
    class: 'atl-chip',
    title: '把这张图设为当前正在播放歌曲的曲绘',
    onclick: () => { void bindCurrentSongArt(); },
  }, '设为曲绘');
  const askHerBtn = typeof onAskNijika === 'function'
    ? el('button', {
      type: 'button',
      class: 'atl-chip',
      title: '把当前作品和版本带给小夏一起改',
      onclick: () => {
        if (!work?.work) return;
        const img = shownImage();
        const title = work.work.title || '画桌作品';
        onAskNijika({
          area: '画桌',
          title,
          scope: { area: 'atelier', object: `work:${work.work.id}/version:${currentId || 0}${img ? `/image:${img.id}` : ''}` },
          focus: { app_label: '画桌', title },
          focusInput: true,
        });
      },
    }, '请她改图')
    : null;
  const stageTools = el('div', { class: 'atl-tools' }, baseBtn, paintBtn, cmpBtn, mountBtn, songArtBtn, askHerBtn, starBtn, exportBtn, openBtn);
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
  const nMinus = el('button', { type: 'button', class: 'atl-step', 'aria-label': '少画一张', onclick: () => { setN(params.n - 1); markDirty(); } }, '−');
  const nPlus = el('button', { type: 'button', class: 'atl-step', 'aria-label': '多画一张', onclick: () => { setN(params.n + 1); markDirty(); } }, '+');
  const refsBox = el('div', { class: 'atl-refs' });
  const refFile = el('input', { type: 'file', accept: 'image/png,image/jpeg,image/webp', multiple: true, hidden: true });
  const refAdd = el('button', { type: 'button', class: 'atl-ghost atl-ref-add', onclick: () => refFile.click() }, '+ 参考图');
  const refUrl = el('input', {
    class: 'atl-ref-url', type: 'text', inputmode: 'url', autocomplete: 'off', spellcheck: 'false',
    placeholder: '贴图片地址，多张用空格隔开',
    'aria-label': `参考图地址，一次可放 1 到 ${REF_MAX} 张`,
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
      el('span', { class: 'atl-ref-hint' }, `一次可放 1 到 ${REF_MAX} 张：https 网上的图，或站里已有的图`),
      refsBox, refAdd, refFile, refUrl, refUrlAdd),
    el('div', { class: 'atl-go-row' }, goBtn, goNote));
  const desk = el('div', { class: 'atl-desk', hidden: true }, rail, stage, editor);

  const lbImg = el('img', { class: 'atl-lb-img', alt: '' });
  const lbClose = el('button', { type: 'button', class: 'atl-chip atl-lb-close', 'aria-label': '退出全屏查看',
    onclick: (e) => { e.stopPropagation(); closeLightbox(); } }, spIcon('close'));
  const lightbox = el('div', { class: 'atl-lightbox', hidden: true, role: 'dialog', 'aria-modal': 'true', 'aria-label': '全屏看',
    onclick: () => closeLightbox() }, lbImg, lbClose);

  const galleryBack = onBackToGallery && el('button', {
    type: 'button', class: 'atl-gallery-back', onclick: onBackToGallery,
  }, spIcon('chevronLeft'), '回看图');
  const root = el('section', { class: 'sp-atelier', 'aria-label': '画桌' }, galleryBack, home, desk, overview, lightbox);

  // ---------- 状态 ----------
  let works = [];
  let work = null;          // GET /api/atelier/works/{id} 的结果
  let currentId = 0;        // 选中的版本
  let workRequest = 0, refreshRequest = 0;
  const pendingStars = new Set();
  const workReads = new Set();
  const titleSaves = new Map();  // 每个作品独立串行；同作连续改名只保留尚未发送的最新值
  let localTitleRevision = 0;
  const displayedTitle = () => titleSaves.get(work.work.id)?.latest?.name ?? (work.work.title || '');
  let editorEpoch = 0;      // 只在换作品、切版或回列表时失效的编辑上下文
  let imageIdx = 0;
  let params = { size: '1536x1024', quality: 'high', n: 1 };
  let refs = [];            // [{image_id, role, thumb_url}]
  let dirty = false;
  let draftEdit = 0;
  let busy = false;
  let pollTimer = 0;
  let searchTimer = 0;
  let loadedOnce = false;
  let painting = false;
  let comparing = 0;        // 对比时另一版的编号
  // 涂改中 / 提示词未提交时她想打开别的作品或另一版：先记着，放开后再开，别冲笔迹或草稿（ref ref）
  let pendingOpenWhilePaint = null;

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
    draftEdit += 1;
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
  let homeRequest = 0;
  async function loadHome() {
    clearTimeout(searchTimer);
    const request = ++homeRequest;
    const q = homeSearch.value.trim();
    const scope = JSON.stringify([homeAuthor, q]);
    if (homePaintScope!==scope) homeStale.hidden=true;
    const qs = new URLSearchParams({ limit: '100' });
    if (q) qs.set('q', q);
    if (homeAuthor === '__trash') qs.set('archived', '1');
    else if (homeAuthor === '__starred') qs.set('starred', '1');
    else if (homeAuthor) qs.set('author', homeAuthor);
    try {
      const out = await api(`/api/atelier/works?${qs}`);
      if (request !== homeRequest) return;
      works = out.works || [];
      homeToday.textContent = `今天画了 ${out.today ?? 0} 张`;
      paintHome();
      const restoreRetryFocus = document.activeElement === homeRetry;
      homeStale.hidden = true;
      if (restoreRetryFocus) (homeRetryReturn?.isConnected ? homeRetryReturn : homeSearch).focus({preventScroll:true});
      homeRetryReturn = null;
    } catch (err) {
      if (request !== homeRequest) return;
      if (homePaintScope === scope && homeTiles.size) {
        if (homeGrid.contains(document.activeElement)) homeRetryReturn = document.activeElement;
        homeStale.hidden = false;
        return;
      }
      homeStale.hidden = true;
      homeRetryReturn = null;
      clearHomeTiles();
      homeGrid.replaceChildren(
        el('div', { class: 'atl-empty' },
          el('p', {}, `作品读不到：${err?.message || '连不上'}`),
          el('button', { type: 'button', class: 'sp-chip-btn', onclick: () => void loadHome() }, '重试')),
      );
    }
  }

  let homePaintScope = null;
  const homeTiles = new Map();
  function clearHomeTiles() {
    homeTiles.clear();
    homePaintScope = null;
  }

  function paintHome() {
    if (!works.length) {
      clearHomeTiles();
      homeGrid.replaceChildren(el('p', { class: 'atl-empty' }, homeSearch.value.trim() ? `没找到和「${homeSearch.value.trim()}」匹配的作品`
        : homeAuthor === '__trash' ? '「已删除」里是空的。'
          : homeAuthor === '__starred' ? '还没有收藏的图。听歌时点曲绘旁的星标，或在画桌里点「收藏」都会收进来。'
            : '还没有作品。点「新画一张」开始。'));
      return;
    }
    const scope = JSON.stringify([homeAuthor, homeSearch.value.trim()]);
    const animate = scope !== homePaintScope;
    homePaintScope = scope;
    const active = document.activeElement;
    const heldFocus = homeGrid.contains(active) && active?.classList.contains('atl-tile') ? active : null;
    const keep = new Set();
    const added = [];
    let cursor = homeGrid.firstElementChild;
    for (const w of works) {
      if (keep.has(w.id)) continue;
      keep.add(w.id);
      const verCount = Number(w.version_count ?? w.versions?.length ?? 0);
      const note = [verCount > 0 ? `${verCount} 版` : '', w.starred_count > 0 ? '已收藏' : '', w.updated_at ? ago(w.updated_at) : ''].filter(Boolean).join(' · ');
      const title = w.title || '未命名';
      const badge = w.awaiting ? '待确认' : (w.author === 'nijika' ? '生成画作' : w.author === 'song_art' ? '曲绘' : '');
      let item = homeTiles.get(w.id);
      if (!item) {
        const button = el('button', { type: 'button', class: 'atl-tile',
          onclick: () => openWork(w.id, { version: item.version }),
        });
        const node = el('div', { class: 'atl-tile-item', role: 'listitem' }, button);
        const caption = el('span', { class: 'atl-tile-cap' });
        item = { node, button, caption, cover: undefined, mark: null, label: '' };
        button.append(caption);
        homeTiles.set(w.id, item);
        added.push(button);
      }
      item.version = homeAuthor === '__starred' ? (w.starred_version_id || 0) : 0;
      const cover = w.cover_url || '';
      if (item.cover !== cover) {
        item.media?.remove();
        item.media = cover ? el('img', { src: cover, alt: '', loading: 'lazy', decoding: 'async' })
          : el('span', { class: 'atl-tile-blank' }, '还没画');
        item.button.prepend(item.media);
        item.button.toggleAttribute('data-blank', !cover);
        item.cover = cover;
      }
      if (item.badge !== badge) {
        item.mark?.remove();
        item.mark = badge ? el('span', { class: `atl-badge${w.awaiting ? ' is-ask' : ''}` }, badge) : null;
        if (item.mark) item.button.insertBefore(item.mark, item.caption);
        item.badge = badge;
      }
      const label = JSON.stringify([title,note]);
      if (item.label !== label) {
        item.button.setAttribute('aria-label', title);
        item.caption.replaceChildren(el('b', {}, title), ...(note ? [el('small', { class: 'num' }, note)] : []));
        item.label = label;
      }
      if (item.node !== cursor) homeGrid.insertBefore(item.node, cursor);
      cursor = item.node.nextElementSibling;
    }
    for (const [id, item] of homeTiles) {
      if (!keep.has(id)) { item.node.remove(); homeTiles.delete(id); }
    }
    homeGrid.querySelector('.atl-empty')?.remove();
    if (heldFocus && document.activeElement !== heldFocus) {
      (heldFocus.isConnected ? heldFocus : homeSearch).focus({ preventScroll: true });
    }
    if (animate) stagger(added.slice(0, 12), { step: 18 });
  }

  function openHome() {
    closeLightbox();
    closeOverview();
    workRequest += 1;
    editorEpoch += 1;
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
    onPresenceChange?.({ label: '画桌', focusCard: null });
    loadHome();
  }

  let creatingWork = false;
  async function newWork() {
    if (creatingWork) return;
    const ownsHome = captureNewWorkIntent();
    creatingWork = true;
    homeNew.setAttribute('aria-disabled', 'true');
    try {
      const made = await post('/api/atelier/works', { segments: {}, params: { size: '1536x1024', quality: 'high', n: 1 } });
      if (ownsHome()) {
        await openWork(made.work.id, { data: made, focus: true });
      } else if (onAtelier()) {
        toast('已新建作品', 'ok', { action: { label: '打开新作品', run: () => {
          if (onAtelier()) openGuarded(made.work.id, { data: made, focus: true });
        } } });
        if (!work) void loadHome();
      } else {
        toast('已新建作品，可以回画桌查看');
      }
    } catch (err) {
      toast(err?.message || '没建成', 'error');
    } finally {
      creatingWork = false;
      homeNew.removeAttribute('aria-disabled');
    }
  }

  // ---------- 一个作品 ----------
  function imagesIn(data) {
    return (data?.versions || []).flatMap(version => version.images || []);
  }

  async function readWork(id) {
    // Only receipts that settle during this read can outdate its snapshot.
    const receipts = new Map();
    workReads.add(receipts);
    try {
      const data = await api(`/api/atelier/works/${id}`);
      if (receipts.size) {
        for (const img of imagesIn(data)) {
          if (receipts.has(img.id)) img.starred = receipts.get(img.id);
        }
      }
      return data;
    } finally { workReads.delete(receipts); }
  }

  async function openWork(id, { data = null, version = 0, focus = false } = {}) {
    const request = ++workRequest;
    let next;
    try {
      next = data || await readWork(id);
    } catch (err) {
      if (request !== workRequest) return;
      toast(err?.message || '这个作品读不到', 'error');
      openHome();
      return;
    }
    if (request !== workRequest) return;
    closeLightbox();
    closeOverview();
    work = next;
    home.hidden = true;
    desk.hidden = false;
    const latest = [...work.versions].sort((a, b) => b.id - a.id)[0];
    selectVersion(version || data?.version_id || latest?.id || 0, { force: true });
    workTitle.value = displayedTitle();
    trashBtn.textContent = work.work.archived ? '恢复' : '删掉';
    onPresenceChange?.({
      label: `画桌 · ${work.work.title || '未命名'}`,
      focusCard: {
        kind: 'atelier_work',
        id: `${work.work.id}:${currentId || 0}`,
        title: `画桌 · ${work.work.title || '未命名'}`,
      },
    });
    enter(desk, { from: 'rise', dist: 8 });
    if (focus) fields.subject.focus();
    schedulePoll();
  }

  async function setArchived(id, archived) {
    const receipt = await api(`/api/atelier/works/${id}`, {
      method: 'PATCH', body: JSON.stringify({ archived }), headers: { 'Content-Type': 'application/json' },
    });
    if (receipt?.work?.id !== id || receipt.work.archived !== archived) throw new Error('没收到这件作品的状态回执');
  }

  function reflectArchived(id, archived, visit = null) {
    if (archived && visit === workRequest && work?.work?.id === id) openHome();
    else if (work?.work?.id === id) {
      // 回执只确认归档位，不替换已打开的版本，也不重进旧作品。
      work.work.archived = archived;
      trashBtn.textContent = archived ? '恢复' : '删掉';
      refreshRequest += 1;
      schedulePoll();
    } else if (!home.hidden) void loadHome();
  }

  let archiveBusy = false;
  async function toggleArchived() {
    if (!work?.work || archiveBusy) return;
    archiveBusy = true;
    const { id, title, archived: wasArchived } = work.work;
    const name = title || '未命名';
    const archived = !wasArchived;
    const visit = workRequest;
    try {
      await setArchived(id, archived);
      reflectArchived(id, archived, visit);
      if (wasArchived) toast(`「${name}」恢复了`);
      else toast(`删掉了「${name}」`, 'ok', {
        action: {
          label: '撤销',
          run: async () => {
            try { await setArchived(id, false); reflectArchived(id, false); }
            catch (err) { toast(err?.message || '没撤销成', 'error'); }
          },
        },
      });
    } catch (err) {
      toast(err?.message || (wasArchived ? '没恢复成，请稍后再试' : '没删掉，请稍后再试'), 'error');
    } finally {
      archiveBusy = false;
    }
  }

  let pollFails = 0;
  async function refresh() {
    if (!work) return;
    // 涂改或未提交草稿中别重拉覆盖输入态（ref），但仍保持后台轮询，草稿交完或清掉后自动续拉
    if (holdingAtelierDraft()) { schedulePoll(); return; }
    const workId = work.work.id;
    const opened = workRequest, request = ++refreshRequest;
    const stillCurrent = () => opened === workRequest && request === refreshRequest && work?.work?.id === workId;
    try {
      const next = await readWork(workId);
      if (!stillCurrent() || next?.work?.id !== workId || !Array.isArray(next.versions)) return;
      if (holdingAtelierDraft()) { schedulePoll(); return; }
      pollFails = 0;
      const before = current()?.images || [];
      const viewedId = before[imageIdx]?.id;
      const wasFollowing = imageIdx >= before.length - 1;
      work = next;
      const images = current()?.images || [];
      const viewedIndex = images.findIndex((img) => img.id === viewedId);
      // 新图继续跟到最后一张；翻回旧图时，轮询不抢走正在看的图。
      imageIdx = (wasFollowing && images.length > before.length) || viewedIndex < 0
        ? Math.max(0, images.length - 1) : viewedIndex;
      paintRail();
      paintStage();
      syncGo();
      schedulePoll();
    } catch (err) {
      if (!stillCurrent()) return;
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
    editorEpoch += 1;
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
    // 用户自己切版等于放弃未提交提示词：放开她寄存的切作品（ref）
    if (heldDirty) flushPendingOpen();
  }

  function railThumb(v) {
    const img = v.images[v.images.length - 1];
    if (img) return el('img', { class: 'atl-rail-thumb', src: img.thumb_url, alt: '', loading: 'lazy' });
    const state = v.job?.state;
    const word = state === 'queued' ? '排队' : state === 'running' ? '在画' : state === 'failed' ? '没画成' : state === 'awaiting' ? '等你点头' : '草稿';
    return el('span', { class: 'atl-rail-thumb is-empty', 'data-state': state || 'draft' }, word);
  }

  let railSignature = '';
  function paintRail() {
    if (!work) return;
    if (document.activeElement !== workTitle && workTitle.value !== displayedTitle()) workTitle.value = displayedTitle();
    const ordered = orderVersions(work.versions).reverse();   // 新的在上
    const rows = ordered.map(({v, depth}) => ({
      v, depth, meta: `${v.images.length ? `${v.images.length} 张 · ` : ''}${ago(v.created_at)}`,
    }));
    const signature = JSON.stringify([work.work.id, currentId, comparing, rows.map(({v, depth, meta}) =>
      [v.id, depth, v.change, v.job?.state, v.images.at(-1)?.thumb_url, meta])]);
    if (signature === railSignature) return;
    railSignature = signature;
    const focusedId = railList.contains(document.activeElement) ? document.activeElement.dataset.versionId : null;
    railList.replaceChildren(...rows.map(({ v, depth, meta }) => el('li', {
      class: 'atl-rail-item', 'data-current': v.id === currentId ? '1' : null, 'data-other': v.id === comparing ? '1' : null,
      style: `--depth:${Math.min(depth, 4)}`,
    }, el('button', {
      type: 'button', class: 'atl-rail-btn', 'data-version-id': String(v.id),
      'aria-current': v.id === currentId ? 'true' : null, onclick: () => selectVersion(v.id), title: v.change,
    },
      railThumb(v),
      el('span', { class: 'atl-rail-text' },
        el('span', { class: 'atl-rail-change' }, v.change || '第一版'),
        el('small', { class: 'atl-rail-meta num' }, meta))))));
    if (focusedId) {
      const buttons = [...railList.querySelectorAll('.atl-rail-btn')];
      (buttons.find(b => b.dataset.versionId === focusedId) ||
        buttons.find(b => b.dataset.versionId === String(currentId)) || railBack).focus({preventScroll:true});
    }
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
    }
    paintStar(img);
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
    paintStageDots(imgs);
  }

  function paintStageDots(imgs) {
    const entries = imgs.length > 1 ? imgs : [];
    const old = new Map([...stageDots.children].map((button) => [button.dataset.imageId, button]));
    entries.forEach((img, index) => {
      const key = String(img.id);
      let button = old.get(key);
      old.delete(key);
      if (!button) {
        button = el('button', {
          type: 'button', class: 'atl-dot', 'data-image-id': key,
          onclick: () => {
            const found = current()?.images.findIndex((im) => im.id === img.id);
            if (found == null || found < 0 || found === imageIdx) return;
            imageIdx = found;
            paintStage();
          },
        }, el('img', { alt: '' }));
      }
      const label = `第 ${index + 1} 张`;
      if (button.getAttribute('aria-label') !== label) button.setAttribute('aria-label', label);
      if (index === imageIdx) {
        if (button.getAttribute('aria-current') !== 'true') button.setAttribute('aria-current', 'true');
      } else if (button.hasAttribute('aria-current')) {
        button.removeAttribute('aria-current');
      }
      const thumb = button.firstElementChild;
      if (thumb.getAttribute('src') !== img.thumb_url) thumb.src = img.thumb_url;
      if (stageDots.children[index] !== button) stageDots.insertBefore(button, stageDots.children[index] || null);
    });
    for (const button of old.values()) button.remove();
  }

  function refCount() {
    return refs.filter((r) => r.role !== 'mask').length;
  }

  function paintRefs() {
    refsBox.replaceChildren(...refs.filter((r) => r.role !== 'mask').map((r) => el('span', { class: 'atl-ref', title: r.role === 'base' ? '底图' : '参考图' },
      el('img', { src: r.thumb_url, alt: '' }),
      el('small', {}, r.role === 'base' ? '底图' : '参考'),
      el('button', { type: 'button', class: 'atl-ref-x', 'aria-label': '去掉这张', onclick: () => { refs = refs.filter((x) => x !== r && !(r.role === 'base' && x.role === 'mask')); paintRefs(); markDirty(); } }, '×'))));
    const full = refCount() >= REF_MAX;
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

  let refUploadEpoch = -1;

  refFile.addEventListener('change', async () => {
    const files = [...(refFile.files || [])];
    refFile.value = '';
    const epoch = editorEpoch;
    if (!files.length || refUploadEpoch === epoch) return;
    const plan = planRefAdds(refCount(), files.length);
    if (!plan.ok) {
      if (plan.message) toast(plan.message, 'error');
      return;
    }
    refUploadEpoch = epoch;
    try {
      const ups = [];
      for (const file of files) {
        ups.push(await api('/api/atelier/images', { method: 'POST', body: file, headers: { 'Content-Type': file.type || 'image/png' } }));
        if (epoch !== editorEpoch) return;
      }
      // 一次选了多张：全部当参考图。只选一张时仍和原来一样，第一张没有底图就当底图。
      placeRefs(ups, { allRef: plan.allRef });
    } catch (err) {
      if (epoch === editorEpoch) toast(err?.message || '没传上', 'error');
    } finally {
      if (refUploadEpoch === epoch) refUploadEpoch = -1;
    }
  });

  async function addRefUrls() {
    const epoch = editorEpoch;
    const draft = refUrl.value;
    const items = splitRefText(draft);
    const plan = planRefAdds(refCount(), items.length);
    if (!plan.ok) {
      if (plan.message) toast(plan.message, 'error');
      return;
    }
    if (refUploadEpoch === epoch) return;
    refUploadEpoch = epoch;
    try {
      const out = await post('/api/atelier/images', items.length === 1 ? { url: items[0] } : { urls: items });
      if (epoch !== editorEpoch) return;
      const ups = out.images || [out];
      if (ups.length !== items.length) {
        toast(`一次最多放 ${REF_MAX} 张，少放几张再试`, 'error');
        return;
      }
      placeRefs(ups, { allRef: true });
      if (refUrl.value === draft) refUrl.value = '';
    } catch (err) {
      if (epoch === editorEpoch) toast(err?.message || '这张图没放上', 'error');
    } finally {
      if (refUploadEpoch === epoch) refUploadEpoch = -1;
    }
  }

  refUrl.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter' && !ev.isComposing && ev.keyCode !== 229) { ev.preventDefault(); addRefUrls(); }
  });

  async function generate() {
    const v = current();
    if (!work || !v || busy) return;
    const epoch = editorEpoch;
    const sourceWork = work.work.id;
    const submittedEdit = draftEdit;
    const titleRevision = localTitleRevision;
    const segments = Object.fromEntries(SEGMENTS.map(([k]) => [k, fields[k].value]));
    const submittedParams = { ...params };
    let submittedRefs = refs.map(({ image_id, role }) => ({ image_id, role }));
    busy = true;
    syncGo();
    try {
      if (painting) {
        if (!painter.painted) { toast('还没涂要重画的地方', 'error'); return; }
        const blob = await painter.toBlob();
        if (epoch !== editorEpoch || !painting) return;
        const up = await api('/api/atelier/images', { method: 'POST', body: blob, headers: { 'Content-Type': 'image/png' } });
        if (epoch !== editorEpoch || !painting) return;
        submittedRefs = [...submittedRefs.filter((r) => r.role !== 'mask'), { image_id: up.id, role: 'mask' }];
      }
      const out = await post('/api/atelier/versions', {
        parent_id: v.id,
        segments,
        params: submittedParams,
        refs: submittedRefs,
        generate: true,
        in_place: true,     // 这一版还没画过：就地改它再画；画过了：后端在它下面新建一版
      });
      if (epoch !== editorEpoch || draftEdit !== submittedEdit) {
        // 原版已经提交；只更新同一作品的版本栏，不抢回编辑器或改新草稿。
        const submitted = out?.versions?.find((item) => item.id === out.version_id);
        if (work?.work?.id === sourceWork && submitted) {
          const versions = work.versions;
          work.versions = versions.some((item) => item.id === submitted.id)
            ? versions.map((item) => item.id === submitted.id ? submitted : item)
            : [...versions, submitted];
          paintRail();
          schedulePoll();
        }
        toast(epoch === editorEpoch ? '上一稿已提交，新改动保留' : '已提交到原版本');
        return;
      }
      if (titleRevision !== localTitleRevision && out.work.id === work?.work?.id) out.work.title = work.work.title;
      work = out;
      dirty = false;
      if (painting) stopPaint();
      else flushPendingOpen();
      selectVersion(out.version_id, { force: true });
      schedulePoll();
    } catch (err) {
      toast(epoch === editorEpoch ? (err?.message || '没排上') : '原版本没排上，切回去可以重试', 'error');
    } finally {
      busy = false;
      syncGo();
    }
  }

  async function saveTitle() {
    if (!work) return;
    const workId = work.work.id;
    const name = workTitle.value.trim();
    const active = titleSaves.get(workId);
    if (!name || name === (active?.latest.name ?? work.work.title)) return;
    const intent = { name };
    if (active) { active.latest = intent; return; }
    const lane = { latest: intent };
    titleSaves.set(workId, lane);
    let sent;
    do {
      sent = lane.latest;
      try {
        const receipt = await api(`/api/atelier/works/${workId}`, {
          method: 'PATCH', body: JSON.stringify({ title: sent.name }), headers: { 'Content-Type': 'application/json' },
        });
        // 回的是整份快照，但改名只能写入标题；旧回包不能切换作品或覆盖后来的版本/生成结果。
        if (receipt?.work?.id !== workId || typeof receipt.work.title !== 'string') throw new Error('没收到新的作品名');
        if (work?.work?.id !== workId) continue;
        const title = receipt.work.title;
        work.work.title = title;
        localTitleRevision += 1;
        refreshRequest += 1;
        schedulePoll();
        if (lane.latest !== sent) continue;
        if (document.activeElement !== workTitle && workTitle.value.trim() === sent.name) workTitle.value = title;
        onPresenceChange?.({
          label: `画桌 · ${title}`,
          focusCard: { kind: 'atelier_work', id: `${workId}:${currentId || 0}`, title: `画桌 · ${title}` },
        });
      } catch (err) {
        if (lane.latest === sent && work?.work?.id === workId) toast(err?.message || '名字没改成', 'error');
      }
    } while (lane.latest !== sent);
    titleSaves.delete(workId);
  }
  workTitle.addEventListener('change', saveTitle);
  workTitle.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); workTitle.blur(); } });

  const shownImage = () => current()?.images?.[imageIdx] || null;

  async function mountCurrent() {
    const img = shownImage();
    if (!img) return;
    mountBtn.disabled = true;
    try {
      await post(`/api/atelier/images/${img.id}/mount`, {});
      try { localStorage.removeItem('hk.space.wallpaper'); } catch { /* ignore */ }
      window.dispatchEvent(new CustomEvent('hakoniwa:wallpaper-changed'));
      toast('挂上了，上一张能在看图页退回');
    } catch (err) {
      toast(err?.message || '没挂上', 'error');
    } finally {
      mountBtn.disabled = false;
    }
  }

  let songArtBusy = false;
  async function bindCurrentSongArt() {
    const img = shownImage();
    if (!img || songArtBusy) return;
    songArtBusy = true;
    songArtBtn.disabled = true;
    try {
      const out = await bindAtelierSongArt(img.id);
      if (!out || out.ok === false) {
        toast((out && out.error) || '没设上曲绘', 'error');
        return;
      }
      if (out.isolated) {
        toast(out.title ? `已设为《${out.title}》的竖屏主封面（桌面听歌已自动隔离）` : '已设为竖屏主封面（桌面听歌已自动隔离）');
      } else {
        toast(out.title ? `已设为《${out.title}》的曲绘` : '已设为当前歌曲的曲绘');
      }
    } catch (err) {
      toast(err?.message || '没设上曲绘', 'error');
    } finally {
      songArtBusy = false;
      songArtBtn.disabled = false;
    }
  }

  function paintStar(img = shownImage()) {
    const starred = Boolean(img?.starred);
    starBtn.classList.toggle('is-on', starred);
    starBtn.setAttribute('aria-pressed', String(starred));
    starBtn.setAttribute('aria-disabled', String(Boolean(img && pendingStars.has(img.id))));
    const label = starred ? '已收藏' : '收藏';
    if (starBtn.textContent !== label) starBtn.textContent = label;
  }

  async function starCurrent() {
    const img = shownImage();
    if (!img || pendingStars.has(img.id)) return;
    const id = img.id;
    pendingStars.add(id);
    paintStar(img);
    try {
      const out = await post(`/api/atelier/images/${id}/star`, { on: !img.starred });
      if (typeof out?.starred !== 'boolean') throw new Error('没有收到收藏结果');
      const matching = imagesIn(work).find(candidate => candidate.id === id);
      if (matching) matching.starred = out.starred;
      for (const receipts of workReads) receipts.set(id, out.starred);
    } catch (err) {
      toast(err?.message || '没收藏上', 'error');
    } finally {
      pendingStars.delete(id);
      if (shownImage()?.id === id) paintStar();
    }
  }

  let jobActionBusy = false;
  async function approveJob() {
    const job = current()?.job;
    if (!job || jobActionBusy) return;
    jobActionBusy = true;
    try {
      await post(`/api/atelier/jobs/${job.id}/approve`, {});
      await refresh();
    } catch (err) {
      toast(err?.message || '没排上', 'error');
    } finally {
      jobActionBusy = false;
    }
  }

  async function rejectJob() {
    const job = current()?.job;
    if (!job || jobActionBusy) return;
    jobActionBusy = true;
    try {
      await post(`/api/atelier/jobs/${job.id}/cancel`, {});
      await refresh();
    } catch (err) {
      toast(err?.message || '没取消掉', 'error');
    } finally {
      jobActionBusy = false;
    }
  }

  /** 分支总览：一行一条分支（第一版到某个最末一版），照参考项目把分支铺开看。 */
  function showAtelierOverlay(element, close, first, fallback) {
    const restore = captureFocusReturn({fallbackEl: fallback});
    element.hidden = false;
    desk.inert = true;
    if (galleryBack) galleryBack.inert = true;
    const unregister = registerDismissableLayer({element, onDismiss: close});
    const releaseFocusTrap = attachFocusTrapGuard(element);
    first?.focus({preventScroll: true});
    return () => {
      unregister();
      releaseFocusTrap();
      element.hidden = true;
      desk.inert = false;
      if (galleryBack) galleryBack.inert = false;
      restore({closedContainer: element});
    };
  }

  let dismissOverview = null, dismissLightbox = null;
  function openOverview() {
    if (!work || !overview.hidden) return;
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
    const first = overviewBody.querySelector('[data-current="1"]') || overviewBody.querySelector('button') || overview.querySelector('button');
    dismissOverview = showAtelierOverlay(overview, closeOverview, first, overviewBtn);
  }

  function closeOverview() {
    dismissOverview?.();
    dismissOverview = null;
  }

  const onAtelier = () => root.isConnected
    && (location.hash === ATELIER_HASH || location.hash.startsWith(`${ATELIER_HASH}?`));
  let newWorkIntent = 0;
  function captureNewWorkIntent() {
    const intent = ++newWorkIntent;
    const opened = workRequest;
    const epoch = editorEpoch;
    const startHash = location.hash;
    const startAuthor = homeAuthor;
    const startQuery = homeSearch.value;
    return () => intent === newWorkIntent && opened === workRequest && epoch === editorEpoch
      && startHash === location.hash && startAuthor === homeAuthor && startQuery === homeSearch.value
      && onAtelier() && !home.hidden && !holdingAtelierDraft();
  }
  importFile.addEventListener('change', async () => {
    const file = importFile.files?.[0];
    importFile.value = '';
    if (!file) return;
    const ownsHome = captureNewWorkIntent();
    try {
      const out = await api('/api/atelier/import', { method: 'POST', body: file, headers: { 'Content-Type': file.type || 'image/png' } });
      const message = out.restored ? '提示词还原回来了' : '这张图没带提示词，已当底图开了新作品';
      if (!ownsHome()) {
        // The import still completed, but it must not replace a later navigation or draft.
        if (onAtelier()) {
          toast(message, 'ok', { action: { label: '打开导入作品', run: () => {
            if (onAtelier()) openGuarded(out.work.id, { data: out });
          } } });
          if (!work) void loadHome();
        } else {
          toast('导入已完成，可以回画桌查看');
        }
        return;
      }
      toast(message);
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
    pendingOpenWhilePaint = null;
    if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
      window.__hkAtelierPendingOpen = 0;
    }
  }

  function flushPendingOpen() {
    const pending = pendingOpenWhilePaint;
    pendingOpenWhilePaint = null;
    if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
      window.__hkAtelierPendingOpen = 0;
      if (pending) window.__hkAtelierFlushedOpen = pending.id;
    }
    if (pending?.id) {
      queueMicrotask(() => { void openWork(pending.id, pending.version ? { version: pending.version } : {}); });
    }
  }

  /** 涂改/未提交提示词，或搜框/作品名/素材名/参考图地址/段文正在打字（ref / ref / ref） */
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

  /** 她 / 外壳要打开作品或版本：涂改、未提交提示词、或搜框/作品名打字中则寄存（ref ref / ref） */
  function openGuarded(id, opts = {}) {
    const want = Number(id) || 0;
    const wantVer = Number(opts?.version || 0);
    if (!want) return false;
    const curWorkId = Number(work?.work?.id || 0);
    if (holdingAtelierDraft()) {
      if (want === curWorkId && (!wantVer || wantVer === currentId)) return true;
      pendingOpenWhilePaint = { id: want, version: wantVer };
      if (typeof window !== 'undefined' && window.__hkForceSpaceStream) {
        window.__hkAtelierPendingOpen = want;
      }
      return false;
    }
    if (want === curWorkId && wantVer && work.versions.some((x) => x.id === wantVer)) {
      selectVersion(wantVer, { force: true });
      return true;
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
    if (compare.open) compare.focus();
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
    const returnFocus = compare.root.contains(document.activeElement);
    comparing = 0;
    stage.dataset.comparing = '';
    compare.hide();
    paintRail();
    if (returnFocus) cmpBtn.focus({ preventScroll: true });
  }

  function openLightbox() {
    const img = shownImage();
    if (!img || !lightbox.hidden) return;
    // 全屏看图：先收起说话栏，别压在画上（ref）
    try { window.dispatchEvent(new CustomEvent('hakoniwa:dismiss-speak-bar')); } catch { /* ignore */ }
    lbImg.src = img.url;
    dismissLightbox = showAtelierOverlay(lightbox, closeLightbox, lbClose, stageFrame);
  }

  function closeLightbox() {
    if (lightbox.hidden) return;
    dismissLightbox?.();
    dismissLightbox = null;
    lbImg.removeAttribute('src');
  }

  homeSearch.addEventListener('input', () => {
    ++homeRequest;
    clearTimeout(searchTimer);
    searchTimer = setTimeout(loadHome, 250);
  });

  const onChanged = (ev) => {
    if (!root.isConnected) return;
    // 涂改中：不换作品、不重拉、不停笔（ref）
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
  const onVisibility = () => {
    if (!root.isConnected) {
      document.removeEventListener('visibilitychange', onVisibility);
      return;
    }
    if (document.visibilityState === 'visible' && work && !painting && !holdingAtelierDraft()) {
      refresh();
    }
  };
  document.addEventListener('visibilitychange', onVisibility);

  return {
    root,
    reveal() {
      loadStyles();
      const p = hashParams();
      const wantWork = Number(p.get('work') || 0);
      const wantVersion = Number(p.get('v') || 0);
      const wantFilter = p.get('filter') || '';
      if (!wantWork && wantFilter === 'starred' && homeAuthor !== '__starred') {
        homeAuthor = '__starred';
        for (const b of homeFilters.querySelectorAll('.atl-filter')) b.setAttribute('aria-selected', String(b.dataset.author === homeAuthor));
      }
      if (wantWork && wantWork !== work?.work?.id) openGuarded(wantWork, { version: wantVersion });
      else if (!wantWork && (!loadedOnce || work || wantFilter === 'starred') && !holdingAtelierDraft()) openHome();
      else if (work && wantVersion && wantVersion !== currentId && work.versions.some((x) => x.id === wantVersion)) openGuarded(work.work.id, { version: wantVersion });
      else if (work && !holdingAtelierDraft()) refresh();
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
      if (e.target?.matches?.('.atl-cmp-range')) return false;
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
    refresh: () => (work ? refresh() : loadHome()),
    getTalkContext() {
      if (work?.work?.id) {
        const img = shownImage();
        const ttl = work.work.title || '未命名作品';
        return {
          area: '画桌',
          title: ttl,
          scope: { area: 'atelier', object: `work:${work.work.id}/version:${currentId || 0}${img ? `/image:${img.id}` : ''}` },
          focus: { app_label: '画桌', title: ttl },
        };
      }
      return { area: '画桌', title: '画桌', scope: { area: 'atelier', object: '' } };
    },
  };
}
