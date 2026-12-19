import assert from 'node:assert/strict';
import { firstGalleryTile, nextGalleryTile } from '../hakoniwa/static/space/gallery-navigation.js';

// Compare indexed navigation against the original exhaustive scoring, including exact ties.
let seed = 418903;
function rand(n) {
  seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
  return seed % n;
}

function slow(tiles, current, dir) {
  const a = current.getBoundingClientRect(), ax = a.left + a.width / 2, ay = a.top + a.height / 2;
  let best = -1, min = Infinity;
  for (const tile of tiles) {
    const r = tile.getBoundingClientRect();
    if (tile === current || (dir === 'up' ? r.bottom > a.top + 4 : r.top < a.bottom - 4)) continue;
    const dy = r.top + r.height / 2 - ay;
    const score = (dir === 'up' ? -dy : dy) + 3 * Math.abs(r.left + r.width / 2 - ax);
    if (score < min) { min = score; best = Number(tile.dataset.idx); }
  }
  return best;
}

for (let scenario = 0; scenario < 240; scenario++) {
  const columns = Array.from({ length: 1 + rand(8) }, () => ({ children: [] }));
  const tails = columns.map(() => -rand(600));
  const tiles = [];
  for (let i = 0, n = 1 + rand(200); i < n; i++) {
    const col = rand(columns.length), left = col * 143;
    const top = tails[col], height = 1 + (scenario % 2 ? rand(280) : 80), width = 138;
    const r = { top, left, height, width, bottom: top + height };
    const tile = { dataset: { idx: String(i) }, getBoundingClientRect: () => r };
    columns[col].children.push(tile);
    tiles.push(tile);
    tails[col] += height + 2 + rand(12);
  }
  for (let k = 0; k < 12; k++) {
    const current = tiles[rand(tiles.length)], top = rand(1400) - 650;
    assert.equal(firstGalleryTile(columns, top), tiles.findIndex(t => t.getBoundingClientRect().bottom > top));
    assert.equal(nextGalleryTile(columns, current, 'up'), slow(tiles, current, 'up'));
    assert.equal(nextGalleryTile(columns, current, 'down'), slow(tiles, current, 'down'));
  }
}
console.log('gallery navigation matched exhaustive scoring on 8,640 generated checks');
