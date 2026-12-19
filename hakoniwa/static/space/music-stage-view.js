// 姿态三：「画室听歌」（music-stage-view.js）。2026-11-12 重做成能一直待着用的音乐软件，两种待法，切换不打断播放：
// - 清爽（原来的界面，保留）：歌词印在画上，左下角唱机舱，右半屏留给画。
// - 曲库：左栏导航 + 中间内容 + 底部播放条。
// 右栏（歌词 / 接下来 / 虹夏）两种待法都能开。进来时回到上次待的那一种，第一次是清爽。
// 播放内核、接歌、提议都是全桌面唯一的那一套（views/os-music.js），这里只管画和点。设计稿：nenrin 仓库「箱庭-音乐系统设计-20261112.md」。

import { api, el, post, toast } from '../lib.js';
import { musicPlayer, musicSegment, musicAuto, musicRadio, coverUrl } from '../views/os-music.js';
import { buildOffer } from '../views/nijika-offer.js';
import { isFixtureMode } from './space-api.js';
import { songTalkContext } from './space-stay.js';
import { getBinding, eventMatchesChord } from './space-shortcuts.js';
import { playShortcutSfx } from './space-sfx.js';
import { keysShouldYieldToTyping } from './space-back.js';
import { iconBtn, chip, createControls, createLyrics, createRightPane, openSleepMenu, openSongMenu, closeSongMenu, songMenuOpen, songMenuHoldingDraft, coverTint, goSongAlbum, hasSongAlbum } from './music-parts.js';
import { openArtIdeaMenu, openSongArtMenu } from './music-art-popover.js';
import { createArtIdeaSession } from './music-art-ideas.js';
import { createArtSettings } from './music-art-intent.js';
import { createStoryPlayer } from './music-art-story.js';
import { createMusicImmersion } from './music-immersion.js';
import { createLibrary } from './music-library.js';
import { createMv } from './music-mv.js';
import { openSongArtLightbox, closeSongArtLightbox } from './music-art-lightbox.js';
import { closeSongArtGalleryViewer } from './music-art-gallery.js';
import {
  applySongArtPrefs, songArtPrefs, subscribeSongArt, songArtState, songArtMeta, songArtImages, songArtQueue, subscribeSongArtState,
  toggleSongArt, hideSongArt, rateSongArt, saveSongArtTasteTags, fetchSongArtTasteDna, saveSongArtTasteDna, analyzeSongArtTasteDna,
  fetchSongArtPresets, mutateSongArtPresets,
  repairSongArtImage, setSongArtCover, selectSongArt, cancelSongArtQueueItem,
  loadSongArtImages, loadSongArtDeck, saveSongArtDeck, searchSongArtDeck,
  batchDrawSongArt, songArtDrawSize, suspendSongArt, parkSongArt, unparkSongArt, cycleSongArt,
  resolveSongArtOrientation, enterSongArtStoryFrame, leaveSongArtStoryFrame,
  STYLE_CATALOG, LEGACY_STYLE_LABELS,
} from './music-song-art.js';

import { ensureCss } from './space-loader.js';

function ensureIdeaStyles() {
  return ensureCss('/static/space/space-music-ideas.css', { marker: 'data-hk-music-ideas-css', required: true })
    .then(() => true)
    .catch(() => false);
}

const MODE_KEY = 'hk.space.music.mode';
const readMode = () => { try { return localStorage.getItem(MODE_KEY) === 'library' ? 'library' : 'clean'; } catch { return 'clean'; } };

export function createMusicStageView({ onAskNijika, onPresenceChange }) {
  let mode = readMode();
  let lastSongId = '__unset__';
  let lastError = '';
  let tintFor = '';
  const drawIdea = createArtIdeaSession();

  const root = el('section', { class: 'sp-posture sp-music-posture spm-root', 'aria-label': '画室听歌', 'data-mode': mode });
  const spaceRoot = () => root.closest('.hk-space-root');

  const askAbout = (song, extra = {}) => onAskNijika && song && onAskNijika({ ...songTalkContext(song, extra), ...extra });

  // 虹夏的话：同一时间只挂一条，两种待法各有一个放它的位置
  const offerNode = buildOffer({
    can: (action) => musicAuto.can(action),
    act: (action, arg) => musicAuto.act(action, arg),
    restore: () => musicAuto.restore(),
    mute: () => musicAuto.mute(),
    onChat: () => askAbout(musicPlayer.current()),
    slotOwner: 'space-music-offer',
    slotPriority: 2,
  });
  const offerHostClean = el('div', { class: 'spm-offer-host-clean' });
  const offerHostLib = el('div', { class: 'spm-offer-host' });

  const right = createRightPane({
    onAskNijika,
    navigate: (view, arg) => { setMode('library'); library.navigate(view, arg); },
    onChange: () => paintToggles(),
  });
  // 浏览器的后退（鼠标侧键、触控板左滑也是它）：曲库里每往里翻一页、从清爽界面进曲库，都记一步；后退就退一步。
  // 地址不变，只多一条历史记录，路由不受影响。
  // hist 记着我们加的每一条历史是什么：'mode' = 从清爽界面进了曲库，'page' = 曲库里往里翻了一页。
  const hist = [];
  let ignorePop = false;
  const pushHist = (kind) => { try { history.pushState({ hkMusic: hist.length + 1 }, ''); hist.push(kind); } catch { /* 记不了历史就算了，页面上的返回照样能用 */ } };
  const dropHist = () => { if (hist.length) { const n = hist.length; hist.length = 0; ignorePop = true; try { history.go(-n); } catch { ignorePop = false; } } };
  const library = createLibrary({
    onAskNijika, offerHost: offerHostLib, openQueue: () => right.show('queue'),
    onToClean: () => setMode('clean'),
    onPush: () => pushHist('page'),
    onBack: (go) => { if (hist[hist.length - 1] === 'page') history.back(); else go(); },
  });
  /** 去曲库里的某一页（专辑、歌手…）。在清爽界面里点的也先切过去。 */
  const goLib = (view, arg) => { if (mode !== 'library') setMode('library'); library.navigate(view, arg, { user: true }); };
  const menuCtx = () => ({ ...library.menuContext(), navigate: goLib });
  // 正在放的这首的「…」：网上的歌多给「加入曲库」（入了库才能加进歌单），和搜索结果那一行的菜单一样（docs/ux-ledger.md U09）
  const nowMenuCtx = (s) => ({ ...menuCtx(), extra: library.trackExtras?.(s) || [], showSegment: true });
  let lastSegmentMark = null;
  const segmentTime = (seconds) => {
    const tenth = Math.floor(seconds * 10);
    return `${Math.floor(tenth / 600)}:${String(Math.floor(tenth / 10) % 60).padStart(2, '0')}.${tenth % 10}`;
  };
  const syncSegmentIndicator = () => {
    const st = mv.isOpen() ? null : musicSegment.state;
    const d = st ? musicPlayer.duration() : 0;
    const key = st && Number.isFinite(d) && d > 0 ? `${st.a}|${st.b}|${d}` : '';
    if (key === lastSegmentMark) return;
    lastSegmentMark = key;
    const active = Boolean(key && st.b != null);
    songMenu.classList.toggle('is-active', active);
    songMenu.title = active ? '片段循环已开启，更多操作' : '更多操作';
    songMenu.setAttribute('aria-label', songMenu.title);
    const dot = (t) => `${Math.min(100, Math.max(0, t / d * 100))}%`;
    const description = !key ? null : active ? `循环片段 ${segmentTime(st.a)} 至 ${segmentTime(st.b)}`
      : `已设片段起点 ${segmentTime(st.a)}，还没设终点`;
    const { seek } = pod;
    if (!key) {
      seek.removeAttribute('data-loop');
      seek.removeAttribute('aria-description');
      seek.style.removeProperty('--spm-loop-a');
      seek.style.removeProperty('--spm-loop-b');
      return;
    }
    seek.dataset.loop = active ? 'range' : 'point';
    seek.setAttribute('aria-description', description);
    seek.style.setProperty('--spm-loop-a', dot(st.a));
    if (active) seek.style.setProperty('--spm-loop-b', dot(st.b));
    else seek.style.removeProperty('--spm-loop-b');
  };
  const songMenu = iconBtn('more', '更多操作', (e) => {
    const song = musicPlayer.current();
    if (!song) return;
    const anchor = e.currentTarget;
    const ctx = nowMenuCtx(song);
    if (matchMedia('(max-width: 720px)').matches) {
      ctx.extra = [
        ...(!pod.sleep.classList.contains('is-active') ? [['moon', pod.sleep.getAttribute('aria-label'), () => openSleepMenu(anchor)]] : []),
        ...(!pod.volIcon.classList.contains('is-muted') ? [['volume', pod.volIcon.getAttribute('aria-label'), () => pod.volIcon.click()]] : []),
        ...ctx.extra,
      ];
    }
    openSongMenu(anchor, song, ctx);
  }, 'spm-pod-more');
  /** 让一段字、一张图能点：鼠标和回车都行。 */
  const linkish = (node, label, run) => {
    node.classList.add('spm-linkish');
    node.setAttribute('role', 'button'); node.setAttribute('tabindex', '0'); node.title = label;
    node.addEventListener('click', run);
    node.addEventListener('keydown', (e) => { if (e.key === 'Enter') run(); });
    return node;
  };
  const toAlbum = () => { const s = musicPlayer.current(); if (s) goSongAlbum(s, goLib); };

  // ---------- MV（2026-11-16）：这首有 MV 时唱机舱里出「MV」，点了在这一页放，声音换成 MV 的 ----------
  const storyPlayer = createStoryPlayer({
    resolveOrient: () => resolveSongArtOrientation(),
    onShowFrame: (url) => enterSongArtStoryFrame(url),
    onExitStory: () => leaveSongArtStoryFrame(),
    onSeek: (sec) => { if (musicPlayer.has()) musicPlayer.command('seek', { seconds: Math.max(0, sec) }); },
    onStoriesChanged: () => paintArtButtons(),
    onSuggestIdeaNote: (scene, mode) => {
      const song = musicPlayer.current();
      if (!song?.id) return '';
      const prefs = songArtPrefs();
      const { currentLyric, lyricLines } = readStageLyrics();
      const idea = drawIdea({
        mode: mode === 'redraw' ? 'lyric' : 'encounter',
        songId: song.id,
        catalog: prefs.castCatalog,
        styles: STYLE_CATALOG,
        carry: prefs.cast,
        currentLyric: scene?.summary || currentLyric,
        lyricLines,
      });
      if (!idea) return '';
      const roleNames = (idea.roles || []).map((r) => r.name).join('×');
      const head = roleNames ? `【${idea.style[1]} · ${roleNames}】` : `【${idea.style[1]}】`;
      return `${head}${idea.name}：${idea.note}`;
    },
  });
  const mv = createMv({
    onOpenChange: (on) => {
      if (on && mode === 'library') setMode('clean');
      storyPlayer.setMvOpen(on);
      // 右边那块给视频：收起曲绘免得撞画面。「留作桌面」开着时只是先收到幕后，关了 MV 再盖回去
      if (on) { right.close(); if (songArtPrefs().keep) parkSongArt(); else suspendSongArt(); }
      else if (songArtPrefs().keep) unparkSongArt();
      root.toggleAttribute('data-mv', on);
      syncSegmentIndicator();
      const sr = spaceRoot();
      if (!sr) return;
      window.dispatchEvent(new CustomEvent('hakoniwa:veil-will-change'));      // 同一套暗纱，看 MV 时压得更暗
      sr.toggleAttribute('data-music-mv', on);
      window.dispatchEvent(new CustomEvent('hakoniwa:veil-did-change'));
      immersion?.syncChrome();
    },
    onTick: () => { if (mv.isOpen()) syncAll(); },     // MV 开着时音频不走，唱机舱和歌词跟着 MV 的进度
  });
  // ---------- 清爽：歌词 + 唱机舱 + 沉浸舞台 ----------
  let immersion = null;
  const stageLyrics = createLyrics({
    anchor: 0.36,
    onStateChange: (st) => immersion?.syncLyricsState(st),
    onFrame: (fr) => immersion?.syncLyricsFrame(fr),
  });      // 歌词行上的「聊这句」拿掉了（用户 2026-11-12）；想聊就叫出对话栏说
  const pod = createControls({ onPlayEmpty: () => musicRadio.start('personal'), onOpenRadio: () => goLib('radio', null), navigate: goLib });
  pod.seek.classList.add('sp-seek-range');
  pod.sleep.classList.add('spm-sleep');
  const podQueueChip = chip('播放列表', 'queue', () => right.toggle('queue'), 'spm-act-queue');
  const podLayoutChip = chip('版式', 'stageLayout', () => {
    if (!immersion) return;
    playShortcutSfx('tap');
    if (mode === 'library') setMode('clean');
    const next = immersion.cycleLayout();
    toast(`舞台版式：${next.label}`);
  }, 'spm-act-layout');
  const artCapsules = [];
  const artButtons = [];
  const artPrevButtons = [];
  const artPosButtons = [];
  const artNextButtons = [];
  const artQueueButtons = [];
  let lastArtChrome = '';
  function paintArtButtons() {
    const st = songArtState();
    const meta = songArtMeta();
    const storyOn = storyPlayer.isActive();
    const curStories = storyPlayer.stories();
    const busyText = meta.stage === 'queued' ? '画着…' : meta.stage === 'storyboarding' ? '构思…' : '画着…';
    const qCount = Number(meta.queueCount || meta.pendingCount) || 0;
    const effTotal = Math.max(Number(meta.count) || 0, meta.shown && meta.imageId ? 1 : 0);
    const canPreview = Boolean(meta.shown && effTotal >= 1);
    const canCycle = Boolean(meta.shown && effTotal >= 2);
    const cachedN = Number(meta.cachedCount) || 0;
    const stageOn = Boolean(meta.shown) || storyOn;
    const curPos = Math.min(effTotal, Math.max(1, (Number(meta.index) || 0) + 1));
    // Keep live drawer subscriptions independent; the playback chrome only paints what it actually shows.
    const chrome = [st, storyOn, curStories.length, busyText, qCount, effTotal,
      canPreview, cachedN, stageOn, curPos, artCapsules.length].join('|');
    if (chrome === lastArtChrome) return;
    lastArtChrome = chrome;
    for (const cap of artCapsules) {
      cap.classList.toggle('is-shown', stageOn);
      cap.classList.toggle('is-busy', st === 'busy' || qCount > 0);
    }
    for (const b of artButtons) {
      b.classList.toggle('is-active', st === 'shown' || storyOn);
      b.classList.toggle('is-compact', canPreview && st !== 'busy' && !storyOn);
      b.setAttribute('aria-pressed', String(st === 'shown' || storyOn));
      // 舞台已铺着曲绘（含跨歌暂留）时，右边已有「画」按钮可直接画本曲；隐藏开关避免切歌瞬间弹出/收起造成底部按钮左右跳动
      b.hidden = canPreview && st !== 'busy' && !storyOn;
      b.setAttribute('aria-busy', String(st === 'busy'));
      b.disabled = st === 'busy';
      const label = b.lastElementChild;
      if (label) {
        if (st === 'busy') {
          label.textContent = busyText;
          label.hidden = false;
        } else if (storyOn) {
          label.textContent = '故事';
          label.hidden = false;
        } else if (canPreview) {
          label.textContent = '曲绘';
          label.hidden = true;
        } else if (st !== 'shown' && cachedN > 0) {
          label.textContent = `曲绘 · ${cachedN}`;
          label.hidden = false;
        } else if (st !== 'shown' && curStories.length > 0) {
          label.textContent = `故事 · ${curStories.length}`;
          label.hidden = false;
        } else {
          label.textContent = '曲绘';
          label.hidden = false;
        }
      }
      b.title = storyOn
        ? '退出连续故事模式'
        : st === 'shown'
          ? '收起曲绘，回到原来的壁纸'
          : (cachedN > 0 ? `铺开本曲已画好的 ${cachedN} 张曲绘` : curStories.length > 0 ? `播放本曲已有的 ${curStories.length} 部连续故事` : '给这首歌画一张曲绘铺作背景');
    }
    for (const qb of artQueueButtons) {
      qb.hidden = qCount <= 0;
      if (qCount > 0) {
        const num = qb.querySelector('.num');
        if (num) num.textContent = `队列 ${qCount}`;
        qb.title = `有 ${qCount} 张曲绘正在生成（点开查看队列或追加新单）`;
      }
    }
    for (const pb of artPrevButtons) pb.hidden = !canCycle;
    for (const nb of artNextButtons) nb.hidden = !canCycle;
    for (const posb of artPosButtons) {
      posb.hidden = !canPreview;
      if (canPreview) {
        posb.textContent = `${curPos}/${effTotal}`;
        posb.title = `第 ${curPos}/${effTotal} 张，点开挑图和打分${effTotal >= 2 ? '（键盘 , 上一张 / . 下一张）' : ''}`;
      }
    }
    immersion?.syncChrome();
  }
  const artSettings = createArtSettings({
    read: songArtPrefs,
    apply: applySongArtPrefs,
    persist: (body) => post('/api/music/song-art/settings', body),
    onError: (keys) => toast(keys.some(key => ['subject', 'cast', 'castCount', 'castFavorites'].includes(key))
      ? '选角没存上，再点一次试试' : '没存上，再点一次试试', 'error'),
  });
  const saveArt = artSettings.save;
  const saveCast = artSettings.save;
  const makeArt = () => {
    const b = chip('曲绘', 'sparkles', async () => {
      if (storyPlayer.isActive()) { storyPlayer.stop(); paintArtButtons(); return; }
      const meta = songArtMeta();
      const stories = storyPlayer.stories();
      if (!meta.shown && !(Number(meta.cachedCount) > 0) && stories.length > 0) {
        storyPlayer.playStory(stories[0]);
        paintArtButtons();
        return;
      }
      const { snapshot, ready } = artSettings.capture();
      const out = await toggleSongArt({ intent: snapshot, ready, size: songArtDrawSize() });
      if (out && out.ok === false && out.error) toast(out.error, 'error');
    }, 'spm-song-art');
    b.setAttribute('aria-label', '曲绘背景');
    artButtons.push(b);
    return b;
  };
  const doSetArtCover = async (iid, targetSongId = '') => {
    const out = await setSongArtCover(iid, targetSongId);
    if (out && out.ok === false && out.error) toast(out.error, 'error');
    else if (out && out.ok) toast(out.cover_image_id ? '已设为这首歌的默认主封面' : '已取消主封面锁定');
    return out;
  };
  let lastArtSettingsAnchor = null;
  let forceNextMenuTab = '';
  const doOpenArtLightbox = (targetSong = null, archived = false) => {
    const s = targetSong || musicPlayer.current();
    if (!s?.id) return;
    openSongArtLightbox({
      song: s, archived,
      onRedrawMore: () => {
        if (lastArtSettingsAnchor?.isConnected) {
          forceNextMenuTab = 'create';
          lastArtSettingsAnchor.click();
        }
      },
    });
  };
  const makeArtPrev = () => {
    const b = iconBtn('chevronLeft', '上一张曲绘（, 键）', async () => {
      const out = await cycleSongArt(-1);
      if (out && out.ok === false && out.error) toast(out.error, 'error');
    }, 'spm-song-art-prev');
    b.hidden = true;
    artPrevButtons.push(b);
    return b;
  };
  const makeArtPos = () => {
    const b = el('button', {
      type: 'button',
      class: 'sp-chip-btn spm-song-art-pos num',
      hidden: true,
      onclick: (e) => openSee(e.currentTarget),
    }, '1/1');
    artPosButtons.push(b);
    return b;
  };
  const makeArtNext = () => {
    const b = iconBtn('chevronRight', '下一张曲绘（. 键）', async () => {
      const out = await cycleSongArt(1);
      if (out && out.ok === false && out.error) toast(out.error, 'error');
    }, 'spm-song-art-next');
    b.hidden = true;
    artNextButtons.push(b);
    return b;
  };
  const makeArtQueueBadge = (openDrawerFn) => {
    const b = el('button', {
      type: 'button',
      class: 'sp-chip-btn spm-song-art-qbadge',
      hidden: true,
      onclick: (e) => openDrawerFn(e),
    }, el('span', { class: 'spm-q-dot', 'aria-hidden': 'true' }), el('span', { class: 'num' }, '队列 1'));
    artQueueButtons.push(b);
    return b;
  };
  const readStageLyrics = () => {
    const rootEl = stageLyrics?.root;
    if (!rootEl) return { currentLyric: '', lyricLines: [] };
    const textOf = (row) => (row?.querySelector('.sp-lyric-main')?.textContent || row?.textContent || '').replace(/\s+/g, ' ').trim();
    const curRow = rootEl.querySelector('.sp-lyric-row.is-current');
    const currentLyric = curRow ? textOf(curRow) : '';
    const lyricLines = [...rootEl.querySelectorAll('.sp-lyric-row')].map(textOf).filter(Boolean).slice(0, 60);
    return { currentLyric, lyricLines };
  };
  const openIdeasForAnchor = async (anchor, source = null) => {
    const song = musicPlayer.current();
    if (!song?.id) { toast('先放一首歌'); return; }
    if (!await ensureIdeaStyles()) { toast('灵感面板没加载好，再试一次', 'error'); return; }
    if (!anchor.isConnected || String(musicPlayer.current()?.id || '') !== String(song.id)) return;
    // Snapshot the available shelves for this drawer, not the drawing defaults.
    const { stylePool, favoriteStyles } = songArtPrefs();
    const shelves = new Map([
      ['all', { label: '全部画风', styles: STYLE_CATALOG }],
      ['pool', { label: '限定画风池', styles: STYLE_CATALOG.filter(([key]) => stylePool.includes(key)) }],
      ['favorites', { label: '收藏画风', styles: STYLE_CATALOG.filter(([key]) => favoriteStyles.includes(key)) }],
    ].filter(([id, shelf]) => shelf.styles.length && (id !== 'pool' || shelf.styles.length < STYLE_CATALOG.length)));
    openArtIdeaMenu(anchor, {
      getSongId: () => musicPlayer.current()?.id,
      blindScopes: [...shelves].map(([id, {label}]) => [id, label]),
      initialMode: source ? 'parallel' : 'encounter',
      hasSourceArt: Boolean(source?.style_key || source?.idea_cast),
      getIdea: (mode, opts = {}) => {
        const prefs = songArtPrefs();
        const { currentLyric, lyricLines } = readStageLyrics();
        return drawIdea({
          mode,
          songId: song.id,
          catalog: prefs.castCatalog,
          styles: mode === 'mystery' ? shelves.get(opts.blindScope || 'all')?.styles : STYLE_CATALOG,
          carry: source?.idea_cast || prefs.cast,
          sourceStyle: source?.style_key || '',
          excludeStyle: opts.repriseKeep === 'style' ? '' : (source?.style_key || ''),
          locked: opts.locked || [],
          lockedStyle: opts.lockedStyle || '',
          lockedPremise: opts.lockedPremise || '',
          repriseKeep: opts.repriseKeep || 'roles',
          currentLyric,
          lyricLines,
        });
      },
      onStoryFromIdea: async (idea) => {
        if (String(musicPlayer.current()?.id || '') !== idea.songId) {
          toast('歌曲已切换，请重新抽本曲灵感', 'error');
          return { ok: false };
        }
        const durMs = Math.round((Number(musicPlayer.meta()?.duration) || 0) * 1000);
        try {
          await storyPlayer.startNewStory({
            song_id: String(song.id),
            title: song.title || '',
            artist: song.artist || '',
            album: song.album || '',
            narrative_mode: 'auto',
            dialogue_mode: 'none',
            style_key: idea.style[0],
            subject: Object.keys(idea.cast).length > 1 ? 'mix' : 'cast',
            cast: idea.cast,
            scene_count: 4,
            duration_ms: durMs,
            note: `${idea.name}：${idea.note}`,
          });
          paintArtButtons();
          toast(`已把「${idea.name}」拍成 4 幕连续故事`);
          return { ok: true };
        } catch (err) {
          toast(err?.message || '多幕故事没排上', 'error');
          return { ok: false };
        }
      },
      onDraw: async (idea) => {
        if (String(musicPlayer.current()?.id || '') !== idea.songId) {
          toast('歌曲已切换，请重新抽本曲灵感', 'error');
          return { ok: false };
        }
        const out = await batchDrawSongArt({
          song, size: songArtDrawSize(), count: 1, styles: [idea.style[0]], ideaCast: idea.cast, note: idea.note,
          intent: {
            subject: Object.keys(idea.cast).length > 1 ? 'mix' : 'cast', cast: idea.cast, castCount: 'all',
            style: 'preset', styleFixed: idea.style[0], stylePool: [idea.style[0]], moment: songArtPrefs().moment,
          },
          blind: idea.blind, label: idea.blind ? '命运盲盒' : idea.name,
        });
        if (out?.ok === false && out.error) toast(out.error, 'error');
        else if (out?.ok && out.mode !== 'canceled') toast('已提交 1 张曲绘');
        return out;
      },
    });
  };

  // 唱机舱左对齐轻量曲绘抽屉：本曲已画横条 + 实时生图队列 + 清爽文字画风签 + 无限追加排队
  const openDrawerForAnchor = (anchorBtn, triggerBtn = null, mode = 'draw', inheritedStyle = null) => {
    // 锚定到具体触发按钮（▾ 或队列胶囊），点胶囊其余按钮（如 1/4 看大图、✨ 收起、♥ 收藏）时自动收起旧抽屉不叠层
    const anchor = triggerBtn || anchorBtn;
    lastArtSettingsAnchor = anchorBtn;
    if (songMenuOpen() && !inheritedStyle) { forceNextMenuTab = ''; closeSongMenu(); return; }
    const initialTab = forceNextMenuTab;
    forceNextMenuTab = '';
    const initMeta = songArtMeta();
    // 看图看的是舞台上这张所属的歌（跨歌暂留时是上一首）；画图画的是正在播的歌
    const carried = mode === 'see' && initMeta.shown && initMeta.carryingPrevSong && initMeta.shownSongId;
    const menuSong = carried
      ? { id: initMeta.shownSongId, title: initMeta.shownTitle || '', artist: initMeta.shownArtist || '', isCarryOver: true }
      : musicPlayer.current();
    const viewSong = menuSong || (initMeta.shown && initMeta.shownSongId
      ? { id: initMeta.shownSongId, title: initMeta.shownTitle || '', artist: initMeta.shownArtist || '' }
      : null);
    openSongArtMenu(anchor, () => {
      const p = songArtPrefs();
      const meta = songArtMeta();
      const st = songArtState();
      const targetSong = menuSong || viewSong;
      const sameSongShown = Boolean(meta.shown && targetSong?.id && String(meta.shownSongId) === String(targetSong.id));
      const isMenuCurSong = Boolean(menuSong?.id && String(musicPlayer.current()?.id || '') === String(menuSong.id));
      const canInheritStyle = mode === 'see' && !carried && isMenuCurSong && sameSongShown;
      return {
        initialTab,
        shown: sameSongShown,
        expectCount: Math.max(Number(meta.cachedCount) || 0, sameSongShown ? Number(meta.count) || 0 : 0),
        stageHasAnyArt: Boolean(meta.shown),
        carryingPrevSong: Boolean(isMenuCurSong && meta.carryingPrevSong),
        images: sameSongShown ? songArtImages() : [],
        queue: targetSong?.id ? songArtQueue(String(targetSong.id)) : [],
        coverImageId: sameSongShown ? (meta.coverImageId || 0) : 0,
        favoriteStyles: p.favoriteStyles,
        ruleSections: [
          { label: '自动画', options: [['off', '不自动'], ['fav', '收藏的歌'], ['all', '每首歌']],
            value: p.autoAll ? 'all' : p.autoFav ? 'fav' : 'off',
            pick: (id) => saveArt({ autoAll: id === 'all', autoFav: id !== 'off' }) },
          ...(p.autoAll || p.autoFav ? [{
            label: '听满', options: [['0', '一放就画'], ['10', '10 秒'], ['20', '20 秒'], ['30', '30 秒'], ['60', '1 分钟']],
            value: String(p.autoAfter), pick: (id) => saveArt({ autoAfter: Number(id) }),
          }] : []),
          { label: '当壁纸', options: [['music', '只在听歌页'], ['all', '所有页面'], ['keep', '留到下一张']],
            value: p.keep ? 'keep' : p.everywhere ? 'all' : 'music',
            pick: (id) => saveArt({ keep: id === 'keep', everywhere: id !== 'music' }) },
          { label: '其他', multi: true, items: [
            { label: '跟着此刻天气与节日', on: p.moment, flip: () => saveArt({ moment: !p.moment }) },
            { label: '同专辑共用一张', on: p.albumReuse, flip: () => saveArt({ albumReuse: !p.albumReuse }) },
          ] },
        ],
        cast: p.cast,
        castCatalog: p.castCatalog,
        castLoading: p.castLoading,
        castCount: p.castCount,
        castFavorites: p.castFavorites,
        onPickCast: saveCast,
        stylePool: p.stylePool,
        onPickStyleMode: (id) => saveArt({ style: id }),
        onPickStyleFixed: (id) => saveArt({ style: 'preset', styleFixed: id }),
        onTogglePoolStyle: (k) => {
          const valid = STYLE_CATALOG.map(([id]) => id);
          const cur = p.stylePool.filter((x) => valid.includes(x));
          const base = cur.length ? cur : valid;
          const next = base.includes(k) ? base.filter((x) => x !== k) : [...base, k];
          if (!next.length) { toast('至少留一种画风'); return null; }
          return saveArt({ stylePool: next });
        },
        count: sameSongShown ? meta.count : 0,
        index: sameSongShown ? meta.index : 0,
        archivedCount: sameSongShown ? (meta.archivedCount || 0) : 0,
        imageId: sameSongShown ? meta.imageId : 0,
        rating: sameSongShown ? meta.rating : 0,
        tasteTags: sameSongShown ? (meta.tasteTags || []) : [],
        defectTags: sameSongShown ? (meta.defectTags || []) : [],
        onRate: async (value) => {
          const out = await rateSongArt(value);
          if (out && out.ok === false && out.error) toast(out.error, 'error');
          return out;
        },
        onSaveTasteTags: async (iid, payload) => {
          const out = await saveSongArtTasteTags(iid, { ...payload, songId: targetSong?.id || '' });
          if (out && out.ok === false && out.error) toast(out.error, 'error');
          return out;
        },
        onFetchTasteDna: () => fetchSongArtTasteDna(),
        onSaveTasteDna: async (patch) => {
          const out = await saveSongArtTasteDna(patch);
          if (out && out.ok === false && out.error) toast(out.error, 'error');
          return out;
        },
        onAnalyzeTasteDna: async () => {
          const out = await analyzeSongArtTasteDna();
          if (out && out.ok === false && out.error) toast(out.error, 'error');
          return out;
        },
        onFetchPresets: () => fetchSongArtPresets(),
        onMutatePresets: async (payload) => {
          const out = await mutateSongArtPresets(payload);
          if (out && out.ok === false && out.error) toast(out.error, 'error');
          return out;
        },
        isCover: sameSongShown ? meta.isCover : false,
        onSetCover: (iid) => doSetArtCover(iid, targetSong?.id || ''),
        onRepair: async (iid, note) => {
          const out = await repairSongArtImage(iid, note, targetSong?.id || '');
          if (out && out.ok === false && out.error) toast(out.error, 'error');
          else toast('已排入局部修补，约 35 秒出图');
          return out;
        },
        onSelectImage: async (iid) => {
          if (storyPlayer.isActive()) storyPlayer.stop();
          const out = await selectSongArt(iid, targetSong?.id || '');
          if (out && out.ok === false && out.error) toast(out.error, 'error');
          return out;
        },
        onHideArt: () => { if (storyPlayer.isActive()) storyPlayer.stop(); hideSongArt(); },
        onLoadImages: (opts = {}) => (targetSong?.id ? loadSongArtImages({ songId: String(targetSong.id), ...opts }) : Promise.resolve({ ok: false, images: [], queue: [] })),
        onCancelQueueItem: async (qid) => {
          const out = await cancelSongArtQueueItem(qid, targetSong?.id || '');
          if (out && out.ok === false && out.error) toast(out.error, 'error');
          else toast('已从生图队列移除');
          return out;
        },
        subscribeLive: (fn) => {
          const u1 = subscribeSongArtState(fn);
          const u2 = subscribeSongArt(fn);
          return () => { u1(); u2(); };
        },
        onOpenLightbox: (archived = false) => doOpenArtLightbox(targetSong, archived),
        canRedraw: Boolean(menuSong?.id),
        onReplayIdea: canInheritStyle ? (source) => {
          const live = songArtMeta();
          if (String(musicPlayer.current()?.id || '') !== String(menuSong.id) || Number(live.imageId) !== Number(source.image_id)) return;
          openIdeasForAnchor(anchor, source);
        } : null,
        onInheritStyle: canInheritStyle ? (style) => {
          const live = songArtMeta();
          if (String(musicPlayer.current()?.id || '') !== String(menuSong.id)
            || !live.shown || String(live.shownSongId) !== String(menuSong.id)
            || Number(live.imageId) !== Number(meta.imageId)) return;
          openDrawerForAnchor(anchorBtn, triggerBtn, 'draw', style);
        } : null,
        busy: st === 'busy' && isMenuCurSong,
        pendingCount: isMenuCurSong ? (meta.pendingCount || 0) : 0,
        recentError: isMenuCurSong ? (meta.recentError || '') : '',
        workId: sameSongShown ? meta.workId : 0,
        stylesCatalog: STYLE_CATALOG,
        drawCount: p.drawCount,
        onPickCount: (n) => saveArt({ drawCount: n }),
        legacyStyleLabels: LEGACY_STYLE_LABELS,
        currentSubject: p.subject,
        currentStyle: p.style,
        currentStyleFixed: p.styleFixed,
        currentForm: p.artForm,
        currentRotation: p.formRotation, autoDrawing: p.autoFav || p.autoAll,
        onSaveForm: saveArt,
        onEnqueue: async ({ artForm, formRotation, angle, count = 1, mode = 'diff', note = '', chips = [], label = '', variationSubject = '', lookSnapshot = null } = {}) => {
          const { snapshot: nowP, ready } = artSettings.capture();
          const size = songArtDrawSize();
          const stillCurrent = () => menuSong && String(musicPlayer.current()?.id || '') === String(menuSong.id);
          const stale = () => { toast('歌曲已切换，请重新打开本曲曲绘', 'error'); return { ok: false }; };
          if (!stillCurrent()) return stale();
          if (!await ready) {
            toast('这次选角或画风没存上，没有提交生成', 'error');
            return { ok: false };
          }
          if (!stillCurrent()) return stale();
          if (angle) {
            const cast = angle.idea_cast ? { subject: 'mix', cast: angle.idea_cast, castCount: 'all' } : angle.reprise || {};
            const key = angle.style_key;
            const out = await batchDrawSongArt({
              intent: { ...nowP, ...cast, artForm: 'interpret', formRotation: null,
                style: 'preset', styleFixed: key, stylePool: [key] },
              styles: [key], song: menuSong, count: 1, size, label: '换个角度',
              note: '延续原来的角色，换个机位与景别，换一处动作或叙事线索。避开本曲已有的构图。',
            });
            if (out?.ok === false) toast(out.error || '没有提交成功', 'error');
            else if (out?.mode !== 'canceled') toast('已提交 1 张新构思');
            return out;
          }
          const stySpec = nowP.style === 'preset' ? nowP.styleFixed : nowP.style;
          const subject = inheritedStyle && ['character', 'scenery'].includes(variationSubject)
            ? variationSubject : nowP.subject;
          const { drawCount: _drawCount, ...intent } = nowP;
          const out = await batchDrawSongArt({
            intent: { ...intent, artForm: inheritedStyle ? 'classic' : artForm, formRotation: inheritedStyle ? null : formRotation, subject, cast: subject === 'cast' || subject === 'mix' ? intent.cast : {} },
            ...(subject !== 'song' ? { subjects: [subject] } : {}),
            ...(inheritedStyle ? { styles: [inheritedStyle.key] } : nowP.style !== 'auto' ? { styles: [stySpec] } : {}),
            ...(inheritedStyle && lookSnapshot ? { lookSnapshot } : {}),
            count,
            mode,
            note,
            chips,
            label,
            song: menuSong,
            size,
          });
          if (out && out.ok === false && out.error) toast(out.error, 'error');
          else if (out?.ok && out.mode !== 'canceled' && inheritedStyle) toast('已提交 1 张同画风曲绘');
          return out;
        },
        onOpenAtelier: (wid) => {
          if (wid) location.hash = `#/space/atelier?work=${wid}`;
        },
        onOpenStarred: () => {
          goLib('art-gallery', null);
        },
        onLoadDeck: () => loadSongArtDeck(menuSong),
        onSaveDeck: (payload) => saveSongArtDeck({ ...payload, song: menuSong }),
        onSearchDeck: (q) => searchSongArtDeck(q, menuSong),
        stories: isMenuCurSong ? storyPlayer.stories() : [],
        activeStoryId: isMenuCurSong ? (storyPlayer.activeStory()?.id || 0) : 0,
        onPlayStory: (stObj) => { storyPlayer.playStory(stObj); paintArtButtons(); closeSongMenu(); },
        onOpenStoryboard: (stObj) => { closeSongMenu(); storyPlayer.openStoryboard(stObj); },
        onCreateStory: isMenuCurSong ? async ({ narrativeMode, dialogueMode, sceneCount, note }) => {
          const { snapshot: nowP, ready } = artSettings.capture();
          if (!await ready) {
            toast('这次选角或画风没存上，没有提交生成', 'error');
            return { ok: false };
          }
          if (String(musicPlayer.current()?.id || '') !== String(menuSong.id)) {
            toast('歌曲已切换，请重新打开本曲曲绘', 'error');
            return { ok: false };
          }
          const sty = nowP.style === 'preset' ? nowP.styleFixed : '';
          const castArg = (nowP.subject === 'cast' || nowP.subject === 'mix') ? nowP.cast : null;
          const durMs = Math.round((Number(musicPlayer.meta()?.duration) || 0) * 1000);
          const created = await storyPlayer.startNewStory({
            song_id: String(menuSong.id),
            title: menuSong.title || '',
            artist: menuSong.artist || '',
            album: menuSong.album || '',
            narrative_mode: narrativeMode,
            dialogue_mode: dialogueMode,
            style_key: sty,
            subject: nowP.subject,
            cast: castArg,
            scene_count: sceneCount,
            duration_ms: durMs,
            note,
          });
          paintArtButtons();
          return { ok: true, story: created };
        } : null,
      };
    }, { mode, inheritedStyle });
  };
  const openSee = (anchorBtn) => openDrawerForAnchor(anchorBtn, null, 'see');
  const makeArtSettings = () => {
    const b = chip('画', 'pencil', (e) => openDrawerForAnchor(e.currentTarget), 'spm-song-art-more');
    b.title = '画新的曲绘';
    b.setAttribute('aria-label', '画新的曲绘');
    return b;
  };
  const makeArtControls = () => {
    const moreBtn = makeArtSettings();
    const qBtn = makeArtQueueBadge((e) => openDrawerForAnchor(moreBtn, e.currentTarget));
    const capsule = el('span', { class: 'spm-art-pair spm-art-capsule' },
      makeArtPrev(), makeArtPos(), makeArtNext(), makeArt(), moreBtn);
    artCapsules.push(capsule);
    return { capsule, qBtn };
  };
  const unsubArt = subscribeSongArtState(() => {
    paintArtButtons();
    immersion?.syncMeta();
  });
  const podArt = makeArtControls();
  const libraryChip = chip('曲库', 'disc', () => setMode(mode === 'library' ? 'clean' : 'library'), 'spm-act-library');
  const vinylPod = el('div', { class: 'sp-glass-card sp-vinyl-pod' },
    el('div', { class: 'sp-vinyl-top' },
      el('div', { class: 'sp-vinyl-disc-wrap' }, pod.cover),
      el('div', { class: 'sp-vinyl-info' },
        el('div', { class: 'sp-vinyl-title-row' }, el('strong', { class: 'sp-vinyl-title' }, pod.title), pod.radioPill, pod.pick),
        el('span', { class: 'sp-vinyl-meta' }, pod.meta),
        el('div', { class: 'sp-seek-row' }, pod.cur, pod.seek, pod.dur)),
      pod.heart,
      pod.dislike,
      songMenu),
    el('div', { class: 'sp-vinyl-controls' },
      el('div', { class: 'sp-transport-group' }, pod.shuffle, pod.prev, pod.play, pod.next, pod.repeat, pod.sleep, pod.volIcon, pod.vol),
      el('div', { class: 'sp-music-actions' },
        chip('说说这首', 'sparkles', () => { if (musicPlayer.has()) musicAuto.say('about'); }, 'spm-act-about'),      // 星标是「她」；气泡只留给「跟她说话」
        podQueueChip,
        libraryChip,
        podLayoutChip,
        el('span', { class: 'spm-actions-lead' }, mv.chip, podArt.qBtn),
        podArt.capsule)));
  // 触控按钮、字体缩放和安全区都会改变播放器高度，队列始终停在实际播控上沿。
  const podSize = typeof ResizeObserver === 'function' ? new ResizeObserver(([entry]) => {
    const h = entry.borderBoxSize?.[0]?.blockSize ?? vinylPod.offsetHeight;
    if (h) (spaceRoot() || root).style.setProperty('--spm-pod-height', Math.ceil(h) + 'px');
  }) : null;
  podSize?.observe(vinylPod, { box: 'border-box' });
  const syncLayoutChip = () => {
    if (!immersion) return;
    const tip = immersion.layoutButtonTip();
    podLayoutChip.title = tip;
    podLayoutChip.setAttribute('aria-label', tip);
    podLayoutChip.classList.toggle('is-active', immersion.getLayout() !== 'side');
  };
  immersion = createMusicImmersion({
    getSpaceRoot: spaceRoot,
    getStageRoot: () => root,
    getVinylPod: () => vinylPod,
    isAllowed: () => {
      if (!root.isConnected || mode !== 'clean') return false;
      if (mv.isOpen() || right.isOpen() || storyPlayer.isActive()) return false;
      if (stageLyrics.isCalibrating() || stageLyrics.isPicking()) return false;
      const sr = spaceRoot();
      if (sr?.classList.contains('is-chat-summoned')) return false;
      if (document.querySelector('dialog[open], .spm-menu, .spm-art-popover, .spm-lb')) return false;
      return true;
    },
    isPlaying: () => musicPlayer.meta().status === 'playing',
    getSong: () => musicPlayer.current(),
    getArtMeta: () => songArtMeta(),
    onLayoutChange: () => syncLayoutChip(),
  });
  syncLayoutChip();

  window.addEventListener('hk-shortcuts-change', syncLayoutChip);
  linkish(pod.cover, '去这张专辑', toAlbum);
  linkish(pod.title, '去这张专辑', toAlbum);
  // MV 开着时，唱机舱的播放键和进度条管 MV（上一首、下一首照旧换歌，换歌时 MV 自己收起）
  vinylPod.addEventListener('click', (e) => {
    if (mv.isOpen() && pod.play.contains(e.target)) { e.stopPropagation(); e.preventDefault(); mv.toggle(); }
  }, true);
  // 进度条不用拦：它照常跳音频的位置，MV 开着时 music-mv.js 看到音频位置跳了就让 MV 按同样比例跟着跳（点歌词也是这样）
  const cleanCol = el('div', { class: 'sp-music-left-col' },
    offerHostClean,
    immersion.colophonEl,
    el('div', { class: 'sp-lyrics-stage' }, stageLyrics.root),
    immersion.poemEl,
    immersion.galleryEl,
    storyPlayer.root,
    vinylPod,
    immersion.hairlineEl);
  // 清爽界面上下两处（她那句话、「校准」「歌词选项」）默认藏着，指针移到各自区域才显示（用户 2026-11-16）；样式在 space-music.css。

  paintArtButtons();
  const onOverlayActivity = (e) => {
    immersion?.syncChrome();
    if (!library.side.contains(e.target) || e.target.closest('.spm-search')) library.closeNav();
  };
  document.addEventListener('click', onOverlayActivity, true);
  root.append(cleanCol, mv.layer, library.side, library.main, right.root);

  function paintToggles() {
    podQueueChip.classList.toggle('is-active', right.isOpen() && right.tab() === 'queue');
    root.toggleAttribute('data-right-open', right.isOpen());
    spaceRoot()?.setAttribute('data-music-right', right.isOpen() ? 'open' : 'closed');
    spaceRoot()?.toggleAttribute('data-music-lyrics', right.isOpen() && right.tab() === 'lyrics');
    immersion?.syncChrome();
  }

  const markSpace = () => {
    const sr = spaceRoot();
    if (!sr) return;
    sr.setAttribute('data-music-mode', mode);   // 外壳按它决定输入栏多宽；暗纱程度随属性由 CSS 过渡
    sr.setAttribute('data-music-right', right.isOpen() ? 'open' : 'closed');
    sr.toggleAttribute('data-music-lyrics', right.isOpen() && right.tab() === 'lyrics');
  };

  function setMode(next, { fromPop = false } = {}) {
    const before = mode;
    mode = next === 'library' ? 'library' : 'clean';
    if (before === 'library' && mode === 'clean') { library.cancelPendingSearch(); library.closeNav(); }
    if (mode === 'library' && mv.isOpen()) mv.hide();
    if (revealed && !fromPop && before !== mode) { if (mode === 'library') pushHist('mode'); else dropHist(); }
    root.setAttribute('data-mode', mode);
    libraryChip.setAttribute('aria-pressed', String(mode === 'library'));
    libraryChip.classList.toggle('is-active', mode === 'library');
    right.setInlineLyrics(mode === 'clean');
    try { localStorage.setItem(MODE_KEY, mode); } catch { /* 存不了就不记 */ }
    markSpace();
    (mode === 'library' ? offerHostLib : offerHostClean).append(offerNode.root);
    closeSongMenu();
    if (mode === 'library') {
      library.reveal();
    } else {
      right.close({ layout: true });
    }
    syncAll(true);
  }

  function context() {
    const snap = musicPlayer.meta();
    return { snap, song: snap.song, pos: snap.position, dur: snap.duration, playing: snap.status === 'playing', auto: musicAuto.state() };
  }

  async function paintTint(song) {
    const url = song ? coverUrl(song, 80) : '';
    if (url === tintFor) return;
    tintFor = url;
    const color = await coverTint(url);
    if (tintFor !== url) return;
    if (color) root.style.setProperty('--spm-tint', color); else root.style.removeProperty('--spm-tint');
  }

  function syncProgress(e) {
    if (!root.isConnected || mv.isOpen()) return;
    const p = e?.detail || musicPlayer.progress();
    storyPlayer.syncProgress(p.time);
    pod.syncProgress(p);
    if (mode === 'clean') {
      stageLyrics.sync(p.time, false, p.playing);
      immersion?.syncProgress(p.duration > 0 ? (p.time / p.duration) * 100 : 0);
    } else {
      right.syncProgress(p);
    }
  }

  function syncAll(force = false) {
    // 离开画室听歌页时 root 已从 DOM 卸下：只在换歌时轻量更新在场状态，零 DOM / 播控 / 歌词计算
    if (!force && !root.isConnected) {
      const m = musicPlayer.meta();
      const playErr = m.error || '';
      if (playErr) {
        if (playErr !== lastError) { lastError = playErr; toast(playErr, 'error'); }
      } else if (lastError) {
        lastError = '';
      }
      const id = m.song?.id || '';
      if (id !== lastSongId) {
        lastSongId = id;
        storyPlayer.syncSong(m.song);
        if (onPresenceChange && m.song) onPresenceChange({ songId: m.song.id, label: `同听 · 《${m.song.title}》` });
      }
      return;
    }
    const c = context();
    syncSegmentIndicator();
    const playErr = c.snap.error || '';
    if (playErr) {
      if (playErr !== lastError) { lastError = playErr; toast(playErr, 'error'); }
    } else if (lastError) {
      lastError = '';
    }
    let lyricPos = c.pos;
    if (mv.isOpen()) { const st = mv.state(); Object.assign(c, { playing: st.playing, pos: st.pos, dur: st.dur }); lyricPos = st.lyricPos; }
    stageLyrics.useData(mv.isOpen() ? mv.lyricsOverride() : null);     // MV 字幕当歌词：MV 开着、有字幕时换上，关掉换回曲库的
    const id = c.song?.id || '';
    mv.setSong(c.song);
    pod.sync(c);
    vinylPod.toggleAttribute('data-track', Boolean(c.song));
    vinylPod.classList.toggle('is-playing', c.playing);
    if (force || mode === 'clean') {
      stageLyrics.setSong(c.song);
      stageLyrics.sync(lyricPos, force, c.playing);
      immersion?.syncProgress(c.dur > 0 ? (c.pos / c.dur) * 100 : 0);
      immersion?.syncMeta();
      immersion?.syncChrome();
    } else {
      stageLyrics.pause();
      immersion?.syncChrome();
    }
    if (force || mode === 'library') library.sync(c);
    const setLinkActive = (node, active, label) => {
      node.classList.toggle('spm-linkish', active);
      if (active) { node.setAttribute('role', 'button'); node.setAttribute('tabindex', '0'); node.title = label; }
      else { node.removeAttribute('role'); node.removeAttribute('tabindex'); node.removeAttribute('title'); }
    };
    const canAlbum = hasSongAlbum(c.song);
    setLinkActive(pod.cover, canAlbum, '去这张专辑');
    setLinkActive(pod.title, canAlbum, '去这张专辑');
    offerNode.update(c.auto);
    right.sync(c, force);
    if (id !== lastSongId || force) {
      lastSongId = id;
      storyPlayer.syncSong(c.song);
      paintTint(c.song);
      if (onPresenceChange && c.song) onPresenceChange({ songId: c.song.id, label: `同听 · 《${c.song.title}》` });
    }
  }

  const onMusic = () => syncAll();
  const onProgress = (e) => syncProgress(e);
  window.addEventListener('nijika-music-change', onMusic);
  window.addEventListener('nijika-music-progress', onProgress);

  // 键盘：空格播放/暂停，左右键退/进 5 秒，L 歌词，Q 接下来。只有在打字时不管。
  // 焦点停在按钮、滑块上时空格也是播放/暂停：原来点过「下一首」再按空格会又切一首（用户 2026-11-12 同意改）。
  // 「回到上一层」由外壳按绑定键先收一层，再调 dismissBackLayer（校准 → 右栏 → 曲库回清爽）。
  // 绑定仍是 Esc、事件又冒到这一页时，下面按菜单 → 弹层 → 校准 → 右栏 → 曲库再兜一层。
  function musicBackLayer() {
    if (!root.isConnected || !root.getClientRects().length) return '';
    if (mv.isOpen()) return 'mv';
    if (mode === 'clean' && stageLyrics.isCalibrating()) return 'calibrate-stage';
    if (mode === 'library' && right.isCalibrating()) return 'calibrate-right';
    if (library.navOpen()) return 'categories';
    if (right.isOpen()) return 'right';
    if (mode === 'library') return 'library';
    return '';
  }
  function dismissBackLayer() {
    const layer = musicBackLayer();
    if (layer === 'mv') mv.hide();
    else if (layer === 'calibrate-stage') stageLyrics.closeCalibration();
    else if (layer === 'calibrate-right') right.closeCalibration();
    else if (layer === 'categories') library.closeNav(true);
    else if (layer === 'right') right.close();
    else if (layer === 'library') setMode('clean');
    else return false;
    return true;
  }
  const buttonOwnsSpace = (t) => t?.matches?.('.spm-q button, .spm-gal-root button, .spm-radio-up button, .spm-dual-stage button, .spm-st-tile, .spa-tab, .spa-source-retry, .spa-heart, .spm-search-page button.spm-src-tab');
  const toggleOnce = (e, action) => {
    e.preventDefault();
    if (!e.repeat) action();
  };
  const onKey = (e) => {
    if (!root.isConnected || !root.getClientRects().length || e.metaKey || e.ctrlKey || e.altKey) return;      // 不在听歌页上就不管
    const t = e.target;
    const tag = (t?.tagName || '').toLowerCase();
    const slider = tag === 'input' && t.type === 'range';
    if ((tag === 'button' || slider) && !root.contains(t)) return;       // 顶栏、弹层里的按钮照常
    if (e.key === ' ' && buttonOwnsSpace(t)) return; // 这些控件的空格执行原生点击，不要触发播放器。
    const typing = keysShouldYieldToTyping(e);
    if (e.key === 'Escape') {
      // 外壳在捕获阶段已按「回到上一层」收了一层。事件还能到这里、且绑定仍是 Esc 时，再按同一顺序兜一次：
      // 菜单 → 弹层/说话栏 → 校准 → 右栏 → 曲库回清爽。收掉一层就停。改绑之后 Esc 不再关这些层。
      if (e.defaultPrevented || getBinding('global.back') !== 'Escape') return;
      let consumed = false;
      if (songMenuOpen()) {
        if (!songMenuHoldingDraft()) { closeSongMenu(); consumed = true; }
      }
      else if (document.querySelector('dialog[open]') || spaceRoot()?.classList.contains('is-chat-summoned')) { /* 先让弹层、对话栏收 */ }
      else if (typing) { /* 打字时不收这一层，也不换页 */ }
      else if (mv.isOpen()) { mv.hide(); consumed = true; }
      else if (mode === 'clean' && stageLyrics.isCalibrating()) { stageLyrics.closeCalibration(); consumed = true; }
      else if (mode === 'library' && right.closeCalibration()) consumed = true;
      else if (library.navOpen()) consumed = dismissBackLayer();
      else if (right.isOpen()) { right.close(); consumed = true; }
      else if (mode === 'library') { setMode('clean'); consumed = true; }
      if (consumed) e.stopPropagation();
      return;
    }
    if (typing) return;
    // 看 MV 时空格、左右键与快进退键管的是 MV
    if (mv.isOpen()) {
      if (eventMatchesChord(e, getBinding('music.play'))) toggleOnce(e, () => mv.key(e, 'toggle'));
      else if (!slider && (e.key === 'ArrowRight' || eventMatchesChord(e, getBinding('music.seek_fwd')))) mv.key(e, 'fwd');
      else if (!slider && (e.key === 'ArrowLeft' || eventMatchesChord(e, getBinding('music.seek_back')))) mv.key(e, 'back');
      return;
    }
    // 听歌页键位可在设置 → 快捷键改
    if (eventMatchesChord(e, getBinding('music.play'))) toggleOnce(e, () => { if (musicPlayer.has()) musicPlayer.toggle(); });
    else if (slider) return;                 // 滑块上的左右键是挪滑块
    else if (eventMatchesChord(e, getBinding('music.seek_fwd')) || eventMatchesChord(e, getBinding('music.seek_back'))) {
      if (!musicPlayer.has()) return;
      e.preventDefault();
      const fwd = eventMatchesChord(e, getBinding('music.seek_fwd'));
      musicPlayer.command('seek', { seconds: Math.max(0, musicPlayer.time() + (fwd ? 5 : -5)) });
    } else if (eventMatchesChord(e, getBinding('music.lyrics'))) {
      toggleOnce(e, () => {
        playShortcutSfx('tap');
        if (mode === 'clean') stageLyrics.toggleCalibration();
        else right.toggle('lyrics');
      });
    } else if (eventMatchesChord(e, getBinding('music.queue'))) {
      toggleOnce(e, () => { playShortcutSfx('tap'); right.toggle('queue'); });
    }
    else if ((eventMatchesChord(e, getBinding('music.art_prev')) || eventMatchesChord(e, getBinding('music.art_next')))
             && songArtMeta().shown && songArtMeta().count >= 2) {
      e.preventDefault();
      playShortcutSfx('tap');
      const isPrev = eventMatchesChord(e, getBinding('music.art_prev'));
      void cycleSongArt(isPrev ? -1 : 1);
    }
    else if (mode === 'clean' && eventMatchesChord(e, getBinding('music.stage_layout'))) {
      toggleOnce(e, () => {
        if (!immersion) return;
        playShortcutSfx('tap');
        if (mode === 'library') setMode('clean');
    const next = immersion.cycleLayout();
        toast(`舞台版式：${next.label}`);
      });
    }
    else if (mode === 'clean' && eventMatchesChord(e, getBinding('music.zen'))) {
      toggleOnce(e, () => {
        if (!immersion) return;
        playShortcutSfx('tap');
        immersion.toggleZen();
      });
    }
    else if (mode === 'clean' && eventMatchesChord(e, getBinding('music.lyric_side'))) {
      toggleOnce(e, () => {
        if (!immersion) return;
        const side = immersion.flipLyricSide();
        if (!side) return;
        playShortcutSfx('tap');
        toast(side === 'right' ? '歌词已移至右侧' : '歌词已移至左侧');
      });
    }
    else if (mode === 'clean' && eventMatchesChord(e, getBinding('music.toggle_sub'))) {
      toggleOnce(e, () => {
        if (!immersion) return;
        playShortcutSfx('tap');
        const shown = immersion.toggleSubtitle();
        toast(shown ? '已显示译文' : '已隐藏译文');
      });
    }
  };
  document.addEventListener('keydown', onKey);
  // 按钮上按空格，浏览器会在松开时点它一下：按下时已经当成播放/暂停了，这一下不要
  const onKeyUp = (e) => { if (e.key === ' ' && (e.target?.tagName || '').toLowerCase() === 'button' && !buttonOwnsSpace(e.target) && root.contains(e.target) && root.getClientRects().length) e.preventDefault(); };
  document.addEventListener('keyup', onKeyUp);
  const onPop = (e) => {
    if (ignorePop) { ignorePop = false; return; }
    const at = Number(e.state?.hkMusic) || 0;
    if (at >= hist.length) return;                               // 是往前走，不管
    const here = root.isConnected && root.getClientRects().length > 0;
    while (hist.length > at) {
      const kind = hist.pop();
      if (!here || mode !== 'library') continue;                 // 人已经不在曲库里了：只把账对上
      if (kind === 'page') library.back({ user: true }); else setMode('clean', { fromPop: true });
    }
  };
  window.addEventListener('popstate', onPop);
  // 在听歌页按 /：去搜歌（外壳转过来的；别的界面里 / 还是全站速查）
  const onSearchKey = () => { if (!root.isConnected || !root.getClientRects().length) return; if (mode !== 'library') setMode('library'); library.focusSearch(); };
  window.addEventListener('hk-music-search', onSearchKey);
  window.addEventListener('hk-music-segment-change', syncSegmentIndicator);
  syncSegmentIndicator();

  // autocontinue 开关已由 views/os-music.js 的 musicAuto.loadSwitch 统一拉取，不在此重复请求
  offerHostClean.append(offerNode.root);
  syncAll();

  let revealed = false;
  let revealRaf = 0;
  return {
    root,
    reveal() {
      const wasConnected = root.isConnected;
      unparkSongArt();
      cancelAnimationFrame(revealRaf);
      const runReveal = () => {
        if (!root.isConnected) return;
        if (!revealed) {
          revealed = true;
          setMode(mode);
          immersion?.activate();
          revealRaf = requestAnimationFrame(() => {
            revealRaf = 0;
            if (!root.isConnected || mode !== 'clean') return;
            const p = musicPlayer.progress();
            stageLyrics.sync(p.time, true, p.playing);
          });
        } else {
          markSpace();
          syncAll(true);
          immersion?.activate();
        }
      };
      if (wasConnected) runReveal();
      else queueMicrotask(runReveal);
    },
    hasBackLayer() { return Boolean(musicBackLayer()); },
    dismissBackLayer,
    conceal() {
      library.cancelPendingSearch();
      cancelAnimationFrame(revealRaf);
      revealRaf = 0;
      closeSongMenu();
      closeSongArtLightbox();
      closeSongArtGalleryViewer();
      mv.hide();        // 离开听歌页：MV 收起，音频接着放
      // 曲绘：2026-11-16 用户「曲绘可以暂时改变所有壁纸」——默认去别的页也留着；2026-11-18「可以选择 曲绘是否一直代替桌面」——
      // 关了「曲绘也盖住其他页面」就先收到幕后，回到听歌页再盖上
      if (!songArtPrefs().everywhere && !songArtPrefs().keep) parkSongArt();
      immersion?.deactivate();
      stageLyrics.pause();
      right.pause();
      // 离开听歌页时忘掉曲库自己记的那几步（浏览器历史不动）：外壳切页也记历史（2026-11-15），
      // 再回来时中间隔着别的页，按旧账 history.go(-n) 会退过头、退到别的页去
      hist.length = 0;
    },
    dispose() {
      unsubArt();
      podSize?.disconnect();
      immersion?.dispose();
      document.removeEventListener('click', onOverlayActivity, true);
      window.removeEventListener('hk-shortcuts-change', syncLayoutChip);
      storyPlayer.dispose();
      mv.dispose();
      library.dispose?.();
      stageLyrics.dispose();
      right.dispose();
      window.removeEventListener('nijika-music-change', onMusic);
      window.removeEventListener('nijika-music-progress', onProgress);
      document.removeEventListener('keydown', onKey);
      document.removeEventListener('keyup', onKeyUp);
      window.removeEventListener('popstate', onPop);
      window.removeEventListener('hk-music-search', onSearchKey);
      window.removeEventListener('hk-music-segment-change', syncSegmentIndicator);
      closeSongMenu();
      closeSongArtLightbox();
      closeSongArtGalleryViewer();
      const sr = spaceRoot();
      sr?.removeAttribute('data-music-mode');
      sr?.removeAttribute('data-music-right');
      offerNode.dispose?.();
    },
  };
}
