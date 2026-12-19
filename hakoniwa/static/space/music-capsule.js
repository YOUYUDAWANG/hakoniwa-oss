// 顶栏的音乐胶囊（2026-11-12）：人在当下台面、全景视界、自留地时，歌还在放，但原来没有任何控制。
// 这里放一个小胶囊：播放 / 暂停、下一首。没在放歌时不出现，在听歌页里也不出现（那里有完整的播控）。
// 封面和歌名原来也在这里，同一天挪到了左上角那条顶栏歌词里（music-topline.js）；点那里弹出悬浮音乐小组件。

import { el } from '../lib.js';
import { spIcon } from './space-icons.js';
import { musicPlayer } from '../views/os-music.js';

// inline：宽屏上跟在左上角歌名后面的那一份（2026-11-22）。平时收着，鼠标移到歌名那一块才滑出来；
// 这时右上角那一份不显示，顶栏右边少两颗图标。窄屏和触屏没有悬停，仍用右上角那一份。
export function createMusicCapsule({ inline = false } = {}) {
  // 不用原生 title：悬停灰提示嫌廉价（ref）
  const play = el('button', { type: 'button', class: 'sp-icon-btn', 'aria-label': '播放', onclick: () => musicPlayer.toggle() }, spIcon('play'));
  const next = el('button', { type: 'button', class: 'sp-icon-btn', 'aria-label': '下一首', onclick: () => musicPlayer.next() }, spIcon('next'));
  const root = el('div', { class: inline ? 'spm-capsule-inline' : 'spm-capsule', role: 'group', 'aria-label': '正在放的歌', hidden: true }, play, next);
  let key = '';

  function sync() {
    const s = musicPlayer.meta();
    const song = s.song, playing = s.status === 'playing';
    const k = `${song?.id || ''}|${playing}`;
    if (k === key) return;
    key = k;
    root.hidden = !song;
    if (!song) return;
    play.replaceChildren(spIcon(playing ? 'pause' : 'play'));
    play.setAttribute('aria-label', playing ? '暂停' : '播放');
  }
  window.addEventListener('nijika-music-change', sync);
  sync();
  return { root, dispose() { window.removeEventListener('nijika-music-change', sync); } };
}


// The responsive header swaps two copies of the same controls. Chromium can
// blur the outgoing button before the window's resize event is delivered.
export function linkMusicCapsuleFocus(wide, compact) {
  const layout = matchMedia('(min-width: 1081px) and (hover: hover)');
  for (const [from, to, targetIsWide] of [[wide.root, compact.root, false], [compact.root, wide.root, true]]) {
    from.addEventListener('focusout', (event) => {
      const index = [...from.children].indexOf(event.target);
      if (event.relatedTarget || index < 0 || layout.matches !== targetIsWide || from.getClientRects().length) return;
      requestAnimationFrame(() => {
        const next = to.children[index];
        const canRestore = document.activeElement === document.body && document.hasFocus();
        if (canRestore && layout.matches === targetIsWide && next?.getClientRects().length) {
          next.focus({ preventScroll: true });
        }
      });
    });
  }
}
