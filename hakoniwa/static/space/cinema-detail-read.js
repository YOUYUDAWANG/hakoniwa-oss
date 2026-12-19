import { api, el } from '../lib.js';
import { resolveKeptDetailSelection } from './cinema-mobile-filters.js';

// A series and its selected season form one snapshot. Never publish an item
// with episodes from a different season, even when the secondary read fails.
export async function readCinemaDetail(id, previous, isCurrent) {
  const item = await api(`/api/cinema/item/${encodeURIComponent(id)}`);
  if (!isCurrent()) return null;
  const selection = resolveKeptDetailSelection(item, previous);
  if (selection.needSeasonFetch) {
    const season = await api(`/api/cinema/episodes/${encodeURIComponent(item.id)}/${encodeURIComponent(selection.detailSeason)}`);
    item.episodes = season.episodes;
  }
  return { item, selection };
}

export function cinemaDetailError(error, retry) {
  return el('div', { class: 'sp-cin-note' },
    el('p', { role: 'status' }, `读不到：${error.message}`),
    el('button', { type: 'button', class: 'sp-cin-ghost', onclick: retry }, '重试详情'));
}

// Restore only the choice the viewer was using when the detail actually repainted.
export function paintCinemaDetail(page, parts) {
  const doc = page.ownerDocument;
  const active = doc.activeElement;
  const choice = page.contains(active) && active?.dataset.cinChoice;
  page.replaceChildren(...parts.filter(Boolean));
  if (!choice || doc.activeElement !== doc.body) return;
  const exact = page.querySelector(`[data-cin-choice="${CSS.escape(choice)}"]`);
  const fallback = choice.startsWith('season')
    ? '[data-cin-choice^="season:"][aria-selected="true"]'
    : '[data-cin-choice="source"]';
  (exact || page.querySelector(fallback))?.focus({ preventScroll: true });
}

export function cinemaMatchPreview(d, selected, ask) {
  const version = d.versions?.find(v => v.id === selected) || d.versions?.find(v => v.selected) || d.versions?.[0];
  const identity = [d.name, d.year, d.kind_label, d.tmdb_id && `TMDB ${d.tmdb_id}`].filter(Boolean).join(' · ');
  const scope = d.type === 'Series' ? '当前剧集' : version?.id ? '当前片源' : '当前条目';
  const prompt = `请核对放映厅的${scope}「${identity}」（Emby ${d.id}${version?.id ? `，版本 ${version.id}` : ''}）是否匹配有误。请先给出候选、依据和受影响条目，等我确认再纠正，保留原片和进度。`;
  return el('details', { class: 'sp-cin-match' },
    el('summary', {}, '匹配有误'),
    el('p', {}, identity),
    el('p', {}, `先核对${scope}${version?.label ? `（${version.label}）` : ''}。确认前不改片库和进度。`),
    ask ? el('button', { class: 'sp-cin-ghost', type: 'button', onclick: () => ask({
      area: '放映厅', title: d.name, context: identity, prompt, autoSend: false,
      scope: { area: 'cinema', object: String(d.id) },
    }) }, '起草给小夏的纠错请求') : el('p', {}, prompt));
}
