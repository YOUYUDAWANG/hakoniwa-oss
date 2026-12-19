/** Find the first tile passing a monotone boundary in the live column. */
function lowerBound(tiles, passes) {
  let low = 0, high = tiles.length;
  while (low < high) {
    const i = (low + high) >>> 1;
    if (passes(tiles[i].getBoundingClientRect())) high = i;
    else low = i + 1;
  }
  return low;
}

function indexOf(tile) {
  return tile ? Number(tile.dataset.idx) : -1;
}

/** Columns are top-to-bottom. Keep "first" in feed order, not DOM column order. */
export function firstGalleryTile(columns, top) {
  let best = Infinity;
  for (const { children } of columns) {
    const i = lowerBound(children, (r) => r.bottom > top);
    if (children[i]) best = Math.min(best, indexOf(children[i]));
  }
  return Number.isFinite(best) ? best : -1;
}

/**
 * Within a column the tile centers have the same x, and y is monotone.
 * Only the nearest eligible tile in each column can win the existing scoring rule.
 * Read current geometry rather than caching positions across resize or scroll.
 */
export function nextGalleryTile(columns, current, dir) {
  const a = current.getBoundingClientRect(), ax = a.left + a.width / 2, ay = a.top + a.height / 2;
  const up = dir === 'up';
  let best = -1, bestScore = Infinity;
  for (const { children } of columns) {
    let i = up ? lowerBound(children, r => r.bottom > a.top + 4) - 1
      : lowerBound(children, r => r.top >= a.bottom - 4);
    if (children[i] === current) i += up ? -1 : 1;
    const candidate = children[i];
    if (!candidate) continue;
    const b = candidate.getBoundingClientRect(), dx = b.left + b.width / 2 - ax, dy = b.top + b.height / 2 - ay;
    const score = (up ? -dy : dy) + Math.abs(dx) * 3;
    const idx = indexOf(candidate);
    if (score < bestScore || (score === bestScore && idx < best)) {
      bestScore = score; best = idx;
    }
  }
  return best;
}
