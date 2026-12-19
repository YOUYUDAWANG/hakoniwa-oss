// 复盘 · 近 30 天跨场录音剖析趋势抽屉（直连 review_trends.py 真实字段，不再读取旧夹具死键）

export function renderAudioTrendsDrawerView({ el, open, loading, data, onOpenSession }) {
  if (!open) return null;
  if (loading) {
    return el('section', { class: 'sp-rev-trends-drawer' },
      el('p', { class: 'sp-rev-quiet-line' }, '正在整理近 30 天跨场趋势…'));
  }
  const d = data || {};
  const sessionsCovered = Number(d.sessions_covered ?? d.summary?.sessions_analyzed ?? 0);
  const totalItems = Number(d.total_items ?? d.summary?.total_items ?? 0);
  const topGaps = Array.isArray(d.my_gaps_top) ? d.my_gaps_top : [];
  const gapSamples = Array.isArray(d.my_gap_samples) ? d.my_gap_samples : [];
  const habits = Array.isArray(d.expression_habits) ? d.expression_habits : [];
  const jaList = Array.isArray(d.ja_corrections) ? d.ja_corrections : [];
  const cpPatterns = Array.isArray(d.counterparty_patterns) ? d.counterparty_patterns : [];
  const recents = Array.isArray(d.recent_sessions) ? d.recent_sessions : [];
  const truncated = d.truncated === true;
  const sampledItems = Number(d.sampled_items) || 0;
  const dimLabel = {
    expression_habit: '表达习惯',
    my_gap: '短板',
    ja_correction: '日语订正',
    counterparty_gap: '对方',
  };
  const cutDims = (Array.isArray(d.truncated_dimensions) ? d.truncated_dimensions : [])
    .map((key) => dimLabel[key] || String(key || ''))
    .filter(Boolean);

  // 把样例挂回对应的短板分类，方便一眼看出是什么问题
  const sampleByCat = new Map();
  for (const s of gapSamples) {
    const cat = String(s.category || '');
    if (cat && !sampleByCat.has(cat)) sampleByCat.set(cat, s);
  }

  return el('section', { class: 'sp-rev-trends-drawer', 'aria-label': '近 30 天跨场趋势' },
    el('div', { class: 'sp-rev-block-head' },
      el('h3', { class: 'sp-rev-h3' }, `近 ${d.days || 30} 天跨场趋势`),
      el('span', { class: 'sp-rev-sub-meta num' }, truncated
        ? `已剖析 ${sessionsCovered} 场 · 沉淀 ${totalItems} 条 · 只展开最近 ${sampledItems} 条${cutDims.length ? `（${cutDims.join('、')}还有更早的）` : ''}`
        : `已剖析 ${sessionsCovered} 场 · 沉淀 ${totalItems} 条`),
    ),
    topGaps.length
      ? el('ul', { class: 'sp-rev-line-list' },
        ...topGaps.slice(0, 6).map((g) => {
          const samp = sampleByCat.get(g.category);
          return el('li', { class: 'sp-rev-line-item' },
            el('span', { class: 'sp-rev-tag is-warn num' }, `${g.count} 次`),
            el('span', { class: 'sp-rev-line-main' }, g.category || '待改进',
              samp?.point ? el('em', { class: 'sp-rev-tx-note' }, ` · ${samp.point}`) : null),
            samp?.date ? el('span', { class: 'sp-rev-line-sub num' }, samp.date) : null,
          );
        }))
      : el('p', { class: 'sp-rev-quiet-line' }, '近 30 天暂无重复出现的短板记录。'),
    habits.length
      ? el('div', { class: 'sp-rev-trends-sub' },
        el('p', { class: 'sp-rev-sub-meta' }, `高频表达习惯（${habits.length}）`),
        el('ul', { class: 'sp-rev-line-list' }, ...habits.slice(0, 4).map((h) => el('li', { class: 'sp-rev-line-item' },
          el('span', { class: 'sp-rev-line-main' }, h.issue || '', h.better ? el('em', { class: 'sp-rev-tx-note' }, ` → ${h.better}`) : null),
          h.date ? el('span', { class: 'sp-rev-line-sub num' }, h.date) : null))))
      : null,
    jaList.length
      ? el('div', { class: 'sp-rev-trends-sub' },
        el('p', { class: 'sp-rev-sub-meta' }, `日语地道改写（${jaList.length}）`),
        el('ul', { class: 'sp-rev-line-list' }, ...jaList.slice(0, 4).map((j) => el('li', { class: 'sp-rev-line-item' },
          el('span', { class: 'sp-rev-line-main' }, j.original || j.hint || '', j.natural_ja ? el('em', { class: 'sp-rev-tx-note' }, ` → ${j.natural_ja}`) : null),
          j.date ? el('span', { class: 'sp-rev-line-sub num' }, j.date) : null))))
      : null,
    cpPatterns.length
      ? el('p', { class: 'sp-rev-quiet-line' }, `对象沟通模式：${cpPatterns.slice(0, 4).map((c) => `${c.speaker}（${c.count}）`).join(' · ')}`)
      : null,
    recents.length
      ? el('div', { class: 'sp-rev-trends-sessions' },
        ...recents.slice(0, 6).map((rs) => el('button', {
          type: 'button',
          class: 'sp-rev-chip-btn',
          onclick: () => onOpenSession?.({ date: rs.on_date, sessionId: rs.session_id }),
        }, `${rs.on_date} · ${rs.title || '对话'} (${rs.item_count})`)))
      : null,
  );
}
