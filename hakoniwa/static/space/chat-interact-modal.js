// 气泡对话内居中光学弹窗（chat-interact-modal.js）：
// 与整页对话的 ask-interact.tsx 保持同一套交互语义与视觉精致度：
// 1. openSecretModal：双向零知识密码/密钥递交（默认仅本轮有效用完即焚，可选勾选存入保险箱，支持从保险箱一键递交）
// 2. openChoiceModal：多题问卷向导 / 多选 / 弹窗选择框
// 3. openApprovalModal：高风险操作就地拍板（直连 GET /api/butler/items/{id} + /decide + /reply）
import { el, api, post, toast } from '../lib.js';
import { ordinaryChoice, visibleMultiChoice, boundedChoiceDisplay, currentDecision, decisionLabel, decisionReceipt, decisionState, savedInquiryAnswer } from './converse-core.js';
import { spIcon } from './space-icons.js';
import { mountModalDialog } from './cellar-dialog.js';
import { isImeEvent as isImeEnter } from './space-back.js';

export function openSecretModal({ requestCard = null, onSubmit, onSkip = null } = {}) {
  const isPrompted = Boolean(requestCard);
  let tab = 'new';
  let reveal = false;
  let multiline = Boolean(requestCard?.multiline);
  let saveToVault = Boolean(requestCard?.default_save);
  let vaultItems = [];
  let vaultPicked = '';
  let vaultLoading = false;

  const body = el('div', { class: 'sp-cm-body' });
  const foot = el('div', { class: 'sp-cm-acts' });

  const title = isPrompted ? (requestCard.label || '需要安全填写密钥') : '安全递交密码 / 密钥';
  const modal = mountModalDialog({
    title,
    kicker: '明文绝不进聊天记录 · 默认本轮用完即焚',
    className: 'sp-chat-modal',
    keepSpeakBar: true,
    bodyNode: body,
    footerNode: foot,
  });

  const labelIn = el('input', {
    type: 'text', class: 'sp-cm-input', maxlength: '60',
    value: requestCard?.label || '', placeholder: '如：服务器密码、GitHub 令牌',
  });
  const nameIn = el('input', {
    type: 'text', class: 'sp-cm-input is-mono', maxlength: '60',
    value: requestCard?.name || '', placeholder: '如：GITHUB_TOKEN',
  });
  const secretIn = el('input', {
    type: 'password', class: 'sp-cm-input is-mono',
    autocomplete: 'new-password', spellcheck: false, 'data-1p-ignore': 'true', 'data-lpignore': 'true',
    placeholder: requestCard?.placeholder || '粘贴密码或密钥，提交后明文不进对话',
  });
  const secretArea = el('textarea', {
    rows: '4', class: 'sp-cm-textarea is-mono is-masked',
    autocomplete: 'off', spellcheck: false, 'data-1p-ignore': 'true', 'data-lpignore': 'true',
    placeholder: requestCard?.placeholder || '粘贴多行密钥、Cookie 或证书内容',
  });
  const noteIn = el('input', {
    type: 'text', class: 'sp-cm-input', maxlength: '300',
    placeholder: '例如：帮我把这项服务接通',
  });
  const saveCheck = el('input', { type: 'checkbox' });
  saveCheck.checked = saveToVault;

  const currentVal = () => (multiline ? secretArea.value : secretIn.value).trim();

  const submitNew = () => {
    const clean = currentVal();
    if (!clean) return;
    const out = {
      label: (labelIn.value || requestCard?.label || nameIn.value || '临时密钥').trim(),
      secretName: (nameIn.value || requestCard?.name || '').trim(),
      value: clean,
      saveToVault: Boolean(saveToVault && requestCard?.allow_save !== false),
      note: noteIn.value.trim(),
    };
    secretIn.value = '';
    secretArea.value = '';
    modal.close();
    onSubmit?.(out);
  };

  const submitVault = (pickedName, pickedLabel = '') => {
    if (!pickedName) return;
    modal.close();
    onSubmit?.({
      label: pickedLabel || requestCard?.label || pickedName,
      secretName: pickedName,
      useVault: true,
      note: noteIn.value.trim(),
    });
  };

  const submitBtn = el('button', { type: 'button', class: 'sp-cm-pill is-primary', onclick: () => {
    if (!isPrompted && tab === 'vault') {
      const hit = vaultItems.find((v) => v.name === vaultPicked);
      submitVault(vaultPicked, hit?.label || '');
    } else {
      submitNew();
    }
  } });

  const syncSubmitState = () => {
    if (!isPrompted && tab === 'vault') {
      submitBtn.textContent = '从保险箱递交';
      submitBtn.disabled = !vaultPicked;
    } else {
      submitBtn.textContent = saveToVault ? '递交并存保险箱' : '仅本轮安全递交';
      submitBtn.disabled = !currentVal();
    }
  };

  secretIn.addEventListener('input', syncSubmitState);
  secretArea.addEventListener('input', syncSubmitState);
  secretIn.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !isImeEnter(e) && currentVal()) { e.preventDefault(); submitNew(); }
  });
  saveCheck.addEventListener('change', () => {
    saveToVault = saveCheck.checked;
    render();
  });

  const renderFooter = () => {
    foot.replaceChildren(
      isPrompted && onSkip ? el('button', {
        type: 'button', class: 'sp-cm-pill is-ghost',
        onclick: () => { modal.close(); onSkip(); },
      }, '暂不填写') : '',
      el('span', { class: 'sp-cm-grow' }),
      el('button', { type: 'button', class: 'sp-cm-pill', onclick: () => modal.close() }, '取消'),
      submitBtn,
    );
    syncSubmitState();
  };

  const render = () => {
    const nodes = [];
    if (requestCard?.description) nodes.push(el('p', { class: 'sp-cm-desc' }, requestCard.description));
    if (requestCard?.url) {
      nodes.push(el('a', { class: 'sp-cm-ext', href: requestCard.url, target: '_blank', rel: 'noopener noreferrer' },
        spIcon('arrowUpRight', 'sp-cm-ico'), el('span', {}, '打开页面获取')));
    }
    if (isPrompted && requestCard.in_vault) {
      nodes.push(el('div', { class: 'sp-cm-vault-quick' },
        el('div', { class: 'sp-cm-vault-copy' },
          el('strong', {}, `保险箱里已有「${requestCard.name}」`),
          el('span', {}, '无需重输，直接以一次性临时文件递给本轮使用')),
        el('button', {
          type: 'button', class: 'sp-cm-pill is-primary',
          onclick: () => submitVault(requestCard.name, requestCard.label),
        }, '一键递交')));
    }
    if (!isPrompted) {
      nodes.push(el('div', { class: 'sp-cm-seg', role: 'tablist' },
        el('button', {
          type: 'button', role: 'tab', 'aria-selected': String(tab === 'new'),
          class: `sp-cm-seg-btn${tab === 'new' ? ' is-on' : ''}`,
          onclick: () => { tab = 'new'; render(); },
        }, '输入新内容'),
        el('button', {
          type: 'button', role: 'tab', 'aria-selected': String(tab === 'vault'),
          class: `sp-cm-seg-btn${tab === 'vault' ? ' is-on' : ''}`,
          onclick: () => { tab = 'vault'; render(); },
        }, `从保险箱挑选${vaultItems.length ? ` (${vaultItems.length})` : ''}`)));
    }

    if (!isPrompted && tab === 'vault') {
      if (vaultLoading) {
        nodes.push(el('p', { class: 'sp-cm-muted' }, '正在读取保险箱目录…'));
      } else if (!vaultItems.length) {
        nodes.push(el('p', { class: 'sp-cm-muted' }, '保险箱还是空的。切换到「输入新内容」并勾选存入保险箱即可保存。'));
      } else {
        nodes.push(el('div', { class: 'sp-cm-grid', role: 'radiogroup', 'aria-label': '选择已存密钥' },
          ...vaultItems.map((it) => {
            const on = vaultPicked === it.name;
            return el('button', {
              type: 'button', role: 'radio', 'aria-checked': String(on),
              class: `sp-cm-tile${on ? ' is-selected' : ''}`,
              onclick: () => { vaultPicked = it.name; render(); },
            },
              el('span', { class: 'sp-cm-ind', 'aria-hidden': 'true' }, on ? spIcon('check', 'sp-cm-ico') : null),
              el('span', { class: 'sp-cm-copy' },
                el('span', { class: 'sp-cm-lbl' }, it.label || it.name),
                el('span', { class: 'sp-cm-sub' }, it.name)));
          })));
      }
      nodes.push(el('label', { class: 'sp-cm-field' },
        el('span', { class: 'sp-cm-field-lbl' }, '给小夏附带一句话（可选，会进对话）'),
        noteIn));
    } else {
      if (!isPrompted) {
        const grid = el('div', { class: 'sp-cm-grid-2' },
          el('label', { class: 'sp-cm-field' }, el('span', { class: 'sp-cm-field-lbl' }, '名称（可选）'), labelIn),
          saveToVault ? el('label', { class: 'sp-cm-field' }, el('span', { class: 'sp-cm-field-lbl' }, '保险箱标识（可选）'), nameIn) : null);
        nodes.push(grid);
      }
      const modeToggle = el('button', {
        type: 'button', class: 'sp-cm-mini-btn',
        onclick: () => {
          if (multiline) secretIn.value = secretArea.value;
          else secretArea.value = secretIn.value;
          multiline = !multiline;
          render();
          (multiline ? secretArea : secretIn).focus();
        },
      }, multiline ? '切单行密码框' : '多行文本 / 证书');

      let inputWrap;
      if (multiline) {
        secretArea.classList.toggle('is-masked', !reveal);
        inputWrap = secretArea;
      } else {
        secretIn.type = reveal ? 'text' : 'password';
        const eyeBtn = el('button', {
          type: 'button', class: 'sp-cm-eye',
          'aria-label': reveal ? '隐藏内容' : '查看已输内容',
          title: reveal ? '隐藏' : '查看',
          onclick: () => { reveal = !reveal; render(); secretIn.focus(); },
        }, spIcon(reveal ? 'eyeOff' : 'eye', 'sp-cm-ico'));
        inputWrap = el('div', { class: 'sp-cm-secret-row' }, secretIn, eyeBtn);
      }

      nodes.push(el('div', { class: 'sp-cm-field' },
        el('div', { class: 'sp-cm-field-head' },
          el('span', { class: 'sp-cm-field-lbl' }, isPrompted ? `密钥内容（${requestCard.name}）` : '密码 / Token / 敏感文本'),
          modeToggle),
        inputWrap));

      nodes.push(el('label', { class: 'sp-cm-field' },
        el('span', { class: 'sp-cm-field-lbl' }, '附带说明（可选，会进对话）'),
        noteIn));

      if (requestCard?.allow_save !== false) {
        nodes.push(el('label', { class: 'sp-cm-check' },
          saveCheck,
          el('span', {},
            el('strong', {}, '顺便加密存入箱庭保险箱以便复用'),
            el('small', {}, '不勾选时仅本轮直传小夏使用，回合结束立即覆写销毁'))));
      }
    }
    body.replaceChildren(...nodes);
    renderFooter();
  };

  render();
  requestAnimationFrame(() => { (multiline ? secretArea : secretIn).focus(); });

  if (!isPrompted) {
    vaultLoading = true;
    api('/api/secrets/vault')
      .then((r) => {
        vaultItems = r?.items || [];
        if (vaultItems[0]) vaultPicked = vaultItems[0].name;
      })
      .catch(() => { vaultItems = []; })
      .finally(() => {
        vaultLoading = false;
        if (modal.dialog.open) render();
      });
  }
  return modal;
}

export function openChoiceModal({ card, onSubmit, onDismiss = null, dismissLabel = '略过' } = {}) {
  const mode = card.mode || (card.questions?.length ? 'form' : 'single');
  const questions = (mode === 'form' && card.questions?.length)
    ? card.questions
    : [{ id: 'q1', prompt: card.prompt, help_text: card.help_text, multi: mode === 'multi', allow_custom: card.allow_custom !== false, required: card.required, options: card.options || [] }];

  const picks = {};
  const customOn = {};
  const customVals = {};

  const body = el('div', { class: 'sp-cm-body' });
  const foot = el('div', { class: 'sp-cm-acts' });
  const modal = mountModalDialog({
    title: card.prompt || '请做选择',
    kicker: mode === 'form' ? `多题确认 · 共 ${questions.length} 题` : mode === 'multi' ? '可多选' : '选择一项',
    wide: mode === 'form',
    className: 'sp-chat-modal',
    keepSpeakBar: true,
    bodyNode: body,
    footerNode: foot,
  });

  const isQuestionAnswered = (q) => {
    const p = picks[q.id] || [];
    const c = customOn[q.id] ? (customVals[q.id] || '').trim() : '';
    return p.length > 0 || Boolean(c);
  };
  const answeredCount = () => questions.filter(isQuestionAnswered).length;
  const isFormReady = () => {
    const reqs = questions.filter((q) => q.required !== false);
    if (reqs.length === 0) return true;
    return reqs.every(isQuestionAnswered);
  };

  const confirm = () => {
    if (!isFormReady()) return;
    const ordinary = ordinaryChoice(card);
    if (mode === 'form') {
      const answers = {};
      const sums = [];
      for (const q of questions) {
        const chosen = [...(picks[q.id] || [])];
        const cust = customOn[q.id] ? (customVals[q.id] || '').trim() : '';
        if (q.multi) {
          if (cust && !chosen.includes(cust)) chosen.push(cust);
          if (!chosen.length && q.required === false) continue;
          answers[q.id] = chosen;
          sums.push(visibleMultiChoice(q.options, chosen, ordinary));
        } else {
          const v = cust || chosen[0] || '';
          if (!v && q.required === false) continue;
          answers[q.id] = v;
          sums.push(visibleMultiChoice(q.options, [v], ordinary));
        }
      }
      modal.close();
      const text = sums.join(' / ');
      const summary = ordinary ? boundedChoiceDisplay(text, 180, '多项选择，详见回答') : text;
      onSubmit?.({ answers, summary: summary || '选填留空' });
      return;
    }
    const q0 = questions[0];
    const chosen = [...(picks[q0.id] || [])];
    const cust = customOn[q0.id] ? (customVals[q0.id] || '').trim() : '';
    if (mode === 'multi') {
      if (cust && !chosen.includes(cust)) chosen.push(cust);
      const text = visibleMultiChoice(q0.options, chosen, ordinary);
      const summary = ordinary ? boundedChoiceDisplay(text, 160, `共 ${chosen.length} 项，详见回答`) : text;
      modal.close();
      onSubmit?.({ values: chosen, ...(cust ? { custom: cust } : {}), summary: summary || '选填留空' });
    } else {
      const v = cust || chosen[0] || '';
      const lbl = q0.options.find((o) => o.value === v)?.label || v;
      const summary = visibleMultiChoice(q0.options, [v], ordinary);
      modal.close();
      onSubmit?.({ value: v, ...(lbl ? { label: lbl } : {}), summary: summary || '选填留空' });
    }
  };

  const render = () => {
    const cnt = answeredCount();
    const ready = isFormReady();
    const nodes = [];
    if (card.help_text) nodes.push(el('p', { class: 'sp-cm-desc' }, card.help_text));
    const qWrap = el('div', { class: 'sp-cm-qs' });
    questions.forEach((q, qi) => {
      const picked = picks[q.id] || [];
      const isCust = Boolean(customOn[q.id]);
      const sec = el('section', { class: 'sp-cm-q' });
      if (questions.length > 1) {
        sec.append(el('div', { class: 'sp-cm-qhead' },
          el('span', { class: 'sp-cm-qnum' }, String(qi + 1)),
          el('h4', { class: 'sp-cm-qtitle' }, q.prompt || `问题 ${qi + 1}`),
          q.required === false ? el('span', { class: 'sp-cm-qtag' }, '选填') : null,
          q.multi ? el('span', { class: 'sp-cm-qtag' }, '可多选') : null));
        if (q.help_text) sec.append(el('p', { class: 'sp-cm-qhelp' }, q.help_text));
      }
      const grid = el('div', { class: 'sp-cm-grid', role: q.multi ? 'group' : 'radiogroup' });
      for (const opt of q.options || []) {
        const on = picked.includes(opt.value);
        grid.append(el('button', {
          type: 'button',
          role: q.multi ? 'checkbox' : 'radio',
          'aria-checked': String(on),
          class: `sp-cm-tile${on ? ' is-selected' : ''}${opt.style === 'danger' ? ' is-danger' : ''}`,
          onclick: () => {
            if (q.multi) {
              picks[q.id] = on ? picked.filter((x) => x !== opt.value) : [...picked, opt.value];
            } else {
              picks[q.id] = [opt.value];
              customOn[q.id] = false;
            }
            render();
          },
        },
          el('span', { class: `sp-cm-ind${q.multi ? ' is-box' : ''}`, 'aria-hidden': 'true' }, on ? spIcon('check', 'sp-cm-ico') : null),
          el('span', { class: 'sp-cm-copy' },
            el('span', { class: 'sp-cm-lbl' },
              opt.label || opt.value,
              (opt.recommended || opt.style === 'primary') ? el('span', { class: 'sp-cm-rec' }, '推荐') : null),
            opt.description ? el('span', { class: 'sp-cm-sub' }, opt.description) : null)));
      }
      if (q.allow_custom !== false) {
        grid.append(el('button', {
          type: 'button',
          class: `sp-cm-tile${isCust ? ' is-selected' : ''}`,
          'aria-pressed': String(isCust),
          onclick: () => {
            customOn[q.id] = !isCust;
            if (customOn[q.id] && !q.multi) picks[q.id] = [];
            render();
          },
        },
          el('span', { class: `sp-cm-ind${q.multi ? ' is-box' : ''}`, 'aria-hidden': 'true' }, isCust ? spIcon('check', 'sp-cm-ico') : null),
          el('span', { class: 'sp-cm-copy' }, el('span', { class: 'sp-cm-lbl' }, '自己写一句…'))));
      }
      sec.append(grid);
      if (isCust) {
        const cin = el('input', {
          type: 'text', class: 'sp-cm-input', maxlength: '240',
          value: customVals[q.id] || '', placeholder: '写下你的想法',
        });
        cin.addEventListener('input', () => {
          customVals[q.id] = cin.value;
          okBtn.disabled = !isFormReady();
          if (mode === 'form') okBtn.textContent = `确认提交（${answeredCount()}/${questions.length}）`;
        });
        cin.addEventListener('keydown', (e) => {
          if (e.key === 'Enter' && !isImeEnter(e) && isFormReady()) { e.preventDefault(); confirm(); }
        });
        sec.append(cin);
      }
      qWrap.append(sec);
    });
    nodes.push(qWrap);
    body.replaceChildren(...nodes);

    const okBtn = el('button', {
      type: 'button', class: 'sp-cm-pill is-primary', disabled: !ready,
      onclick: confirm,
    }, mode === 'form' ? `确认提交（${cnt}/${questions.length}）` : '确认提交');

    foot.replaceChildren(
      onDismiss ? el('button', {
        type: 'button', class: 'sp-cm-pill is-ghost',
        onclick: () => { modal.close(); onDismiss(); },
      }, dismissLabel || '略过') : '',
      el('span', { class: 'sp-cm-grow' }),
      el('button', { type: 'button', class: 'sp-cm-pill', onclick: () => modal.close() }, '暂不提交'),
      okBtn,
    );
  };

  render();
  return modal;
}

export function openApprovalModal({ itemId, preview = {}, onDecided = null } = {}) {
  let detail = null;
  let loading = true;
  let busy = false;
  let errText = '';
  let inviteCode = '';

  const body = el('div', { class: 'sp-cm-body' });
  const foot = el('div', { class: 'sp-cm-acts' });
  const modal = mountModalDialog({
    title: preview.title || '等你拍板',
    kicker: [preview.kind || '确认', preview.due ? `截止 ${preview.due}` : ''].filter(Boolean).join(' · '),
    className: 'sp-chat-modal',
    keepSpeakBar: true,
    bodyNode: body,
    footerNode: foot,
  });

  const runAction = async (opt) => {
    if (busy || loading || detail?.status !== 'open') return;
    busy = true;
    errText = '';
    render();
    try {
      const res = opt.does === 'answer'
        ? await post(`/api/butler/items/${itemId}/reply`, { answer: opt.label, ...(detail.revision ? { expected_revision: detail.revision } : {}) })
        : await post(`/api/butler/items/${itemId}/decide`, { decision: opt.does });
      const {state, result, text} = decisionReceipt(res, itemId, opt.label);
      if (res?.invite_code) {
        inviteCode = res.invite_code;
        toast('已生成邀请码');
        onDecided?.(result, state);
        busy = false;
        render();
        return;
      }
      toast(text, state === 'failed' ? 'error' : 'info');
      onDecided?.(result, state);
      modal.close();
    } catch (e) {
      errText = e?.message || '没办成，可以再试一次';
      busy = false;
      render();
    }
  };

  const render = () => {
    const titleEl = modal.dialog.querySelector('.sp-dialog-title');
    if (titleEl && detail?.title) titleEl.textContent = detail.title;
    const did = detail?.did || preview.did || '';
    const why = detail?.why || preview.why || '';
    const options = detail?.options || [];

    if (inviteCode) {
      body.replaceChildren(
        el('p', { class: 'sp-cm-desc' }, '邀请码只显示这一次，复制给新设备使用：'),
        el('div', { class: 'sp-cm-invite' },
          el('code', {}, inviteCode),
          el('button', {
            type: 'button', class: 'sp-cm-pill',
            onclick: () => { navigator.clipboard?.writeText(inviteCode); toast('已复制邀请码'); },
          }, '复制')));
      foot.replaceChildren(
        el('span', { class: 'sp-cm-grow' }),
        el('button', { type: 'button', class: 'sp-cm-pill is-primary', onclick: () => modal.close() }, '记好了，关闭'));
      return;
    }

    const nodes = [];
    if (loading || detail?.status !== 'open') {
      const status = loading ? '正在加载依据…' : detail ? decisionLabel(decisionState(detail)) + '：' + (savedInquiryAnswer(detail) || detail.title) : errText;
      body.replaceChildren(el('p', { role: 'status' }, status));
      foot.replaceChildren(el('button', { type: 'button', class: 'sp-cm-pill', onclick: () => modal.close() }, '关闭'));
      return;
    }
    if (did) nodes.push(el('div', { class: 'sp-cm-block' }, el('span', { class: 'sp-cm-k' }, '她已经核对过'), el('p', {}, did)));
    if (why) nodes.push(el('div', { class: 'sp-cm-block' }, el('span', { class: 'sp-cm-k' }, '为什么问你'), el('p', {}, why)));
    if (Array.isArray(detail?.evidence) && detail.evidence.length) {
      nodes.push(el('details', { class: 'sp-cm-ev' },
        el('summary', {}, `查看依据（${detail.evidence.length} 条）`),
        el('ul', {}, ...detail.evidence.map((ev) => el('li', {}, el('strong', {}, ev.label || ''), el('span', {}, ev.text || ''))))));
    }
    if (detail?.action?.type === 'inquire') {
      const replyIn = el('input', { type: 'text', class: 'sp-cm-input', placeholder: '或者直接写一句你的决定…' });
      const sendReply = async () => {
        const txt = replyIn.value.trim();
        if (!txt || busy) return;
        await runAction({ label: txt, does: 'answer' });
      };
      replyIn.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !isImeEnter(e)) { e.preventDefault(); void sendReply(); } });
      nodes.push(el('div', { class: 'sp-cm-reply-row' },
        replyIn,
        el('button', { type: 'button', class: 'sp-cm-pill is-primary', disabled: busy, onclick: () => { void sendReply(); } }, '回复')));
    }
    if (errText) nodes.push(el('p', { class: 'sp-cm-err', role: 'alert' }, errText));
    body.replaceChildren(...nodes);

    foot.replaceChildren(
      el('button', { type: 'button', class: 'sp-cm-pill is-ghost', disabled: busy, onclick: () => { void runAction({ label: '以后再说', does: 'later' }); } }, '以后再说'),
      el('span', { class: 'sp-cm-grow' }),
      el('button', { type: 'button', class: 'sp-cm-pill', disabled: busy, onclick: () => modal.close() }, '先不定'),
      ...options.map((opt) => el('button', {
        type: 'button',
        disabled: busy,
        class: `sp-cm-pill${opt.recommended ? ' is-primary' : opt.does === 'reject' ? ' is-danger' : ''}`,
        onclick: () => { void runAction(opt); },
      }, opt.label)),
    );
  };

  render();
  api(`/api/butler/items/${itemId}`)
    .then((r) => {
      detail = currentDecision(r?.item, itemId);
      if (detail.status !== 'open' && modal.dialog.open) onDecided?.(savedInquiryAnswer(detail), decisionState(detail));
    })
    .catch((e) => { errText = e?.message || '详情没取到，请稍后重试'; })
    .finally(() => {
      loading = false;
      if (modal.dialog.open) render();
    });
  return modal;
}
