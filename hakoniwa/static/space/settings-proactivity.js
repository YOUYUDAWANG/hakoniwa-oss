// 设置 · 主动打扰节律与专注免打扰面板（Phase 3 Track A）
// 对接 GET/PUT /api/proactivity/policy（乐观锁 expected_version，处理 409 冲突、迟到响应与未知保存状态）。
import { el, toast } from '../lib.js';

function formatJstHm(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (!Number.isFinite(d.getTime())) return '';
  try {
    return new Intl.DateTimeFormat('zh-CN', {
      timeZone: 'Asia/Tokyo',
      hour: '2-digit',
      minute: '2-digit',
      hour12: false,
    }).format(d);
  } catch {
    return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
  }
}

function remainingMinutes(iso) {
  if (!iso) return 0;
  const ms = Date.parse(iso) - Date.now();
  return Number.isFinite(ms) && ms > 0 ? Math.ceil(ms / 60000) : 0;
}

export function createProactivityControls({ cleanups = [] } = {}) {
  const wrap = el('div', { class: 'sp-set-proactivity', style: 'display:contents' });
  let disposed = false;
  let policy = null;
  let busy = false;
  let loadSeq = 0;
  let saveSeq = 0;
  let activeController = null;
  let ticker = 0;

  const statusNote = el('span', { class: 'sp-set-row-sub', role: 'status', 'aria-live': 'polite' }, '正在读取打扰节律…');
  const refreshBtn = el('button', {
    type: 'button',
    class: 'btn quiet',
    hidden: true,
    onclick: () => { void loadPolicy(); },
  }, '刷新核对');

  const dndStatus = el('span', { class: 'sp-set-row-sub' }, '—');
  const dndClearBtn = el('button', {
    type: 'button',
    class: 'btn quiet',
    hidden: true,
    onclick: () => { void savePatch({ dnd_minutes: 0 }, '已关闭专注免打扰'); },
  }, '取消免打扰');
  const dndBtns = [
    { mins: 30, label: '30 分钟' },
    { mins: 60, label: '1 小时' },
    { mins: 120, label: '2 小时' },
  ].map(({ mins, label }) => el('button', {
    type: 'button',
    class: 'btn quiet',
    onclick: () => { void savePatch({ dnd_minutes: mins }, `已开启 ${label} 专注免打扰`); },
  }, label));

  const quietSwitch = el('input', {
    type: 'checkbox',
    role: 'switch',
    class: 'ui-switch',
    'aria-label': '夜间静默时段',
    onchange: () => {
      void savePatch({ quiet_hours_enabled: quietSwitch.checked }, quietSwitch.checked ? '已开启夜间静默' : '已关闭夜间静默');
    },
  });
  const quietStart = el('input', {
    type: 'time',
    class: 'sp-set-input',
    'aria-label': '静默开始时间',
    style: 'width:auto;min-width:96px',
    onchange: () => { void saveQuietWindow(); },
  });
  const quietEnd = el('input', {
    type: 'time',
    class: 'sp-set-input',
    'aria-label': '静默结束时间',
    style: 'width:auto;min-width:96px',
    onchange: () => { void saveQuietWindow(); },
  });

  const batchesSwitch = el('input', {
    type: 'checkbox',
    role: 'switch',
    class: 'ui-switch',
    'aria-label': '事件汇总推送',
    onchange: () => {
      void savePatch({ allow_event_batches: batchesSwitch.checked }, batchesSwitch.checked ? '已开启事件汇总' : '已暂停事件汇总');
    },
  });

  const followupSwitch = el('input', {
    type: 'checkbox',
    role: 'switch',
    class: 'ui-switch',
    'aria-label': '小夏主动回看',
    onchange: () => {
      void savePatch({ allow_autonomous_followup: followupSwitch.checked }, followupSwitch.checked ? '已开启小夏主动回看' : '已暂停小夏主动回看');
    },
  });

  const capSelect = el('select', {
    class: 'sp-set-input',
    'aria-label': '每小时最多汇总几批',
    style: 'width:auto;min-width:86px',
    onchange: () => {
      const n = Number(capSelect.value);
      if (Number.isInteger(n) && n >= 1 && n <= 12) {
        void savePatch({ hourly_batch_cap: n }, `每小时汇总上限已设为 ${n} 批`);
      }
    },
  }, ...Array.from({ length: 12 }, (_, idx) => el('option', { value: String(idx + 1) }, `${idx + 1} 批/小时`)));

  const eventTasksSelect = el('select', {
    class: 'sp-set-input',
    'aria-label': '高价值事件自动预备任务',
    style: 'width:auto;min-width:132px',
    onchange: () => {
      const val = String(eventTasksSelect.value || 'off');
      if (val === 'off' || val === 'observe' || val === 'prepare') {
        const label = val === 'prepare' ? '受限静默预备' : (val === 'observe' ? '仅记录候选' : '关闭');
        void savePatch({ event_tasks_mode: val }, `事件自动预备任务已设为「${label}」`);
      }
    },
  },
    el('option', { value: 'off' }, '关闭'),
    el('option', { value: 'observe' }, '仅记录候选'),
    el('option', { value: 'prepare' }, '受限静默预备'),
  );

  const controls = [quietSwitch, quietStart, quietEnd, batchesSwitch, followupSwitch, capSelect, eventTasksSelect, ...dndBtns, dndClearBtn];
  function setDisabled(flag) {
    for (const c of controls) c.disabled = flag;
  }
  setDisabled(true);

  function renderDndCopy() {
    if (!policy) return;
    const mins = remainingMinutes(policy.dnd_until);
    if (mins > 0) {
      dndStatus.textContent = `专注免打扰中，至 ${formatJstHm(policy.dnd_until)}（约剩 ${mins} 分钟）· 手机与桌面静音，本人交办仍保留`;
      dndClearBtn.hidden = false;
    } else {
      dndStatus.textContent = '开启后暂停事件汇总与自主回看，iOS 通知静默不响铃，桌面不弹窗';
      dndClearBtn.hidden = true;
    }
  }

  function applyPolicy(p) {
    policy = p;
    quietSwitch.checked = Boolean(p.quiet_hours_enabled);
    quietStart.value = p.quiet_start || '23:30';
    quietEnd.value = p.quiet_end || '07:30';
    quietStart.disabled = busy || !quietSwitch.checked;
    quietEnd.disabled = busy || !quietSwitch.checked;
    batchesSwitch.checked = Boolean(p.allow_event_batches);
    followupSwitch.checked = Boolean(p.allow_autonomous_followup);
    capSelect.value = String(p.hourly_batch_cap || 4);
    eventTasksSelect.value = ['off', 'observe', 'prepare'].includes(p.event_tasks_mode) ? p.event_tasks_mode : 'off';
    renderDndCopy();
  }

  async function saveQuietWindow() {
    if (!policy) return;
    const qs = (quietStart.value || '').trim();
    const qe = (quietEnd.value || '').trim();
    if (!/^\d{2}:\d{2}$/.test(qs) || !/^\d{2}:\d{2}$/.test(qe)) return;
    if (qs === qe) {
      toast('静默开始与结束时间不能相同', 'error');
      applyPolicy(policy);
      return;
    }
    await savePatch({ quiet_start: qs, quiet_end: qe }, `夜间静默已设为 ${qs}–${qe}`);
  }

  async function loadPolicy() {
    const seq = ++loadSeq;
    activeController?.abort();
    const ac = new AbortController();
    activeController = ac;
    setDisabled(true);
    statusNote.textContent = '正在读取打扰节律…';
    refreshBtn.hidden = true;
    try {
      const resp = await fetch('/api/proactivity/policy', {
        method: 'GET',
        credentials: 'same-origin',
        cache: 'no-store',
        signal: ac.signal,
      });
      if (disposed || seq !== loadSeq) return;
      const data = await resp.json().catch(() => ({}));
      if (disposed || seq !== loadSeq) return;
      if (resp.status === 403) {
        statusNote.textContent = '当前账号无权查看或调整主动打扰设置';
        return;
      }
      if (!resp.ok || !data?.policy) {
        statusNote.textContent = data?.detail || '打扰节律暂时没取到，可以稍后刷新核对';
        refreshBtn.hidden = false;
        return;
      }
      setDisabled(false);
      applyPolicy(data.policy);
      statusNote.textContent = `按东京时间（JST）生效 · 版本 v${data.policy.version}`;
    } catch (err) {
      if (disposed || seq !== loadSeq || err?.name === 'AbortError') return;
      statusNote.textContent = '连接异常，未能读取主动打扰配置';
      refreshBtn.hidden = false;
    }
  }

  async function savePatch(patch, okMsg) {
    if (!policy || busy) {
      if (policy) applyPolicy(policy);
      return;
    }
    ++loadSeq;
    activeController?.abort();
    const seq = ++saveSeq;
    busy = true;
    setDisabled(true);
    refreshBtn.hidden = true;
    statusNote.textContent = '正在保存…';
    try {
      const resp = await fetch('/api/proactivity/policy', {
        method: 'PUT',
        credentials: 'same-origin',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ ...patch, expected_version: policy.version }),
      });
      if (disposed || seq !== saveSeq) return;
      const data = await resp.json().catch(() => ({}));
      if (disposed || seq !== saveSeq) return;
      if (resp.status === 409 && data?.policy) {
        busy = false;
        setDisabled(false);
        applyPolicy(data.policy);
        statusNote.textContent = `另一台设备刚改过配置，已同步为最新（v${data.policy.version}）`;
        toast('另一台设备刚改过配置，已同步最新设置');
        return;
      }
      if (!resp.ok || !data?.policy) {
        busy = false;
        setDisabled(false);
        applyPolicy(policy);
        const uncertain = resp.status >= 500 || resp.status === 408 || resp.status === 429;
        const detail = uncertain
          ? `服务响应异常（HTTP ${resp.status}），保存结果未确认`
          : (data?.detail || `保存未通过（HTTP ${resp.status}）`);
        statusNote.textContent = `${detail} · 请点击「刷新核对」`;
        refreshBtn.hidden = false;
        toast(detail, 'error');
        return;
      }
      busy = false;
      setDisabled(false);
      applyPolicy(data.policy);
      statusNote.textContent = `已保存 · 按东京时间生效（v${data.policy.version}）`;
      if (okMsg) toast(okMsg);
    } catch {
      if (disposed || seq !== saveSeq) return;
      busy = false;
      setDisabled(false);
      applyPolicy(policy);
      statusNote.textContent = '网络中断，保存结果未确认，请点击「刷新核对」';
      refreshBtn.hidden = false;
      toast('保存结果未确认，请刷新核对', 'error');
    }
  }

  const dndRow = el('div', { class: 'sp-set-row' },
    el('div', { class: 'sp-set-row-copy' },
      el('span', { class: 'sp-set-row-title' }, '专注免打扰'),
      dndStatus),
    el('div', { style: 'display:flex;gap:6px;flex-wrap:wrap;justify-content:flex-end' }, ...dndBtns, dndClearBtn));

  const quietRow = el('div', { class: 'sp-set-row' },
    el('div', { class: 'sp-set-row-copy' },
      el('span', { class: 'sp-set-row-title' }, '夜间静默时段（JST）'),
      el('span', { class: 'sp-set-row-sub' }, '期间暂存普通事件与自主回看，iOS 与网页推送静音不打扰')),
    el('div', { style: 'display:flex;gap:8px;align-items:center;flex-wrap:wrap;justify-content:flex-end' },
      quietStart, el('span', { class: 'sp-set-row-sub' }, '至'), quietEnd, quietSwitch));

  const batchesRow = el('div', { class: 'sp-set-row' },
    el('div', { class: 'sp-set-row-copy' },
      el('span', { class: 'sp-set-row-title' }, '事件汇总推送'),
      el('span', { class: 'sp-set-row-sub' }, '关闭后不再汇总日常动态；故障告警与你亲自交办的事仍保留')),
    batchesSwitch);

  const followupRow = el('div', { class: 'sp-set-row' },
    el('div', { class: 'sp-set-row-copy' },
      el('span', { class: 'sp-set-row-title' }, '小夏主动回看'),
      el('span', { class: 'sp-set-row-sub' }, '仅控制小夏自主发起的回看；你托付的挂念与定时提醒始终保留')),
    followupSwitch);

  const capRow = el('div', { class: 'sp-set-row' },
    el('div', { class: 'sp-set-row-copy' },
      el('span', { class: 'sp-set-row-title' }, '每小时汇总上限'),
      el('span', { class: 'sp-set-row-sub' }, '超出后留待下一小时合并，避免连续刷屏')),
    capSelect);

  const eventTasksRow = el('div', { class: 'sp-set-row' },
    el('div', { class: 'sp-set-row-copy' },
      el('span', { class: 'sp-set-row-title' }, '事件自动预备任务'),
      el('span', { class: 'sp-set-row-sub' }, '重要邮件/账务/日程触发时在受限只读身份下静默整理候选稿（绝不外发或改数据，每日上限 6 次）')),
    eventTasksSelect);

  const statusRow = el('div', { class: 'sp-set-row' },
    el('div', { class: 'sp-set-row-copy' }, statusNote),
    refreshBtn);

  wrap.append(dndRow, quietRow, batchesRow, followupRow, capRow, eventTasksRow, statusRow);
  ticker = window.setInterval(renderDndCopy, 30000);
  cleanups.push(() => {
    disposed = true;
    activeController?.abort();
    window.clearInterval(ticker);
  });
  void loadPolicy();
  return wrap;
}
