import { el } from '../lib.js';

export function resolveKeptDetailSelection(d, { keep = false, prevSeason = null, prevVersion = '' } = {}) {
  const versions = Array.isArray(d?.versions) ? d.versions : [];
  const seasons = Array.isArray(d?.seasons) ? d.seasons : [];
  const defaultVersion = versions.find((v) => v.selected)?.id || versions[0]?.id || '';
  const defaultSeason = d?.season_id || null;
  const keepVersion = Boolean(keep && prevVersion && versions.some((v) => v.id === prevVersion));
  const keepSeason = Boolean(keep && prevSeason && seasons.some((s) => s.id === prevSeason));
  const detailSeason = keepSeason ? prevSeason : defaultSeason;
  const detailVersion = keepVersion ? prevVersion : defaultVersion;
  return {
    defaultVersion,
    defaultSeason,
    detailSeason,
    detailVersion,
    needSeasonFetch: Boolean(keepSeason && prevSeason !== defaultSeason),
  };
}

export function buildDetailVersionReset(versions, currentVersion, onReset) {
  const defaultVer = versions.find((v) => v.selected)?.id || versions[0]?.id || '';
  if (!currentVersion || currentVersion === defaultVer) return null;
  return el('button', { type: 'button', class: 'sp-cin-ghost', 'data-cin-choice': 'source-reset', onclick: () => onReset(defaultVer) }, '恢复默认版本');
}

export function buildDetailSeasonReset(d, currentSeason, onPick) {
  if (!d?.season_id || !currentSeason || currentSeason === d.season_id) return null;
  if (!(d.seasons || []).some((s) => s.id === d.season_id)) return null;
  return el('button', { type: 'button', class: 'sp-cin-cat is-small', 'data-cin-choice': 'season-reset', onclick: () => onPick(d.season_id) }, '回到默认季');
}

// Keep the controls mounted: changing a filter must not move keyboard focus back to the page.
export function bindCinemaFilterButtons(root, options, pick) {
  const buttons = options.map(([value, label]) => el('button', {
    type: 'button', class: 'sp-cin-cat is-small', onclick: () => pick(value),
  }, label));
  root.replaceChildren(...buttons);
  return (current) => buttons.forEach((button, index) => {
    const selected = options[index][0] === current;
    button.classList.toggle('is-active', selected);
    const pressed = String(selected);
    if (button.getAttribute('aria-pressed') !== pressed) button.setAttribute('aria-pressed', pressed);
  });
}

export function createCinemaMobileFilters({ watch, sorts, change }) {
  const option = ([value, label]) => el('option', { value }, label);
  const selects = {};
  const field = (key, name, values) => {
    const select = el('select', { onchange: () => { change({ [key]: select.value }); sync({}); } }, ...values.map(option));
    selects[key] = select;
    return el('label', {}, el('span', {}, name), select);
  };
  const watched = field('watchedFilter', '观看状态', watch);
  const sort = field('sort', '排序', sorts);
  const genre = field('genreFilter', '类型', []);
  const summaryStatus = el('span', { class: 'sp-cin-refine-state' });
  const resetBtn = el('button', {
    type: 'button',
    class: 'sp-cin-cat is-small',
    hidden: true,
    onclick: () => {
      const hadFocus = document.activeElement === resetBtn;
      change({ watchedFilter: '', genreFilter: '', sort: sorts[0][0] });
      sync({ watchedFilter: '', genreFilter: '', sort: sorts[0][0] });
      if (hadFocus) root.querySelector('summary')?.focus({ preventScroll: true });
    },
  }, '恢复默认');
  const root = el('details', { class: 'sp-cin-refine' },
    el('summary', {}, el('span', {}, '筛选与排序'), summaryStatus),
    el('div', { class: 'sp-cin-refine-fields' }, watched, sort, genre, resetBtn));
  function sync(state) {
    for (const [key, select] of Object.entries(selects)) {
      if (key in state && select.value !== state[key]) select.value = state[key];
    }
    const status = watch.find(([key]) => key && key === selects.watchedFilter.value)?.[1];
    const ordering = sorts.find(([key]) => key !== sorts[0][0] && key === selects.sort.value)?.[1];
    resetBtn.hidden = !(status || selects.genreFilter.value || ordering);
    summaryStatus.textContent = [status, selects.genreFilter.value, ordering].filter(Boolean).join(' · ');
  }
  return {
    root, sync,
    genres(list, current) {
      genre.hidden = !list.length;
      selects.genreFilter.replaceChildren(...[['', '全部类型'], ...list.map((name) => [name, name])].map(option));
      sync({ genreFilter: current });
    },
  };
}
