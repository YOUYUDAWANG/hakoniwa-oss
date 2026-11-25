// 「机器」页 · 运行与维护模块（2026-11-23 从设置页迁入：用量统计、手动执行任务、最近运行记录、历史回填）
import { el, api, post, clock, toast, confirmDialog } from '../lib.js';

const JOB_LABELS = {
  morning: '早报',
  evening: '晚间整理',
  weekly: '周回顾',
  monthly: '月报',
  yearly: '年度回顾',
  ask: '对话',
  intake: '一句话录入',
  backfill: '从年轮回填',
  triage: '待办清理',
  register: '登记资源',
  follow_up: '自动跟进',
  routine: '定时例行',
  desk: '摆台面',
  day_close: '收这一天',
  pm_patrol: '项目总管巡检',
};
const MANUAL_JOBS = ['morning', 'evening', 'weekly', 'monthly', 'yearly', 'backfill'];
const RUN_STATUS = { running: ['运行中', 'is-warn'], done: ['已完成', 'is-ok'], failed: ['失败', 'is-bad'], cancelled: ['已停下', ''] };
const KIND_LABEL = { diary: '日记', essay: '随笔', note: '笔记', excerpt: '摘抄', chat: '对话' };
const TABLE_LABEL = { journal: '日记', people: '人', life_events: '经历', conclusions: '结论', excerpts: '摘抄' };

const fmtTok = (n) => (n >= 1e6 ? `${(n / 1e6).toFixed(n >= 1e7 ? 0 : 1)}M` : n >= 1e3 ? `${Math.round(n / 1e3)}k` : String(n ?? 0));

async function pollRun(runId, onTick) {
  for (let i = 0; i < 180; i += 1) {
    const r = await api(`/api/butler/runs/${runId}`);
    if (r.status !== 'running') return r;
    onTick?.(i);
    await new Promise((ok) => setTimeout(ok, 1500));
  }
  return { status: 'running', error: '仍在后台运行' };
}

function renderUsageBlock(usage) {
  if (!usage) return null;
  const cap = usage.daily_tokens;
  const pct = cap ? Math.min(100, Math.round((usage.today.tokens / cap) * 100)) : null;
  const jobs = Object.entries(usage.week?.by_job || {}).sort((a, b) => b[1].tokens - a[1].tokens);
  let showAll = false;
  const listHost = el('div', { class: 'sp-fops-usage-list' });

  const paintJobs = () => {
    if (!jobs.length) { listHost.replaceChildren(); return; }
    const shown = showAll ? jobs : jobs.slice(0, 6);
    const ul = el('ul', { class: 'sp-fops-list' }, ...shown.map(([job, s]) => el('li', { class: 'sp-fops-row' },
      el('span', { class: 'sp-fops-name' }, JOB_LABELS[job] || job),
      el('span', { class: 'sp-fops-meta num' }, `${fmtTok(s.tokens)} · ${s.runs} 轮${usage.today?.by_job?.[job] ? `（今日 ${fmtTok(usage.today.by_job[job].tokens)}）` : ''}`))));
    const btn = jobs.length > 6 ? el('button', {
      type: 'button', class: 'sp-fops-pill',
      onclick: () => { showAll = !showAll; paintJobs(); },
    }, showAll ? '收起明细' : `展开全部 ${jobs.length} 项`) : null;
    listHost.replaceChildren(...[ul, btn].filter(Boolean));
  };
  paintJobs();

  return el('div', { class: 'sp-fops-block' },
    el('div', { class: 'sp-fops-subhead' }, el('span', {}, '模型用量')),
    el('div', { class: 'sp-fops-kpis' },
      el('div', { class: 'sp-fops-kpi' },
        el('span', { class: 'sp-fops-kpi-label' }, '今日用量'),
        el('strong', { class: 'sp-fops-kpi-val num' }, `${fmtTok(usage.today?.tokens || 0)}`),
        el('span', { class: 'sp-fops-kpi-sub num' }, `${usage.today?.runs || 0} 轮${cap ? ` · 上限 ${fmtTok(cap)}（${pct}%）` : ' · 不限'}`),
        cap ? el('div', { class: 'sp-bar-track sp-fops-bar' }, el('span', { class: `sp-bar-fill ${pct >= 100 ? 'is-danger' : pct >= 80 ? 'is-warn' : 'is-emerald'}`, style: `width:${pct}%` })) : null),
      el('div', { class: 'sp-fops-kpi' },
        el('span', { class: 'sp-fops-kpi-label' }, '近 7 天'),
        el('strong', { class: 'sp-fops-kpi-val num' }, `${fmtTok(usage.week?.tokens || 0)}`),
        el('span', { class: 'sp-fops-kpi-sub num' }, `${usage.week?.runs || 0} 轮`))),
    listHost);
}

function renderManualBlock(ready, missed, reload) {
  const out = el('span', { class: 'sp-fops-meta' });
  const btns = MANUAL_JOBS.map((job) => el('button', {
    type: 'button', class: 'sp-fops-pill', disabled: !ready,
    onclick: async () => {
      if (job === 'backfill' && !await confirmDialog('从年轮回填人物与经历？', { detail: '每条都能随时撤销。', confirm: '开始回填' })) return;
      for (const b of btns) b.disabled = true;
      out.textContent = `${JOB_LABELS[job]}运行中…`;
      try {
        const { run } = await post('/api/butler/run', { job });
        const r = await pollRun(run, (n) => { out.textContent = `${JOB_LABELS[job]}运行中${'.'.repeat((n % 3) + 1)}`; });
        out.textContent = r.status === 'done' ? `${JOB_LABELS[job]}已完成` : `未完成：${r.error || r.status}`;
        if (r.status === 'done') toast(`${JOB_LABELS[job]}已完成`);
        setTimeout(reload, 800);
      } catch (e) {
        out.textContent = e?.message || '触发失败';
        for (const b of btns) b.disabled = !ready;
      }
    },
  }, JOB_LABELS[job]));

  return el('div', { class: 'sp-fops-block' },
    el('div', { class: 'sp-fops-subhead' },
      el('span', {}, '手动执行任务'),
      !ready ? el('small', {}, '模型未就绪') : null),
    el('div', { class: 'sp-fops-btn-row' }, ...btns),
    out,
    Array.isArray(missed) && missed.length
      ? el('p', { class: 'sp-fops-warn' }, `近期漏跑：${missed.map((m) => `${m.label || m.job}（${m.slot || ''}）`).join('、')}`)
      : null);
}

function renderRunsBlock(runs, reload) {
  let showAll = false;
  const wrap = el('div', { class: 'sp-fops-block' });
  const paint = () => {
    const shown = showAll ? runs : runs.slice(0, 5);
    const list = shown.length
      ? el('ul', { class: 'sp-fops-list' }, ...shown.map((r) => {
        const [stLabel, stTone] = RUN_STATUS[r.status] || [r.status || '未知', ''];
        const title = JOB_LABELS[r.job] || r.label || r.job;
        const meta = [clock(r.started_at), r.model, r.steps ? `${r.steps} 步` : '', (r.tokens_in || r.tokens_out) ? `${fmtTok((r.tokens_in || 0) + (r.tokens_out || 0))} tokens` : ''].filter(Boolean).join(' · ');
        return el('li', { class: 'sp-fops-run-item' },
          el('div', { class: 'sp-fops-row' },
            el('div', { class: 'sp-fops-run-main' },
              el('span', { class: 'sp-fops-name' }, title, el('span', { class: `sp-fops-tag ${stTone}` }, stLabel)),
              el('span', { class: 'sp-fops-meta num' }, meta)),
            r.status === 'running' ? el('button', {
              type: 'button', class: 'sp-fops-pill',
              onclick: async (e) => {
                const b = e.currentTarget;
                b.disabled = true;
                try {
                  const s = await post(`/api/butler/runs/${r.id}/cancel`, {});
                  b.textContent = s.stopped ? '正在停下…' : '已结束';
                  setTimeout(reload, 600);
                } catch (err) { b.disabled = false; toast(err?.message || '停不下', 'error'); }
              },
            }, '停下') : null),
          r.answer ? el('details', { class: 'sp-fops-answer' }, el('summary', {}, '查看输出'), el('p', {}, r.answer)) : null);
      }))
      : el('p', { class: 'sp-muted-note' }, '暂无近期运行记录。');

    wrap.replaceChildren(...[
      el('div', { class: 'sp-fops-subhead' },
        el('span', {}, '最近运行记录'),
        runs.length ? el('small', { class: 'num' }, `${runs.length} 轮`) : null),
      list,
      runs.length > 5 ? el('button', {
        type: 'button', class: 'sp-fops-pill',
        onclick: () => { showAll = !showAll; paint(); },
      }, showAll ? '收起记录' : `展开全部 ${runs.length} 条`) : null,
    ].filter(Boolean));
  };
  paint();
  return wrap;
}

function renderBackfillFold(bf, reload) {
  const sources = (bf?.sources || []).filter((s) => s.docs > 0 || Object.keys(s.rows || {}).length > 0);
  const rows = sources.map((s) => {
    const kinds = Object.entries(s.kinds || {}).map(([k, n]) => `${KIND_LABEL[k] || k} ${n}`).join(' · ');
    const tbl = Object.entries(s.rows || {}).map(([t, n]) => `${TABLE_LABEL[t] || t} ${n}`).join(' · ');
    return el('li', { class: 'sp-fops-row' },
      el('div', { class: 'sp-fops-run-main' },
        el('span', { class: 'sp-fops-name' }, s.source,
          el('span', { class: 'sp-fops-meta num' }, `${s.docs} 份材料${kinds ? `（${kinds}）` : ''}${s.first ? ` · ${s.first} 至 ${s.last}` : ''}`)),
        tbl ? el('span', { class: 'sp-fops-meta num' }, tbl) : null),
      el('button', {
        type: 'button', class: 'sp-fops-pill is-danger',
        onclick: async (e) => {
          const b = e.currentTarget;
          if (!await confirmDialog(`撤掉「${s.source}」回填的全部记录？`, { detail: '你自己改过的会保留。', confirm: '整批撤销', destructive: true })) return;
          b.disabled = true;
          try {
            const r = await post('/api/backfill/undo', { source: s.source });
            const n = Object.values(r.deleted || {}).reduce((a, v) => a + v, 0);
            toast(`已撤掉 ${n} 条记录`);
            reload();
          } catch (err) { b.disabled = false; toast(err?.message || '撤销失败', 'error'); }
        },
      }, '整批撤销'));
  });

  return el('details', { class: 'sp-fops-fold' },
    el('summary', {},
      el('span', {}, '历史数据回填'),
      el('small', { class: 'num' }, sources.length ? `${sources.length} 个来源` : '暂无')),
    el('div', { class: 'sp-fops-fold-body' },
      bf?.error ? el('p', { class: 'sp-fops-warn' }, bf.error) : null,
      rows.length ? el('ul', { class: 'sp-fops-list' }, ...rows) : el('p', { class: 'sp-muted-note' }, '还没有导入过历史回填批次。'),
      el('p', { class: 'sp-fops-meta' }, '本机命令行导入：hakoniwa backfill scan obsidian <目录> 后执行 hakoniwa backfill apply obsidian')));
}

/** 创建可复用的「运行与维护」卡片实例（节点切换重绘时不重复请求） */
export function createFleetOpsCard() {
  let loaded = false;
  let loading = false;
  const body = el('div', { class: 'sp-fops-body' }, el('p', { class: 'sp-muted-note' }, '读取运行与用量数据…'));
  const refreshBtn = el('button', {
    type: 'button', class: 'sp-fops-pill',
    onclick: () => { void load(true); },
  }, '刷新');

  const card = el('section', { class: 'sp-glass-card sp-obs-side-card sp-fleet-ops-card' },
    el('div', { class: 'sp-card-head-compact' },
      el('h2', { class: 'sp-card-h2' }, '运行与维护'),
      refreshBtn),
    body);

  async function load(force = false) {
    if (loading || (loaded && !force)) return;
    loading = true;
    refreshBtn.disabled = true;
    try {
      const [ops, bf] = await Promise.all([
        api('/api/butler/ops'),
        api('/api/backfill').catch((e) => ({ sources: [], error: e?.message })),
      ]);
      loaded = true;
      body.replaceChildren(...[
        renderUsageBlock(ops.usage),
        renderManualBlock(Boolean(ops.ready), ops.missed, () => load(true)),
        renderRunsBlock(ops.runs || [], () => load(true)),
        renderBackfillFold(bf, () => load(true)),
      ].filter(Boolean));
    } catch (err) {
      body.replaceChildren(el('p', { class: 'sp-muted-note' }, `暂时读不到运行数据：${err?.message || '网络异常'}`));
    } finally {
      loading = false;
      refreshBtn.disabled = false;
    }
  }

  return { node: card, ensureLoaded: () => { void load(false); } };
}
