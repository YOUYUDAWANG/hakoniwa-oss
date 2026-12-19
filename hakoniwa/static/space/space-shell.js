// 四态光学空间总控壳层（space-shell.js）
// 1. 严守三段式视口骨架（grid-template-rows: auto minmax(0, 1fr) auto），彻底根绝顶栏/底栏与内容遮挡。
// 2. 遵循 modern-web-guidance (same-document-transitions)：姿态与卡带切换走 View Transitions API，并尊重系统「减弱动态」。
// 3. 实时监听 /api/space/stream（desk_patch / cartridge_patch / wallpaper_patch / space_action / space_control_miss / resource_changed）与共处意识上报 /api/space/presence。

import { api, el, post, toast } from '../lib.js';
import { spIcon } from './space-icons.js';
import { installWorkShelf } from './work-shelf.js';
import { enter, reduced as motionReduced, slideIndicator } from './motion.js';
import {
  fetchDeskState,
  fetchObservatorySnapshot,
  rollbackDeskState,
  markDeskCard,
  updateStageCartridge,
  syncPresence,
  normalizeDesk,
  isFixtureMode,
} from './space-api.js';
import { createDecideCenter, createDecideArrivalPolicy, embedDecision, recheckDeskReplies } from './decide-sheet.js';
import { createDeskBriefCenter } from './brief-popup.js';
import { createStageBackdrop, STAGE_CARTRIDGES, applyArtToneMetrics } from './stage-fx.js';
import { createSearchCatalog } from './search-jump.js';
import { chooseWallpaper, WALLPAPER_KEY } from './wallpaper-choice.js';
import {
  consumeBootstrapField, ensureSpaceStylesheets, ensurePostureCss,
  loadedModules, chunkKeyFor, loadPostureChunk, prefetchPosture, isSpaceBuildMissing,
  getCellarMod, loadCellar, loadWorkshopDrawer,
  savedWallpaper, dismissedRevision, clearDismissed, fetchServerWallpaper,
} from './space-loader.js';
import { createDeskSync } from './desk-sync.js';
import { createDeskView, deskTodayItems } from './desk-view.js';
import { createDeskGrokHub } from './desk-grok-hub.js';
import { createOmniConverse } from './omni-converse.js';
import { createBubbleHandoff } from './bubble-handoff.js';
import { createRecentChange, PAGE_LABEL } from './recent-change.js';
import { continueGalleryWork, createPostureTrail, createSpaceTalkController, parseSettingsHash, postureAfterHash, postureInHash } from './space-stay.js';
import { createConversationDraft } from './conversation-draft.js';
import { createHerLine } from './her-line.js';
import { createLaunchpad } from './launchpad.js';
import { createFrictionWatch } from './friction-watch.js';
import { createSpaceAppearanceChrome } from './space-appearance.js';
import { closeTopWorkshopArtifacts, createWorkshopOverlay } from './workshop-overlay.js';
import { LAUNCH_KEYWORDS, POSTURES, NAV_POSTURES, RETIRED_CONSUMER_POSTURES, postureLabel, parentPosture, navPosture, postureNavIndex, isPrimaryPosture, launchGroups, allLaunchGroups } from './space-postures.js';
import { postureChord, getBinding, eventMatchesChord, formatChord, bridgeWorkshopShortcut } from './space-shortcuts.js';
import { playShortcutSfx } from './space-sfx.js';
import { chooseBackStep, isFullscreenEscape, isImeEvent, isTypingTarget, keysShouldYieldToTyping, notePostureChange, retreatPosture } from './space-back.js';
import { closeSongMenu, songMenuOpen, songMenuHoldingDraft } from './music-parts.js';
import { dismissTopLayer } from './overlay-primitives.js';
import { closeSongArtLightbox, closeSharedArtViewer } from './music-art-lightbox.js';
import { songTalkContext } from './space-stay.js';
import { musicPlayer, musicAuto } from '../views/os-music.js';
import { connectSpaceSession } from './space-session.js';
import { createSongArt, resolveSongArtOrientation, syncSongArtCleared } from './music-song-art.js';
import {
  enrichResourceDetail,
  extractDeepExtra,
  parseSpaceParams,
  mailDeepFromParams,
  mailHashQuery,
  applyDeepToActiveView,
  resolveSceneContext,
  refreshLiveViews,
  openCellarHit,
} from './stage-bus.js';

const BOARD_IDS = new Set(['economy', 'projects', 'fleet']);
// 不挂导航的页面：只认地址 #/space/<名字>，不进顶栏、不占数字键。
const UNLISTED_POSTURES = new Set([]);
const POSTURE_ALIASES = { ask: 'talk', 'talk-old': 'talk', t3: 'workshop' };
const isPosture = (id) => UNLISTED_POSTURES.has(id) || POSTURES.some(([p]) => p === id);
const unlistedInHash = (hash) => {
  const id = (String(hash || '').match(/^#\/space\/([a-z0-9_-]+)/i)?.[1] || '').toLowerCase();
  return POSTURE_ALIASES[id] || (UNLISTED_POSTURES.has(id) ? id : '');
};

// 他对她开口的请求：气泡、整页对话发一句、她答着时插话、让她重答。发出去时广播 hk-user-asked（见 bringToHerSurface）。
export const ASK_POST = /\/api\/chat\/(bubble(\/secret)?|threads\/\d+\/(messages|secret)|messages\/\d+\/(steer|regenerate|widget|secret))(?:[?#]|$)/;
const SELF_WRITE = /\/api\/(c|calendar|space\/calendar|space\/schedule|atelier|gallery|sanctuary|music\/playlist|mail)(\/|\?|$)/;
function installAskWatch() {
  if (typeof window === 'undefined' || typeof window.fetch !== 'function' || window.__hkAskWatch) return;
  window.__hkAskWatch = true;
  const rawFetch = window.fetch.bind(window);
  window.fetch = (input, init) => {
    try {
      const url = typeof input === 'string' ? input : String(input?.url || input || '');
      const method = String(init?.method || input?.method || 'GET').toUpperCase();
      if (method === 'POST' && ASK_POST.test(url)) window.dispatchEvent(new CustomEvent('hk-user-asked'));
      // 他在这一页自己存了、删了东西（记一笔、改日程……）：紧跟着来的那条「记录变了」是他自己改的，不说成是她
      // 只认存记录的接口：页面自己定时发的（在看哪一页、播放计数）不算
      else if (method !== 'GET' && method !== 'HEAD' && SELF_WRITE.test(url)) window.__hkSelfWriteAt = Date.now();
    } catch { /* 认不出就当没开口 */ }
    return rawFetch(input, init);
  };
}

/** 旧链接、旧记录和别处传来的「全景视界 / 身心节律 / 煤炉 / 账本」与已独立的 5 个消费页统一换算到现在的入口。 */
export function resolvePosture(posture, lens, track) {
  if (posture === 'books' || posture === 'cinema' || posture === 'music' || posture === 'gallery' || posture === 'mail' || posture === 'sanctuary') return 'desk';
  if (posture === 't3') return 'workshop';
  if (posture === 'ask') return 'talk';   // 新对话页上线前用的地址，现在等同整页对话（和上面的 POSTURE_ALIASES 同一件事；这里写死是为了这个函数能单独拿出去测）
  if (posture === 'talk-old') return 'talk';   // 旧整页对话 11-16 删了（计划阶段 7.1），旧地址进来就是整页对话；第一次打开网页走的是这里，不是 POSTURE_ALIASES
  if (posture === 'rhythm') return 'review';
  if (posture === 'mercari' || posture === 'ledger') return 'economy';
  if (posture !== 'observatory') return posture;
  if (lens === 'rhythm') return 'review';
  if (lens === 'projects' || lens === 'fleet') return lens;
  return 'economy';
}

/** 经济页按四本账切（2026-11-15）：个人收支 / 代购 / 合伙卡牌 / 自营生意。
 *  旧的 personal↔ledger 是个人收支；旧的「公司」「煤炉」两轨落到合伙卡牌（生意大头是合伙的卡牌）。 */
export function resolveEconomyTrack(posture, track) {
  if (track === 'daigou' || track === '代购') return 'daigou';
  if (track === 'own' || track === '自营' || track === '自营生意' || track === '自营煤炉') return 'own';
  if (track === 'partner' || track === '合伙' || track === '合伙卡牌') return 'partner';
  if (track === 'personal' || track === '个人' || posture === 'ledger') return 'personal';
  if (track === 'company' || track === '公司' || track === 'mercari' || track === '煤炉' || posture === 'mercari') return 'partner';
  return 'personal';
}

function inferReviewTab(rawPosture, rawLens, explicitTab) {
  if (explicitTab) return explicitTab;
  if (rawPosture === 'rhythm' || (rawPosture === 'observatory' && rawLens === 'rhythm')) return 'rhythm';
  return '';
}

// 样式与分块加载逻辑已抽离至 space-loader.js

function runViewTransition(updateDom) {
  if (!motionReduced() && typeof document.startViewTransition === 'function') {
    return document.startViewTransition(() => {
      updateDom();
    });
  }
  updateDom();
  return null;
}

// 等你验收的改动那两句话（谁改了几个文件……、为什么还停着）搬到了 decide-sheet.js：「等你定」那一层也要用。
export { awaitingHandoffFacts, awaitingHandoffWhy } from './decide-sheet.js';

export default async function spaceView(host) {
  // 等待期间路由可随时切走；旧异步调用不能再挂 DOM 或全局监听器。
  let cancelled = false;
  const cancelLoading = () => { cancelled = true; };
  if (host) host._dispose = cancelLoading;
  try { await ensureSpaceStylesheets(); }
  catch (error) { if (cancelled) return; throw error; }
  if (cancelled || (host && !host.isConnected)) return;
  const initialSettingsIntent = parseSettingsHash(location.hash);
  const params = parseSpaceParams();
  const isMacSheet = document.documentElement.classList.contains('hk-mac-sheet')
    || params.get('mac_sheet') === '1';

  const rawInitialPosture = String(params.get('posture') || '').toLowerCase();
  const requested = resolvePosture(params.get('posture'), params.get('lens'), params.get('track'));
  let activePosture = isPosture(requested) ? requested : 'desk';
  // 从哪一页进来的：postureTrail 记下进入；退栈键按 postureStack 决定回到哪一页（到台面会清空）。
  // 当前在哪一页写进地址（#/space/economy）：2026-11-15 体验审查——切页不改地址，刷新就掉回空台面，
  // 浏览器后退直接离开箱庭；从 #/space/calendar 进来再点经济，地址还停在日历。点顶栏切页记一步浏览器历史，
  // 后退回上一页；Esc 退层、对话栏拨回原页这类不记历史，只把地址改对。听歌曲库自己的后退另记（地址不变）。
  const postureTrail = createPostureTrail('desk');
  let postureStack = [];
  // 2026-11-19 拍板（ref）：视觉卡带只精雕晴窗（sunlit）一套；2026-12-01 拍板（ref）：移除动态窗景
  const SINGLE_THEME = 'sunlit';
  let activeCartridgeId = SINGLE_THEME;
  // 固定布景：默认钉住晴窗；用户解开过要记得（不然刷新后又挡住虹夏换布景）
  let cartridgePinned = (() => {
    try {
      const v = localStorage.getItem('hk.space.pinned');
      if (v === '0') return false;
      if (v === '1') return true;
    } catch { /* ignore */ }
    return true;
  })();

  const initialSlug = params.get('slug') || '';
  const initialReviewDate = params.get('date') || '';
  const initialReviewTab = inferReviewTab(params.get('posture'), params.get('lens'), params.get('tab'));
  const initialSessionId = params.get('session') || '';
  const initialMailDeep = mailDeepFromParams(params);

  document.body.classList.add('is-space-mode');

  // 背后的画越暗，清玻璃就调得越厚（--sp-boost 0..1），字才读得清；
  // 同时根据左侧实测亮度 lum 计算曲绘光学暗晕（暗调原画几乎零遮罩透出肌理，亮调构图自动垫柔和左浓右淡暗晕托住白字歌词）
  let toneBoost = 0, artVeilA = 0.44, artVeilB = 0.20, artVeilC = 0.04;
  let wallpaperApplyGen = 0, toneTarget = null;   // 用户自己换图或回到默认之后，晚到的服务端图不再盖上去
  const applyTone = () => {
    if (!toneTarget) return;
    for (const [k, v] of [['--sp-boost', toneBoost], ['--sp-art-veil-a', artVeilA], ['--sp-art-veil-b', artVeilB], ['--sp-art-veil-c', artVeilC]]) {
      toneTarget.style.setProperty(k, v.toFixed(2));
    }
  };
  // 铺曲绘时歌词贴哪一边（服务端看成图判过的为准，没判过的按像素估哪边静）、同侧暗晕色温及亮区深炭墨字判定
  let artSideModel = '', artSidePixel = 'left', artTints = { left: '24 19 16', right: '24 19 16' }, artToneMeta = null;
  let visibleWallpaperSrc = '', songArt = null;
  const applyArtSide = () => applyArtToneMetrics(spaceRoot, artSideModel || artSidePixel, artTints, artToneMeta);
  let backdropByUser = false;   // 这一下换背景是不是用户自己点的（换壁纸、换主题）；「曲绘留作桌面」只在这时取消
  const backdrop = createStageBackdrop({
    initialCartridge: activeCartridgeId,
    enableVideo: false,
    initialWallpaper: savedWallpaper(),
    onTone: (lum, side, tints, meta = null) => {
      toneBoost = Math.max(0, Math.min(1, (0.60 - lum) / 0.36));
      const t = Math.max(0, Math.min(1, (lum - 0.18) / 0.54));
      artVeilA = 0.16 + t * 0.62; artVeilB = 0.06 + t * 0.36; artVeilC = t * 0.10;
      applyTone();
      artSidePixel = side === 'right' ? 'right' : 'left';
      if (tints && typeof tints === 'object') artTints = tints;
      if (meta && typeof meta === 'object') artToneMeta = meta;
      applyArtSide();
    },
    onWallpaperShown: (src) => {
      visibleWallpaperSrc = src;
      artSideModel = songArt?.lyricSideFor(src) || '';
      applyArtSide();
    },
    onSongArtCleared: () => {
      spaceRoot?.removeAttribute?.('data-song-art');
      syncSongArtCleared({ byUser: backdropByUser });
    },
  });
  // 曲绘：播放页点「曲绘」才画，盖在现有背景上（用户自己挂的图也盖），再点或切歌淡回那张；锁定由服务端拒绝
  songArt = createSongArt({
    getSnap: () => musicPlayer.meta(),
    post,
    get: api,
    preloadCachedCount: true,
    onQueueError: (error) => toast(error, 'error'),
    onArtSide: (side, src) => {
      if (src !== visibleWallpaperSrc) return;
      artSideModel = side;
      applyArtSide();
    },
    showArt: (src) => {
      backdrop.previewSongArt(src, false);
      spaceRoot?.setAttribute?.('data-song-art', 'on');
    },
    restore: () => {
      backdrop.clearSongArt();
      spaceRoot?.removeAttribute?.('data-song-art');
    },
    loadSettings: () => api(`/api/music/song-art/settings?orientation=${encodeURIComponent(resolveSongArtOrientation())}`),
  });

  const stageViewport = el('main', { class: 'sp-stage-main', id: 'sp-stage-main', tabindex: '-1' });

  // 气泡和整页对话共享同一份会话与附件上传（/api/chat/files）
  const conversationDraft = createConversationDraft({ upload: 'chat' });
  const sceneDraft = createConversationDraft({ upload: 'chat' });
  const getActiveViews = () => ({
    desk: deskInstance, observatory: obsInstance, music: musicInstance, atelier: atelierInstance,
    growth: growthInstance, workshop: t3Instance, calendar: calInstance, mail: mailInstance,
    gallery: galleryInstance, cinema: cinemaInstance, review: reviewInstance, ask: askInstance, omni,
    books: booksInstance,
  });
  const isSideDockedChat = () => typeof matchMedia === 'function' && matchMedia('(min-width: 1024px)').matches
    && activePosture !== 'desk' && activePosture !== 'talk' && activePosture !== 'workshop' && !workshopOverlay?.isOpen?.();
  const omni = createOmniConverse({
    draft: sceneDraft,
    isSideDocked: isSideDockedChat,
    getSceneContext: () => resolveSceneContext({
      activePosture: workshopOverlay?.isOpen?.() ? 'workshop' : activePosture, postures: POSTURES, musicCurrent: musicPlayer.current(), songTalkContext, views: getActiveViews(),
    }),
    onOpenPage: () => handoff.toPage(),
    onRunFinished: (parts) => { askInstance?.refresh(); followChatGoto(parts); return refreshAfterRun(); },
  });
  // 整页对话答完若带 goto：粘住，并在离开对话后打开（说了就能看见）（ref）
  function followChatGoto(parts) {
    if (!Array.isArray(parts)) return;
    const g = parts.find((p) => p && p.type === 'goto' && typeof p.page === 'string');
    if (!g) return;
    const page = String(g.page);
    const known = ['calendar', 'ledger', 'mercari', 'economy', 'rhythm', 'review',
      'music', 'gallery', 'cinema', 'atelier', 'mail', 'talk', 'desk', 'growth', 'books',
      'projects', 'fleet', 'workshop', 't3'];
    if (!known.includes(page)) return;
    const want = page === 'rhythm' ? 'review'
      : page === 't3' ? 'workshop'
      : (page === 'ledger' || page === 'mercari' || page === 'economy') ? 'economy'
      : page;
    const label = g.label || PAGE_LABEL[page] || PAGE_LABEL[want] || page;
    herControlLabel = `同看 · 她让你看${label}`;
    herControlFocus = `她让你看：${label}`;
    herControlUntil = Date.now() + 10000;
    rawSetPresence(herControlLabel);
    reportPresence({ focus: herControlFocus });
    const extra = extractDeepExtra(g, want);
    const applyDeep = () => applyDeepToActiveView(want, extra, activePosture, getActiveViews(), { recordWorkGoto: true });
    bringToHerSurface(want, {
      extra,
      toastMsg: `已为你打开${label}`,
      defer: () => {
        bringToHerSurface(want, { extra, toastMsg: `对话期间已为你打开${label}` });
        applyDeep();
      },
    });
    if (activePosture === want) applyDeep();
    if (isFixtureMode() || window.__hkForceSpaceStream) {
      window.__hkLastChatGoto = want;
    }
  }
  if (isFixtureMode() || window.__hkForceSpaceStream) {
    window.__hkFollowChatGoto = followChatGoto;
  }
  // 她答完一轮可能动了任意模块，统一走全域刷新总线重取当前已挂载视图与待定数。
  async function refreshAfterRun() {
    void refreshUnread();
    await refreshLiveViews({
      source: 'chat', activePosture, views: getActiveViews(), refreshObservatory,
      refreshDeskEverywhere: async () => {
        try {
          await deskSync.read();
        } catch { /* 台面下次打开时再取 */ }
      },
      decide,
    });
    if (activePosture !== 'desk') {
      try {
        await deskSync.read();
      } catch { /* ignore */ }
    }
  }

  // ---- 顶栏（Row 1） ----
  const postureNav = el('nav', {
    class: 'sp-posture-tabs',
    role: 'tablist',
    'aria-label': '箱庭页面',
  });

  // 全局搜索里点对话、日程、画桌、自留地、录音等：直接去对应模块对象。是他自己点的，不挂「她让你看」（docs/ux-ledger.md F15）
  const openSearchHit = (it) => openCellarHit(it, {
    openTalkThread,
    switchPosture,
    openCreation,
    getViews: getActiveViews,
  });
  // 底册入口统一走这里：说话栏开着时先收起再开 dialog，避免叠两层（ref）
  let openCellarFromChrome = (opts = {}) => { void loadCellar().then((m) => m.openCellarSearch({ onAskNijika: (ctx) => askNijika(ctx), onOpenHit: openSearchHit, ...opts })); };
  const searchKbd = el('kbd', { class: 'sp-kbd' }, formatChord(getBinding('global.cellar') || 'mod+/'));
  const searchBtn = el('button', {
    type: 'button',
    class: 'sp-top-pill',
    'aria-label': '搜索',
    onclick: () => openCellarFromChrome(),
  }, spIcon('search'), el('span', {}, '搜索'), searchKbd);


  // 和虹夏说话的那一栏平时收着（用户 2026-11-12：「底部的聊天框也给删了 我按侧面或者顶部 按钮或者cmd + k呼出」）
  // 侧面那颗按钮 2026-11-16 删了（用户看着听歌页说「左边的这个对话图标可以删掉」，问到别的页时选「全部删掉」）：只剩顶栏「说话」和 ⌘K。
  const chatBtn = el('button', {
    type: 'button',
    class: 'sp-top-pill is-quiet sp-chat-toggle',
    'aria-label': '打开对话',
    'aria-pressed': 'false',
    onclick: () => summonChat(),
  }, spIcon('speak'), el('span', {}, '说话'));
  // 用户 2026-11-13「换一个」：原来的圆气泡和左边整页对话的两个气泡面对面分不清。换成开口说话的侧脸。
  // 试过、不行的：键盘（像「快捷键设置」）；星芒（听歌页里「说说这首」「虹夏」已经用它，用户同意过和「跟她说话」分开）；
  // 她的头像（彩色实心夹在一排白线图标里太跳，破了顶栏的通透，又像资料卡或歌曲封面）。
  const sideChatBtn = el('button', {
    type: 'button',
    class: 'sp-sidechat-pill',
    'aria-label': '打开并排小夏',
    'aria-pressed': 'false',
    onclick: () => summonChat(),
  }, spIcon('speak'), el('span', { class: 'sp-sidechat-label' }, '并排小夏'));
  const syncSideChatBtn = (open) => {
    sideChatBtn.setAttribute('aria-pressed', String(open));
    sideChatBtn.classList.toggle('is-active', open);
    sideChatBtn.setAttribute('aria-label', open ? '收起并排小夏' : '打开并排小夏');
    const lbl = sideChatBtn.querySelector('.sp-sidechat-label');
    if (lbl) lbl.textContent = open ? '收起小夏' : '并排小夏';
  };
  let herLine = null;   // 台面左下角她先开口的那一句，下面建好（计划阶段 2.3）
  function applySummon(open, { focus = true } = {}) {
    // 整页对话自己有输入栏：在那一页按「说话」或 ⌘K，光标直接落到它的输入框
    if (activePosture === 'talk' && askInstance) { askInstance.focus(); return; }
    const next = open == null ? !spaceRoot.classList.contains('is-chat-summoned') : Boolean(open);
    const wasOpen = spaceRoot.classList.contains('is-chat-summoned');
    if ((activePosture === 'workshop' || workshopOverlay?.isOpen?.()) && wasOpen !== next) t3Instance?.setConversation?.(next);
    spaceRoot.classList.toggle('is-chat-summoned', next);
    chatBtn.setAttribute('aria-pressed', String(next));
    chatBtn.classList.toggle('is-active', next);
    syncSideChatBtn(next);
    if (next) {
      void ensurePostureCss('talk');
      herLine?.hide();
      // 说话栏起来：收起轻浮层，避免叠在输入框上；不劫持或阻止用户自己点的「说话 / ⌘K」
      try { decide.close?.(); } catch { /* ignore */ }
      try { recentChange.hushForConverse?.(); } catch { /* ignore */ }
      try { closeSongMenu(); } catch { /* ignore */ }
      try { if (cinemaInstance?.isPlaying?.()) cinemaInstance.pause?.(); } catch { /* ignore */ }
      // 先立刻对焦；prime 拉完最近那段后若仍开着再对一次，避免异步重画把光标抢走
      const primed = omni.prime?.({ reopened: !wasOpen });
      if (isSideDockedChat()) Promise.resolve(primed).finally(() => {
        if (spaceRoot.classList.contains('is-chat-summoned')) omni.openDrawer?.();
      });
      if (focus) {
        const refocus = () => {
          // 历史回来时光标若已经在输入栏，不要把全选或正在编辑的选区拨到末尾。
          if (!spaceRoot.classList.contains('is-chat-summoned') || document.activeElement === omni.input) return;
          (omni.focusInput || (() => omni.input.focus()))();
        };
        setTimeout(refocus, 0);
        Promise.resolve(primed).finally(refocus);
      }
    } else {
      omni.closeDrawer();
      omni.input.blur();
      // 收起气泡：仍在台面 / 她的页才兑现寄存；点去别处后收起只清掉（ref / ref / ref / ref）
      if (wasOpen) {
        queueMicrotask(() => {
          const want = pendingHerSurface?.want;
          const honor = activePosture === 'desk' || (want && activePosture === want);
          if (honor) {
            if (pendingHerSurface) flushPendingHerSurface(activePosture);
            flushDeferredOverlays();
          } else {
            clearPendingHerSurface();
            clearDeferredOverlays();
          }
        });
      }
    }
  }
  // 说话只浮在当前页上。里面就算把姿态或地址改了，也会在这一下里拨回去。
  const talk = createSpaceTalkController({
    getPosture: () => activePosture,
    restorePosture: (p) => {
      if (p !== activePosture) switchPosture(p, {}, { instant: true, record: false });
    },
    getHash: () => location.hash || '',
    setHash: (h) => {
      try {
        if ((location.hash || '') !== h && history.replaceState) history.replaceState(null, '', h);
      } catch { /* ignore */ }
    },
    applySummon,
    askWithContext: (ctx) => omni.askWithContext(ctx),
  });
  function summonChat(open) { return talk.summon(open); }
  function askNijika(ctx) { return talk.ask(ctx); }

  // 「等你定」：旧桌面「今天」里的提案、提问、待发的信、来信、约定和等你验收的改动，合成顶栏这一个入口（原来的「待验收」并进来了）。
  // 2026-11-15 需求：「老版的桌面里面的今天 那种卡片式的提案 请求确认之类的做的还挺好的 … 重写一下放进新版界面」。见 decide-sheet.js。
  // sticky 状态在后面才建：等你定件数变多时回调里再粘住（ref）
  const herStickyHooks = { onDecideChange: null };
  // 「他刚开过口」：气泡、整页对话、插话、重答发出去以后这几分钟算数（整页对话是打包好的组件，所以在请求这一层认）。
  const ASKED_WINDOW_MS = 5 * 60 * 1000;
  let lastAskedAt = 0;
  installAskWatch();
  const shellAc = new AbortController();
  const shellSignal = shellAc.signal;
  const refreshShelf = installWorkShelf({ anchor: searchBtn, current: () => activePosture, openCreation, loadCellar, signal: shellSignal });
  const onUserAsked = () => {
    lastAskedAt = Date.now();
    try { omni?.invalidateHistory?.(); } catch { /* ignore */ }
  };
  window.addEventListener('hk-user-asked', onUserAsked);
  // 夹具默认照旧（一有改动就带过去），设 window.__hkAskGate = true 才按真实规则走
  const askGateOff = () => (isFixtureMode() || window.__hkForceSpaceStream) && window.__hkAskGate !== true;
  const askedRecently = () => askGateOff() || Date.now() - lastAskedAt < ASKED_WINDOW_MS;
  let deskFetchedAt = 0;
  let lastDecideCount = 0;
  const emitShellStatus = () => {
    try {
      const appearance = document.documentElement.dataset.spaceAppearance === 'light' ? 'light' : 'dark';
      const detail = {
        posture: activePosture,
        appearance,
        decideCount: lastDecideCount,
        unreadCount: unreadThreads,
        connOffline,
        sheet: isMacSheet,
      };
      window.dispatchEvent(new CustomEvent('hk-shell-status', { detail }));
    } catch { /* ignore */ }
  };
  const decide = isMacSheet
    ? {
      pill: el('span', { hidden: true }),
      open: () => {},
      refresh: async () => {},
      findPending: () => undefined,
      dispose: () => {},
    }
    : createDecideCenter({
    // 「等你定」重新取到数据：台面上关联了提案的卡片跟着重画（在顶栏那一层定了，台面那张就不再给选项）
    onChange: (meta) => {
      if (Number.isFinite(Number(meta?.count))) lastDecideCount = Number(meta.count);
      emitShellStatus();
      try { deskInstance?.update(); } catch { /* 台面还没建 */ }
      try { herStickyHooks.onDecideChange?.(meta); } catch { /* sticky 尚未就绪 */ }
    },
    getHandoffs: () => {
      try { return Array.isArray(deskData?.awaitingHandoffs) ? deskData.awaitingHandoffs : []; }
      catch { return []; }   // 台面数据还没取回来（deskData 在下面才声明）
    },
    refreshHandoffs: async () => {
      if (Date.now() - deskFetchedAt < 3000) return;
      if (await deskSync.read()) frictionWatch.observeDesk(deskData);
    },
    actions: {
      onAskNijika: (ctx) => askNijika(ctx),
      // 回答接进了哪段对话就直接打开那一段（整页对话），没有就照旧叫出对话
      onOpenChat: (thread, card) => (Number.isInteger(thread) ? openTalkThread(thread, card) : summonChat(true)),
      onOpenHandoff: (ws) => setTimeout(() => {
        void loadWorkshopDrawer().then((m) => m.openWorkshopDrawer(ws, {
          onUpdated: refreshDeskEverywhere,
          onAskNijika: (ctx) => askNijika(ctx),
          onDismiss: () => decide.open(),   // 看了没定就关：退回「等你定」那一层
        }));
      }, 60),
    },
  });

  // 说话栏开着时先收起再开设置，避免叠两层（ref）；真正实现挂在 dismissSpeakBar 之后
  let openSettingsFromChrome = (opts) => { void ensurePostureCss('settings').then(() => loadPostureChunk('settings')).then((m) => m?.openSpaceSettings(opts)); };
  const appearanceChrome = createSpaceAppearanceChrome({ el, spIcon, runViewTransition, getBinding, formatChord });
  const connPill = el('span', { class: 'sp-conn-pill', role: 'status', 'aria-live': 'polite', hidden: true });
  const topBar = el('header', { class: 'sp-topbar' },
    el('div', { class: 'sp-top-left' }),
    postureNav,
    el('div', { class: 'sp-top-right' },
      connPill,
      chatBtn,
      decide.pill,
      searchBtn,
      appearanceChrome.btn,
      el('button', { type: 'button', class: 'sp-top-pill is-quiet sp-fullscreen-btn',
        'aria-label': '全屏', 'aria-pressed': 'false',
        onclick: () => toggleFullscreen() }, spIcon('expand'), el('span', {}, '全屏')),
      el('button', {
        type: 'button',
        onclick: () => openSettingsFromChrome({
          onWallpaper: () => switchPosture('gallery', { wallpaperPicker: true }),
          onShortcutsChange: () => syncShortcutChrome(),
        }),
        class: 'sp-top-pill sp-settings-link',
        'aria-label': '设置',
      }, spIcon('settings'), el('span', {}, '设置')),
    ),
  );

  // 2026-11-16 需求：「做一个全屏模式吧 最好顶上的刘海栏都能利用上」。
  const fullscreenBtn = topBar.querySelector('.sp-fullscreen-btn');
  function isBrowserFullscreen() {
    return Boolean(document.fullscreenElement || document.webkitFullscreenElement);
  }
  function syncFullscreenChrome() {
    const on = isBrowserFullscreen() || spaceRoot.classList.contains('is-fullscreen');
    spaceRoot.classList.toggle('is-fullscreen', on);
    document.documentElement.classList.toggle('hk-space-fullscreen', on);
    if (!fullscreenBtn) return;
    fullscreenBtn.setAttribute('aria-pressed', String(on));
    fullscreenBtn.classList.toggle('is-active', on);
    fullscreenBtn.setAttribute('aria-label', on ? '退出全屏' : '全屏');
    const chord = formatChord(getBinding('global.fullscreen'));
    fullscreenBtn.dataset.tip = on ? `退出全屏（${chord}）` : `全屏（${chord}）`;
    const ico = fullscreenBtn.querySelector('.sp-ico');
    if (ico) {
      const next = spIcon(on ? 'compress' : 'expand');
      ico.replaceWith(next);
    }
  }
  async function toggleFullscreen() {
    try {
      if (isBrowserFullscreen()) {
        const exit = document.exitFullscreen || document.webkitExitFullscreen;
        if (exit) await exit.call(document);
        spaceRoot.classList.remove('is-fullscreen');
      } else if (spaceRoot.classList.contains('is-fullscreen')) {
        // 只有沉浸样式、没有系统全屏时，再点一次就退出
        spaceRoot.classList.remove('is-fullscreen');
      } else {
        const node = document.documentElement;
        const req = node.requestFullscreen || node.webkitRequestFullscreen;
        if (req) {
          await req.call(node);
          spaceRoot.classList.add('is-fullscreen');
        } else {
          // iOS Safari 等：进不了浏览器全屏，仍切沉浸样式（壁纸进安全区）
          spaceRoot.classList.add('is-fullscreen');
          toast('这个浏览器进不了系统全屏；已尽量铺满，可加到主屏幕更沉浸');
        }
      }
    } catch (err) {
      spaceRoot.classList.add('is-fullscreen');
      toast(err?.message ? `全屏没成：${err.message}` : '全屏没成，已尽量铺满', 'error');
    }
    syncFullscreenChrome();
  }
  const onFullscreenChange = () => {
    if (!isBrowserFullscreen()) spaceRoot.classList.remove('is-fullscreen');
    else spaceRoot.classList.add('is-fullscreen');
    syncFullscreenChrome();
  };

  // 虹夏在别处写了日程/账本：当前页浮一行「刚改了什么 · 去看看 · 撤销」
  // recentChange 在 spaceRoot 之后挂上，好认 is-chat-summoned（ref）
  const topTip = el('div', { class: 'sp-top-tip', role: 'tooltip', 'aria-hidden': 'true' });
  const fixtureBadge = isFixtureMode() ? el('span', {
    class: 'sp-fixture-badge', 'data-fixture-badge': '1', role: 'status',
    style: 'position:fixed;left:12px;bottom:10px;z-index:20;pointer-events:none;font-size:11px;padding:3px 9px;border-radius:999px;background:rgba(20,20,18,0.72);color:rgba(246,243,234,0.85);',
  }, '演示模式（假数据）') : null;
  const spaceRoot = el('div', { class: 'hk-space-root', 'data-cartridge': activeCartridgeId, 'data-posture': activePosture },
    backdrop.root, topBar, topTip, stageViewport, sideChatBtn, omni.root, fixtureBadge);
  appearanceChrome.mount(spaceRoot);

  // 顶栏共享顺滑提示气泡：取代原生 title 延迟丑框，相邻图标间滑过时同一载体平滑移动（motion-13）
  (() => {
    let tipTarget = null;
    const readTip = (btn) => (btn.hasAttribute('data-no-tip') ? '' : (btn.dataset.tip || btn.getAttribute('aria-label') || ''));
    const placeTip = (btn, text) => {
      topTip.textContent = text;
      const r = btn.getBoundingClientRect();
      const tb = topBar.getBoundingClientRect();
      const pad = 10;
      const w = topTip.offsetWidth || 80;
      const h = topTip.offsetHeight || 26;
      const verticalSpine = tb.height > tb.width * 2 && tb.left < 40;
      const cx = verticalSpine
        ? Math.min(r.right + 10 + w / 2, window.innerWidth - pad - w / 2)
        : Math.min(Math.max(r.left + r.width / 2, pad + w / 2), window.innerWidth - pad - w / 2);
      const y = verticalSpine
        ? Math.min(Math.max(r.top + r.height / 2 - h / 2, pad), window.innerHeight - pad - h)
        : r.bottom + 8;
      topTip.style.setProperty('--tip-x', `${Math.round(cx)}px`);
      topTip.style.setProperty('--tip-y', `${Math.round(y)}px`);
      topTip.classList.toggle('is-moving', Boolean(tipTarget));
      topTip.classList.add('is-on');
      topTip.setAttribute('aria-hidden', 'false');
      tipTarget = btn;
    };
    const hideTip = () => {
      tipTarget = null;
      topTip.classList.remove('is-on', 'is-moving');
      topTip.setAttribute('aria-hidden', 'true');
    };
    topBar.addEventListener('pointerover', (e) => {
      if (e.pointerType === 'touch') return;
      const btn = e.target?.closest?.('button, [data-tip]');
      if (!btn || !topBar.contains(btn)) { hideTip(); return; }
      const text = readTip(btn);
      if (!text) { hideTip(); return; }
      if (btn !== tipTarget) placeTip(btn, text);
    }, { signal: shellSignal });
    topBar.addEventListener('focusin', (e) => {
      if (e.target.matches('button:focus-visible') && readTip(e.target)) placeTip(e.target, readTip(e.target));
    }, { signal: shellSignal });
    topBar.addEventListener('focusout', hideTip, { signal: shellSignal });
    topBar.addEventListener('pointerleave', hideTip, { signal: shellSignal });
    topBar.addEventListener('pointerdown', hideTip, { signal: shellSignal });
    window.addEventListener('scroll', hideTip, { passive: true, capture: true, signal: shellSignal });
    window.addEventListener('keydown', hideTip, { capture: true, signal: shellSignal });
    window.addEventListener('blur', hideTip, { signal: shellSignal });
  })();

  // 按住 ⌘（或 Alt）约 380ms 原地浮现顶栏快捷键角标，松手即收（interactivity-4）
  (() => {
    let modTimer = 0;
    const clearModHint = () => {
      clearTimeout(modTimer);
      modTimer = 0;
      spaceRoot.classList.remove('is-mod-hint');
    };
    window.addEventListener('keydown', (e) => {
      if (e.repeat) return;
      if ((e.key === 'Meta' || e.key === 'Alt') && !e.shiftKey && !e.ctrlKey) {
        if (keysShouldYieldToTyping(e) || document.querySelector('dialog[open]')) return;
        clearTimeout(modTimer);
        modTimer = setTimeout(() => {
          if (!document.querySelector('dialog[open]')) spaceRoot.classList.add('is-mod-hint');
        }, 380);
      } else {
        clearModHint();
      }
    }, { capture: true, signal: shellSignal });
    window.addEventListener('keyup', clearModHint, { capture: true, signal: shellSignal });
    window.addEventListener('blur', clearModHint, { signal: shellSignal });
    window.addEventListener('pointerdown', clearModHint, { capture: true, signal: shellSignal });
  })();

  // 脱浏览器化交互：纯 UI 骨架不弹出浏览器「返回/前进/重新载入/检查」右键菜单，且图片/链接不拖出幽灵图。
  // 保留应用自建右键菜单（已 defaultPrevented）、输入框编辑、外链、已选文字拷贝以及按住 Option 调试放行。
  spaceRoot.addEventListener('contextmenu', (e) => {
    if (e.defaultPrevented || e.altKey) return;
    if (isTypingTarget(e.target) || e.target?.closest?.('a[href]')) return;
    const sel = window.getSelection?.()?.toString?.() || '';
    if (sel.trim()) return;
    e.preventDefault();
  }, { signal: shellSignal });
  spaceRoot.addEventListener('dragstart', (e) => {
    if (e.defaultPrevented) return;
    if (e.target?.closest?.('[draggable="true"]')) return;
    if (e.target?.closest?.('img, a')) e.preventDefault();
  }, { signal: shellSignal });
  const handoff = createBubbleHandoff({ omni, sceneDraft, conversationDraft, getPosture: () => activePosture,
    switchPosture: (p) => switchPosture(p), summonChat: (open) => summonChat(open), getAsk: () => askInstance, refreshUnread: () => refreshUnread() });
  const recentChange = createRecentChange({
    getPosture: () => activePosture,
    isConversing: () => activePosture === 'talk'
      || spaceRoot.classList.contains('is-chat-summoned'),
    openPage: (ui) => openPage(ui),
    onUndone: () => window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed')),
  });
  if (fixtureBadge) spaceRoot.insertBefore(recentChange.root, fixtureBadge);
  else spaceRoot.append(recentChange.root);
  if (isFixtureMode() || window.__hkForceSpaceStream) {
    window.__hkRecentChange = recentChange;
  }

  async function applyHungWallpaper({ clearDismiss = false } = {}) {
    // 这台浏览器自己换过的图优先。只换背后那一层，不重载，也不碰正在放的歌。
    // clearDismiss：虹夏刚挂上新图时清掉「忽略这一张」，好立刻看见（本地自选仍挡住）。
    const gen = wallpaperApplyGen;
    try {
      if (savedWallpaper()) return { blocked: 'local' };
      if (clearDismiss) clearDismissed();
      const remote = await fetchServerWallpaper();
      if (cancelled || gen !== wallpaperApplyGen || savedWallpaper()) return { blocked: savedWallpaper() ? 'local' : '' };
      const choice = chooseWallpaper({
        local: savedWallpaper(),
        serverUrl: remote?.url || '',
        serverRevision: remote?.updatedAt || '',
        dismissedRevision: dismissedRevision(),
      });
      if (cancelled || gen !== wallpaperApplyGen || savedWallpaper()) return { blocked: savedWallpaper() ? 'local' : '' };
      if (choice.kind === 'server') {
        backdrop.keepSongArt = true;
        backdrop.applyWallpaper(choice.src);
        return { applied: true };
      }
      if (choice.kind === 'default' && !remote?.url) {
        backdrop.applyWallpaper('');
        return { cleared: true };
      }
      return { applied: false };
    } catch { /* 读不到就留着主题自带的那张 */
      return { error: true };
    }
  }

  host.replaceChildren(spaceRoot);

  if (host) host._dispose = () => {
    cancelled = true;
    document.body.classList.remove('is-space-mode');
    decide.stop();
    songArt.dispose();
    backdrop.dispose();
  };
  applyHungWallpaper();
  // ---- 首屏只拉当前所需数据：台面开屏不再被全景看板拖慢；直接进看板页才并行拉看板 ----
  let deskData;
  let obsData = { loading: true };
  let obsFetchedAt = 0;
  if (BOARD_IDS.has(activePosture)) {
    [deskData, obsData] = await Promise.all([
      fetchDeskState(),
      fetchObservatorySnapshot(),
    ]);
    obsFetchedAt = Date.now();
  } else {
    deskData = await fetchDeskState();
  }
  deskFetchedAt = Date.now();
  if (cancelled) return;
  const OBS_REFRESH_MS = 60_000;   // 看数的页面多久重取一次（后端这份快照自己缓存 30 秒）
  const OBS_KEEP_MS = 5 * 60_000;  // 重取没成功时，手里那份最多再显示多久
  let obsTimer = null;

  // 台面数据变了（等你验收的改动跟着变）：顶栏「等你定」的件数重算；开着的那一层也重画
  function syncHandoffBadge() {
    decide.sync();
  }

  const frictionWatch = createFrictionWatch({ pageLabels: PAGE_LABEL });
  frictionWatch.observeDesk(deskData);

  const deskSync = createDeskSync({
    current: () => deskData, signal: shellSignal, fetchDeskState, markDeskCard,
    apply(next) {
      deskData = next;
      deskFetchedAt = Date.now();
      syncHandoffBadge();
      if (deskInstance) deskInstance.update(deskData, backdrop.getCartridge());
      if (activePosture === 'desk') omni.refreshSceneContext?.();
    },
  });
  async function refreshDeskEverywhere() {
    if (!await deskSync.read()) return;
    frictionWatch.observeDesk(deskData);
    decide.refresh();
    return deskData;
  }

  syncHandoffBadge();

  // 视觉卡带锁定晴窗（sunlit），忽略服务端旧卡带覆盖
  activeCartridgeId = SINGLE_THEME;
  spaceRoot.dataset.cartridge = activeCartridgeId;

  toneTarget = spaceRoot;
  applyTone();
  applyArtSide();

  // 首屏卡片依次浮入一次后即卸掉入场类名；无边界态已移除 ::before/::after 光斑伪元素，不再挂 pointermove 重算全树样式
  spaceRoot.classList.add('is-entering');
  setTimeout(() => spaceRoot.classList.remove('is-entering'), 1200);

  let deskInstance = null, obsInstance = null, musicInstance = null;
  let askInstance = null, atelierInstance = null, calInstance = null;
  let mailInstance = null, galleryInstance = null, cinemaInstance = null, growthInstance = null;
  let t3Instance = null, workshopOverlay = null, gallerySession = null, cinemaSession = null, reviewInstance = null;
  let booksInstance = null;
  const SPACE_ACT_LABEL = {
    next: '下一张', previous: '上一张', fav: '收藏', related: '相似', columns: '改列数',
    source: '换来源', open: '打开', play: '开播', pause: '暂停', resume: '接着放',
    toggle: '暂停/接着', seek: '跳进度', close: '关掉',
    cycle_sub: '切字幕', cycle_audio: '切音轨',
    // 听歌操纵（music_control.ACTIONS）
    volume: '调音量', enqueue: '加进队列', play_next: '插下一首', append_picks: '排歌',
  };
  const SPACE_SURFACE_WHERE = { cinema: '放映厅', gallery: '看图', music: '听歌' };
  // 她刚动手时页面自己的 onPresenceChange / presence 上报不要盖掉「她在…」——粘住约 10 秒（ref 闭环）
  let herControlUntil = 0;
  let herControlLabel = '';
  let herControlFocus = '';
  const stickyPresenceText = (t) => /她在|她带你|她换了|她改了|她想|她提|她做|她说/.test(String(t || ''));
  const rawSetPresence = typeof omni.setPresence === 'function' ? omni.setPresence.bind(omni) : () => {};
  omni.setPresence = (label) => {
    const text = String(label || '');
    if (Date.now() < herControlUntil && herControlLabel) {
      if (stickyPresenceText(text)) {
        herControlLabel = text;
        rawSetPresence(text);
      }
      return;
    }
    rawSetPresence(text);
  };
  // 「等你定」到达与止重策略统一收口在 decide-sheet.js（按事项身份键去重、关窗只收层不标处理、后台来信不强弹全屏层）
  const PENDING_HER_MS = 90000;
  const isConversing = () => activePosture === 'talk'
    || spaceRoot.classList.contains('is-chat-summoned');
  const decideArrival = createDecideArrivalPolicy({
    decide,
    askedRecently,
    isConversing,
    pendingMs: PENDING_HER_MS,
    onPendingChange: (on) => {
      if (isFixtureMode() || window.__hkForceSpaceStream) window.__hkPendingDecideOpen = Boolean(on);
    },
    onPresence: () => {
      herControlLabel = '同看 · 她提了等你定的事';
      herControlFocus = '她提了等你定的事';
      herControlUntil = Date.now() + 10000;
      rawSetPresence(herControlLabel);
      reportPresence({ focus: herControlFocus });
    },
    onToast: (msg) => toast(msg),
  });
  const clearPendingDecide = () => decideArrival.clearPending();
  // 他自己点开拍板（顶栏 / 对话入口）：清掉寄存，别离开后再弹一次（ref）
  {
    const decideOpenRaw = decide.open.bind(decide);
    decide.open = (...args) => {
      clearPendingDecide();
      return decideOpenRaw(...args);
    };
  }
  herStickyHooks.onDecideChange = (meta) => decideArrival.handleChange(meta);
  decide.refresh();
  decide.start();
  // 夹具：验等你定件数粘住 / 打开作品粘住
  if (isFixtureMode() || window.__hkForceSpaceStream) {
    window.__hkDecide = decide;
    window.__hkHerStickyHooks = herStickyHooks;
  }
  // 整页对话时先寄存：离开对话回到台面 / 到她改的那页再打开（ref 说了就能看见）
  let pendingHerSurface = null; // { at, want, reopen }
  // 整页对话时浮条「用她的背景 / 解开布景」会藏：离开对话后再放出（ref）
  let pendingRecentOffer = null; // { at, opts }
  const clearPendingHerSurface = () => {
    pendingHerSurface = null;
    if (isFixtureMode() || window.__hkForceSpaceStream) window.__hkPendingHerSurface = '';
  };
  const clearPendingRecentOffer = () => {
    pendingRecentOffer = null;
    if (isFixtureMode() || window.__hkForceSpaceStream) window.__hkPendingRecentOffer = '';
  };
  // 他自己点去别处：清掉说话中寄存的浮条 / 拍板 / 去看看（ref / ref）
  const clearDeferredOverlays = () => {
    clearPendingRecentOffer();
    clearPendingDecide();
    try { recentChange.clearPendingShow?.(); } catch { /* ignore */ }
    try { recentChange.hide?.(); } catch { /* ignore */ }
  };
  const flushDeferredOverlays = () => {
    flushPendingRecentOffer();
    flushPendingDecide();
    try { recentChange.flushShow?.(); } catch { /* ignore */ }
  };
  // 他自己要点开表面（去看看 / 作品 / 拍板 / 屏幕 / 底册 / 设置 / 听歌小组件 / 工房）：先收起气泡，别叠两层（ref / ref / ref / ref / ref）
  const dismissSpeakBarForSurface = () => {
    if (!spaceRoot.classList.contains('is-chat-summoned')) return;
    clearPendingHerSurface();
    clearDeferredOverlays();
    try { summonChat(false); } catch { /* ignore */ }
  };
  // 工房等外壳外的弹层：发事件请壳收起说话栏（ref）
  window.addEventListener('hakoniwa:dismiss-speak-bar', () => {
    try { dismissSpeakBarForSurface(); } catch { /* ignore */ }
  }, { signal: shellSignal });
  const searchCatalog = createSearchCatalog({
    postures: POSTURES.filter(([id]) => id !== 'workshop'), switchPosture, openFinance: () => { void loadCellar().then((m) => m.openFinanceCreateDialog()); },
    openNewEvent: () => { void Promise.resolve(switchPosture('calendar')).then(() => { try { calInstance?.openNewEvent?.(); } catch { /* ignore */ } }); },
    openSettings: () => openSettingsFromChrome({ onWallpaper: () => switchPosture('gallery', { wallpaperPicker: true }), onShortcutsChange: () => syncShortcutChrome() }),
  });
  openCellarFromChrome = (opts = {}) => {
    closeMoreMenu(); dismissSpeakBarForSurface();
    void loadCellar().then((m) => m.openCellarSearch({ onAskNijika: (ctx) => askNijika(ctx), onOpenHit: openSearchHit, todayItems: () => deskTodayItems(deskData).map((t) => ({ ...t, onOpen: () => switchPosture('desk') })), ...searchCatalog, ...opts }));
  };
  openSettingsFromChrome = async (opts) => {
    dismissSpeakBarForSurface();
    try { if (cinemaInstance?.isPlaying?.()) cinemaInstance.pause?.(); } catch { /* ignore */ }
    const existing = document.querySelector('dialog.sp-settings[open]');
    if (existing) {
      if (opts?.tab) existing._hkSelectSettingsTab?.(opts.tab);
      return;
    }
    await ensurePostureCss('settings');
    const settingsMod = await loadPostureChunk('settings');
    if (cancelled || !settingsMod) return;
    settingsMod.openSpaceSettings(opts);
    // 设置关上后再兑现她切页寄存（ref）
    const dlg = document.querySelector('dialog.sp-settings[open]');
    if (dlg && !dlg.dataset.hkHerHoldBound) {
      dlg.dataset.hkHerHoldBound = '1';
      dlg.addEventListener('close', () => {
        queueMicrotask(() => {
          if (!pendingHerSurface) return;
          if (document.querySelector('dialog.sp-settings[open]')) return;
          flushPendingHerSurface(activePosture);
        });
      }, { once: true });
    }
  };
  window.__hkOpenSettings = (tab) => openSettingsFromChrome({
    tab: typeof tab === 'string' ? tab : '',
    onWallpaper: () => switchPosture('gallery', { wallpaperPicker: true }),
    onShortcutsChange: () => syncShortcutChrome(),
  });
  const applySettingsIntent = (intent) => {
    if (!intent) return;
    openSettingsFromChrome({
      tab: intent.tab || '',
      onWallpaper: () => switchPosture('gallery', { wallpaperPicker: true }),
      onShortcutsChange: () => syncShortcutChrome(),
    });
    if (intent.mail === 'ok') {
      toast('Gmail 已连接，正在同步收件箱与日历');
    } else if (intent.mailError) {
      toast(`连接 Gmail 未成功：${intent.mailError}`, 'error');
    } else if (intent.mail) {
      toast(intent.mail === 'access_denied' ? '已取消 Google 账号授权' : `连接 Gmail 未成功：${intent.mail}`, 'error');
    }
    try {
      const restoreHash = `#/space/${activePosture}`;
      if (location.hash !== restoreHash) {
        history.replaceState({ ...(history.state || {}), hkPosture: activePosture }, '', restoreHash);
      }
    } catch { /* ignore */ }
  };
  {
    const openAfterClear = decide.open.bind(decide);
    decide.open = (...args) => {
      dismissSpeakBarForSurface();
      return openAfterClear(...args);
    };
  }
  const queueRecentOffer = (opts) => {
    if (!opts?.actionLabel) return;
    // 整页对话或气泡说话栏开着：先藏，收起后再放（ref）
    if (activePosture === 'talk' || spaceRoot.classList.contains('is-chat-summoned')) {
      pendingRecentOffer = { at: Date.now(), opts };
      if (isFixtureMode() || window.__hkForceSpaceStream) {
        window.__hkPendingRecentOffer = opts.actionLabel;
      }
      return;
    }
    try { recentChange.showOffer(opts); } catch { /* ignore */ }
  };
  const flushPendingRecentOffer = () => {
    const p = pendingRecentOffer;
    if (!p) return;
    clearPendingRecentOffer();
    if (Date.now() - p.at > PENDING_HER_MS) return;
    try { recentChange.showOffer(p.opts); } catch { /* ignore */ }
  };
  const flushPendingDecide = () => decideArrival.flushPending();
  const flushPendingHerSurface = (nextPosture) => {
    const p = pendingHerSurface;
    if (!p) return;
    if (Date.now() - p.at > PENDING_HER_MS) {
      clearPendingHerSurface();
      return;
    }
    if (nextPosture === 'desk' || nextPosture === p.want) {
      clearPendingHerSurface();
      queueMicrotask(() => {
        try { p.reopen?.(); } catch { /* ignore */ }
      });
      return;
    }
    // 去了别处：不再弹「某某已更新 · 去看看」浮条打扰用户，静默保留寄存即可
  };
  // 她动手落成时：不在整页对话 / 气泡说话栏就带到对应页，说了就能看见（ref）
  // 正在跟她说话时不打断：寄存，收起气泡或离开整页对话后再打开（ref）
  // 设置开着也不打断：先寄存，关上设置后再打开（ref，对齐说话护栏 ref）
  const holdingSettings = () => Boolean(document.querySelector('dialog.sp-settings[open]'));
  // 用户 2026-11-26 决定：「不要老是弹出来哪里哪里正在更新已经更新那个小弹窗了」。
  // 后台改动静默刷新页面数据与状态，不再弹出底部「某某已更新 / 刚刚更新」浮条打扰。
  const offerHerSurface = (want) => {
    if (isFixtureMode() || window.__hkForceSpaceStream) window.__hkLastHerOffer = want;
  };
  const bringToHerSurface = (want, { toastMsg = '', extra = {}, defer = null, force = false, background = false, offer = null } = {}) => {
    if (!want || activePosture === want) return false;
    if (!force && (background ? !askGateOff() : !askedRecently())) {
      offerHerSurface(want, { toastMsg, offer });
      return false;
    }
    // force：他自己点的（如「去登录」）立刻打开，别因说话中寄存（ref）
    if (!force && (isConversing() || holdingSettings())) {
      const holdToast = holdingSettings() && !isConversing()
        ? (toastMsg || '你改设置时她改了，已打开')
        : (toastMsg || '你说话时她改了，已打开');
      pendingHerSurface = {
        at: Date.now(),
        want,
        reopen: typeof defer === 'function'
          ? defer
          : () => {
            bringToHerSurface(want, {
              extra,
              toastMsg: holdToast,
            });
          },
      };
      if (isFixtureMode() || window.__hkForceSpaceStream) {
        window.__hkPendingHerSurface = want;
      }
      return false;
    }
    if (force) clearPendingHerSurface();
    switchPosture(want, extra, { instant: true });
    if (toastMsg) toast(toastMsg);
    return true;
  };
  // 操纵寄存（约 20s）：页面说了会自动动手，超时仍没落成要说清楚（ref）
  let parkWatchTimer = null;
  let parkWatchGen = 0;
  const clearParkWatch = () => {
    clearTimeout(parkWatchTimer);
    parkWatchTimer = null;
  };
  const armParkWatch = (where, shownAct) => {
    clearParkWatch();
    const gen = ++parkWatchGen;
    const armedFocus = `她想动手：已打开 · ${where}`;
    const ms = Number(window.__hkParkWatchMs) > 0 ? Number(window.__hkParkWatchMs) : 22000;
    // 粘住要盖过整段等待，别 10 秒就散掉、超时提示落空（ref）
    herControlUntil = Math.max(herControlUntil, Date.now() + ms + 3000);
    parkWatchTimer = setTimeout(() => {
      if (gen !== parkWatchGen) return;
      if (herControlFocus !== armedFocus && !String(herControlFocus || '').includes('已打开')) return;
      herControlLabel = `同看 · 她想在${where}${shownAct} · 没连上`;
      herControlFocus = `她想动手：没连上 · ${where}`;
      herControlUntil = Date.now() + 10000;
      rawSetPresence(herControlLabel);
      reportPresence({ focus: herControlFocus });
      if (!isConversing()) toast(`尝试在${where}${shownAct}，但当前未连接`);
    }, ms);
  };
  window.addEventListener('hk-space-nijika-control', (e) => {
    const d = e.detail || {};
    const act = SPACE_ACT_LABEL[d.action] || d.action || '动手';
    // 听歌 next/previous 别说成「下一张」
    const shownAct = d.surface === 'music'
      ? ({ next: '下一首', previous: '上一首', play: '开播', open: '打开听歌', append_picks: '排歌' }[d.action] || act)
      : act;
    const where = SPACE_SURFACE_WHERE[d.surface] || '看图';
    const title = d.state?.title || d.state?.name || '';
    // 关了「让她动手」时指令到了也要粘住一眼，别静默吞掉（ref）
    if (d.blocked) {
      herControlLabel = `同看 · 她想在${where}${shownAct} · 已关掉动手`;
      herControlFocus = `她想动手：已关掉 · ${where}`;
      herControlUntil = Date.now() + 10000;
      rawSetPresence(herControlLabel);
      reportPresence({ focus: herControlFocus });
      return;
    }
    clearParkWatch();
    herControlLabel = `同看 · 她在${where}${title ? ` · ${title}` : ''} · ${shownAct}`;
    herControlFocus = `她在${where}：${shownAct}`;
    herControlUntil = Date.now() + 10000;
    rawSetPresence(herControlLabel);
    reportPresence({ focus: herControlFocus });
    // 听歌会话常驻：她在别页切歌/排歌也要带到听歌页；整页对话中寄存（ref / ref）
    const surface = d.surface === 'music' || d.surface === 'gallery' || d.surface === 'cinema'
      ? d.surface : '';
    if (surface) {
      bringToHerSurface(surface, {
        toastMsg: `已在${where}执行「${shownAct}」`,
        defer: () => bringToHerSurface(surface, {
          toastMsg: `对话期间已在${where}执行「${shownAct}」`,
        }),
      });
    }
  }, { signal: shellSignal });
  // 2026-12-01 用户决定关闭听歌小提案：不再主动轮询/弹出带歌提案，也不再自动把人切去听歌页
  // 2026-12-01 用户决定：早报 / 周报 / 月报直接在主页弹出阅读与反馈，稍后再看时在主页留轻量未读入口
  const briefCenter = createDeskBriefCenter({
    canAutoOpen: () => (
      activePosture === 'desk'
      && document.visibilityState !== 'hidden'
      && !spaceRoot.classList.contains('is-chat-summoned')
      && !document.querySelector('dialog[open]')
    ),
    onAskNijika: (ctx) => askNijika(ctx),
    onOpenArchive: () => switchPosture('review', { tab: 'briefs' }),
    onUnreadChange: (list) => { try { deskInstance?.setUnreadBriefs?.(list); } catch { /* ignore */ } },
  });
  let briefInitTimer = null;
  const onBriefVisibility = () => {
    if (document.visibilityState === 'visible' && activePosture === 'desk') {
      void briefCenter.refresh({ auto: true });
    }
  };
  if (isFixtureMode() || window.__hkForceSpaceStream) {
    window.__hkBriefCenter = briefCenter;
  }
  // 夹具测粘住：走包装后的 setPresence，不进真人路径
  window.__hkOmniSetPresence = (label) => omni.setPresence(label);
  let unreadThreads = 0, workshopWaiting = 0;
  let workshopReturnSource = null;
  let unreadFailed = false;   // 未读读不到 ≠ 没有未读（规范 1）：别把失败装成「顶栏没点」
  let unreadTimer = null;

  // 她先开口写进对话、他还没看的有几段（GET /api/chat/unread）
  let unreadSeen = null;   // 首轮只记基线，件数变多才粘住（ref）
  function noteUnreadBump(n) {
    if (unreadSeen !== null && n > unreadSeen) {
      herControlLabel = '同看 · 她说了新话';
      herControlFocus = '她说了新话';
      herControlUntil = Date.now() + 10000;
      rawSetPresence(herControlLabel);
      reportPresence({ focus: herControlFocus });
      // 人正停留在整页对话或展开了气泡栏时，自动把她刚追发的新话同步刷进画面（不抢键盘焦点）
      if (activePosture === 'talk') askInstance?.refresh?.();
      omni?.refreshIfIdle?.();
    }
    unreadSeen = n;
  }
  async function refreshUnread({ countOnly = false } = {}) {
    if (isFixtureMode() || document.visibilityState === 'hidden') return herLine?.invalidate();
    try {
      let data = consumeBootstrapField('chat_unread');
      if (!data) {
        const r = await fetch('/api/chat/unread', { credentials: 'same-origin' });
        if (!r.ok) {
          if (!unreadFailed) { unreadFailed = true; renderPostureTabs(); }
          return;
        }
        data = await r.json();
      }
      const n = Number(data?.threads) || 0;
      const changed = n !== unreadThreads || unreadFailed;
      noteUnreadBump(n);
      unreadThreads = n;
      unreadFailed = false;
      if (changed) renderPostureTabs();
      if (!countOnly && (n > 0 || herLine?.shown)) void herLine?.check();
    } catch {
      if (!unreadFailed) { unreadFailed = true; renderPostureTabs(); }
    }
  }
  if (isFixtureMode() || window.__hkForceSpaceStream) {
    window.__hkSimulateUnreadBump = (n) => {
      const next = Number(n) || 0;
      noteUnreadBump(next);
      unreadThreads = next;
      renderPostureTabs();
    };
  }
  // 台面左下角她先开口的那一句（计划阶段 2.3）：只在台面、页面看得见、对话栏没呼出时挂
  herLine = !isFixtureMode() ? createHerLine({
    host: spaceRoot,
    canShow: () => activePosture === 'desk' && !spaceRoot.dataset.conn && document.visibilityState !== 'hidden' && !spaceRoot.classList.contains('is-chat-summoned'),
    onOpen: (id) => handoff.openInBubble(id),   // 「看看」：在气泡里展开、直接能回（2026-11-22 以前是跳去整页对话）
  }) : null;

  const tabGlider = el('span', { class: 'sp-tab-glider is-hidden', 'aria-hidden': 'true' });
  const mobileTopbarMql = window.matchMedia('(max-width: 760px)');
  const onPhone = () => mobileTopbarMql.matches;
  const primary = (row) => isPrimaryPosture(row, onPhone());

  const mapLaunchItems = (rows, exactCurrent = false) => rows.map(([id, name, icon]) => {
    const chord = postureChord(id);
    return {
      id,
      label: name,
      icon,
      chord: chord ? formatChord(chord) : '',
      keywords: LAUNCH_KEYWORDS[id] || '',
      current: exactCurrent ? activePosture === id : navPosture(activePosture) === id,
    };
  });
  const launchpad = createLaunchpad({
    getGroups: () => launchGroups(onPhone()).map(({ label, rows }) => ({
      label,
      items: mapLaunchItems(rows, false),
    })),
    getSearchGroups: () => allLaunchGroups().map(({ label, rows }) => ({
      label,
      items: mapLaunchItems(rows, true),
    })),
    onPick: (id) => {
      if (id === parentPosture(activePosture)) returnToParent(id);
      else switchPosture(id);
    },
  });
  const closeMoreMenu = () => launchpad.close({ restoreFocus: false });
  const moreTrigger = el('button', {
    type: 'button', class: 'sp-more-nav-btn', 'aria-haspopup': 'dialog',
    onclick: (e) => { e.stopPropagation(); launchpad.toggle(); },
  }, spIcon('grid'), el('span', { class: 'sp-tab-label sp-more-label' }));

  const tabs = NAV_POSTURES.map(([id, label, icon]) => el('button', {
    type: 'button', role: 'tab', class: 'sp-posture-tab', 'data-posture-tab': id,
    onpointerenter: () => prefetchPosture(id),
    onfocus: () => prefetchPosture(id),
    onclick: () => {
      closeMoreMenu();
      if (id === activePosture) resetCurrentPosture();
      else if (id === parentPosture(activePosture)) returnToParent(id);
      else switchPosture(id);
    },
  }, spIcon(icon),
  id === 'talk' || id === 'workshop' ? el('span', { class: 'sp-tab-dot', 'aria-hidden': 'true', hidden: true }) : null,
  el('span', { class: 'sp-tab-label' }, label),
  el('kbd', { class: 'sp-tab-num num', hidden: true })));
  postureNav.replaceChildren(tabGlider, ...tabs, moreTrigger);

  const activeTabTarget = () => postureNav.querySelector('.sp-posture-tab.is-active:not(.is-secondary-tab), .sp-more-nav-btn.is-active');
  function renderPostureTabs({ instantIndicator = false } = {}) {
    const priorTab = activeTabTarget();
    const current = navPosture(activePosture);
    let prevShownGroup = '';
    for (const [i, row] of NAV_POSTURES.entries()) {
      const [id, label, , group] = row;
      const btn = tabs[i];
      const isCur = current === id;
      const isSecondary = !primary(row);
      btn.classList.toggle('is-active', isCur);
      btn.classList.toggle('is-secondary-tab', isSecondary);
      btn.classList.toggle('is-group-start', !isSecondary && Boolean(prevShownGroup) && prevShownGroup !== group);
      if (!isSecondary) prevShownGroup = group;
      const unread = (id === 'talk' && unreadThreads > 0) || (id === 'workshop' && workshopWaiting > 0);
      const unreadStale = id === 'talk' && unreadFailed;
      const name = unreadStale ? `${label}（未读读不到）` : unread ? `${label}（${id === 'workshop' ? `${workshopWaiting} 条待确认` : '她有新话'}）` : label;
      const chord = postureChord(id);
      const chordLabel = chord ? formatChord(chord) : '';
      btn.setAttribute('aria-selected', String(isCur));
      btn.setAttribute('aria-label', name);
      btn.dataset.tip = chordLabel ? `${name}（按 ${chordLabel}）` : name;
      if (id === 'talk' || id === 'workshop') {
        btn.classList.toggle('has-unread', unread);
        btn.classList.toggle('is-unread-stale', unreadStale && !unread);
        const dot = btn.querySelector('.sp-tab-dot');
        dot.hidden = !unread && !unreadStale;
        dot.classList.toggle('is-stale', unreadStale && !unread);
      }
      const kbd = btn.querySelector('kbd');
      kbd.hidden = !chordLabel;
      kbd.textContent = chordLabel;
    }

    const insideLaunchpad = NAV_POSTURES.some((row) => row[0] === current && !primary(row));
    const name = insideLaunchpad ? postureLabel(current) : '';
    const chord = formatChord(getBinding('global.launchpad'));
    moreTrigger.classList.toggle('is-active', insideLaunchpad);
    moreTrigger.querySelector('.sp-more-label').textContent = name;
    moreTrigger.dataset.tip = `${name ? `启动台 · 现在在「${name}」` : '启动台'}${chord ? `（按 ${chord}）` : ''}`;
    moreTrigger.setAttribute('aria-label', name ? `启动台，现在在${name}` : '启动台');
    if (!launchpad.root.isConnected) spaceRoot.append(launchpad.root);

    const activeTab = activeTabTarget();
    tabGlider.classList.toggle('is-hidden', !activeTab);
    if (activeTab) {
      slideIndicator(tabGlider, activeTab, { instant: instantIndicator });
      if (activeTab !== priorTab) activeTab.scrollIntoView?.({ block: 'nearest', inline: 'nearest' });
    }
  }

  const placeTabGlider = () => {
    const t = tabGlider.isConnected && activeTabTarget();
    if (!t) return;
    // 动画期间断点也会移动页签；从当前视觉位置续滑，不等动画落到旧坐标。
    const sliding = tabGlider.getAnimations?.().some((animation) => animation.id === 'hk-slide');
    slideIndicator(tabGlider, t, { instant: !sliding });
  };
  const tabGliderRo = typeof ResizeObserver === 'function' ? new ResizeObserver(placeTabGlider) : null;
  if (tabGliderRo) { tabGliderRo.observe(postureNav); tabGliderRo.observe(moreTrigger); } else window.addEventListener('resize', placeTabGlider);
  mobileTopbarMql?.addEventListener?.('change', () => renderPostureTabs({ instantIndicator: true }), { signal: shellSignal });

  const getShellChrome = () => {
    const resolved = document.documentElement.dataset.spaceAppearance === 'light' ? 'light' : 'dark';
    const primaryTabs = NAV_POSTURES.filter((row) => isPrimaryPosture(row, false)).map(([id, label, icon, group]) => ({
      id, label, icon, group,
      unread: id === 'talk' && unreadThreads > 0,
    }));
    const moreTabs = NAV_POSTURES.filter((row) => !isPrimaryPosture(row, false)).map(([id, label, icon]) => ({
      id, label, icon,
    }));
    return { appearance: resolved, primaryTabs, moreTabs };
  };
  function stepPosture(delta) {
    const step = Number(delta) < 0 ? -1 : 1;
    const i = Math.max(0, postureNavIndex(activePosture));
    const index = (i + step + NAV_POSTURES.length) % NAV_POSTURES.length;
    const [next] = NAV_POSTURES[index];
    if (next !== activePosture) playShortcutSfx('tab', { index });
    switchPosture(next, {}, { via: 'arrow' });
  }
  window.__hkSpaceShell = {
    switchPosture: (id, extra) => { closeMoreMenu(); if (id) switchPosture(String(id), extra); },
    stepPosture: (delta) => { closeMoreMenu(); stepPosture(delta); },
    summonChat: (open = true) => summonChat(open),
    openDecide: () => openDecideFromChat(),
    openLaunchpad: () => launchpad.open(),
    openCellar: () => openCellarFromChrome(),
    toggleAppearance: () => appearanceChrome.trigger(),
    openSettings: () => openSettingsFromChrome({
      onWallpaper: () => switchPosture('gallery', { wallpaperPicker: true }),
      onShortcutsChange: () => syncShortcutChrome(),
    }),
    getStatusSnapshot: () => ({
      posture: activePosture,
      appearance: document.documentElement.dataset.spaceAppearance === 'light' ? 'light' : 'dark',
      decideCount: lastDecideCount,
      unreadCount: unreadThreads,
      connOffline,
      sheet: isMacSheet,
    }),
    getShellChrome,
  };

  function syncShortcutChrome() {
    const chatChord = formatChord(getBinding('global.chat'));
    const cellarChord = formatChord(getBinding('global.cellar') || 'mod+/');
    const pageSearchChord = formatChord(getBinding('global.search'));
    chatBtn.dataset.tip = `打开对话（${chatChord}）`;
    // 放大镜永远开底册；听歌/看图页的 `/` 是页内搜，角标写 ⌘/ 以免误导
    searchBtn.dataset.tip = activePosture === 'music'
      ? `搜索（${cellarChord}）；本页搜歌按 ${pageSearchChord}`
      : activePosture === 'gallery'
        ? `搜索（${cellarChord}）；本页搜图按 ${pageSearchChord}`
        : activePosture === 'cinema'
          ? `搜索（${cellarChord}）；本页搜片按 ${pageSearchChord}`
          : `搜索（${cellarChord}）`;
    searchKbd.textContent = cellarChord;
    syncFullscreenChrome();
    appearanceChrome.sync();
    renderPostureTabs();
  }

  /** 再次点击当前顶栏图标：优先收起页内子层，否则平滑滚动回顶（interactivity-8） */
  function resetCurrentPosture() {
    const inst = activePosture === 'gallery' ? galleryInstance
      : activePosture === 'music' ? musicInstance
        : activePosture === 'cinema' ? cinemaInstance
          : activePosture === 'atelier' ? atelierInstance
            : activePosture === 'mail' ? mailInstance
              : null;
    if (inst?.hasBackLayer?.() && inst?.dismissBackLayer?.()) return;
    const behavior = motionReduced() ? 'auto' : 'smooth';
    if (stageViewport.scrollTop > 2) {
      stageViewport.scrollTo({ top: 0, behavior });
    }
    const scrollers = stageViewport.querySelectorAll(
      '.sp-obs-posture, .sp-fleet-panel:not([hidden]), .ask-viewport, .sp-rev-posture, .sp-sanc-list, .sp-cal-posture, .sp-mail-read-pane, .sp-cin-scroll, .spm-page, .sp-wall-grid, .sp-t3-card-section.is-in-workspace',
    );
    for (const sc of scrollers) {
      if (sc.scrollTop > 2) sc.scrollTo({ top: 0, behavior });
    }
  }

  function selectCartridge(nextId, { byUser = false } = {}) {
    if (!STAGE_CARTRIDGES[nextId] || nextId === activeCartridgeId) return;
    runViewTransition(() => {
      activeCartridgeId = nextId;
      spaceRoot.dataset.cartridge = nextId;
      backdropByUser = Boolean(byUser);
      const cfg = backdrop.applyCartridge(nextId);
      backdropByUser = false;
      if (deskInstance) deskInstance.update(deskData, cfg);
    });
    if (byUser) {
      try { localStorage.setItem('hk.space.cartridge', nextId); } catch { /* ignore */ }
      // 布景当场就换了；只是没存到服务器时说一声，不然刷新后变回去他不知道为什么
      updateStageCartridge('mount', nextId).then((saved) => {
        if (!saved.ok) toast('这次换的布景没存上，刷新后会变回原来的', 'error');
      });
    }
    reportPresence();
  }

  function ensurePostureView(postureId, extra = {}, mod = null) {
    const pickMod = (k) => mod || loadedModules.get(k);
    if (postureId === 'desk') {
      if (!deskInstance) {
        deskInstance = createDeskView({
          deskState: deskData,
          cartridge: backdrop.getCartridge(),
          onAskNijika: (ctx) => askNijika(ctx),
          onSwitchPosture: (target, opts) => switchPosture(target, opts),
          onRefreshDesk: () => refreshDeskEverywhere(),
          onMarkCard: async (cardId, verdict, { quiet = false, shown }) => {
            frictionWatch.noteCardAction(cardId);
            try {
              await deskSync.mark(cardId, verdict, shown);
              if (shellSignal.aborted) return;
              if (!quiet) toast(verdict === 'done' ? '记下了：做完了' : '收起了');
            } catch (err) {
              if (shellSignal.aborted) return;
              if (err?.status === 409) {
                const fresh = await refreshDeskEverywhere();
                if (!fresh || quiet || shellSignal.aborted) return;
                if (fresh.unavailable) toast('这次没记上，台面暂时读不到', 'error', { action: { label: '重新加载', run: refreshDeskEverywhere } });
                else toast('台面刚刚已更新，已为你刷新');
              } else if (!quiet) toast('没记上，再点一次试试', 'error');
            }
          },
          // 台面卡片关联了还在等你定的提案：就地给选项（数据和顶栏「等你定」是同一份）
          getPendingItem: (id) => decide.findPending(id),
          renderDecision: (item, options) => embedDecision(item, { ...options, onApproval: decide.refresh }),
          onOpenChat: (_item, _run, thread, card) => openTalkThread(thread, card),
          grokHub: isFixtureMode() ? null : createDeskGrokHub({
            onOpenTaskThread: (threadId) => openTalkThread(threadId),
            onVisibilityChange: () => { try { deskInstance?.update?.(); } catch { /* ignore */ } },
            isViewer: Boolean(deskData?.viewer),
          }),
          onDecided: () => decide.refresh(),
          onOpenBriefs: (id) => briefCenter.open(id),
          onRollbackDesk: async () => {
            try {
              await rollbackDeskState();
              await refreshDeskEverywhere();
              toast('已退回上一版台面编排');
            } catch {
              toast('上一版台面记录已归档', 'error');
            }
          },
        });
        deskInstance.setUnreadBriefs(briefCenter.getUnread());
      }
      return deskInstance.root;
    }

    if (BOARD_IDS.has(postureId)) {      // 看数的页面共用一个视图；经济页内再分个人 / 代购 / 合伙卡牌 / 自营生意
      const hasExplicitTrack = extra.track != null || extra.fromPosture === 'ledger' || extra.fromPosture === 'mercari';
      const economyTrack = resolveEconomyTrack(extra.fromPosture || postureId, extra.track);
      if (!obsInstance) {
        obsInstance = pickMod('economy').createObservatoryView({
          snapshot: obsData,
          onRetrySnapshot: () => refreshObservatory({ force: true }),
          initialBoard: postureId,
          onOriginChat: async id => { await switchPosture('talk'); if (activePosture === 'talk') askInstance?.openThread(Number(id)); },
          initialTrack: economyTrack,
          onAskNijika: (ctx) => askNijika(ctx),
          onPresenceChange: (info) => {
            if (!BOARD_IDS.has(activePosture)) return;
            omni.setPresence(`同看 · ${info.label}`);
            reportPresence({
              focus: info.label,
              ...(info.board === 'economy' || info.track
                ? { finance_track: info.track || 'personal', lens: 'finance' }
                : {}),
            });
          },
        });
      } else {
        obsInstance.setBoard(postureId, hasExplicitTrack ? { track: economyTrack } : {});
      }
      if (postureId === 'projects') obsInstance.showProjects?.(extra.commissions, extra.project);
      refreshObservatoryIfOld();   // activePosture 这时已经是这一页
      return obsInstance.root;
    }

    if (postureId === 'music') {
      if (!musicInstance) {
        musicInstance = pickMod('music').createMusicStageView({
          onAskNijika: (ctx) => askNijika(ctx),
          onPresenceChange: (info) => {
            if (activePosture === 'music') {
              omni.setPresence(info.label);
            }
            reportPresence({ songId: info.songId });
          },
        });
      }
      musicInstance.reveal();
      return musicInstance.root;
    }

    if (postureId === 'talk') {
      // 整页对话 = 新对话页。它和壳的往来都走这几个回调，不用 window 上的自定义事件
      if (!askInstance) {
        askInstance = pickMod('talk').createAskView({
          draft: conversationDraft,
          onRunFinished: (parts) => { followChatGoto(parts); return refreshAfterRun(); },
          openCreation: (slug) => openCreation(slug, { force: true, chatRoot: askInstance?.root }),
          embedCreation,
          openPage: (ui) => openPage(ui),
          openDecide: () => openDecideFromChat(),
        });
      }
      askInstance.reveal();
      openThreadFromHash();
      return askInstance.root;
    }

    if (postureId === 'atelier') {
      if (!atelierInstance) {
        atelierInstance = pickMod('atelier').createAtelierView({
          onAskNijika: (ctx) => askNijika(ctx),
          onPresenceChange: (info) => {
            if (activePosture !== 'atelier') return;
            omni.setPresence(`同看 · ${info.label}`);
            reportPresence({ focus: info.label, ...(info.focusCard !== undefined ? { focus_card: info.focusCard } : {}) });
          },
        });
      }
      if (extra.workId > 0) atelierInstance.open(extra.workId, extra.versionId > 0 ? { version: extra.versionId } : {});
      else atelierInstance.reveal();
      return atelierInstance.root;
    }

    if (postureId === 'growth') {
      if (!growthInstance) {
        growthInstance = pickMod('growth').createGrowthView({
          onAskNijika: (ctx) => askNijika(ctx),
          onPresenceChange: (info) => {
            if (activePosture !== 'growth') return;
            omni.setPresence(`同看 · ${info.label}`);
            reportPresence({ focus: info.label });
          },
        });
      }
      growthInstance.reveal();
      return growthInstance.root;
    }
    if (postureId === 'workshop') {
      const mergedExtra = { ...extra, threadId: extra.threadId || extra.thread || '', envId: extra.envId || extra.env || '', mode: extra.mode || parseSpaceParams().get('mode') || '' };
      ensureT3Instance(mergedExtra, mod);
      t3Instance.root.classList.remove('is-parked'); t3Instance.root.inert = false; t3Instance.root.setAttribute('aria-hidden', 'false');
      t3Instance.reveal(mergedExtra);
      return t3Instance.root;
    }
    if (postureId === 'calendar') {
      calInstance ||= pickMod('calendar').createCalendarView({
        onAskNijika: (ctx) => askNijika(ctx),
        onPresenceChange: (info) => {
          if (activePosture !== 'calendar') return;
          omni.setPresence(`同看 · ${info.label}`);
          reportPresence({ focus: info.label, ...(info.focusCard !== undefined ? { focus_card: info.focusCard } : {}) });
        },
      });
      calInstance.reveal(extra);
      return calInstance.root;
    }
    if (postureId === 'mail') {
      mailInstance ||= pickMod('mail').createDeferredMailView({
        onMounted: () => omni.refreshSceneContext(),
        onAskNijika: (ctx) => askNijika(ctx),
        onPresenceChange: (info) => {
          if (activePosture !== 'mail') return;
          omni.setPresence(`同看 · ${info.label}`);
          reportPresence({ focus: info.label, ...(info.focusCard !== undefined ? { focus_card: info.focusCard } : {}) });
        },
      });
      mailInstance.reveal(extra);
      return mailInstance.root;
    }
    if (postureId === 'gallery') {
      galleryInstance ||= pickMod('gallery').createGalleryView({
        onOpenAtelier: () => switchPosture('atelier'),
        onContinue: (src, title, item) => continueGalleryWork({ src, title, item, generation: switchGen }, {
          isCurrent: (generation) => generation === switchGen && activePosture === 'gallery',
          loadAtelier: () => loadPostureChunk('atelier'), open: (extra) => switchPosture('atelier', extra),
          onSaved: (open) => toast('已存到画桌', 'ok', { action: { label: '打开作品', run: open } }),
        }),
        getCurrent: () => (backdrop.isCustomWallpaper() ? String(backdrop.getWallpaper() || '') : ''),
        defaultSrc: STAGE_CARTRIDGES[SINGLE_THEME].wallpaper,
        onPick: (src) => { wallpaperApplyGen += 1; backdropByUser = true; backdrop.applyWallpaper(src); backdropByUser = false; },
        onPresenceChange: (info) => {
          if (activePosture !== 'gallery') return;
          omni.setPresence(`同看 · ${info.label}`);
          reportPresence({ focus: info.label });
        },
        onRevision: () => gallerySession?.kick?.(),
      });
      galleryInstance.reveal(extra);
      if (!gallerySession) {
        gallerySession = connectSpaceSession('gallery', galleryInstance, post, () => window.dispatchEvent(new CustomEvent('hk-space-control-change')));
      } else gallerySession.kick?.();
      return galleryInstance.root;
    }
    if (postureId === 'cinema') {
      cinemaInstance ||= pickMod('cinema').createCinemaView({
        onAskNijika: (ctx) => askNijika(ctx),
        onPresenceChange: (info) => {
          if (activePosture !== 'cinema') return;
          omni.setPresence(`同看 · ${info.label}`);
          reportPresence({ focus: info.label });
        },
        onRevision: () => cinemaSession?.kick?.(),
      });
      cinemaInstance.reveal();
      if (!cinemaSession) {
        cinemaSession = connectSpaceSession('cinema', cinemaInstance, post, () => window.dispatchEvent(new CustomEvent('hk-space-control-change')));
      } else cinemaSession.kick?.();
      return cinemaInstance.root;
    }
    if (postureId === 'books') {
      booksInstance ||= pickMod('books').createBooksView({
        initialBookId: Number(extra.bookId) || 0,
        onAskNijika: (ctx) => askNijika(ctx),
        onPresenceChange: (info) => {
          if (activePosture !== 'books') return;
          omni.setPresence(`同看 · ${info.label}`);
          reportPresence({ focus: info.label });
        },
      });
      booksInstance.reveal(extra);
      return booksInstance.root;
    }
    if (postureId === 'review') {
      reviewInstance ||= pickMod('review').createDeferredReviewView({
        onMounted: () => omni.refreshSceneContext(),
        initialDate: extra.date || initialReviewDate,
        initialTab: extra.tab || initialReviewTab || 'daily',
        initialSessionId: extra.sessionId || initialSessionId || null,
        onAskNijika: (ctx) => askNijika(ctx),
        onPresenceChange: (info) => {
          if (activePosture !== 'review') return;
          omni.setPresence(`同看 · ${info.label}`);
          reportPresence({ focus: info.label });
        },
      });
      reviewInstance.reveal(extra);
      return reviewInstance.root;
    }

    return ensurePostureView('desk', extra);
  }

  function ensureT3Instance(mergedExtra = {}, mod = null) {
    const wsMod = mod || loadedModules.get('workshop');
    t3Instance ||= wsMod.createT3WorkspaceView({
      getReturnSource: () => (workshopOverlay?.isOpen?.() ? null : workshopReturnSource),
      onReturnSource: () => { const src = workshopReturnSource; workshopReturnSource = null; if (src?.posture && src.posture !== 'workshop') switchPosture(src.posture); },
      onAskNijika: (ctx) => {
        if (workshopOverlay?.isOpen?.() && activePosture === 'talk' && askInstance) {
          workshopOverlay.close({ restoreFocus: false });
          (askInstance.applyContext ? askInstance.applyContext(ctx) : askInstance.focus(ctx?.prompt || ''));
          return;
        }
        askNijika(ctx);
      },
      initialThreadId: mergedExtra.threadId || '', initialEnvId: mergedExtra.envId || '',
      onPresenceChange: (info) => {
        if (activePosture !== 'workshop' && !workshopOverlay?.isOpen?.()) return;
        omni.setPresence(`同看 · ${info.label}`); omni.refreshSceneContext();
        reportPresence({ focus: info.focus || info.label, focus_card: info.focusCard || null });
      },
      onBridgeAction: (act) => (act === 'summon-chat' ? summonChat() : act === 'open-cellar' ? openCellarFromChrome()
        : act === 'escape' ? (launchpad.isOpen() ? closeMoreMenu() : speakBarOpen() ? summonChat(false) : workshopOverlay?.isOpen?.() ? workshopOverlay.close() : null)
        : (launchpad.isOpen() && closeMoreMenu(), songMenuOpen() && closeSongMenu())),
      onFullscreenEscape,
      onBridgeKeyDown: (e, doc) => { if (bridgeWorkshopShortcut(e, doc)) onKeyDown(e); },
    });
    return t3Instance;
  }
  workshopOverlay = createWorkshopOverlay({
    host: spaceRoot,
    prepareCss: () => ensurePostureCss('workshop', { required: true }),
    loadModule: () => (cancelled ? null : loadPostureChunk('workshop')),
    mountInstance: (mod, extra) => { if (cancelled || !mod) return null; const inst = ensureT3Instance(extra, mod); inst.reveal(extra); return inst.root; },
    getCurrentTarget: () => t3Instance?.getCurrentTarget?.() || null,
    getBackgroundEls: () => [stageViewport, topBar],
    getReturnLabel: () => postureLabel(activePosture) || '',
    onOpenChange: (isOpen) => {
      if (spaceRoot.classList.contains('is-chat-summoned')) t3Instance?.setConversation?.(isOpen);
      if (!isOpen) { omni.setPresence(defaultPresenceFor(activePosture)); omni.refreshSceneContext(); reportPresence(); }
    },
    onExpandFullPage: (target) => { workshopReturnSource = { posture: activePosture, label: postureLabel(activePosture) || '上一页' }; switchPosture('workshop', target, { instant: true, via: 'jump' }); },
    onCloseConceal: () => { t3Instance?.conceal?.(); },
    onLoadError: () => { if (!cancelled) toast('工坊加载失败，请再点一次重试', 'error'); },
  });
  if (isFixtureMode() || window.__hkForceSpaceStream) window.__hkWorkshopOverlay = workshopOverlay;
  const openWorkshopOverlay = (extra = {}) => workshopOverlay.open(extra);

  function returnToParent(id) {
    if (history.state?.hkPosture === activePosture && history.state.hkPrev === id) history.back();
    else switchPosture(id);
  }

  function defaultPresenceFor(postureId) {
    if (postureId === 'gallery') return '同看 · 空间壁纸';
    if (postureId === 'talk') return '同处 · 对话';
    return `同看 · ${postureLabel(postureId) || '台面'}`;
  }

  function syncPostureHash(posture, { push = false, from = '', extra = {} } = {}) {
    try {
      if (posture === 'gallery' && extra?.wallpaperPicker) return;
      const cur = location.hash || '';
      if (cur && !cur.startsWith('#/space')) return;     // 不在新空间（旧桌面、搜索页）就不碰地址
      const current = unlistedInHash(cur) || postureInHash(cur);
      const workQuery = posture === 'atelier' && extra.workId > 0
        ? `?work=${extra.workId}${extra.versionId > 0 ? `&v=${extra.versionId}` : ''}`
        : '';
      const deepQuery = workQuery || (posture === 'mail' ? mailHashQuery(extra) : '')
        || (posture === 'books' && Number(extra.bookId) > 0 ? `?id=${Number(extra.bookId)}` : '');
      const h = `#/space/${posture}${deepQuery}`;
      // 地址已经带着对象时保留它；裸 #/space 或 #/space/ 仍规范化为 #/space/desk。直接打开子页也记下这一格，供后续哈希跳转识别来处。
      if (current === posture && !deepQuery && cur !== '#/space' && cur !== '#/space/') {
        if (parentPosture(posture) && history.state?.hkPosture !== posture) {
          history.replaceState({ ...(history.state || {}), hkPosture: posture, ...(from ? { hkPrev: from } : {}) }, '');
        }
        return;
      }
      // 记下这一步从哪来：Esc 退回的正好是上一步时走浏览器后退，免得历史里多出一格、后退要按两次
      if (push && cur) history.pushState({ hkPosture: posture, hkPrev: from }, '', h);
      else history.replaceState({ ...(history.state || {}), hkPosture: posture }, '', h);
    } catch { /* 地址写不了就算了，页面照样切 */ }
  }

  /** 顶栏里往右走新页从右边来，往左从左边来；父子页之间或不在页面序列里的屏幕走上浮。 */
  function postureEnterFrom(fromId, toId) {
    const a = postureNavIndex(fromId);
    const b = postureNavIndex(toId);
    if (a < 0 || b < 0) return 'rise';
    if (b > a) return 'right';
    if (b < a) return 'left';
    return 'rise';
  }

  function postureViewExists(postureId) {
    if (postureId === 'desk') return Boolean(deskInstance);
    if (BOARD_IDS.has(postureId)) return Boolean(obsInstance);
    if (postureId === 'music') return Boolean(musicInstance);
    if (postureId === 'talk') return Boolean(askInstance);
    if (postureId === 'atelier') return Boolean(atelierInstance);
    if (postureId === 'calendar') return Boolean(calInstance);
    if (postureId === 'mail') return Boolean(mailInstance);
    if (postureId === 'gallery') return Boolean(galleryInstance);
    if (postureId === 'review') return Boolean(reviewInstance);
    if (postureId === 'cinema') return Boolean(cinemaInstance);
    if (postureId === 'growth') return Boolean(growthInstance);
    if (postureId === 'workshop') return Boolean(t3Instance);
    if (postureId === 'books') return Boolean(booksInstance);
    return false;
  }

  // 记住各姿态的滚动位置：从对话/气泡切去别的页再返回时恢复滚动位置（含整页对话内部 .ask-viewport），不跳回顶部或底部
  const postureScroll = new Map();
  function savePostureScroll(postureId) {
    if (!postureId) return;
    const viewRoot = stageViewport.firstElementChild;
    const inner = postureId === 'talk' ? viewRoot?.querySelector?.('.ask-viewport') : null;
    const atBottom = inner ? (inner.scrollHeight - inner.clientHeight - inner.scrollTop) <= 24 : false;
    postureScroll.set(postureId, {
      stage: stageViewport.scrollTop || 0,
      view: viewRoot && viewRoot !== t3Instance?.root ? (viewRoot.scrollTop || 0) : 0,
      ...(inner ? { inner: inner.scrollTop || 0, atBottom } : {}),
    });
  }
  function restorePostureScroll(postureId, viewNode) {
    const saved = postureScroll.get(postureId);
    if (!saved) return false;
    stageViewport.scrollTop = saved.stage || 0;
    if (viewNode && saved.view) viewNode.scrollTop = saved.view;
    if (postureId === 'talk' && typeof saved.inner === 'number' && !parseSpaceParams().get('thread')) {
      const applyInner = () => {
        const inner = viewNode?.querySelector?.('.ask-viewport');
        if (!inner) return;
        inner.scrollTop = saved.atBottom ? inner.scrollHeight : saved.inner;
      };
      applyInner();
      requestAnimationFrame(() => { applyInner(); requestAnimationFrame(applyInner); });
    }
    return true;
  }

  let switchGen = 0, mountedPosture = '';
  function switchPosture(wantPosture, extra = {}, { instant = false, record = true, fromHistory = false, via = '' } = {}) {
    const legacySanctuarySlug = wantPosture === 'sanctuary' ? String(extra?.slug || '').trim() : '';
    const isWallpaperOverlay = wantPosture === 'gallery' && Boolean(extra?.wallpaperPicker);
    const resolved = isWallpaperOverlay ? 'gallery' : resolvePosture(wantPosture, extra.lens, extra.track);
    if (legacySanctuarySlug) queueMicrotask(() => openCreation(legacySanctuarySlug, { force: true }));
    const nextPosture = resolved;
    if (workshopOverlay?.isActive?.()) {
      workshopOverlay.close({ restoreFocus: false, conceal: nextPosture !== 'workshop' });
    }
    if (nextPosture === 'workshop' && via !== 'jump') workshopReturnSource = null;
    if (!isWallpaperOverlay && !isPosture(nextPosture)) return null;
    const inferredTab = inferReviewTab(wantPosture, extra.lens, extra.tab);
    const hasExplicitTrack = extra.track != null || wantPosture === 'ledger' || wantPosture === 'mercari';
    const resolvedExtra = {
      ...extra,
      ...(inferredTab && !extra.tab ? { tab: inferredTab } : {}),
      fromPosture: wantPosture,
      track: nextPosture === 'economy' && hasExplicitTrack ? resolveEconomyTrack(wantPosture, extra.track) : extra.track,
    };
    const fromPosture = activePosture;
    const firstBuild = !postureViewExists(nextPosture);
    const myGen = ++switchGen;
    let reusedView = false;

    const mountViewNode = (viewNode, prevPosture) => {
      const keepT3 = t3Instance?.root?.parentNode === stageViewport ? t3Instance.root : null;
      reusedView = viewNode === keepT3 || stageViewport.firstElementChild === viewNode;
      if (keepT3) {
        const parkT3 = nextPosture !== 'workshop';
        if (parkT3 && document.activeElement && (document.activeElement === keepT3 || keepT3.contains(document.activeElement))) {
          try { keepT3.querySelector('iframe')?.contentDocument?.activeElement?.blur?.(); } catch { /* ignore */ }
          try { document.activeElement.blur?.(); } catch { /* ignore */ }
          try { stageViewport.focus({ preventScroll: true }); } catch { /* ignore */ }
        }
        keepT3.classList.toggle('is-parked', parkT3);
        keepT3.inert = parkT3;
        keepT3.setAttribute('aria-hidden', String(parkT3));
      }
      if (prevPosture !== nextPosture && document.activeElement && document.activeElement !== stageViewport
          && stageViewport.contains(document.activeElement) && (!keepT3 || !keepT3.contains(document.activeElement))) {
        try { document.activeElement.blur?.(); } catch { /* ignore */ }
      }
      for (const ch of [...stageViewport.children]) { if (ch !== viewNode && ch !== keepT3) ch.remove(); }
      if (!reusedView) {
        stageViewport.prepend(viewNode);
        const restored = (fromHistory || !record || nextPosture === 'talk') && restorePostureScroll(nextPosture, viewNode);
        if (!restored) stageViewport.scrollTop = 0;
      }
    };

    const changed = nextPosture !== fromPosture;
    const animateEnter = () => {
      const node = stageViewport.firstElementChild;
      if (!instant && changed && node && !reusedView && nextPosture !== 'workshop') {
        const talkLike = nextPosture === 'talk';
        enter(node, { from: talkLike || !firstBuild ? 'fade' : postureEnterFrom(fromPosture, nextPosture), dist: talkLike || !firstBuild ? 0 : 8, spring: 'smooth', afterPaint: firstBuild && !talkLike });
      }
    };
    const commitStage = (mod = null) => {
      const prevMounted = mountedPosture;
      if (prevMounted && prevMounted !== nextPosture) savePostureScroll(prevMounted);
      if (prevMounted === 'gallery' && nextPosture !== 'gallery') {
        spaceRoot.classList.remove('is-gal-viewing', 'is-gal-scrolled');
        galleryInstance?.conceal?.(); gallerySession?.dispose(); gallerySession = null;
      }
      if (prevMounted && prevMounted !== nextPosture) document.querySelectorAll('dialog[open]').forEach((d) => { d.dataset.hkSwitchedPosture = '1'; try { d.close(); } catch { /* ignore */ } });
      if (prevMounted === 'music' && nextPosture !== 'music') musicInstance?.conceal?.();
      if (prevMounted === 'books' && nextPosture !== 'books') booksInstance?.conceal?.();
      if (prevMounted === 'cinema' && nextPosture !== 'cinema') { cinemaInstance?.conceal?.(); cinemaSession?.dispose(); cinemaSession = null; }
      if (prevMounted === 'projects' && nextPosture !== 'projects') obsInstance?.hideProjects?.();
      if (prevMounted === 'fleet' && nextPosture !== 'fleet') obsInstance?.hideFleet();
      if (prevMounted === 'workshop' && nextPosture !== 'workshop') t3Instance?.conceal?.();
      if (prevMounted === 'growth' && nextPosture !== 'growth') growthInstance?.conceal?.();
      mountedPosture = nextPosture;
      spaceRoot.dataset.posture = BOARD_IDS.has(nextPosture) ? 'observatory' : nextPosture;
      emitShellStatus();
      spaceRoot.dataset.board = BOARD_IDS.has(nextPosture) ? nextPosture : '';
      omni.setPresence(defaultPresenceFor(nextPosture));
      const viewNode = ensurePostureView(nextPosture, resolvedExtra, mod);
      if (firstBuild || prevMounted !== nextPosture) omni.setSceneContext();
      mountViewNode(viewNode, prevMounted || fromPosture);
      if (nextPosture === 'fleet') obsInstance?.showFleet();
      if (prevMounted && prevMounted !== 'desk' && nextPosture === 'desk') recheckDeskReplies(viewNode);
      reportPresence();
      if (nextPosture === 'desk') { if (unreadThreads > 0) void herLine?.check(); } else herLine?.hide();
      animateEnter();
    };
    // 切界面不用 document.startViewTransition：只让新的一幕自己淡入、上浮几个像素；懒加载模块就绪后与 data-posture 原子落盘，避免空舞台闪帧。
    if (changed) postureTrail.note(fromPosture, nextPosture, { record });
    syncPostureHash(nextPosture, { push: changed && record && !fromHistory, from: changed && record ? fromPosture : '', extra: resolvedExtra });
    activePosture = nextPosture;
    if (changed) void refreshShelf();
    closeMoreMenu();
    syncShortcutChrome();
    const canSync = nextPosture === 'desk' || postureViewExists(nextPosture) || loadedModules.has(chunkKeyFor(nextPosture));
    let readyPromise = null;
    if (canSync) {
      void ensurePostureCss(nextPosture);
      commitStage();
    } else {
      readyPromise = Promise.all([ensurePostureCss(nextPosture), loadPostureChunk(nextPosture)]).then(([, mod]) => {
        if (cancelled || myGen !== switchGen || activePosture !== nextPosture || !mod) return false;
        commitStage(mod);
        return true;
      }).catch(async () => {
        const stillCurrent = () => !cancelled && myGen === switchGen && activePosture === nextPosture;
        if (!stillCurrent()) return false;
        const stale = await isSpaceBuildMissing();
        if (stillCurrent()) toast(stale
          ? '这个标签页的旧版资源已不可用。先保存草稿，再刷新页面。'
          : '这一页加载失败，请再点一次重试', 'error');
        return false;
      });
    }
    if (changed && nextPosture === 'desk') void briefCenter.refresh({ auto: true });
    if (changed) postureStack = notePostureChange(postureStack, fromPosture, nextPosture, record);
    if (changed && nextPosture === 'talk') {
      try { decide.close?.(); } catch { /* ignore */ }
      try { recentChange.hushForConverse?.(); } catch { /* ignore */ }
      if (spaceRoot.classList.contains('is-chat-summoned')) {
        spaceRoot.classList.remove('is-chat-summoned');
        chatBtn.setAttribute('aria-pressed', 'false'); chatBtn.classList.remove('is-active');
        try { omni.detachStream?.(); } catch { /* ignore */ }
        try { omni.closeDrawer(); } catch { /* ignore */ }
        try { omni.input.blur(); } catch { /* ignore */ }
      }
    } else if (changed && nextPosture === 'workshop' && onPhone()) { summonChat(false); }
    let honorDecideOnLeaveTalk = false;
    const bubbleOn = changed && spaceRoot.classList.contains('is-chat-summoned');
    const pendingWant = pendingHerSurface?.want;
    if (changed && pendingHerSurface) {
      if (fromPosture === 'talk') {
        honorDecideOnLeaveTalk = nextPosture === 'desk' || nextPosture === pendingHerSurface.want;
        if (honorDecideOnLeaveTalk) flushPendingHerSurface(nextPosture);
        else clearPendingHerSurface();
      } else if (nextPosture === 'desk' || nextPosture === pendingHerSurface.want) flushPendingHerSurface(nextPosture);
      else if (bubbleOn) clearPendingHerSurface();
    } else if (changed && fromPosture === 'talk') honorDecideOnLeaveTalk = nextPosture === 'desk';
    if (changed) handoff.switched(fromPosture, nextPosture, fromHistory || !record, Boolean(pendingWant));
    frictionWatch.notePosture(nextPosture, { via: via || (fromHistory ? 'history' : '') });
    if (changed && fromPosture === 'talk') {
      try { askInstance?.hide?.(); } catch { /* ignore */ }
      const honorDeferred = honorDecideOnLeaveTalk;
      queueMicrotask(() => { if (honorDeferred) flushDeferredOverlays(); else clearDeferredOverlays(); });
    } else if (changed && bubbleOn && fromPosture !== 'talk') {
      if (!(nextPosture === 'desk' || (pendingWant && nextPosture === pendingWant))) queueMicrotask(() => { clearDeferredOverlays(); });
    }
    return readyPromise;
  }

  function reportPresence(extra = {}) {
    if (isMacSheet) return;
    const curSong = musicPlayer.current?.() || null;
    const merged = { ...extra };
    // 粘住期内：其它路径上报的 focus 不要盖掉「她在… / 她带你…」
    if (Date.now() < herControlUntil && herControlFocus
        && !stickyPresenceText(merged.focus)) {
      merged.focus = herControlFocus;
    }
    syncPresence({
      posture: activePosture,
      cartridge: activeCartridgeId,
      ...(curSong ? {
        song: {
          id: String(curSong.id || ''),
          title: String(curSong.title || ''),
          artist: String(curSong.artist || ''),
          lyric_line: String(merged.lyric_line || ''),
        },
      } : {}),
      ...merged,
    });
  }

  function openDecideFromChat() {
    herControlLabel = '同看 · 她提了等你定的事';
    herControlFocus = '她提了等你定的事';
    herControlUntil = Date.now() + 10000;
    rawSetPresence(herControlLabel);
    reportPresence({ focus: herControlFocus });
    clearPendingDecide();
    decide.open();
  }

  // 回复里的「去看看」、浮条上的「去看看」、日历留痕跳复盘：切到那一页；带日期/子页签时直接定位过去。
  // 2026-11-16 整体性：听歌 / 看图 / 放映厅 / 画桌 等顶栏页也要能被指针打开，不然虹夏说「去看看」新功能没反应。
  // 2026-11-16 ref：自留地 / 项目 / 机器也要认；slug、work_id、date 一并落到对象。
  function openPage(ui) {
    const page = ui?.page;
    if (!page) return;
    if (page === 'decide') return openDecideFromChat();
    if (page === 'sanctuary') {
      const slug = String(ui?.slug || ui?.id || '').trim();
      if (slug) openCreation(slug, { force: true });
      return;
    }
    if (RETIRED_CONSUMER_POSTURES.has(page)) {
      const retiredName = ui?.label || PAGE_LABEL[page] || page;
      toast(`「${retiredName}」已独立为原生 App，不在主空间内打开`);
      return;
    }
    const known = ['calendar', 'ledger', 'mercari', 'economy', 'rhythm', 'review',
      'music', 'gallery', 'cinema', 'atelier', 'mail', 'talk', 'desk', 'growth', 'books',
      'projects', 'fleet', 'workshop', 't3'];
    if (!known.includes(page)) return;
    const want = page === 'rhythm' ? 'review'
      : page === 't3' ? 'workshop'
      : (page === 'ledger' || page === 'mercari' || page === 'economy') ? 'economy'
      : page;
    const label = ui.label || PAGE_LABEL[page] || PAGE_LABEL[want] || page;
    herControlLabel = `同看 · 她让你看${label}`;
    herControlFocus = `她让你看：${label}`;
    herControlUntil = Date.now() + 10000;
    rawSetPresence(herControlLabel);
    reportPresence({ focus: herControlFocus });
    clearPendingHerSurface();
    dismissSpeakBarForSurface();
    const extra = extractDeepExtra(ui, want);
    if (want === 'workshop' && activePosture !== 'workshop') {
      void openWorkshopOverlay(extra);
      return;
    }
    const done = switchPosture(page === 'ledger' || page === 'mercari' ? page : want, extra, want === 'workshop' ? { via: 'jump' } : {});
    if (done?.then) void done.then(() => applyDeepToActiveView(want, extra, activePosture, getActiveViews()));
    else applyDeepToActiveView(want, extra, activePosture, getActiveViews());
  }
  if (isFixtureMode() || window.__hkForceSpaceStream) window.__hkOpenPage = openPage;
  const onOpenPage = (ev) => openPage(ev.detail);
  window.addEventListener('hakoniwa:open-page', onOpenPage);
  // 听歌操纵 action=open：旧桌面听 nijika-open-music；新空间以前漏了（ref）
  // 整页对话中不打断：走 bring 寄存（ref）
  const onOpenMusic = () => {
    herControlLabel = '同看 · 她在听歌 · 打开听歌';
    herControlFocus = '她在听歌：打开听歌';
    herControlUntil = Date.now() + 10000;
    rawSetPresence(herControlLabel);
    reportPresence({ focus: herControlFocus });
    bringToHerSurface('music', {
      toastMsg: '已打开听歌',
      defer: () => bringToHerSurface('music', { toastMsg: '对话期间已打开听歌' }),
    });
  };
  window.addEventListener('nijika-open-music', onOpenMusic);
  window.addEventListener('hakoniwa:open-t3', (ev) => {
    const d = ev?.detail || {};
    clearPendingHerSurface();
    dismissSpeakBarForSurface();
    if (d.project && !d.threadId && !d.mode && !d.envId) {
      switchPosture('projects', { commissions: true, project: d.project });
      return;
    }
    const wsExtra = { threadId: d.threadId || '', envId: d.envId || '', project: d.project || '', mode: d.mode || '', assistant: d.assistant };
    if (activePosture !== 'workshop') {
      void openWorkshopOverlay(wsExtra);
      return;
    }
    switchPosture('workshop', wsExtra, { instant: true, via: 'jump' });
    if (d.threadId) t3Instance?.openThread?.({ threadId: d.threadId, envId: d.envId || '', viewMode: d.mode || 'desk' });
  }, { signal: shellSignal });

  // 回复里的「打开作品」：仅在他本人明确点击（force）时在弹层里打开她做的那一件，不再自动切去已收起的自留地展示页。
  function openCreation(slug, { force = false, chatRoot = omni.root } = {}) {
    if (!slug || !force) return;
    // 打开她做的作品也粘住一眼（ref）
    herControlLabel = '同看 · 她做的作品';
    herControlFocus = '她做的作品';
    herControlUntil = Date.now() + 10000;
    rawSetPresence(herControlLabel);
    reportPresence({ focus: herControlFocus });
    // 气泡里点「打开作品」：先收起说话栏，别和作品弹层叠两层（ref / ref）
    dismissSpeakBarForSurface();
    // embedded：别盖掉主姿态的自留地夹具钩子（ref）
    void Promise.all([loadPostureChunk('sanctuary'), loadCellar()]).then(([sancMod, cMod]) => {
      if (cancelled || !sancMod || !cMod) return;
      const view = sancMod.createSanctuaryView({
        initialSlug: slug,
        embedded: true,
        onAskNijika: (ctx) => {
          modal.close();
          if (ctx.readKitSnapshot && chatRoot === askInstance?.root) {
            chatRoot.dispatchEvent(new CustomEvent('hakoniwa:kit-focus', { detail: ctx }));
            askInstance.focus(ctx.prompt);
          } else askNijika(ctx);
        },
      });
      view.root.addEventListener('hakoniwa:kit-focus', ({ detail }) => {
        chatRoot?.dispatchEvent(new CustomEvent('hakoniwa:kit-focus', { detail }));
      });
      const modal = cMod.mountModalDialog({ title: '作品', wide: true, bodyNode: view.root, onClose: () => view.dispose() });
      modal.dialog.classList.add('hk-artifact-dialog');
    });
  }
  // 对话里直接展开她做的作品（计划阶段 6.1）：和台面上的小画框同一个沙箱（embedded），返回收起时调的函数
  function embedCreation(slug, node, { previous = false, onDetail } = {}) {
    // 内嵌展开也粘住，与大窗打开同口径（ref）
    if (slug) {
      herControlLabel = '同看 · 她做的作品';
      herControlFocus = '她做的作品';
      herControlUntil = Date.now() + 10000;
      rawSetPresence(herControlLabel);
      reportPresence({ focus: herControlFocus });
    }
    let view = null, closed = false;
    void loadPostureChunk('sanctuary').then((sancMod) => {
      if (closed || cancelled || !sancMod) return;
      view = sancMod.createSanctuaryView({ initialSlug: slug, embedded: true, previous, onDetail,
        companionPulse: {}, onAskNijika: (ctx) => askNijika(ctx) });
      node.replaceChildren(view.root);
    });
    const dispose = () => { closed = true; view?.dispose?.(); node.replaceChildren(); };
    dispose.sync = () => view?.syncQuiet();
    return dispose;
  }
  const onOpenCreation = (ev) => openCreation(ev.detail?.id, {
    force: Boolean(ev.detail?.userGesture || ev.detail?.force),
  });
  window.addEventListener('hakoniwa:open-creation', onOpenCreation);
  // ---- 看数的页面（经济、项目、机器）：开着时每 60 秒重取，不可见时暂停、回到可见时补取 ----
  let obsRefreshing = null;
  function refreshObservatory({ force = false } = {}) {
    if (!obsRefreshing) {
      obsRefreshing = (async () => {
        const next = await fetchObservatorySnapshot({ force });
        obsFetchedAt = Date.now();
        // 没读到且旧快照未超 5 分钟时暂留旧值标 refreshFailed，超期直接标 unavailable
        const heldAt = obsData && !obsData.unavailable && obsData.generatedAt ? Date.parse(obsData.generatedAt) : NaN;
        const keepHeld = next.unavailable && Number.isFinite(heldAt) && Date.now() - heldAt < OBS_KEEP_MS;
        obsData = keepHeld ? { ...obsData, refreshFailed: true } : next;
        if (obsInstance) obsInstance.update(obsData);
      })().finally(() => { obsRefreshing = null; });
    }
    return obsRefreshing;
  }
  const boardOnScreen = () => BOARD_IDS.has(activePosture) && document.visibilityState !== 'hidden';
  function refreshObservatoryIfOld() {
    if (!boardOnScreen() || Date.now() - obsFetchedAt < OBS_REFRESH_MS) return;
    if (obsInstance) obsInstance.update(obsData);   // 先把「N 分钟前更新」那行按现在重画，再去取新的
    refreshObservatory();
  }
  if (!isFixtureMode()) {   // 演示数据不会变，不用轮询
    obsTimer = setInterval(() => { if (boardOnScreen()) refreshObservatory(); }, OBS_REFRESH_MS);
    obsTimer?.unref?.();   // 在 node 里跑测试时别让这个定时器拖着进程不退出；浏览器里没有 unref
    document.addEventListener?.('visibilitychange', refreshObservatoryIfOld);
  }

  let resourceTimer = null;
  let deskRefreshTimer = null;
  const pendingResourceColls = new Set();
  let pendingResourceUnscoped = false;
  let pendingResourceSource = '';
  function scheduleResourceRefresh(source = '', detail = null) {
    const coll = String(detail?.collection || '');
    if (coll) pendingResourceColls.add(coll); else pendingResourceUnscoped = true;
    if (Number(detail?.chat_widgets_settled || 0) > 0) pendingResourceColls.add('chat');
    if (source) pendingResourceSource = source;
    clearTimeout(resourceTimer);
    resourceTimer = setTimeout(async () => {
      const collections = pendingResourceUnscoped ? null : new Set(pendingResourceColls);
      const src = pendingResourceSource;
      pendingResourceColls.clear();
      pendingResourceUnscoped = false;
      pendingResourceSource = '';
      if (herLine?.takeFeedbackRefresh()) {
        void herLine.check(); // 不等未读数回包；核对期间点「晚点」仍能撤销这次展示。
        void refreshUnread({ countOnly: true });
      }
      await refreshLiveViews({
        source: src, collections, activePosture, views: getActiveViews(),
        refreshObservatory, refreshDeskEverywhere, decide,
      });
      if (workshopOverlay?.isOpen?.() && (!collections || collections.has('workshop'))) {
        try { void t3Instance?.refresh?.(); } catch { /* ignore */ }
      }
    }, 180);
  }
  function scheduleDeskRefresh() {
    clearTimeout(deskRefreshTimer);
    deskRefreshTimer = setTimeout(() => { refreshDeskEverywhere(); }, 180);
  }
  const onResourceChanged = (ev) => scheduleResourceRefresh(ev?.detail?.source || '', ev?.detail || null);
  window.addEventListener('hakoniwa:resource-changed', onResourceChanged);

  // ---- 单一连接态感知与实时事件流（/api/space/stream） ----
  let spaceStream = null;
  let connTimer = null, connOffline = false;
  let offlineHoldAt = 0;
  const fmtHm = (ts) => {
    const d = new Date(ts);
    return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
  };
  function setConnOffline(nextOffline) {
    clearTimeout(connTimer); connTimer = null;
    if (!nextOffline) offlineHoldAt = 0;
    if (nextOffline === connOffline) return;
    connOffline = nextOffline;
    if (nextOffline) {
      herLine?.invalidate();
      offlineHoldAt = offlineHoldAt || Date.now();
      connPill.textContent = `离线 · 停留在 ${fmtHm(offlineHoldAt)}`;
      connPill.hidden = false;
      spaceRoot.dataset.conn = 'offline';
    } else {
      connPill.hidden = true;
      connPill.textContent = '';
      delete spaceRoot.dataset.conn;
      void refreshUnread();
      // 由同一个合并回读刷新对话，别在断线恢复时额外并发请求同一会话。
      scheduleResourceRefresh('chat', null);
      galleryInstance?.refresh?.();
      cinemaInstance?.refresh?.();
    }
    window.dispatchEvent(new CustomEvent('hakoniwa:conn-change', { detail: { offline: nextOffline, since: offlineHoldAt } }));
    emitShellStatus();
  }
  function scheduleConnOffline(ms = 2600) {
    if (connOffline || connTimer) return;
    if (!offlineHoldAt) offlineHoldAt = Date.now();
    connTimer = setTimeout(() => { connTimer = null; setConnOffline(true); }, ms);
    connTimer?.unref?.();
  }
  const markStreamAlive = () => {
    if (typeof navigator === 'undefined' || navigator.onLine !== false) setConnOffline(false);
  };
  let deskVersionSeen = null;
  function connectSpaceStream() {
    if (typeof EventSource === 'undefined' || (isFixtureMode() && !window.__hkForceSpaceStream)) return;
    try {
      if (spaceStream) { try { spaceStream.close(); } catch { /* ignore */ } }
      spaceStream = new EventSource('/api/space/stream');
      let deskSyncPending = true;
      spaceStream.addEventListener('open', () => { deskSyncPending = true; markStreamAlive(); });
      spaceStream.addEventListener('error', () => { scheduleConnOffline(2800); });
      spaceStream.addEventListener('space_resync', (ev) => {
        markStreamAlive();
        try { window.__hkLastSpaceResync = JSON.parse(ev.data || '{}'); } catch { window.__hkLastSpaceResync = {}; }
        scheduleResourceRefresh('space_resync', null); void refreshUnread();
        window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed', { detail: { collection: 'workshop', reason: 'space_resync' } }));
        window.dispatchEvent(new CustomEvent('hk-space-event', { detail: { event: 'tasks_changed', type: 'tasks_changed' } }));
        if (activePosture === 'desk') void briefCenter.refresh({ auto: true, force: true });
      });
      spaceStream.addEventListener('tasks_changed', () => {
        markStreamAlive();
        window.dispatchEvent(new CustomEvent('hk-space-event', { detail: { event: 'tasks_changed', type: 'tasks_changed' } }));
      });
      spaceStream.addEventListener('desk_patch', (ev) => {
        markStreamAlive();
        try {
          const raw = JSON.parse(ev.data);
          // 连上首包或版本号未递增视为同步而非改动（docs/ux-ledger.md U28）
          const v = Number(raw?.version);
          const hasV = raw?.version != null && Number.isFinite(v);
          const known = deskVersionSeen ?? (deskData && !deskData.unavailable && Number.isFinite(Number(deskData.version)) ? Number(deskData.version) : null);
          const isSync = deskSyncPending;
          deskSyncPending = false;
          const replay = hasV && known != null ? v <= known : hasV && isSync;
          if (hasV) deskVersionSeen = Math.max(known ?? v, v);
          const next = normalizeDesk(raw);
          if (!deskSync.patch(next, ev.lastEventId, isSync, raw)) return;
          window.__hkLastDeskPatch = next;
          const by = String(raw?.actor || raw?.curated_by || '');
          if (replay || by === 'system' || by === 'owner' || Date.now() - (window.__hkSelfWriteAt || 0) < 8000) return;
          herControlLabel = '同看 · 她改了台面';
          herControlFocus = '她改了台面';
          herControlUntil = Date.now() + 10000;
          rawSetPresence(herControlLabel);
          reportPresence({ focus: herControlFocus });
          offerHerSurface('desk');
        } catch { /* ignore */ }
      });
      spaceStream.addEventListener('resource_changed', (ev) => {
        markStreamAlive();
        let rawDetail = null;
        try { rawDetail = JSON.parse(ev.data); } catch { /* ignore */ }
        const { detail, stickyWhere, herPlace } = enrichResourceDetail(rawDetail, PAGE_LABEL);
        window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed', detail ? { detail } : undefined));
        window.__hkLastResourceChanged = detail;
        if (detail?.collection === 'growth' && detail.reason === 'chat_message_mark') {
          // 本人在另一端的反馈，不是她改了成长页。立刻防误点，复用上面已排好的合并刷新。
          herLine?.invalidate({ feedback: true });
          return;
        }
        if (detail?.collection === 'deliverables') scheduleDeskRefresh();
        if (detail?.collection === 'briefs') void briefCenter.refresh({ auto: activePosture === 'desk', force: true });
        if (detail?.run == null && Date.now() - (window.__hkSelfWriteAt || 0) < 8000) return;
        if (detail?.collection === 'sanctuary') scheduleDeskRefresh();
        if (stickyWhere) {
          herControlLabel = `同看 · 她改了${stickyWhere}`;
          herControlFocus = `她改了${stickyWhere}`;
          herControlUntil = Date.now() + 10000;
          rawSetPresence(herControlLabel);
          reportPresence({ focus: herControlFocus });
        }
        if (herPlace) {
          const extra = extractDeepExtra(detail, herPlace);
          const applyHerDeep = () => applyDeepToActiveView(herPlace, extra, activePosture, getActiveViews());
          const background = detail?.run == null;
          bringToHerSurface(herPlace, {
            extra,
            toastMsg: '',
            background,
            offer: detail,
            defer: () => {
              bringToHerSurface(herPlace, { extra, toastMsg: '' });
              applyHerDeep();
            },
          });
          if (activePosture === herPlace) {
            if (background ? askGateOff() : askedRecently()) applyHerDeep();
          }
        }
      });
      spaceStream.addEventListener('wallpaper_patch', (ev) => {
        // 虹夏挂/回退/清壁纸：清掉「忽略这一张」，立刻换背景；本地自选仍优先（不静默盖掉），也不再弹打扰浮窗
        try { window.__hkLastWallpaperPatch = JSON.parse(ev.data || '{}'); } catch { window.__hkLastWallpaperPatch = {}; }
        if (savedWallpaper()) {
          herControlLabel = '同看 · 她换了背景 · 本地图挡着';
          herControlFocus = '她换了背景：本地图挡着';
          herControlUntil = Date.now() + 10000;
          rawSetPresence(herControlLabel);
          reportPresence({ focus: herControlFocus });
          return;
        }
        applyHungWallpaper({ clearDismiss: true });
        herControlLabel = '同看 · 她换了背景';
        herControlFocus = '她换了背景';
        herControlUntil = Date.now() + 10000;
        rawSetPresence(herControlLabel);
        reportPresence({ focus: herControlFocus });
      });
      spaceStream.addEventListener('space_action', (ev) => {
        try {
          const payload = JSON.parse(ev.data);
          window.__hkLastSpaceAction = payload;
          if ((payload?.op || '') !== 'navigate') return;
          if (String(payload?.posture || '').toLowerCase() === 'sanctuary') return;
          const want = resolvePosture(payload.posture, payload.lens, payload.track);
          if (!want) return;
          const extra = extractDeepExtra(payload, want);
          const quietMiss = payload?.reason === 'control_miss';
          const pageName = postureLabel(want) || want;
          if (!quietMiss) {
            herControlLabel = `同看 · 她带你来了${pageName}`;
            herControlFocus = `她带你来了：${pageName}`;
            herControlUntil = Date.now() + 10000;
            rawSetPresence(herControlLabel);
          }
          const applyNavDeep = () => applyDeepToActiveView(want, extra, activePosture, getActiveViews());
          bringToHerSurface(want, {
            extra,
            toastMsg: quietMiss ? '' : `已切换至${pageName}`,
            defer: () => {
              bringToHerSurface(want, {
                extra,
                toastMsg: quietMiss ? '' : `对话期间已切换至${pageName}`,
              });
              applyNavDeep();
            },
          });
          if (activePosture === want) applyNavDeep();
          if (!quietMiss) {
            reportPresence({ focus: herControlFocus, posture: activePosture === want ? want : activePosture });
          } else if (activePosture === want) {
            reportPresence({ posture: want });
          }
        } catch { /* ignore */ }
      });
      // 她想操纵但页面没开 / 关了动手 / 排歌时没在放：后端会先 navigate 或只发 miss（ref / ref）
      spaceStream.addEventListener('space_control_miss', (ev) => {
        try {
          const payload = JSON.parse(ev.data || '{}');
          window.__hkLastSpaceControlMiss = payload;
          const where = SPACE_SURFACE_WHERE[payload?.surface]
            || payload?.label
            || (payload?.surface === 'music' ? '听歌' : '页面');
          const act = SPACE_ACT_LABEL[payload?.action] || payload?.action || '动手';
          const shownAct = payload?.surface === 'music'
            ? ({ next: '下一首', previous: '上一首', play: '开播', open: '打开听歌', append_picks: '排歌' }[payload?.action] || act)
            : act;
          if (payload?.reason === 'disabled') {
            clearParkWatch();
            herControlLabel = `同看 · 她想在${where}${shownAct} · 已关掉动手`;
            herControlFocus = `她想动手：已关掉 · ${where}`;
            if (!isConversing()) toast(`请求在${where}${shownAct}，但「允许操作当前页面」已关闭`);
          } else if (payload?.reason === 'no_playback') {
            clearParkWatch();
            herControlLabel = `同看 · 她想在${where}${shownAct} · 还没在放`;
            herControlFocus = `她想动手：还没在放 · ${where}`;
            if (!isConversing()) toast(`请求${shownAct}，已打开听歌；开始播放后会自动排上`);
          } else {
            herControlLabel = `同看 · 她想在${where}${shownAct} · 已打开页面`;
            herControlFocus = `她想动手：已打开 · ${where}`;
            if (!isConversing()) toast(`请求在${where}${shownAct}，已打开页面；连接后会自动执行`);
          }
          herControlUntil = Date.now() + 10000;
          // 短时寄存超时仍没落成：别假装成功；粘住盖过整段等待（ref / ref）
          if (payload?.reason === 'no_session') armParkWatch(where, shownAct);
          rawSetPresence(herControlLabel);
          reportPresence({ focus: herControlFocus });
          // 立刻踢心跳：短时寄存别干等 6 秒 IDLE（ref）
          if (payload?.reason !== 'disabled') {
            window.dispatchEvent(new CustomEvent('hk-space-control-miss-kick', {
              detail: { surface: payload?.surface || '' },
            }));
            gallerySession?.kick?.(10000);
            cinemaSession?.kick?.(10000);
          }
        } catch { /* ignore */ }
      });
      // 她排进队列：心跳还没到之前就先粘住一眼（ref）；并带到听歌页（ref）
      spaceStream.addEventListener('music_picks', (ev) => {
        try {
          const payload = JSON.parse(ev.data || '{}');
          window.__hkLastMusicPicks = payload;
          clearParkWatch();
          const n = Number(payload?.count) || 0;
          const where = payload?.position === 'tail' ? '队尾' : '下一首';
          herControlLabel = n > 0
            ? `同看 · 她在听歌 · 排了 ${n} 首 · ${where}`
            : '同看 · 她在听歌 · 排歌';
          herControlFocus = n > 0 ? `她在听歌：排了 ${n} 首` : '她在听歌：排歌';
          herControlUntil = Date.now() + 10000;
          rawSetPresence(herControlLabel);
          reportPresence({ focus: herControlFocus, posture: 'music' });
          // 整页对话中寄存（ref）
          bringToHerSurface('music', {
            toastMsg: n > 0 ? `已加入 ${n} 首待播，已打开听歌` : '已排入新曲目，已打开听歌',
            defer: () => bringToHerSurface('music', {
              toastMsg: n > 0 ? `对话期间加入 ${n} 首待播，已打开听歌` : '对话期间排入新曲目，已打开听歌',
            }),
          });
        } catch { /* ignore */ }
      });
      spaceStream.addEventListener('open', () => scheduleResourceRefresh());
      spaceStream.addEventListener('cartridge_patch', (ev) => {
        try {
          const payload = JSON.parse(ev.data);
          window.__hkLastCartridgePatch = payload;
          const cid = payload?.cartridge_id || payload?.cartridge;
          if (!cid || !STAGE_CARTRIDGES[cid]) return;
          const name = STAGE_CARTRIDGES[cid].name || cid;
          if (cartridgePinned) {
            herControlLabel = `同看 · 她换了布景 · 已固定 · ${name}`;
            herControlFocus = `她换了布景：已固定 · ${name}`;
          } else {
            selectCartridge(cid, { byUser: false });
            herControlLabel = `同看 · 她换了布景 · ${name}`;
            herControlFocus = `她换了布景：${name}`;
          }
          herControlUntil = Date.now() + 10000;
          rawSetPresence(herControlLabel);
          reportPresence({ focus: herControlFocus });
        } catch { /* ignore */ }
      });
    } catch { /* ignore */ }
  }
  if (!isMacSheet) connectSpaceStream();
  if (!isMacSheet && (!isFixtureMode() || window.__hkForceSpaceStream)) {
    window.addEventListener('offline', () => scheduleConnOffline(2500), { signal: shellSignal });
    window.addEventListener('online', () => {
      if (spaceStream?.readyState === 2) connectSpaceStream();
      setConnOffline(false);
    }, { signal: shellSignal });
    if (typeof navigator !== 'undefined' && navigator.onLine === false) scheduleConnOffline(2500);
  }
  window.addEventListener('hakoniwa:wallpaper-changed', () => {
    if (!savedWallpaper()) applyHungWallpaper({ clearDismiss: true });
  }, { signal: shellSignal });

  function speakBarOpen() {
    // 整页对话自己有输入栏，底部说话栏不出现；别把藏起来的那一栏当成还开着。
    if (activePosture === 'talk') return false;
    return spaceRoot.classList.contains('is-chat-summoned');
  }
  function takeBackKey(e) {
    e.preventDefault();
    e.stopPropagation();
    playShortcutSfx('back');
  }
  function handleBackKey(e, fullscreenEscape = false) {
    if (isImeEvent(e)) return false;
    if (!fullscreenEscape && !eventMatchesChord(e, getBinding('global.back'))) return false;
    const topDialog = [...document.querySelectorAll('dialog[open]')].at(-1);
    const fromFrame = fullscreenEscape && e.target?.ownerDocument !== document;
    if (!topDialog && document.querySelector('.spm-lb:not(.is-leaving)')) {
      if (e.key === 'Escape' && !fromFrame) return fullscreenEscape; // 本页 Esc 交给灯箱自己的监听
      closeSharedArtViewer();
      closeSongArtLightbox();
      takeBackKey(e);
      return true;
    }
    if (!topDialog && closeTopWorkshopArtifacts()) { takeBackKey(e); return true; }
    if (workshopOverlay?.isActive?.() && !topDialog && !speakBarOpen() && !songMenuOpen()) {
      if (!t3Instance?.closeChanges?.()) workshopOverlay.close();
      takeBackKey(e);
      return true;
    }
    if (activePosture === 'workshop' && !topDialog && !speakBarOpen() && !songMenuOpen()
        && t3Instance?.closeChanges?.()) {
      takeBackKey(e);
      return true;
    }
    const parent = parentPosture(activePosture);
    const layered = activePosture === 'atelier' ? atelierInstance : null;
    const step = chooseBackStep({
      capturing: Boolean(document.querySelector('.sp-hk-chord.is-capturing')),
      dialog: Boolean(topDialog),
      popover: false,
      menu: songMenuOpen(),
      drawer: speakBarOpen() && !isSideDockedChat() && omni.isDrawerOpen(),
      speak: speakBarOpen(),
      typing: fromFrame ? isTypingTarget(document.activeElement) : keysShouldYieldToTyping(e),
      galleryLayer: activePosture === 'gallery' && Boolean(galleryInstance?.hasBackLayer?.()),
      musicLayer: Boolean(musicInstance?.hasBackLayer?.()),
      pageLayer: Boolean(layered?.hasBackLayer?.()),
      current: activePosture,
      stack: postureStack,
      parent,
    });
    if (step === 'capture') return true;
    if (step === 'dialog') {
      if (e.key !== 'Escape' || fromFrame) { // 本页 Esc 交给对话框处理改键取消和原生关闭
        const cm = getCellarMod();
        if (cm) cm.closeTopLayerDialog(topDialog);
        else try { topDialog.close(); } catch { /* ignore */ }
        takeBackKey(e);
      }
      return true;
    }
    if (step === 'menu') { if (!dismissTopLayer(e)) closeSongMenu(); takeBackKey(e); return true; }
    // 壳用 capture 监听 Esc，会先于气泡自己的 keydown。回答中 Esc 应停下这一轮（与整页 ask 一致），
    // 不能先收抽屉/说话栏，否则 stopCurrent 永远接不到键。
    if ((step === 'drawer' || step === 'speak') && omni.isSending?.()) {
      void omni.stopSending?.();
      takeBackKey(e);
      return true;
    }
    if (step === 'drawer') { omni.closeDrawer(); takeBackKey(e); return true; }
    if (step === 'speak') {
      summonChat(false);
      if (activePosture === 'workshop') t3Instance?.returnToThread?.();
      takeBackKey(e);
      return true;
    }
    if (step === 'typing') {
      // 页面上的单行框（听歌搜歌、放映厅搜片、画桌搜作品…）已经空了还按 Esc：离开这个框，
      // 不然光标一直停在里面，空格、Q、M 这些单键全打进框里（docs/ux-ledger.md U46）。
      // 有字时交给框自己（先清空）；多行框和浮层里的框（对话框、说话栏、看图的搜图浮窗、菜单）不管，它们自己收 Esc。
      const a = document.activeElement;
      if (a && a.tagName === 'INPUT' && !a.value
          && !a.closest('dialog, [role="dialog"], [aria-modal="true"], [role="menu"], [popover], .sp-omni-bar, .gx-spot')
          && !/^(checkbox|radio|range|button|submit|file|color)$/i.test(a.type || '')) {
        a.blur();
        takeBackKey(e);
        return true;
      }
      // 整页对话的输入框空着按 Esc 离开焦点，单键切页恢复可用；她正在答时不吃这一键，留给页面停下这一轮。
      if (a && a.tagName === 'TEXTAREA' && activePosture === 'talk' && a.classList.contains('ask-input') && !a.value.trim()) {
        a.blur();
        if (!askInstance?.isBusy?.()) takeBackKey(e);
        return true;
      }
      return false;
    }
    if (step === 'gallery' || step === 'music' || step === 'page') {
      const view = step === 'gallery' ? galleryInstance : step === 'music' ? musicInstance : layered;
      if (view?.dismissBackLayer?.()) { takeBackKey(e); return true; }
      return false;
    }
    if (step === 'none' || fullscreenEscape) return false;
    const retreated = retreatPosture(postureStack, activePosture);
    const historyOrigin = parent && history.state?.hkPosture === activePosture ? history.state.hkPrev : '';
    const next = historyOrigin || retreated.next || parent;
    if (history.state?.hkPrev === next && history.state?.hkPosture === activePosture) {
      history.back();   // 上一页正是浏览器历史里的上一格：等同按后退，地址变了以后由 onHashChange 切页、退栈
    } else {
      postureTrail.retreat(activePosture);
      postureStack = retreated.stack;
      switchPosture(next, {}, { record: false });
    }
    takeBackKey(e);
    return true;
  }
  const macMenuEscapes = new WeakSet();
  function onFullscreenEscape(e, fromFrameEditor = false) {
    if (!isFullscreenEscape(e) || isImeEvent(e) || (e.defaultPrevented && !fromFrameEditor) || e.cancelBubble || macMenuEscapes.delete(e)) return;
    if (launchpad.key(e) || handleBackKey(e, true)) return;
    if (e.target?.matches?.('input[type="search"]') && e.target.value) return;
    e.preventDefault();
    void toggleFullscreen();
  }
  const postureSfxIndex = (id) => Math.max(0, postureNavIndex(id));
  const getChatChord = () => getBinding('global.chat');
  const onKeyDown = (e) => {
    if (isFullscreenEscape(e)) {
      if (document.querySelector('#hk-island-menu.hk-show')) macMenuEscapes.add(e); // Mac 外壳收菜单时不取消事件
      return; // 页内先处理，未用掉的 Esc 再交给冒泡监听
    }
    if (launchpad.isOpen()) { if (launchpad.key(e)) e.stopImmediatePropagation(); return; }
    const modified = e.metaKey || e.ctrlKey || e.altKey;
    const horizontal = !modified && (e.key === 'ArrowLeft' || e.key === 'ArrowRight');
    const vertical = !modified && (e.key === 'ArrowUp' || e.key === 'ArrowDown');
    const inFootprintCanvas = Boolean(
      e.target?.closest?.('.sp-fp-map-canvas, .sp-fp-canvas, .wk-gutter, [role="separator"]')
      || document.activeElement?.closest?.('.sp-fp-map-canvas, .sp-fp-canvas, .wk-gutter, [role="separator"]'),
    );
    // 2026-12-03 用户反馈：左右/上下切页面时不被看图网格截走；足迹地图画布聚焦时留给平移地图。
    if ((horizontal || vertical) && inFootprintCanvas) return;
    // Modal keyboard handling precedes shortcuts on the underlying page.
    if (document.querySelector('dialog[open], .spm-lb:not(.is-leaving)')) { handleBackKey(e); return; }
    if (workshopOverlay?.handleKeyDown?.(e, {
      handleBackKey, keysShouldYieldToTyping, getChatChord, eventMatchesChord,
      onQuoteOrChat: (ev) => {
        if (t3Instance?.quoteSelection?.(ev.target?.ownerDocument === document ? null : ev.target?.ownerDocument)) return;
        if (activePosture === 'talk' && askInstance) { workshopOverlay.close({ restoreFocus: false }); askInstance.focus(); } else summonChat();
      },
    })) return;
    if (activePosture === 'cinema' && e.key !== 'Escape' && cinemaInstance?.key?.(e)) return;
    if (activePosture === 'books' && e.key !== 'Escape' && booksInstance?.key?.(e)) { e.preventDefault(); return; }
    if (activePosture === 'atelier' && !isTypingTarget(e.target) && atelierInstance?.key?.(e)) { e.preventDefault(); return; }
    if (handleBackKey(e)) return;
    const typing = keysShouldYieldToTyping(e);
    if (typing && (isImeEvent(e) || !(e.metaKey || e.ctrlKey))) return;
    const matchGlobal = (chord) => Boolean(chord) && (!typing || chord.startsWith('mod+')) && eventMatchesChord(e, chord);
    if (matchGlobal(getBinding('global.chat'))) {
      e.preventDefault();
      e.stopImmediatePropagation();
      const closing = activePosture !== 'talk' && spaceRoot.classList.contains('is-chat-summoned');
      if (!closing && activePosture === 'workshop' && t3Instance?.quoteSelection?.(e.target?.ownerDocument === document ? null : e.target?.ownerDocument)) return;
      playShortcutSfx(closing ? 'back' : 'open');
      summonChat();
      return;
    }
    if (matchGlobal(getBinding('global.launchpad'))) {
      if (inFootprintCanvas && !modified) return;
      e.preventDefault();
      e.stopImmediatePropagation();
      playShortcutSfx('open');
      launchpad.open();
      return;
    }
    // ⌘/：任何页面都开底册（和右上角放大镜同一件事）；裸 `/` 仍是本页速查（听歌搜歌、看图搜图、其它页底册）
    if (matchGlobal(getBinding('global.cellar') || 'mod+/')) {
      e.preventDefault();
      e.stopImmediatePropagation();
      playShortcutSfx('open');
      openCellarFromChrome();
      return;
    }
    if (matchGlobal(getBinding('global.search'))) {
      e.preventDefault();
      e.stopImmediatePropagation();
      playShortcutSfx('open');
      // 页内搜歌/搜图：气泡开着先收起，别叠在输入上（ref）
      if (activePosture === 'music') {
        dismissSpeakBarForSurface();
        window.dispatchEvent(new CustomEvent('hk-music-search'));
      } else if (activePosture === 'gallery') {
        dismissSpeakBarForSurface();
        window.dispatchEvent(new CustomEvent('hk-gallery-search'));
      } else if (activePosture === 'cinema' && cinemaInstance?.focusSearch) {
        dismissSpeakBarForSurface();
        if (!cinemaInstance.focusSearch()) openCellarFromChrome();
      } else if (activePosture === 'mail' && mailInstance?.focusSearch) {
        dismissSpeakBarForSurface();
        if (!mailInstance.focusSearch()) openCellarFromChrome();
      } else openCellarFromChrome();
      return;
    }
    if (matchGlobal(getBinding('global.settings') || 'mod+,')) {
      e.preventDefault();
      e.stopImmediatePropagation();
      playShortcutSfx('open');
      openSettingsFromChrome({ onWallpaper: () => switchPosture('gallery', { wallpaperPicker: true }), onShortcutsChange: () => syncShortcutChrome() });
      return;
    }
    if (matchGlobal(getBinding('global.fullscreen'))) { e.preventDefault(); e.stopImmediatePropagation(); playShortcutSfx('tap'); toggleFullscreen(); return; }
    if (matchGlobal(getBinding('global.appearance'))) { e.preventDefault(); e.stopImmediatePropagation(); playShortcutSfx('tap'); appearanceChrome.trigger(); return; }
    // 邮箱页键盘流（j/k/e/#/u/h/r/c/↑/↓）：在打字与弹层外优先处理，不抢左右切页与数字键（M3）
    if (!typing && !modified && activePosture === 'mail' && mailInstance?.key?.(e)) {
      e.preventDefault();
      e.stopImmediatePropagation();
      return;
    }
    if (isMacSheet) return;
    const byKey = POSTURES.find(([id]) => matchGlobal(postureChord(id)));
    if (byKey) {
      e.preventDefault();
      e.stopImmediatePropagation();
      if (byKey[0] !== activePosture) playShortcutSfx('tab', { index: postureSfxIndex(byKey[0]) });
      switchPosture(byKey[0]);
      return;
    }
    if (matchGlobal(getBinding('global.review_quick'))) {
      // 看图页 R 是相关图（ref）；放映厅播放器打开时屏蔽裸键跳复盘，避免看片误触僵死
      if (activePosture === 'gallery' || (activePosture === 'cinema' && cinemaInstance?.isPlaying?.())) return;
      e.preventDefault();
      e.stopImmediatePropagation();
      if (activePosture !== 'review') playShortcutSfx('tab', { index: postureSfxIndex('review') });
      switchPosture('review');
      return;
    }
    if (typing) return;

    // 2026-11-16 左右键切页；2026-12-18 升级为竖向左脊柱后同步支持上下键（↑/↓）顺着左脊柱切页。
    // 页面层按导航顺序切换；鉴赏灯箱、日历网格、下拉菜单与滑块聚焦时自动让路。
    if (horizontal || vertical) {
      const activeEl = document.activeElement;
      if (activeEl?.matches?.('input[type="range"], select, .sp-fleet-tabs [role="tab"]')) return;
      if (activeEl?.closest?.('[role="grid"], [role="menu"]:not([hidden]), [role="listbox"]:not([hidden]), .spm-art-popover') && !activeEl.closest('.sp-posture-tabs')) return;
      const galleryOpen = Boolean(
        document.querySelector('.sp-gal-viewer:not([hidden])')
        || document.querySelector('dialog[open] .sp-wall-wrap')
        || document.querySelector('dialog.sp-shot-lightbox[open]'),
      );
      if (galleryOpen) return;
      // 只有看 MV 时或用户手动把快进退改绑到左右键时才让给听歌页；默认方向键畅通切面板
      const mvOpen = activePosture === 'music' && Boolean(document.querySelector('.spm-mv.is-on'));
      const seekHere = horizontal && activePosture === 'music' && (
        mvOpen
        || eventMatchesChord(e, getBinding('music.seek_back'))
        || eventMatchesChord(e, getBinding('music.seek_fwd'))
      );
      if (!seekHere) {
        e.preventDefault();
        e.stopImmediatePropagation();
        stepPosture((e.key === 'ArrowLeft' || e.key === 'ArrowUp') ? -1 : 1);
        return;
      }
    }
  };

  const onChatSong = (e) => {
    if (!e.detail?.target) return;
    e.detail.handled = true;
    const t = e.detail.target;
    // 迷你播放器和曲库使用相同的曲目身份；旧事件没有 song 时仍保留原文字。
    if (e.detail.song?.id) {
      askNijika({ ...songTalkContext(e.detail.song), prompt: t.context || '' });
      return;
    }
    askNijika({
      area: t.area || '音乐',
      title: t.title || '正在听的歌',
      prompt: t.context || '',
      focusInput: true,
    });
  };

  let cleanedUp = false;
  const cleanup = () => {
    if (cleanedUp) return;
    cleanedUp = true;
    shellAc.abort();
    document.body.classList.remove('is-space-mode');
    window.removeEventListener('keydown', onKeyDown, true);
    if (tabGliderRo) tabGliderRo.disconnect(); else window.removeEventListener('resize', placeTabGlider);
    appearanceChrome.destroy();
    window.removeEventListener('hakoniwa:chat-song', onChatSong);
    window.removeEventListener('hk-shortcuts-change', syncShortcutChrome);
    window.removeEventListener('hk-user-asked', onUserAsked);
    window.removeEventListener('hashchange', onHashChange);
    document.removeEventListener('fullscreenchange', onFullscreenChange);
    document.removeEventListener('webkitfullscreenchange', onFullscreenChange);
    if (isBrowserFullscreen()) {
      const exit = document.exitFullscreen || document.webkitExitFullscreen;
      try { exit?.call(document); } catch { /* ignore */ }
    }
    spaceRoot.classList.remove('is-fullscreen');
    document.documentElement.classList.remove('hk-space-fullscreen');
    if (spaceStream) { spaceStream.close(); spaceStream = null; }
    clearTimeout(connTimer); connTimer = null;
    clearTimeout(briefInitTimer);
    briefCenter.dispose();
    document.removeEventListener?.('visibilitychange', onBriefVisibility);
    decide.stop();
    closeMoreMenu();
    songArt.dispose();
    backdrop.dispose();
    galleryInstance?.destroy?.();
    cinemaInstance?.dispose?.();
    booksInstance?.destroy?.();
    growthInstance?.dispose?.();
    frictionWatch.dispose();
    clearTimeout(t3WatchTimer);
    t3Watch?.dispose?.();
    workshopOverlay?.dispose?.();
    t3Instance?.dispose?.();
    musicInstance?.dispose?.();
    deskInstance?.dispose?.(); askInstance?.dispose?.(); omni.dispose?.();
    reviewInstance?.dispose?.(); calInstance?.dispose?.(); mailInstance?.dispose?.();
    clearTimeout(resourceTimer);
    clearTimeout(deskRefreshTimer);
    obsInstance?.hideFleet();
    clearInterval(obsTimer);
    document.removeEventListener?.('visibilitychange', refreshObservatoryIfOld);
    window.removeEventListener('hakoniwa:resource-changed', onResourceChanged);
    window.removeEventListener('hakoniwa:open-creation', onOpenCreation);
    window.removeEventListener('hakoniwa:open-page', onOpenPage);
    window.removeEventListener('nijika-open-music', onOpenMusic);
    clearInterval(unreadTimer);
    document.removeEventListener?.('visibilitychange', refreshUnread);
    recentChange.dispose();
    if (window.__hkSpaceShell?.getShellChrome === getShellChrome) delete window.__hkSpaceShell;
  };

  // 推送点进来的地址 #/space/talk?thread=12：打开那一段，再把 thread 从地址里拿掉（切走再回来不要又跳回那一段）
  function openTalkThread(id, card) {
    if (card?.messageId) return handoff.continueCard(id, card);
    location.hash = `#/space/talk?thread=${id}`;
  }

  function openThreadFromHash() {
    const raw = parseSpaceParams().get('thread');
    const id = Number(raw);
    if (!raw || !Number.isInteger(id) || id <= 0 || !askInstance) return;
    askInstance.openThread(id);
    if (history.replaceState) history.replaceState(null, '', (location.hash || '').replace(/([?&])thread=\d+&?/, '$1').replace(/[?&]$/, ''));
    setTimeout(() => void refreshUnread(), 1500);
  }

  const onHashChange = () => {
    const h = location.hash || '';
    const settingsIntent = parseSettingsHash(h);
    if (settingsIntent) {
      closeMoreMenu();
      applySettingsIntent(settingsIntent);
      return;
    }
    if (!h.startsWith('#/space')) {
      cleanup();
      return;
    }
    closeMoreMenu();
    const nextParams = parseSpaceParams();
    const unlisted = unlistedInHash(h);
    const fromHash = unlisted || postureInHash(h);
    // 哈希没点名姿态就留在当前页，不要掉回台面。点了名字再走；旧的「全景视界」按镜头和账本换成现在的入口。
    if (!fromHash) return;
    const hashTarget = unlisted || resolvePosture(postureAfterHash(activePosture, h), nextParams.get('lens'), nextParams.get('track'));
    const wantPosture = hashTarget;
    const nextTab = inferReviewTab(fromHash, nextParams.get('lens'), nextParams.get('tab'));
    if (wantPosture && isPosture(wantPosture)) {
      if (wantPosture !== activePosture) {
        // 浏览器后退（或 Esc 走了后退）回到的正是退栈里的上一页：当成退一页，不再记进退栈
        const newChild = parentPosture(wantPosture) && history.state?.hkPosture !== wantPosture;
        const goingBack = !newChild && (postureStack.at(-1) === wantPosture || wantPosture === 'desk');
        if (goingBack) {
          postureTrail.retreat(activePosture);
          postureStack = retreatPosture(postureStack, activePosture).stack;
        }
        switchPosture(wantPosture, {
          lens: nextParams.get('lens') || undefined,
          track: nextParams.get('track') || undefined,
          slug: nextParams.get('slug') || undefined,
          date: nextParams.get('date') || undefined,
          tab: nextTab || undefined,
          sessionId: nextParams.get('session') || undefined,
          mode: wantPosture === 'workshop' ? nextParams.get('mode') : undefined,
          threadId: wantPosture === 'workshop' ? (nextParams.get('thread') || undefined) : undefined,
          envId: wantPosture === 'workshop' ? (nextParams.get('env') || undefined) : undefined,
          ...(wantPosture === 'mail' ? mailDeepFromParams(nextParams) : {}),
          ...(wantPosture === 'books' ? { bookId: Number(nextParams.get('id')) || 0 } : {}),
        }, { fromHistory: true, record: !goingBack });   // 地址已经变了（后退、前进、手改地址）：照着切，不再写浏览器历史
      } else if (wantPosture === 'talk') {
        openThreadFromHash();
      } else if (wantPosture === 'mail') {
        const mDeep = mailDeepFromParams(nextParams);
        if (mDeep.messageId || mDeep.threadKey || mDeep.draftId != null) mailInstance?.reveal?.(mDeep);
      } else if (wantPosture === 'workshop') {
        t3Instance?.reveal?.({
          threadId: nextParams.get('thread') || '',
          envId: nextParams.get('env') || '',
          mode: nextParams.get('mode') || '',
        });
      } else if (wantPosture === 'review') {
        reviewInstance?.openTarget?.({
          date: nextParams.get('date') || '',
          tab: nextTab || '',
          sessionId: nextParams.get('session') || null,
        });
      } else if (wantPosture === 'cinema') {
        cinemaInstance?.reveal?.();
      } else if (wantPosture === 'books') {
        booksInstance?.reveal?.({ bookId: Number(nextParams.get('id')) || 0 });
      } else if (wantPosture === 'atelier') {
        atelierInstance?.reveal();
      } else if (RETIRED_CONSUMER_POSTURES.has(fromHash) || fromHash === 'sanctuary') {
        syncPostureHash(wantPosture);
      }
      if (fromHash === 'sanctuary') {
        const legSlug = String(nextParams.get('slug') || '').trim();
        if (legSlug) openCreation(legSlug, { force: true });
      }
    }
  };

  window.addEventListener('keydown', onKeyDown, true);
  window.addEventListener('keydown', onFullscreenEscape, { signal: shellSignal });
  window.addEventListener('hakoniwa:chat-song', onChatSong);
  window.addEventListener('hk-shortcuts-change', syncShortcutChrome);
  window.addEventListener('hashchange', onHashChange);
  document.addEventListener('fullscreenchange', onFullscreenChange);
  document.addEventListener('webkitfullscreenchange', onFullscreenChange);
  if (host) host._dispose = cleanup;

  let t3Watch = null;
  const t3WatchTimer = isMacSheet ? null : setTimeout(() => {
    if (cancelled) return;
    void loadPostureChunk('workshop').then((m) => {
      if (cancelled || !m) return;
      t3Watch = m.startT3AttentionWatch({
        getPosture: () => (workshopOverlay?.isOpen?.() ? 'workshop' : activePosture),
        onWaitingCount: (n) => { if (n !== workshopWaiting) { workshopWaiting = n; renderPostureTabs(); } },
        onAttention: (t) => queueRecentOffer({
          text: t.status === 'waiting' ? `工坊「${t.project} · ${t.title}」在等你答复` : `工坊「${t.project} · ${t.title}」跑出错了`,
          actionLabel: '进工坊处理',
          onAction: () => m.openInT3Workspace({ threadId: t.thread_id, envId: t.environment_id || '' }),
        }),
      });
    }).catch(() => {});
  }, 1200);
  t3WatchTimer?.unref?.();
  syncFullscreenChrome();
  renderPostureTabs();
  if (!isMacSheet) {
    void refreshUnread();
    if (!isFixtureMode()) {
      unreadTimer = setInterval(() => void refreshUnread(), 60_000);
      unreadTimer?.unref?.();
      document.addEventListener?.('visibilitychange', refreshUnread);
    }
  }
  if (activePosture !== 'desk') {
    await Promise.all([ensurePostureCss(activePosture), loadPostureChunk(activePosture)]).catch(() => {});
  }
  switchPosture(activePosture, {
    ...(activePosture === 'workshop' ? { threadId: params.get('thread'), envId: params.get('env'), mode: params.get('mode') } : {}),
    slug: initialSlug,
    date: initialReviewDate || undefined,
    tab: initialReviewTab || undefined,
    sessionId: initialSessionId || undefined,
    ...(activePosture === 'mail' ? initialMailDeep : {}),
    ...(activePosture === 'books' ? { bookId: Number(params.get('id')) || 0 } : {}),
  }, { instant: true });
  if (rawInitialPosture === 'sanctuary' && initialSlug) openCreation(initialSlug, { force: true });
  if (initialSettingsIntent) applySettingsIntent(initialSettingsIntent);
  if (!isFixtureMode() && !isMacSheet) document.addEventListener?.('visibilitychange', onBriefVisibility);
  briefInitTimer = isMacSheet ? null : setTimeout(() => {
    if (activePosture === 'desk') void briefCenter.refresh({ auto: true, force: true });
  }, 450);
  briefInitTimer?.unref?.();

  return cleanup;
}
