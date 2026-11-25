// 姿态三：「画室听歌」（music-stage-view.js）。2026-11-12 重做成能一直待着用的音乐软件，两种待法，切换不打断播放：
// - 清爽（原来的界面，保留）：歌词印在画上，左下角唱机舱，右半屏留给画。
// - 曲库：左栏导航 + 中间内容 + 底部播放条。
// 右栏（歌词 / 接下来 / 助手）两种待法都能开。进来时回到上次待的那一种，第一次是清爽。
// 播放内核、接歌、提议都是全桌面唯一的那一套（views/os-music.js），这里只管画和点。设计稿：nenrin 仓库「箱庭-音乐系统设计-20261112.md」。

import { api, el, post, toast } from '../lib.js';
import { spIcon } from './space-icons.js';
import { musicPlayer, musicAuto, coverUrl } from '../views/os-music.js';
import { buildOffer } from '../views/nijika-offer.js';
import { isFixtureMode } from './space-api.js';
import { songTalkContext } from './space-stay.js';
import { getBinding, eventMatchesChord } from './space-shortcuts.js';
import { keysShouldYieldToTyping } from './space-back.js';
import { iconBtn, chip, createControls, createLyrics, createRightPane, openSongMenu, openSongArtMenu, closeSongMenu, songMenuOpen, coverTint } from './music-parts.js';
import { createLibrary } from './music-library.js';
import { createMv } from './music-mv.js';
import {
  applySongArtPrefs, songArtPrefs, subscribeSongArt, songArtState, songArtMeta, subscribeSongArtState,
  toggleSongArt, redrawSongArt, switchSongArtVariant, suspendSongArt, parkSongArt, unparkSongArt, cycleSongArt, SUBJECTS, STYLES, STYLE_CATALOG,
} from './music-song-art.js';

const MODE_KEY = 'hk.space.music.mode';
const readMode = () => { try { return localStorage.getItem(MODE_KEY) === 'library' ? 'library' : 'clean'; } catch { return 'clean'; } };

export function createMusicStageView({ onAskNijika, onPresenceChange }) {
  let mode = readMode();
  let lastSongId = '__unset__';
  let lastError = '';
  let tintFor = '';

  const root = el('section', { class: 'sp-posture sp-music-posture spm-root', 'aria-label': '画室听歌', 'data-mode': mode });
  const spaceRoot = () => root.closest('.hk-space-root');

  const askAbout = (song, extra = {}) => onAskNijika && song && onAskNijika({ ...songTalkContext(song, extra), ...extra });

  // 助手的话：同一时间只挂一条，两种待法各有一个放它的位置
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
    onPush: () => pushHist('page'),
    onBack: (go) => { if (hist[hist.length - 1] === 'page') history.back(); else go(); },
  });
  /** 去曲库里的某一页（专辑、歌手…）。在清爽界面里点的也先切过去。 */
  const goLib = (view, arg) => { if (mode !== 'library') setMode('library'); library.navigate(view, arg, { user: true }); };
  const menuCtx = () => ({ ...library.menuContext(), navigate: goLib });
  // 正在放的这首的「…」：网上的歌多给「加入曲库」（入了库才能加进歌单），和搜索结果那一行的菜单一样（docs/ux-ledger.md U09）
  const nowMenuCtx = (s) => ({ ...menuCtx(), extra: library.trackExtras?.(s) || [] });
  /** 让一段字、一张图能点：鼠标和回车都行。 */
  const linkish = (node, label, run) => {
    node.classList.add('spm-linkish');
    node.setAttribute('role', 'button'); node.setAttribute('tabindex', '0'); node.title = label;
    node.addEventListener('click', run);
    node.addEventListener('keydown', (e) => { if (e.key === 'Enter') run(); });
    return node;
  };
  const toAlbum = () => { const s = musicPlayer.current(); if (s?.albumId) goLib('album', s.albumId); };
  const toArtist = () => {
    const s = musicPlayer.current();
    if (s?.artistId && !String(s.id || '').startsWith('online:')) goLib('artist', s.artistId);
    else if (s?.artist) goLib('artist-name', s.artist);             // 网上的歌：按名字开歌手页
    else if (s?.albumId) goLib('album', s.albumId);
  };

  // ---------- MV（2026-11-16）：这首有 MV 时唱机舱里出「MV」，点了在这一页放，声音换成 MV 的 ----------
  let barMv = null;
  const mv = createMv({
    onOpenChange: (on) => {
      // 右边那块给视频：收起曲绘免得撞画面。「留作桌面」开着时只是先收到幕后，关了 MV 再盖回去
      if (on) { right.close(); if (songArtPrefs().keep) parkSongArt(); else suspendSongArt(); }
      else if (songArtPrefs().keep) unparkSongArt();
      root.toggleAttribute('data-mv', on);
      const sr = spaceRoot();
      if (!sr) return;
      window.dispatchEvent(new CustomEvent('hakoniwa:veil-will-change'));      // 同一套暗纱，看 MV 时压得更暗
      sr.toggleAttribute('data-music-mv', on);
      window.dispatchEvent(new CustomEvent('hakoniwa:veil-did-change'));
    },
    onAvailable: (yes) => { if (barMv) barMv.hidden = !yes; },
    onTick: () => { if (mv.isOpen()) syncAll(); },     // MV 开着时音频不走，唱机舱和歌词跟着 MV 的进度
  });
  /** 在曲库里点「MV」：先回清爽界面再放。 */
  const openMv = () => { if (mode !== 'clean') setMode('clean'); mv.show(); };

  // ---------- 清爽：歌词 + 唱机舱 ----------
  const stageLyrics = createLyrics({ anchor: 0.38 });      // 歌词行上的「聊这句」拿掉了（用户 2026-11-12）；想聊就叫出对话栏说
  const pod = createControls({ onPlayEmpty: () => musicAuto.startRadio() });     // 还没放歌时点播放：让助手挑着放
  pod.seek.classList.add('sp-seek-range');
  const podQueueChip = chip('接下来', 'queue', () => right.toggle('queue'));
  const artButtons = [];
  function paintArtButtons() {
    const st = songArtState();
    const meta = songArtMeta();
    const busyText = meta.stage === 'queued' ? '画着…' : meta.stage === 'storyboarding' ? '构思…' : '画着…';
    for (const b of artButtons) {
      b.classList.toggle('is-active', st === 'shown');
      b.setAttribute('aria-pressed', String(st === 'shown'));
      b.setAttribute('aria-busy', String(st === 'busy'));
      b.disabled = st === 'busy';
      const label = b.lastElementChild;   // 第一个 span 是图标，最后一个才是字
      if (label) label.textContent = st === 'busy' ? busyText : '曲绘';
      b.title = st === 'shown' ? '收起曲绘，回到原来的背景' : '给这首画一张曲绘当背景（画过的直接用）';
    }
  }
  async function saveArt(patch) {
    const before = songArtPrefs();
    const wasShown = songArtMeta().shown;
    applySongArtPrefs(patch);
    paintArtButtons();
    try {
      const now = songArtPrefs();
      const body = {};
      if ('albumReuse' in patch) body.album_reuse = now.albumReuse;
      if ('subject' in patch) body.subject = now.subject;
      if ('style' in patch) body.style = now.style;
      if ('stylePool' in patch) body.style_pool = now.stylePool;
      if ('moment' in patch) body.moment = now.moment;
      if ('autoFav' in patch) body.auto_favorites = now.autoFav;
      if ('autoAll' in patch) body.auto_all = now.autoAll;
      if ('everywhere' in patch) body.everywhere = now.everywhere;
      if ('keep' in patch) body.keep = now.keep;
      if ('styleFixed' in patch) body.style_fixed = now.styleFixed;
      if ('autoAfter' in patch) body.auto_after = now.autoAfter;
      const saved = await post('/api/music/song-art/settings', body);
      applySongArtPrefs({ albumReuse: Boolean(saved.album_reuse), subject: saved.subject, style: saved.style,
        stylePool: saved.style_pool, moment: Boolean(saved.moment), autoFav: saved.auto_favorites !== false,
        autoAll: Boolean(saved.auto_all), everywhere: saved.everywhere !== false, keep: Boolean(saved.keep), styleFixed: saved.style_fixed, autoAfter: saved.auto_after });
      paintArtButtons();
      if (wasShown && (patch.subject !== undefined || patch.style !== undefined || patch.styleFixed !== undefined)) {
        const out = await switchSongArtVariant();
        if (out && out.ok === false && out.error) toast(out.error, 'error');
      }
    } catch {
      applySongArtPrefs(before);
      paintArtButtons();
      toast('没存上，再点一次试试', 'error');
    }
  }
  const makeArt = () => {
    const b = chip('曲绘', 'image', async () => {
      const out = await toggleSongArt();
      if (out && out.ok === false && out.error) toast(out.error, 'error');
    }, 'spm-song-art');
    b.setAttribute('aria-label', '曲绘背景');
    artButtons.push(b);
    return b;
  };
  // 曲绘设置：画什么、画风、什么时候自动画、当壁纸到哪、重画这一张，收在「曲绘」旁边的小箭头里
  const makeArtSettings = () => iconBtn('chevronDown', '曲绘设置', (e) => {
    const anchor = e.currentTarget;
    if (songMenuOpen()) { closeSongMenu(); return; }
    openSongArtMenu(anchor, () => {
      const p = songArtPrefs();
      const meta = songArtMeta();
      const st = songArtState();
      return {
        sections: [
          { label: '画什么', options: SUBJECTS, value: p.subject, pick: (id) => saveArt({ subject: id }) },
          { label: '画风', options: STYLES, value: p.style, pick: (id) => saveArt({ style: id }) },
          // 所有画风都直接列出来：「固定一种」时点哪种就一直用哪种；「轮换」「限定范围」时是多选的范围，至少留一种
          ...(p.style === 'preset' ? [{
            label: '哪种', options: STYLE_CATALOG, value: p.styleFixed, pick: (id) => saveArt({ styleFixed: id }),
          }] : []),
          ...(p.style === 'rotate' || p.style === 'limited' ? [{
            label: '范围', multi: true,
            items: STYLE_CATALOG.map(([k, name]) => ({
              label: name,
              on: p.stylePool.includes(k),
              flip: () => {
                const next = p.stylePool.includes(k) ? p.stylePool.filter((x) => x !== k) : [...p.stylePool, k];
                if (!next.length) { toast('至少留一种画风'); return null; }
                return saveArt({ stylePool: next });
              },
            })),
          }] : []),
          // 什么时候画、盖在哪：原来是四个互相包含的开关，各合成一组三选一
          { label: '自动画', options: [['off', '不自动'], ['fav', '收藏的歌'], ['all', '每首歌']],
            value: p.autoAll ? 'all' : p.autoFav ? 'fav' : 'off',
            pick: (id) => saveArt({ autoAll: id === 'all', autoFav: id !== 'off' }) },
          // 自动画开着才有：先听满多久再画（挡住快速切歌时白画）
          ...(p.autoAll || p.autoFav ? [{
            label: '听满', options: [['0', '一放就画'], ['10', '10 秒'], ['20', '20 秒'], ['30', '30 秒'], ['60', '1 分钟']],
            value: String(p.autoAfter), pick: (id) => saveArt({ autoAfter: Number(id) }),
          }] : []),
          { label: '当壁纸', options: [['music', '只在听歌页'], ['all', '所有页面'], ['keep', '留到下一张']],
            value: p.keep ? 'keep' : p.everywhere ? 'all' : 'music',
            pick: (id) => saveArt({ keep: id === 'keep', everywhere: id !== 'music' }) },
          { label: '其他', multi: true, items: [
            { label: '跟着此刻的季节天气', on: p.moment, flip: () => saveArt({ moment: !p.moment }) },
            { label: '同专辑共用一张', on: p.albumReuse, flip: () => saveArt({ albumReuse: !p.albumReuse }) },
          ] },
        ],
        count: meta.count,
        index: meta.index,
        onCycle: async () => {
          const out = await cycleSongArt();
          if (out && out.ok === false && out.error) toast(out.error, 'error');
        },
        canRedraw: Boolean(musicPlayer.current()?.id),
        busy: st === 'busy',
        workId: meta.workId,
        onRedraw: async (note) => {
          const out = await redrawSongArt(note);
          if (out && out.ok === false && out.error) toast(out.error, 'error');
        },
        onOpenAtelier: (wid) => {
          if (wid) location.hash = `#/space/atelier?work=${wid}`;
        },
      };
    });
  }, 'spm-song-art-more');
  const unsubArtPrefs = subscribeSongArt(() => paintArtButtons());
  const unsubArtState = subscribeSongArtState(() => paintArtButtons());
  const unsubArt = () => { unsubArtPrefs(); unsubArtState(); };
  paintArtButtons();
  const vinylPod = el('div', { class: 'sp-glass-card sp-vinyl-pod' },
    el('div', { class: 'sp-vinyl-top' },
      el('div', { class: 'sp-vinyl-disc-wrap' }, pod.cover),
      el('div', { class: 'sp-vinyl-info' },
        el('div', { class: 'sp-vinyl-title-row' }, el('strong', { class: 'sp-vinyl-title' }, pod.title), pod.pick),
        el('span', { class: 'sp-vinyl-meta' }, pod.meta),
        el('div', { class: 'sp-seek-row' }, pod.cur, pod.seek, pod.dur)),
      pod.heart,
      iconBtn('more', '更多操作', (e) => { const s = musicPlayer.current(); if (s) openSongMenu(e.currentTarget, s, nowMenuCtx(s)); }, 'spm-pod-more')),
    el('div', { class: 'sp-vinyl-controls' },
      el('div', { class: 'sp-transport-group' }, pod.shuffle, pod.prev, pod.play, pod.next, pod.repeat, pod.sleep, pod.volIcon, pod.vol),
      el('div', { class: 'sp-music-actions' },
        mv.chip,
        chip('说说这首', 'sparkles', () => { if (musicPlayer.has()) musicAuto.say('about'); }),      // 星标是「她」；气泡只留给「跟她说话」
        podQueueChip,
        el('span', { class: 'spm-art-pair' }, makeArt(), makeArtSettings()),
        chip('曲库', 'disc', () => setMode('library')))));
  linkish(pod.cover, '去这张专辑', toAlbum);
  linkish(pod.title, '去这张专辑', toAlbum);
  linkish(pod.meta, '去这位歌手', toArtist);
  // MV 开着时，唱机舱的播放键和进度条管 MV（上一首、下一首照旧换歌，换歌时 MV 自己收起）
  vinylPod.addEventListener('click', (e) => {
    if (mv.isOpen() && pod.play.contains(e.target)) { e.stopPropagation(); e.preventDefault(); mv.toggle(); }
  }, true);
  // 进度条不用拦：它照常跳音频的位置，MV 开着时 music-mv.js 看到音频位置跳了就让 MV 按同样比例跟着跳（点歌词也是这样）
  const cleanCol = el('div', { class: 'sp-music-left-col' }, offerHostClean, el('div', { class: 'sp-lyrics-stage' }, stageLyrics.root), vinylPod);
  // 清爽界面上下两处（她那句话、「校准」「歌词选项」）默认藏着，指针移到各自区域才显示（用户 2026-11-16）；样式在 space-music.css。

  // ---------- 曲库：底部播放条 ----------
  const bar = createControls({ onPlayEmpty: () => musicAuto.startRadio() });
  const tabBtn = { lyrics: iconBtn('lyrics', '歌词（L）', () => right.toggle('lyrics')), queue: iconBtn('queue', '接下来（Q）', () => right.toggle('queue')), her: iconBtn('sparkles', '推荐', () => right.toggle('her')) };
  linkish(bar.cover, '清爽界面（只留歌词和她）', () => setMode('clean'));
  linkish(bar.title, '去这张专辑', toAlbum);
  linkish(bar.meta, '去这位歌手', toArtist);
  barMv = chip('MV', 'video', openMv, 'spm-mv-chip');
  barMv.hidden = !mv.has();
  const barRoot = el('footer', { class: 'sp-glass-card spm-bar', 'aria-label': '播放条' },
    el('div', { class: 'spm-np' },
      bar.cover,
      el('div', {}, el('strong', {}, bar.title, bar.pick), el('small', {}, bar.meta)),
      bar.heart,
      iconBtn('more', '更多操作', (e) => { const s = musicPlayer.current(); if (s) openSongMenu(e.currentTarget, s, nowMenuCtx(s)); })),
    el('div', { class: 'spm-mid' },
      el('div', { class: 'spm-ctl' }, bar.shuffle, bar.prev, bar.play, bar.next, bar.repeat),
      el('div', { class: 'spm-prog' }, bar.cur, bar.seek, bar.dur)),
    el('div', { class: 'spm-tools' }, barMv, bar.sleep, bar.volIcon, bar.vol, tabBtn.lyrics, tabBtn.queue, tabBtn.her,
      el('span', { class: 'spm-art-pair' }, makeArt(), makeArtSettings()),
      chip('清爽', 'expand', () => setMode('clean'), 'spm-to-clean')));        // 和清爽界面里的「曲库」对着：都是带字的按钮
  bar.cover.className = '';

  root.append(cleanCol, mv.layer, library.side, library.main, right.root, barRoot);

  function paintToggles() {
    for (const [id, btn] of Object.entries(tabBtn)) btn.classList.toggle('is-active', right.isOpen() && right.tab() === id);
    podQueueChip.classList.toggle('is-active', right.isOpen() && right.tab() === 'queue');
    root.toggleAttribute('data-right-open', right.isOpen());
    spaceRoot()?.setAttribute('data-music-right', right.isOpen() ? 'open' : 'closed');
    spaceRoot()?.toggleAttribute('data-music-lyrics', right.isOpen() && right.tab() === 'lyrics');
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
    if (mode === 'library' && mv.isOpen()) mv.hide();
    if (revealed && !fromPop && before !== mode) { if (mode === 'library') pushHist('mode'); else dropHist(); }
    root.setAttribute('data-mode', mode);
    right.setInlineLyrics(mode === 'clean');
    try { localStorage.setItem(MODE_KEY, mode); } catch { /* 存不了就不记 */ }
    markSpace();
    (mode === 'library' ? offerHostLib : offerHostClean).append(offerNode.root);
    closeSongMenu();
    if (mode === 'library') {
      library.reveal();
      if (window.innerWidth >= 1180) right.show(right.tab()); else right.close();
    } else {
      right.close();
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
    if (mode === 'clean') {
      pod.syncProgress(p);
      stageLyrics.sync(p.time, false, p.playing);
    } else {
      bar.syncProgress(p);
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
        if (onPresenceChange && m.song) onPresenceChange({ songId: m.song.id, label: `同听 · 《${m.song.title}》` });
      }
      return;
    }
    const c = context();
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
    if (force || mode === 'clean') {
      pod.sync(c);
      vinylPod.classList.toggle('is-playing', c.playing);
      stageLyrics.setSong(c.song);
      stageLyrics.sync(lyricPos, force, c.playing);
    } else {
      stageLyrics.pause();
    }
    if (force || mode === 'library') {
      bar.sync(c);
      library.sync(c);
    }
    offerNode.update(c.auto);
    right.sync(c, force);
    if (id !== lastSongId || force) {
      lastSongId = id;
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
    if (right.isOpen()) return 'right';
    if (mode === 'library') return 'library';
    return '';
  }
  function dismissBackLayer() {
    const layer = musicBackLayer();
    if (layer === 'mv') mv.hide();
    else if (layer === 'calibrate-stage') stageLyrics.closeCalibration();
    else if (layer === 'calibrate-right') right.closeCalibration();
    else if (layer === 'right') right.close();
    else if (layer === 'library') setMode('clean');
    else return false;
    return true;
  }
  const onKey = (e) => {
    if (!root.isConnected || !root.getClientRects().length || e.metaKey || e.ctrlKey || e.altKey) return;      // 不在听歌页上就不管
    const t = e.target;
    const tag = (t?.tagName || '').toLowerCase();
    const slider = tag === 'input' && t.type === 'range';
    if ((tag === 'button' || slider) && !root.contains(t)) return;       // 顶栏、弹层里的按钮照常
    const typing = keysShouldYieldToTyping(e);
    if (e.key === 'Escape') {
      // 外壳在捕获阶段已按「回到上一层」收了一层。事件还能到这里、且绑定仍是 Esc 时，再按同一顺序兜一次：
      // 菜单 → 弹层/说话栏 → 校准 → 右栏 → 曲库回清爽。收掉一层就停。改绑之后 Esc 不再关这些层。
      if (e.defaultPrevented || getBinding('global.back') !== 'Escape') return;
      let consumed = false;
      if (songMenuOpen()) { closeSongMenu(); consumed = true; }
      else if (document.querySelector('dialog[open]') || spaceRoot()?.classList.contains('is-chat-summoned')) { /* 先让弹层、对话栏收 */ }
      else if (typing) { /* 打字时不收这一层，也不换页 */ }
      else if (mv.isOpen()) { mv.hide(); consumed = true; }
      else if (mode === 'clean' && stageLyrics.isCalibrating()) { stageLyrics.closeCalibration(); consumed = true; }
      else if (mode === 'library' && right.closeCalibration()) consumed = true;
      else if (right.isOpen()) { right.close(); consumed = true; }
      else if (mode === 'library') { setMode('clean'); consumed = true; }
      if (consumed) e.stopPropagation();
      return;
    }
    if (typing) return;
    // 看 MV 时空格、左右键管的是 MV
    if (mv.isOpen()) {
      if (eventMatchesChord(e, getBinding('music.play'))) mv.key(e, 'toggle');
      else if (!slider && eventMatchesChord(e, getBinding('music.seek_fwd'))) mv.key(e, 'fwd');
      else if (!slider && eventMatchesChord(e, getBinding('music.seek_back'))) mv.key(e, 'back');
      return;
    }
    // 听歌页键位可在设置 → 快捷键改
    if (eventMatchesChord(e, getBinding('music.play'))) { e.preventDefault(); if (musicPlayer.has()) musicPlayer.toggle(); }
    else if (slider) return;                 // 滑块上的左右键是挪滑块
    else if (eventMatchesChord(e, getBinding('music.seek_fwd')) || eventMatchesChord(e, getBinding('music.seek_back'))) {
      if (!musicPlayer.has()) return;
      e.preventDefault();
      const fwd = eventMatchesChord(e, getBinding('music.seek_fwd'));
      musicPlayer.command('seek', { seconds: Math.max(0, musicPlayer.time() + (fwd ? 5 : -5)) });
    } else if (eventMatchesChord(e, getBinding('music.lyrics'))) { if (mode === 'clean') stageLyrics.toggleCalibration(); else right.toggle('lyrics'); }
    else if (eventMatchesChord(e, getBinding('music.queue'))) right.toggle('queue');
  };
  document.addEventListener('keydown', onKey);
  // 按钮上按空格，浏览器会在松开时点它一下：按下时已经当成播放/暂停了，这一下不要
  const onKeyUp = (e) => { if (e.key === ' ' && (e.target?.tagName || '').toLowerCase() === 'button' && root.contains(e.target) && root.getClientRects().length) e.preventDefault(); };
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

  // autocontinue 开关已由 views/os-music.js 的 musicAuto.loadSwitch 统一拉取，不在此重复请求
  offerHostClean.append(offerNode.root);
  syncAll();

  let revealed = false;
  return {
    root,
    reveal() {
      unparkSongArt();
      if (!revealed) { revealed = true; setMode(mode); }      // 第一次进来按上次待的那种摆好；之后右栏开没开听用户的
      else syncAll(true);
      setTimeout(() => { if (root.isConnected) { markSpace(); syncAll(true); } }, 40);   // 挂进页面之后才找得到外壳、量得到歌词区的高度
    },
    hasBackLayer() { return Boolean(musicBackLayer()); },
    dismissBackLayer,
    conceal() {
      mv.hide();        // 离开听歌页：MV 收起，音频接着放
      // 曲绘：2026-11-16 用户「曲绘可以暂时改变所有壁纸」——默认去别的页也留着；2026-11-18「可以选择 曲绘是否一直代替桌面」——
      // 关了「曲绘也盖住其他页面」就先收到幕后，回到听歌页再盖上
      if (!songArtPrefs().everywhere && !songArtPrefs().keep) parkSongArt();
      stageLyrics.pause();
      right.pause();
      // 离开听歌页时忘掉曲库自己记的那几步（浏览器历史不动）：外壳切页也记历史（2026-11-15），
      // 再回来时中间隔着别的页，按旧账 history.go(-n) 会退过头、退到别的页去
      hist.length = 0;
    },
    dispose() {
      unsubArt();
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
      closeSongMenu();
      const sr = spaceRoot();
      sr?.removeAttribute('data-music-mode');
      sr?.removeAttribute('data-music-right');
      offerNode.dispose?.();
    },
  };
}
