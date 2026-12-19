// 箱庭邮局 v3 · 辅助组件模块（mail-studio.js）
// 收纳时间分组、关键词安全高亮、平台聚合簇卡片、阅读页「读过即筛」门卫条、护盾与一键筛查抽屉、账号内联改名色标、快捷键浮层。

import { confirmDialog, el, api, toast } from '../lib.js';
import { spIcon } from './space-icons.js';
import { isFixtureMode } from './space-api.js';

const post = (path, body) => api(path, {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body || {}),
});

export const ACCOUNT_COLORS = [
  { id: 'amber', label: '琥珀' },
  { id: 'sky', label: '晴空' },
  { id: 'emerald', label: '松翠' },
  { id: 'violet', label: '暮紫' },
  { id: 'rose', label: '茜红' },
  { id: 'teal', label: '青黛' },
];

export const ROUTE_LABELS = {
  focus: '值得看',
  bundle: '平台聚合',
  archive: '分流存档',
};

export function isLightStage() {
  return Boolean(
    document.querySelector('.hk-space-root[data-light-stage]')
    || document.documentElement.dataset.spaceAppearance === 'light',
  );
}

/** 纯 DOM 文本节点高亮，杜绝 innerHTML 注入 */
export function highlightNodes(text, query) {
  const src = String(text || '');
  const q = String(query || '').trim();
  if (!q) return [src];
  const terms = [...new Set(q.split(/\s+/).filter((t) => t.length >= 1))].slice(0, 6);
  if (!terms.length) return [src];
  const escaped = terms.map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));
  const rx = new RegExp(`(${escaped.join('|')})`, 'gi');
  const parts = src.split(rx);
  if (parts.length <= 1) return [src];
  return parts.map((p, idx) => (idx % 2 === 1 ? el('mark', { class: 'sp-mail-hl' }, p) : p));
}

export function timeGroupLabel(iso) {
  const d = new Date(iso);
  if (!Number.isFinite(d.getTime())) return '更早';
  const now = new Date();
  const startToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const t = d.getTime();
  if (t >= startToday) return '今天';
  if (t >= startToday - 86_400_000) return '昨天';
  if (t >= startToday - 6 * 86_400_000) return '本周';
  return '更早';
}

const MONO_TINTS = ['amber', 'sky', 'emerald', 'violet', 'rose', 'teal'];
export function platformTint(domain) {
  const s = String(domain || 'mail').toLowerCase();
  let h = 0;
  for (let i = 0; i < s.length; i += 1) h = ((h * 31) + s.charCodeAt(i)) >>> 0;
  return MONO_TINTS[h % MONO_TINTS.length];
}

export function platformGlyph(displayName, domain) {
  const clean = String(displayName || domain || 'M').replace(/^[【\[「\s]+/, '').trim();
  return (clean[0] || 'M').toUpperCase();
}

/**
 * 渲染阅读页顶部「读过一次即帮你筛」智能门卫条。
 * - 若该发件人尚未设规则，展开单行清爽的分流条（含 4 颗直选胶囊）；
 * - 若已设规则，默认收起为极简状态条，点「调整」可原地切换或撤销。
 */
export function buildScreenerBar({ profile, onApplyRoute, onDeleteRoute }) {
  if (!profile || (!profile.domain && !profile.sender_email)) return null;
  const cur = profile.current_route;
  const matchValue = profile.domain || profile.sender_email;
  const matchType = profile.domain ? 'domain' : 'sender';
  const name = profile.platform_name || profile.sender_name || matchValue;
  const totalN = Math.max(profile.inbox_message_count || 0, profile.inbox_thread_count || 0);

  let editing = !cur;
  const wrap = el('div', { class: `sp-mail-screener${editing ? ' is-open' : ' is-routed'}` });

  const pick = async (route, allowUrgent, label) => {
    wrap.classList.add('is-busy');
    try {
      await onApplyRoute({
        match_type: matchType,
        match_value: matchValue,
        display_name: name,
        route,
        category: route === 'archive' ? 'archive' : 'auto',
        allow_urgent: allowUrgent,
        source: 'read_once',
      }, label);
    } finally {
      wrap.classList.remove('is-busy');
    }
  };

  const paint = () => {
    wrap.className = `sp-mail-screener${editing ? ' is-open' : ' is-routed'}`;
    if (!editing && cur) {
      const rLabel = ROUTE_LABELS[cur.route] || cur.route;
      const urgNote = (cur.route !== 'focus' && cur.allow_urgent) ? ' · 需处理仍直达' : '';
      wrap.replaceChildren(
        el('div', { class: 'sp-mail-screener-mini' },
          spIcon('shield', 'sp-ico sp-mail-scr-ico'),
          el('span', { class: 'sp-mail-screener-txt' }, `已为 ${name} 设定规则：${rLabel}${urgNote}`),
          el('div', { class: 'sp-mail-screener-acts' },
            el('button', { type: 'button', class: 'sp-mail-chip', onclick: () => { editing = true; paint(); } }, '调整'),
            cur.id
              ? el('button', {
                type: 'button',
                class: 'sp-mail-chip',
                onclick: () => void onDeleteRoute(cur.id, name),
              }, '撤销规则')
              : null)),
      );
      return;
    }

    const hint = totalN > 1
      ? `来自 ${name}（收件箱 ${totalN} 封）· ${profile.recommended_reason || '读过一次即可决定去留'}`
      : `来自 ${name} · 读过一次即可决定以后同类信的去向`;
    const rec = profile.recommended_route || 'bundle';

    const btn = (label, route, allowUrgent, isRec = false, title = '') => el('button', {
      type: 'button',
      class: `sp-mail-scr-btn${isRec ? ' is-rec' : ''}${cur?.route === route && Boolean(cur?.allow_urgent) === allowUrgent ? ' is-cur' : ''}`,
      title,
      onclick: () => void pick(route, allowUrgent, label),
    }, label);

    wrap.replaceChildren(
      el('div', { class: 'sp-mail-screener-top' },
        spIcon('shield', 'sp-ico sp-mail-scr-ico'),
        el('span', { class: 'sp-mail-screener-txt' }, hint),
        cur ? el('button', { type: 'button', class: 'sp-mail-chip', onclick: () => { editing = false; paint(); } }, '收起') : null),
      el('div', { class: 'sp-mail-screener-acts' },
        btn('值得看', 'focus', true, rec === 'focus', '始终直达「值得看」重点收件箱'),
        btn('按平台聚合', 'bundle', false, rec === 'bundle', '归入「自动聚合」折叠成一行，不打扰主收件箱'),
        btn('留要紧·其余存档', 'archive', true, rec === 'archive' && (profile.action_thread_count || 0) > 0, '筛选此类信：真正要处理的留重点，其余常规自动归入分流存档'),
        btn('不值得看·全存档', 'archive', false, rec === 'archive' && (profile.action_thread_count || 0) === 0, '历史和未来全部静默归入「分流存档」，随时可搜可撤销')),
    );
  };

  paint();
  return wrap;
}

/**
 * 渲染「自动聚合」里的单个平台簇行（如 メルカリ · 煤炉 · 1998 封）。
 */
export function buildClusterRow(cluster, { onOpenDomain, onQuickAction }) {
  const tint = platformTint(cluster.domain);
  const glyph = platformGlyph(cluster.display_name, cluster.domain);
  const unread = Number(cluster.unread_count || 0);
  const countTxt = cluster.message_count > cluster.thread_count
    ? `${cluster.thread_count} 组 · ${cluster.message_count} 封`
    : `${cluster.thread_count} 封`;

  const row = el('div', {
    role: 'listitem',
    tabindex: '0',
    class: `sp-mail-cluster-row${unread > 0 ? ' is-unread' : ''}`,
    'data-cluster-domain': cluster.domain,
    onclick: () => onOpenDomain(cluster),
    onkeydown: (e) => {
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onOpenDomain(cluster); }
    },
  },
    el('span', { class: 'sp-mail-cluster-avatar', 'data-color': tint, 'aria-hidden': 'true' }, glyph),
    el('div', { class: 'sp-mail-cluster-main' },
      el('div', { class: 'sp-mail-cluster-top' },
        el('span', { class: 'sp-mail-cluster-name' }, cluster.display_name || cluster.domain),
        el('span', { class: 'sp-mail-cluster-dom' }, cluster.domain),
        el('span', { class: 'sp-mail-cluster-meta num' },
          unread > 0 ? el('span', { class: 'sp-mail-cluster-unread num' }, `${unread} 未读`) : null,
          el('span', { class: 'sp-mail-thread-count num' }, countTxt))),
      el('div', { class: 'sp-mail-cluster-sub' }, cluster.latest_subject || cluster.latest_snippet || '')),
    el('div', { class: 'sp-mail-cluster-quick', onclick: (e) => e.stopPropagation() },
      unread > 0
        ? el('button', {
          type: 'button',
          class: 'sp-mail-qbtn',
          title: '将该平台全部标为已读',
          onclick: () => void onQuickAction(cluster, 'read_all'),
        }, '全已读')
        : null,
      el('button', {
        type: 'button',
        class: 'sp-mail-qbtn',
        title: '以后自动归入「分流存档」，不再出现在收件箱',
        onclick: () => void onQuickAction(cluster, 'archive_all'),
      }, '全归存档')));
  return row;
}

/**
 * 账号内联编辑浮层（直接从左侧栏改短标签和色标，不用跳设置页）
 */
export function openAccountEditPopover(acct, anchorEl, { onSaved }) {
  document.querySelector('.sp-mail-acct-pop')?.remove();
  const labelIn = el('input', {
    type: 'text',
    class: 'sp-mail-input',
    value: acct.display_label || acct.badge_label || '',
    maxlength: '16',
    placeholder: '短标签（如 主箱、学校、QQ）',
    'aria-label': '邮箱短标签',
  });
  let colorVal = acct.color_tag || 'amber';
  const swatchBtns = ACCOUNT_COLORS.map((c) => el('button', {
    type: 'button',
    class: `sp-mail-color-swatch${colorVal === c.id ? ' is-on' : ''}`,
    title: c.label,
    'aria-label': c.label,
    'data-color': c.id,
    onclick: () => {
      colorVal = c.id;
      for (const b of swatchBtns) b.classList.toggle('is-on', b.dataset.color === colorVal);
    },
  }, el('span', { class: 'sp-mail-acct-dot', 'data-color': c.id })));

  const close = () => {
    pop.remove();
    document.removeEventListener('pointerdown', onOut, true);
    document.removeEventListener('keydown', onKey, true);
  };
  const onOut = (e) => { if (!pop.contains(e.target)) close(); };
  const onKey = (e) => { if (e.key === 'Escape') { e.preventDefault(); e.stopImmediatePropagation(); close(); } };

  const saveBtn = el('button', {
    type: 'button',
    class: 'sp-mail-btn is-primary',
    onclick: async () => {
      saveBtn.disabled = true;
      try {
        const nextLabel = labelIn.value.trim().slice(0, 16);
        if (!isFixtureMode()) {
          await post(`/api/mail/accounts/${encodeURIComponent(acct.email)}/meta`, {
            display_label: nextLabel,
            color_tag: colorVal,
          });
        }
        toast('账号标识已更新');
        close();
        await onSaved({ email: acct.email, display_label: nextLabel, color_tag: colorVal });
      } catch (err) {
        toast(err?.message || '保存失败', 'error');
        saveBtn.disabled = false;
      }
    },
  }, '保存');

  const pop = el('div', { class: 'sp-mail-acct-pop', role: 'dialog', 'aria-label': '编辑账号标识' },
    el('div', { class: 'sp-mail-snooze-title' }, acct.email),
    labelIn,
    el('div', { class: 'sp-mail-color-row' }, ...swatchBtns),
    el('div', { class: 'sp-mail-acct-pop-acts' },
      saveBtn,
      el('button', { type: 'button', class: 'sp-mail-btn', onclick: close }, '取消')));

  document.body.append(pop);
  const pr = pop.getBoundingClientRect();
  const ar = anchorEl?.getBoundingClientRect?.();
  const left = ar ? Math.min(Math.max(10, ar.right + 8), window.innerWidth - pr.width - 10) : 210;
  const top = ar ? Math.min(Math.max(10, ar.top - 10), window.innerHeight - pr.height - 10) : 120;
  pop.style.left = `${Math.round(left)}px`;
  pop.style.top = `${Math.round(top)}px`;
  setTimeout(() => { document.addEventListener('pointerdown', onOut, true); }, 0);
  document.addEventListener('keydown', onKey, true);
  labelIn.focus();
  labelIn.select();
  return close;
}

/**
 * 邮局内「护盾与一键智能筛查」弹层抽屉
 */
export async function openShieldDrawer({ fixtureState, onChanged }) {
  document.querySelector('dialog.sp-mail-shield-dlg')?.remove();
  const body = el('div', { class: 'sp-mail-shield-body' }, el('p', { class: 'sp-mail-meta' }, '正在加载护盾状态…'));
  const dlg = el('dialog', { class: 'sp-dialog sp-mail-shield-dlg', 'aria-label': '邮件护盾与智能筛查' },
    el('div', { class: 'sp-mail-shield-head' },
      el('div', { class: 'sp-mail-shield-title' }, spIcon('shield'), el('span', {}, '护盾与智能分流')),
      el('button', {
        type: 'button',
        class: 'sp-mail-icon-btn',
        'aria-label': '关闭',
        onclick: () => dlg.close(),
      }, spIcon('close'))),
    body);
  dlg.addEventListener('close', () => dlg.remove());
  dlg.addEventListener('click', (e) => { if (e.target === dlg) dlg.close(); });
  document.body.append(dlg);
  dlg.showModal();

  const loadData = async () => {
    if (isFixtureMode()) {
      return {
        sender_routes: fixtureState.senderRoutes || [],
        attention_rules: fixtureState.attentionRules || [],
        trusted_image_senders: fixtureState.trustedImages || [],
        stats: fixtureState.getStats(),
      };
    }
    return api('/api/mailbox/shield');
  };

  const render = async () => {
    let data;
    try {
      data = await loadData();
    } catch (err) {
      body.replaceChildren(el('p', { class: 'sp-mail-error' }, err?.message || '读不到护盾数据'));
      return;
    }
    const st = data.stats || {};
    const sweepResultSlot = el('div', { class: 'sp-mail-sweep-slot' });

    const runSweep = async (mode, dryRun) => {
      sweepResultSlot.replaceChildren(el('p', { class: 'sp-mail-meta' }, dryRun ? '正在扫描收件箱…' : '正在应用筛选…'));
      try {
        const res = isFixtureMode()
          ? fixtureState.runSweep(mode, dryRun)
          : await post('/api/mailbox/triage-sweep', { mode, dry_run: dryRun });
        if (dryRun) {
          const plats = res.platforms || [];
          const count = mode === 'read_noise' ? (res.affected || 0) : (res.archived_noise || 0);
          if (!count && !plats.length) {
            sweepResultSlot.replaceChildren(el('p', { class: 'sp-mail-meta' }, '当前很干净，没有待清理的高频自动噪声。'));
            return;
          }
          const summaryTxt = mode === 'read_noise'
            ? `扫到 ${count} 组已读且无待办的自动通知，可一键收进「分流存档」。`
            : `扫到 ${plats.length} 个高频自动平台：预计将 ${res.archived_noise} 组常规通知归入「分流存档」，保留 ${res.kept_focus} 组需处理事项在「值得看」。`;
          sweepResultSlot.replaceChildren(
            el('div', { class: 'sp-mail-sweep-preview' },
              el('p', { class: 'sp-mail-meta' }, summaryTxt),
              plats.length
                ? el('div', { class: 'sp-mail-sweep-tags' },
                  ...plats.slice(0, 8).map((p) => el('span', { class: 'sp-mail-chip is-quiet' }, `${p.display_name || p.domain} · ${p.count || p.thread_count}`)))
                : null,
              el('div', { class: 'sp-mail-sweep-acts' },
                el('button', {
                  type: 'button',
                  class: 'sp-mail-btn is-primary',
                  onclick: () => void runSweep(mode, false),
                }, '确认执行'),
                el('button', {
                  type: 'button',
                  class: 'sp-mail-btn',
                  onclick: () => sweepResultSlot.replaceChildren(),
                }, '先不了'))),
          );
        } else {
          toast(mode === 'read_noise' ? `已归档 ${res.affected || 0} 组已读自动通知` : `已新建 ${res.rules_count || 0} 条分流规则并归档 ${res.archived_noise || 0} 组`);
          sweepResultSlot.replaceChildren();
          await render();
          await onChanged?.();
        }
      } catch (err) {
        sweepResultSlot.replaceChildren(el('p', { class: 'sp-mail-error' }, err?.message || '筛查失败'));
      }
    };

    const routeRows = (data.sender_routes || []).map((r) => el('div', { class: 'sp-mail-shield-row' },
      el('div', { class: 'sp-mail-shield-row-main' },
        el('strong', {}, r.display_name || r.match_value),
        el('span', { class: 'sp-mail-meta' }, `${r.match_value} · ${ROUTE_LABELS[r.route] || r.route}${r.route !== 'focus' && r.allow_urgent ? '（要紧放行）' : ''}${r.hit_count ? ` · 已分流 ${r.hit_count}` : ''}`)),
      el('div', { class: 'sp-mail-shield-row-acts' },
        el('button', {
          type: 'button',
          class: 'sp-mail-chip',
          onclick: async () => {
            const nextRoute = r.route === 'archive' ? 'bundle' : (r.route === 'bundle' ? 'focus' : 'archive');
            try {
              if (isFixtureMode()) fixtureState.updateRoute(r.id, nextRoute);
              else await post('/api/mailbox/sender-routes', { match_type: r.match_type, match_value: r.match_value, display_name: r.display_name, route: nextRoute, allow_urgent: r.allow_urgent, apply_existing: true });
              toast(`已切换为「${ROUTE_LABELS[nextRoute]}」`);
              await render();
              await onChanged?.();
            } catch (err) { toast(err?.message || '切换失败', 'error'); }
          },
        }, r.route === 'archive' ? '改为聚合' : r.route === 'bundle' ? '改为值得看' : '改为存档'),
        el('button', {
          type: 'button',
          class: 'sp-mail-chip',
          onclick: async () => {
            try {
              if (isFixtureMode()) fixtureState.deleteRoute(r.id);
              else await api(`/api/mailbox/sender-routes/${r.id}`, { method: 'DELETE' });
              toast('已撤销这条分流规则');
              await render();
              await onChanged?.();
            } catch (err) { toast(err?.message || '撤销失败', 'error'); }
          },
        }, '删除'))));

    const attnRows = (data.attention_rules || []).map((r) => {
      const target = r.sender_email || r.sender_domain || r.list_id || r.keyword || '规则';
      const kindLbl = r.kind === 'mute' ? '静音' : r.kind === 'allow' ? '强制放行' : '安静';
      return el('div', { class: 'sp-mail-shield-row' },
        el('div', { class: 'sp-mail-shield-row-main' },
          el('strong', {}, `${kindLbl} · ${target}`),
          el('span', { class: 'sp-mail-meta' }, r.note || r.rule_key || '')),
        el('button', {
          type: 'button',
          class: 'sp-mail-chip',
          onclick: async () => {
            if (!await confirmDialog(`停用规则「${target}」？`, { confirm: '停用', destructive: true })) return;
            try {
              if (isFixtureMode()) fixtureState.deleteAttention(r.id);
              else await api(`/api/attention/rules/${r.id}`, { method: 'DELETE' });
              toast('已停用规则');
              await render();
              await onChanged?.();
            } catch (err) { toast(err?.message || '停用失败', 'error'); }
          },
        }, '停用'));
    });

    const imgRows = (data.trusted_image_senders || []).map((it) => el('div', { class: 'sp-mail-shield-row' },
      el('div', { class: 'sp-mail-shield-row-main' }, el('strong', {}, it.sender_key)),
      el('button', {
        type: 'button',
        class: 'sp-mail-chip',
        onclick: async () => {
          try {
            if (isFixtureMode()) fixtureState.removeImageTrust(it.sender_key);
            else await api(`/api/mailbox/image-trust?sender=${encodeURIComponent(it.sender_key)}`, { method: 'DELETE' });
            toast(`已取消自动加载 ${it.sender_key} 的图片`);
            await render();
          } catch (err) { toast(err?.message || '取消失败', 'error'); }
        },
      }, '撤销信任')));

    body.replaceChildren(
      el('div', { class: 'sp-mail-shield-stats' },
        el('div', { class: 'sp-mail-stat-cell' }, el('span', { class: 'num sp-mail-stat-val' }, String(st.focus_threads || 0)), el('span', { class: 'sp-mail-stat-lab' }, '值得看')),
        el('div', { class: 'sp-mail-stat-cell' }, el('span', { class: 'num sp-mail-stat-val' }, String(st.bundle_threads || 0)), el('span', { class: 'sp-mail-stat-lab' }, '自动聚合')),
        el('div', { class: 'sp-mail-stat-cell' }, el('span', { class: 'num sp-mail-stat-val' }, String(st.archived_noise_threads || 0)), el('span', { class: 'sp-mail-stat-lab' }, '分流存档'))),
      el('section', { class: 'sp-mail-shield-sec' },
        el('h4', {}, '一键智能筛查'),
        el('div', { class: 'sp-mail-sweep-btns' },
          el('button', { type: 'button', class: 'sp-mail-btn', onclick: () => void runSweep('smart', true) }, spIcon('sparkles'), el('span', {}, '扫描高频自动平台')),
          el('button', { type: 'button', class: 'sp-mail-btn', onclick: () => void runSweep('read_noise', true) }, spIcon('archive'), el('span', {}, '收起已读低价值通知'))),
        sweepResultSlot),
      el('section', { class: 'sp-mail-shield-sec' },
        el('h4', {}, `发件人分流规则（${routeRows.length}）`),
        routeRows.length ? el('div', { class: 'sp-mail-shield-list' }, ...routeRows) : el('p', { class: 'sp-mail-meta' }, '读信时在顶部点「按平台聚合 / 留要紧·其余存档 / 全归存档」就会记在这里，随时可改可撤。')),
      el('section', { class: 'sp-mail-shield-sec' },
        el('h4', {}, `注意力静音与放行（${attnRows.length}）`),
        attnRows.length ? el('div', { class: 'sp-mail-shield-list' }, ...attnRows) : el('p', { class: 'sp-mail-meta' }, '暂无注意力规则。')),
      el('section', { class: 'sp-mail-shield-sec' },
        el('h4', {}, `图片自动加载信任名单（${imgRows.length}）`),
        imgRows.length ? el('div', { class: 'sp-mail-shield-list' }, ...imgRows) : el('p', { class: 'sp-mail-meta' }, '所有外部图片默认拦截防追踪，仅你信任过的发件人会走代理自动显示。')),
    );
  };

  await render();
}

/**
 * 键盘快捷键一览浮层（按 ? 触发）
 */
export function openShortcutsModal() {
  const existing = document.querySelector('dialog.sp-mail-kbd-dlg');
  if (existing) { existing.close(); return; }
  const rows = [
    ['J / K', '下一组 / 上一组会话'],
    ['E', '归档当前会话'],
    ['H', '延后提醒（今晚 / 明早 / 下周一）'],
    ['#', '移入废纸篓'],
    ['U', '标为未读'],
    ['R', '展开并聚焦快速回复'],
    ['C', '写新邮件'],
    ['/', '聚焦全历史搜索'],
    ['X', '勾选 / 取消勾选当前会话'],
    ['?', '打开 / 关闭快捷键一览'],
    ['Esc', '关闭弹层或收起回复'],
  ];
  const dlg = el('dialog', { class: 'sp-dialog sp-mail-kbd-dlg', 'aria-label': '邮箱快捷键' },
    el('div', { class: 'sp-mail-shield-head' },
      el('div', { class: 'sp-mail-shield-title' }, spIcon('keyboard'), el('span', {}, '邮箱快捷键')),
      el('button', { type: 'button', class: 'sp-mail-icon-btn', 'aria-label': '关闭', onclick: () => dlg.close() }, spIcon('close'))),
    el('div', { class: 'sp-mail-kbd-grid' },
      ...rows.map(([k, d]) => el('div', { class: 'sp-mail-kbd-row' }, el('kbd', {}, k), el('span', {}, d)))));
  dlg.addEventListener('close', () => dlg.remove());
  dlg.addEventListener('click', (e) => { if (e.target === dlg) dlg.close(); });
  document.body.append(dlg);
  dlg.showModal();
}
