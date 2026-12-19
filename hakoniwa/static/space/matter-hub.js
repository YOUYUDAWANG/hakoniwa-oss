// 跨领域事项中枢（Matter Hub）前端数据与视图原语（matter-hub.js）
// 1. 严格区分「已确认关联（verified_links）」与「同词提及（text_mentions）」，绝不将关键词匹配充当事实关联。
// 2. 财务分轨显式透出与过滤（个人收支 / 代购 / 公司经营），不混算不同账本。

import { api, el, post } from '../lib.js';
import { spIcon } from './space-icons.js';
import { createQueryCache } from './async-state.js';
import { cleanSpaceCopy, formatWhen, isFixtureMode } from './space-api.js';

export const MATTER_ANCHOR_KINDS = new Set([
  'goal', 'person', 'mail', 'personal_finance', 'daigou', 'company_finance',
  'concern', 'chat_thread', 'calendar_event', 'date',
]);

const FINANCE_TRACKS = [
  ['all', '全部轨道'],
  ['personal', '仅个人收支'],
  ['daigou', '仅代购'],
  ['business', '仅公司账'],
];

const matterCache = createQueryCache({ maxEntries: 32 });
if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
  window.addEventListener('hakoniwa:resource-changed', () => matterCache.invalidate());
}

const normMatterItem = (it) => ({
  ...it,
  kindLabel: cleanSpaceCopy(it.kind_label || it.kindLabel || it.kind || '档案'),
  title: cleanSpaceCopy(it.title || ''),
  subtitle: cleanSpaceCopy(it.subtitle || ''),
});

export async function fetchMatterHub({ kind = '', id = '', q = '', financeTrack = 'all', signal, force = false } = {}) {
  if (isFixtureMode()) {
    const { FIXTURE_SEARCH_ITEMS } = await import('./space-fixture-cellar.js');
    const needle = String(q || '').trim().toLowerCase();
    const hits = FIXTURE_SEARCH_ITEMS.filter((x) => !needle || x.title.toLowerCase().includes(needle) || x.subtitle.toLowerCase().includes(needle));
    return {
      unavailable: false,
      anchor: hits[0] ? { ...hits[0], relation_tier: 'verified', basis_code: 'anchor', basis_label: '当前事项锚点' } : null,
      verified_links: [],
      text_mentions: hits.slice(1).map((x) => ({ ...x, relation_tier: 'keyword_mention', basis_code: 'keyword_match', basis_label: '同词提及（非正式关联）' })),
      amber_echoes: [],
      finance_track: financeTrack,
      omitted_scopes: [],
    };
  }
  const p = new URLSearchParams();
  if (kind) p.set('kind', kind);
  if (id) p.set('id', String(id));
  if (q) p.set('q', q);
  if (financeTrack && financeTrack !== 'all') p.set('finance_track', financeTrack);
  const run = async () => {
    const raw = await api(`/api/space/matter?${p.toString()}`, signal ? { signal } : {});
    return {
      unavailable: false,
      anchor: raw?.anchor ? normMatterItem(raw.anchor) : null,
      verified_links: (raw?.verified_links || []).map(normMatterItem),
      text_mentions: (raw?.text_mentions || []).map(normMatterItem),
      amber_echoes: (raw?.amber_echoes || []).map(normMatterItem),
      finance_track: raw?.finance_track || financeTrack,
      omitted_scopes: raw?.omitted_scopes || [],
    };
  };
  try {
    if (signal) return await run();
    return await matterCache.query(`m:${p.toString()}`, run, { ttlMs: 8000, force });
  } catch (err) {
    if (err?.name === 'AbortError') throw err;
    return { unavailable: true, anchor: null, verified_links: [], text_mentions: [], amber_echoes: [], finance_track: financeTrack, omitted_scopes: [] };
  }
}

export function buildMatterAskPrompt(data, fallbackQuery = '') {
  const anchor = data?.anchor;
  const verified = Array.isArray(data?.verified_links) ? data.verified_links : [];
  const mentions = Array.isArray(data?.text_mentions) ? data.text_mentions : [];
  const lines = [];
  if (anchor) {
    lines.push(`围绕事项「${anchor.kindLabel} · ${anchor.title}」梳理脉络：`);
  } else {
    lines.push(`围绕「${fallbackQuery}」梳理跨模块事项脉络：`);
  }
  if (verified.length) {
    lines.push('【已确认关联（数据库/实体直连）】');
    for (const v of verified.slice(0, 8)) {
      const tr = v.finance_track ? ` [${v.finance_track}]` : '';
      lines.push(`- ${v.kindLabel}${tr}：${v.title}（依据：${v.basis_label}）`);
    }
  } else {
    lines.push('【已确认关联】当前无显式数据库直连记录。');
  }
  if (mentions.length) {
    lines.push('【以下仅为同词提及，未确认因果关联，请勿当作既定事实】');
    for (const m of mentions.slice(0, 5)) {
      lines.push(`- ${m.kindLabel}：${m.title}`);
    }
  }
  const amber = Array.isArray(data?.amber_echoes) ? data.amber_echoes : [];
  if (amber.length) {
    lines.push('【以下为灵感琥珀里的未验证旧念头，仅作对照参考，绝非已发生事实】');
    for (const a of amber.slice(0, 3)) {
      lines.push(`- [未验证] ${a.title}（${a.subtitle || '灵感琥珀'}）`);
    }
  }
  lines.push('请结合以上已确认事实告诉我眼下最该先推进什么。');
  return lines.join('\n');
}

export function renderMatterPanel(data, {
  query = '',
  financeTrack = 'all',
  onSelectTrack = null,
  onOpenItem = null,
  onPivotMatter = null,
  onAskNijika = null,
} = {}) {
  const wrap = el('div', { class: 'sp-matter-hub', 'data-matter-hub': '1' });
  const anchor = data?.anchor;
  const verified = Array.isArray(data?.verified_links) ? data.verified_links : [];
  const mentions = Array.isArray(data?.text_mentions) ? data.text_mentions : [];

  const bar = el('div', { class: 'sp-matter-bar' },
    el('div', { class: 'sp-matter-tracks', role: 'group', 'aria-label': '财务轨道筛选' },
      ...FINANCE_TRACKS.map(([tk, lbl]) => el('button', {
        type: 'button',
        class: `sp-chip-btn sp-matter-track-btn${financeTrack === tk ? ' is-active' : ''}`,
        'aria-pressed': String(financeTrack === tk),
        'data-finance-track': tk,
        onclick: () => onSelectTrack?.(tk),
      }, lbl)),
    ),
    onAskNijika ? el('button', {
      type: 'button',
      class: 'sp-btn sp-btn-primary sp-btn-xs',
      onclick: () => onAskNijika({
        area: '事项脉络',
        title: anchor?.title || query || '跨领域事项',
        prompt: buildMatterAskPrompt(data, query),
        autoSend: true,
      }),
    }, spIcon('chat'), el('span', {}, '带脉络问小夏')) : null,
  );
  wrap.append(bar);

  if (anchor) {
    wrap.append(el('div', { class: 'sp-matter-anchor', 'data-matter-anchor': `${anchor.kind}:${anchor.id}` },
      el('div', { class: 'sp-matter-anchor-meta' },
        el('span', { class: 'sp-hit-kind' }, anchor.kindLabel),
        anchor.finance_track ? el('span', { class: 'sp-matter-track-tag' }, anchor.finance_track) : null,
        el('span', { class: 'sp-matter-basis is-anchor' }, anchor.basis_label || '当前事项锚点'),
      ),
      el('strong', { class: 'sp-matter-anchor-title' }, anchor.title),
      anchor.subtitle ? el('p', { class: 'sp-matter-anchor-sub' }, anchor.subtitle) : null,
    ));
  }

  const renderRow = (it, isVerified) => {
    const canPivot = MATTER_ANCHOR_KINDS.has(it.kind) && Boolean(onPivotMatter);
    return el('div', { class: `sp-matter-row${isVerified ? ' is-verified' : ' is-mention'}`, 'data-relation-tier': it.relation_tier },
      el('button', {
        type: 'button',
        role: 'option',
        tabindex: '-1',
        'aria-selected': 'false',
        class: 'sp-search-hit sp-matter-hit',
        onclick: () => onOpenItem?.(it),
      },
        el('span', { class: 'sp-hit-kind' }, it.kindLabel),
        el('div', { class: 'sp-hit-body' },
          el('strong', {}, it.title),
          el('span', { class: 'sp-matter-meta-line' },
            el('em', { class: `sp-matter-basis${isVerified ? ' is-verified' : ' is-keyword'}` }, it.basis_label),
            it.finance_track ? el('em', { class: 'sp-matter-track-tag' }, it.finance_track) : null,
            it.subtitle ? el('span', {}, it.subtitle) : null,
          ),
        ),
        it.at ? el('small', { class: 'num sp-hit-time' }, formatWhen(it.at)) : null,
      ),
      canPivot ? el('button', {
        type: 'button',
        class: 'sp-btn sp-btn-ghost sp-btn-xs sp-matter-pivot-btn',
        'aria-label': `以「${it.title}」为中心展开脉络`,
        onclick: (e) => { e.stopPropagation(); onPivotMatter(it, e); },
      }, '展开') : null,
    );
  };

  wrap.append(el('section', { class: 'sp-matter-section is-verified', 'data-matter-tier': 'verified' },
    el('p', { class: 'sp-search-label' }, `已确认关联 · 数据库/实体直连（${verified.length}）`),
    verified.length
      ? el('div', { class: 'sp-matter-list' }, ...verified.map((it) => renderRow(it, true)))
      : el('p', { class: 'sp-muted-note' }, '当前锚点暂无已确认的跨模块直连记录（不会用关键词猜测冒充事实）。'),
  ));

  if (mentions.length) {
    wrap.append(el('section', { class: 'sp-matter-section is-mentions', 'data-matter-tier': 'keyword_mention' },
      el('p', { class: 'sp-search-label is-muted' }, `同词提及 · 仅关键词匹配，非正式关联（${mentions.length}）`),
      el('div', { class: 'sp-matter-list' }, ...mentions.map((it) => renderRow(it, false))),
    ));
  }

  const amber = Array.isArray(data?.amber_echoes) ? data.amber_echoes : [];
  const anchorDate = (String(anchor?.date || anchor?.at || '').match(/\d{4}-\d{2}-\d{2}/) || [])[0] || '';
  const prismBox = el('div', { class: 'sp-matter-prism-box', hidden: true });

  const openEphemeralUrl = () => {
    const qs = new URLSearchParams();
    if (anchor?.kind) qs.set('matter_kind', anchor.kind);
    if (anchor?.id) qs.set('matter_id', String(anchor.id));
    qs.set('matter_title', anchor?.kind === 'mail' ? (query || '关联邮件事项') : (anchor?.title || query || ''));
    if (anchorDate) qs.set('date', anchorDate);
    window.open(`/static/lab/ephemeral/?${qs.toString()}`, '_blank', 'noopener');
  };

  const runPrismProbe = async (btn) => {
    const focus = String(anchor?.kind === 'mail' ? query : (anchor?.title || query || '')).trim().slice(0, 90);
    if (!focus) {
      prismBox.hidden = false;
      prismBox.replaceChildren(el('p', { class: 'sp-muted-note' }, '封存邮件标题与正文不送往外部知识棱镜，可先切到关联目标或人物再拆盲区。'));
      return;
    }
    btn.disabled = true;
    prismBox.hidden = false;
    prismBox.replaceChildren(el('p', { class: 'sp-muted-note' }, '正在用知识棱镜检查非封存记录里的盲区与矛盾…'));
    try {
      const res = await post('/api/prism/questions', { focus });
      if (res?.worth_surfacing && Array.isArray(res.questions) && res.questions.length) {
        prismBox.replaceChildren(
          el('p', { class: 'sp-search-label is-muted' }, '知识棱镜 · 未问出之问（含推测，不作为事实）'),
          ...res.questions.slice(0, 2).map((qItem) => el('div', { class: 'sp-matter-prism-item' },
            el('strong', {}, qItem.question || ''),
            qItem.epistemic_note ? el('p', { class: 'sp-matter-anchor-sub' }, qItem.epistemic_note) : null,
          )),
        );
      } else {
        prismBox.replaceChildren(el('p', { class: 'sp-muted-note' }, res?.silence_reason || '眼下这件事暂无足够尖锐的跨记录矛盾，保持安静不硬凑问题。'));
      }
    } catch {
      prismBox.replaceChildren(el('p', { class: 'sp-muted-note' }, '知识棱镜当前暂不可用（需登录且具备读写权限）。'));
    } finally {
      btn.disabled = false;
    }
  };

  if (amber.length) {
    wrap.append(el('section', { class: 'sp-matter-section is-amber', 'data-matter-tier': 'unverified_amber' },
      el('p', { class: 'sp-search-label is-muted' }, `灵感琥珀 · 未验证旧念头，仅作对照（${amber.length}）`),
      el('div', { class: 'sp-matter-list' }, ...amber.map((it) => el('div', { class: 'sp-matter-amber-row', 'data-relation-tier': 'unverified_amber' },
        el('em', { class: 'sp-matter-basis is-amber' }, it.basis_label || '未验证旧念头'),
        el('strong', {}, it.title),
        it.subtitle ? el('span', { class: 'sp-matter-anchor-sub' }, it.subtitle) : null,
      ))),
    ));
  }

  const prismBtn = el('button', { type: 'button', class: 'sp-chip-btn sp-matter-synergy-btn', onclick: () => { void runPrismProbe(prismBtn); } }, '用棱镜拆盲区');
  const synergyBar = el('div', { class: 'sp-matter-synergy-bar', 'aria-label': '按需延伸工具' },
    el('button', { type: 'button', class: 'sp-chip-btn sp-matter-synergy-btn', onclick: openEphemeralUrl }, '为这件事做件临时器物'),
    anchorDate ? el('a', { class: 'sp-chip-btn sp-matter-synergy-btn', href: `/static/lab/memory-film/?date=${encodeURIComponent(anchorDate)}`, target: '_blank', rel: 'noopener' }, '看这天记忆底片') : null,
    !isFixtureMode() ? prismBtn : null,
  );
  wrap.append(synergyBar, prismBox);

  return wrap;
}
