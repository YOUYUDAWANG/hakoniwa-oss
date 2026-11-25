// 设置 · 「理解与规则」分页（年轮身份 + 可搜可折叠的观察笔记 + 通知过滤规则 + 采纳统计折叠）
import { el, api, post, clock, toast, confirmDialog } from '../lib.js';

const KIND_HINT = { 结案: '关待办', 派活: '交给 agent', 联系: '该联系谁', 目标: '目标', 记录: '记一笔', 整理: '登记和整理', 提醒: '提醒', 回填: '回填', 待办: '待办', 其他: '其他' };
const ATT_KIND = { allow: ['放行', 'is-ok'], mute: ['静音', 'is-muted'], quiet: ['安静归档', 'is-warn'] };
const NOTES_PREVIEW = 8;

function inlineEditor(initial, onSave, saveLabel = '保存') {
  const box = el('div', { class: 'sp-set-editor', hidden: true });
  const ta = el('textarea', { rows: '3', class: 'sp-set-input', 'aria-label': '编辑内容' });
  ta.value = initial;
  const msg = el('span', { class: 'sp-set-msg' });
  const saveBtn = el('button', {
    class: 'btn', type: 'button',
    onclick: async () => {
      const v = ta.value.trim();
      if (!v) { ta.focus(); return; }
      saveBtn.disabled = true;
      msg.textContent = '保存中…';
      try {
        await onSave(v);
        box.hidden = true;
      } catch (err) {
        msg.textContent = err?.message || '保存失败';
        saveBtn.disabled = false;
      }
    },
  }, saveLabel);
  box.append(ta, el('div', { class: 'sp-set-actions' },
    saveBtn,
    el('button', { class: 'btn quiet', type: 'button', onclick: () => { box.hidden = true; } }, '取消'),
    msg));
  const toggle = () => {
    box.hidden = !box.hidden;
    if (!box.hidden) ta.focus();
  };
  return { box, toggle };
}

function renderIdentitySection(u, reload) {
  const list = u.identity?.length
    ? el('ul', { class: 'sp-set-list' }, ...u.identity.map((f) => {
      const ed = f.correctable ? inlineEditor(f.text, async (text) => {
        await post(`/api/understanding/identity/${f.id}`, { text, version: f.version });
        toast('已更新为你的决定');
        reload();
      }) : null;
      return el('li', { class: 'sp-set-item' },
        el('div', { class: 'sp-set-row' },
          el('div', { class: 'sp-set-row-copy' },
            el('span', { class: 'sp-set-row-title' }, f.text),
            el('span', { class: 'sp-set-row-sub num' }, `年轮 #${f.id} · ${f.evidence_date || '日期不明'}`)),
          el('div', { class: 'sp-set-row-acts' },
            ed
              ? el('button', { type: 'button', class: 'sp-set-pill-btn', onclick: ed.toggle }, '改')
              : el('span', { class: 'sp-set-row-sub' }, '需去年轮改'))),
        ed ? ed.box : null);
    }))
    : el('p', { class: 'hint' }, u.identity_error ? '' : '还没有记录身份层偏好。');

  return el('section', { class: 'sp-set-sec' },
    el('div', { class: 'sp-set-sec-head' },
      el('h2', {}, '长期画像'),
      el('span', { class: 'sp-set-count num' }, `${(u.identity || []).length} 条`)),
    u.identity_error ? el('p', { class: 'sp-set-err' }, u.identity_error) : null,
    list);
}

function renderNotesSection(notes, reload, uiState) {
  let query = uiState.query || '';
  let showAll = Boolean(uiState.showAll);
  const listHost = el('div', {});
  const addEd = inlineEditor('', async (body) => {
    const key = `user:${new Date().toISOString().slice(0, 16).replace(/[-:T]/g, '')}`;
    await post(`/api/butler/notes/${encodeURIComponent(key)}`, { body });
    toast('已记下');
    reload();
  }, '记下');

  const searchIn = el('input', {
    type: 'search',
    class: 'sp-set-input sp-set-search',
    placeholder: `搜索 ${notes.length} 条观察笔记…`,
    'aria-label': '搜索观察笔记',
    value: query,
    oninput: () => { query = searchIn.value.trim().toLowerCase(); uiState.query = query; paint(); },
  });

  const paint = () => {
    const matched = query
      ? notes.filter((n) => `${n.body || ''} ${n.key || ''}`.toLowerCase().includes(query))
      : notes;
    if (!matched.length) {
      listHost.replaceChildren(el('p', { class: 'hint' }, query ? '没有找到匹配的笔记。' : '还没有观察笔记。'));
      return;
    }
    const visible = (query || showAll) ? matched : matched.slice(0, NOTES_PREVIEW);
    const ul = el('ul', { class: 'sp-set-list' }, ...visible.map((x) => {
      const ed = inlineEditor(x.body, async (body) => {
        await post(`/api/butler/notes/${encodeURIComponent(x.key)}`, { body });
        toast('已更新，以你的为准');
        reload();
      });
      return el('li', { class: 'sp-set-item' },
        el('div', { class: 'sp-set-row' },
          el('div', { class: 'sp-set-row-copy' },
            el('span', { class: 'sp-set-row-title' }, x.body),
            el('span', { class: 'sp-set-row-sub num' },
              x.by_user ? el('span', { class: 'sp-set-tag is-ok' }, '你写的') : null,
              `${clock(x.updated_at)} · ${x.key}`)),
          el('div', { class: 'sp-set-row-acts' },
            el('button', { type: 'button', class: 'sp-set-pill-btn', onclick: ed.toggle }, '改'),
            el('button', {
              type: 'button', class: 'sp-set-pill-btn is-danger',
              onclick: async (e) => {
                const btn = e.currentTarget;
                if (!await confirmDialog('删除这条笔记？', { detail: '删除后后续对话不再携带。', confirm: '删除', destructive: true })) return;
                btn.disabled = true;
                try { await post(`/api/butler/notes/${encodeURIComponent(x.key)}/delete`); toast('已删除'); reload(); }
                catch (err) { btn.disabled = false; toast(err?.message || '删不掉', 'error'); }
              },
            }, '删'))),
        ed.box);
    }));
    const moreBtn = (!query && matched.length > NOTES_PREVIEW)
      ? el('div', { class: 'sp-set-more-bar' }, el('button', {
        type: 'button', class: 'sp-set-pill-btn',
        onclick: () => { showAll = !showAll; uiState.showAll = showAll; paint(); },
      }, showAll ? '收起笔记列表' : `展开其余 ${matched.length - NOTES_PREVIEW} 条笔记`))
      : null;
    listHost.replaceChildren(...[ul, moreBtn].filter(Boolean));
  };
  paint();

  return el('section', { class: 'sp-set-sec' },
    el('div', { class: 'sp-set-sec-head' },
      el('h2', {}, '观察笔记'),
      el('span', { class: 'sp-set-count num' }, `${notes.length} 条`),
      el('button', { type: 'button', class: 'sp-set-pill-btn sp-set-head-act', onclick: addEd.toggle }, '+ 补充一条')),
    addEd.box,
    notes.length > NOTES_PREVIEW ? searchIn : null,
    listHost);
}

function renderAttentionSection(data, reload) {
  const rules = (Array.isArray(data) ? data : (data.rules || [])).filter((r) => r && r.active !== false);
  const addBox = el('div', { class: 'sp-set-editor', hidden: true });
  const domain = el('input', { type: 'text', class: 'sp-set-input', placeholder: '发件域名或来源，如 github.com', autocomplete: 'off' });
  const keyword = el('input', { type: 'text', class: 'sp-set-input', placeholder: '关键词（可选）', autocomplete: 'off' });
  const kind = el('select', { class: 'sp-set-input' },
    el('option', { value: 'mute' }, '静音'),
    el('option', { value: 'allow' }, '放行'),
    el('option', { value: 'quiet' }, '安静归档'));
  const msg = el('span', { class: 'sp-set-msg' });
  addBox.append(el('form', {
    class: 'sp-set-form',
    onsubmit: async (e) => {
      e.preventDefault();
      const sender = domain.value.trim();
      if (!sender) { msg.textContent = '先填域名或来源'; domain.focus(); return; }
      msg.textContent = '添加中…';
      const body = { kind: kind.value, scope: 'all', note: '' };
      if (sender.includes('@')) body.sender_email = sender;
      else if (sender.includes('.')) body.sender_domain = sender;
      else body.source = sender;
      if (keyword.value.trim()) body.keyword = keyword.value.trim();
      try { await post('/api/attention/rules', body); toast('规则已添加'); reload(); }
      catch (err) { msg.textContent = err?.message || '添加失败'; }
    },
  },
    el('div', { class: 'sp-set-grid-3' }, domain, keyword, kind),
    el('div', { class: 'sp-set-actions' },
      el('button', { type: 'submit', class: 'btn' }, '添加规则'),
      el('button', { type: 'button', class: 'btn quiet', onclick: () => { addBox.hidden = true; } }, '取消'),
      msg)));

  const list = rules.length
    ? el('ul', { class: 'sp-set-list' }, ...rules.map((r) => {
      const [word, tone] = ATT_KIND[r.kind] || ['规则', ''];
      const where = [r.sender_domain || r.sender_email, r.keyword ? `关键词 ${r.keyword}` : '', r.source].filter(Boolean).join(' · ');
      return el('li', { class: 'sp-set-row' },
        el('div', { class: 'sp-set-row-copy' },
          el('span', { class: 'sp-set-row-title' },
            el('span', { class: `sp-set-tag ${tone}` }, `${word}${r.shadow ? '（观察中）' : ''}`),
            where || '全部来源'),
          r.note ? el('span', { class: 'sp-set-row-sub' }, r.note) : null),
        el('div', { class: 'sp-set-row-acts' },
          el('button', {
            type: 'button', class: 'sp-set-pill-btn is-danger',
            onclick: async (e) => {
              const btn = e.currentTarget;
              if (!await confirmDialog('删除这条过滤规则？', { detail: '删掉后这类通知会重新出现。', confirm: '删除', destructive: true })) return;
              btn.disabled = true;
              try { await api(`/api/attention/rules/${r.id}`, { method: 'DELETE' }); toast('已删除规则'); reload(); }
              catch (err) { btn.disabled = false; toast(err?.message || '删不掉', 'error'); }
            },
          }, '删除')));
    }))
    : el('p', { class: 'hint' }, '还没有静音或放行规则。');

  return el('section', { class: 'sp-set-sec' },
    el('div', { class: 'sp-set-sec-head' },
      el('h2', {}, '通知过滤规则'),
      el('span', { class: 'sp-set-count num' }, `${rules.length} 条`),
      el('button', { type: 'button', class: 'sp-set-pill-btn sp-set-head-act', onclick: () => { addBox.hidden = !addBox.hidden; if (!addBox.hidden) domain.focus(); } }, '+ 添加规则')),
    addBox,
    data.error ? el('p', { class: 'sp-set-err' }, data.error) : null,
    list);
}

function renderFeedbackFold(feedback) {
  const kinds = Object.entries(feedback || {}).filter(([, s]) => s.suggested || s.done).sort((a, b) => (b[1].suggested + b[1].done) - (a[1].suggested + a[1].done));
  if (!kinds.length) return null;
  return el('details', { class: 'sp-set-fold' },
    el('summary', {},
      el('span', {}, '建议采纳统计（近 90 天）'),
      el('span', { class: 'sp-set-fold-meta num' }, `${kinds.length} 类`)),
    el('div', { class: 'sp-set-fold-body' },
      el('ul', { class: 'sp-set-list' }, ...kinds.map(([k, s]) => el('li', { class: 'sp-set-row' },
        el('span', { class: 'sp-set-row-title' }, `${k}${KIND_HINT[k] && KIND_HINT[k] !== k ? `（${KIND_HINT[k]}）` : ''}`),
        el('span', { class: 'sp-set-row-sub num' }, [
          s.suggested ? `建议 ${s.suggested} · 采纳 ${s.accepted}${s.accept_rate != null ? `（${Math.round(s.accept_rate * 100)}%）` : ''}` : '',
          s.done ? `直接做 ${s.done}${s.undone ? `，撤销 ${s.undone}` : ''}` : '',
          s.low ? '已少提' : '',
        ].filter(Boolean).join(' · ')))))));
}

export function createUnderstandingPanel() {
  const host = el('div', { class: 'sp-set-stack' }, el('p', { class: 'sp-set-loading' }, '读取画像与规则…'));
  const notesUiState = { query: '', showAll: false };

  const load = async () => {
    const scroller = host.closest('.sp-set-body') || host.parentElement;
    const prevScroll = scroller ? scroller.scrollTop : 0;
    try {
      const [u, n, att] = await Promise.all([
        api('/api/understanding').catch((e) => ({ identity: [], identity_error: e?.message || '读取失败', feedback: {} })),
        api('/api/butler/notes').catch(() => ({ notes: [] })),
        api('/api/attention/rules').catch((e) => ({ rules: [], error: e?.message })),
      ]);
      host.replaceChildren(...[
        renderIdentitySection(u, load),
        renderNotesSection(n.notes || [], load, notesUiState),
        renderAttentionSection(att, load),
        renderFeedbackFold(u.feedback),
      ].filter(Boolean));
      if (scroller && prevScroll > 0) {
        requestAnimationFrame(() => { scroller.scrollTop = prevScroll; });
      }
    } catch (err) {
      host.replaceChildren(
        el('p', { class: 'sp-set-err' }, `读不到：${err?.message || '网络异常'}`),
        el('button', { type: 'button', class: 'btn quiet', onclick: load }, '重试'),
      );
    }
  };

  return { node: host, load };
}
