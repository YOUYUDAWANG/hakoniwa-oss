// 成长页（2026-11-23 阶段 2 精简，年轮 ）：保留你关心的几个数、你点过的反馈与她的规矩；去掉 20 题考试与七环打分。
import { el, api } from '../lib.js';

const HELD_WHY = { ops: '运行上的事' };
const when = (iso) => { const d = new Date(iso); return Number.isNaN(d.getTime()) ? '' : d.toLocaleString('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false }); };
const pct = (r) => `${Math.round(r * 100)}%`;
const h2 = (text) => el('h2', { class: 'sp-growth-h' }, text);

function outcomesBlock(d) {
  return [
    el('p', { class: 'sp-growth-fainter' }, `${when(d.sampled_at)} 的数`),
    h2('你关心的几个数'),
    el('div', { class: 'sp-growth-outs' }, (d.outcomes || []).map((o) => {
      const reached = o.goals && o.ratio != null && o.ratio >= o.goals[0];
      const val = o.d ? `${o.n} / ${o.d}` : (o.d === 0 ? '—' : `${o.n}`);
      const goal = o.goals ? (o.goals[0] === o.goals[1] ? `目标 ${pct(o.goals[0])}` : `目标 ${pct(o.goals[0])}，再到 ${pct(o.goals[1])}`) : '';
      return el('div', {},
        el('p', { class: 'sp-growth-out-name' }, `${o.name} · ${o.window}`),
        el('p', { class: `sp-growth-out-val num${reached ? ' is-good' : ''}` }, val, o.ratio != null && o.goals ? el('small', {}, pct(o.ratio)) : null),
        el('p', { class: 'sp-growth-fainter' }, [o.d === 0 ? '还没有样本' : '', goal, o.note].filter(Boolean).join('。')));
    })),
  ];
}

function marksBlock(d) {
  const marks = d.marks?.recent || [];
  const hours = d.marks?.answer_hours || 48;
  return [h2('你点过的反馈'), marks.length ? el('div', { class: 'sp-growth-rows' }, marks.map((m) => el('div', {},
    el('p', {}, el('span', { class: `sp-growth-word${m.his_mark === 'got' ? ' is-got' : ''}` }, m.label), el('span', { class: 'sp-growth-fainter num' }, when(m.at))),
    el('p', { class: 'sp-growth-said' }, m.i_said || '（这句读不出来）'),
    m.answer != null ? el('p', { class: 'sp-growth-answer' }, el('span', { class: 'sp-growth-fainter' }, '她的说法　'), m.answer || '（她没写）')
      : m.waiting_hours != null ? el('p', { class: `sp-growth-waiting${m.waiting_hours >= hours ? ' is-late' : ''}` },
        m.waiting_hours >= hours ? `超过 ${hours} 小时还没给说法` : `还没处理，已经 ${m.waiting_hours} 小时（她回看时写）`) : null)))
    : el('p', { class: 'sp-growth-faint' }, '还没点过。在对话里她说的每句话下面有「懂我」「没懂」「别发这种」。')];
}

function rulesBlock(d) {
  const rules = d.rules || [];
  if (!rules.length) return [];
  return [h2('她给自己立的规矩'),
    el('div', { class: 'sp-growth-rows' }, rules.map((r) => el('div', {},
      el('p', {}, el('span', { class: 'sp-growth-word is-got' }, r.about), el('span', { class: 'sp-growth-fainter num' }, `${r.since} 起，每一轮都带`)),
      el('p', {}, r.rule))))];
}

function heldBlock(d) {
  const held = d.held || { days: 7, count: 0 };
  if (!held.count) return [];
  const why = Object.entries(held.by_reason || {});
  return [h2(`过滤掉的系统噪音 · 近 ${held.days} 天`),
    el('details', { class: 'sp-growth-details' },
      el('summary', {}, `${held.count} 条：${why.map(([k, n]) => `${HELD_WHY[k] || k} ${n}`).join('，')}　看最近几条`),
      el('div', { class: 'sp-growth-rows' }, (held.recent || []).map((x) => el('div', {},
        el('p', {}, el('span', { class: 'sp-growth-word' }, x.why), el('span', { class: 'sp-growth-fainter num' }, when(x.at))),
        el('p', { class: 'sp-growth-said' }, x.first || '（读不出来）')))))];
}

export const GROWTH_BLOCKS = [outcomesBlock, marksBlock, rulesBlock, heldBlock];

export function createGrowthView({ blocks = GROWTH_BLOCKS } = {}) {
  const body = el('div', { class: 'sp-growth-body' }, el('p', { class: 'sp-growth-faint' }, '正在取…'));
  const root = el('section', { class: 'sp-growth', 'aria-label': '成长' }, el('h1', { class: 'sp-growth-title' }, '助手的成长'), body);
  let seq = 0;
  let disposed = false;
  let loadedAt = 0;

  async function refresh() {
    const mine = ++seq;
    try {
      const d = await api('/api/growth');
      if (disposed || mine !== seq) return;
      loadedAt = Date.now();
      body.replaceChildren(...blocks.flatMap((fn) => fn(d, { refresh })).filter(Boolean));
    } catch (e) {
      if (disposed || mine !== seq) return;
      body.replaceChildren(el('p', { class: 'sp-growth-faint' }, `读不到：${e.message}`));
    }
  }

  return {
    root,
    reveal() { if (Date.now() - loadedAt > 30_000) void refresh(); },
    refresh,
    dispose() { disposed = true; },
  };
}
