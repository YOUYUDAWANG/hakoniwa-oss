// Spotlight dismissals return to their opener, not to the document.
export function createGallerySpotFocus(input, fallback) {
  let opener = null;
  let frame = 0;
  return {
    open(target) {
      opener ??= target ?? fallback;
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => { input.focus(); input.select(); });
    },
    close(restoreFocus) {
      cancelAnimationFrame(frame);
      // A hidden input must not consume the next grid key.
      if (document.activeElement === input) input.blur();
      const target = opener === document.body || !opener?.getClientRects().length ? fallback : opener;
      opener = null;
      if (restoreFocus && target.getClientRects().length) target.focus({ preventScroll: true });
    },
  };
}

export function renderGallerySpotRows({
  spotList, typed, source, mineQ, minePool, matchMineItem, recent, suggestions,
  spotSel, glyph, el, onClearRecent, onPick, onSelect,
}) {
  const spotRows = [];
  const rows = [];
  if (source === 'mine') {
    const seenNames = new Set();
    const hits = [];
    if (typed) {
      for (const it of minePool) {
        if (!matchMineItem(it, typed)) continue;
        const label = it.name || '';
        if (!label || seenNames.has(label)) continue;
        seenNames.add(label);
        hits.push(it);
        if (hits.length >= 12) break;
      }
      spotRows.push({ q: typed });
      rows.push(el('div', { class: 'gx-spot-head' }, '搜索'));
      rows.push({ q: typed, node: [glyph('search'), el('span', {}, typed)] });
      if (hits.length) {
        rows.push(el('div', { class: 'gx-spot-head' }, '匹配'));
        for (const it of hits) { spotRows.push({ q: it.name }); rows.push({ q: it.name, node: [glyph('search'), el('span', {}, it.name)] }); }
      }
    } else {
      if (mineQ) {
        rows.push(el('div', { class: 'gx-spot-head' }, '当前筛选'));
        spotRows.push({ q: '' });
        rows.push({ q: '', node: [glyph('close'), el('span', {}, `清除「${mineQ}」`)] });
      }
      if (recent.length) {
        rows.push(el('div', { class: 'gx-spot-head' }, '最近', el('button', { type: 'button', class: 'gx-spot-clear', onclick: onClearRecent }, '清除')));
        for (const r of recent) { spotRows.push({ q: r }); rows.push({ q: r, node: [glyph('clock'), el('span', {}, r)] }); }
      } else if (!mineQ) {
        rows.push(el('p', { class: 'gx-spot-empty' }, '输入关键词搜全部壁纸、画作和曲绘，回车查看'));
      }
    }
  } else if (typed) {
    spotRows.push({ q: typed });
    rows.push(el('div', { class: 'gx-spot-head' }, '搜索'));
    rows.push({ q: typed, node: [glyph('search'), el('span', {}, typed)] });
    if (suggestions.length) rows.push(el('div', { class: 'gx-spot-head' }, '标签'));
    for (const t of suggestions) {
      spotRows.push({ q: t.name });
      rows.push({ q: t.name, node: [glyph('tag'), el('span', {}, t.name), t.translated && t.translated !== t.name ? el('small', {}, t.translated) : null] });
    }
  } else if (recent.length) {
    rows.push(el('div', { class: 'gx-spot-head' }, '最近', el('button', { type: 'button', class: 'gx-spot-clear', onclick: onClearRecent }, '清除')));
    for (const r of recent) { spotRows.push({ q: r }); rows.push({ q: r, node: [glyph('clock'), el('span', {}, r)] }); }
  } else {
    rows.push(el('p', { class: 'gx-spot-empty' }, source === 'pixiv' ? '输入作品名、标签或画师，回车搜索' : '输入关键词，回车搜索'));
  }
  let sel = spotSel;
  if (sel >= spotRows.length) sel = spotRows.length - 1;
  if (sel < 0 && spotRows.length) sel = 0;
  const syncSel = () => spotList.querySelectorAll('.gx-spot-item').forEach((n, i) => {
    const on = i === sel; n.classList.toggle('is-sel', on); n.setAttribute('aria-selected', String(on));
  });
  let k = -1;
  spotList.replaceChildren(...rows.map((r) => {
    if (r instanceof Node) return r;
    const idx = ++k;
    return el('button', {
      type: 'button', role: 'option', class: `gx-spot-item${idx === sel ? ' is-sel' : ''}`, 'aria-selected': String(idx === sel),
      onpointermove: () => { if (sel !== idx) { sel = idx; onSelect(idx); syncSel(); } },
      onclick: () => onPick(r.q),
    }, ...r.node);
  }));
  return { spotRows, spotSel: sel };
}
