import { api, el, post, toast } from '../lib.js';
import { CAST_LINEUPS_KEY, lineupKey, readLineupShelf, resolveLineup } from './music-art-casts.js';

const path = '/api/music/song-art/lineups';

function readResult(result) {
  if (!result?.ok || !Array.isArray(result.lineups)) throw new Error(result?.error || '同步阵容失败');
  return result.lineups;
}

export async function loadSavedLineups(onHistory) {
  const raw = await api(typeof onHistory === 'function' ? `${path}?history=1` : path);
  const lineups = readResult(raw);
  if (typeof onHistory === 'function') onHistory({ history: Array.isArray(raw.history) ? raw.history : [] });
  return lineups;
}

export async function changeSavedLineup(operation, roles) {
  return readResult(await post(path, { operation, roles }));
}

export function createLineupShelf({ enabled, getGroups, onPick, refresh }) {
  let account = [], local = enabled ? readLineupShelf() : [], history = [];
  let loading = false, loaded = false, changing = false, expanded = false, signature = '', version = 0;
  let failed = false, retried = false;
  const chips = el('div', { class: 'spm-art-chips', id: 'spm-lineup-shelf' });
  const more = el('button', { type: 'button', class: 'spm-pop-link', hidden: true,
    'aria-expanded': 'false', 'aria-controls': 'spm-lineup-shelf',
    onclick: () => { expanded = !expanded; paint(); },
  });
  const status = el('span', { role: 'status', hidden: true });
  const retry = el('button', { type: 'button', class: 'spm-pop-link', hidden: true,
    onclick: () => ensure({ manual: true }),
  }, '重试账号收藏');
  const root = el('div', { class: 'spm-cast-row', role: 'group', 'aria-label': '收藏阵容', hidden: true, tabindex: '-1',
    'aria-description': '收藏随账号同步；旧版的本机收藏可按组同步',
  }, el('span', { class: 'spm-cast-category' }, '收藏阵容'), el('div', {}, chips, more, status, retry));

  const hasSaved = roles => account.some(pair => lineupKey(pair) === lineupKey(roles));
  const hasLocal = roles => local.some(pair => lineupKey(pair) === lineupKey(roles));
  function forget(roles) {
    const key = lineupKey(roles);
    const next = readLineupShelf().filter(pair => lineupKey(pair) !== key);
    try { localStorage.setItem(CAST_LINEUPS_KEY, JSON.stringify(next)); }
    catch { toast('没能更新本机收藏'); return false; }
    local = next;
    return true;
  }
  function ensure({ manual = false } = {}) {
    if (!enabled || loading || changing || (manual ? !failed : loaded)) return;
    loading = true;
    loaded = true; // Never issue another read merely because a paint follows a failure.
    if (manual) { retried = true; paint(); }
    const from = version;
    loadSavedLineups((result) => { if (from === version) history = result.history; })
      .then((lineups) => {
        if (from !== version) return;
        account = lineups;
        failed = false;
      }).catch(() => { if (from === version) failed = true; }).finally(() => {
        const moveFocus = manual && !failed && document.activeElement === retry;
        loading = false;
        refresh();
        if (moveFocus && !root.hidden) (chips.firstElementChild || root).focus({ preventScroll: true });
      });
  }
  async function save(lineup, { onlyAdd = false } = {}) {
    if (changing || !resolveLineup(lineup, getGroups())) return;
    const roles = lineup.map(({ team, name }) => ({ team, name }));
    const already = hasSaved(roles);
    if (onlyAdd && already) return;
    changing = true;
    refresh();
    try {
      const next = await changeSavedLineup(already ? 'remove' : 'add', roles);
      version += 1;
      account = next;
      if (hasLocal(roles)) forget(roles);  // only after this explicit successful action
    } catch {
      toast('没能更新收藏阵容，请重试');
    } finally {
      changing = false;
      refresh();
    }
  }
  function paint() {
    const groups = getGroups();
    const accountKeys = new Set(account.map(lineupKey));
    const visible = [...account.map(roles => ({ roles, local: false })),
      ...local.filter(roles => !accountKeys.has(lineupKey(roles))).map(roles => ({ roles, local: true })),
    ].map(({ roles, local }) => ({ pair: resolveLineup(roles, groups), local })).filter(({ pair }) => pair);
    const shown = expanded ? visible : visible.slice(0, 3);
    const next = JSON.stringify(shown);
    root.hidden = !visible.length && !failed && !retried;
    retry.hidden = !failed;
    const unavailable = String(loading || changing);
    if (retry.getAttribute('aria-disabled') !== unavailable) retry.setAttribute('aria-disabled', unavailable);
    const message = failed
      ? (loading ? '正在读取账号收藏…' : '暂时读不到账号收藏。')
      : (retried && !account.length ? '账号还没有收藏阵容。' : retried && !visible.length ? '已读到收藏，当前名单没有匹配的角色。' : '');
    status.hidden = !message;
    if (status.textContent !== message) status.textContent = message;
    more.hidden = visible.length <= 3;
    more.setAttribute('aria-expanded', String(expanded));
    more.textContent = expanded ? '收起阵容' : `查看全部 ${visible.length} 组`;
    if (next === signature) return;
    signature = next;
    chips.replaceChildren(...shown.map(({ pair, local }) => el('button', {
      type: 'button', title: pair.map(role => role.unit).join(' × '), onclick: () => onPick(pair),
    }, pair.map(role => role.name).join(' × ') + (local ? ' · 本机' : ''))));
  }
  return { root, ensure, save, paint, forget, hasSaved, hasLocal, busy: () => changing, history: () => history };
}
