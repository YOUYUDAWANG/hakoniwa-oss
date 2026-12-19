import { api, el, toast } from '../lib.js';

export function createCinemaScheduleLoader({ host, active, ready }) {
  const status = el('p', { class: 'sp-cin-note', role: 'status' });
  const retry = el('button', { type: 'button', class: 'sp-cin-ghost', hidden: true, onclick: () => void load() }, '重试');
  const panel = el('div', { class: 'sp-cin-pagination' }, status, retry);
  let pending = false;

  async function load() {
    if (!active()) return;
    if (!host.contains(panel)) host.replaceChildren(panel);
    if (pending) return;
    pending = true;
    status.textContent = '正在读取当季新番时间表…';
    retry.setAttribute('aria-disabled', 'true');
    let data;
    try {
      data = await api('/api/cinema/schedule', {}, { gatewayRetryMs: [600] });
      if (data.ok === false || !Array.isArray(data.days)) throw new Error('Unusable schedule');
    } catch {
      status.textContent = '时间表读不到，稍后可以重试。';
      retry.hidden = false;
      return;
    } finally {
      retry.removeAttribute('aria-disabled');
      pending = false;
    }
    const restoreFocus = active() && document.activeElement === retry;
    ready(data);
    if (restoreFocus) host.querySelector('[aria-selected="true"], .sp-cin-note[tabindex="-1"]')?.focus({ preventScroll: true });
  }
  return { load };
}


// Pending writes belong to each title, not to a button that can disappear
// when the weekday changes. Only an active schedule consumes a repaint.
export function createCinemaScheduleFollow({ host, scroller, active, getData, redraw }) {
  const pending = new Set();
  const cardSelector = '[data-schedule-name]';
  const isPending = (title) => pending.has(title);

  function sync(title) {
    for (const card of host.querySelectorAll(cardSelector)) {
      if (card.dataset.scheduleName !== title) continue;
      const button = card.querySelector('.sp-cin-sched-sub');
      if (!button) continue;
      button.setAttribute('aria-disabled', String(isPending(title)));
      button.textContent = isPending(title) ? '追番中…' : '+ 追番';
    }
  }

  function repaint() {
    const node = document.activeElement;
    const keepWeekday = host.contains(node) && node.matches('.sp-cin-weekdays [role="tab"]');
    const card = host.contains(node) && node.closest(cardSelector);
    const group = card && (card.closest('.sp-cin-follow-sec') ? '.sp-cin-follow-sec' : ':scope > .sp-cin-grid');
    const title = card?.dataset?.scheduleName;
    const keepAction = node?.classList.contains('sp-cin-sched-sub');
    const top = scroller.scrollTop;
    redraw();
    scroller.scrollTop = top;
    let next;
    if (keepWeekday) next = host.querySelector('.sp-cin-weekdays [aria-selected="true"]');
    else if (title) {
      const newCard = [...host.querySelectorAll(group + ' ' + cardSelector)].find(el => el.dataset.scheduleName === title);
      next = (keepAction && newCard?.querySelector('.sp-cin-sched-sub')) || newCard?.querySelector('.sp-cin-poster');
    }
    next?.focus({ preventScroll: true });
  }

  async function subscribe(item) {
    const title = item?.name;
    if (!title || !active() || isPending(title) || item.subscribed) return;
    pending.add(title);
    sync(title);
    let completed = false;
    try {
      const result = await api('/api/cinema/media/subscribe', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ title }),
      });
      if (!result.ok) { toast(result.error || '订阅没成', 'error'); return; }
      item.subscribed = true;
      const data = getData();
      if (data) {
        for (const day of (data.days || [])) {
          for (const row of (day.items || [])) if (row.name === title) row.subscribed = true;
        }
        const following = data.following || (data.following = []);
        if (!following.some(row => row.name === title)) following.unshift({ ...item, subscribed: true });
      }
      completed = true;
      toast(`已加入追番：${title}`);
    } catch (error) {
      toast(`订阅失败：${error.message}`, 'error');
    } finally {
      pending.delete(title);
      if (completed && active()) repaint();
      else sync(title);
    }
  }

  return { isPending, subscribe };
}

export function createCinemaSchedule({ wallHost, scroller, scheduleActive, openDetail, openBring, setBackdrop, focusable, img }) {
  let readAt = 0;
  let scheduleData = null, scheduleDay = ((new Date().getDay() + 6) % 7) + 1;
  const SHORT_DAYS = { 1: '周一', 2: '周二', 3: '周三', 4: '周四', 5: '周五', 6: '周六', 7: '周日' };

  function scheduleCard(it, { showWeekday = false } = {}) {
    const openOrBring = () => {
      if (it.in_library && it.emby_id) { void openDetail(it.emby_id); return; }
      void openBring(it.name);
    };
    const pending = scheduleFollow.isPending(it.name);
    const known = scheduleData?.emby_synced !== false && scheduleData?.subs_synced !== false;
    const subBtn = (known && !it.in_library && !it.subscribed) ? el('button', {
      type: 'button', class: 'sp-cin-sched-sub', title: '自动追更入库',
      'aria-label': `追番：${it.name}`, 'aria-disabled': String(pending),
      onclick: (event) => { event.stopPropagation(); void scheduleFollow.subscribe(it); },
    }, pending ? '追番中…' : '+ 追番') : null;
    const badgeText = it.in_library ? (it.unplayed ? `未看 ${it.unplayed}` : '已入库') : (it.subscribed ? (known ? '待入库' : '已追番') : '');
    const subLine = [
      showWeekday && it.weekday_id ? (SHORT_DAYS[it.weekday_id] || it.weekday_label || '') : '',
      it.score ? `★ ${it.score}` : '',
      !showWeekday ? (it.air_date || '') : '',
    ].filter(Boolean).join(' · ');
    const cardBtn = el('button', { type: 'button', class: 'sp-cin-poster', onclick: openOrBring },
      el('span', { class: 'sp-cin-poster-art' },
        img(it.poster, 'sp-cin-img'),
        badgeText ? el('span', { class: `sp-cin-badge${it.in_library ? ' is-inlib' : ''}` }, badgeText) : null),
      el('span', { class: 'sp-cin-cap' },
        el('b', {}, it.name),
        subLine ? el('small', { class: 'num' }, subLine) : null));
    if (it.poster) {
      focusable(cardBtn, {
        id: it.emby_id,
        type: 'Series',
        name: it.name,
        poster: it.poster,
        backdrop: it.poster,
        year: it.air_date ? it.air_date.slice(0, 4) : '',
        score: it.score ? `Bangumi ${it.score}` : '',
      });
    }
    return el('div', { class: 'sp-cin-still-wrap', 'data-schedule-name': it.name }, cardBtn, subBtn);
  }

  function renderSchedule() {
    if (Date.now() - readAt > 600_000) scheduleData = null;
    if (!scheduleData) return scheduleLoader.load();
    const days = scheduleData.days || [];
    const following = scheduleData.following || [];
    const todayId = ((new Date().getDay() + 6) % 7) + 1;
    const activeDay = days.find((d) => d.id === scheduleDay) || days.find((d) => d.id === todayId) || days[0];
    const parts = [];
    const unavailable = [scheduleData.emby_synced === false && '片库', scheduleData.subs_synced === false && '订阅'].filter(Boolean);
    if (unavailable.length) parts.push(el('p', { class: 'sp-cin-note', role: 'status' },
      `${unavailable.join('、')}暂未同步 `, el('button', { type: 'button', class: 'sp-cin-textbtn',
        onclick: () => { scheduleData = null; void scheduleLoader.load(); } }, '重试')));
    if (days.length) {
      parts.push(el('div', { class: 'sp-cin-weekdays', role: 'tablist', 'aria-label': '每日放送' }, ...days.map((d) => {
        const shortName = SHORT_DAYS[d.id] || d.label;
        return el('button', {
          type: 'button', role: 'tab',
          class: `sp-cin-cat is-small${d.id === activeDay?.id ? ' is-active' : ''}`,
          'aria-selected': String(d.id === activeDay?.id),
          onclick: (event) => {
            if (d.id === activeDay?.id) return;
            scheduleDay = d.id;
            const top = scroller.scrollTop, focused = document.activeElement === event.currentTarget;
            void renderSchedule();
            scroller.scrollTop = top;
            if (focused) wallHost.querySelector('.sp-cin-weekdays [aria-selected="true"]')?.focus({ preventScroll: true });
          },
        }, d.id === todayId ? `${shortName} · 今天` : shortName);
      })));
    }
    const rank = it => it.in_library && it.unplayed ? 0 : it.in_library || it.subscribed ? 1 : 2;
    const items = [...(activeDay?.items || [])].sort((a, b) => rank(a) - rank(b));
    setBackdrop(items.find(it => it.poster)?.poster || following.find(it => it.poster)?.poster || '', { poster: true });
    if (!items.length) {
      parts.push(el('p', { class: 'sp-cin-note', tabindex: '-1' }, scheduleData.error || (activeDay?.id === todayId ? '今天没有更新条目' : '当天没有更新条目')));
    } else {
      parts.push(el('div', { class: 'sp-cin-grid' }, ...items.map((it) => scheduleCard(it))));
    }
    if (following.length) {
      parts.push(el('section', { class: 'sp-cin-follow-sec' },
        el('h3', { class: 'sp-cin-sec-head' }, '我在追'),
        el('div', { class: 'sp-cin-grid' }, ...following.map((it) => scheduleCard(it, { showWeekday: true })))));
    }
    wallHost.replaceChildren(...parts);
  }

  const scheduleFollow = createCinemaScheduleFollow({
    host: wallHost, scroller, active: scheduleActive, getData: () => scheduleData, redraw: () => void renderSchedule(),
  });
  const scheduleLoader = createCinemaScheduleLoader({ host: wallHost, active: scheduleActive, ready: (data) => { readAt = Date.now(); scheduleData = data; if (scheduleActive()) void renderSchedule(); } });

  return renderSchedule;
}
