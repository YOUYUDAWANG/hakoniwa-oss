// 四态光学空间总控壳层（space-shell.js）
// 1. 严守三段式视口骨架（grid-template-rows: auto minmax(0, 1fr) auto），彻底根绝顶栏/底栏与内容遮挡。
// 2. 遵循 modern-web-guidance (same-document-transitions)：姿态与卡带切换走 View Transitions API，并尊重系统「减弱动态」。
// 3. 实时监听 /api/space/stream（desk_patch / cartridge_patch / wallpaper_patch / space_action / space_control_miss / resource_changed）与共处意识上报 /api/space/presence。

import { api, el, post, toast } from '../lib.js';
import { spIcon } from './space-icons.js';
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
import { createDecideCenter, embedDecision } from './decide-sheet.js';
import { createStageBackdrop, STAGE_CARTRIDGES, CARTRIDGE_ORDER } from './stage-fx.js';
import { openCellarSearch, openFinanceCreateDialog, mountModalDialog, closeTopLayerDialog } from './cellar-dialog.js';
import { createSearchCatalog } from './search-jump.js';
import { openWorkshopDrawer } from './workshop-drawer.js';
import { createGalleryView, savedWallpaper, fetchServerWallpaper, dismissedRevision, clearDismissed, chooseWallpaper, WALLPAPER_KEY } from './wallpaper-picker.js';
import { createDeskView, deskTodayItems } from './desk-view.js';
import { createObservatoryView } from './observatory-view.js';
import { createMusicStageView } from './music-stage-view.js';
import { createMusicCapsule } from './music-capsule.js';
import { createTopLyric } from './music-topline.js';
import { createSanctuaryView } from './sanctuary-view.js';
import { createOmniConverse } from './omni-converse.js';
import { createBubbleHandoff } from './bubble-handoff.js';
import { createRecentChange, PAGE_LABEL } from './recent-change.js';
import { createPostureTrail, createSpaceTalkController, postureAfterHash, postureInHash } from './space-stay.js';
import { createConversationDraft } from './conversation-draft.js';
import { createAskView } from './ask-view.js';
import { createHerLine } from './her-line.js';
import { createScreenView } from './screen-view.js';
import { createAtelierView, startFromImage } from './atelier-view.js';
import { createCalendarView } from './calendar-view.js';
import { createMailView } from './mail-view.js';
import { createReviewView } from './review-view.js';
import { createCinemaView } from './cinema-view.js';
import { createLaunchpad } from './launchpad.js';
import { createGrowthView } from './growth-view.js';
import { openSpaceSettings } from './space-settings.js';
import { postureChord, getBinding, eventMatchesChord, formatChord } from './space-shortcuts.js';
import { chooseBackStep, isTypingTarget, keysShouldYieldToTyping, notePostureChange, retreatPosture } from './space-back.js';
import { closeSongMenu, songMenuOpen, songMenuHoldingDraft } from './music-parts.js';
import { songTalkContext } from './space-stay.js';
import { musicPlayer, musicAuto } from '../views/os-music.js';
import { connectSpaceSession } from './space-session.js';
import { createSongArt, syncSongArtCleared } from './music-song-art.js';
import { buildMusicPopover } from '../views/os-music-widget.js';

// 2026-11-13 需求说明：「现在的顶部导航条得拆分一下 全景视界里面功能太多了」，在三种拆法里选了拆成五个。
// 原来「全景视界」里的五块各占一个顶部入口，「全景视界」这一层和它里面那排切换不再有。
// 每一项：入口、数字键、名字、图标、分组。同一组的图标挨着，组与组之间留一道缝，九个图标才不糊成一排。
// 2026-11-13 需求说明：「顶部菜单我感觉音乐可以放到2」。听歌紧跟台面，数字键和这个顺序一致：1 台面、2 听歌。
// 2026-11-15 需求说明：「统一成经济模块」：煤炉经营台与个人生活账收成顶栏「经济」一入口，页内再分个人 / 公司 / 煤炉。
// 2026-11-17 顶栏改名，只去修饰语：当下台面→台面、画室听歌→听歌、整页对话→对话、机器与算力→机器、助手自留地→自留地，
// 右上的「底册」→「搜索」，其余不变（谁定的见那次提交的说明）。
// 一页只有这一个名字：快捷键设置（space-shortcuts.js）、助手听到的「他在看哪页」（presence.py）、「去看看」（agent_ui.py）都照这张表。
const POSTURES = [
  ['desk', '1', '台面', 'home', 'now'],
  ['music', '2', '听歌', 'music', 'now'],
  ['talk', '3', '对话', 'chats', 'now'],
  ['economy', '4', '经济', 'wallet', 'boards'],
  // 2026-11-15 需求说明：「这个身心节律应该是被放到复盘里面比较合适」。复盘直接进顶栏（含一日总览、身心节律、录音复盘）。
  ['review', '5', '复盘', 'review', 'boards'],
  ['projects', '6', '项目', 'flag', 'boards'],
  ['fleet', '7', '机器', 'server', 'boards'],
  ['sanctuary', '8', '自留地', 'sprout', 'with'],
  ['calendar', '9', '日历', 'calendar', 'with'],
  // 2026-11-14 需求说明：「邮箱界面还是得有 专门的邮箱界面留给我处理邮件」。邮箱不占数字快捷键。
  ['mail', '', '邮箱', 'mail', 'with'],
  // 2026-11-16 需求说明：「看图还是得做成单独的一个界面而不是弹出窗口」。不占数字快捷键。
  ['gallery', '', '看图', 'image', 'with'],
  // 2026-11-16 画桌（用 GPT 生图的工作台）：用户在线上用过后说「用过了，挂进顶栏」。紧挨看图，不占数字快捷键（ 定的位置）。
  ['atelier', '', '画桌', 'pencil', 'with'],
  // 2026-11-16 用户看过线上的放映厅后：「挂进顶栏吧」。紧挨看图，不占数字快捷键。
  ['cinema', '', '放映厅', 'film', 'with'],
  // 2026-11-22 成长页：用户「这个成长页也可以给它做进去」。从启动台进，不占数字快捷键。
  ['growth', '', '成长', 'activity', 'with'],
];
const BOARD_IDS = new Set(['economy', 'projects', 'fleet']);
// 2026-11-22 需求说明：「做一个像是启动台那样的东西 把像是看图片 这个成长页 还有看视频之类的功能都收进去 这样比较清爽一些
// 把首页的这些功能也都给它分一分级」。顶栏只留下面这三页，其余的进启动台（launchpad.js）；留哪三页、怎么分组是 agent 定的。数字快捷键照旧。
const PRIMARY_POSTURE_IDS = new Set(['desk', 'music', 'talk']);
const LAUNCH_GROUPS = [
  { label: '打理', ids: ['economy', 'projects', 'calendar', 'mail', 'fleet'] },
  { label: '看与做', ids: ['gallery', 'atelier', 'cinema', 'sanctuary'] },
  { label: '回看', ids: ['review', 'growth'] },
];
// 不挂导航的页面：只认地址 #/space/<名字>，不进顶栏、不占数字键。新界面先放这里，看过没问题再挪进 POSTURES。
// space-stay.js 的 postureInHash 只认挂了导航的页面，所以这里自己认地址。
// 2026-11-15 晚用户点了「接进导航」：新对话页（ask-view.js，只和助手说话）成了顶栏的「整页对话」（talk）。
// - 旧的整页对话（talk-view.js）当晚挪到 #/space/talk-old 留着；2026-11-16 用户点选「删掉」（年轮 ，计划阶段 7.1），页面和代码已删，
//   旧地址 #/space/talk-old 留作别名，进来等同 talk。
// - #/space/ask 是新页面上线前用的地址，留作别名：进来等同 talk。
// 2026-11-16 需求说明：「屏幕界面也给他隐藏起来」——助手的屏幕退出顶栏；对话右侧仍可 openScreen 进 #/space/screen。
// 2026-11-16 画桌先挂在不进导航的 #/space/atelier，用户用过后挂进了顶栏（见 POSTURES）。
const UNLISTED_POSTURES = new Set(['screen']);
const POSTURE_ALIASES = { ask: 'talk', 'talk-old': 'talk' };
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

/** 旧链接、旧记录和别处传来的「全景视界 / 身心节律 / 煤炉 / 账本」统一换算到现在的入口。 */
export function resolvePosture(posture, lens, track) {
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
  if (track === 'own' || track === '自营' || track === '自营生意') return 'own';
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

function ensureSpaceStylesheets() {
  const v = new URL(import.meta.url).search || '';
  // 第三项 true 表示首屏必需；其余子模块按原序插入以保持层叠优先级，但弱网加载慢/失败不阻塞整站白屏
  const styles = [
    ['data-hk-space-css', '/static/space/space.css', true],
    ['data-hk-space-music-css', '/static/space/space-music.css', false],
    ['data-hk-space-talk-css', '/static/space/space-talk.css', true],
    // 保持覆盖顺序：透明玻璃层放在基础与音乐样式之后。
    ['data-hk-space-clear-css', '/static/space/space-clear.css', true],
    ['data-hk-space-calendar-css', '/static/space/space-calendar.css', false],
    ['data-hk-space-mail-css', '/static/space/space-mail.css', false],
    ['data-hk-space-review-css', '/static/space/space-review.css', false],
    ['data-hk-space-settings-css', '/static/space/space-settings.css', false],
    ['data-hk-space-decide-css', '/static/space/space-decide.css', false],
    ['data-hk-space-motion-css', '/static/space/space-motion.css', true],
    ['data-hk-space-gallery-css', '/static/space/space-gallery.css', false],
    ['data-hk-space-cinema-css', '/static/space/space-cinema.css', false],
    ['data-hk-space-launchpad-css', '/static/space/space-launchpad.css', false],
    ['data-hk-space-growth-css', '/static/space/space-growth.css', false],
    ['data-hk-atelier-css', '/static/space/space-atelier.css', false],
    ['data-os-music-css', '/static/os-music.css', false],
  ];
  const criticalPromises = [];
  for (const [marker, path, required] of styles) {
    let link = document.querySelector(`link[${marker}]`);
    if (link?.sheet) continue;
    const fresh = !link;
    if (fresh) link = el('link', { rel: 'stylesheet', href: `${path}${v}`, [marker]: '1' });
    const p = new Promise((resolve, reject) => {
      const finish = (error) => {
        clearTimeout(timer);
        link.removeEventListener('load', loaded);
        link.removeEventListener('error', failed);
        if (error && required) { link.remove(); reject(new Error('空间样式未能加载，请刷新重试。')); }
        else resolve();
      };
      const loaded = () => finish(false);
      const failed = () => finish(true);
      const timer = setTimeout(failed, 8000);
      link.addEventListener('load', loaded);
      link.addEventListener('error', failed);
      if (fresh) document.head.append(link);
    });
    if (required) criticalPromises.push(p);
  }
  return Promise.all(criticalPromises);
}

function parseSpaceParams() {
  const hashRaw = location.hash || '';
  const hashQuery = hashRaw.includes('?') ? hashRaw.split('?')[1] : '';
  const merged = new URLSearchParams(location.search || '');
  for (const [k, v] of new URLSearchParams(hashQuery)) {
    merged.set(k, v);
  }
  // 地址路径里的姿态（#/space/music）优先于查询串。查询串里残留的 posture=desk 不能把听歌页拉回台面。
  const subMatch = hashRaw.match(/^#\/space\/([a-z0-9_-]+)/i);
  if (subMatch && !new URLSearchParams(hashQuery).get('posture')) {
    merged.set('posture', subMatch[1].toLowerCase());
  }
  return merged;
}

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
  const params = parseSpaceParams();

  const wantInitial = resolvePosture(params.get('posture'), params.get('lens'), params.get('track'));
  let activePosture = isPosture(wantInitial) ? wantInitial : 'desk';
  // 从哪一页进来的：postureTrail 记下进入；退栈键按 postureStack 决定回到哪一页（到台面会清空）。
  // 当前在哪一页写进地址（#/space/economy）：2026-11-15 体验审查——切页不改地址，刷新就掉回空台面，
  // 浏览器后退直接离开箱庭；从 #/space/calendar 进来再点经济，地址还停在日历。点顶栏切页记一步浏览器历史，
  // 后退回上一页；Esc 退层、对话栏拨回原页这类不记历史，只把地址改对。听歌曲库自己的后退另记（地址不变）。
  const postureTrail = createPostureTrail('desk');
  let postureStack = [];
  // 2026-11-19 拍板（）：视觉卡带只精雕晴窗（sunlit）一套，彻底锁定晴窗不再切到半残的 midnight / zine
  const SINGLE_THEME = 'sunlit';
  let activeCartridgeId = SINGLE_THEME;
  // 固定布景：默认钉住晴窗；用户解开过要记得（不然刷新后又挡住助手换布景）
  let cartridgePinned = (() => {
    try {
      const v = localStorage.getItem('hk.space.pinned');
      if (v === '0') return false;
      if (v === '1') return true;
    } catch { /* ignore */ }
    return true;
  })();
  let videoEnabled = params.get('video') === '1';

  const initialSlug = params.get('slug') || '';
  const initialReviewDate = params.get('date') || '';
  const initialReviewTab = inferReviewTab(params.get('posture'), params.get('lens'), params.get('tab'));
  const initialSessionId = params.get('session') || '';

  document.body.classList.add('is-space-mode');

  // 背后的画越暗，清玻璃就调得越厚（--sp-boost 0..1），字才读得清；亮的图不动
  let toneBoost = 0;
  let wallpaperApplyGen = 0;   // 用户自己换图或回到默认之后，晚到的服务端图不再盖上去
  let toneTarget = null;
  const applyTone = () => { if (toneTarget) toneTarget.style.setProperty('--sp-boost', toneBoost.toFixed(2)); };
  let backdropByUser = false;   // 这一下换背景是不是用户自己点的（换壁纸、换主题）；「曲绘留作桌面」只在这时取消
  const backdrop = createStageBackdrop({
    initialCartridge: activeCartridgeId,
    enableVideo: videoEnabled,
    initialWallpaper: savedWallpaper(),
    onTone: (lum) => {
      toneBoost = Math.max(0, Math.min(1, (0.60 - lum) / 0.36));
      applyTone();
    },
    onSongArtCleared: () => {
      spaceRoot?.removeAttribute?.('data-song-art');
      syncSongArtCleared({ byUser: backdropByUser });
    },
  });
  // 曲绘：播放页点「曲绘」才画，盖在现有背景上（用户自己挂的图也盖），再点或切歌淡回那张；锁定由服务端拒绝
  const songArt = createSongArt({
    getSnap: () => musicPlayer.meta(),
    post,
    get: api,
    showArt: (src) => {
      backdrop.previewSongArt(src, false);
      spaceRoot?.setAttribute?.('data-song-art', 'on');
    },
    restore: () => {
      backdrop.clearSongArt();
      spaceRoot?.removeAttribute?.('data-song-art');
    },
    loadSettings: () => api('/api/music/song-art/settings'),
  });

  const stageViewport = el('main', {
    class: 'sp-stage-main',
    id: 'sp-stage-main',
    tabindex: '-1',
  });

  // 气泡和整页对话是同一份对话（计划阶段 2.2）：两边的附件都传到整页对话那套（/api/chat/files）
  const conversationDraft = createConversationDraft({ upload: 'chat' });
  const sceneDraft = createConversationDraft({ upload: 'chat' });
  const omni = createOmniConverse({
    draft: sceneDraft,
    getSceneContext: () => activePosture === 'music'
      ? songTalkContext(musicPlayer.current())
      : {area:POSTURES.find(([id])=>id===activePosture)?.[2] || activePosture,
         title:POSTURES.find(([id])=>id===activePosture)?.[2] || activePosture,
         scope:{area:activePosture,object:''}},
    onOpenPage: () => handoff.toPage(),   // 气泡栏「整页」：把这段对话放大（bubble-handoff.js）
    onRunFinished: (parts) => {
      askInstance?.refresh();
      followChatGoto(parts);
      return refreshAfterRun();
    },
  });
  // 整页对话答完若带 goto：粘住，并在离开对话后打开（说了就能看见）（）
  function followChatGoto(parts) {
    if (!Array.isArray(parts)) return;
    const g = parts.find((p) => p && p.type === 'goto' && typeof p.page === 'string');
    if (!g) return;
    const page = String(g.page);
    const known = ['calendar', 'ledger', 'mercari', 'economy', 'rhythm', 'review',
      'music', 'gallery', 'cinema', 'atelier', 'mail', 'talk', 'screen', 'desk', 'growth',
      'sanctuary', 'projects', 'fleet'];
    if (!known.includes(page)) return;
    const want = page === 'rhythm' ? 'review'
      : (page === 'ledger' || page === 'mercari' || page === 'economy') ? 'economy'
      : page;
    const label = g.label || PAGE_LABEL[page] || PAGE_LABEL[want] || page;
    herControlLabel = `同看 · 她让你看${label}`;
    herControlFocus = `她让你看：${label}`;
    herControlUntil = Date.now() + 10000;
    rawSetPresence(herControlLabel);
    reportPresence({ focus: herControlFocus });
    const extra = {};
    if (want === 'review') {
      extra.lens = 'rhythm';
      extra.tab = page === 'rhythm' ? 'rhythm' : (g.tab || '');
      if (g.date) extra.date = String(g.date);
    }
    if (want === 'economy') {
      extra.track = g.track || (page === 'mercari' ? 'partner' : 'personal');
    }
    if (want === 'calendar' && g.date) extra.date = String(g.date);
    if (want === 'sanctuary' && (g.slug || g.id)) extra.slug = String(g.slug || g.id);
    const workId = Number(g.work_id || g.workId || 0);
    if (want === 'atelier' && workId > 0) extra.work_id = workId;
    const applyDeep = () => {
      if (want === 'calendar' && extra.date && activePosture === 'calendar') {
        try {
          calInstance?.showDate?.(extra.date);
          if (isFixtureMode() || window.__hkForceSpaceStream) window.__hkLastHerCalDate = extra.date;
        } catch { /* ignore */ }
      }
      if (want === 'sanctuary' && extra.slug && activePosture === 'sanctuary') {
        try {
          // 小工具正操作中：openSlug 返回 false，先不换（）
          const opened = sancInstance?.openSlug?.(extra.slug);
          if (opened !== false && (isFixtureMode() || window.__hkForceSpaceStream)) {
            window.__hkLastHerSancSlug = extra.slug;
          }
        } catch { /* ignore */ }
      }
      if (want === 'review' && activePosture === 'review') {
        try { reviewInstance?.reveal?.(extra); } catch { /* ignore */ }
      }
      if (want === 'economy' && extra.track && activePosture === 'economy') {
        try {
          // 底册/记账弹层开着：setBoard 返回 false，合上后再切（）
          obsInstance?.setBoard?.('economy', { track: extra.track });
        } catch { /* ignore */ }
      }
      if (want === 'atelier' && workId > 0 && activePosture === 'atelier') {
        // 涂改 / 未提交提示词时换作品会返回 false：不改 hash，放开后再开（ ）
        let opened = true;
        try { opened = atelierInstance?.open?.(workId); } catch { /* ignore */ }
        if (opened !== false) {
          try {
            const h = `#/space/atelier?work=${workId}`;
            if ((location.hash || '') !== h) {
              history.replaceState({ ...(history.state || {}), hkPosture: 'atelier' }, '', h);
            }
          } catch { /* ignore */ }
          if (isFixtureMode() || window.__hkForceSpaceStream) window.__hkLastChatGotoWork = workId;
        }
      }
    };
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
  // 她答完一轮可能动了日历、台面、复盘，也可能新提了要你定的事：这几处重新取数。气泡和整页对话答完都走这里。
  async function refreshAfterRun() {
    void refreshUnread();
    calInstance?.refresh?.();
    reviewInstance?.refresh?.();
    try {
      deskData = await fetchDeskState();
      syncHandoffBadge();
      if (deskInstance) deskInstance.update(deskData, backdrop.getCartridge());
    } catch { /* 台面下次打开时再取 */ }
    decide.refresh();
  }

  // ---- 顶栏（Row 1） ----
  const sceneBadge = el('span', { class: 'sp-scene-sub' }, backdrop.getCartridge().sceneLabel);
  const brandCluster = el('div', { class: 'sp-brand-cluster' },
    el('span', { class: 'sp-brand-mark', 'aria-hidden': 'true' }),
    el('strong', { class: 'sp-brand-title' }, '箱庭'),
    sceneBadge,
  );

  const postureNav = el('nav', {
    class: 'sp-posture-tabs',
    role: 'tablist',
    'aria-label': '箱庭空间四态切换',
  });

  const cartridgeGroup = el('div', {
    class: 'sp-cartridge-bar',
    role: 'group',
    'aria-label': '空间光学卡带切换',
  });

  // 全局搜索里点对话、日程：去对应的页（原件弹层看不了这两种）。是他自己点的，不挂「她让你看」（docs/ux-ledger.md F15）
  const openSearchHit = (it) => {
    if (it?.kind === 'chat_thread' && Number(it.id) > 0) {
      openTalkThread(Number(it.id));
      return true;
    }
    if (it?.kind === 'calendar_event' && /^\d{4}-\d{2}-\d{2}$/.test(it.date || '')) {
      switchPosture('calendar');
      try { calInstance?.showDate?.(it.date); } catch { /* ignore */ }
      return true;
    }
    return false;
  };
  // 底册入口统一走这里：说话栏开着时先收起再开 dialog，避免叠两层（）
  let openCellarFromChrome = (opts = {}) => openCellarSearch({ onAskNijika: (ctx) => askNijika(ctx), onOpenHit: openSearchHit, ...opts });
  const searchKbd = el('kbd', { class: 'sp-kbd' }, formatChord(getBinding('global.cellar') || 'mod+/'));
  const searchBtn = el('button', {
    type: 'button',
    class: 'sp-top-pill',
    title: `搜索（${formatChord(getBinding('global.cellar') || 'mod+/')}）`,
    'aria-label': '搜索',
    onclick: () => openCellarFromChrome(),
  }, spIcon('search'), el('span', {}, '搜索'), searchKbd);

  // 和助手说话的那一栏平时收着（用户 2026-11-12：「底部的聊天框也给删了 我按侧面或者顶部 按钮或者cmd + k呼出」）
  // 侧面那颗按钮 2026-11-16 删了（用户看着听歌页说「左边的这个对话图标可以删掉」，问到别的页时选「全部删掉」）：只剩顶栏「说话」和 ⌘K。
  const chatBtn = el('button', {
    type: 'button',
    class: 'sp-top-pill is-quiet sp-chat-toggle',
    title: `打开对话（${formatChord(getBinding('global.chat'))}）`,
    'aria-label': '打开对话',
    'aria-pressed': 'false',
    onclick: () => summonChat(),
  }, spIcon('speak'), el('span', {}, '说话'));
  // 用户 2026-11-13「换一个」：原来的圆气泡和左边整页对话的两个气泡面对面分不清。换成开口说话的侧脸。
  // 试过、不行的：键盘（像「快捷键设置」）；星芒（听歌页里「说说这首」「助手」已经用它，用户同意过和「跟她说话」分开）；
  // 她的头像（彩色实心夹在一排白线图标里太跳，破了顶栏的通透，又像资料卡或歌曲封面）。
  let herLine = null;   // 台面左下角她先开口的那一句，下面建好（计划阶段 2.3）
  function applySummon(open, { focus = true } = {}) {
    // 整页对话自己有输入栏：在那一页按「说话」或 ⌘K，光标直接落到它的输入框
    if (activePosture === 'talk' && askInstance) { askInstance.focus(); return; }
    const next = open == null ? !spaceRoot.classList.contains('is-chat-summoned') : Boolean(open);
    const wasOpen = spaceRoot.classList.contains('is-chat-summoned');
    spaceRoot.classList.toggle('is-chat-summoned', next);
    chatBtn.setAttribute('aria-pressed', String(next));
    chatBtn.classList.toggle('is-active', next);
    if (next) {
      herLine?.hide();
      // 说话栏起来：收起轻浮层，避免叠在输入框上；不劫持或阻止用户自己点的「说话 / ⌘K」
      try { decide.close?.(); } catch { /* ignore */ }
      try { recentChange.hushForConverse?.(); } catch { /* ignore */ }
      try { musicPopover.close?.(); } catch { /* ignore */ }
      try { closeSongMenu(); } catch { /* ignore */ }
      // 先立刻对焦；prime 拉完最近那段后若仍开着再对一次，避免异步重画把光标抢走
      const primed = omni.prime?.();
      if (focus) {
        const refocus = () => {
          if (!spaceRoot.classList.contains('is-chat-summoned')) return;
          (omni.focusInput || (() => omni.input.focus()))();
        };
        setTimeout(refocus, 0);
        Promise.resolve(primed).finally(refocus);
      }
    } else {
      omni.closeDrawer();
      omni.input.blur();
      // 收起气泡：仍在台面 / 她的页才兑现寄存；点去别处后收起只清掉（ /  /  / ）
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

  const videoBtn = el('button', {
    type: 'button',
    class: `sp-icon-btn sp-top-ico${videoEnabled ? ' is-active' : ''}`,
    title: '切换动态实景窗外光影',
    'aria-label': '切换动态窗景视频',
    'aria-pressed': String(videoEnabled),
    onclick: () => {
      videoEnabled = !videoEnabled;
      try { localStorage.setItem('hk.space.video', videoEnabled ? '1' : '0'); } catch { /* ignore */ }
      backdrop.setVideoEnabled(videoEnabled);
      videoBtn.classList.toggle('is-active', videoEnabled);
      videoBtn.setAttribute('aria-pressed', String(videoEnabled));
      toast(videoEnabled ? '已开启窗外动态光影' : '已切换为静帧插画画境');
    },
  }, spIcon('video'));

  const pinBtn = el('button', {
    type: 'button',
    class: `sp-icon-btn sp-top-ico${cartridgePinned ? ' is-active' : ''}`,
    title: '锁定当前布景卡带，不随时间自动切换',
    'aria-label': '锁定当前布景卡带',
    'aria-pressed': String(cartridgePinned),
    onclick: async () => {
      cartridgePinned = !cartridgePinned;
      try { localStorage.setItem('hk.space.pinned', cartridgePinned ? '1' : '0'); } catch { /* ignore */ }
      pinBtn.classList.toggle('is-active', cartridgePinned);
      pinBtn.setAttribute('aria-pressed', String(cartridgePinned));
      const saved = await updateStageCartridge(cartridgePinned ? 'lock' : 'unlock', activeCartridgeId);
      if (!saved.ok) {   // 没存上：按钮拨回原样，照实说（原来失败也提示成功）
        cartridgePinned = !cartridgePinned;
        try { localStorage.setItem('hk.space.pinned', cartridgePinned ? '1' : '0'); } catch { /* ignore */ }
        pinBtn.classList.toggle('is-active', cartridgePinned);
        pinBtn.setAttribute('aria-pressed', String(cartridgePinned));
        toast('没存上，再点一次试试', 'error');
        return;
      }
      toast(cartridgePinned ? '已固定当前布景' : '已恢复自动随昼夜切换布景');
    },
  }, spIcon('pin'));

  // 「等你定」：旧桌面「今天」里的提案、提问、待发的信、来信、约定和等你验收的改动，合成顶栏这一个入口（原来的「待验收」并进来了）。
  // 2026-11-15 需求说明：「老版的桌面里面的今天 那种卡片式的提案 请求确认之类的做的还挺好的 … 重写一下放进新版界面」。见 decide-sheet.js。
  // sticky 状态在后面才建：等你定件数变多时回调里再粘住（）
  const herStickyHooks = { onDecideChange: null };
  // 「他刚开过口」：气泡、整页对话、插话、重答发出去以后这几分钟算数（整页对话是打包好的组件，所以在请求这一层认）。
  const ASKED_WINDOW_MS = 5 * 60 * 1000;
  let lastAskedAt = 0;
  installAskWatch();
  const shellAc = new AbortController();
  const shellSignal = shellAc.signal;
  const onUserAsked = () => {
    lastAskedAt = Date.now();
    try { omni?.invalidateHistory?.(); } catch { /* ignore */ }
  };
  window.addEventListener('hk-user-asked', onUserAsked);
  // 夹具默认照旧（一有改动就带过去），设 window.__hkAskGate = true 才按真实规则走
  const askGateOff = () => (isFixtureMode() || window.__hkForceSpaceStream) && window.__hkAskGate !== true;
  const askedRecently = () => askGateOff() || Date.now() - lastAskedAt < ASKED_WINDOW_MS;
  const decide = createDecideCenter({
    // 「等你定」重新取到数据：台面上关联了提案的卡片跟着重画（在顶栏那一层定了，台面那张就不再给选项）
    onChange: () => {
      try { deskInstance?.update(); } catch { /* 台面还没建 */ }
      try { herStickyHooks.onDecideChange?.(); } catch { /* sticky 尚未就绪 */ }
    },
    getHandoffs: () => {
      try { return Array.isArray(deskData?.awaitingHandoffs) ? deskData.awaitingHandoffs : []; }
      catch { return []; }   // 台面数据还没取回来（deskData 在下面才声明）
    },
    actions: {
      onAskNijika: (ctx) => askNijika(ctx),
      // 回答接进了哪段对话就直接打开那一段（整页对话），没有就照旧叫出对话
      onOpenChat: (thread) => (Number.isInteger(thread) ? openTalkThread(thread) : summonChat(true)),
      onOpenMail: () => switchPosture('mail'),
      onOpenHandoff: (ws) => setTimeout(() => openWorkshopDrawer(ws, {
        onUpdated: refreshDeskEverywhere,
        onAskNijika: (ctx) => askNijika(ctx),
        onDismiss: () => decide.open(),   // 看了没定就关：退回「等你定」那一层
      }), 60),
    },
  });

  // 左上顶栏歌词：点一下弹出悬浮音乐小组件，不直接跳进听歌栏目（2026-11-14 ）。
  // 小组件里「打开音乐库…」才进画室听歌；复用旧桌面专注态的 buildMusicPopover。
  const musicPopover = buildMusicPopover({
    openLibrary: () => switchPosture('music'),
  });
  if (isFixtureMode() || window.__hkForceSpaceStream) {
    window.__hkMusicPopover = musicPopover;
  }
  // 说话栏开着时先收起再开小组件 / 设置，避免叠两层（）；真正实现挂在 dismissSpeakBar 之后
  let openMusicPopoverFromChrome = () => { musicPopover.toggle(); };
  let openSettingsFromChrome = (opts) => openSpaceSettings(opts);
  const topLyric = createTopLyric({
    onOpen: (e) => {
      e?.stopPropagation?.();
      openMusicPopoverFromChrome();
    },
  });

  const topCapsuleInline = createMusicCapsule({ inline: true });
  const topCapsule = createMusicCapsule();
  const topBar = el('header', { class: 'sp-topbar' },
    // 左上的「箱庭」标识不放了（用户 2026-11-12：「左上的标识也不要了」）；空出来的地方放一小条歌词：歌名 + 正在唱的那一句
    // （同一天：「歌词还有歌名 可以利用左上角的空间做一个小的顶栏歌词」）。没在放歌时这里是空的。
    el('div', { class: 'sp-top-left' }, topLyric.root, topCapsuleInline.root),   // 歌名后面跟一份悬停才出来的播放、下一首（见 music-capsule.js）
    postureNav,
    el('div', { class: 'sp-top-right' },
      chatBtn,
      topCapsule.root,     // 别的界面里也能暂停、切歌
      decide.pill,
      searchBtn,
      el('button', {
        type: 'button',
        class: 'sp-top-pill is-quiet sp-fullscreen-btn',
        title: `全屏（${formatChord(getBinding('global.fullscreen'))}）`,
        'aria-label': '全屏',
        'aria-pressed': 'false',
        onclick: () => toggleFullscreen(),
      }, spIcon('expand'), el('span', {}, '全屏')),
      el('button', {
        type: 'button',
        onclick: () => openSettingsFromChrome({
          onWallpaper: () => switchPosture('gallery'),
          videoEnabled: () => videoEnabled,
          onVideo: () => videoBtn.click(),
          onShortcutsChange: () => syncShortcutChrome(),
        }),
        class: 'sp-top-pill sp-settings-link',
        title: '设置',
        'aria-label': '设置',
      }, spIcon('settings'), el('span', {}, '设置')),
    ),
  );

  // 2026-11-16 需求说明：「做一个全屏模式吧 最好顶上的刘海栏都能利用上」。
  // 浏览器全屏藏掉顶栏；壁纸仍铺满（含刘海），顶栏/底栏用 safe-area 垫开控件。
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
    fullscreenBtn.title = on ? `退出全屏（${chord}）` : `全屏（${chord}）`;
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

  // 助手在别处写了日程/账本：当前页浮一行「刚改了什么 · 去看看 · 撤销」
  // recentChange 在 spaceRoot 之后挂上，好认 is-chat-summoned（）
  const spaceRoot = el('div', {
    class: 'hk-space-root',
    'data-cartridge': activeCartridgeId,
    'data-posture': activePosture,
  },
    backdrop.root,
    topBar,
    stageViewport,
    omni.root,
    musicPopover.root,
  );
  const handoff = createBubbleHandoff({ omni, sceneDraft, conversationDraft, getPosture: () => activePosture,
    switchPosture: (p) => switchPosture(p), summonChat: (open) => summonChat(open), getAsk: () => askInstance, refreshUnread: () => refreshUnread() });
  const recentChange = createRecentChange({
    getPosture: () => activePosture,
    isConversing: () => activePosture === 'talk'
      || spaceRoot.classList.contains('is-chat-summoned'),
    openPage: (ui) => openPage(ui),
    onUndone: () => window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed')),
  });
  spaceRoot.insertBefore(recentChange.root, musicPopover.root);
  if (isFixtureMode() || window.__hkForceSpaceStream) {
    window.__hkRecentChange = recentChange;
  }

  async function applyHungWallpaper({ clearDismiss = false } = {}) {
    // 这台浏览器自己换过的图优先。只换背后那一层，不重载，也不碰正在放的歌。
    // clearDismiss：助手刚挂上新图时清掉「忽略这一张」，好立刻看见（本地自选仍挡住）。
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
  if (cancelled) return;
  const OBS_REFRESH_MS = 60_000;   // 看数的页面多久重取一次（后端这份快照自己缓存 30 秒）
  const OBS_KEEP_MS = 5 * 60_000;  // 重取没成功时，手里那份最多再显示多久
  let obsTimer = null;

  // 台面数据变了（等你验收的改动跟着变）：顶栏「等你定」的件数重算；开着的那一层也重画
  function syncHandoffBadge() {
    decide.sync();
  }

  async function refreshDeskEverywhere() {
    deskData = await fetchDeskState();
    syncHandoffBadge();
    decide.refresh();
    if (deskInstance) deskInstance.update(deskData, backdrop.getCartridge());
  }

  syncHandoffBadge();
  decide.refresh();
  decide.start();

  // 视觉卡带锁定晴窗（sunlit），忽略服务端旧卡带覆盖
  activeCartridgeId = SINGLE_THEME;
  spaceRoot.dataset.cartridge = activeCartridgeId;

  toneTarget = spaceRoot;
  applyTone();

  // 首屏卡片依次浮入一次后即卸掉入场类名；无边界态已移除 ::before/::after 光斑伪元素，不再挂 pointermove 重算全树样式
  spaceRoot.classList.add('is-entering');
  setTimeout(() => spaceRoot.classList.remove('is-entering'), 1200);

  let deskInstance = null;
  let obsInstance = null;
  let musicInstance = null;
  let sancInstance = null;
  let askInstance = null;
  let screenInstance = null;
  let atelierInstance = null;
  let calInstance = null;
  let mailInstance = null;
  let galleryInstance = null;
  let cinemaInstance = null;
  let growthInstance = null;
  let gallerySession = null;
  let cinemaSession = null;
  let reviewInstance = null;
  const SPACE_ACT_LABEL = {
    next: '下一张', previous: '上一张', fav: '收藏', related: '相似', columns: '改列数',
    source: '换来源', open: '打开', play: '开播', pause: '暂停', resume: '接着放',
    toggle: '暂停/接着', seek: '跳进度', close: '关掉',
    cycle_sub: '切字幕', cycle_audio: '切音轨',
    // 听歌操纵（music_control.ACTIONS）
    volume: '调音量', enqueue: '加进队列', play_next: '插下一首', append_picks: '排歌',
  };
  const SPACE_SURFACE_WHERE = { cinema: '放映厅', gallery: '看图', music: '听歌' };
  // 她刚动手时页面自己的 onPresenceChange / presence 上报不要盖掉「她在…」——粘住约 10 秒（ 闭环）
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
  // 「等你定」件数增加：她刚提了新的要你定的事（首轮只记基线，不误报）（）
  // 说了就能看见：件数变多时自动打开等你定（整页对话不打断）（）
  let decideCountSeen = null;
  let pendingDecideOpen = false; // 说话中寄存，离开后再打开（）
  // 他自己点开拍板（顶栏 / 对话入口）：清掉寄存，别离开后再弹一次（）
  {
    const decideOpenRaw = decide.open.bind(decide);
    decide.open = (...args) => {
      pendingDecideOpen = false;
      if (isFixtureMode() || window.__hkForceSpaceStream) window.__hkPendingDecideOpen = false;
      return decideOpenRaw(...args);
    };
  }
  herStickyHooks.onDecideChange = () => {
    const n = decide.queue().length;
    if (decideCountSeen !== null && n > decideCountSeen) {
      herControlLabel = '同看 · 她提了等你定的事';
      herControlFocus = '她提了等你定的事';
      herControlUntil = Date.now() + 10000;
      rawSetPresence(herControlLabel);
      reportPresence({ focus: herControlFocus });
      // 不是他刚叫她做的：只出一句提示，顶栏件数已经变了，不弹出来挡住他正在做的事
      if (!askedRecently()) {
        toast('有新的事等你定，在右上角');
      } else if (activePosture !== 'talk' && !spaceRoot.classList.contains('is-chat-summoned')) {
        // 整页对话 / 气泡说话中不打断：只粘住，离开后再打开拍板（ / ）
        try { decide.open(); } catch { /* ignore */ }
        toast('有新的待确认事项');
      } else {
        pendingDecideOpen = true;
        if (isFixtureMode() || window.__hkForceSpaceStream) {
          window.__hkPendingDecideOpen = true;
        }
      }
    }
    decideCountSeen = n;
  };
  // 夹具：验等你定件数粘住 / 打开作品粘住
  if (isFixtureMode() || window.__hkForceSpaceStream) {
    window.__hkDecide = decide;
    window.__hkHerStickyHooks = herStickyHooks;
  }
  // 整页对话时先寄存：离开对话回到台面 / 到她改的那页再打开（ 说了就能看见）
  let pendingHerSurface = null; // { at, want, reopen }
  // 整页对话时浮条「用她的背景 / 解开布景」会藏：离开对话后再放出（）
  let pendingRecentOffer = null; // { at, opts }
  const PENDING_HER_MS = 90000;
  const clearPendingHerSurface = () => {
    pendingHerSurface = null;
    if (isFixtureMode() || window.__hkForceSpaceStream) window.__hkPendingHerSurface = '';
  };
  const clearPendingRecentOffer = () => {
    pendingRecentOffer = null;
    if (isFixtureMode() || window.__hkForceSpaceStream) window.__hkPendingRecentOffer = '';
  };
  // 他自己点去别处：清掉说话中寄存的浮条 / 拍板 / 去看看（ / ）
  const clearDeferredOverlays = () => {
    clearPendingRecentOffer();
    pendingDecideOpen = false;
    if (isFixtureMode() || window.__hkForceSpaceStream) window.__hkPendingDecideOpen = false;
    try { recentChange.clearPendingShow?.(); } catch { /* ignore */ }
    try { recentChange.hide?.(); } catch { /* ignore */ }
  };
  const flushDeferredOverlays = () => {
    flushPendingRecentOffer();
    flushPendingDecide();
    try { recentChange.flushShow?.(); } catch { /* ignore */ }
  };
  // 他自己要点开表面（去看看 / 作品 / 拍板 / 屏幕 / 底册 / 设置 / 听歌小组件 / 工房）：先收起气泡，别叠两层（ /  /  /  / ）
  const dismissSpeakBarForSurface = () => {
    if (!spaceRoot.classList.contains('is-chat-summoned')) return;
    clearPendingHerSurface();
    clearDeferredOverlays();
    try { summonChat(false); } catch { /* ignore */ }
  };
  // 工房等外壳外的弹层：发事件请壳收起说话栏（）
  window.addEventListener('hakoniwa:dismiss-speak-bar', () => {
    try { dismissSpeakBarForSurface(); } catch { /* ignore */ }
  }, { signal: shellSignal });
  const searchCatalog = createSearchCatalog({
    postures: POSTURES, switchPosture, openFinance: () => openFinanceCreateDialog(),
    openNewEvent: () => { switchPosture('calendar'); try { calInstance?.openNewEvent?.(); } catch { /* ignore */ } },
    openCompose: () => { switchPosture('mail'); try { mailInstance?.openCompose?.(); } catch { /* ignore */ } },
    openSettings: () => openSettingsFromChrome({ onWallpaper: () => switchPosture('gallery'), videoEnabled: () => videoEnabled, onVideo: () => videoBtn.click(), onShortcutsChange: () => syncShortcutChrome() }),
  });
  openCellarFromChrome = (opts = {}) => {
    closeMoreMenu(); dismissSpeakBarForSurface();
    openCellarSearch({ onAskNijika: (ctx) => askNijika(ctx), onOpenHit: openSearchHit, todayItems: () => deskTodayItems(deskData).map((t) => ({ ...t, onOpen: () => switchPosture('desk') })), ...searchCatalog, ...opts });
  };
  openSettingsFromChrome = (opts) => {
    dismissSpeakBarForSurface();
    openSpaceSettings(opts);
    // 设置关上后再兑现她切页寄存（）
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
  openMusicPopoverFromChrome = () => {
    // 只在打开时收起说话栏；关小组件别误关对话
    if (!musicPopover.isOpen()) dismissSpeakBarForSurface();
    musicPopover.toggle();
  };
  if (isFixtureMode() || window.__hkForceSpaceStream) {
    window.__hkOpenMusicPopoverFromChrome = () => openMusicPopoverFromChrome();
  }
  {
    const openAfterClear = decide.open.bind(decide);
    decide.open = (...args) => {
      dismissSpeakBarForSurface();
      return openAfterClear(...args);
    };
  }
  const queueRecentOffer = (opts) => {
    if (!opts?.actionLabel) return;
    // 整页对话或气泡说话栏开着：先藏，收起后再放（）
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
  const flushPendingDecide = () => {
    if (!pendingDecideOpen) return;
    if (activePosture === 'talk' || spaceRoot.classList.contains('is-chat-summoned')) return;
    pendingDecideOpen = false;
    if (isFixtureMode() || window.__hkForceSpaceStream) window.__hkPendingDecideOpen = false;
    if (!decide.queue().length) return;
    try { decide.open(); } catch { /* ignore */ }
    toast('你说话时她提了等你定的事');
  };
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
    // 去了别处：浮出「去看看」，寄存仍留着，回到台面还会跟
    try { recentChange.show(window.__hkLastResourceChanged); } catch { /* ignore */ }
  };
  // 她动手落成时：不在整页对话 / 气泡说话栏就带到对应页，说了就能看见（）
  // 正在跟她说话时不打断：寄存，收起气泡或离开整页对话后再打开（）
  // 设置开着也不打断：先寄存，关上设置后再打开（，对齐说话护栏 ）
  const isConversing = () => activePosture === 'talk'
    || spaceRoot.classList.contains('is-chat-summoned');
  const holdingSettings = () => Boolean(document.querySelector('dialog.sp-settings[open]'));
  // 没叫她做的改动不抢页面（2026-11-17，见 docs/ux-ledger.md）：只有他在这一页上刚开过口（气泡、整页对话、插话、重答），
  // 她这一轮动手落成才把页面带过去；后台自己发生的（自动画曲绘、定时摆台面、带来新歌、新的等你定）只浮出一条「去看看」。
  // background：这条改动不是她哪一轮对话做的（服务端事件没带 run），一律只浮条。
  const offerHerSurface = (want, { toastMsg = '', offer = null } = {}) => {
    const ui = offer?.ui?.kind === 'page' ? offer.ui : { kind: 'page', page: want };
    const text = String(toastMsg || '').replace(/，(已打开|打开了).*$/, '');
    try { recentChange.show({ ...(offer || {}), ui, ...(text ? { text } : {}) }); } catch { /* ignore */ }
    if (isFixtureMode() || window.__hkForceSpaceStream) window.__hkLastHerOffer = want;
  };
  const bringToHerSurface = (want, { toastMsg = '', extra = {}, defer = null, force = false, background = false, offer = null } = {}) => {
    if (!want || activePosture === want) return false;
    if (!force && (background ? !askGateOff() : !askedRecently())) {
      offerHerSurface(want, { toastMsg, offer });
      return false;
    }
    // force：他自己点的（如「去登录」）立刻打开，别因说话中寄存（）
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
  // 操纵寄存（约 20s）：页面说了会自动动手，超时仍没落成要说清楚（）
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
    // 粘住要盖过整段等待，别 10 秒就散掉、超时提示落空（）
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
    // 关了「让她动手」时指令到了也要粘住一眼，别静默吞掉（）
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
    // 听歌会话常驻：她在别页切歌/排歌也要带到听歌页；整页对话中寄存（ / ）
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
  // 她带来的歌到了 / 想先问要不要下：不在听歌页也能看见（）
  let lastBroughtOfferId = null;
  const surfaceBroughtOffer = (o) => {
    if (!o?.id) return false;
    const acts = Array.isArray(o.options) ? o.options.map((x) => x?.action) : [];
    const isBrought = o.kind === 'music.brought' || o.kind === 'music.bring_ask'
      || acts.includes('music.queue_brought') || acts.includes('music.bring_one');
    if (!isBrought || lastBroughtOfferId === o.id) return false;
    lastBroughtOfferId = o.id;
    const askFirst = o.kind === 'music.bring_ask' || acts.includes('music.bring_one');
    herControlLabel = askFirst ? '同看 · 她想带一首歌' : '同看 · 她带来了新歌';
    herControlFocus = askFirst ? '她想带一首歌' : '她带来了新歌';
    herControlUntil = Date.now() + 10000;
    rawSetPresence(herControlLabel);
    reportPresence({ focus: herControlFocus });
    // 整页对话中不打断：寄存，离开后再打开听歌（）
    const toastNow = askFirst ? '有新的推荐单曲待确认，已打开听歌' : '已发现新推荐单曲，已打开听歌';
    const toastDefer = askFirst ? '她推荐了歌等你点头，已打开听歌' : '她推荐了新歌，已打开听歌';
    bringToHerSurface('music', {
      toastMsg: toastNow,
      defer: () => bringToHerSurface('music', { toastMsg: toastDefer }),
    });
    if (isFixtureMode() || window.__hkForceSpaceStream) {
      window.__hkLastBroughtOffer = o.kind || 'music.brought';
    }
    return true;
  };
  const noteBroughtOffer = () => {
    try { surfaceBroughtOffer(musicAuto?.state?.()?.offer); } catch { /* ignore */ }
  };
  if (isFixtureMode() || window.__hkForceSpaceStream) {
    window.__hkSimulateBroughtOffer = (kind = 'music.brought') => {
      lastBroughtOfferId = null;
      surfaceBroughtOffer({
        id: Date.now(),
        kind,
        options: [{ action: kind === 'music.bring_ask' ? 'music.bring_one' : 'music.queue_brought' }],
      });
    };
  }
  window.addEventListener('nijika-music-change', noteBroughtOffer);
  const onBroughtVisibility = () => {
    if (document.visibilityState === 'visible') {
      try { void musicAuto?.pollBrought?.(); } catch { /* ignore */ }
    }
  };
  if (!isFixtureMode()) {
    // 进空间就看一眼；回到前台再看（不必正在放歌）
    setTimeout(() => { try { void musicAuto?.pollBrought?.(); } catch { /* ignore */ } }, 1800);
    document.addEventListener('visibilitychange', onBroughtVisibility);
  }
  // 夹具测粘住：走包装后的 setPresence，不进真人路径
  window.__hkOmniSetPresence = (label) => omni.setPresence(label);
  let unreadThreads = 0;
  let unreadFailed = false;   // 未读读不到 ≠ 没有未读（规范 1）：别把失败装成「顶栏没点」
  let unreadTimer = null;

  // 她先开口写进对话、他还没看的有几段（GET /api/chat/unread）
  let unreadSeen = null;   // 首轮只记基线，件数变多才粘住（）
  function noteUnreadBump(n) {
    if (unreadSeen !== null && n > unreadSeen) {
      herControlLabel = '同看 · 她说了新话';
      herControlFocus = '她说了新话';
      herControlUntil = Date.now() + 10000;
      rawSetPresence(herControlLabel);
      reportPresence({ focus: herControlFocus });
      // 只更新顶栏红点与轻提示，不强行弹起说话栏抢走看图/看片/写信时的键盘焦点
    }
    unreadSeen = n;
  }
  async function refreshUnread() {
    if (isFixtureMode() || document.visibilityState === 'hidden') return;
    try {
      const r = await fetch('/api/chat/unread', { credentials: 'same-origin' });
      if (!r.ok) {
        if (!unreadFailed) { unreadFailed = true; renderPostureTabs(); }
        return;
      }
      const n = Number((await r.json()).threads) || 0;
      const changed = n !== unreadThreads || unreadFailed;
      noteUnreadBump(n);
      unreadThreads = n;
      unreadFailed = false;
      if (changed) renderPostureTabs();
      if (n > 0) void herLine?.check();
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
    canShow: () => activePosture === 'desk' && document.visibilityState !== 'hidden' && !spaceRoot.classList.contains('is-chat-summoned'),
    onOpen: (id) => handoff.openInBubble(id),   // 「看看」：在气泡里展开、直接能回（2026-11-22 以前是跳去整页对话）
  }) : null;

  let tabGlider = el('span', { class: 'sp-tab-glider is-hidden', 'aria-hidden': 'true' });
  let tabsBuilt = false;

  // 启动台（2026-11-22）：顶栏只留台面、听歌、对话，其余的页从这里进。人在启动台里的某一页时，这颗按钮旁边写着那一页的名字。
  const launchpad = createLaunchpad({
    getGroups: () => {
      const byId = Object.fromEntries(POSTURES.map((row) => [row[0], row]));
      return LAUNCH_GROUPS.map((g) => ({ label: g.label, items: g.ids.filter((id) => byId[id]).map((id) => {
        const chord = postureChord(id);
        return { id, label: byId[id][2], icon: byId[id][3], chord: chord ? formatChord(chord) : '', current: activePosture === id };
      }) }));
    },
    onPick: (id) => switchPosture(id),
  });
  const closeMoreMenu = () => launchpad.close({ restoreFocus: false });
  const moreTrigger = el('button', {
    type: 'button', class: 'sp-more-nav-btn', 'aria-haspopup': 'dialog',
    onclick: (e) => { e.stopPropagation(); launchpad.toggle(); },
  }, spIcon('grid'), el('span', { class: 'sp-tab-label sp-more-label' }));

  function renderMoreMenu() {
    const cur = !PRIMARY_POSTURE_IDS.has(activePosture) ? POSTURES.find((row) => row[0] === activePosture) : null;
    const chord = formatChord(getBinding('global.launchpad'));
    moreTrigger.classList.toggle('is-active', Boolean(cur));
    moreTrigger.querySelector('.sp-more-label').textContent = cur ? cur[2] : '';
    moreTrigger.title = `${cur ? `启动台 · 现在在「${cur[2]}」` : '启动台'}${chord ? `（按 ${chord}）` : ''}`;
    moreTrigger.setAttribute('aria-label', cur ? `启动台，现在在${cur[2]}` : '启动台');
  }

  const activeTabTarget = () => (PRIMARY_POSTURE_IDS.has(activePosture) ? postureNav.querySelector('.sp-posture-tab.is-active') : (isPosture(activePosture) && !UNLISTED_POSTURES.has(activePosture) ? moreTrigger : null));
  function _finishTabsLayout(from) {
    renderMoreMenu();
    if (!launchpad.root.isConnected) spaceRoot.append(launchpad.root);
    // 当前这一页收在启动台里：滑块落在启动台那颗按钮上
    const activeTab = activeTabTarget();
    if (activeTab) {
      tabGlider.classList.remove('is-hidden');
      slideIndicator(tabGlider, activeTab, { from });
      activeTab.scrollIntoView?.({ block: 'nearest', inline: 'nearest' });
    } else {
      tabGlider.classList.add('is-hidden');
    }
  }

  function renderPostureTabs() {
    const from = tabGlider.isConnected ? tabGlider.getBoundingClientRect() : null;
    // 顶栏结构不变时只改选中态，避免每次切页整排拆装（量位置、重绘图标）
    if (tabsBuilt && postureNav.contains(tabGlider) && postureNav.querySelectorAll('.sp-posture-tab').length === POSTURES.length) {
      for (const [id, , label] of POSTURES) {
        const btn = postureNav.querySelector(`[data-posture-tab="${id}"]`);
        if (!btn) { tabsBuilt = false; break; }
        const isCur = activePosture === id;
        const unread = id === 'talk' && unreadThreads > 0;
        const unreadStale = id === 'talk' && unreadFailed;
        const numKey = postureChord(id);
        const chordLabel = numKey ? formatChord(numKey) : '';
        const name = unreadStale
          ? `${label}（未读读不到）`
          : (unread ? `${label}（她有新话）` : label);
        btn.classList.toggle('is-active', isCur);
        btn.classList.toggle('has-unread', unread);
        btn.classList.toggle('is-unread-stale', unreadStale && !unread);
        btn.setAttribute('aria-selected', String(isCur));
        btn.setAttribute('aria-label', name);
        btn.title = chordLabel ? `${name}（按 ${chordLabel}）` : name;
        let dot = btn.querySelector('.sp-tab-dot');
        if ((unread || unreadStale) && !dot) {
          btn.insertBefore(el('span', {
            class: unreadStale && !unread ? 'sp-tab-dot is-stale' : 'sp-tab-dot',
            'aria-hidden': 'true',
          }), btn.querySelector('.sp-tab-label'));
        } else if (unread || unreadStale) {
          if (dot) dot.classList.toggle('is-stale', unreadStale && !unread);
        } else if (dot) {
          dot.remove();
        }
        let kbd = btn.querySelector('.sp-tab-num');
        if (chordLabel) {
          if (!kbd) btn.append(el('kbd', { class: 'sp-tab-num num' }, chordLabel));
          else kbd.textContent = chordLabel;
        } else if (kbd) {
          kbd.remove();
        }
      }
      if (tabsBuilt) {
        _finishTabsLayout(from);
        return;
      }
    }

    if (tabGlider.isConnected) tabGlider.remove();
    const tabs = POSTURES.map(([id, , label, ico, group], idx) => {
      const isCur = activePosture === id;
      const isSecondary = !PRIMARY_POSTURE_IDS.has(id);
      const groupStart = idx > 0 && POSTURES[idx - 1][4] !== group;
      const numKey = postureChord(id);
      const chordLabel = numKey ? formatChord(numKey) : '';
      // 她先开口、他还没看的对话（计划阶段 1.3）：整页对话的图标右上角一个小点；读不到用淡点，不装成「没新话」
      const unread = id === 'talk' && unreadThreads > 0;
      const unreadStale = id === 'talk' && unreadFailed;
      const name = unreadStale
        ? `${label}（未读读不到）`
        : (unread ? `${label}（她有新话）` : label);
      return el('button', {
        type: 'button',
        role: 'tab',
        class: `sp-posture-tab${isCur ? ' is-active' : ''}${isSecondary ? ' is-secondary-tab' : ''}${groupStart ? ' is-group-start' : ''}${unread ? ' has-unread' : ''}${unreadStale && !unread ? ' is-unread-stale' : ''}`,
        'aria-selected': String(isCur),
        'data-posture-tab': id,
        title: chordLabel ? `${name}（按 ${chordLabel}）` : name,
        'aria-label': name,
        onclick: () => { closeMoreMenu(); switchPosture(id); },
      },
        spIcon(ico),
        (unread || unreadStale) ? el('span', {
          class: unreadStale && !unread ? 'sp-tab-dot is-stale' : 'sp-tab-dot',
          'aria-hidden': 'true',
        }) : null,
        el('span', { class: 'sp-tab-label' }, label),
        chordLabel ? el('kbd', { class: 'sp-tab-num num' }, chordLabel) : null,
      );
    });
    postureNav.replaceChildren(tabGlider, ...tabs, moreTrigger);
    tabsBuilt = true;
    _finishTabsLayout(from);
  }

  const placeTabGlider = () => { const t = activeTabTarget(); if (t && tabGlider.isConnected) slideIndicator(tabGlider, t, { instant: true }); };
  const tabGliderRo = typeof ResizeObserver === 'function' ? new ResizeObserver(() => { if (!tabGlider.getAnimations?.().length) placeTabGlider(); }) : null;
  if (tabGliderRo) { tabGliderRo.observe(postureNav); tabGliderRo.observe(moreTrigger); } else window.addEventListener('resize', placeTabGlider);

  function syncShortcutChrome() {
    const chatChord = formatChord(getBinding('global.chat'));
    const cellarChord = formatChord(getBinding('global.cellar') || 'mod+/');
    const pageSearchChord = formatChord(getBinding('global.search'));
    chatBtn.title = `打开对话（${chatChord}）`;
    // 放大镜永远开底册；听歌/看图页的 `/` 是页内搜，角标写 ⌘/ 以免误导
    searchBtn.title = activePosture === 'music'
      ? `搜索（${cellarChord}）；本页搜歌按 ${pageSearchChord}`
      : activePosture === 'gallery'
        ? `搜索（${cellarChord}）；本页搜图按 ${pageSearchChord}`
        : activePosture === 'cinema'
          ? `搜索（${cellarChord}）；本页搜片按 ${pageSearchChord}`
          : `搜索（${cellarChord}）`;
    searchKbd.textContent = cellarChord;
    syncFullscreenChrome();
    renderPostureTabs();
  }

  function renderCartridgeBar() {
    cartridgeGroup.replaceChildren(...CARTRIDGE_ORDER.map((cid) => {
      const cfg = STAGE_CARTRIDGES[cid];
      const isCur = activeCartridgeId === cid;
      return el('button', {
        type: 'button',
        class: `sp-cart-btn${isCur ? ' is-active' : ''}`,
        'aria-pressed': String(isCur),
        'data-cartridge-btn': cid,
        title: `切换卡带：${cfg.name}（${cfg.sceneLabel}）`,
        onclick: () => selectCartridge(cid, { byUser: true }),
      }, spIcon(cfg.icon), el('span', {}, cfg.name));
    }));
  }

  function selectCartridge(nextId, { byUser = false } = {}) {
    if (!STAGE_CARTRIDGES[nextId] || nextId === activeCartridgeId) return;
    runViewTransition(() => {
      activeCartridgeId = nextId;
      spaceRoot.dataset.cartridge = nextId;
      backdropByUser = Boolean(byUser);
      const cfg = backdrop.applyCartridge(nextId);
      backdropByUser = false;
      sceneBadge.textContent = cfg.sceneLabel;
      const hasVideo = Boolean(cfg.video);
      videoBtn.disabled = !hasVideo;
      if (deskInstance) deskInstance.update(deskData, cfg);
      renderCartridgeBar();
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

  function ensurePostureView(postureId, extra = {}) {
    if (postureId === 'desk') {
      if (!deskInstance) {
        deskInstance = createDeskView({
          deskState: deskData,
          cartridge: backdrop.getCartridge(),
          onAskNijika: (ctx) => askNijika(ctx),
          onSwitchPosture: (target, opts) => switchPosture(target, opts),
          onRefreshDesk: async () => {
            await refreshDeskEverywhere();
          },
          onMarkCard: async (cardId, verdict, { quiet = false } = {}) => {
            try {
              deskData = await markDeskCard(cardId, verdict);
              syncHandoffBadge();
              deskInstance.update(deskData, backdrop.getCartridge());
              // 在卡上定完一件事后自动收起这张卡：那一行「已定」已经说过了，不再弹一句
              if (!quiet) toast(verdict === 'done' ? '记下了：做完了' : '收起了');
            } catch {
              if (!quiet) toast('没记上，再点一次试试', 'error');
            }
          },
          // 台面卡片关联了还在等你定的提案：就地给选项（数据和顶栏「等你定」是同一份）
          getPendingItem: (id) => decide.findPending(id),
          renderDecision: embedDecision,
          onOpenChat: () => summonChat(true),
          onDecided: () => decide.refresh(),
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
      }
      return deskInstance.root;
    }

    if (BOARD_IDS.has(postureId)) {      // 看数的页面共用一个视图；经济页内再分个人 / 公司 / 煤炉
      const economyTrack = resolveEconomyTrack(extra.fromPosture || postureId, extra.track);
      if (!obsInstance) {
        obsInstance = createObservatoryView({
          snapshot: obsData,
          initialBoard: postureId,
          initialTrack: economyTrack,
          onAskNijika: (ctx) => askNijika(ctx),
          onPresenceChange: (info) => {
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
        obsInstance.setBoard(postureId, { track: economyTrack });
      }
      refreshObservatoryIfOld();   // activePosture 这时已经是这一页
      return obsInstance.root;
    }

    if (postureId === 'music') {
      if (!musicInstance) {
        musicInstance = createMusicStageView({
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
        askInstance = createAskView({
          draft: conversationDraft,
          onRunFinished: (parts) => { followChatGoto(parts); return refreshAfterRun(); },
          openCreation: (slug) => openCreation(slug, { force: true }),
          embedCreation: (slug, node) => embedCreation(slug, node),
          openPage: (ui) => openPage(ui),
          openDecide: () => openDecideFromChat(),
          openScreen: () => {
            // 从对话点她的屏幕：同看条也粘住（）
            herControlLabel = '同看 · 她在屏幕前';
            herControlFocus = '她在屏幕前';
            herControlUntil = Date.now() + 10000;
            rawSetPresence(herControlLabel);
            // 他自己点的：清掉页面寄存再去；气泡开着先收起（ / ）
            clearPendingHerSurface();
            dismissSpeakBarForSurface();
            switchPosture('screen', {}, { instant: true });
            reportPresence({ focus: herControlFocus, posture: 'screen' });
          },
        });
      }
      askInstance.reveal();
      openThreadFromHash();
      return askInstance.root;
    }

    if (postureId === 'atelier') {
      if (!atelierInstance) {
        atelierInstance = createAtelierView({
          onPresenceChange: (info) => {
            if (activePosture === 'atelier') omni.setPresence(`同看 · ${info.label}`);
            reportPresence({ focus: info.label });
          },
        });
      }
      atelierInstance.reveal();
      return atelierInstance.root;
    }

    if (postureId === 'screen') {
      if (!screenInstance) screenInstance = createScreenView();
      screenInstance.reveal();
      return screenInstance.root;
    }

    if (postureId === 'growth') {
      growthInstance ||= createGrowthView();
      growthInstance.reveal();
      return growthInstance.root;
    }

    if (postureId === 'calendar') {
      if (!calInstance) {
        calInstance = createCalendarView({
          onAskNijika: (ctx) => askNijika(ctx),
          onPresenceChange: (info) => {
            if (activePosture === 'calendar') {
              omni.setPresence(`同看 · ${info.label}`);
            }
            reportPresence({ focus: info.label });
          },
        });
      }
      calInstance.reveal();
      return calInstance.root;
    }

    if (postureId === 'mail') {
      if (!mailInstance) {
        mailInstance = createMailView({
          onAskNijika: (ctx) => askNijika(ctx),
          onPresenceChange: (info) => {
            if (activePosture === 'mail') {
              omni.setPresence(`同看 · ${info.label}`);
            }
            reportPresence({ focus: info.label });
          },
        });
      }
      mailInstance.reveal();
      return mailInstance.root;
    }

    if (postureId === 'gallery') {
      if (!galleryInstance) {
        galleryInstance = createGalleryView({
          onContinue: async (src, title, item) => {
            // 画桌自己画的图：回到它那个作品、那一版；别的图：拿来当底图开一个新作品
            const target = item?.kind === 'atelier'
              ? `#/space/atelier?work=${item.workId}&v=${item.versionId}`
              : `#/space/atelier?work=${await startFromImage(src, title)}`;
            try { history.pushState({ hkPosture: 'atelier', hkPrev: 'gallery' }, '', target); } catch { /* ignore */ }
            switchPosture('atelier');
          },
          getCurrent: () => (backdrop.isCustomWallpaper() ? String(backdrop.getWallpaper() || '') : ''),
          defaultSrc: STAGE_CARTRIDGES[SINGLE_THEME].wallpaper,
          onPick: (src) => {
            wallpaperApplyGen += 1;
            backdropByUser = true;
            backdrop.applyWallpaper(src);
            backdropByUser = false;
          },
          onPresenceChange: (info) => {
            if (activePosture === 'gallery') {
              omni.setPresence(`同看 · ${info.label}`);
            }
            reportPresence({ focus: info.label });
          },
          // 人一翻图立刻心跳，避免助手还拿着旧 revision 下单被 superseded（）
          onRevision: () => gallerySession?.kick?.(),
        });
      }
      galleryInstance.reveal();
      if (!gallerySession) {
        gallerySession = connectSpaceSession('gallery', galleryInstance, post, () => {
          window.dispatchEvent(new CustomEvent('hk-space-control-change'));
        });
      } else {
        gallerySession.kick?.();
      }
      return galleryInstance.root;
    }

    if (postureId === 'cinema') {
      if (!cinemaInstance) {
        cinemaInstance = createCinemaView({
          onPresenceChange: (info) => {
            if (activePosture === 'cinema') {
              omni.setPresence(`同看 · ${info.label}`);
            }
            reportPresence({ focus: info.label });
          },
          onRevision: () => cinemaSession?.kick?.(),
        });
      }
      cinemaInstance.reveal();
      if (!cinemaSession) {
        cinemaSession = connectSpaceSession('cinema', cinemaInstance, post, () => {
          window.dispatchEvent(new CustomEvent('hk-space-control-change'));
        });
      } else {
        cinemaSession.kick?.();
      }
      return cinemaInstance.root;
    }

    if (postureId === 'review') {
      if (!reviewInstance) {
        reviewInstance = createReviewView({
          initialDate: extra.date || initialReviewDate,
          initialTab: extra.tab || initialReviewTab || 'daily',
          initialSessionId: extra.sessionId || initialSessionId || null,
          onAskNijika: (ctx) => askNijika(ctx),
          onPresenceChange: (info) => {
            if (activePosture === 'review') {
              omni.setPresence(`同看 · ${info.label}`);
            }
            reportPresence({ focus: info.label });
          },
        });
      }
      reviewInstance.reveal(extra);
      return reviewInstance.root;
    }

    if (!sancInstance) {
      sancInstance = createSanctuaryView({
        initialSlug: extra.slug || initialSlug,
        getSafeContext: () => ({
          cartridge: activeCartridgeId,
          songTitle: musicPlayer.current()?.title || '',
        }),
        onAskNijika: (ctx) => askNijika(ctx),
        onPresenceChange: (info) => {
          if (activePosture === 'sanctuary') {
            omni.setPresence(`同看 · ${info.label}`);
          }
          reportPresence({ creationSlug: info.creationSlug });
        },
      });
    } else if (extra.slug) {
      sancInstance.openSlug(extra.slug);
    }
    return sancInstance.root;
  }

  function defaultPresenceFor(postureId) {
    if (postureId === 'desk') return '同看 · 台面';
    if (BOARD_IDS.has(postureId)) return `同看 · ${POSTURES.find(([id]) => id === postureId)[2]}`;
    if (postureId === 'music') {
      const s = musicPlayer.current();
      return s ? `同听 · 《${s.title}》` : '同处 · 听歌';
    }
    if (postureId === 'talk') return '同处 · 对话';
    if (postureId === 'screen') return '同看 · 远程屏幕';
    if (postureId === 'calendar') return '同看 · 日历';
    if (postureId === 'mail') return '同看 · 邮箱';
    if (postureId === 'gallery') return '同看 · 看图';
    if (postureId === 'atelier') return '同看 · 画桌';
    if (postureId === 'cinema') return '同看 · 放映厅';
    if (postureId === 'review') return '同看 · 复盘';
    return '同看 · 自留地';
  }

  function syncPostureHash(posture, { push = false, from = '' } = {}) {
    try {
      const cur = location.hash || '';
      if (cur && !cur.startsWith('#/space')) return;     // 不在新空间（旧桌面、搜索页）就不碰地址
      if (postureInHash(cur) === posture) return;          // 地址已经是这一页（带着日期、子页签的也留着）
      if (unlistedInHash(cur) === posture) return;         // 不挂导航的页面同理（画桌的 ?work= 要留着）
      const h = `#/space/${posture}`;
      // 记下这一步从哪来：Esc 退回的正好是上一步时走浏览器后退，免得历史里多出一格、后退要按两次
      if (push && cur) history.pushState({ hkPosture: posture, hkPrev: from }, '', h);
      else history.replaceState({ ...(history.state || {}), hkPosture: posture }, '', h);
    } catch { /* 地址写不了就算了，页面照样切 */ }
  }

  function postureNavIndex(id) {
    return POSTURES.findIndex(([p]) => p === id);
  }

  /** 顶栏里往右走新页从右边来，往左从左边来；有一页不在顶栏（屏幕、放映厅）就上浮。 */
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
    if (postureId === 'screen') return Boolean(screenInstance);
    if (postureId === 'atelier') return Boolean(atelierInstance);
    if (postureId === 'calendar') return Boolean(calInstance);
    if (postureId === 'mail') return Boolean(mailInstance);
    if (postureId === 'review') return Boolean(reviewInstance);
    if (postureId === 'cinema') return Boolean(cinemaInstance);
    if (postureId === 'growth') return Boolean(growthInstance);
    return Boolean(sancInstance);
  }

  function switchPosture(wantPosture, extra = {}, { instant = false, record = true, fromHistory = false } = {}) {
    const nextPosture = resolvePosture(wantPosture, extra.lens, extra.track);
    if (!isPosture(nextPosture)) return;
    const inferredTab = inferReviewTab(wantPosture, extra.lens, extra.tab);
    const resolvedExtra = {
      ...extra,
      ...(inferredTab && !extra.tab ? { tab: inferredTab } : {}),
      fromPosture: wantPosture,
      track: nextPosture === 'economy'
        ? resolveEconomyTrack(wantPosture, extra.track)
        : extra.track,
    };
    const fromPosture = activePosture;
    const firstBuild = !postureViewExists(nextPosture);
    let reusedView = false;
    const apply = () => {
      const prevPosture = activePosture;
      activePosture = nextPosture;
      if (prevPosture === 'gallery' && nextPosture !== 'gallery') {
        spaceRoot.classList.remove('is-gal-viewing', 'is-gal-scrolled');
        gallerySession?.dispose();
        gallerySession = null;
      }
      musicPopover.close();
      closeMoreMenu();
      if (prevPosture === 'music' && nextPosture !== 'music') {
        musicInstance?.conceal?.();
      }
      if (prevPosture === 'cinema' && nextPosture !== 'cinema') {
        cinemaInstance?.conceal?.();
        cinemaSession?.dispose();
        cinemaSession = null;
      }
      // 暗纱程度由 CSS --sp-veil-* 随 data-posture 过渡；形态共用，不在这里换两套渐变
      // 样式里按 data-posture="observatory" 写的那些规则（对话栏的位置、背景压暗）四块看板照用，哪一块另记在 data-board
      spaceRoot.dataset.posture = BOARD_IDS.has(nextPosture) ? 'observatory' : nextPosture;
      spaceRoot.dataset.board = BOARD_IDS.has(nextPosture) ? nextPosture : '';
      renderPostureTabs();
      syncShortcutChrome();   // 听歌/看图页角标改成 ⌘/，别的页也跟着写清
      omni.setPresence(defaultPresenceFor(nextPosture));
      const viewNode = ensurePostureView(nextPosture, resolvedExtra);
      // 经济/项目/机器共用同一棵树：不要卸了再挂再进场（闪一下还拖主线程）
      reusedView = stageViewport.firstElementChild === viewNode;
      if (!reusedView) {
        stageViewport.replaceChildren(viewNode);
        stageViewport.scrollTop = 0;
      }
      reportPresence();
      if (nextPosture === 'desk') { if (unreadThreads > 0) void herLine?.check(); } else herLine?.hide();
    };
    // 切界面不用 document.startViewTransition：它要先给整页（连同整张背景画和上面的光斑）拍一张快照，
    // 拍的那一下画面是冻住的，切换开头那一「顿」就是它（用户 2026-11-12：「现在切换界面的时候还有顿挫感 感觉不太舒服」；
    // 实测每次切换开头有一帧 50–60 毫秒）。背景本来就不变，只让新的一幕自己淡入、上浮几个像素。
    const changed = nextPosture !== fromPosture;
    if (changed) postureTrail.note(fromPosture, nextPosture, { record });
    // 先记这一步历史再画页面：听歌页一进来可能自己往历史里记曲库那一步，要排在这一步后面，它退回去时才对得上
    syncPostureHash(nextPosture, { push: changed && record && !fromHistory, from: fromPosture });
    apply();
    if (changed) postureStack = notePostureChange(postureStack, fromPosture, nextPosture, record);
    // 进整页对话：收起拍板、浮条、底部说话栏（整页自有输入，别叠两套）（ / ）
    if (changed && nextPosture === 'talk') {
      try { decide.close?.(); } catch { /* ignore */ }
      try { recentChange.hushForConverse?.(); } catch { /* ignore */ }
      // 只收气泡外观，不走 dismissSpeakBar：页面寄存留给离开对话时兑现
      if (spaceRoot.classList.contains('is-chat-summoned')) {
        spaceRoot.classList.remove('is-chat-summoned');
        chatBtn.setAttribute('aria-pressed', 'false');
        chatBtn.classList.remove('is-active');
        try { omni.closeDrawer(); } catch { /* ignore */ }
        try { omni.input.blur(); } catch { /* ignore */ }
      }
    }
    // 离开整页对话 / 回台面 / 点到她改过的那页：兑现说话时寄存的「她的地方」（）
    // 他自己点去了别处（整页对话或气泡开着）：清掉页面寄存与浮条，别之后再抢走（ /  / ）
    let honorDecideOnLeaveTalk = false;
    const bubbleOn = changed && spaceRoot.classList.contains('is-chat-summoned');
    const pendingWant = pendingHerSurface?.want;
    if (changed && pendingHerSurface) {
      if (fromPosture === 'talk') {
        honorDecideOnLeaveTalk = nextPosture === 'desk' || nextPosture === pendingHerSurface.want;
        if (honorDecideOnLeaveTalk) {
          flushPendingHerSurface(nextPosture);
        } else {
          clearPendingHerSurface();
        }
      } else if (nextPosture === 'desk' || nextPosture === pendingHerSurface.want) {
        flushPendingHerSurface(nextPosture);
      } else if (bubbleOn) {
        clearPendingHerSurface();
      }
    } else if (changed && fromPosture === 'talk') {
      // 没有页面寄存：回台面才自动打开拍板；点去别处只清掉（）
      honorDecideOnLeaveTalk = nextPosture === 'desk';
    }
    if (changed) handoff.switched(fromPosture, nextPosture, fromHistory || !record, Boolean(pendingWant));
    // 离开整页对话：回台面 / 她的页才放出浮条·拍板·去看看；点去别处一并清掉（ /  /  /  / ）
    if (changed && fromPosture === 'talk') {
      const honorDeferred = honorDecideOnLeaveTalk;
      queueMicrotask(() => {
        if (honorDeferred) flushDeferredOverlays();
        else clearDeferredOverlays();
      });
    } else if (changed && bubbleOn && fromPosture !== 'talk') {
      // 气泡开着切到别处：浮条 / 拍板也清掉，收起时别再叠到日历上（）
      const honorBubble = nextPosture === 'desk' || (pendingWant && nextPosture === pendingWant);
      if (!honorBubble) {
        queueMicrotask(() => { clearDeferredOverlays(); });
      }
    }
    const node = stageViewport.firstElementChild;
    // 整页带磨砂玻璃：位移/缩放会掉帧（计划 3.6.6）。首次建页保留方向进场；回访只淡入。
    // 整页对话（ask）本体异步加载：位移进场会像小块变大，只淡入。
    if (!instant && changed && node && !reusedView) {
      const talkLike = nextPosture === 'talk';
      enter(node, {
        from: talkLike || !firstBuild ? 'fade' : postureEnterFrom(fromPosture, nextPosture),
        dist: talkLike || !firstBuild ? 0 : 8,
        spring: 'smooth',
        afterPaint: firstBuild && !talkLike,
      });
    }
  }

  function reportPresence(extra = {}) {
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
    pendingDecideOpen = false;
    if (isFixtureMode() || window.__hkForceSpaceStream) window.__hkPendingDecideOpen = false;
    decide.open();
  }

  // 回复里的「去看看」、浮条上的「去看看」、日历留痕跳复盘：切到那一页；带日期/子页签时直接定位过去。
  // 2026-11-16 整体性：听歌 / 看图 / 放映厅 / 画桌 等顶栏页也要能被指针打开，不然助手说「去看看」新功能没反应。
  // 2026-11-16 ：自留地 / 项目 / 机器也要认；slug、work_id、date 一并落到对象。
  function openPage(ui) {
    const page = ui?.page;
    if (!page) return;
    if (page === 'decide') return openDecideFromChat();
    const known = ['calendar', 'ledger', 'mercari', 'economy', 'rhythm', 'review',
      'music', 'gallery', 'cinema', 'atelier', 'mail', 'talk', 'screen', 'desk', 'growth',
      'sanctuary', 'projects', 'fleet'];
    if (!known.includes(page)) return;
    // 对话「去看看」芯片：粘住一眼，和答完自动跟随同一口径（）
    const want = page === 'rhythm' ? 'review'
      : (page === 'ledger' || page === 'mercari' || page === 'economy') ? 'economy'
      : page;
    const label = ui.label || PAGE_LABEL[page] || PAGE_LABEL[want] || page;
    herControlLabel = `同看 · 她让你看${label}`;
    herControlFocus = `她让你看：${label}`;
    herControlUntil = Date.now() + 10000;
    rawSetPresence(herControlLabel);
    reportPresence({ focus: herControlFocus });
    // 他自己点的去看看 / 芯片：清掉说话中寄存，别之后再抢走；气泡开着先收起（ / ）
    clearPendingHerSurface();
    dismissSpeakBarForSurface();
    if (page === 'rhythm') {
      switchPosture('review', {
        date: ui.date || '',
        tab: 'rhythm',
      });
      return;
    }
    if (page === 'review') {
      switchPosture('review', {
        date: ui.date || '',
        tab: ui.tab || '',
        sessionId: ui.sessionId || null,
      });
      return;
    }
    if (page === 'ledger' || page === 'mercari' || page === 'economy') {
      switchPosture(page, { track: ui.track || (page === 'mercari' ? 'partner' : 'personal') });
      return;
    }
    if (page === 'sanctuary') {
      const slug = String(ui.slug || ui.id || '');
      switchPosture('sanctuary', slug ? { slug } : {});
      if (slug && activePosture === 'sanctuary') {
        try {
          // 小工具正操作中：openSlug 返回 false，先不换（）
          const opened = sancInstance?.openSlug?.(slug);
          if (opened !== false && (isFixtureMode() || window.__hkForceSpaceStream)) {
            window.__hkLastHerSancSlug = slug;
          }
        } catch { /* ignore */ }
      }
      return;
    }
    if (page === 'atelier') {
      const workId = Number(ui.work_id || ui.workId || 0);
      if (workId > 0) {
        try {
          const h = `#/space/atelier?work=${workId}`;
          if ((location.hash || '') !== h) {
            history.replaceState({ ...(history.state || {}), hkPosture: 'atelier' }, '', h);
          }
        } catch { /* ignore */ }
      }
      switchPosture('atelier');
      if (workId > 0 && activePosture === 'atelier') {
        try { atelierInstance?.open?.(workId); } catch { /* ignore */ }
      }
      return;
    }
    if (page === 'projects' || page === 'fleet') {
      switchPosture(page);
      return;
    }
    switchPosture(page);
    if (page === 'calendar' && ui.date) {
      try {
        calInstance?.showDate?.(ui.date);
        if (isFixtureMode() || window.__hkForceSpaceStream) window.__hkLastHerCalDate = ui.date;
      } catch { /* ignore */ }
    }
  }
  if (isFixtureMode() || window.__hkForceSpaceStream) window.__hkOpenPage = openPage;
  const onOpenPage = (ev) => openPage(ev.detail);
  window.addEventListener('hakoniwa:open-page', onOpenPage);
  // 听歌操纵 action=open：旧桌面听 nijika-open-music；新空间以前漏了（）
  // 整页对话中不打断：走 bring 寄存（）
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
  // 定事卡「去她的屏幕登录」：粘住 + 真打开屏幕（hash 相同不触发 hashchange 时也要过去）（）
  const onOpenHerScreen = (ev) => {
    const reason = ev?.detail?.reason || '';
    const site = String(ev?.detail?.site || '').trim();
    herControlLabel = reason === 'login_help'
      ? (site ? `同看 · 她要你登录${site}` : '同看 · 她要你登录')
      : '同看 · 她在屏幕前';
    herControlFocus = reason === 'login_help'
      ? (site ? `她要你登录：${site}` : '她要你登录')
      : '她在屏幕前';
    herControlUntil = Date.now() + 10000;
    rawSetPresence(herControlLabel);
    reportPresence({ focus: herControlFocus, posture: 'screen' });
    // 定事卡/说卡片按钮是他自己点的：说话中也立刻去屏幕，不寄存；气泡先收起（ / ）
    dismissSpeakBarForSurface();
    bringToHerSurface('screen', {
      force: true,
      toastMsg: reason === 'login_help'
        ? (site ? `前往远程屏幕登录${site}` : '前往远程屏幕登录')
        : '已打开远程屏幕',
    });
    if (isFixtureMode() || window.__hkForceSpaceStream) {
      window.__hkLastLoginHelpScreen = site || reason || 'screen';
    }
  };
  window.addEventListener('hakoniwa:open-her-screen', onOpenHerScreen);

  // 回复里的「打开作品」：在弹层里打开她做的那一件。新对话页直接调它；旧整页对话还是发 window 事件过来
  function openCreation(slug, { force = false } = {}) {
    if (!slug) return;
    // 打开她做的作品也粘住一眼（）
    herControlLabel = '同看 · 她做的作品';
    herControlFocus = '她做的作品';
    herControlUntil = Date.now() + 10000;
    rawSetPresence(herControlLabel);
    reportPresence({ focus: herControlFocus });
    // 说话中自动打开别打断：先寄存自留地；他自己点的芯片带 force（）
    if (!force && isConversing()) {
      bringToHerSurface('sanctuary', {
        extra: { slug },
        toastMsg: '新作品已生成，已打开自留地',
        defer: () => {
          bringToHerSurface('sanctuary', {
            extra: { slug },
            toastMsg: '她做了新东西，已打开自留地',
          });
          try { sancInstance?.openSlug?.(slug); } catch { /* ignore */ }
        },
      });
      return;
    }
    // 气泡里点「打开作品」：先收起说话栏，别和作品弹层叠两层（ / ）
    if (force) dismissSpeakBarForSurface();
    // embedded：别盖掉主姿态的自留地夹具钩子（）
    const view = createSanctuaryView({
      initialSlug: slug,
      embedded: true,
      onAskNijika: (ctx) => { modal.close(); askNijika(ctx); },
    });
    const modal = mountModalDialog({title:'作品',wide:true,bodyNode:view.root,onClose:()=>view.dispose()});
    modal.dialog.classList.add('hk-artifact-dialog');
  }
  // 对话里直接展开她做的作品（计划阶段 6.1）：和台面上的小画框同一个沙箱（embedded），返回收起时调的函数
  function embedCreation(slug, node) {
    // 内嵌展开也粘住，与大窗打开同口径（）
    if (slug) {
      herControlLabel = '同看 · 她做的作品';
      herControlFocus = '她做的作品';
      herControlUntil = Date.now() + 10000;
      rawSetPresence(herControlLabel);
      reportPresence({ focus: herControlFocus });
    }
    const view = createSanctuaryView({ initialSlug: slug, embedded: true, companionPulse: {}, onAskNijika: (ctx) => askNijika(ctx) });
    node.replaceChildren(view.root);
    return () => { view.dispose(); node.replaceChildren(); };
  }
  const onOpenCreation = (ev) => openCreation(ev.detail?.id, {
    force: Boolean(ev.detail?.userGesture || ev.detail?.force),
  });
  window.addEventListener('hakoniwa:open-creation', onOpenCreation);
  // ---- 看数的页面（经济、项目、机器与算力）：这份数不能停在打开页面那一刻 ----
  // 原来只在开页时取一次，之后只有 resource_changed 事件或实时流重连才重取；机器采样、额度、清单入库都不发那个事件，
  // 页面开一晚上，显示的还是打开时的数。现在：看着这几页时每 60 秒重取；页面不可见时不取，回到可见时补取一次；
  // 从别的页切过来时手里的数超过 60 秒也重取。
  let obsRefreshing = null;
  function refreshObservatory() {
    if (!obsRefreshing) {
      obsRefreshing = (async () => {
        const next = await fetchObservatorySnapshot();   // 读不到时返回 unavailable，不抛错
        obsFetchedAt = Date.now();
        // 这次没读到、手里有之前真读到的一份：照旧显示那份，标题行写明「刚才没读到新的」。
        // 那份最多再摆 5 分钟：再旧就是读不到，不让几小时前的绿灯和数字一直挂着。手里也没有就是读不到。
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
  function scheduleResourceRefresh(source = '', detail = null) {
    clearTimeout(resourceTimer);
    resourceTimer = setTimeout(async () => {
      const coll = String(detail?.collection || '');
      calInstance?.refresh?.();
      if (source !== 'review') {
        reviewInstance?.refresh?.();
      }

      if (obsInstance) refreshObservatory();
      // 台面除 desk_patch 外，工具回合的 resource_changed 也催一次
      if (activePosture === 'desk' && (!coll || coll === 'desk')) void refreshDeskEverywhere();
      // 邮箱没有自听 resource_changed：开着时重揭一次
      if (activePosture === 'mail' && mailInstance?.reveal && (!coll || coll === 'mail' || coll === 'mail_messages')) {
        try { mailInstance.reveal(); } catch { /* */ }
      }
    }, 180);
  }
  function scheduleDeskRefresh() {
    clearTimeout(deskRefreshTimer);
    deskRefreshTimer = setTimeout(() => { refreshDeskEverywhere(); }, 180);
  }
  const onResourceChanged = (ev) => scheduleResourceRefresh(ev?.detail?.source || '', ev?.detail || null);
  window.addEventListener('hakoniwa:resource-changed', onResourceChanged);

  // ---- 实时事件流（/api/space/stream） ----
  let spaceStream = null;
  // 夹具也可挂假 EventSource，用来验「说了马上看见」
  if (typeof EventSource !== 'undefined' && (!isFixtureMode() || window.__hkForceSpaceStream)) {
    try {
      spaceStream = new EventSource('/api/space/stream');
      // 每次连上（打开页面、断网重连）服务端先发一份当前台面用来同步：这一份只更新，不说「助手改了台面」。
      // 版本号没往上走的也不算她改了（docs/ux-ledger.md U28）
      let deskSyncPending = true;
      let deskVersionSeen = null;
      spaceStream.addEventListener('open', () => { deskSyncPending = true; });
      spaceStream.addEventListener('desk_patch', (ev) => {
        try {
          const raw = JSON.parse(ev.data);
          // 连上时那一份、或版本号没比已知的新：是同步不是改动。只认带版本号的（线上的都带）
          const v = Number(raw?.version);
          const hasV = raw?.version != null && Number.isFinite(v);
          const known = deskVersionSeen ?? (deskData && !deskData.unavailable && Number.isFinite(Number(deskData.version)) ? Number(deskData.version) : null);
          const isSync = deskSyncPending;
          deskSyncPending = false;
          const replay = hasV && known != null ? v <= known : hasV && isSync;
          if (hasV) deskVersionSeen = Math.max(known ?? v, v);
          const next = normalizeDesk(raw);
          deskData = next;
          syncHandoffBadge();
          if (deskInstance) deskInstance.update(deskData, backdrop.getCartridge());
          window.__hkLastDeskPatch = next;
          // 系统自己重排（数据变了跟着刷新，actor=system）、他自己动的（owner）、他刚在别处存过东西：
          // 照常更新，不说成「助手改了台面」
          const by = String(raw?.actor || raw?.curated_by || '');
          if (replay) return;
          if (by === 'system' || by === 'owner' || Date.now() - (window.__hkSelfWriteAt || 0) < 8000) return;
          // 与壁纸/布景同口径：台面被她改了要粘住一眼（）
          herControlLabel = '同看 · 她改了台面';
          herControlFocus = '她改了台面';
          herControlUntil = Date.now() + 10000;
          rawSetPresence(herControlLabel);
          reportPresence({ focus: herControlFocus });
          // 后台改台面不再强行拽走用户当前正在看的页面，改为温和浮条「去看看」
          offerHerSurface('desk', {
            toastMsg: '台面已更新',
          });
        } catch { /* ignore */ }
      });
      spaceStream.addEventListener('resource_changed', (ev) => {
        let detail = null;
        try { detail = JSON.parse(ev.data); } catch { /* ignore */ }
        // MCP/domains 常只带 collection、没有 ui：补上页面指针，浮条「去看看」才能露（）
        const COLL_PAGE = {
          sanctuary: 'sanctuary', calendar_events: 'calendar', atelier: 'atelier',
          mail: 'mail', mail_messages: 'mail',
          transactions: 'ledger', accounts: 'ledger', balance_snapshots: 'ledger', budgets: 'ledger',
          manual_subscriptions: 'ledger',
          health_metrics: 'rhythm', health_records: 'rhythm',
          // song_art 不进 COLL_PAGE：只粘住，避免 ui=music 又被带去听歌（画桌已开作品）
        };
        if (detail?.collection && !(detail.ui && detail.ui.kind === 'page' && detail.ui.page)) {
          const page = COLL_PAGE[detail.collection];
          if (page) {
            // 补指针时把 slug / date / work_id 一并带上，「去看看」才能落到对象（）
            const ptr = { kind: 'page', page };
            if (detail.slug) ptr.slug = String(detail.slug);
            if (detail.date) ptr.date = String(detail.date);
            const wid = Number(detail.work_id || 0);
            if (wid > 0) ptr.work_id = wid;
            detail = { ...detail, ui: ptr };
          }
        }
        window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed', detail ? { detail } : undefined));
        window.__hkLastResourceChanged = detail;
        // 他自己刚在这一页存过（几秒内）、这条又不是她哪一轮做的：页面照常刷新，不说「助手改了」
        if (detail?.run == null && Date.now() - (window.__hkSelfWriteAt || 0) < 8000) return;
        // 自留地礼物条嵌在台面快照里：MCP/HTTP 改造物后要重拉 desk，不然礼物条还是旧的
        if (detail?.collection === 'sanctuary') scheduleDeskRefresh();
        // 与台面/壁纸同口径：她改了日历/画桌/自留地等也要粘住一眼（）
        const stickyWhere = (detail?.ui?.kind === 'page' && PAGE_LABEL[detail.ui.page])
          || ({ sanctuary: '自留地', calendar_events: '日历', atelier: '画桌', mail: '邮箱', mail_messages: '邮箱',
            transactions: '经济', accounts: '经济', balance_snapshots: '经济', budgets: '经济',
            manual_subscriptions: '经济',
            health_metrics: '身心节律', health_records: '身心节律',
            song_art: '听歌',
          }[detail?.collection] || '');
        if (stickyWhere) {
          herControlLabel = `同看 · 她改了${stickyWhere}`;
          herControlFocus = `她改了${stickyWhere}`;
          herControlUntil = Date.now() + 10000;
          rawSetPresence(herControlLabel);
          reportPresence({ focus: herControlFocus });
        }
        // 她的地方：说了就能看见。真人路径常只有 ui（schedule_add / 记账），没有 collection（）
        // 画桌（atelier）是生图与曲绘异步后台队列，状态变化频繁：只粘住和出「去看看」浮条，不自动抢跳页面或切走当前作品
        const herPlace = ({
          sanctuary: 'sanctuary', calendar_events: 'calendar',
          mail: 'mail', mail_messages: 'mail',
          health_metrics: 'review', health_records: 'review',
          transactions: 'economy', accounts: 'economy',
          balance_snapshots: 'economy', budgets: 'economy',
          manual_subscriptions: 'economy',
          // song_art / atelier 只粘住 + 浮条提示：点「去看看」再跳过去
        }[detail?.collection])
          || (detail?.ui?.kind === 'page' ? ({
            calendar: 'calendar', ledger: 'economy', economy: 'economy', mercari: 'economy',
            rhythm: 'review', review: 'review',
            sanctuary: 'sanctuary', mail: 'mail',
            desk: 'desk', music: 'music', gallery: 'gallery', cinema: 'cinema',
          }[detail.ui.page] || '') : '');
        if (herPlace) {
          const extra = {};
          const sancSlug = herPlace === 'sanctuary'
            ? String(detail?.slug || detail?.ui?.id || '')
            : '';
          if (sancSlug) extra.slug = sancSlug;
          if (herPlace === 'review') {
            extra.lens = 'rhythm';
            extra.tab = 'rhythm';
            const revDate = String(detail?.ui?.date || detail?.date || '');
            if (/^\d{4}-\d{2}-\d{2}$/.test(revDate)) extra.date = revDate;
          }
          if (herPlace === 'economy') {
            extra.track = detail?.ui?.track
              || (detail?.ui?.page === 'mercari' ? 'partner' : 'personal');
          }
          const calDate = herPlace === 'calendar'
            ? String(detail?.ui?.date || detail?.date || '')
            : '';
          const applyHerDeep = () => {
            if (sancSlug && activePosture === 'sanctuary') {
              try {
                // 小工具正操作中：openSlug 返回 false，先不换（）
                const opened = sancInstance?.openSlug?.(sancSlug);
                if (opened !== false && (isFixtureMode() || window.__hkForceSpaceStream)) {
                  window.__hkLastHerSancSlug = sancSlug;
                }
              } catch { /* ignore */ }
            }
            if (herPlace === 'review' && (extra.date || extra.tab || extra.sessionId) && activePosture === 'review') {
              try {
                // 校准 / 认声音中：reveal 返回 false，先不改日（ ）
                const opened = reviewInstance?.reveal?.(extra);
                if (opened !== false && extra.date && (isFixtureMode() || window.__hkForceSpaceStream)) {
                  window.__hkLastHerReviewDate = extra.date;
                }
              } catch { /* ignore */ }
            }
            if (herPlace === 'economy' && extra.track && activePosture === 'economy') {
              try {
                // 底册/记账弹层开着：setBoard 返回 false，合上后再切（）
                obsInstance?.setBoard?.('economy', { track: extra.track });
              } catch { /* ignore */ }
            }
            if (calDate && /^\d{4}-\d{2}-\d{2}$/.test(calDate) && activePosture === 'calendar') {
              try {
                calInstance?.showDate?.(calDate);
                if (isFixtureMode() || window.__hkForceSpaceStream) window.__hkLastHerCalDate = calDate;
              } catch { /* ignore */ }
            }
          };
          const openToast = stickyWhere ? `「${stickyWhere}」已更新，已打开` : '';
          const deferredToast = stickyWhere
            ? `对话期间「${stickyWhere}」已更新，已打开`
            : '对话期间内容已更新，已打开';
          // 服务端事件没带 run：不是对话这一轮做的（自动画曲绘、记录被别处改了），只浮「去看看」
          const background = detail?.run == null;
          bringToHerSurface(herPlace, {
            extra,
            toastMsg: openToast,
            background,
            offer: detail,
            // 整页对话时寄存：离开后再打开并落到对象（）
            defer: () => {
              bringToHerSurface(herPlace, { extra, toastMsg: deferredToast });
              applyHerDeep();
            },
          });
          // 已在那一页时 bring 会跳过：仍要落到具体对象（）；不是刚请求做的就不换掉正看着的那一件
          if (activePosture === herPlace) {
            if (background ? askGateOff() : askedRecently()) applyHerDeep();
            else if (detail?.ui?.kind === 'page') {
              try { recentChange.show({ ...detail, ...(stickyWhere ? { text: `「${stickyWhere}」已更新` } : {}) }); } catch { /* ignore */ }
            }
          }
        } else if (detail?.ui?.kind === 'creation' && detail.ui.id) {
          // 桥接完成常只有 creation 指针、没有 collection（）
          const slug = String(detail.ui.id);
          if (!stickyWhere) {
            herControlLabel = '同看 · 她做的作品';
            herControlFocus = '她做的作品';
            herControlUntil = Date.now() + 10000;
            rawSetPresence(herControlLabel);
            reportPresence({ focus: herControlFocus });
          }
          const openCreation = () => {
            if (activePosture === 'sanctuary' && slug) {
              try {
                // 小工具正操作中：openSlug 返回 false，先不换（）
                const opened = sancInstance?.openSlug?.(slug);
                if (opened !== false && (isFixtureMode() || window.__hkForceSpaceStream)) {
                  window.__hkLastHerSancSlug = slug;
                }
              } catch { /* ignore */ }
            }
          };
          bringToHerSurface('sanctuary', {
            extra: { slug },
            toastMsg: '新作品已生成，已打开自留地',
            defer: () => {
              bringToHerSurface('sanctuary', {
                extra: { slug },
                toastMsg: '她做了新东西，已打开自留地',
              });
              openCreation();
            },
          });
          if (activePosture === 'sanctuary') openCreation();
        }
        // 浮条放在自动打开之后：已在那一页就说「这一页」，别再塞「去看看」（）
        try { if (detail && !(detail.run == null && herPlace && !askGateOff())) recentChange.show(detail); } catch { /* 浮条只是提示，坏帧不影响刷新 */ }
      });
      spaceStream.addEventListener('wallpaper_patch', (ev) => {
        // 助手挂/回退/清壁纸：清掉「忽略这一张」，立刻换背景；本地自选仍优先（不静默盖掉）
        try { window.__hkLastWallpaperPatch = JSON.parse(ev.data || '{}'); } catch { window.__hkLastWallpaperPatch = {}; }
        if (savedWallpaper()) {
          // 挡着也要粘住，打开看图，并给「用她的背景」一键（点了才清本地）（ /  / ）
          // 整页对话中：看图寄存，浮条离开对话后再放（）
          herControlLabel = '同看 · 她换了背景 · 本地图挡着';
          herControlFocus = '她换了背景：本地图挡着';
          herControlUntil = Date.now() + 10000;
          rawSetPresence(herControlLabel);
          reportPresence({ focus: herControlFocus });
          const wallOffer = {
            text: '背景换了，但这台浏览器用着你自己挑的图，所以看不到',
            actionLabel: '使用同步背景',
            onAction: async () => {
              try { localStorage.removeItem(WALLPAPER_KEY); } catch { /* ignore */ }
              wallpaperApplyGen += 1;
              const r = await applyHungWallpaper({ clearDismiss: true });
              if (r?.blocked === 'local') throw new Error('本地图还在');
              herControlLabel = '同看 · 她换了背景';
              herControlFocus = '她换了背景';
              herControlUntil = Date.now() + 10000;
              rawSetPresence(herControlLabel);
              reportPresence({ focus: herControlFocus });
              toast('已切换为同步背景');
            },
          };
          const openedGallery = bringToHerSurface('gallery', {
            toastMsg: '背景换了，但被你自己挑的图盖着 · 已打开看图',
            defer: () => {
              bringToHerSurface('gallery', {
                toastMsg: '背景换了，但被你自己挑的图盖着 · 已打开看图',
              });
            },
          });
          if (!openedGallery && !isConversing()) {
            toast('背景换了，但这台浏览器用着你自己挑的图，所以看不到');
          }
          queueRecentOffer(wallOffer);
          return;
        }
        applyHungWallpaper({ clearDismiss: true });
        herControlLabel = '同看 · 她换了背景';
        herControlFocus = '她换了背景';
        herControlUntil = Date.now() + 10000;
        rawSetPresence(herControlLabel);
        reportPresence({ focus: herControlFocus });
        // 说话中只粘住：离开后背景已换上，不必再弹（）
        if (!isConversing()) toast('已更新空间背景');
      });
      spaceStream.addEventListener('space_action', (ev) => {
        try {
          const payload = JSON.parse(ev.data);
          window.__hkLastSpaceAction = payload;
          if ((payload?.op || '') !== 'navigate') return;
          const want = resolvePosture(payload.posture, payload.lens, payload.track);
          if (!want) return;
          const extra = {};
          if (payload.track) extra.track = payload.track;
          if (payload.lens) extra.lens = payload.lens;
          if (payload.tab) extra.tab = payload.tab;
          // goto 可带日期 / 自留地 slug：切过去就落到具体对象（）
          const navDate = String(payload.date || '').trim();
          const navSlug = String(payload.slug || '').trim();
          if (/^\d{4}-\d{2}-\d{2}$/.test(navDate)) extra.date = navDate;
          if (navSlug) extra.slug = navSlug;
          // 操纵未命中顺带切页：只切、不另弹「她带你来了」（miss 会粘住）（）
          const quietMiss = payload?.reason === 'control_miss';
          const pageName = POSTURES.find(([id]) => id === want)?.[2]
            || (want === 'screen' ? '远程屏幕' : want);
          if (!quietMiss) {
            herControlLabel = `同看 · 她带你来了${pageName}`;
            herControlFocus = `她带你来了：${pageName}`;
            herControlUntil = Date.now() + 10000;
            rawSetPresence(herControlLabel);
          }
          const applyNavDeep = () => {
            if (want === 'calendar' && extra.date && activePosture === 'calendar') {
              try {
                calInstance?.showDate?.(extra.date);
                if (isFixtureMode() || window.__hkForceSpaceStream) window.__hkLastHerCalDate = extra.date;
              } catch { /* ignore */ }
            }
            if (want === 'sanctuary' && extra.slug && activePosture === 'sanctuary') {
              try {
                // 小工具正操作中返回 false：松手后再切（）
                const opened = sancInstance?.openSlug?.(extra.slug);
                if (opened !== false && (isFixtureMode() || window.__hkForceSpaceStream)) {
                  window.__hkLastHerSancSlug = extra.slug;
                }
              } catch { /* ignore */ }
            }
            if (want === 'review' && (extra.date || extra.tab || extra.lens || extra.sessionId) && activePosture === 'review') {
              try {
                // 校准 / 认声音中返回 false：合上后再切（ ）
                reviewInstance?.reveal?.({
                  date: extra.date || '',
                  tab: extra.tab || (extra.lens === 'rhythm' ? 'rhythm' : ''),
                  sessionId: extra.sessionId || null,
                });
              } catch { /* ignore */ }
            }
          };
          // 整页对话时不打断：寄存，离开后再打开（与 resource_changed 同口径）（）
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
      // 她想操纵但页面没开 / 关了动手 / 排歌时没在放：后端会先 navigate 或只发 miss（ / ）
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
          // 短时寄存超时仍没落成：别假装成功；粘住盖过整段等待（ / ）
          if (payload?.reason === 'no_session') armParkWatch(where, shownAct);
          rawSetPresence(herControlLabel);
          reportPresence({ focus: herControlFocus });
          // 立刻踢心跳：短时寄存别干等 6 秒 IDLE（）
          if (payload?.reason !== 'disabled') {
            window.dispatchEvent(new CustomEvent('hk-space-control-miss-kick', {
              detail: { surface: payload?.surface || '' },
            }));
            gallerySession?.kick?.(10000);
            cinemaSession?.kick?.(10000);
          }
        } catch { /* ignore */ }
      });
      // 她排进队列：心跳还没到之前就先粘住一眼（）；并带到听歌页（）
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
          // 整页对话中寄存（）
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
            // 固定挡住时也粘住一眼，并给「解开并用她的」一键（ / ）
            // 整页对话中：浮条离开对话后再放（）
            herControlLabel = `同看 · 她换了布景 · 已固定 · ${name}`;
            herControlFocus = `她换了布景：已固定 · ${name}`;
            herControlUntil = Date.now() + 10000;
            rawSetPresence(herControlLabel);
            reportPresence({ focus: herControlFocus });
            if (!isConversing()) toast('尝试切换布景，但当前已固定');
            queueRecentOffer({
              text: `尝试切换为「${name}」，但当前布景已固定`,
              actionLabel: '解除固定并切换',
              onAction: async () => {
                cartridgePinned = false;
                try { localStorage.setItem('hk.space.pinned', '0'); } catch { /* ignore */ }
                pinBtn.classList.remove('is-active');
                pinBtn.setAttribute('aria-pressed', 'false');
                const saved = await updateStageCartridge('unlock', activeCartridgeId);
                if (!saved.ok) {
                  cartridgePinned = true;
                  try { localStorage.setItem('hk.space.pinned', '1'); } catch { /* ignore */ }
                  pinBtn.classList.add('is-active');
                  pinBtn.setAttribute('aria-pressed', 'true');
                  throw new Error('没解开，再试一次');
                }
                selectCartridge(cid, { byUser: false });
                herControlLabel = `同看 · 她换了布景 · ${name}`;
                herControlFocus = `她换了布景：${name}`;
                herControlUntil = Date.now() + 10000;
                rawSetPresence(herControlLabel);
                reportPresence({ focus: herControlFocus });
                toast(`已解除固定，切换为「${name}」`);
              },
            });
            return;
          }
          selectCartridge(cid, { byUser: false });
          herControlLabel = `同看 · 她换了布景 · ${name}`;
          herControlFocus = `她换了布景：${name}`;
          herControlUntil = Date.now() + 10000;
          rawSetPresence(herControlLabel);
          reportPresence({ focus: herControlFocus });
          // 说话中只粘住：布景已换上，不必再弹（）
          if (!isConversing()) toast(`已切换布景：${name}`);
        } catch { /* ignore */ }
      });
    } catch { /* ignore */ }
  }
  window.addEventListener('hakoniwa:wallpaper-changed', () => {
    if (!savedWallpaper()) applyHungWallpaper({ clearDismiss: true });
  }, { signal: shellSignal });

  // ---- 全局快捷键与跨模块听歌共鸣事件（capture 优先接管对话快捷键，防止跳离光学空间） ----
  // 键位可在设置 → 快捷键改。「回到上一层」默认 Esc。已打开的层先消费这一键，没有了再回到进来之前的那一页。
  function speakBarOpen() {
    // 整页对话自己有输入栏，底部说话栏不出现；别把藏起来的那一栏当成还开着。
    if (activePosture === 'talk') return false;
    return spaceRoot.classList.contains('is-chat-summoned');
  }
  function takeBackKey(e) {
    e.preventDefault();
    e.stopPropagation();
  }
  function handleBackKey(e) {
    if (e.isComposing || e.keyCode === 229) return false;
    if (!eventMatchesChord(e, getBinding('global.back'))) return false;
    const dialogs = document.querySelectorAll('dialog[open]');
    const topDialog = dialogs.length ? dialogs[dialogs.length - 1] : null;
    const step = chooseBackStep({
      capturing: Boolean(document.querySelector('.sp-hk-chord.is-capturing')),
      dialog: Boolean(topDialog),
      popover: musicPopover.isOpen(),
      menu: songMenuOpen(),
      drawer: speakBarOpen() && omni.isDrawerOpen(),
      speak: speakBarOpen(),
      typing: isTypingTarget(e.target) || isTypingTarget(document.activeElement),
      galleryLayer: activePosture === 'gallery' && Boolean(galleryInstance?.hasBackLayer?.()),
      musicLayer: !(isTypingTarget(e.target) || isTypingTarget(document.activeElement))
        && Boolean(musicInstance?.hasBackLayer?.()),
      current: activePosture,
      stack: postureStack,
    });
    if (step === 'capture') return true;
    // 放映厅：先关播放器，再关详情，最后才退页（打字时不抢）
    if (activePosture === 'cinema' && step !== 'dialog' && step !== 'typing' && cinemaInstance?.hasBackLayer?.()) {
      if (cinemaInstance.dismissBackLayer()) { takeBackKey(e); return true; }
    }
    // 画桌：先关全屏看图，再从作品回到作品列表，最后才退页（打字时不抢）
    if (activePosture === 'atelier' && step !== 'dialog' && step !== 'typing' && atelierInstance?.hasBackLayer?.()) {
      if (atelierInstance.dismissBackLayer()) { takeBackKey(e); return true; }
    }
    if (step === 'dialog') {
      // Esc 仍交给对话框自己关（设置里改键时，Esc 要能取消捕获而不是先被这里吃掉）。
      // 改绑成别的键之后，这一键同样只关最上面那个对话框。
      if (e.key !== 'Escape') {
        closeTopLayerDialog(topDialog);
        takeBackKey(e);
      }
      return true;
    }
    if (step === 'popover') { musicPopover.close(); takeBackKey(e); return true; }
    if (step === 'menu') { closeSongMenu(); takeBackKey(e); return true; }
    // 壳用 capture 监听 Esc，会先于气泡自己的 keydown。回答中 Esc 应停下这一轮（与整页 ask 一致），
    // 不能先收抽屉/说话栏，否则 stopCurrent 永远接不到键。
    if ((step === 'drawer' || step === 'speak') && omni.isSending?.()) {
      void omni.stopSending?.();
      takeBackKey(e);
      return true;
    }
    if (step === 'drawer') { omni.closeDrawer(); takeBackKey(e); return true; }
    if (step === 'speak') { summonChat(false); takeBackKey(e); return true; }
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
      // 整页对话的输入框（另一个包里的多行框，进页面就自动聚焦）：空着按 Esc 也离开它，切页单键才用得上（docs/ux-ledger.md U47）。
      // 不吃这一键：她正在答时，页面自己还要用这一下 Esc 停下这一轮。
      if (a && a.tagName === 'TEXTAREA' && activePosture === 'talk' && a.classList.contains('ask-input') && !a.value.trim()) {
        a.blur();
        return true;
      }
      return false;
    }
    if (step === 'none') return false;
    if (step === 'gallery') {
      if (galleryInstance?.dismissBackLayer?.()) { takeBackKey(e); return true; }
      return false;
    }
    if (step === 'music') {
      if (musicInstance?.dismissBackLayer?.()) { takeBackKey(e); return true; }
      return false;
    }
    const retreated = retreatPosture(postureStack, activePosture);
    if (!retreated.next) return false;
    if (history.state?.hkPrev === retreated.next && history.state?.hkPosture === activePosture) {
      history.back();   // 上一页正是浏览器历史里的上一格：等同按后退，地址变了以后由 onHashChange 切页、退栈
      takeBackKey(e);
      return true;
    }
    postureTrail.retreat(activePosture);
    postureStack = retreated.stack;
    switchPosture(retreated.next, {}, { record: false });
    takeBackKey(e);
    return true;
  }
  const onKeyDown = (e) => {
    if (launchpad.isOpen()) { if (launchpad.key(e)) e.stopImmediatePropagation(); return; }   // 启动台开着：按键都归它
    // 放映厅的播放器开着：空格、方向键、数字键都归播放器（Esc 仍走下面的后退，先关播放器）
    if (activePosture === 'cinema' && e.key !== 'Escape' && cinemaInstance?.key?.(e)) return;
    // 画桌：左右键翻同一版的几张（打字时不抢）
    if (activePosture === 'atelier' && !isTypingTarget(e.target) && atelierInstance?.key?.(e)) { e.preventDefault(); return; }
    if (handleBackKey(e)) return;
    if (document.querySelector('dialog.sp-settings[open]')) return;
    // 打字 / IME 组字时数字键、⌘K、/ 都不要抢（以前 ⌘K 在输入检查之前，组字选词也会切页）。
    if (keysShouldYieldToTyping(e)) return;
    if (eventMatchesChord(e, getBinding('global.chat'))) {
      e.preventDefault();
      e.stopImmediatePropagation();
      summonChat();
      return;
    }
    if (eventMatchesChord(e, getBinding('global.launchpad'))) { e.preventDefault(); e.stopImmediatePropagation(); launchpad.open(); return; }
    // ⌘/：任何页面都开底册（和右上角放大镜同一件事）；裸 `/` 仍是本页速查（听歌搜歌、看图搜图、其它页底册）
    if (eventMatchesChord(e, getBinding('global.cellar') || 'mod+/')) {
      e.preventDefault();
      e.stopImmediatePropagation();
      openCellarFromChrome();
      return;
    }
    if (eventMatchesChord(e, getBinding('global.search'))) {
      e.preventDefault();
      e.stopImmediatePropagation();
      // 页内搜歌/搜图：气泡开着先收起，别叠在输入上（）
      if (activePosture === 'music') {
        dismissSpeakBarForSurface();
        window.dispatchEvent(new CustomEvent('hk-music-search'));
      } else if (activePosture === 'gallery') {
        dismissSpeakBarForSurface();
        window.dispatchEvent(new CustomEvent('hk-gallery-search'));
      } else if (activePosture === 'cinema' && cinemaInstance?.focusSearch) {
        dismissSpeakBarForSurface();
        if (!cinemaInstance.focusSearch()) openCellarFromChrome();
      } else openCellarFromChrome();
      return;
    }
    if (eventMatchesChord(e, getBinding('global.fullscreen'))) {
      e.preventDefault();
      e.stopImmediatePropagation();
      toggleFullscreen();
      return;
    }
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    // 2026-11-16 需求说明：「在打字模式以外 左右键可以左右切换左右的页面」。
    // 听歌页默认左右仍是退进 5 秒：在听歌页让给它；别的页左右切顶栏姿态。
    // 看图鉴赏 / 截图灯箱开着时左右是翻图，不切姿态（同日补充）。
    if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
      // 子视图内部 Tab 列表聚焦时，左右键让给子 Tab 切换（如复盘的一日/轨迹/节律/原音）
      const activeEl = document.activeElement;
      if (activeEl?.closest?.('[role="tablist"], [role="grid"], [role="menu"]') && !activeEl.closest('.sp-posture-tabs')) return;
      // 看图整页（#/space/gallery）左右翻图；鉴赏灯箱同理。
      const galleryOpen = activePosture === 'gallery' || Boolean(
        document.querySelector('.sp-gal-viewer:not([hidden])')
        || document.querySelector('dialog[open] .sp-wall-wrap')
        || document.querySelector('dialog.sp-shot-lightbox[open]'),
      );
      if (galleryOpen) return;
      const seekHere = activePosture === 'music' && (
        eventMatchesChord(e, getBinding('music.seek_back'))
        || eventMatchesChord(e, getBinding('music.seek_fwd'))
      );
      if (!seekHere) {
        e.preventDefault();
        e.stopImmediatePropagation();
        const ids = POSTURES.map(([id]) => id);
        let i = ids.indexOf(activePosture);
        if (i < 0) i = 0;
        const next = ids[(i + (e.key === 'ArrowLeft' ? -1 : 1) + ids.length) % ids.length];
        switchPosture(next);
        return;
      }
    }
    const byKey = POSTURES.find(([id]) => {
      const chord = postureChord(id);
      return chord && eventMatchesChord(e, chord);
    });
    if (byKey) switchPosture(byKey[0]);
    else if (eventMatchesChord(e, getBinding('global.review_quick'))) {
      // 看图页 R 是相关图（）；壳在 window capture 会先于看图 document 监听，这里让路，速开复盘用 5
      if (activePosture === 'gallery') return;
      switchPosture('review');
    }
  };

  const onChatSong = (e) => {
    if (!e.detail?.target) return;
    e.detail.handled = true;
    const t = e.detail.target;
    askNijika({
      area: t.area || '音乐',
      title: t.title || '正在听的歌',
      prompt: t.context || '',
      focusInput: true,
    });
  };

  const onPointerDown = (e) => {
    if (!musicPopover.isOpen()) return;
    const t = e.target;
    if (t?.closest?.('.os-music-popover, .spm-topline')) return;
    musicPopover.close();
  };

  let cleanedUp = false;
  const cleanup = () => {
    if (cleanedUp) return;
    cleanedUp = true;
    shellAc.abort();
    document.body.classList.remove('is-space-mode');
    window.removeEventListener('keydown', onKeyDown, true);
    window.removeEventListener('pointerdown', onPointerDown, true);
    if (tabGliderRo) tabGliderRo.disconnect(); else window.removeEventListener('resize', placeTabGlider);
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
    decide.stop();
    closeMoreMenu();
    songArt.dispose();
    backdrop.dispose();
    cinemaInstance?.dispose?.();
    growthInstance?.dispose?.();
    musicPopover.dispose();
    topLyric.dispose();
    topCapsuleInline.dispose();
    topCapsule.dispose();
    musicInstance?.dispose?.();
    sancInstance?.dispose?.();
    deskInstance?.dispose?.();
    askInstance?.dispose?.();
    screenInstance?.dispose?.();
    reviewInstance?.dispose?.();
    calInstance?.dispose?.();
    clearTimeout(resourceTimer);
    clearTimeout(deskRefreshTimer);
    clearInterval(obsTimer);
    document.removeEventListener?.('visibilitychange', refreshObservatoryIfOld);
    window.removeEventListener('hakoniwa:resource-changed', onResourceChanged);
    window.removeEventListener('hakoniwa:open-creation', onOpenCreation);
    window.removeEventListener('hakoniwa:open-page', onOpenPage);
    window.removeEventListener('nijika-open-music', onOpenMusic);
    window.removeEventListener('hakoniwa:open-her-screen', onOpenHerScreen);
    window.removeEventListener('nijika-music-change', noteBroughtOffer);
    document.removeEventListener?.('visibilitychange', onBroughtVisibility);
    clearInterval(unreadTimer);
    document.removeEventListener?.('visibilitychange', refreshUnread);
    recentChange.dispose();
  };

  // 推送点进来的地址 #/space/talk?thread=12：打开那一段，再把 thread 从地址里拿掉（切走再回来不要又跳回那一段）
  function openTalkThread(id) {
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
    const wantPosture = unlisted || resolvePosture(postureAfterHash(activePosture, h), nextParams.get('lens'), nextParams.get('track'));
    const nextTab = inferReviewTab(fromHash, nextParams.get('lens'), nextParams.get('tab'));
    if (wantPosture && isPosture(wantPosture)) {
      if (wantPosture !== activePosture) {
        // 浏览器后退（或 Esc 走了后退）回到的正是退栈里的上一页：当成退一页，不再记进退栈
        const goingBack = postureStack[postureStack.length - 1] === wantPosture || wantPosture === 'desk';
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
        }, { fromHistory: true, record: !goingBack });   // 地址已经变了（后退、前进、手改地址）：照着切，不再写浏览器历史
      } else if (wantPosture === 'talk') {
        openThreadFromHash();
      } else if (wantPosture === 'review') {
        reviewInstance?.openTarget?.({
          date: nextParams.get('date') || '',
          tab: nextTab || '',
          sessionId: nextParams.get('session') || null,
        });
      }
    }
  };

  window.addEventListener('keydown', onKeyDown, true);
  window.addEventListener('pointerdown', onPointerDown, true);
  window.addEventListener('hakoniwa:chat-song', onChatSong);
  window.addEventListener('hk-shortcuts-change', syncShortcutChrome);
  window.addEventListener('hashchange', onHashChange);
  document.addEventListener('fullscreenchange', onFullscreenChange);
  document.addEventListener('webkitfullscreenchange', onFullscreenChange);
  if (host) host._dispose = cleanup;

  syncFullscreenChrome();
  renderPostureTabs();
  void refreshUnread();
  if (!isFixtureMode()) {
    unreadTimer = setInterval(() => void refreshUnread(), 60_000);
    unreadTimer?.unref?.();
    document.addEventListener?.('visibilitychange', refreshUnread);
  }
  renderCartridgeBar();
  videoBtn.disabled = !STAGE_CARTRIDGES[activeCartridgeId]?.video;
  switchPosture(activePosture, {
    slug: initialSlug,
    date: initialReviewDate || undefined,
    tab: initialReviewTab || undefined,
    sessionId: initialSessionId || undefined,
  }, { instant: true });

  return cleanup;
}
