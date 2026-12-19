// Curated one-shot idea drawer with per-slot lock & reroll; zero quota until user clicks draw.
import { el } from '../lib.js';
import { closeSongMenu, mountManagedMenu } from './music-parts.js';
import { computeFixedPopoverPosition, getFixedContainingBlockOffset, readVisualViewport } from './overlay-primitives.js';

const IDEA_MODES = [
  ['encounter', '意外相遇'],
  ['parallel', '平行世界'],
  ['lyric', '歌词瞬间'],
  ['mystery', '命运盲盒'],
];

const roleSig = (r) => `${r.team}::${r.name}`;

export function openArtIdeaMenu(anchor, { getIdea, onDraw, onStoryFromIdea = null, initialMode = 'encounter', hasSourceArt = false, blindScopes = [], getSongId }) {
  closeSongMenu({ instant: true });
  const popEl = el('div', { class: 'spm-menu spm-art-menu spm-art-popover spm-idea-popover', role: 'dialog', 'aria-label': '曲绘灵感' });
  let mode = initialMode;
  let idea = null;
  let pending = false;
  let closed = false;
  let blindScope = 'all';
  let repriseKeep = 'roles';      // 'roles' | 'style'
  const lockedRoles = new Map();  // roleSig -> role
  let lockedStyle = '';
  let lockedPremise = '';
  let syncVisiblePins = () => {};

  const title = el('strong', { class: 'spm-pop-title' }, '这首歌，还能怎么演？');
  const repriseChoices = new Map([
    ['roles', '保角色 · 换画风'],
    ['style', '保画风 · 换跨作角色'],
  ].map(([key, label]) => [key, el('button', {
    type: 'button', class: 'spm-idea-lock-chip', 'aria-pressed': 'false',
    onclick: () => {
      if (repriseKeep === key) return;
      repriseKeep = key;
      lockedRoles.clear();
      lockedStyle = '';
      roll();
    },
  }, label)]));
  const repriseRow = el('div', { class: 'spm-idea-subrow', hidden: true },
    el('span', { class: 'spm-idea-sub-label' }, '旧作保留'), ...repriseChoices.values());
  const scopeChoices = new Map(blindScopes.map(([key, label]) => [key, el('button', {
    type: 'button', class: 'spm-idea-lock-chip', 'aria-pressed': String(key === blindScope),
    onclick: () => {
      if (pending || key === blindScope) return;
      blindScope = key;
      roll();
    },
  }, label)]));
  const scopeRow = el('div', { class: 'spm-idea-subrow spm-idea-scope', hidden: true, role: 'group', 'aria-label': '本盒画风范围' },
    el('span', { class: 'spm-idea-sub-label' }, '本盒画风'), ...scopeChoices.values());
  const reveal = el('div', { class: 'spm-idea-reveal', 'aria-live': 'polite' });
  const choices = new Map(IDEA_MODES.map(([id, label]) => [id, el('button', {
    type: 'button', 'aria-pressed': 'false',
    onclick: () => {
      if (mode === id) return;
      mode = id;
      lockedPremise = '';
      roll();
    },
  }, label)]));
  const clearLocks = el('button', {
    type: 'button', class: 'spm-pop-link spm-idea-unlock', hidden: true,
    onclick: () => {
      const hadFocus = document.activeElement === clearLocks;
      lockedRoles.clear();
      lockedStyle = '';
      lockedPremise = '';
      syncVisiblePins();
      syncLockChrome();
      if (hadFocus) change.focus({ preventScroll: true });
    },
  }, '恢复全随机');
  const change = el('button', { type: 'button', class: 'spm-pop-link', onclick: () => roll() }, '再抽一个');
  const goStory = onStoryFromIdea ? el('button', {
    type: 'button', class: 'spm-pop-link spm-idea-story-btn', hidden: true,
    onclick: async () => {
      if (!idea || idea.blind || pending) return;
      pending = true;
      paint();
      try {
        const out = await onStoryFromIdea(idea);
        if (out?.ok && !closed) closeSongMenu();
      } finally {
        pending = false;
        if (!closed) paint();
      }
    },
  }, '演成多幕故事') : null;
  const go = el('button', {
    type: 'button', class: 'spm-art-go-btn',
    onclick: async () => {
      if (!idea || pending) return;
      pending = true;
      paint();
      try {
        const out = await onDraw(idea);
        if (out?.ok && out.mode !== 'canceled' && !closed) closeSongMenu();
      } finally {
        pending = false;
        if (!closed) paint();
      }
    },
  }, '画这一张');

  popEl.append(
    title,
    el('div', { class: 'spm-art-chips', role: 'group', 'aria-label': '玩法' }, [...choices.values()]),
    repriseRow,
    scopeRow,
    reveal,
    el('div', { class: 'spm-pop-foot' },
      el('div', { class: 'spm-idea-foot-left' }, change, clearLocks),
      el('div', { class: 'spm-idea-foot-right' }, goStory, go)),
  );

  function hasAnyLock() {
    return lockedRoles.size > 0 || Boolean(lockedStyle) || Boolean(lockedPremise);
  }

  function syncLockChrome() {
    change.textContent = mode === 'lyric' && !lockedPremise ? '换一句 / 再抽' : '再抽一个';
    clearLocks.hidden = idea?.blind || !hasAnyLock();
  }

  function paint() {
    for (const [k, btn] of choices) {
      btn.setAttribute('aria-pressed', String(k === mode));
      btn.disabled = pending;
    }
    repriseRow.hidden = !(mode === 'parallel' && hasSourceArt);
    for (const [key, button] of repriseChoices) {
      button.setAttribute('aria-pressed', String(repriseKeep === key));
      button.disabled = pending;
    }

    scopeRow.hidden = mode !== 'mystery' || !scopeChoices.size;
    for (const [key, button] of scopeChoices) {
      button.setAttribute('aria-pressed', String(key === blindScope));
      button.disabled = pending;
    }

    change.disabled = pending;
    clearLocks.disabled = pending;
    syncLockChrome();
    syncVisiblePins = () => {};
    if (goStory) {
      goStory.hidden = !idea || Boolean(idea.blind);
      goStory.disabled = pending || !idea;
    }
    go.disabled = pending || !idea;
    go.textContent = pending ? '正在提交…' : idea?.blind ? '开画 1 张盲盒' : '画这一张';

    if (idea?.blind) {
      reveal.replaceChildren(
        el('strong', {}, '成图后才揭晓'),
        el('div', {}, '不预告角色、人数、故事或画风。只画一张，不改默认设置。'),
      );
      return;
    }
    if (!idea) {
      reveal.replaceChildren(
        el('strong', {}, '暂时抽不到灵感'),
        el('div', {}, '等角色名单加载后，再试一次。'),
      );
      return;
    }

    const premiseKey = mode === 'lyric' ? (idea.lyricLine || '') : idea.name;
    const rowUpdates = [];
    const pinControl = ({ label, className, title, pinned, toggle, marker = '锁', disabled = false, strong = false }) => {
      const pin = el('span', { class: 'spm-idea-pin', 'aria-hidden': 'true', hidden: true }, marker);
      const button = el('button', {
        type: 'button',
        class: className,
        disabled: pending || disabled,
        onclick: () => {
          toggle();
          syncVisiblePins();
          syncLockChrome();
        },
      }, strong ? el('strong', {}, label) : label, pin);
      rowUpdates.push(() => {
        const on = Boolean(pinned());
        button.setAttribute('aria-pressed', String(on));
        button.title = typeof title === 'function' ? title(on) : title;
        pin.hidden = !on;
      });
      return button;
    };
    const headBtn = pinControl({
      label: idea.name, className: 'spm-idea-title-btn', marker: '已钉', disabled: !premiseKey, strong: true,
      title: on => on ? '已钉住这一幕，再点解锁' : '点一下钉住这一幕，重摇只换别的元素',
      pinned: () => Boolean(lockedPremise && lockedPremise === premiseKey),
      toggle: () => { lockedPremise = lockedPremise === premiseKey ? '' : premiseKey; },
    });

    const chips = el('div', { class: 'spm-idea-slot-row', role: 'group', 'aria-label': '点选钉住喜欢的元素' },
      ...idea.roles.map((role) => {
        const sig = roleSig(role);
        return pinControl({
          label: role.name, className: 'spm-idea-lock-chip',
          title: `${role.work} · ${role.unit}（点选钉住角色，再抽不换掉）`,
          pinned: () => lockedRoles.has(sig),
          toggle: () => {
            if (lockedRoles.has(sig)) lockedRoles.delete(sig);
            else lockedRoles.set(sig, role);
          },
        });
      }),
      pinControl({
        label: idea.style[1], className: 'spm-idea-lock-chip is-style',
        title: '点选钉住画风，再抽只换角色与剧本',
        pinned: () => lockedStyle === idea.style[0],
        toggle: () => { lockedStyle = lockedStyle === idea.style[0] ? '' : idea.style[0]; },
      }),
    );
    syncVisiblePins = () => { for (const update of rowUpdates) update(); };
    syncVisiblePins();

    reveal.replaceChildren(
      headBtn,
      chips,
      el('div', { class: 'spm-idea-note' }, idea.note),
    );
  }

  function roll() {
    if (pending) return;
    const isMystery = mode === 'mystery';
    idea = getIdea(mode, {
      locked: isMystery ? [] : [...lockedRoles.values()],
      lockedStyle: isMystery ? '' : lockedStyle,
      lockedPremise: isMystery ? '' : lockedPremise,
      repriseKeep,
      blindScope,
    });
    paint();
  }
  roll();

  const originSongId = getSongId?.();
  const closeStaleIdea = () => {
    if (closed || String(getSongId?.() ?? '') === String(originSongId ?? '')) return;
    // The stage shortcut can disappear when the next song places lyrics on its side.
    // Restore only focus owned by this drawer, never focus moved by a new click.
    const controlledFocus = popEl.contains(document.activeElement);
    const fallback = anchor.classList.contains('spm-stage-idea-entry')
      ? anchor.closest('.spm-root')?.querySelector('.sp-vinyl-pod .spm-song-art-more')
      : null;
    closeSongMenu({ instant: true });
    if (controlledFocus && fallback?.getClientRects().length) fallback.focus({ preventScroll: true });
  };
  window.addEventListener('nijika-music-change', closeStaleIdea);
  mountManagedMenu(popEl, anchor, {
    placeFn: () => {
      const viewport = readVisualViewport();
      const stageEntry = anchor.classList.contains('spm-stage-idea-entry');
      if (!anchor.isConnected || !anchor.getClientRects().length) {
        popEl.style.visibility = 'hidden';
        const fallback = anchor.closest('.spm-root')?.querySelector('.sp-vinyl-pod .spm-song-art-more');
        queueMicrotask(() => {
          if (closed) return;
          closeSongMenu({ instant: true });
          if (fallback?.getClientRects().length) fallback.focus({ preventScroll: true });
        });
        return;
      }
      const nav = anchor.closest('.hk-space-root')?.querySelector('.sp-topbar')?.getBoundingClientRect().bottom || 0;
      popEl.style.width = `${Math.min(392, viewport.width - 16)}px`;
      const pos = computeFixedPopoverPosition({
        anchorRect: anchor.getBoundingClientRect(),
        hostRect: anchor.closest('.sp-vinyl-pod, .spm-bar')?.getBoundingClientRect(),
        popWidth: popEl.offsetWidth,
        popHeight: popEl.scrollHeight,
        maxHeight: 420,
        minTop: nav + 8,
        viewport,
        preferredSide: stageEntry ? 'bottom' : 'top',
        align: stageEntry ? 'start' : 'end',
        centerX: viewport.width <= 560,
        containingBlockOffset: getFixedContainingBlockOffset(popEl),
      });
      Object.assign(popEl.style, {
        left: `${pos.left}px`,
        top: `${pos.top}px`,
        maxHeight: `${pos.maxHeight}px`,
        transformOrigin: `${stageEntry ? 'left' : 'center'} ${pos.side === 'top' ? 'bottom' : 'top'}`,
      });
    },
    autoFocus: true,
    entryMotion: 'out',
    onCleanup: () => {
      closed = true;
      window.removeEventListener('nijika-music-change', closeStaleIdea);
    },
  });
}
