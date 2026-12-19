// 统一歌词视图组件（2026-11-11 音乐模块重构）：
// 主页左下角壁纸歌词、顶栏迷你浮层歌词、音乐库窗口右栏歌词共用同一个实例结构与滚动状态机。
// 解决四个历史根因：
// 1. 容器内平滑居中滚动（scroller 设 position: relative，不误减 scroller.offsetTop）；
// 2. 异步拉回歌词后立即按当前秒数对齐（暂停时打开也能跳到当前句）；
// 3. 手动滚轮设 12px 阈值防触控板抖动，停手 4 秒自动恢复跟随，换歌/重开/点按跳秒必重置 following；
// 4. 增量更新 .is-current，不拆装滚动容器，容器高度变化或显隐切换时自动重新居中。
import { el } from '../lib.js';

export function createLyricsView({
  fetchLyrics,
  onSeek = () => {},
  getPosition = () => 0,
  variant = 'panel',
  autoResumeMs = 4000,
  wheelThreshold = 12,
  reducedMotion = () => typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion: reduce)').matches,
} = {}) {
  let disposed = false;
  let generation = 0;
  let songId = '';
  let loaded = false;
  let synced = false;
  let lines = [];
  let lineNodes = [];
  let activeIndex = -1;
  let lastScrolledIndex = -1;
  let lastBoxHeight = 0;
  let following = true;
  let resumeTimer = null;
  let touchStartY = null;
  let retryButton = null;

  const note = el('div', { class: 'om-lyrics-note', hidden: true }, '纯文本歌词 · 暂无时间轴');
  const scroller = el('div', { class: 'om-lyrics-scroll', tabindex: '-1' });
  const statusText = el('p', { class: 'om-lyrics-empty', role: 'status' });
  const followBtn = el('button', {
    type: 'button',
    class: 'om-lyrics-follow',
    hidden: true,
    onclick: () => resumeFollow(false),
  }, '回到当前句');
  const root = el('div', { class: `om-lyrics-view is-${variant}` }, note, scroller, followBtn);

  function clearResumeTimer() {
    if (resumeTimer) {
      clearTimeout(resumeTimer);
      resumeTimer = null;
    }
  }

  function updateFollowUi() {
    followBtn.hidden = following || !synced || activeIndex < 0;
  }

  function scrollToLine(index, instant = false, measured = null) {
    const node = lineNodes[index];
    const boxH = measured ? measured.boxH : (scroller.clientHeight || 0);
    if (!node || boxH <= 0) return false;
    const lineH = measured ? measured.lineH : (node.clientHeight || 0);
    const offTop = measured ? measured.offsetTop : (node.offsetTop || 0);
    const top = Math.max(0, Math.round(offTop - boxH / 2 + lineH / 2));
    scroller.scrollTo({ top, behavior: instant || reducedMotion() ? 'auto' : 'smooth' });
    lastScrolledIndex = index;
    lastBoxHeight = boxH;
    return true;
  }

  function resumeFollow(instant = false) {
    clearResumeTimer();
    following = true;
    updateFollowUi();
    if (synced && activeIndex >= 0) scrollToLine(activeIndex, instant);
  }

  function detachFollow() {
    if (!synced || !lineNodes.length) return;
    following = false;
    updateFollowUi();
    clearResumeTimer();
    if (autoResumeMs > 0) {
      resumeTimer = setTimeout(() => {
        if (!disposed) resumeFollow(false);
      }, autoResumeMs);
      resumeTimer.unref?.();
    }
  }

  scroller.addEventListener('wheel', (e) => {
    if (Math.abs(Number(e.deltaY) || 0) < wheelThreshold) return;
    detachFollow();
  }, { passive: true });

  scroller.addEventListener('touchstart', (e) => {
    touchStartY = e.touches?.[0]?.clientY ?? null;
  }, { passive: true });

  scroller.addEventListener('touchmove', (e) => {
    const y = e.touches?.[0]?.clientY;
    if (touchStartY == null || y == null) return;
    if (Math.abs(y - touchStartY) >= wheelThreshold) {
      touchStartY = y;
      detachFollow();
    }
  }, { passive: true });

  function sync(positionSec = getPosition(), { forceScroll = false, instant = false } = {}) {
    if (disposed || !synced || !lineNodes.length) return;
    const ms = Math.max(0, Number(positionSec) || 0) * 1000;
    let at = -1;
    for (let i = 0; i < lines.length; i++) {
      if (lines[i].t != null && lines[i].t <= ms) at = i;
    }
    const changed = at !== activeIndex;
    // 先集中读取布局高度与目标行位置，再集中修改 class / 触发滚动，避免读写交错强制同步回流
    let measured = null;
    if (following && at >= 0) {
      const boxH = scroller.clientHeight || 0;
      if (boxH > 0 && (forceScroll || at !== lastScrolledIndex || Math.abs(boxH - lastBoxHeight) > 8)) {
        const node = lineNodes[at];
        if (node) measured = { boxH, lineH: node.clientHeight || 0, offsetTop: node.offsetTop || 0 };
      }
    }
    if (changed) {
      const prev = activeIndex;
      if (prev < 0) {
        for (let i = 0; i < lineNodes.length; i++) {
          lineNodes[i].classList.toggle('is-current', i === at);
          lineNodes[i].classList.toggle('is-past', at >= 0 && i < at);
        }
      } else {
        const lo = Math.max(0, Math.min(prev, Math.max(at, 0)));
        const hi = Math.min(lineNodes.length - 1, Math.max(prev, Math.max(at, 0)));
        for (let i = lo; i <= hi; i++) {
          lineNodes[i].classList.toggle('is-current', i === at);
          lineNodes[i].classList.toggle('is-past', at >= 0 && i < at);
        }
      }
      activeIndex = at;
      updateFollowUi();
    }
    if (measured) {
      scrollToLine(at, instant, measured);
    }
  }

  function setStatusMessage(text, retrySong = null, retrying = false) {
    lineNodes = [];
    activeIndex = -1;
    lastScrolledIndex = -1;
    note.hidden = true;
    updateFollowUi();
    if (statusText.parentNode !== scroller) scroller.replaceChildren(statusText);
    statusText.textContent = text;
    if (!retrySong) {
      retryButton?.remove();
      retryButton = null;
      return;
    }
    if (!retryButton) {
      retryButton = el('button', {
        type: 'button',
        class: 'om-lyrics-retry',
        onclick: () => {
          if (retryButton?.getAttribute('aria-disabled') === 'true') return;
          void load(retrySong, { force: true });
        },
      }, '重试');
      scroller.append(retryButton);
    }
    if (retrying) retryButton.setAttribute('aria-disabled', 'true');
    else retryButton.removeAttribute('aria-disabled');
  }

  async function load(song, { force = false } = {}) {
    if (disposed) return;
    const nextId = song?.id || '';
    if (!nextId) {
      generation++;
      songId = '';
      loaded = false;
      synced = false;
      lines = [];
      clearResumeTimer();
      following = true;
      setStatusMessage('还没有正在播放的歌曲');
      return;
    }
    if (!force && nextId === songId && loaded) {
      reveal();
      return;
    }
    const token = ++generation;
    const keepRetry = nextId === songId && retryButton;
    songId = nextId;
    loaded = false;
    synced = false;
    lines = [];
    clearResumeTimer();
    following = true;
    setStatusMessage('正在读取歌词…', keepRetry ? song : null, true);
    try {
      const result = await fetchLyrics(nextId);
      if (disposed || token !== generation) return;
      // 共享歌词读取用 null 表示请求失败；成功的空歌词是一个对象。
      if (result == null) {
        setStatusMessage('歌词暂时读不到', song);
        return;
      }
      const restoreFocus = retryButton && document.activeElement === retryButton;
      loaded = true;
      const rawLines = Array.isArray(result?.lines) ? result.lines : [];
      // 过滤 LRC 间奏空行（text 为空串），避免迷你播放器把空行画成「♪」或带出历史缓存误贴的重复译文
      lines = rawLines.filter((ln) => ln && String(ln.text || '').trim());
      synced = Boolean(result?.synced) && lines.some((ln) => ln && ln.t != null);
      activeIndex = -1;
      lastScrolledIndex = -1;
      lastBoxHeight = 0;
      if (!lines.length) {
        setStatusMessage('这首歌还没有歌词');
        if (restoreFocus) scroller.focus({ preventScroll: true });
        return;
      }
      note.hidden = synced;
      retryButton = null;
      if (synced) {
        const lineClass = variant === 'desktop' ? 'om-lyric-line omw-line' : 'om-lyric-line';
        lineNodes = lines.map((ln) => {
          const sub = typeof ln.sub === 'string' ? ln.sub.trim() : '';
          return el('button', {
            type: 'button',
            class: lineClass,
            disabled: ln.t == null,
            onclick: () => {
              if (ln.t == null) return;
              clearResumeTimer();
              following = true;
              updateFollowUi();
              onSeek(ln.t / 1000);
            },
          }, sub
            ? [el('span', { class: 'om-lyric-main' }, ln.text || '♪'), el('small', { class: 'om-lyric-sub' }, sub)]
            : (ln.text || '♪'));
        });
        scroller.replaceChildren(...lineNodes);
        scroller.scrollTop = 0;
        sync(getPosition(), { forceScroll: true, instant: true });
      } else {
        lineNodes = [];
        updateFollowUi();
        scroller.replaceChildren(
          el('div', { class: 'om-lyrics-plain-body' },
            ...lines.map((ln) => {
              const sub = typeof ln.sub === 'string' ? ln.sub.trim() : '';
              return el('p', { class: 'om-lyric-plain' }, sub
                ? [el('span', { class: 'om-lyric-main' }, ln.text || ' '), el('small', { class: 'om-lyric-sub' }, sub)]
                : (ln.text || ' '));
            })),
        );
        scroller.scrollTop = 0;
      }
      if (restoreFocus) scroller.focus({ preventScroll: true });
    } catch {
      if (disposed || token !== generation) return;
      loaded = false;
      setStatusMessage('歌词暂时读不到', song);
    }
  }

  function reveal() {
    if (disposed) return;
    clearResumeTimer();
    following = true;
    updateFollowUi();
    if (synced && lineNodes.length) {
      sync(getPosition(), { forceScroll: true, instant: true });
    }
  }

  return {
    root,
    scroller,
    load,
    sync,
    reveal,
    isFollowing: () => following,
    isSynced: () => synced,
    dispose() {
      disposed = true;
      generation++;
      clearResumeTimer();
    },
  };
}
