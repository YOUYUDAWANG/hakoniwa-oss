// 工坊 · 全局状态板（思路取自 kettu 的看板，2026-12-13）
// 各台机器上的会话按「在跑 / 等你 / 已完成」三栏排开，栏内按机器分组，子任务挂在父会话下。
// 严守后端规范第 1 条：分栏、原因、「多久以前」都由 /api/t3/board 算好，这里只照着画；
// 读不到就写读不到，不回落成空看板。

import { api, el } from '../lib.js';
import { isFixtureMode } from './space-api.js';

const LANE_TONE = { running: 'is-live', waiting: 'is-warn', done: 'is-done', unknown: 'is-muted' };

export async function fetchWorkshopBoard() {
  if (isFixtureMode()) {
    return { ok: false, unavailable: true, detail: '演示环境未连接实时工作台', lanes: [], counts: {} };
  }
  try {
    return await api('/api/t3/board');
  } catch (err) {
    return { ok: false, unavailable: true, detail: err?.message || '状态板暂时读不到', lanes: [], counts: {} };
  }
}

function clockLabel(iso) {
  const ts = Date.parse(iso || '');
  if (!Number.isFinite(ts)) return '';
  const d = new Date(ts);
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
}

function machineDot(online) {
  const state = online === true ? 'is-online' : online === false ? 'is-offline' : 'is-unknown';
  const label = online === true ? '在线' : online === false ? '离线' : '在线状态未知';
  return el('span', { class: `sp-wb-dot ${state}`, title: label, 'aria-label': label });
}

/**
 * @param {{ onOpenThread?: (opts: { threadId: string, envId: string }) => void }} [opts]
 */
export function createWorkshopBoard({ onOpenThread = null } = {}) {
  const summary = el('summary', { class: 'sp-wb-summary' });
  const body = el('div', { class: 'sp-wb-body' });
  const root = el('details', { class: 'sp-wb', open: !matchMedia('(max-width: 743px)').matches, 'aria-label': '全局状态' }, summary, body);
  let board = null;
  let loading = false;
  let request = 0;

  function open(it) {
    if (typeof onOpenThread === 'function') onOpenThread({ threadId: it.thread_id, envId: it.environment_id });
  }

  function row(it, { child = false } = {}) {
    const meta = [it.project, it.provider_label, it.updated_ago].filter(Boolean).join(' · ');
    const tags = [];
    if (it.parent_missing) tags.push(el('span', { class: 'sp-wb-tag' }, '父会话不在列表里'));
    const btn = el('button', {
      type: 'button',
      class: `sp-wb-row${child ? ' is-child' : ''}`,
      'data-thread': it.thread_id,
      onclick: () => open(it),
    },
    el('span', { class: 'sp-wb-row-top' },
      el('span', { class: 'sp-wb-title' }, it.is_subagent ? `↳ ${it.title}` : it.title),
      el('span', { class: `sp-t3-status-badge ${LANE_TONE[it.lane] || 'is-muted'}` }, it.reason || ''),
    ),
    meta ? el('span', { class: 'sp-wb-meta' }, meta) : null,
    it.question ? el('span', { class: 'sp-wb-question' }, it.question) : null,
    !it.question && it.lane === 'waiting' && it.last_error ? el('span', { class: 'sp-wb-question' }, it.last_error) : null,
    tags.length ? el('span', { class: 'sp-wb-tags' }, tags) : null);
    if (!it.children?.length) return el('li', {}, btn);
    return el('li', {}, btn, el('ul', { class: 'sp-wb-children', 'aria-label': `${it.title} 的子任务` },
      it.children.map((c) => row(c, { child: true }))));
  }

  function lane(ln) {
    const groups = (ln.machines || []).map((m) => el('section', { class: 'sp-wb-machine' },
      el('h4', { class: 'sp-wb-machine-name' }, machineDot(m.online), m.label || '未知机器'),
      el('ul', { class: 'sp-wb-list' }, (m.items || []).map((it) => row(it)))));
    return el('section', { class: `sp-wb-lane is-${ln.key}`, 'aria-label': ln.label },
      el('h3', { class: 'sp-wb-lane-head' },
        el('span', {}, ln.label),
        el('span', { class: 'sp-wb-count' }, String(ln.count ?? 0))),
      groups.length ? groups : el('p', { class: 'sp-wb-empty' }, '没有'),
      ln.truncated ? el('p', { class: 'sp-wb-more' }, `还有 ${ln.truncated} 条较早的没列出`) : null);
  }

  function paint() {
    const counts = board?.counts || {};
    const at = clockLabel(board?.sampled_at);
    summary.replaceChildren(...[
      el('span', { class: 'sp-wb-heading' }, '全局状态'),
      board?.ok
        ? el('span', { class: 'sp-wb-sum' }, `在跑 ${counts.running ?? 0} · 等你 ${counts.waiting ?? 0} · 已完成 ${counts.done ?? 0}${counts.unknown ? ` · 状态未知 ${counts.unknown}` : ''}`)
        : null,
      at ? el('span', { class: 'sp-wb-at' }, `${at} 的状态`) : null,
    ].filter(Boolean));
    if (!board) {
      body.replaceChildren(el('p', { class: 'sp-wb-empty' }, loading ? '正在读各台机器的状态…' : ''));
      return;
    }
    if (!board.ok) {
      body.replaceChildren(el('p', { class: 'sp-wb-empty' }, `状态板读不到：${board.detail || '原因不明'}`));
      return;
    }
    const offline = (board.machines || []).filter((m) => m.online === false).map((m) => m.label);
    body.replaceChildren(...[
      board.detail ? el('p', { class: 'sp-wb-note' }, board.detail) : null,
      offline.length ? el('p', { class: 'sp-wb-note' }, `离线的机器：${offline.join('、')}（它们上面的会话可能没列全）`) : null,
      el('div', { class: 'sp-wb-lanes' }, (board.lanes || []).map(lane)),
    ].filter(Boolean));
  }

  async function refresh() {
    const mine = ++request;
    loading = true;
    if (!board) paint();
    const next = await fetchWorkshopBoard();
    if (mine !== request) return board;
    loading = false;
    board = next;
    paint();
    return board;
  }

  paint();
  return { root, refresh, getBoard: () => board };
}
