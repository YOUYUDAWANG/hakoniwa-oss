// 隐形底册原件抽屉与全局速查弹层（cellar-dialog.js）
// 严格遵循 modern-web-guidance:
// 1. light-dismiss-a-dialog: <dialog closedby="any"> + showModal() + Safari/旧浏览器坐标命中回退。
// 2. animate-to-from-top-layer: CSS @starting-style + transition-behavior: allow-discrete + closeTopLayer 优雅退场。

import { el, post, toast } from '../lib.js';
import { spIcon } from './space-icons.js';
import { matchJumpTargets } from './search-jump.js';
import {
  fetchCellarSheet,
  searchCellar,
  formatWhen,
  createFinanceRecord,
  updateFinanceRecord,
  deleteFinanceRecord,
} from './space-api.js';

const FINANCE_BOOKS = ['个人收支', '代购', '合伙卡牌', '自营生意'];
const FINANCE_BOOK_HINTS = {
  '个人收支': '计入个人生活账（吃饭、日用、娱乐、个人固定订阅等）',
  '代购': '代购专项账 · 不计入个人日常消费',
  '合伙卡牌': '公司账本 · 与合伙人做的游戏王/宝可梦等卡牌生意',
  '自营生意': '公司账本 · 自己进货销售的周边与杂货',
};
const FINANCE_CURRENCIES = ['JPY', 'CNY', 'USD', 'EUR', 'HKD', 'TRY', 'GBP', 'TWD', 'KRW', 'AUD', 'CAD', 'CHF', 'SGD'];
const SUB_CURRENCIES = FINANCE_CURRENCIES;
const TX_DIRECTIONS = ['支出', '收入', '转账'];
const TX_CATEGORIES = ['餐饮', '日用', '交通', '住房', '通讯订阅', '数码', '医疗', '学业科研', '娱乐', '人情', '公司经营', '收入', '转账', '其他'];
const BUDGET_CATEGORIES = ['餐饮', '日用', '交通', '住房', '通讯订阅', '数码', '医疗', '学业科研', '娱乐', '人情', '公司经营', '其他'];
const SUB_PERIODS = [
  ['month', '每月'],
  ['week', '每周'],
  ['quarter', '每季'],
  ['year', '每年'],
];
const SHEET_MODES_ADD_LABEL = {
  tx_list: '+ 记一笔',
  subscriptions: '+ 新增订阅',
  budgets: '+ 设定预算',
};

function tokyoTodayISO() {
  try {
    return new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Tokyo' }).format(new Date());
  } catch {
    return new Date().toISOString().slice(0, 10);
  }
}

function buildSelect(options, current, attrs = {}) {
  const select = el('select', { class: 'sp-edit-input', ...attrs });
  const normalized = options.map((opt) => (Array.isArray(opt) ? opt : [opt, opt]));
  const hasCurrent = normalized.some(([val]) => val === current);
  if (current && !hasCurrent) {
    normalized.unshift([current, current]);
  }
  for (const [val, label] of normalized) {
    const o = el('option', { value: val }, label);
    if (val === current) o.selected = true;
    select.append(o);
  }
  return select;
}

function buildFinanceEditor({ record, isNew = false, onCancel = null, onSaved, onDeleted = null }) {
  const collection = record?.collection || 'transactions';
  const errBox = el('p', { class: 'sp-edit-error', hidden: true });
  const form = el('form', { class: 'sp-edit-form' });
  let busy = false;
  let armedDelete = false;
  let disarmTimer = null;

  const showError = (msg) => {
    errBox.textContent = msg || '保存失败，请检查输入后再试。';
    errBox.hidden = false;
  };
  const clearError = () => {
    errBox.textContent = '';
    errBox.hidden = true;
  };

  let readPayload;
  if (collection === 'transactions') {
    let book = FINANCE_BOOKS.includes(record?.book) ? record.book : '个人收支';
    const merchantInput = el('input', {
      type: 'text',
      class: 'sp-edit-input',
      value: record?.merchant || '',
      placeholder: '比如：Yahoo!拍卖、セブンイレブン、Anthropic',
    });
    const amountInput = el('input', {
      type: 'number',
      step: 'any',
      min: '0',
      inputmode: 'decimal',
      class: 'sp-edit-input num',
      value: record?.amount != null && record?.amount !== '' ? String(record.amount) : '',
      placeholder: '0',
      required: true,
    });
    const currencySelect = buildSelect(FINANCE_CURRENCIES, record?.currency || 'JPY');
    const dirSelect = buildSelect(TX_DIRECTIONS, record?.direction || '支出');
    const catSelect = buildSelect(TX_CATEGORIES, record?.category || (book === '合伙卡牌' || book === '自营生意' ? '公司经营' : '其他'));
    const dateInput = el('input', {
      type: 'date',
      class: 'sp-edit-input num',
      value: record?.on_date || tokyoTodayISO(),
    });
    const noteInput = el('textarea', {
      rows: '2',
      class: 'sp-edit-input',
      placeholder: '明细或补充备注（封存加密保存）',
    });
    noteInput.value = record?.note || '';

    const isVoidInit = Boolean(record?.void_reason);
    const voidCheck = el('input', { type: 'checkbox', role: 'switch', class: 'ui-switch' });
    voidCheck.checked = isVoidInit;
    const voidReasonInput = el('input', {
      type: 'text',
      class: 'sp-edit-input',
      value: record?.void_reason || '',
      placeholder: '不计入原因，例如：退货已退款',
      hidden: !isVoidInit,
    });
    voidCheck.addEventListener('change', () => {
      voidReasonInput.hidden = !voidCheck.checked;
      if (voidCheck.checked && !voidReasonInput.value.trim()) {
        voidReasonInput.value = '退货/取消不计入';
      }
    });

    const notDupCheck = el('input', { type: 'checkbox' });
    const dupRow = record?.dup_of
      ? el('label', { class: 'sp-edit-check' },
          notDupCheck,
          el('span', {}, `当前标为 #${record.dup_of} 疑似重复（勾选则确认为独立流水）`),
        )
      : null;

    const bookHint = el('p', { class: 'sp-edit-hint' }, FINANCE_BOOK_HINTS[book] || '');
    const bookBtns = FINANCE_BOOKS.map((bk) => {
      const btn = el('button', {
        type: 'button',
        class: `sp-filter-pill${bk === book ? ' is-active' : ''}`,
        onclick: () => {
          const prevBiz = book === '合伙卡牌' || book === '自营生意';
          const nextBiz = bk === '合伙卡牌' || bk === '自营生意';
          book = bk;
          bookHint.textContent = FINANCE_BOOK_HINTS[bk] || '';
          bookBtns.forEach((b, idx) => b.classList.toggle('is-active', FINANCE_BOOKS[idx] === bk));
          if (!prevBiz && nextBiz && (catSelect.value === '其他' || catSelect.value === '娱乐' || catSelect.value === '数码')) {
            catSelect.value = '公司经营';
          }
        },
      }, bk);
      return btn;
    });

    form.append(
      el('div', { class: 'sp-edit-field' },
        el('span', { class: 'sp-edit-label' }, '所属账本（点按直接改轨）'),
        el('div', { class: 'sp-edit-book-pills' }, ...bookBtns),
        bookHint,
      ),
      el('div', { class: 'sp-edit-field' },
        el('label', { class: 'sp-edit-label' }, '商家 / 对方 / 摘要'),
        merchantInput,
      ),
      el('div', { class: 'sp-edit-grid-3' },
        el('label', { class: 'sp-edit-field' },
          el('span', { class: 'sp-edit-label' }, '金额'),
          amountInput,
        ),
        el('label', { class: 'sp-edit-field' },
          el('span', { class: 'sp-edit-label' }, '币种'),
          currencySelect,
        ),
        el('label', { class: 'sp-edit-field' },
          el('span', { class: 'sp-edit-label' }, '方向'),
          dirSelect,
        ),
      ),
      el('div', { class: 'sp-edit-grid-2' },
        el('label', { class: 'sp-edit-field' },
          el('span', { class: 'sp-edit-label' }, '分类'),
          catSelect,
        ),
        el('label', { class: 'sp-edit-field' },
          el('span', { class: 'sp-edit-label' }, '发生日期'),
          dateInput,
        ),
      ),
      el('label', { class: 'sp-edit-field' },
        el('span', { class: 'sp-edit-label' }, '明细备注'),
        noteInput,
      ),
      el('div', { class: 'sp-edit-field' },
        el('label', { class: 'sp-edit-check' },
          voidCheck,
          el('span', {}, '退货 / 取消（不计入收支汇总与预算）'),
        ),
        voidReasonInput,
      ),
      dupRow || '',   // 原生 append 会把 null 当成字「null」显示出来
    );

    readPayload = () => {
      const amt = Number(amountInput.value);
      if (!Number.isFinite(amt) || amt <= 0) {
        throw new Error('请填写大于 0 的金额');
      }
      const payload = {
        book,
        merchant: merchantInput.value.trim(),
        amount: amt,
        currency: currencySelect.value,
        direction: dirSelect.value,
        category: catSelect.value,
        on_date: dateInput.value || tokyoTodayISO(),
        void_reason: voidCheck.checked ? (voidReasonInput.value.trim() || '不计入') : '',
        note: noteInput.value,
      };
      if (dupRow && notDupCheck.checked) {
        payload.not_dup = true;
      }
      if (!isNew && record?.updated_at) {
        payload._if_updated_at = record.updated_at;
      }
      return payload;
    };
  } else if (collection === 'manual_subscriptions') {
    const serviceInput = el('input', { type: 'text', class: 'sp-edit-input', value: record?.service || '', placeholder: '例如：Google One、ChatGPT Team', required: true });
    const planInput = el('input', { type: 'text', class: 'sp-edit-input', value: record?.plan || '', placeholder: '可选，如 2TB 月付' });
    const amountInput = el('input', { type: 'number', step: 'any', min: '0', inputmode: 'decimal', class: 'sp-edit-input num', value: record?.amount != null ? String(record.amount) : '', required: true });
    const currencySelect = buildSelect(SUB_CURRENCIES, record?.currency || 'JPY');
    const periodSelect = buildSelect(SUB_PERIODS, record?.period || 'month');
    const renewalInput = el('input', { type: 'date', class: 'sp-edit-input num', value: record?.next_renewal || '' });
    const ownerSelect = buildSelect(['个人', '公司'], record?.owner || '个人');
    const noteInput = el('input', { type: 'text', class: 'sp-edit-input', value: record?.note || '', placeholder: '可选备注' });
    const activeCheck = el('input', { type: 'checkbox' });
    activeCheck.checked = record?.active !== false;

    if (isNew && record?.replaces_key) {
      form.append(el('div', { class: 'sp-sheet-callout' }, '保存后将以这条手记替代邮箱自动识别记录，不再重复计入；可直接修改归属、续费日、金额或周期。'));
    }
    form.append(
      el('div', { class: 'sp-edit-grid-2' },
        el('label', { class: 'sp-edit-field' }, el('span', { class: 'sp-edit-label' }, '订阅服务'), serviceInput),
        el('label', { class: 'sp-edit-field' }, el('span', { class: 'sp-edit-label' }, '方案/规格'), planInput),
      ),
      el('div', { class: 'sp-edit-grid-3' },
        el('label', { class: 'sp-edit-field' }, el('span', { class: 'sp-edit-label' }, '每期金额'), amountInput),
        el('label', { class: 'sp-edit-field' }, el('span', { class: 'sp-edit-label' }, '币种'), currencySelect),
        el('label', { class: 'sp-edit-field' }, el('span', { class: 'sp-edit-label' }, '计费周期'), periodSelect),
      ),
      el('div', { class: 'sp-edit-grid-2' },
        el('label', { class: 'sp-edit-field' }, el('span', { class: 'sp-edit-label' }, '下次扣费日'), renewalInput),
        el('label', { class: 'sp-edit-field' }, el('span', { class: 'sp-edit-label' }, '归属'), ownerSelect),
      ),
      el('label', { class: 'sp-edit-field' }, el('span', { class: 'sp-edit-label' }, '备注'), noteInput),
      el('label', { class: 'sp-edit-check' }, activeCheck, el('span', {}, '仍在订阅中（取消勾选则标记为已停订）')),
    );

    readPayload = () => {
      const svc = serviceInput.value.trim();
      if (!svc) throw new Error('请填写订阅服务名');
      const amt = Number(amountInput.value);
      if (!Number.isFinite(amt) || amt <= 0) throw new Error('请填写大于 0 的每期金额');
      const payload = {
        service: svc,
        plan: planInput.value.trim(),
        amount: amt,
        currency: currencySelect.value,
        period: periodSelect.value,
        owner: ownerSelect.value,
        note: noteInput.value.trim(),
        active: activeCheck.checked,
      };
      if (renewalInput.value) payload.next_renewal = renewalInput.value;
      else if (!isNew) payload.next_renewal = null;
      if (record?.replaces_key) payload.replaces_key = record.replaces_key;
      if (!isNew && record?.updated_at) payload._if_updated_at = record.updated_at;
      return payload;
    };
  } else {
    // budgets
    const catSelect = buildSelect(BUDGET_CATEGORIES, record?.category || '餐饮');
    const limitInput = el('input', { type: 'number', step: 'any', min: '0', inputmode: 'decimal', class: 'sp-edit-input num', value: record?.monthly_limit != null ? String(record.monthly_limit) : '', required: true });
    const currencySelect = buildSelect(FINANCE_CURRENCIES, record?.currency || 'JPY');
    const ownerSelect = buildSelect(['个人', '公司'], record?.owner || '个人');
    const noteInput = el('input', { type: 'text', class: 'sp-edit-input', value: record?.note || '', placeholder: '可选备注' });

    form.append(
      el('div', { class: 'sp-edit-grid-2' },
        el('label', { class: 'sp-edit-field' }, el('span', { class: 'sp-edit-label' }, '预算分类'), catSelect),
        el('label', { class: 'sp-edit-field' }, el('span', { class: 'sp-edit-label' }, '归属'), ownerSelect),
      ),
      el('div', { class: 'sp-edit-grid-2' },
        el('label', { class: 'sp-edit-field' }, el('span', { class: 'sp-edit-label' }, '月度上限'), limitInput),
        el('label', { class: 'sp-edit-field' }, el('span', { class: 'sp-edit-label' }, '币种'), currencySelect),
      ),
      el('label', { class: 'sp-edit-field' }, el('span', { class: 'sp-edit-label' }, '备注'), noteInput),
    );

    readPayload = () => {
      const lim = Number(limitInput.value);
      if (!Number.isFinite(lim) || lim <= 0) throw new Error('请填写大于 0 的月度上限');
      const payload = {
        category: catSelect.value,
        owner: ownerSelect.value,
        currency: currencySelect.value,
        monthly_limit: lim,
        note: noteInput.value,
      };
      if (!isNew && record?.updated_at) payload._if_updated_at = record.updated_at;
      return payload;
    };
  }

  const saveLabel = isNew ? (record?.replaces_key ? '保存并覆盖识别项' : '确认记入') : '保存修改';
  const saveBtn = el('button', { type: 'submit', class: 'sp-btn sp-btn-primary' }, saveLabel);
  const cancelBtn = onCancel
    ? el('button', { type: 'button', class: 'sp-btn sp-btn-secondary', onclick: () => onCancel() }, '取消')
    : null;
  const delBtn = (!isNew && record?.id != null && onDeleted)
    ? el('button', {
        type: 'button',
        class: 'sp-btn sp-btn-danger',
        onclick: async () => {
          if (busy) return;
          if (!armedDelete) {
            armedDelete = true;
            delBtn.textContent = '再点确认删除';
            delBtn.classList.add('is-armed');
            clearTimeout(disarmTimer);
            disarmTimer = setTimeout(() => {
              armedDelete = false;
              delBtn.textContent = '删除';
              delBtn.classList.remove('is-armed');
            }, 4000);
            return;
          }
          clearTimeout(disarmTimer);
          busy = true;
          delBtn.disabled = true;
          saveBtn.disabled = true;
          clearError();
          try {
            await deleteFinanceRecord(collection, record.id);
            toast('已删除记录');
            await onDeleted(record);
          } catch (err) {
            showError(err?.detail || err?.message || '删除失败');
            busy = false;
            delBtn.disabled = false;
            saveBtn.disabled = false;
            armedDelete = false;
            delBtn.textContent = '删除';
            delBtn.classList.remove('is-armed');
          }
        },
      }, '删除')
    : null;

  form.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    if (busy) return;
    clearError();
    let payload;
    try {
      payload = readPayload();
    } catch (err) {
      showError(err.message);
      return;
    }
    busy = true;
    saveBtn.disabled = true;
    saveBtn.textContent = '保存中…';
    if (delBtn) delBtn.disabled = true;
    try {
      const saved = isNew
        ? await createFinanceRecord(collection, payload)
        : await updateFinanceRecord(collection, record.id, payload);
      toast(isNew ? '已记入账本' : '已保存修改');
      await onSaved(saved, payload);
    } catch (err) {
      showError(err?.detail || err?.message || '保存失败');
      busy = false;
      saveBtn.disabled = false;
      saveBtn.textContent = saveLabel;
      if (delBtn) delBtn.disabled = false;
    }
  });

  form.append(
    errBox,
    el('div', { class: 'sp-edit-actions' },
      el('div', { class: 'sp-edit-actions-left' }, delBtn),
      el('div', { class: 'sp-edit-actions-right' }, cancelBtn, saveBtn),
    ),
  );
  return form;
}

let supportsDisplayTransition;
function canTransitionDisplay() {
  if (supportsDisplayTransition !== undefined) return supportsDisplayTransition;
  if (!window.CSS?.supports?.('transition-behavior', 'allow-discrete') || !document.body) {
    return false;
  }
  const probe = document.createElement('div');
  probe.style.cssText = 'transition: display 1s allow-discrete !important; display: block;';
  document.body.appendChild(probe);
  getComputedStyle(probe).display;
  probe.style.display = 'none';
  supportsDisplayTransition = getComputedStyle(probe).display === 'block';
  probe.remove();
  return supportsDisplayTransition;
}

function supportsTopLayerExit() {
  return Boolean(window.CSS?.supports?.('overlay', 'auto') && canTransitionDisplay());
}

export async function closeTopLayerDialog(dlg) {
  if (!dlg || !dlg.open) return;
  if (!supportsTopLayerExit()) {
    dlg.setAttribute('data-closing', '');
    const animations = dlg.getAnimations({ subtree: true });
    if (animations.length > 0) {
      await Promise.race([
        Promise.allSettled(animations.map((a) => a.finished)),
        new Promise((r) => setTimeout(r, 320)),
      ]);
    }
    if (!dlg.hasAttribute('data-closing')) return;
    dlg.removeAttribute('data-closing');
  }
  dlg.close();
}

export function mountModalDialog({ title, kicker = '', wide = false, className = '', bodyNode, footerNode = null, onClose = null, keepSpeakBar = false }) {
  // 空间里任何弹层起来：先请壳收起说话栏，别叠两层（日历/底册/设置/工房/作品…）（）；由气泡自身触发的对话交互弹窗保留说话栏
  if (!keepSpeakBar) {
    try { window.dispatchEvent(new CustomEvent('hakoniwa:dismiss-speak-bar')); } catch { /* ignore */ }
  }
  document.querySelectorAll('dialog.sp-dialog[open]').forEach((d) => d.close());
  const titleId = `sp-dlg-title-${Date.now()}`;
  const closeBtn = el('button', {
    type: 'button',
    class: 'sp-icon-btn',
    'aria-label': '关闭弹层',
    onclick: () => closeTopLayerDialog(dlg),
  }, spIcon('close'));

  const head = el('header', { class: 'sp-dialog-head' },
    el('div', { class: 'sp-dialog-titles' },
      kicker ? el('span', { class: 'sp-pill-tag' }, kicker) : null,
      el('h2', { id: titleId, class: 'sp-dialog-title' }, title),
    ),
    closeBtn,
  );

  const content = el('div', { class: 'sp-dialog-body' }, bodyNode);
  const dlg = el('dialog', {
    class: `sp-dialog${wide ? ' is-wide' : ''}${className ? ` ${className}` : ''}`,
    closedby: 'any',
    'aria-labelledby': titleId,
  }, head, content, footerNode ? el('footer', { class: 'sp-dialog-foot' }, footerNode) : null);

  // Fallback for browsers without <dialog closedby="any"> support (e.g. Safari)
  if (typeof HTMLDialogElement !== 'undefined' && !('closedBy' in HTMLDialogElement.prototype)) {
    dlg.addEventListener('click', (event) => {
      if (event.target !== dlg) return;
      const rect = dlg.getBoundingClientRect();
      const inside = (
        rect.top <= event.clientY &&
        event.clientY <= rect.top + rect.height &&
        rect.left <= event.clientX &&
        event.clientX <= rect.left + rect.width
      );
      if (!inside) closeTopLayerDialog(dlg);
    });
  }

  dlg.addEventListener('cancel', (event) => {
    event.preventDefault();
    closeTopLayerDialog(dlg);
  });

  dlg.addEventListener('close', () => {
    dlg.remove();
    if (onClose) onClose();
  });

  const hostRoot = document.querySelector('.hk-space-root') || document.body;
  hostRoot.append(dlg);
  dlg.showModal();
  return { dialog: dlg, content, close: () => closeTopLayerDialog(dlg) };
}

// onDismiss：看完没做什么就关（Esc、×、核对完毕、取消）时调；从搜索点进来的，靠它回到刚才的搜索结果，而不是全关。
export async function openCellarSheet({ kind, id, label = '', onAskNijika = null, onDismiss = null, onChanged = null }) {
  let acted = false;   // 拿去问助手、改了存了、删了、点进一份改动：做了事再关，不算「回到上一层」
  const loadingNode = el('p', { class: 'sp-muted-note' }, '正在从封存底册调取原件…');
  const askBtn = el('button', {
    type: 'button',
    class: 'sp-btn sp-btn-primary',
    onclick: () => {
      acted = true;
      modal.close();
      if (onAskNijika) {
        onAskNijika({
          area: '底册原件',
          title: currentTitle,
          prompt: `帮我再核对一下这份记录：「${currentTitle}」`,
        });
      }
    },
  }, spIcon('chat'), el('span', {}, '带去对话'));

  const doneBtn = el('button', {
    type: 'button',
    class: 'sp-btn sp-btn-secondary',
    onclick: () => modal.close(),
  }, '核对完毕');

  let currentTitle = label || '原件档案核对';
  const modal = mountModalDialog({
    title: currentTitle,
    kicker: '底册原件核对',
    bodyNode: loadingNode,
    footerNode: el('div', { class: 'sp-dialog-actions' }, doneBtn, askBtn),
    // 关它是因为要开别的浮层就不回去；放到下一拍，等那一层先开出来再看
    onClose: () => {
      if (!acted && onDismiss) {
        setTimeout(() => { if (!document.querySelector('dialog.sp-dialog[open], dialog.ui-alert[open]')) onDismiss(); }, 0);
      }
    },
  });

  let activeKind = kind;
  let activeId = id;
  let sheetData = null;
  let editingRecord = null;
  let isCreatingInSheet = false;

  const newDraftForSheet = () => {
    const mode = sheetData?.sheetMode;
    const owner = sheetData?.owner || (activeKind === 'company_finance' ? '公司' : '个人');
    if (mode === 'subscriptions') {
      return {
        collection: 'manual_subscriptions',
        service: '',
        plan: '',
        amount: '',
        currency: 'JPY',
        period: 'month',
        next_renewal: tokyoTodayISO(),
        owner,
        note: '',
        active: true,
      };
    }
    if (mode === 'budgets') {
      return {
        collection: 'budgets',
        category: owner === '公司' ? '公司经营' : '餐饮',
        monthly_limit: '',
        currency: 'JPY',
        owner,
        note: '',
      };
    }
    const book = sheetData?.defaultBook || (owner === '公司' ? '合伙卡牌' : '个人收支');
    return {
      collection: 'transactions',
      book,
      merchant: '',
      amount: '',
      currency: 'JPY',
      direction: '支出',
      category: book === '合伙卡牌' || book === '自营生意' ? '公司经营' : '其他',
      on_date: tokyoTodayISO(),
      void_reason: '',
      note: '',
    };
  };

  const renderSheetView = () => {
    if (!sheetData) return;
    currentTitle = sheetData.title || currentTitle;
    const titleNode = modal.dialog.querySelector('.sp-dialog-title');
    const tagNode = modal.dialog.querySelector('.sp-pill-tag');
    if (titleNode) titleNode.textContent = sheetData.title;
    if (tagNode && sheetData.kindLabel) tagNode.textContent = sheetData.kindLabel;

    const directEdit = Boolean(sheetData.record) && (sheetData.sheetMode === 'tx_edit' || sheetData.sheetMode === 'subscription_edit');
    const activeEdit = editingRecord || (directEdit ? sheetData.record : null);

    const parts = [];
    if (sheetData.unavailable) {
      // 原件读不到就写读不到，不摆一份看起来调取成功的空底册
      parts.push(el('p', { class: 'sp-muted-note', role: 'status' }, '这份原件读不到，稍后再试。'));
    }
    if (sheetData.subtitle) {
      parts.push(el('p', { class: 'sp-sheet-sub' }, sheetData.subtitle));
    }

    if (activeEdit && !directEdit) {
      parts.push(el('div', { class: 'sp-sheet-sub-bar' },
        el('button', {
          type: 'button',
          class: 'sp-btn sp-btn-ghost sp-btn-sm',
          onclick: () => {
            editingRecord = null;
            isCreatingInSheet = false;
            renderSheetView();
          },
        }, '← 返回明细列表'),
        el('span', { class: 'sp-muted-note' }, isCreatingInSheet ? (activeEdit.replaces_key ? '转为手记覆盖' : '新增记录') : `修改 #${activeEdit.id}`),
      ));
      parts.push(buildFinanceEditor({
        record: activeEdit,
        isNew: isCreatingInSheet,
        onCancel: () => {
          editingRecord = null;
          isCreatingInSheet = false;
          renderSheetView();
        },
        onSaved: async () => {
          editingRecord = null;
          isCreatingInSheet = false;
          onChanged?.();
          await reloadAndRender();
        },
        onDeleted: async () => {
          editingRecord = null;
          isCreatingInSheet = false;
          onChanged?.();
          await reloadAndRender();
        },
      }));
      modal.content.replaceChildren(...parts);
      return;
    }

    if (sheetData.summary) {
      parts.push(el('div', { class: 'sp-sheet-callout' }, sheetData.summary));
    }

    const addLabel = SHEET_MODES_ADD_LABEL[sheetData.sheetMode];
    if (addLabel && !activeEdit) {
      parts.push(el('div', { class: 'sp-sheet-toolbar' },
        el('button', {
          type: 'button',
          class: 'sp-btn sp-btn-secondary sp-btn-sm',
          onclick: () => {
            editingRecord = newDraftForSheet();
            isCreatingInSheet = true;
            renderSheetView();
          },
        }, addLabel),
      ));
    }

    if (activeEdit && directEdit) {
      parts.push(buildFinanceEditor({
        record: activeEdit,
        isNew: false,
        onCancel: () => modal.close(),
        onSaved: async () => {
          acted = true;
          onChanged?.();
          await modal.close();
        },
        onDeleted: async () => {
          acted = true;
          onChanged?.();
          await modal.close();
        },
      }));
      modal.content.replaceChildren(...parts);
      return;
    }

    if (sheetData.fields.length) {
      parts.push(el('dl', { class: 'sp-sheet-kv' },
        ...sheetData.fields.flatMap((f) => [
          el('dt', {}, f.label),
          el('dd', {}, f.value),
        ]),
      ));
    }
    if (sheetData.bodyText) {
      parts.push(el('pre', { class: 'sp-sheet-letter' }, sheetData.bodyText));
    }
    if (Array.isArray(sheetData.deliverables) && sheetData.deliverables.length) {
      parts.push(el('div', { class: 'sp-sheet-deliv-wrap' },
        el('h3', { class: 'sp-sheet-subhead' }, '近期工坊改动（点开看对比与实时预览）'),
        el('div', { class: 'sp-sheet-list' },
          ...sheetData.deliverables.map((d) => el('button', {
            type: 'button',
            class: `sp-sheet-row sp-sheet-deliv-btn${d.awaiting ? ' is-awaiting' : ''}`,
            onclick: async () => {
              acted = true;
              await modal.close();
              const { openWorkshopDrawer } = await import('./workshop-drawer.js');
              openWorkshopDrawer(d, { onAskNijika });
            },
          },
            el('div', { class: 'sp-sheet-row-main' },
              el('strong', {}, d.taskTitle || d.title),
              d.stateWords !== d.stateShort ? el('span', {}, d.stateWords) : null,
            ),
            el('div', { class: 'sp-sheet-row-meta num' },
              el('span', { class: `sp-pill-tag${d.awaiting ? ' is-accent' : ''}` }, d.stateShort),
            ),
          )),
        ),
      ));
    }
    if (sheetData.items.length) {
      parts.push(el('div', { class: 'sp-sheet-list' },
        ...sheetData.items.map((it) => {
          const isMailSub = it.source === 'mail' && it.overrideDraft;
          if (isMailSub) {
            let armedMute = false;
            let muteTimer = null;
            const fixBtn = el('button', {
              type: 'button',
              class: 'sp-btn sp-btn-ghost sp-btn-xs',
              onclick: () => {
                editingRecord = { ...it.overrideDraft };
                isCreatingInSheet = true;
                renderSheetView();
              },
            }, '转手记');
            const muteBtn = el('button', {
              type: 'button',
              class: 'sp-btn sp-btn-ghost sp-btn-xs is-danger',
              onclick: async () => {
                if (!armedMute) {
                  armedMute = true;
                  muteBtn.textContent = '确认静音';
                  muteBtn.classList.add('is-armed');
                  clearTimeout(muteTimer);
                  muteTimer = setTimeout(() => {
                    armedMute = false;
                    muteBtn.textContent = '静音';
                    muteBtn.classList.remove('is-armed');
                  }, 4000);
                  return;
                }
                clearTimeout(muteTimer);
                muteBtn.disabled = true;
                fixBtn.disabled = true;
                muteBtn.textContent = '静音中…';
                try {
                  await post('/api/subscriptions/mute', { sub_key: it.subKey, label: it.title });
                  acted = true;
                  toast('已静音，不再计入固定订阅');
                  window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed', { detail: { collection: 'manual_subscriptions' } }));
                  onChanged?.();
                  await reloadAndRender();
                } catch (err) {
                  toast(err?.detail || err?.message || '静音失败', 'error');
                  armedMute = false;
                  muteBtn.disabled = false;
                  fixBtn.disabled = false;
                  muteBtn.textContent = '静音';
                  muteBtn.classList.remove('is-armed');
                }
              },
            }, '静音');
            return el('div', { class: 'sp-sheet-row is-mail-sub', 'data-sub-source': 'mail' },
              el('div', { class: 'sp-sheet-row-main' },
                el('div', { class: 'sp-sheet-row-title' },
                  el('strong', {}, it.title),
                  el('span', { class: 'sp-sub-tag is-mail' }, it.sourceLabel || '邮箱识别'),
                ),
                it.subtitle ? el('span', {}, it.subtitle) : null,
              ),
              el('div', { class: 'sp-sheet-row-side' },
                el('div', { class: 'sp-sheet-row-meta num' },
                  it.amount ? el('strong', {}, it.amount) : null,
                  it.at ? el('small', {}, formatWhen(it.at)) : null,
                ),
                el('div', { class: 'sp-sheet-row-actions' }, fixBtn, muteBtn),
              ),
            );
          }

          const rowTag = it.record ? 'button' : 'div';
          const rowClass = `sp-sheet-row${it.record ? ' is-clickable' : ''}${it.active === false ? ' is-muted' : ''}`;
          const rowProps = it.record
            ? {
                type: 'button',
                class: rowClass,
                'data-sub-source': it.source || undefined,
                onclick: () => {
                  editingRecord = { ...it.record };
                  isCreatingInSheet = false;
                  renderSheetView();
                },
              }
            : { class: rowClass };
          const titleNode = it.sourceLabel
            ? el('div', { class: 'sp-sheet-row-title' },
                el('strong', {}, it.title),
                el('span', { class: `sp-sub-tag${it.active === false ? ' is-stopped' : ''}` }, it.active === false ? '手记 · 已停' : it.sourceLabel),
              )
            : el('strong', {}, it.title);
          return el(rowTag, rowProps,
            el('div', { class: 'sp-sheet-row-main' },
              titleNode,
              it.subtitle ? el('span', {}, it.subtitle) : null,
            ),
            el('div', { class: 'sp-sheet-row-meta num' },
              it.amount ? el('strong', { class: it.amount.startsWith('+') ? 'is-pos' : '' }, it.amount) : null,
              it.at ? el('small', {}, formatWhen(it.at)) : (it.record ? el('small', {}, '修改 ›') : null),
            ),
          );
        }),
      ));
    }
    if (!parts.length) {
      parts.push(el('p', { class: 'sp-muted-note' }, '没有更多附文明细。'));
    }
    modal.content.replaceChildren(...parts);
  };

  async function reloadAndRender() {
    sheetData = await fetchCellarSheet({ kind: activeKind, id: activeId, label });
    renderSheetView();
  }

  await reloadAndRender();
  return modal;
}

export function openFinanceCreateDialog({ book = '个人收支' } = {}) {
  const normalizedBook = FINANCE_BOOKS.includes(book) ? book : '个人收支';
  const bodyWrap = el('div');
  const modal = mountModalDialog({
    title: `记一笔 · ${normalizedBook}`,
    kicker: '账本记账',
    bodyNode: bodyWrap,
    footerNode: null,
  });
  bodyWrap.append(buildFinanceEditor({
    record: {
      collection: 'transactions',
      book: normalizedBook,
      merchant: '',
      amount: '',
      currency: 'JPY',
      direction: '支出',
      category: normalizedBook === '合伙卡牌' || normalizedBook === '自营生意' ? '公司经营' : '其他',
      on_date: tokyoTodayISO(),
      void_reason: '',
      note: '',
    },
    isNew: true,
    onCancel: () => modal.close(),
    onSaved: async () => {
      await modal.close();
    },
  }));
  return modal;
}

const SEARCH_FILTERS = [
  ['all', '全部'],
  ['chat', '对话'],
  ['calendar', '日程'],
  ['life', '日记与经历'],
  ['decision', '项目与决定'],
  ['mail', '来往信件'],
  ['personal_finance', '个人生活账'],
  ['mercari', '煤炉单据'],
  ['shield', '静音记录'],
];

export { matchJumpTargets };

// onOpenHit(item)：对话、日程这类不在原件弹层里看的，交给外壳去对应的页（返回 true 表示接了）
// todayItems()：什么都没输、分类在「全部」时先列出来的「今天的事」（台面上摆着的那几件），每条 { title, tag, onOpen }。
// 原来这时列的是最新几条底册，线上一打开是三封 Google 安全提醒（2026-11-22）。别的分类没输字时照旧列那一类最新的。
// quickActions：空态「全部」下的高频快捷胶囊；jumpTargets：「全部」下 0ms 本地直达页面与快捷动作。
export function openCellarSearch({
  initialQuery = '',
  initialKind = 'all',
  onAskNijika = null,
  onOpenHit = null,
  todayItems = null,
  quickActions = null,
  jumpTargets = null,
} = {}) {
  let activeKind = initialKind;
  let timer = null;

  const input = el('input', {
    type: 'search',
    class: 'sp-search-input',
    placeholder: '搜事、直达页面，或回车问她',
    value: initialQuery,
    'aria-label': '搜索底册档案',
  });

  const filterBar = el('div', { class: 'sp-filter-pills', role: 'tablist', 'aria-label': '底册分类筛选' });
  const localSection = el('div', { class: 'sp-search-section is-local', hidden: true });
  const remoteSection = el('div', { class: 'sp-search-section is-remote', hidden: true });
  const resultsBox = el('div', { class: 'sp-search-results' }, localSection, remoteSection);
  let activeIdx = -1;
  let localJumpCount = 0;

  const getHits = () => [...resultsBox.querySelectorAll('.sp-search-hit')];
  function setActiveHit(nextIdx) {
    const hits = getHits();
    if (!hits.length) {
      activeIdx = -1;
      return;
    }
    activeIdx = Math.max(-1, Math.min(hits.length - 1, nextIdx));
    hits.forEach((btn, i) => {
      const on = i === activeIdx;
      btn.classList.toggle('is-kb-active', on);
      if (on) btn.scrollIntoView({ block: 'nearest' });
    });
  }

  function readQuickActions() {
    try {
      const list = typeof quickActions === 'function' ? quickActions() : quickActions;
      return Array.isArray(list) ? list : [];
    } catch { return []; }
  }

  function readJumpTargets() {
    try {
      const list = typeof jumpTargets === 'function' ? jumpTargets() : jumpTargets;
      return Array.isArray(list) ? list : [];
    } catch { return []; }
  }

  function renderLocalSection(q) {
    if (activeKind !== 'all') {
      localJumpCount = 0;
      localSection.hidden = true;
      localSection.replaceChildren();
      return 0;
    }
    if (!q) {
      localJumpCount = 0;
      const actions = readQuickActions();
      if (!actions.length) {
        localSection.hidden = true;
        localSection.replaceChildren();
        return 0;
      }
      localSection.hidden = false;
      localSection.replaceChildren(
        el('div', { class: 'sp-search-quick-row', role: 'group', 'aria-label': '快捷动作' },
          ...actions.map((act) => el('button', {
            type: 'button',
            class: 'sp-search-quick-btn',
            'data-quick-action': act.id || '',
            onclick: () => {
              modal.close();
              act.onRun?.();
            },
          }, act.icon ? spIcon(act.icon) : null, el('span', {}, act.label))),
        ),
      );
      return 0;
    }
    const matched = matchJumpTargets(q, readJumpTargets());
    localJumpCount = matched.length;
    if (!matched.length) {
      localSection.hidden = true;
      localSection.replaceChildren();
      return 0;
    }
    localSection.hidden = false;
    localSection.replaceChildren(
      el('p', { class: 'sp-search-label' }, '直达'),
      ...matched.map((item) => el('button', {
        type: 'button',
        class: 'sp-search-hit is-jump',
        'data-jump-id': item.id || '',
        onclick: () => {
          modal.close();
          item.onRun?.();
        },
      },
        item.icon ? el('span', { class: 'sp-hit-ico', 'aria-hidden': 'true' }, spIcon(item.icon)) : null,
        el('div', { class: 'sp-hit-body' },
          el('strong', {}, item.label),
          item.hint ? el('span', {}, item.hint) : null,
        ),
        el('span', { class: 'sp-hit-kind' }, item.kindLabel || (item.group === 'action' ? '快捷动作' : '页面')),
      )),
    );
    return matched.length;
  }

  function renderEmptyAll() {
    activeIdx = -1;
    renderLocalSection('');
    let today = [];
    try { today = (todayItems ? todayItems() : []) || []; } catch { today = []; }
    if (today.length) {
      remoteSection.hidden = false;
      remoteSection.replaceChildren(
        el('p', { class: 'sp-search-label' }, '今天的事'),
        ...today.map((t) => el('button', {
          type: 'button',
          class: 'sp-search-hit is-today',
          onclick: () => { modal.close(); t.onOpen?.(); },
        },
          el('div', { class: 'sp-hit-body' }, el('strong', {}, t.title)),
          t.tag ? el('small', { class: 'sp-hit-time' }, t.tag) : null,
        )),
      );
    } else {
      remoteSection.hidden = true;
      remoteSection.replaceChildren();
    }
  }

  function stepFilter(delta, focusTab = false) {
    const cur = SEARCH_FILTERS.findIndex(([k]) => k === activeKind);
    const next = (cur + delta + SEARCH_FILTERS.length) % SEARCH_FILTERS.length;
    activeKind = SEARCH_FILTERS[next][0];
    renderFilters();
    if (focusTab) filterBar.querySelector('.sp-chip-btn.is-active')?.focus();
    runQuery();
  }

  function renderFilters() {
    filterBar.replaceChildren(...SEARCH_FILTERS.map(([k, label]) => el('button', {
      type: 'button',
      role: 'tab',
      class: `sp-chip-btn${activeKind === k ? ' is-active' : ''}`,
      'aria-selected': String(activeKind === k),
      tabindex: activeKind === k ? '0' : '-1',
      onclick: () => {
        activeKind = k;
        renderFilters();
        runQuery();
      },
      onkeydown: (e) => {
        if (e.key === 'ArrowRight') { e.preventDefault(); stepFilter(1, true); }
        else if (e.key === 'ArrowLeft') { e.preventDefault(); stepFilter(-1, true); }
        else if (e.key === 'ArrowDown') { e.preventDefault(); input.focus(); setActiveHit(0); }
      },
    }, label)));
  }

  let seq = 0;
  async function runRemoteQuery(q, mine) {
    const got = await searchCellar(q, activeKind);
    if (mine !== seq) return;   // 等结果的时候他又改了字或分类：这一份过时了
    // 读不到 ≠ 没找到：接口失败时照实说（backend-standard 规范 1）
    if (got?.unavailable) {
      remoteSection.hidden = false;
      remoteSection.replaceChildren(
        el('div', { class: 'sp-empty-inline', role: 'status' },
          el('p', {}, '底册暂时读不到，稍后再试。'),
          el('button', { type: 'button', class: 'sp-btn', onclick: () => runQuery() }, '再试一次'),
        ),
      );
      return;
    }
    const list = Array.isArray(got?.items) ? got.items : (Array.isArray(got) ? got : []);
    if (!list.length) {
      if (localJumpCount > 0) {
        remoteSection.hidden = true;
        remoteSection.replaceChildren();
        return;
      }
      remoteSection.hidden = false;
      remoteSection.replaceChildren(
        el('div', { class: 'sp-empty-inline' },
          el('p', {}, q ? `没找到「${q}」。` : '这一类还没有东西。'),
          q && onAskNijika ? el('button', {
            type: 'button',
            class: 'sp-btn sp-btn-primary',
            onclick: () => {
              modal.close();
              onAskNijika({ area: '底册查证', title: q, prompt: q, autoSend: true });
            },
          }, spIcon('chat'), el('span', {}, '问她')) : null,
        ),
      );
      return;
    }
    remoteSection.hidden = false;
    remoteSection.replaceChildren(
      ...(localJumpCount > 0 ? [el('p', { class: 'sp-search-label' }, '底册')] : []),
      ...list.map((it) => el('button', {
        type: 'button',
        class: 'sp-search-hit',
        onclick: () => {
          // 看完原件按 Esc 回到这一页结果（同一个词、同一个分类），不用再输一遍（docs/ux-ledger.md U40）
          if (onOpenHit && onOpenHit(it)) { modal.close(); return; }
          const back = { initialQuery: input.value, initialKind: activeKind, onAskNijika, onOpenHit, todayItems, quickActions, jumpTargets };
          openCellarSheet({ kind: it.kind, id: it.id, label: it.title, onAskNijika, onDismiss: () => openCellarSearch(back) });
        },
      },
        el('span', { class: 'sp-hit-kind' }, it.kindLabel || '档案'),
        el('div', { class: 'sp-hit-body' },
          el('strong', {}, it.title),
          it.subtitle ? el('span', {}, it.subtitle) : null,
        ),
        it.at ? el('small', { class: 'num sp-hit-time' }, formatWhen(it.at)) : null,
        spIcon('chevronRight', 'sp-hit-arrow'),
      )),
    );
    if (activeIdx >= getHits().length) setActiveHit(-1);
  }

  function runQuery() {
    clearTimeout(timer);
    const q = input.value.trim();
    const mine = ++seq;
    activeIdx = -1;
    if (!q && activeKind === 'all') {
      renderEmptyAll();
      return;
    }
    renderLocalSection(q);
    remoteSection.hidden = true;
    remoteSection.replaceChildren();
    void runRemoteQuery(q, mine);
  }

  input.addEventListener('input', () => {
    clearTimeout(timer);
    const q = input.value.trim();
    const mine = ++seq;
    activeIdx = -1;
    if (!q && activeKind === 'all') {
      renderEmptyAll();
      return;
    }
    // 0ms 本地即时渲染「直达」页面与快捷动作，底册接口 150ms 防抖后补到下方
    renderLocalSection(q);
    remoteSection.hidden = true;
    remoteSection.replaceChildren();
    timer = setTimeout(() => { void runRemoteQuery(q, mine); }, 150);
  });

  input.addEventListener('keydown', (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === 'ArrowDown') {
      const hits = getHits();
      if (!hits.length) return;
      e.preventDefault();
      setActiveHit(activeIdx < hits.length - 1 ? activeIdx + 1 : 0);
      return;
    }
    if (e.key === 'ArrowUp') {
      const hits = getHits();
      if (!hits.length) return;
      e.preventDefault();
      setActiveHit(activeIdx > 0 ? activeIdx - 1 : -1);
      return;
    }
    if (e.altKey && (e.key === 'ArrowRight' || e.key === 'ArrowLeft')) {
      e.preventDefault();
      stepFilter(e.key === 'ArrowRight' ? 1 : -1);
      return;
    }
    if (e.key === 'Enter') {
      const hits = getHits();
      if (activeIdx >= 0 && hits[activeIdx]) {
        e.preventDefault();
        hits[activeIdx].click();
        return;
      }
      if (input.value.trim() && onAskNijika) {
        e.preventDefault();
        const q = input.value.trim();
        modal.close();
        onAskNijika({ area: '底册查证', title: q, prompt: q, autoSend: true });
      }
    }
  });

  renderFilters();
  const modal = mountModalDialog({
    title: '搜索',   // 和顶栏右上的名字一样（docs/ux-ledger.md U16）
    wide: true,
    className: 'sp-search-dialog',
    bodyNode: el('div', { class: 'sp-search-wrap' }, input, filterBar, resultsBox),
  });

  setTimeout(() => input.focus(), 40);
  runQuery();
  return modal;
}
