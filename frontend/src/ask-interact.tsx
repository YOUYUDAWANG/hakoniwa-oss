// 箱庭 · 对话内互动卡片与居中光学弹层（2026-11-24）：
// 1. 选择框（单选 / 多选 / 多题问卷向导弹窗）
// 2. 双向零知识密码/密钥弹层（她主动索取 + 你主动点锁递交；默认仅本轮有效用完即焚，可选勾选存入保险箱，支持从保险箱一键递交）
// 3. 轻量备选答复（回复下方顺手点击直发或填入输入框微调）
// 4. 高风险操作就地拍板弹窗（直连 butler_items 依据与拍板接口，无需切走）
import { useEffect, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { chatApi } from './ask-api';
import type {
  ApprovalPart, ButlerItemDetail, OpItem, SecretRequestPart, SecretSentPart,
  SuggestionsPart, VaultEntry, WidgetPart, WidgetQuestion,
} from './ask-api';
import type { AskStore } from './ask-store';
import { Icon } from './ask-icons';

type Toast = (message: string, kind?: string) => void;
const isImeEnter = (e: React.KeyboardEvent) => e.nativeEvent.isComposing || (e as any).keyCode === 229;

function InteractDialog({
  open, onClose, title, kicker, icon, wide, children, footer,
}: {
  open: boolean;
  onClose: () => void;
  title: string;
  kicker?: string;
  icon?: 'lock' | 'sliders' | 'shield';
  wide?: boolean;
  children: ReactNode;
  footer?: ReactNode;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dlg = ref.current;
    if (!dlg) return;
    if (open && !dlg.open) dlg.showModal();
    else if (!open && dlg.open) dlg.close();
  }, [open]);
  return <dialog
    ref={ref}
    className={`ask-modal${wide ? ' is-wide' : ''}`}
    aria-label={title}
    onClose={onClose}
    onClick={e => { if (e.target === e.currentTarget) onClose(); }}
  >
    {open && <div className="ask-modal-panel" onClick={e => e.stopPropagation()}>
      <header className="ask-modal-head">
        <div className="ask-modal-head-main">
          {icon && <span className={`ask-modal-ic is-${icon}`}><Icon name={icon} /></span>}
          <div className="ask-modal-titles">
            {kicker && <span className="ask-modal-kicker">{kicker}</span>}
            <h3 className="ask-modal-title">{title}</h3>
          </div>
        </div>
        <button type="button" className="ask-modal-x" aria-label="关闭" onClick={onClose}><Icon name="close" /></button>
      </header>
      <div className="ask-modal-body">{children}</div>
      {footer && <footer className="ask-modal-foot">{footer}</footer>}
    </div>}
  </dialog>;
}

// ---------- 1. 选择框（单选 / 多选 / 多题向导弹窗） ----------

function ChoiceModal({
  open, onClose, card, disabled, onSubmit, onDismiss,
}: {
  open: boolean;
  onClose: () => void;
  card: WidgetPart;
  disabled: boolean;
  onSubmit: (submission: {value?: string; values?: string[]; answers?: Record<string, string | string[]>; custom?: string; label?: string; summary?: string}) => void;
  onDismiss: () => void;
}) {
  const mode = card.mode || (card.questions?.length ? 'form' : 'single');
  const questions: WidgetQuestion[] = mode === 'form' && card.questions?.length
    ? card.questions
    : [{id: 'q1', prompt: card.prompt, help_text: card.help_text, multi: mode === 'multi', allow_custom: card.allow_custom !== false, options: card.options}];

  const [picks, setPicks] = useState<Record<string, string[]>>({});
  const [customs, setCustoms] = useState<Record<string, string>>({});
  const [customOn, setCustomOn] = useState<Record<string, boolean>>({});

  useEffect(() => {
    if (!open) return;
    setPicks({});
    setCustoms({});
    setCustomOn({});
  }, [open, card.id]);

  const toggleOpt = (q: WidgetQuestion, val: string) => {
    setPicks(prev => {
      const cur = prev[q.id] || [];
      if (q.multi) {
        const next = cur.includes(val) ? cur.filter(x => x !== val) : [...cur, val];
        return {...prev, [q.id]: next};
      }
      setCustomOn(c => ({...c, [q.id]: false}));
      return {...prev, [q.id]: [val]};
    });
  };

  const answeredCount = questions.filter(q => {
    const p = picks[q.id] || [];
    const c = customOn[q.id] ? (customs[q.id] || '').trim() : '';
    return p.length > 0 || Boolean(c);
  }).length;
  const allReady = answeredCount === questions.length && !disabled;

  const handleConfirm = () => {
    if (!allReady) return;
    if (mode === 'form') {
      const answers: Record<string, string | string[]> = {};
      const summaries: string[] = [];
      for (const q of questions) {
        const chosen = [...(picks[q.id] || [])];
        const custom = customOn[q.id] ? (customs[q.id] || '').trim() : '';
        if (q.multi) {
          if (custom && !chosen.includes(custom)) chosen.push(custom);
          answers[q.id] = chosen;
          const lbls = chosen.map(v => q.options.find(o => o.value === v)?.label || v);
          summaries.push(lbls.join('、'));
        } else {
          const v = custom || chosen[0] || '';
          answers[q.id] = v;
          summaries.push(q.options.find(o => o.value === v)?.label || v);
        }
      }
      onSubmit({answers, summary: summaries.join(' / ')});
      onClose();
      return;
    }
    const q0 = questions[0];
    const chosen = [...(picks[q0.id] || [])];
    const custom = customOn[q0.id] ? (customs[q0.id] || '').trim() : '';
    if (mode === 'multi') {
      if (custom && !chosen.includes(custom)) chosen.push(custom);
      const lbls = chosen.map(v => q0.options.find(o => o.value === v)?.label || v);
      onSubmit({values: chosen, ...(custom ? {custom} : {}), summary: lbls.join('、')});
    } else {
      const v = custom || chosen[0] || '';
      const lbl = q0.options.find(o => o.value === v)?.label || v;
      onSubmit({value: v, label: lbl, summary: lbl});
    }
    onClose();
  };

  const kicker = mode === 'form'
    ? `多题确认 · 已选 ${answeredCount} / ${questions.length}`
    : mode === 'multi' ? '可多选' : '选择一项';

  return <InteractDialog
    open={open}
    onClose={onClose}
    title={card.prompt || '请做选择'}
    kicker={kicker}
    icon="sliders"
    wide={mode === 'form'}
    footer={<div className="ask-modal-acts">
      <button type="button" className="ask-pill is-ghost" onClick={() => { onClose(); onDismiss(); }}>略过</button>
      <span className="ask-grow" />
      <button type="button" className="ask-pill" onClick={onClose}>暂不提交</button>
      <button type="button" className="ask-pill is-primary" disabled={!allReady} onClick={handleConfirm}>
        {mode === 'form' ? `确认提交（${answeredCount}/${questions.length}）` : '确认提交'}
      </button>
    </div>}
  >
    {card.help_text && <p className="ask-modal-desc">{card.help_text}</p>}
    <div className="ask-choice-qs">
      {questions.map((q, qi) => {
        const picked = picks[q.id] || [];
        const isCust = Boolean(customOn[q.id]);
        return <section key={q.id} className="ask-choice-q">
          {questions.length > 1 && <div className="ask-choice-qhead">
            <span className="ask-choice-qnum">{qi + 1}</span>
            <h4 className="ask-choice-qtitle">{q.prompt}</h4>
            {q.multi && <span className="ask-choice-tag">可多选</span>}
          </div>}
          {q.help_text && questions.length > 1 && <p className="ask-choice-qhelp">{q.help_text}</p>}
          <div className="ask-choice-grid" role={q.multi ? 'group' : 'radiogroup'} aria-label={q.prompt}>
            {q.options.map((opt, oi) => {
              const active = picked.includes(opt.value);
              return <button
                key={`${opt.value}-${oi}`}
                type="button"
                role={q.multi ? 'checkbox' : 'radio'}
                aria-checked={active}
                className={`ask-choice-tile${active ? ' is-selected' : ''}${opt.style === 'danger' ? ' is-danger' : ''}`}
                onClick={() => toggleOpt(q, opt.value)}
              >
                <span className={`ask-choice-ind${q.multi ? ' is-box' : ''}`} aria-hidden="true">
                  {active && <Icon name="check" />}
                </span>
                <span className="ask-choice-copy">
                  <span className="ask-choice-lbl">
                    {opt.label}
                    {(opt.recommended || opt.style === 'primary') && <span className="ask-choice-rec">推荐</span>}
                  </span>
                  {opt.description && <span className="ask-choice-desc">{opt.description}</span>}
                </span>
              </button>;
            })}
            {q.allow_custom !== false && <button
              type="button"
              className={`ask-choice-tile is-custom${isCust ? ' is-selected' : ''}`}
              aria-pressed={isCust}
              onClick={() => {
                setCustomOn(prev => {
                  const next = !prev[q.id];
                  if (next && !q.multi) setPicks(p => ({...p, [q.id]: []}));
                  return {...prev, [q.id]: next};
                });
              }}
            >
              <span className={`ask-choice-ind${q.multi ? ' is-box' : ''}`} aria-hidden="true">
                {isCust && <Icon name="check" />}
              </span>
              <span className="ask-choice-copy"><span className="ask-choice-lbl">自己写一句…</span></span>
            </button>}
          </div>
          {isCust && <div className="ask-choice-custom-wrap">
            <input
              type="text"
              className="ask-modal-input"
              autoFocus
              maxLength={240}
              value={customs[q.id] || ''}
              placeholder="写下你的想法"
              onChange={e => setCustoms(c => ({...c, [q.id]: e.target.value}))}
              onKeyDown={e => { if (e.key === 'Enter' && !isImeEnter(e) && allReady) { e.preventDefault(); handleConfirm(); } }}
            />
          </div>}
        </section>;
      })}
    </div>
  </InteractDialog>;
}

export function WidgetCard({
  nodeKey, nodeId, streaming, card, store,
}: {
  nodeKey: string; nodeId: number | null; streaming: boolean; card: WidgetPart; store: AskStore;
}) {
  const [customOpen, setCustomOpen] = useState(false);
  const [customText, setCustomText] = useState('');
  const [multiPicked, setMultiPicked] = useState<string[]>([]);
  const [modalOpen, setModalOpen] = useState(false);
  const state = card.state || 'open';

  if (state === 'answered') {
    return <p className="ask-op ask-settled-chip" data-state="answered">
      <Icon name="check" />
      <span>已选：{card.chosen || '已回应'}</span>
      {card.prompt && <span className="ask-widget-origin">· {card.prompt}</span>}
    </p>;
  }
  if (state === 'dismissed') {
    return <p className="ask-op ask-widget-settled" data-state="dismissed">
      <span>已略过：{card.prompt}</span>
    </p>;
  }

  const disabled = streaming || nodeId == null || store.isBusy();
  const mode = card.mode || (card.questions?.length ? 'form' : 'single');
  const preferModal = mode === 'form' || card.presentation === 'modal';

  // 多题问卷或显式弹窗卡：内联保留干净触发条，点击以居中光学弹窗作答
  if (preferModal) {
    const qCount = card.questions?.length || 1;
    return <>
      <div className="ask-trigger-card" role="region" aria-label={card.prompt}>
        <div className="ask-trigger-ic is-sliders"><Icon name="sliders" /></div>
        <div className="ask-trigger-copy">
          <div className="ask-trigger-title">
            <span>{card.prompt}</span>
            {qCount > 1 && <span className="ask-trigger-badge">{qCount} 题</span>}
          </div>
          {card.help_text && <p className="ask-trigger-sub">{card.help_text}</p>}
        </div>
        <div className="ask-trigger-acts">
          <button type="button" className="ask-pill is-ghost" disabled={disabled}
            onClick={() => void store.dismissWidget(nodeKey, card.id)}>略过</button>
          <button type="button" className="ask-pill is-primary" disabled={disabled}
            onClick={() => setModalOpen(true)}>打开选择框</button>
        </div>
      </div>
      <ChoiceModal
        open={modalOpen}
        onClose={() => setModalOpen(false)}
        card={card}
        disabled={disabled}
        onSubmit={sub => store.submitWidget(nodeKey, card.id, sub)}
        onDismiss={() => void store.dismissWidget(nodeKey, card.id)}
      />
    </>;
  }

  // 多选内联模式
  if (mode === 'multi') {
    const toggle = (val: string) => setMultiPicked(cur => (cur.includes(val) ? cur.filter(x => x !== val) : [...cur, val]));
    const customClean = customOpen ? customText.trim() : '';
    const totalSel = multiPicked.length + (customClean ? 1 : 0);
    const minSel = Math.max(1, card.min_select || 1);
    const canSend = totalSel >= minSel && !disabled;
    const submitMulti = () => {
      if (!canSend) return;
      const vals = customClean && !multiPicked.includes(customClean) ? [...multiPicked, customClean] : [...multiPicked];
      const lbls = vals.map(v => card.options.find(o => o.value === v)?.label || v);
      setMultiPicked([]);
      setCustomText('');
      setCustomOpen(false);
      store.submitWidget(nodeKey, card.id, {values: vals, ...(customClean ? {custom: customClean} : {}), summary: lbls.join('、')});
    };
    return <div className="ask-widget is-multi" role="group" aria-label={card.prompt}>
      <div className="ask-widget-head">
        <p className="ask-widget-prompt">
          {card.prompt}
          <span className="ask-widget-tag">可多选</span>
          {card.help_text && <span className="ask-widget-help">{card.help_text}</span>}
        </p>
        <button type="button" className="ask-act" title="在弹窗里展开" aria-label="在弹窗里展开" disabled={disabled}
          onClick={() => setModalOpen(true)}><Icon name="sliders" /></button>
      </div>
      <div className="ask-widget-opts">
        {card.options.map((opt, idx) => {
          const on = multiPicked.includes(opt.value);
          return <button key={`${opt.value}-${idx}`} type="button" role="checkbox" aria-checked={on}
            className={`ask-widget-opt${on ? ' is-checked' : ''}${opt.style === 'primary' || opt.recommended ? ' is-primary' : opt.style === 'danger' ? ' is-danger' : ''}`}
            disabled={disabled} onClick={() => toggle(opt.value)}>
            <span className="ask-widget-check" aria-hidden="true">{on && <Icon name="check" />}</span>
            <span className="ask-widget-lbl">{opt.label}</span>
            {opt.description && <span className="ask-widget-desc">· {opt.description}</span>}
          </button>;
        })}
        {card.allow_custom !== false && !customOpen && <button type="button" className="ask-widget-opt is-custom-toggle" disabled={disabled}
          onClick={() => setCustomOpen(true)}>补充一项…</button>}
      </div>
      {customOpen && <div className="ask-widget-custom">
        <input type="text" className="ask-widget-input" autoFocus maxLength={240} value={customText} placeholder="写下补充项"
          onChange={e => setCustomText(e.target.value)}
          onKeyDown={e => {
            if (e.key === 'Enter' && !isImeEnter(e)) { e.preventDefault(); submitMulti(); }
            else if (e.key === 'Escape') { e.preventDefault(); setCustomOpen(false); }
          }} />
        <button type="button" className="ask-pill" onClick={() => { setCustomOpen(false); setCustomText(''); }}>收起</button>
      </div>}
      <div className="ask-widget-foot">
        <button type="button" className="ask-pill is-primary" disabled={!canSend} onClick={submitMulti}>
          {totalSel > 0 ? `确认提交（${totalSel} 项）` : `至少选 ${minSel} 项`}
        </button>
        <button type="button" className="ask-pill is-ghost" disabled={disabled}
          onClick={() => void store.dismissWidget(nodeKey, card.id)}>略过</button>
      </div>
      <ChoiceModal open={modalOpen} onClose={() => setModalOpen(false)} card={card} disabled={disabled}
        onSubmit={sub => store.submitWidget(nodeKey, card.id, sub)}
        onDismiss={() => void store.dismissWidget(nodeKey, card.id)} />
    </div>;
  }

  // 单选内联模式（轻量直接点）
  const submitCustom = () => {
    const v = customText.trim();
    if (!v || disabled) return;
    setCustomText('');
    setCustomOpen(false);
    store.submitWidget(nodeKey, card.id, {value: v, label: v, summary: v});
  };
  return <div className="ask-widget" role="group" aria-label={card.prompt}>
    <p className="ask-widget-prompt">{card.prompt}{card.help_text && <span className="ask-widget-help">{card.help_text}</span>}</p>
    <div className="ask-widget-opts">
      {card.options.map((opt, idx) => <button key={`${opt.value}-${idx}`} type="button"
        className={`ask-widget-opt${opt.style === 'primary' || opt.recommended ? ' is-primary' : opt.style === 'danger' ? ' is-danger' : ''}`}
        disabled={disabled} onClick={() => store.submitWidget(nodeKey, card.id, {value: opt.value, label: opt.label, summary: opt.label})}>
        <span className="ask-widget-lbl">{opt.label}</span>
        {opt.recommended && <span className="ask-widget-rec">推荐</span>}
        {opt.description && <span className="ask-widget-desc">· {opt.description}</span>}
      </button>)}
      {card.allow_custom !== false && !customOpen && <button type="button" className="ask-widget-opt is-custom-toggle" disabled={disabled}
        onClick={() => setCustomOpen(true)}>自己写一句…</button>}
    </div>
    {customOpen && <div className="ask-widget-custom">
      <input type="text" className="ask-widget-input" autoFocus maxLength={240} value={customText} placeholder="写下你的想法，回车发出"
        onChange={e => setCustomText(e.target.value)}
        onKeyDown={e => {
          if (e.key === 'Enter' && !isImeEnter(e)) { e.preventDefault(); submitCustom(); }
          else if (e.key === 'Escape') { e.preventDefault(); setCustomOpen(false); }
        }} />
      <button type="button" className="ask-pill" onClick={() => setCustomOpen(false)}>收起</button>
      <button type="button" className="ask-pill is-primary" disabled={!customText.trim() || disabled} onClick={submitCustom}>确定</button>
    </div>}
  </div>;
}

// ---------- 2. 双向零知识密码/敏感信息弹层 ----------

export function SecretModal({
  open, onClose, requestCard, disabled, onSubmit, onSkip,
}: {
  open: boolean;
  onClose: () => void;
  requestCard?: SecretRequestPart | null;
  disabled: boolean;
  onSubmit: (opts: {label?: string; secretName?: string; value?: string; useVault?: boolean; saveToVault?: boolean; note?: string}) => void;
  onSkip?: () => void;
}) {
  const isPrompted = Boolean(requestCard);
  const [tab, setTab] = useState<'new' | 'vault'>('new');
  const [label, setLabel] = useState('');
  const [secretName, setSecretName] = useState('');
  const [val, setVal] = useState('');
  const [note, setNote] = useState('');
  const [reveal, setReveal] = useState(false);
  const [multiline, setMultiline] = useState(false);
  const [saveToVault, setSaveToVault] = useState(false);
  const [vaultItems, setVaultItems] = useState<VaultEntry[]>([]);
  const [vaultPicked, setVaultPicked] = useState('');
  const [vaultLoading, setVaultLoading] = useState(false);

  useEffect(() => {
    if (!open) return;
    setTab('new');
    setVal('');
    setNote('');
    setReveal(false);
    setLabel(requestCard?.label || '');
    setSecretName(requestCard?.name || '');
    setMultiline(Boolean(requestCard?.multiline));
    setSaveToVault(Boolean(requestCard?.default_save));
    setVaultPicked('');
    if (!requestCard) {
      setVaultLoading(true);
      chatApi.vaultList()
        .then(r => { setVaultItems(r.items || []); if (r.items?.[0]) setVaultPicked(r.items[0].name); })
        .catch(() => setVaultItems([]))
        .finally(() => setVaultLoading(false));
    }
  }, [open, requestCard]);

  const canSendNew = Boolean(val.trim()) && !disabled;
  const canSendVault = Boolean(vaultPicked) && !disabled;

  const submitNew = () => {
    const clean = val.trim();
    if (!clean || disabled) return;
    const out = {
      label: (label || requestCard?.label || secretName || '临时密钥').trim(),
      secretName: (secretName || requestCard?.name || '').trim(),
      value: clean,
      saveToVault: Boolean(saveToVault && (requestCard?.allow_save !== false)),
      note: note.trim(),
    };
    setVal('');
    setReveal(false);
    onClose();
    onSubmit(out);
  };

  const submitFromVault = (pickedName: string, pickedLabel?: string) => {
    if (!pickedName || disabled) return;
    const out = {
      label: pickedLabel || requestCard?.label || pickedName,
      secretName: pickedName,
      useVault: true,
      note: note.trim(),
    };
    onClose();
    onSubmit(out);
  };

  const title = isPrompted ? (requestCard?.label || '需要安全填写密钥') : '安全递交密码 / 密钥';
  const kicker = '明文绝不进聊天记录 · 默认本轮用完即焚';

  return <InteractDialog
    open={open}
    onClose={onClose}
    title={title}
    kicker={kicker}
    icon="lock"
    footer={<div className="ask-modal-acts">
      {isPrompted && onSkip && <button type="button" className="ask-pill is-ghost" onClick={() => { onClose(); onSkip(); }}>暂不填写</button>}
      <span className="ask-grow" />
      <button type="button" className="ask-pill" onClick={onClose}>取消</button>
      {tab === 'vault' && !isPrompted
        ? <button type="button" className="ask-pill is-primary" disabled={!canSendVault}
            onClick={() => {
              const hit = vaultItems.find(v => v.name === vaultPicked);
              submitFromVault(vaultPicked, hit?.label);
            }}>从保险箱递交</button>
        : <button type="button" className="ask-pill is-primary" disabled={!canSendNew} onClick={submitNew}>
            {saveToVault ? '递交并存保险箱' : '仅本轮安全递交'}
          </button>}
    </div>}
  >
    {requestCard?.description && <p className="ask-modal-desc">{requestCard.description}</p>}
    {requestCard?.url && <a className="ask-modal-ext" href={requestCard.url} target="_blank" rel="noopener noreferrer">
      <Icon name="external" /><span>打开页面获取</span>
    </a>}

    {isPrompted && requestCard?.in_vault && <div className="ask-vault-quick">
      <div className="ask-vault-quick-copy">
        <strong>保险箱里已有「{requestCard.name}」</strong>
        <span>无需重输，直接以一次性临时文件递给本轮使用</span>
      </div>
      <button type="button" className="ask-pill is-primary" disabled={disabled}
        onClick={() => submitFromVault(requestCard.name, requestCard.label)}>一键递交</button>
    </div>}

    {!isPrompted && <div className="ask-seg" role="tablist" aria-label="递交方式">
      <button type="button" role="tab" aria-selected={tab === 'new'} className={`ask-seg-btn${tab === 'new' ? ' is-on' : ''}`}
        onClick={() => setTab('new')}>输入新内容</button>
      <button type="button" role="tab" aria-selected={tab === 'vault'} className={`ask-seg-btn${tab === 'vault' ? ' is-on' : ''}`}
        onClick={() => setTab('vault')}>
        从保险箱挑选{vaultItems.length > 0 ? ` (${vaultItems.length})` : ''}
      </button>
    </div>}

    {!isPrompted && tab === 'vault' ? (
      <div className="ask-vault-pick">
        {vaultLoading && <p className="ask-modal-muted">正在读取保险箱目录…</p>}
        {!vaultLoading && !vaultItems.length && <p className="ask-modal-muted">保险箱还是空的。切换到「输入新内容」并勾选存入保险箱即可保存。</p>}
        {vaultItems.length > 0 && <div className="ask-choice-grid" role="radiogroup" aria-label="选择已存密钥">
          {vaultItems.map(item => {
            const on = vaultPicked === item.name;
            return <button key={item.name} type="button" role="radio" aria-checked={on}
              className={`ask-choice-tile${on ? ' is-selected' : ''}`} onClick={() => setVaultPicked(item.name)}>
              <span className="ask-choice-ind" aria-hidden="true">{on && <Icon name="check" />}</span>
              <span className="ask-choice-copy">
                <span className="ask-choice-lbl">{item.label}</span>
                <span className="ask-choice-desc">{item.name}</span>
              </span>
            </button>;
          })}
        </div>}
        <label className="ask-modal-field">
          <span className="ask-modal-lbl">给助手附带一句话（可选，会进对话）</span>
          <input type="text" className="ask-modal-input" maxLength={300} value={note}
            placeholder="例如：用这个帮我登录配置一下" onChange={e => setNote(e.target.value)} />
        </label>
      </div>
    ) : (
      <div className="ask-secret-form">
        {!isPrompted && <div className="ask-secret-grid">
          <label className="ask-modal-field">
            <span className="ask-modal-lbl">名称（可选）</span>
            <input type="text" className="ask-modal-input" maxLength={60} value={label}
              placeholder="如：服务器密码、GitHub 令牌" onChange={e => setLabel(e.target.value)} />
          </label>
          {saveToVault && <label className="ask-modal-field">
            <span className="ask-modal-lbl">保险箱标识（可选）</span>
            <input type="text" className="ask-modal-input is-mono" maxLength={60} value={secretName}
              placeholder="如：GITHUB_TOKEN" onChange={e => setSecretName(e.target.value)} />
          </label>}
        </div>}

        <div className="ask-modal-field">
          <div className="ask-modal-lbl-row">
            <span className="ask-modal-lbl">{isPrompted ? `密钥内容（${requestCard?.name}）` : '密码 / Token / 敏感文本'}</span>
            <button type="button" className="ask-mini-toggle" onClick={() => setMultiline(m => !m)}>
              {multiline ? '切单行密码框' : '多行文本 / 证书'}
            </button>
          </div>
          {multiline ? (
            <textarea
              className={`ask-modal-textarea is-mono${reveal ? '' : ' is-masked'}`}
              rows={4}
              autoFocus
              spellCheck={false}
              autoComplete="off"
              data-1p-ignore="true"
              data-lpignore="true"
              value={val}
              placeholder={requestCard?.placeholder || '粘贴多行密钥、Cookie 或证书内容'}
              onChange={e => setVal(e.target.value)}
            />
          ) : (
            <div className="ask-modal-secret-box">
              <input
                type={reveal ? 'text' : 'password'}
                className="ask-modal-input is-mono"
                autoFocus
                autoComplete="new-password"
                spellCheck={false}
                data-1p-ignore="true"
                data-lpignore="true"
                value={val}
                placeholder={requestCard?.placeholder || '粘贴密码或密钥，提交后明文不进对话'}
                onChange={e => setVal(e.target.value)}
                onKeyDown={e => { if (e.key === 'Enter' && !isImeEnter(e) && canSendNew) { e.preventDefault(); submitNew(); } }}
              />
              <button type="button" className="ask-act" aria-label={reveal ? '隐藏内容' : '查看已输内容'}
                title={reveal ? '隐藏' : '查看'} onClick={() => setReveal(r => !r)}>
                <Icon name={reveal ? 'eyeOff' : 'eye'} />
              </button>
            </div>
          )}
        </div>

        <label className="ask-modal-field">
          <span className="ask-modal-lbl">附带说明（可选，会进对话）</span>
          <input type="text" className="ask-modal-input" maxLength={300} value={note}
            placeholder="例如：帮我把这项服务接通" onChange={e => setNote(e.target.value)} />
        </label>

        {requestCard?.allow_save !== false && <label className="ask-modal-check">
          <input type="checkbox" checked={saveToVault} onChange={e => setSaveToVault(e.target.checked)} />
          <span>
            <strong>顺便加密存入箱庭保险箱以便复用</strong>
            <small>不勾选时仅本轮直传助手使用，回合结束立即覆写销毁</small>
          </span>
        </label>}
      </div>
    )}
  </InteractDialog>;
}

export function SecretRequestCard({
  nodeKey, nodeId, streaming, card, store,
}: {
  nodeKey: string; nodeId: number | null; streaming: boolean; card: SecretRequestPart; store: AskStore;
}) {
  const [modalOpen, setModalOpen] = useState(false);
  if (card.state === 'provided') {
    return <p className="ask-op ask-settled-chip">
      <Icon name="lock" />
      <span>已安全递交：{card.label || card.name}（{card.saved_to_vault ? '已存保险箱' : '仅本轮用完即焚'} · 明文未入对话）</span>
    </p>;
  }
  if (card.state === 'skipped') {
    return <p className="ask-op ask-widget-settled" data-state="dismissed">
      <span>已跳过密钥填写：{card.label || card.name}</span>
    </p>;
  }
  const disabled = streaming || nodeId == null || store.isBusy();
  return <>
    <div className="ask-trigger-card is-secret" role="region" aria-label={`安全录入密钥：${card.label || card.name}`}>
      <div className="ask-trigger-ic is-lock"><Icon name="lock" /></div>
      <div className="ask-trigger-copy">
        <div className="ask-trigger-title">
          <span>{card.label || '需要安全填写密钥'}</span>
          <span className="ask-trigger-badge">{card.in_vault ? '保险箱已有' : '用完即焚 · 不进对话'}</span>
        </div>
        {card.description && <p className="ask-trigger-sub">{card.description}</p>}
      </div>
      <div className="ask-trigger-acts">
        {card.url && <a className="ask-pill is-ghost" href={card.url} target="_blank" rel="noopener noreferrer">去获取 ↗</a>}
        <button type="button" className="ask-pill is-ghost" disabled={disabled}
          onClick={() => void store.skipSecret(nodeKey, card.id)}>跳过</button>
        <button type="button" className="ask-pill is-primary" disabled={disabled}
          onClick={() => setModalOpen(true)}>安全填写</button>
      </div>
    </div>
    <SecretModal
      open={modalOpen}
      onClose={() => setModalOpen(false)}
      requestCard={card}
      disabled={disabled}
      onSubmit={opts => store.submitSecret(nodeKey, card.id, {
        ...opts,
        labelText: card.label || card.name,
        secretName: card.name,
      })}
      onSkip={() => void store.skipSecret(nodeKey, card.id)}
    />
  </>;
}

export function SecretSentBadge({part}: {part: SecretSentPart}) {
  return <div className="ask-secret-sent" role="note" aria-label={`已安全递交 ${part.label}`}>
    <Icon name="lock" />
    <span className="ask-secret-sent-lbl">已安全递交「{part.label}」</span>
    <span className="ask-secret-sent-meta">
      {part.from_vault ? '来自保险箱 · 仅本轮有效' : part.saved_to_vault ? '已存保险箱 · 明文未入对话' : '用完即焚 · 明文未入对话'}
    </span>
  </div>;
}

// ---------- 3. 轻量备选答复芯片 ----------

export function SuggestionsBar({
  card, disabled, onSend, onFill,
}: {
  card: SuggestionsPart;
  disabled: boolean;
  onSend: (text: string) => void;
  onFill: (text: string) => void;
}) {
  if ((card.state || 'open') !== 'open' || !card.items?.length) return null;
  return <div className="ask-suggestions" role="group" aria-label="备选下一步">
    {card.items.map((item, idx) => <div key={`${item.label}-${idx}`} className="ask-sug-chip" style={{'--stagger-i': idx} as React.CSSProperties}>
      <button type="button" className="ask-sug-main" disabled={disabled}
        title={item.mode === 'fill' ? '填入输入框微调' : `直接发送：${item.text}`}
        onClick={() => (item.mode === 'fill' ? onFill(item.text) : onSend(item.text))}>
        <span>{item.label}</span>
      </button>
      <button type="button" className="ask-sug-edit" disabled={disabled}
        aria-label={`填入输入框微调：${item.label}`} title="填入输入框微调"
        onClick={() => onFill(item.text)}>
        <Icon name="pencil" />
      </button>
    </div>)}
  </div>;
}

// ---------- 4. 高风险操作就地拍板弹窗 ----------

function ApprovalModal({
  open, onClose, itemId, preview, toast, onDecided,
}: {
  open: boolean;
  onClose: () => void;
  itemId: number;
  preview: {title: string; kind?: string; did?: string; why?: string; due?: string | null; options?: OpItem['options']};
  toast: Toast;
  onDecided: (label: string) => void;
}) {
  const [detail, setDetail] = useState<ButlerItemDetail | null>(null);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const [replyText, setReplyText] = useState('');
  const [inviteCode, setInviteCode] = useState('');

  useEffect(() => {
    if (!open) return;
    setErr('');
    setReplyText('');
    setInviteCode('');
    setLoading(true);
    chatApi.getButlerItem(itemId)
      .then(r => setDetail(r.item))
      .catch(e => setErr(e?.message || '详情没取到，请稍后重试'))
      .finally(() => setLoading(false));
  }, [open, itemId]);

  const title = detail?.title || preview.title;
  const kind = detail?.kind || preview.kind || '确认';
  const did = detail?.did || preview.did || '';
  const why = detail?.why || preview.why || '';
  const due = detail?.due ?? preview.due ?? null;
  const options = (detail?.options?.length ? detail.options : preview.options) || [
    {label: '同意执行', does: 'accept', recommended: true},
    {label: '不用', does: 'reject'},
  ];
  const isInquire = detail?.action?.type === 'inquire';

  const runAction = async (opt: NonNullable<OpItem['options']>[number]) => {
    if (busy) return;
    setBusy(true);
    setErr('');
    try {
      if (opt.does === 'answer' || isInquire) {
        await chatApi.replyButlerItem(itemId, opt.label);
        toast(`已回复：${opt.label}`);
        onDecided(opt.label);
        onClose();
        return;
      }
      const res = await chatApi.decideButlerItem(itemId, {decision: opt.does});
      if (res.invite_code) {
        setInviteCode(res.invite_code);
        toast('已生成邀请码');
        onDecided(opt.label);
        return;
      }
      toast(`已定：${opt.label}`);
      onDecided(opt.label);
      onClose();
    } catch (e: any) {
      setErr(e?.message || '没办成，可以再试一次');
    } finally {
      setBusy(false);
    }
  };

  const runFreeReply = async () => {
    const t = replyText.trim();
    if (!t || busy) return;
    setBusy(true);
    setErr('');
    try {
      await chatApi.replyButlerItem(itemId, t);
      toast('已把你的决定告诉助手');
      onDecided(t);
      onClose();
    } catch (e: any) {
      setErr(e?.message || '没发出去');
    } finally {
      setBusy(false);
    }
  };

  const kicker = [kind, due ? `截止 ${due}` : ''].filter(Boolean).join(' · ');

  return <InteractDialog
    open={open}
    onClose={onClose}
    title={title}
    kicker={kicker || '等你拍板'}
    icon="shield"
    footer={!inviteCode ? <div className="ask-modal-acts">
      <button type="button" className="ask-pill is-ghost" disabled={busy}
        onClick={() => void runAction({label: '以后再说', does: 'later'})}>以后再说</button>
      <span className="ask-grow" />
      <button type="button" className="ask-pill" disabled={busy} onClick={onClose}>先不定</button>
      {options.map((opt, i) => <button
        key={`${opt.does}-${opt.label}-${i}`}
        type="button"
        disabled={busy}
        className={`ask-pill${opt.recommended ? ' is-primary' : opt.does === 'reject' ? ' is-danger' : ''}`}
        onClick={() => void runAction(opt)}
      >{opt.label}</button>)}
    </div> : <div className="ask-modal-acts">
      <span className="ask-grow" />
      <button type="button" className="ask-pill is-primary" onClick={onClose}>记好了，关闭</button>
    </div>}
  >
    {inviteCode ? <div className="ask-invite-box">
      <p className="ask-modal-desc">邀请码只显示这一次，复制给新设备使用：</p>
      <div className="ask-invite-code">
        <code>{inviteCode}</code>
        <button type="button" className="ask-pill" onClick={() => { void navigator.clipboard?.writeText(inviteCode); toast('已复制邀请码'); }}>复制</button>
      </div>
    </div> : <>
      {loading && !did && !why && <p className="ask-modal-muted">正在加载依据…</p>}
      {did && <div className="ask-appr-block"><span className="ask-appr-k">她已经核对过</span><p>{did}</p></div>}
      {why && <div className="ask-appr-block"><span className="ask-appr-k">为什么问你</span><p>{why}</p></div>}
      {detail?.evidence && detail.evidence.length > 0 && <details className="ask-appr-ev">
        <summary>查看依据（{detail.evidence.length} 条）</summary>
        <ul>
          {detail.evidence.map((ev, i) => <li key={i}><strong>{ev.label}</strong><span>{ev.text}</span></li>)}
        </ul>
      </details>}
      {isInquire && <div className="ask-appr-reply">
        <input type="text" className="ask-modal-input" value={replyText} placeholder="或者直接写一句你的决定…"
          onChange={e => setReplyText(e.target.value)}
          onKeyDown={e => { if (e.key === 'Enter' && !isImeEnter(e)) { e.preventDefault(); void runFreeReply(); } }} />
        <button type="button" className="ask-pill is-primary" disabled={!replyText.trim() || busy} onClick={() => void runFreeReply()}>回复</button>
      </div>}
      {err && <p className="ask-modal-err" role="alert">{err}</p>}
    </>}
  </InteractDialog>;
}

export function ApprovalStrip({
  nodeKey, item, store, toast,
}: {
  nodeKey: string;
  item: {id: number; title: string; kind?: string; did?: string; why?: string; due?: string | null; high_risk?: boolean; options?: OpItem['options']; state?: string; result?: string};
  store: AskStore;
  toast: Toast;
}) {
  const [open, setOpen] = useState(false);
  if (item.state && item.state !== 'open' && item.state !== 'ask') {
    return <p className="ask-op ask-settled-chip">
      <Icon name="check" />
      <span>已拍板：{item.title}{item.result ? `（${item.result}）` : ''}</span>
    </p>;
  }
  return <>
    <div className={`ask-trigger-card is-approval${item.high_risk ? ' is-high-risk' : ''}`} role="region" aria-label={`待拍板：${item.title}`}>
      <div className="ask-trigger-ic is-shield"><Icon name="shield" /></div>
      <div className="ask-trigger-copy">
        <div className="ask-trigger-title">
          <span>{item.title}</span>
          {item.kind && <span className="ask-trigger-badge">{item.kind}</span>}
          {item.due && <span className="ask-trigger-badge is-due">截止 {item.due}</span>}
        </div>
        {item.did && <p className="ask-trigger-sub">{item.did}</p>}
      </div>
      <div className="ask-trigger-acts">
        <button type="button" className="ask-pill is-primary" onClick={() => setOpen(true)}>查看并拍板</button>
      </div>
    </div>
    <ApprovalModal
      open={open}
      onClose={() => setOpen(false)}
      itemId={item.id}
      preview={item}
      toast={toast}
      onDecided={lbl => store.markItemDecided(nodeKey, item.id, lbl)}
    />
  </>;
}

export const isApprovalCard = (p: {type: string; [k: string]: unknown}): p is ApprovalPart =>
  p.type === 'approval' && typeof p.item_id === 'number';
export const isSuggestionsCard = (p: {type: string; [k: string]: unknown}): p is SuggestionsPart =>
  p.type === 'suggestions' && Array.isArray(p.items);
export const isSecretSentPart = (p: {type: string; [k: string]: unknown}): p is SecretSentPart =>
  p.type === 'secret_sent' && typeof p.label === 'string';
