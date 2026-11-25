// 箱庭 · 新对话页（2026-11-15）。
// 设计说明：「我感觉我想要能够直接就代替ChatGPT的Chat模式的那种感觉」。这一页最初做成默认由云端模型直接回答，
// 他看过后当天说：「我觉得这个东西不能再做出来第二个大脑了」「它得有足够的智能」。所以这一页只和助手说话：
// 每一句都交给她，回复只有一种样子（等的时候是她说的那句和一行状态，答完是正文和她做过的步骤）；胶囊里选的是她用哪个模型。
// 骨架照 ChatGPT / Claude 的对话页：左边会话列表、中间一栏消息、底部输入；样子照箱庭新空间（字浮在壁纸上，不套卡片）。
// 贴底滚动、输入框、改写、分支切换、复制、附件这些用 assistant-ui 的原件，不自己再造；本文件只管把它们接到 /api/chat/*。
// 2026-11-15 晚接进顶部导航、替换旧的整页对话；旧页（chat.tsx / talk-view.js）11-16 删掉了（计划阶段 7.1），#/space/talk-old 进来就是这一页。
// 换之前补齐了旧页里他在用的：她在答时再说一句是插话；回复下面能打开她做的作品、去她写过的页面、撤销她做的事、看到有几件等他定。
// 和壳的往来（打开作品、切页、打开「等你定」、她答完后刷新别的页）都走 mountAsk 的入参回调，不用 window 上的自定义事件。
import { Component, createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import type { ReactNode } from 'react';
import { createRoot } from 'react-dom/client';
import {
  ActionBarPrimitive, AssistantRuntimeProvider, AttachmentPrimitive, BranchPickerPrimitive, ComposerPrimitive,
  MessagePrimitive, ThreadPrimitive, fromThreadMessageLike, generateId, useAui, useAuiEvent, useAuiState, useExternalStoreRuntime,
} from '@assistant-ui/react';
import type { AppendMessage, AttachmentAdapter, ExportedMessageRepository, PendingAttachment, ThreadMessage } from '@assistant-ui/react';
import './ask.css';
import { fileUrl, chatApi } from './ask-api';
import type { BackgroundTask, Effort, HerScreen, HerSide, Mark, OpItem, Part, SecretRequestPart, Step, ThreadInfo, UploadedFile, WidgetPart } from './ask-api';
import { createAskStore, textOf } from './ask-store';
import type { AskSnapshot, AskStore, Node, Topic } from './ask-store';
import { Icon } from './ask-icons';
import {
  ApprovalStrip, SecretModal, SecretRequestCard, SecretSentBadge, SuggestionsBar, WidgetCard,
  isApprovalCard, isSecretSentPart, isSuggestionsCard,
} from './ask-interact';
import { MarkdownText, setDeepLinkOpener, setImageOpener } from './ask-markdown';

type Toast = (message: string, kind?: string) => void;
/** 壳给的几样：这一页自己不认识别的页面，只管在该点的地方调它们 */
export type AskHost = {
  toast?: Toast;
  /** 她答完一轮：带上这一轮的部件（goto 等），壳可说了就能看见 */
  onRunFinished?: (parts?: unknown[]) => void;
  openCreation?: (slug: string) => void;                       // 在壳的弹层里打开她做的一件作品
  embedCreation?: (slug: string, el: HTMLElement) => () => void;   // 把她做的一件作品放进这个块里（同一个沙箱），返回收起时调的函数（计划阶段 6.1）
  openPage?: (ui: {
    page: string;
    date?: string;
    slug?: string;
    id?: string;
    tab?: string;
    track?: string;
    work_id?: number;
    workId?: number;
    label?: string;
  }) => void;      // 切到她写过的那一页（日历带日期 / 自留地 slug / 画桌 work_id）
  openDecide?: () => void;                                     // 打开顶栏的「等你定」
  openScreen?: () => void;                                     // 切到「助手的屏幕」
  herSide?: boolean;                                           // 右边「她这边」开不开
  pins?: boolean;                                              // 对话列表顶上的「常驻」一组（计划阶段 2.5，先放在 ?try=pins 的地址验）
};
type Shared = {
  store: AskStore;
  toast: Toast;
  touch: boolean;
  showImage: (src: string, name: string) => void;
  fillComposer: (text: string) => void;
  registerComposerFill: (fn: ((text: string) => void) | null) => void;
  host: AskHost;
};
export const SharedContext = createContext<Shared | null>(null);
const useShared = () => useContext(SharedContext)!;

function useMedia(query: string) {
  const [matches, setMatches] = useState(() => typeof matchMedia === 'function' && matchMedia(query).matches);
  useEffect(() => {
    const mql = matchMedia(query);
    const onChange = () => setMatches(mql.matches);
    onChange();
    mql.addEventListener('change', onChange);
    return () => mql.removeEventListener('change', onChange);
  }, [query]);
  return matches;
}

const isImeEnter = (e: React.KeyboardEvent) => e.nativeEvent.isComposing || (e as any).keyCode === 229;

// ---------- 消息树 → assistant-ui ----------

const converted = new WeakMap<Node, ThreadMessage>();   // 没变的消息沿用同一个对象，流式时只有正在写的那条重画
function toThreadMessage(node: Node): ThreadMessage {
  const hit = converted.get(node);
  if (hit) return hit;
  const text = textOf(node.parts);
  const content = text ? [{type: 'text' as const, text}] : [];
  const made = node.role === 'user'
    ? fromThreadMessageLike({id: node.key, role: 'user', content, createdAt: node.createdAt, metadata: {custom: {node}}}, node.key, {type: 'complete', reason: 'stop'})
    : fromThreadMessageLike({
      id: node.key, role: 'assistant', content, createdAt: node.createdAt, metadata: {custom: {node}},
      status: node.status === 'streaming' ? {type: 'running'}
        : node.status === 'done' ? {type: 'complete', reason: 'stop'}
          : node.status === 'stopped' ? {type: 'incomplete', reason: 'cancelled'}
            : {type: 'incomplete', reason: 'error', error: node.error},
    }, node.key, {type: 'complete', reason: 'stop'});
  converted.set(node, made);
  return made;
}

/** 这条消息在我们树上的记录。原件偶尔会临时插一条自己的消息（没有这份记录），那种不画。 */
const useNode = () => useAuiState(s => (s.message.metadata?.custom as {node?: Node} | undefined)?.node);
const appendText = (message: AppendMessage) => message.content.map(p => (p.type === 'text' ? p.text : '')).join('').trim();

// ---------- 附件 ----------

// 和服务端收的类型、大小、个数一致（plain_chat.py：PNG/JPEG/WebP/GIF、PDF/DOCX/TXT/Markdown/CSV/JSON，单个 20 MB，一句最多 10 个）
const ACCEPT = 'image/png,image/jpeg,image/webp,image/gif,application/pdf,.pdf,.docx,text/plain,.txt,.md,text/markdown,text/csv,.csv,application/json,.json';
const ALLOWED_EXT = /\.(png|jpe?g|webp|gif|pdf|docx|txt|md|csv|json)$/i;
const MAX_BYTES = 20 * 1024 * 1024;
const MAX_FILES = 10;

/** 选了就先传：发送时只带编号，发出去的那一刻不用再等上传 */
function makeAttachments(uploads: Map<string, UploadedFile>, notify: Toast): AttachmentAdapter {
  return {
    accept: ACCEPT,
    async *add({file}) {
      // 服务端按文件名的扩展名认类型：粘贴来的图可能没有名字或没有扩展名，按它的类型补上
      const ext = (file.type.split('/')[1] || 'png').replace('jpeg', 'jpg');
      const name = !file.name ? `粘贴的图片.${ext}` : (!ALLOWED_EXT.test(file.name) && /^image\/(png|jpeg|webp|gif)$/.test(file.type) ? `${file.name}.${ext}` : file.name);
      const isImage = /^image\//.test(file.type) || /\.(png|jpe?g|webp|gif)$/i.test(name);
      const base = {id: generateId(), type: isImage ? 'image' : 'document', name, contentType: file.type, file};
      yield {...base, status: {type: 'running', reason: 'uploading', progress: 0}};
      if (!ALLOWED_EXT.test(name)) throw new Error(/\.hei[cf]$/i.test(name) ? 'HEIC 发不了，先转成 JPEG' : '这种文件发不了');
      if (uploads.size >= MAX_FILES) throw new Error(`一句话最多带 ${MAX_FILES} 个附件`);
      if (file.size > MAX_BYTES) throw new Error('超过 20 MB');
      const saved = (await chatApi.upload(file, name)).file;
      uploads.set(base.id, saved);
      if (saved.truncated) notify(`${name} 太长，只读了前 6 万字`);
      // 传完就标成「已完成」：发送时原件不用再过一遍 send()，也就不会临时插一条不带我们数据的「待发」消息
      yield {...base, status: {type: 'complete'}, content: []} as unknown as PendingAttachment;
    },
    async send(attachment) {
      if (!uploads.has(attachment.id)) throw new Error(`${attachment.name} 没传上`);
      return {...attachment, status: {type: 'complete'}, content: []};
    },
    async remove(attachment) { uploads.delete(attachment.id); },
  };
}

function useObjectUrl(file: File | undefined) {
  const [url, setUrl] = useState('');
  useEffect(() => {
    if (!file) { setUrl(''); return; }
    const made = URL.createObjectURL(file);
    setUrl(made);
    return () => URL.revokeObjectURL(made);
  }, [file]);
  return url;
}

function DraftAttachment() {
  const attachment = useAuiState(s => s.attachment);
  const preview = useObjectUrl(attachment.type === 'image' ? attachment.file : undefined);
  const status = attachment.status;
  const uploading = status.type === 'running';
  const failed = status.type === 'incomplete';
  return <AttachmentPrimitive.Root className={`ask-draft${preview ? ' is-image' : ''}${failed ? ' is-bad' : ''}`} data-uploading={uploading || undefined}>
    {preview ? <img src={preview} alt="" /> : <Icon name="file" />}
    <span className="ask-draft-name" title={attachment.name}>
      {failed ? `${attachment.name}：${(status as {message?: string}).message || '没传上'}` : attachment.name}
    </span>
    {uploading && <span className="ask-draft-state" role="status">上传中…</span>}
    <AttachmentPrimitive.Remove className="ask-draft-x" aria-label={`移除 ${attachment.name}`}><Icon name="close" /></AttachmentPrimitive.Remove>
  </AttachmentPrimitive.Root>;
}

// ---------- 选模型：选的是助手用哪个模型（就是设置页里的「助手对话模型」），对下一句生效 ----------

function isManagedSlot(name: string, snap: Pick<AskSnapshot, 'defaultModel' | 'defaultMeta'>): boolean {
  if (!name) return false;
  return (name === snap.defaultModel && Boolean(snap.defaultMeta?.managed)) || name.toLowerCase().startsWith('slot/');
}

function resolvedSlotModel(name: string, snap: Pick<AskSnapshot, 'defaultModel' | 'defaultMeta'>): string {
  if (name === snap.defaultModel) return (snap.defaultMeta?.resolved_model || '').trim();
  return '';
}

function formatModelTag(name: string, snap: Pick<AskSnapshot, 'defaultModel' | 'defaultMeta'>): string {
  if (!name) return '';
  if (!isManagedSlot(name, snap)) return name;
  return resolvedSlotModel(name, snap) || '默认模型';
}

function ModelPicker({snap}: {snap: AskSnapshot}) {
  const {store} = useShared();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [cursor, setCursor] = useState(0);
  const wrap = useRef<HTMLDivElement>(null);
  const pill = useRef<HTMLButtonElement>(null);
  const list = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return snap.models;
    return snap.models.filter(m => {
      if (isManagedSlot(m, snap)) {
        const resolved = resolvedSlotModel(m, snap);
        return `默认托管 默认模型 ${resolved}`.toLowerCase().includes(q);
      }
      return m.toLowerCase().includes(q);
    });
  }, [snap.models, snap.defaultModel, snap.defaultMeta, query]);

  useEffect(() => {
    if (!open) return;
    setQuery('');
    setCursor(Math.max(0, snap.models.indexOf(snap.model)));
    const onDown = (e: PointerEvent) => { if (!wrap.current?.contains(e.target as globalThis.Node)) setOpen(false); };
    // 焦点不在浮层里时（比如点了里面一个随后消失的按钮）按 Esc 也要能关
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape' && !wrap.current?.contains(document.activeElement)) setOpen(false); };
    document.addEventListener('pointerdown', onDown, true);
    document.addEventListener('keydown', onKey, true);
    return () => { document.removeEventListener('pointerdown', onDown, true); document.removeEventListener('keydown', onKey, true); };
  }, [open]);   // eslint-disable-line react-hooks/exhaustive-deps
  // 列表重新取回来以后，高亮落回当前用的那个
  useEffect(() => { if (open && !query) setCursor(Math.max(0, snap.models.indexOf(snap.model))); }, [snap.models]);   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (open) wrap.current?.querySelector('[data-cursor="1"]')?.scrollIntoView({block: 'nearest'});
  }, [open, cursor, list]);

  const close = (refocus = true) => { setOpen(false); if (refocus) pill.current?.focus(); };
  const choose = (name: string) => { store.setModel(name); close(); };
  const onKeyDown = (e: React.KeyboardEvent) => {
    if (isImeEnter(e)) return;
    if (e.key === 'ArrowDown') { e.preventDefault(); setCursor(c => Math.min(list.length - 1, c + 1)); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); setCursor(c => Math.max(0, c - 1)); }
    else if (e.key === 'Enter') { e.preventDefault(); if (list[cursor]) choose(list[cursor]); }
    else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(); }
    else if (e.key === 'Tab') close(false);
  };

  const currentManaged = isManagedSlot(snap.model, snap);
  const currentResolved = currentManaged ? resolvedSlotModel(snap.model, snap) : '';
  const fallbacks = currentManaged && snap.model === snap.defaultModel ? (snap.defaultMeta?.fallbacks || []) : [];
  const pillPrefix = currentManaged && currentResolved ? '默认 · ' : '';
  const pillLabel = currentManaged ? (currentResolved || '默认模型') : (snap.model || '选模型');
  const pillTitle = currentManaged
    ? (currentResolved
      ? `默认托管（当前 ${currentResolved}${fallbacks.length ? `，备：${fallbacks.join(' → ')}` : ''}）`
      : '默认托管模型')
    : (snap.model ? `对话模型：${snap.model}` : '对话模型');
  const pillAria = snap.model
    ? (currentManaged
      ? `当前对话模型：${currentResolved ? `默认托管（${currentResolved}）` : '默认模型'}，点击切换`
      : `当前对话模型：${snap.model}，点击切换`)
    : '选择对话模型';

  return <div className="ask-model" ref={wrap}>
    <button ref={pill} type="button" className="ask-model-pill" aria-haspopup="listbox" aria-expanded={open} title={pillTitle}
      aria-label={pillAria} onClick={() => setOpen(v => !v)}>
      <span className="ask-model-name">
        {pillPrefix && <span className="ask-model-prefix">{pillPrefix}</span>}
        <span>{pillLabel}</span>
      </span>
      <Icon name="down" />
    </button>
    {open && <div className="ask-model-pop" role="dialog" aria-label="选模型" onKeyDown={onKeyDown}>
      <label className="ask-model-search">
        <Icon name="search" />
        <input type="search" autoFocus value={query} placeholder="搜索模型" aria-label="搜索模型" autoComplete="off" spellCheck={false}
          onChange={e => { setQuery(e.target.value); setCursor(0); }} />
      </label>
      {list.length > 0 && <ul className="ask-model-list" role="listbox" aria-label="模型">
        {list.map((name, i) => {
          const managed = isManagedSlot(name, snap);
          const resolved = managed ? resolvedSlotModel(name, snap) : '';
          const selected = name === snap.model;
          return <li key={name} role="option" aria-selected={selected} data-cursor={i === cursor ? '1' : undefined}
            className={`ask-model-item${managed ? ' is-default' : ''}${selected ? ' is-current' : ''}`}
            onPointerMove={() => setCursor(i)} onClick={() => choose(name)}>
            {managed
              ? <span className="ask-model-item-main">
                <span className="ask-model-item-title">默认托管</span>
                <span className="ask-model-item-sub">{resolved ? `当前 ${resolved}` : '默认模型（自动路由）'}</span>
              </span>
              : <span>{name}</span>}
            {selected && <Icon name="check" />}
          </li>;
        })}
      </ul>}
      {(!list.length || snap.modelsState === 'partial') && <p className="ask-model-empty">
        {snap.modelsState === 'loading' ? '正在取模型列表…' : snap.modelsState === 'failed' || snap.modelsState === 'partial'
          ? <>{snap.modelsState === 'partial' ? '别的模型暂时没取到' : '模型列表没取到'} <button type="button" className="ask-link" onClick={() => { void store.loadModels(); wrap.current?.querySelector('input')?.focus(); }}>重试</button></>
          : '没有这个模型'}
      </p>}
    </div>}
  </div>;
}

const EFFORT_CYCLE: Effort[] = ['auto', 'fast', 'deep'];
const EFFORT_META: Record<Effort, {label: string; tip: string}> = {
  auto: {label: '自动', tip: '思考挡位：自动（日常秒回，遇方案与难题自动深想）'},
  fast: {label: '快答', tip: '思考挡位：快答（轻快直出，约 1～2 秒响应）'},
  deep: {label: '深想', tip: '思考挡位：深想（充分推演并实时展开思考过程）'},
};
function EffortPicker({effort}: {effort: Effort}) {
  const {store} = useShared();
  const cur = EFFORT_META[effort] || EFFORT_META.auto;
  const next = EFFORT_CYCLE[(EFFORT_CYCLE.indexOf(effort) + 1) % EFFORT_CYCLE.length];
  return <button type="button" className="ask-effort-pill" data-effort={effort} title={cur.tip}
    aria-label={`${cur.tip}，点击切换`} onClick={() => store.setEffort(next)}>
    <span>{cur.label}</span>
  </button>;
}

// ---------- 消息 ----------

function BranchPicker({label}: {label: string}) {
  return <BranchPickerPrimitive.Root hideWhenSingleBranch className="ask-branch" role="group" aria-label={label}>
    <BranchPickerPrimitive.Previous className="ask-act" aria-label="上一条"><Icon name="left" /></BranchPickerPrimitive.Previous>
    <span className="ask-branch-n"><BranchPickerPrimitive.Number />/<BranchPickerPrimitive.Count /></span>
    <BranchPickerPrimitive.Next className="ask-act" aria-label="下一条"><Icon name="right" /></BranchPickerPrimitive.Next>
  </BranchPickerPrimitive.Root>;
}

function CopyAction() {
  const copied = useAuiState(s => s.message.isCopied);
  return <ActionBarPrimitive.Copy className="ask-act" aria-label={copied ? '已复制' : '复制'} title="复制">
    <Icon name={copied ? 'check' : 'copy'} />
  </ActionBarPrimitive.Copy>;
}

/** 助手这一轮做过的步骤：平时只是很淡的一行，点开才一步一步列出来（照整页对话的工具条，更轻） */
function Steps({head, steps, live}: {head: string; steps: Step[]; live?: boolean}) {
  const [open, setOpen] = useState(false);
  const line = <>{live && <span className="ask-dot" aria-hidden="true" />}<span className={live ? 'is-shimmer' : undefined}>{head}</span></>;
  if (!steps.length) return <p className="ask-steps-head" role={live ? 'status' : undefined}>{line}</p>;
  return <div className="ask-steps" role={live ? 'status' : undefined}>
    <button type="button" className="ask-steps-head" aria-expanded={open} onClick={() => setOpen(v => !v)}>
      {line}<span className={`ask-chev${open ? ' is-open' : ''}`} aria-hidden="true"><Icon name="right" /></span>
    </button>
    {open && <ol className="ask-steps-list">
      {steps.map((s, i) => <li key={i} data-ok={s.ok ? undefined : '0'}>{s.label}{!s.ok && <span>没办成</span>}</li>)}
    </ol>}
  </div>;
}

/** 她做过的步骤那一行：正文已经在出、或者答完了才有（还在等的时候步骤跟在状态那一行上） */
function StepsDone({node}: {node: Node}) {
  if (node.status === 'streaming') {
    const steps = node.live?.steps ?? [];
    return textOf(node.parts) && steps.length ? <Steps head={`查了 ${steps.length} 步`} steps={steps} /> : null;
  }
  const tool = node.parts.find(p => p.type === 'tool') as {label?: unknown; steps?: unknown} | undefined;
  if (!tool || typeof tool.label !== 'string' || !tool.label) return null;
  return <Steps head={tool.label} steps={Array.isArray(tool.steps) ? tool.steps as Step[] : []} />;
}

/** 实时思考过程（像 ChatGPT 那样：思考时实时跳动透出最近两行，出正文或答完后静默收成一行可点开的「思考过程」） */
function Thinking({node}: {node: Node}) {
  const raw = node.status === 'streaming'
    ? (node.live?.thinking || '')
    : ((node.parts.find(p => p.type === 'thinking') as {text?: string} | undefined)?.text || '');
  const text = raw.trim();
  const active = node.status === 'streaming' && !textOf(node.parts);
  const [open, setOpen] = useState(false);
  if (!text) return null;
  const preview = active && !open
    ? text.split('\n').map(s => s.trim()).filter(Boolean).slice(-2).join(' · ').slice(-120)
    : '';
  return <div className={`ask-think${active ? ' is-live' : ''}`} role={active ? 'status' : undefined}>
    <button type="button" className="ask-steps-head ask-think-head" aria-expanded={open} onClick={() => setOpen(v => !v)}>
      {active && <span className="ask-dot" aria-hidden="true" />}
      <span className={active ? 'is-shimmer' : undefined}>{active ? '正在思考…' : '思考过程'}</span>
      <span className={`ask-chev${open ? ' is-open' : ''}`} aria-hidden="true"><Icon name="right" /></span>
    </button>
    {preview && <p className="ask-think-preview">{preview}</p>}
    {open && <div className="ask-think-body">{text}</div>}
  </div>;
}

/** 还在等她出正文：她说的那句（若有多拍过渡口播，前拍淡字留痕、最新一拍暖白呈现）和一行状态 */
function Waiting({node}: {node: Node}) {
  if (node.status !== 'streaming' || textOf(node.parts)) return null;
  const beats = node.live?.beats && node.live.beats.length >= 2 ? node.live.beats : (node.live?.said ? [node.live.said] : []);
  const steps = node.live?.steps ?? [];
  const hasLiveThink = Boolean(node.live?.thinking?.trim());
  const statusHead = node.live?.status || '正在想…';
  const showStatusLine = !hasLiveThink || steps.length > 0 || statusHead !== '正在想…';
  return <>
    {beats.slice(0, -1).map((b, i) => <p key={i} className="ask-her-beat-prev">{b}</p>)}
    {beats.length > 0 && <p className="ask-her-said">{beats[beats.length - 1]}</p>}
    {showStatusLine && <Steps live head={statusHead} steps={steps} />}
    <LongWait since={node.createdAt} />
  </>;
}

// 一轮过了这么久还没出正文：告诉他不用守着（计划阶段 1.4）。做完时他不在这一页，服务端会标未读、推到手机
const LONG_WAIT_MS = 30_000;
function LongWait({since}: {since: Date}) {
  const left = LONG_WAIT_MS - (Date.now() - since.getTime());
  const [due, setDue] = useState(left <= 0);
  useEffect(() => {
    if (due) return undefined;
    const t = setTimeout(() => setDue(true), Math.max(0, left));
    return () => clearTimeout(t);
  }, [due, left]);
  return due ? <p className="ask-wait-hint">这句要一会儿，可以去忙别的，做完叫你</p> : null;
}

/** 她答这一轮时你插的话：用你的话的样子（淡金、靠右），小一号。她到结束都没听到的那句照实说 */
function Steers({node}: {node: Node}) {
  const stored = node.parts.filter(p => p.type === 'steer' && typeof p.text === 'string') as {text: string; missed?: boolean}[];
  const list = node.status === 'streaming' && node.live ? node.live.steers.map(text => ({text, missed: false})) : stored;
  if (!list.length) return null;
  return <div className="ask-steers" aria-label="你插的话">
    {list.map((s, i) => <p key={i} className="ask-steer">{s.text}{s.missed && <span className="ask-steer-missed">未收到这句</span>}</p>)}
  </div>;
}

const isItems = (p: Part): p is {type: 'items'; items: OpItem[]} => p.type === 'items' && Array.isArray(p.items);
const isWidget = (p: Part): p is WidgetPart => p.type === 'widget' && typeof p.id === 'string' && (Array.isArray(p.options) || Array.isArray(p.questions));
const isSecretReq = (p: Part): p is SecretRequestPart => p.type === 'secret_request' && typeof p.id === 'string' && typeof p.name === 'string';

// 她做的作品直接在回复下面展开（计划阶段 6.1）：用自留地那个沙箱（只给 allow-scripts），不用点开弹窗。
// 刚做好的那几轮默认展开；翻到很早的对话时默认收着，免得一屏开好几个画框
const WORK_OPEN_MS = 30 * 60_000;
function WorkInline({slug, open: initial}: {slug: string; open: boolean}) {
  const {host} = useShared();
  const [open, setOpen] = useState(initial);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open || !box.current || !host.embedCreation) return;
    return host.embedCreation(slug, box.current);
  }, [open, slug, host]);
  return <div className="ask-work">
    <p className="ask-op is-links">
      <button type="button" className="ask-link" aria-expanded={open} onClick={() => setOpen(o => !o)}>{open ? '收起作品' : '在这里看作品'}</button>
      <button type="button" className="ask-link" title={slug} onClick={() => host.openCreation?.(slug)}>大窗打开 ↗</button>
    </p>
    {open && <div ref={box} className="ask-work-frame" />}
  </div>;
}

// 她这一步在用自己电脑的浏览器或桌面（计划阶段 6.5）：这一句下面放她屏幕的小画面，两秒一张，点了进「助手的屏幕」。
// 用「助手的屏幕」那条线的缩略图接口，不另写；他接管着她的屏幕时接口不出图，这里就不显示
function LiveScreen({node}: {node: Node}) {
  const {host} = useShared();
  const on = node.status === 'streaming' && node.live?.screen === true;
  const [src, setSrc] = useState('');
  useEffect(() => {
    if (!on) { setSrc(''); return; }
    const ac = new AbortController();
    let timer = 0;
    const tick = async () => {
      const got = await chatApi.screenThumb(ac.signal).catch(() => null);
      if (ac.signal.aborted) return;
      setSrc(got?.data_url || '');
      timer = window.setTimeout(tick, 2000);
    };
    void tick();
    return () => { ac.abort(); window.clearTimeout(timer); };
  }, [on]);
  if (!on || !src) return null;
  return <button type="button" className="ask-live-screen" aria-label="远程桌面运行中，点击查看远程屏幕" onClick={() => host.openScreen?.()}>
    <img src={src} alt="远程屏幕实时画面" />
  </button>;
}

/** 她做了事之后：做了的事（能撤销的给「撤销」）、做了或改了的作品、写过的页面、就地交互卡/拍板弹窗/备选下一步 */
function Ops({node, isLast}: {node: Node; isLast: boolean}) {
  const {store, host, toast, fillComposer} = useShared();
  const [busy, setBusy] = useState<number | null>(null);
  const parts = node.status === 'streaming' && node.live ? node.live.ops : node.parts;
  const items = parts.filter(isItems).flatMap(p => p.items).filter(it => it && typeof it.id === 'number');
  const done = items.filter(it => it.state === 'done' || it.state === 'undone');
  const askItems = items.filter(it => it.state === 'ask');
  const works = parts.filter(p => p.type === 'page' && typeof p.slug === 'string') as unknown as {slug: string}[];
  // goto：她这一轮真去写过的页面；mention：她答话里点到的地方（服务端从正文里认出来的，见 agent_ui.page_mentions）。都给「去看看」
  const pages = parts.filter(p => (p.type === 'goto' || p.type === 'mention') && typeof p.page === 'string') as unknown as {
    page: string; date?: string; label?: string; slug?: string; id?: string; tab?: string; track?: string; work_id?: number; workId?: number;
  }[];
  const widgets = parts.filter(isWidget);
  const secrets = parts.filter(isSecretReq);
  const approvals = parts.filter(isApprovalCard);
  const approvalIds = new Set(approvals.map(a => a.item_id));
  const extraAsks = askItems.filter(it => !approvalIds.has(it.id));
  const askCards = items.filter(it => (it.state === 'ask' || it.state === 'decided') && !approvalIds.has(it.id));
  const hasOpenApproval = extraAsks.length > 0 || approvals.some(a => !a.state || a.state === 'open' || a.state === 'ask');
  const visiblePages = pages.filter(g => g.page !== 'decide' || (!hasOpenApproval && Boolean(host.openDecide)));
  const suggestions = isLast && node.status !== 'streaming'
    ? parts.filter(isSuggestionsCard).filter(s => (s.state || 'open') === 'open' && s.items.length > 0)
    : [];
  const hasAnything = done.length || askCards.length || works.length || visiblePages.length
    || widgets.length || secrets.length || approvals.length || suggestions.length;
  if (!hasAnything) return null;
  const streaming = node.status === 'streaming';
  return <div className="ask-ops" aria-label="本轮操作记录">
    {widgets.map(w => <WidgetCard key={w.id} nodeKey={node.key} nodeId={node.id} streaming={streaming} card={w} store={store} />)}
    {secrets.map(s => <SecretRequestCard key={s.id} nodeKey={node.key} nodeId={node.id} streaming={streaming} card={s} store={store} />)}
    {approvals.map(a => <ApprovalStrip key={`appr-${a.id}`} nodeKey={node.key} store={store} toast={toast} item={{
      id: a.item_id, title: a.title, kind: a.kind, did: a.did, why: a.why, due: a.due,
      high_risk: a.high_risk, options: a.options, state: a.state, result: a.result,
    }} />)}
    {askCards.map(it => <ApprovalStrip key={`ask-${it.id}`} nodeKey={node.key} store={store} toast={toast} item={{
      id: it.id, title: it.title, kind: it.kind, did: it.did, due: it.due,
      high_risk: it.high_risk, options: it.options,
      state: it.state === 'decided' ? 'decided' : 'open',
      result: it.result,
    }} />)}
    {done.map(it => <p key={it.id} className="ask-op" data-state={it.state}>
      <span>{it.state === 'undone' ? '已撤销' : '已记下'}：{it.title}</span>
      {it.state === 'done' && it.can_undo && <button type="button" className="ask-link" disabled={busy === it.id}
        onClick={() => { setBusy(it.id); void store.undoItem(node.key, it.id).finally(() => setBusy(null)); }}>撤销</button>}
    </p>)}
    {host.embedCreation && works.map(w => <WorkInline key={w.slug} slug={w.slug} open={streaming || Date.now() - node.createdAt.getTime() < WORK_OPEN_MS} />)}
    {((!host.embedCreation && works.length > 0) || visiblePages.length > 0 || (askItems.length > 1 && Boolean(host.openDecide))) && <p className="ask-op is-links">
      {!host.embedCreation && works.map(w => <button key={w.slug} type="button" className="ask-link" title={w.slug} onClick={() => host.openCreation?.(w.slug)}>打开作品 ↗</button>)}
      {visiblePages.map(g => g.page === 'decide'
        ? <button key={`decide:${g.label || ''}`} type="button" className="ask-link" onClick={() => host.openDecide?.()}>打开「{g.label || '等你定'}」›</button>
        : <button key={`${g.page}:${g.date || ''}:${g.slug || g.id || ''}:${g.work_id || g.workId || ''}`} type="button" className="ask-link"
          onClick={() => host.openPage?.({
            page: g.page,
            ...(g.date ? {date: g.date} : {}),
            ...(g.slug || g.id ? {slug: String(g.slug || g.id), id: String(g.slug || g.id)} : {}),
            ...(g.tab ? {tab: g.tab} : {}),
            ...(g.track ? {track: g.track} : {}),
            ...((g.work_id || g.workId) ? {work_id: Number(g.work_id || g.workId)} : {}),
            ...(g.label ? {label: g.label} : {}),
          })}>去「{g.label || g.page}」看看 ›</button>)}
      {askItems.length > 1 && host.openDecide && <button type="button" className="ask-link" onClick={() => host.openDecide?.()}>去「等你定」总览（{askItems.length} 件）›</button>}
    </p>}
    {suggestions.map(s => <SuggestionsBar key={s.id} card={s} disabled={streaming || store.isBusy()}
      onSend={txt => store.send(txt, [])} onFill={fillComposer} />)}
  </div>;
}

// 她说的每一句话，他都能点一下告诉她落没落到心里（2026-11-22，需求说明：「让我能够有从下手有地方反馈」）。
// 没点过：三个词和复制、重新生成排在一起，平时跟着它们一起藏；点过：留一个小字在那里，再点一下收回。
const MARK_WORDS: [Mark, string][] = [['got', '懂我'], ['missed', '没懂'], ['dont', '别发这种']];
function MarkChosen({node}: {node: Node}) {
  const {store} = useShared();
  const word = MARK_WORDS.find(([v]) => v === node.mark)?.[1];
  if (!word) return null;
  return <button type="button" className={`ask-mark is-on is-${node.mark}`} title="点一下收回" aria-label={`你点了「${word}」，点一下收回`}
    onClick={() => void store.setMark(node.key, '')}>{word}</button>;
}
function MarkChoices({node}: {node: Node}) {
  const {store} = useShared();
  if (node.mark || node.status !== 'done') return null;
  return <span className="ask-marks" role="group" aria-label="这句话怎么样">
    {MARK_WORDS.map(([v, word]) => <button key={v} type="button" className="ask-mark" onClick={() => void store.setMark(node.key, v)}>{word}</button>)}
  </span>;
}

function formatDividerDate(d: Date): string {
  const now = new Date();
  const diffDays = Math.round((dayStart(now) - dayStart(d)) / 86400000);
  if (diffDays <= 0) return '今天';
  if (diffDays === 1) return '昨天';
  if (d.getFullYear() === now.getFullYear()) return `${d.getMonth() + 1}月${d.getDate()}日`;
  return `${d.getFullYear()}年${d.getMonth() + 1}月${d.getDate()}日`;
}

function useDayDivider(node: Node | undefined): string {
  const {store} = useShared();
  const snap = useSyncExternalStore(store.subscribe, store.getSnapshot);
  if (!node || !node.hasTime) return '';
  const parent = node.parentKey ? snap.active.nodes.find(n => n.key === node.parentKey) : undefined;
  // 用户消息负责跨日分界；若没有用户前驱（如她主动先开口跨天），她那条自己承担分界
  if (node.role === 'assistant' && parent?.role === 'user') return '';
  if (!parent) {
    return dayStart(node.createdAt) < dayStart() ? formatDividerDate(node.createdAt) : '';
  }
  if (!parent.hasTime) return '';
  return dayStart(parent.createdAt) !== dayStart(node.createdAt) ? formatDividerDate(node.createdAt) : '';
}

function Answer() {
  const node = useNode();
  const isLast = useAuiState(s => s.message.isLast);
  const {store, touch} = useShared();
  const snap = useSyncExternalStore(store.subscribe, store.getSnapshot);
  const divider = useDayDivider(node);
  if (!node) return null;
  const shownModel = formatModelTag(node.model, snap);
  return <>
    {divider && <div className="ask-day-sep" role="separator"><span>{divider}</span></div>}
    <MessagePrimitive.Root className="ask-answer" data-status={node.status} data-msg-id={node.id ?? undefined}>
      <Thinking node={node} />
      <StepsDone node={node} />
      <Steers node={node} />
      <Waiting node={node} />
      <LiveScreen node={node} />
      <MessagePrimitive.Parts components={{Text: MarkdownText}} />
      <Ops node={node} isLast={isLast} />
      {node.note && <p className="ask-note" role="status">{node.note}</p>}
      {node.status === 'stopped' && <p className="ask-note">已停止</p>}
      {node.status === 'failed' && <p className="ask-error" role="alert">
        <span>{node.error || '这次没答出来'}</span>
        <button type="button" className="ask-link" onClick={() => store.retry(node.key)}>重试</button>
      </p>}
      {node.status !== 'streaming' && <div className="ask-meta">
        {node.hasTime && <time className="ask-time" dateTime={node.createdAt.toISOString()}>{hm(node.createdAt)}</time>}
        {shownModel && <span className="ask-by" title="本次回复使用的模型">{shownModel}</span>}
        <BranchPicker label="这一问的几个回答" />
        {node.id != null && <MarkChosen node={node} />}
        {node.id != null && <ActionBarPrimitive.Root className="ask-actions" hideWhenRunning autohide={touch ? 'never' : 'not-last'}>
          {node.status !== 'failed' && <CopyAction />}
          <ActionBarPrimitive.Reload className="ask-act" aria-label="重新生成" title="重新生成"><Icon name="refresh" /></ActionBarPrimitive.Reload>
          <MarkChoices node={node} />
        </ActionBarPrimitive.Root>}
      </div>}
    </MessagePrimitive.Root>
  </>;
}

const PlainText = ({text}: {text: string}) => <>{text}</>;

function SaidFiles({parts}: {parts: Part[]}) {
  const {showImage} = useShared();
  const images = parts.filter(p => p.type === 'image') as {file_id: string; name?: string}[];
  const files = parts.filter(p => p.type === 'file') as {file_id: string; name?: string}[];
  if (!images.length && !files.length) return null;
  return <>
    {images.length > 0 && <div className="ask-said-images">
      {images.map(p => <button key={p.file_id} type="button" className="ask-thumb" aria-label={`看大图：${p.name || '图片'}`}
        onClick={() => showImage(fileUrl(p.file_id), p.name || '')}>
        <img src={fileUrl(p.file_id)} alt={p.name || ''} loading="lazy" />
      </button>)}
    </div>}
    {files.length > 0 && <div className="ask-said-files">
      {files.map(p => <a key={p.file_id} className="ask-chip" href={fileUrl(p.file_id)} target="_blank" rel="noopener noreferrer">
        <Icon name="file" /><span>{p.name || '附件'}</span>
      </a>)}
    </div>}
  </>;
}

const SECRET_RECEIPT_RE = /^已安全递交密钥「[^」]*」（[^）]*）。(?:请接着往下处理。)?\s*/;

function Said() {
  const node = useNode();
  const {touch} = useShared();   // 触屏没有悬停，操作一直在
  const divider = useDayDivider(node);
  if (!node) return null;
  const secretSent = node.parts.filter(isSecretSentPart);
  const rawText = textOf(node.parts);
  const displayText = secretSent.length ? rawText.replace(SECRET_RECEIPT_RE, '').trim() : rawText;
  return <>
    {divider && <div className="ask-day-sep" role="separator"><span>{divider}</span></div>}
    <MessagePrimitive.Root className="ask-said" data-msg-id={node.id ?? undefined}>
      <SaidFiles parts={node.parts} />
      {secretSent.map((s, i) => <SecretSentBadge key={`${s.name}-${i}`} part={s} />)}
      {displayText && <div className="ask-said-text">
        {secretSent.length ? displayText : <MessagePrimitive.Parts components={{Text: PlainText}} />}
      </div>}
      <div className="ask-meta is-said">
        {node.hasTime && <time className="ask-time" dateTime={node.createdAt.toISOString()}>{hm(node.createdAt)}</time>}
        <BranchPicker label="这一句的几个版本" />
        <ActionBarPrimitive.Root className="ask-actions" hideWhenRunning autohide={touch ? 'never' : 'always'}>
          {!secretSent.length && <CopyAction />}
          {node.id != null && !secretSent.length && <ActionBarPrimitive.Edit className="ask-act" aria-label="改写" title="改写"><Icon name="pencil" /></ActionBarPrimitive.Edit>}
        </ActionBarPrimitive.Root>
      </div>
    </MessagePrimitive.Root>
  </>;
}

/** 改写：这一句原地变成输入框，发出后是它的兄弟分支，原来那条用 ‹ › 还能切回去 */
function EditSaid() {
  const node = useNode();
  if (!node) return null;
  return <MessagePrimitive.Root className="ask-said is-editing">
    <SaidFiles parts={node.parts} />
    <ComposerPrimitive.Root className="ask-edit">
      <ComposerPrimitive.Input className="ask-edit-input" autoFocus aria-label="改写这一句" maxRows={12} />
      <div className="ask-edit-acts">
        <ComposerPrimitive.Cancel className="ask-pill">取消</ComposerPrimitive.Cancel>
        <ComposerPrimitive.Send className="ask-pill is-primary">发送</ComposerPrimitive.Send>
      </div>
    </ComposerPrimitive.Root>
  </MessagePrimitive.Root>;
}

const MESSAGE_COMPONENTS = {UserMessage: Said, AssistantMessage: Answer, UserEditComposer: EditSaid};

// ---------- 输入栏 ----------

// 每段对话各留一份没发出去的字（照 ChatGPT / Claude 的对话页）：换到别的对话再回来、刷新页面，打了一半的话还在。
// 只记在这台浏览器里，发出去或删空就清掉；最多留最近 DRAFT_MAX 段，太旧的自然挤掉。
const DRAFTS_KEY = 'hk.ask.drafts';
const DRAFT_MAX = 20;
const draftKeyOf = (id: number | null) => (id == null ? 'new' : `t${id}`);
function readDrafts(): Array<[string, string]> {
  try {
    const list = JSON.parse(localStorage.getItem(DRAFTS_KEY) || '[]');
    return Array.isArray(list) ? list.filter((x): x is [string, string] => Array.isArray(x) && typeof x[0] === 'string' && typeof x[1] === 'string') : [];
  } catch { return []; }
}
function loadDraft(key: string): string {
  return readDrafts().find(([k]) => k === key)?.[1] ?? '';
}
function saveDraft(key: string, text: string) {
  const rest = readDrafts().filter(([k]) => k !== key);
  const next = text.trim() ? [[key, text] as [string, string], ...rest].slice(0, DRAFT_MAX) : rest;
  try {
    if (next.length) localStorage.setItem(DRAFTS_KEY, JSON.stringify(next));
    else localStorage.removeItem(DRAFTS_KEY);
  } catch { /* 无痕窗口或存满了：记不住就算了 */ }
}

function getSpeechCtor(): (new () => any) | null {
  if (typeof window === 'undefined') return null;
  return (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition || null;
}

function VoiceButton({onDictate, disabled}: {onDictate: (chunk: string) => void; disabled?: boolean}) {
  const {toast} = useShared();
  const ctor = useMemo(getSpeechCtor, []);
  const [listening, setListening] = useState(false);
  const recRef = useRef<any>(null);
  useEffect(() => () => { try { recRef.current?.abort?.(); } catch { /* ignore */ } }, []);
  if (!ctor) return null;
  const toggle = () => {
    if (listening) {
      try { recRef.current?.stop?.(); } catch { /* ignore */ }
      setListening(false);
      return;
    }
    try {
      const rec = new ctor();
      rec.lang = 'zh-CN';
      rec.continuous = false;
      rec.interimResults = false;
      rec.onresult = (ev: any) => {
        const transcript = Array.from(ev?.results || []).map((r: any) => r?.[0]?.transcript || '').join('').trim();
        if (transcript) onDictate(transcript);
      };
      rec.onerror = (ev: any) => {
        setListening(false);
        if (ev?.error && ev.error !== 'aborted' && ev.error !== 'no-speech') toast('语音没听清，可以再点一下说', 'error');
      };
      rec.onend = () => setListening(false);
      recRef.current = rec;
      setListening(true);
      rec.start();
    } catch {
      setListening(false);
      toast('浏览器没允许麦克风权限', 'error');
    }
  };
  return <button type="button" className={`ask-tool${listening ? ' is-listening' : ''}`} disabled={disabled}
    aria-label={listening ? '停止语音输入' : '语音输入'} title={listening ? '正在听你说，再点一下结束' : '语音输入'} onClick={toggle}>
    <Icon name="mic" />
  </button>;
}

function Composer({snap, touch}: {snap: AskSnapshot; touch: boolean}) {
  const {store, toast, registerComposerFill} = useShared();
  const aui = useAui();
  const [secretOpen, setSecretOpen] = useState(false);
  const attachments = useAuiState(s => s.composer.attachments);
  const text = useAuiState(s => s.composer.text);
  const uploading = attachments.some(a => a.status.type === 'running');
  const broken = attachments.some(a => a.status.type === 'incomplete');
  const blocked = uploading || broken;
  const running = snap.active.running;
  const hasCarriedFiles = snap.draftFiles.length > 0;
  const draftKey = draftKeyOf(snap.active.id);
  useEffect(() => {
    registerComposerFill((nextText: string) => {
      aui.composer().setText(nextText);
      requestAnimationFrame(() => {
        const ta = document.querySelector<HTMLTextAreaElement>('.ask-input');
        if (ta) { ta.focus(); ta.setSelectionRange(ta.value.length, ta.value.length); }
      });
    });
    return () => registerComposerFill(null);
  }, [aui, registerComposerFill]);
  // 从台面气泡带进来的字：这段对话的输入框挂上来时拿走，放进输入框
  useEffect(() => {
    if (snap.draft == null) return;
    const carried = store.takeDraft();
    if (carried) aui.composer().setText(carried);
  }, [snap.draft, aui, store]);
  // 这段对话上次没发出去的字：输入框挂上来时放回去（气泡带了字过来就以带来的为准）
  useEffect(() => {
    if (snap.draft != null || aui.composer().getState().text) return;
    const saved = loadDraft(draftKey);
    if (saved) aui.composer().setText(saved);
    // 只在挂上来时放一次：之后的改动由下面那个记下来
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  // 字一变就记下；挂上来那一刻的空框不算（不然会先把要放回去的那份清掉）
  const lastSaved = useRef(text);
  useEffect(() => {
    if (text === lastSaved.current) return;
    lastSaved.current = text;
    saveDraft(draftKey, text);
  }, [text, draftKey]);
  const sendCarriedOnly = () => {
    if (blocked || running || !hasCarriedFiles) return;
    const curText = aui.composer().getState().text.trim();
    aui.composer().setText('');
    store.send(curText, []);
  };
  // 她还在答的时候再说一句 = 插话（旧整页对话的做法，用户 2026-11-14 定的）：插进这一轮，不另开一轮、也不打断。
  // 原件在一轮进行中不接回车，这里自己接
  const steer = () => {
    const said = text.trim();
    if (!said) return;
    if (attachments.length || hasCarriedFiles) { toast('请等当前回复完成后再发送附件'); return; }
    aui.composer().setText('');
    void store.steer(said).then(ok => { if (!ok && !aui.composer().getState().text) aui.composer().setText(said); });   // 没插进去：把话还回输入框
  };
  const onKeyDown = (e: React.KeyboardEvent) => {
    // 和台面气泡对齐：回答中 Esc 停下这一轮（不靠原件 cancelOnEscape，免得把正在打的插话清掉）
    if (e.key === 'Escape' && running) {
      e.preventDefault();
      e.stopPropagation();
      void store.stop();
      return;
    }
    if (e.key !== 'Enter' || e.shiftKey || isImeEnter(e)) return;
    if (running) {
      if (touch) return;   // 触屏上回车是换行，插话点右边的发送键
      e.preventDefault();
      steer();
      return;
    }
    if (!blocked && hasCarriedFiles && !text.trim() && !attachments.length) {
      e.preventDefault();
      sendCarriedOnly();
      return;
    }
    // 没传完就按了回车：不发，说一声。原件自己会排队等上传，但那样这句话会悬在半空看不出在干嘛
    if (!blocked) return;
    e.preventDefault();
    toast(uploading ? '附件还在上传，稍等一下' : '有附件没传上，先移除它');
  };
  return <>
    <ComposerPrimitive.Root className="ask-composer">
      {snap.away && <p className="ask-away" role="status">{snap.away}</p>}
      {snap.topic && <p className="ask-topic">
        <span title="携带当前页面上下文">在看：{snap.topic.label}</span>
        <button type="button" className="ask-topic-x" aria-label={`不带「${snap.topic.label}」`} title="去掉" onClick={() => store.setTopic(null)}><Icon name="close" /></button>
      </p>}
      {(attachments.length > 0 || hasCarriedFiles) && <div className="ask-tray" aria-live="polite">
        {snap.draftFiles.map(f => <div key={f.id} className={`ask-draft${f.kind === 'image' ? ' is-image' : ''}`}>
          {f.kind === 'image' ? <img src={fileUrl(f.id)} alt="" /> : <Icon name="file" />}
          <span className="ask-draft-name" title={f.name}>{f.name}</span>
          <button type="button" className="ask-draft-x" aria-label={`移除 ${f.name}`} onClick={() => store.removeDraftFile(f.id)}><Icon name="close" /></button>
        </div>)}
        <ComposerPrimitive.Attachments components={{Attachment: DraftAttachment}} />
      </div>}
      <ComposerPrimitive.Input className="ask-input" rows={1} maxRows={10} placeholder={running ? '插一句' : '说点什么…'} aria-label="输入消息"
        cancelOnEscape={false} autoFocus={!touch} unstable_focusOnRunStart={!touch} unstable_insertNewlineOnTouchEnter onKeyDown={onKeyDown} />
      <div className="ask-composer-row">
        <ComposerPrimitive.AddAttachment className="ask-tool" aria-label="添加图片或文件" title="添加图片或文件" multiple><Icon name="clip" /></ComposerPrimitive.AddAttachment>
        <button type="button" className="ask-tool ask-secret-btn" disabled={running || blocked}
          aria-label="安全递交密码或密钥" title="安全递交密码 / 密钥（明文不进对话，默认用完即焚）"
          onClick={() => setSecretOpen(true)}>
          <Icon name="lock" />
        </button>
        <ModelPicker snap={snap} />
        <EffortPicker effort={snap.effort} />
        <span className="ask-grow" />
        <VoiceButton disabled={blocked} onDictate={chunk => {
          const cur = aui.composer().getState().text;
          aui.composer().setText(cur ? `${cur}${/\s$/.test(cur) ? '' : ' '}${chunk}` : chunk);
        }} />
        {running
          ? <>
            {text.trim() && <button type="button" className="ask-send" aria-label="补充一句" title="补充进当前回复（回车）" onClick={steer}><Icon name="send" /></button>}
            <ComposerPrimitive.Cancel className="ask-stop" aria-label="停下这一轮" title="停下这一轮（Esc）"><Icon name="stop" /><span>停止</span></ComposerPrimitive.Cancel>
          </>
          : (hasCarriedFiles && !text.trim() && !attachments.length)
            ? <button type="button" className="ask-send" aria-label="发送" title="发送附件" disabled={blocked || undefined} onClick={sendCarriedOnly}><Icon name="send" /></button>
            : <ComposerPrimitive.Send className="ask-send" aria-label="发送" title="发送（回车；Shift+回车换行）" disabled={blocked || undefined}><Icon name="send" /></ComposerPrimitive.Send>}
      </div>
      <div className="ask-drop-hint" aria-hidden="true">松手，加进这句话里</div>
    </ComposerPrimitive.Root>
    <SecretModal
      open={secretOpen}
      onClose={() => setSecretOpen(false)}
      disabled={running || blocked}
      onSubmit={opts => store.sendSecret(opts)}
    />
  </>;
}

type SideState = {side: HerSide | null; failed: boolean; refreshing: boolean; refresh: () => void};

function useHerSide(threadId: number | null, headId: number | null, running: boolean, enabled: boolean): SideState {
  const [side, setSide] = useState<HerSide | null>(null);
  const [failed, setFailed] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [nonce, setNonce] = useState(0);
  const hasLiveTaskRef = useRef(false);
  const refresh = useCallback(() => setNonce(n => n + 1), []);

  useEffect(() => {
    if (!enabled || running) return undefined;
    const ac = new AbortController();
    let timer = 0;
    const load = async (manual = false) => {
      if (manual) setRefreshing(true);
      try {
        const s = await chatApi.side(threadId, ac.signal, headId);
        if (ac.signal.aborted) return;
        const tasks = Array.isArray(s?.tasks) ? s.tasks : [];
        hasLiveTaskRef.current = tasks.some(t => t.phase === 'running' || t.phase === 'queued');
        setSide({
          topics: s?.topics ?? [],
          outline: s?.outline ?? [],
          memories: s?.memories ?? [],
          remembers: s?.remembers ?? [],
          remembers_total: s?.remembers_total ?? (s?.remembers?.length || 0),
          her: s?.her ?? {online: false, ever: false, last_seen_at: null, busy: false, line: ''},
          made: s?.made ?? [],
          tasks,
          tasks_sampled_at: s?.tasks_sampled_at || '',
        });
        setFailed(false);
      } catch (e: any) {
        if (e?.name !== 'AbortError') setFailed(true);
      } finally {
        if (!ac.signal.aborted && manual) setRefreshing(false);
      }
    };
    const schedule = () => {
      window.clearTimeout(timer);
      timer = window.setTimeout(() => {
        if (typeof document !== 'undefined' && document.hidden) { schedule(); return; }
        void load(false).finally(() => { if (!ac.signal.aborted) schedule(); });
      }, hasLiveTaskRef.current ? 8000 : 60000);
    };
    void load(nonce > 0).finally(() => { if (!ac.signal.aborted) schedule(); });
    const onVis = () => { if (!document.hidden) void load(false); };
    if (typeof document !== 'undefined') document.addEventListener('visibilitychange', onVis);
    return () => {
      ac.abort();
      window.clearTimeout(timer);
      if (typeof document !== 'undefined') document.removeEventListener('visibilitychange', onVis);
    };
  }, [threadId, headId, running, enabled, nonce]);

  return {side, failed, refreshing, refresh};
}

/** 说话栏只留还在跑、卡住、或要你处理的。已上线、已完成、转存完成不占输入框，刷新也不会再冒出来。 */
function composerTasks(tasks: BackgroundTask[]): BackgroundTask[] {
  return tasks.filter(t => t.phase !== 'done');
}

function summarizeTasks(tasks: BackgroundTask[]): string {
  const nRun = tasks.filter(t => t.phase === 'running' || t.phase === 'queued').length;
  const nBad = tasks.filter(t => t.phase === 'stalled' || t.phase === 'failed').length;
  const nWait = tasks.filter(t => t.phase === 'waiting').length;
  const parts: string[] = [];
  if (nRun) parts.push(`${nRun} 进行中`);
  if (nBad) parts.push(`${nBad} 停滞/失败`);
  if (nWait) parts.push(`${nWait} 待处理`);
  return parts.join(' · ') || `共 ${tasks.length} 项`;
}

export function LiveTasksBar({tasks, sampledAt, refreshing, onRefresh}: {
  tasks: BackgroundTask[];
  sampledAt?: string;
  refreshing: boolean;
  onRefresh: () => void;
}) {
  const {host} = useShared();
  const [open, setOpen] = useState(false);
  const live = composerTasks(tasks);
  if (!live.length) return null;
  const primary = live[0];
  const pct = primary.progress != null ? Math.max(2, Math.min(100, Math.round(primary.progress * 100))) : null;
  const sampledAge = sampledAt ? agoText(sampledAt) : '';
  return <section className={`ask-tasks${open ? ' is-open' : ''}`} aria-label="后台任务进度">
    <div className="ask-tasks-bar">
      <button type="button" className="ask-tasks-toggle" aria-expanded={open} onClick={() => setOpen(v => !v)}>
        <span className="ask-task-dot" data-phase={primary.phase} aria-hidden="true" />
        <span className="ask-tasks-main">
          {open ? <>
            <span className="ask-tasks-name">后台任务</span>
            <span className="ask-tasks-sep" aria-hidden="true">·</span>
            <span className="ask-tasks-state">{summarizeTasks(live)}</span>
          </> : <>
            <span className="ask-tasks-name">{primary.title}</span>
            <span className="ask-tasks-sep" aria-hidden="true">·</span>
            <span className="ask-tasks-state" data-phase={primary.phase}>{primary.status_text}</span>
            {primary.age_label && <span className="ask-tasks-age">{primary.age_label}</span>}
          </>}
        </span>
        {!open && live.length > 1 && <span className="ask-tasks-count">{live.length} 项</span>}
        <span className={`ask-tasks-chev ask-chev${open ? ' is-open' : ''}`} aria-hidden="true"><Icon name="right" /></span>
      </button>
      <button type="button" className={`ask-tasks-btn${refreshing ? ' is-spin' : ''}`} aria-label="刷新后台进度" title="立刻查看最新进度"
        onClick={onRefresh}><Icon name="refresh" /></button>
    </div>
    {!open && pct != null && <div className="ask-task-track" aria-hidden="true">
      <div className="ask-task-fill" data-phase={primary.phase} style={{width: `${pct}%`}} />
    </div>}
    {open && <>
      <div className="ask-tasks-list">
        {live.map(t => {
          const rowPct = t.progress != null ? Math.max(2, Math.min(100, Math.round(t.progress * 100))) : null;
          const canDecide = Boolean(t.deliverable_id && (t.phase === 'waiting' || t.phase === 'failed') && host.openDecide);
          return <div key={t.id} className="ask-task-row">
            <div className="ask-task-top">
              <span className="ask-task-dot" data-phase={t.phase} aria-hidden="true" />
              <span className="ask-task-title" title={t.title}>{t.title}</span>
              {t.here && <span className="ask-task-tag is-here">本话题</span>}
              <span className="ask-task-tag">{t.kind_label}</span>
              {t.age_label && <span className="ask-tasks-age">{t.age_label}</span>}
            </div>
            <div className="ask-task-sub">
              <span className="ask-tasks-state" data-phase={t.phase}>{t.status_text}</span>
              {t.detail && <span>{t.detail}</span>}
              {canDecide && <button type="button" className="ask-link" onClick={() => host.openDecide?.()}>去处理 ›</button>}
            </div>
            {rowPct != null && <div className="ask-task-track" aria-hidden="true">
              <div className="ask-task-fill" data-phase={t.phase} style={{width: `${rowPct}%`}} />
            </div>}
          </div>;
        })}
      </div>
      <div className="ask-tasks-foot">
        <span>{live.some(t => t.phase === 'running' || t.phase === 'queued') ? '每 8 秒自动核对' : '当前无运行中任务'}</span>
        <span>{sampledAge ? `${sampledAge}核对` : ''}</span>
      </div>
    </>}
  </section>;
}

// ---------- 一段对话 ----------

function Conversation({snap, narrow, touch, onOpenDrawer, onOpenHer, herDrawerOpen, sideState}: {
  snap: AskSnapshot; narrow: boolean; touch: boolean; onOpenDrawer: () => void; onOpenHer?: () => void; herDrawerOpen?: boolean; sideState: SideState;
}) {
  const {store, toast} = useShared();
  const {active} = snap;
  const uploads = useRef(new Map<string, UploadedFile>()).current;
  const attachmentAdapter = useMemo(() => makeAttachments(uploads, toast), [uploads, toast]);
  const repository = useMemo<ExportedMessageRepository>(() => ({
    headId: active.headKey,
    messages: active.nodes.map(node => ({parentId: node.parentKey, message: toThreadMessage(node)})),
  }), [active.nodes, active.headKey]);

  const runtime = useExternalStoreRuntime({
    messageRepository: repository,
    isRunning: active.running,
    // 分支切换由原件发起：它把切完后看到的这条路交回来，这里只记下每一层选了谁
    setMessages: (messages: readonly ThreadMessage[]) => store.pickPath(messages.map(m => m.id)),
    onNew: async (message) => {
      const files = (message.attachments || []).flatMap(a => { const f = uploads.get(a.id); uploads.delete(a.id); return f ? [f] : []; });
      store.send(appendText(message), files);
    },
    onEdit: async (message) => { if (message.sourceId) store.edit(message.sourceId, appendText(message)); },
    onReload: async (_parentId, config) => { if (config.sourceId) store.regenerate(config.sourceId); },
    onCancel: async () => store.stop(),
    adapters: {attachments: attachmentAdapter},
  });

  const empty = !active.nodes.length;
  const activePinned = snap.pinned.find(t => t.id === active.id);
  const title = activePinned?.title || snap.threads.find(t => t.id === active.id)?.title || '新话题';
  const isMain = activePinned?.pin === 'main';
  return <AssistantRuntimeProvider runtime={runtime}>
    <AttachErrors toast={toast} />
    <ComposerPrimitive.AttachmentDropzone className="ask-main" data-empty={empty && !active.loading && !active.error ? '1' : undefined}>
      {narrow && <header className="ask-bar">
        <button type="button" className="ask-tool" aria-label="对话列表" onClick={onOpenDrawer}><Icon name="list" /></button>
        <span className="ask-bar-title">{title}</span>
        <div className="ask-bar-acts">
          <button type="button" className="ask-tool" aria-label="新开话题" title="新开话题" onClick={() => store.open(null)}><Icon name="plus" /></button>
          {onOpenHer && <button type="button" className="ask-tool" aria-label="打开上下文面板" title="上下文"
            aria-expanded={Boolean(herDrawerOpen)} onClick={onOpenHer}><Icon name="panel" /></button>}
        </div>
      </header>}
      {empty ? <div className="ask-blank">
        {active.error
          ? <p className="ask-error" role="alert"><span>这段对话没取到：{active.error}</span><button type="button" className="ask-link" onClick={() => store.refresh()}>重试</button></p>
          : active.loading ? <p className="ask-note" role="status">正在取这段对话…</p>
            : <>
              <h1 className="ask-hello">{isMain ? '助手在这儿呢' : '想聊点什么？'}</h1>
              <p className="ask-hello-hint">{isMain ? '什么都可以跟她说，这一段会一直留着' : '单开一段新话题；回车发送，Esc 停止'}</p>
            </>}
      </div> : <ThreadPrimitive.Root className="ask-thread">
        <ThreadPrimitive.Viewport className="ask-viewport">
          <div className="ask-col">
            {active.hasMore && <button type="button" className="ask-earlier" disabled={active.loadingEarlier}
              onClick={() => void store.loadEarlierMessages()}>
              {active.loadingEarlier ? '正在取更早的对话…' : '加载更早的对话'}
            </button>}
            <ThreadPrimitive.Messages components={MESSAGE_COMPONENTS} />
          </div>
        </ThreadPrimitive.Viewport>
        <ThreadPrimitive.ScrollToBottom className="ask-latest" aria-label="回到最新"><Icon name="arrowDown" /></ThreadPrimitive.ScrollToBottom>
      </ThreadPrimitive.Root>}
      <div className="ask-foot">
        <LiveTasksBar tasks={sideState.side?.tasks ?? []} sampledAt={sideState.side?.tasks_sampled_at}
          refreshing={sideState.refreshing} onRefresh={sideState.refresh} />
        <Composer snap={snap} touch={touch} />
      </div>
    </ComposerPrimitive.AttachmentDropzone>
  </AssistantRuntimeProvider>;
}

/** 没进到上传那一步就被拦下的附件（类型不对之类）不会出现在托盘里，用提示说一声 */
function AttachErrors({toast}: {toast: Toast}) {
  useAuiEvent('composer.attachmentAddError', (e) => {
    if (e.attachmentId) return;   // 已经在托盘里标出来了
    toast(e.reason === 'adapter-error' ? `没加上：${e.message}` : '这种文件发不了（可以发图片、PDF、Word、文本）', 'error');
  });
  return null;
}

// ---------- 会话列表 ----------

const dayStart = (d = new Date()) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
function groupThreads(list: ThreadInfo[]) {
  const today = dayStart();
  const groups: {label: string; threads: ThreadInfo[]}[] = [{label: '今天', threads: []}, {label: '昨天', threads: []}, {label: '更早', threads: []}];
  for (const t of list) {
    const at = t.updated_at ? dayStart(new Date(t.updated_at)) : NaN;
    groups[!Number.isFinite(at) ? 2 : at >= today ? 0 : at >= today - 86400000 ? 1 : 2].threads.push(t);
  }
  return groups.filter(g => g.threads.length);
}
const threadName = (t: ThreadInfo) => t.title || t.preview || '新对话';

function ThreadRow({thread, active, onPicked}: {thread: ThreadInfo; active: boolean; onPicked?: () => void}) {
  const fixed = Boolean(thread.pin);   // 常驻对话（计划阶段 2.5）：不改名、不归档
  const {store} = useShared();
  const [renaming, setRenaming] = useState(false);
  const skipBlur = useRef(false);
  if (renaming) {
    const commit = (value: string) => { setRenaming(false); void store.rename(thread.id, value); };
    return <div className="ask-row is-renaming">
      <input className="ask-row-input" type="text" maxLength={80} defaultValue={thread.title || ''} autoFocus aria-label="这段对话的名字" placeholder="留空就自动起名"
        onFocus={e => e.currentTarget.select()}
        onKeyDown={e => {
          if (e.key === 'Enter' && !isImeEnter(e)) { e.preventDefault(); skipBlur.current = true; commit(e.currentTarget.value); }
          else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); skipBlur.current = true; setRenaming(false); }
        }}
        onBlur={e => { if (skipBlur.current) { skipBlur.current = false; return; } commit(e.currentTarget.value); }} />
    </div>;
  }
  return <div className={`ask-row${active ? ' is-active' : ''}${thread.pin === 'main' ? ' is-main-pin' : ''}`} data-pin={thread.pin || undefined}>
    <button type="button" className="ask-row-main" aria-current={active ? 'true' : undefined} title={threadName(thread)}
      onClick={() => { store.open(thread.id); onPicked?.(); }}>
      <span className="ask-row-title">
        {thread.unread && !active && <span className="ask-row-dot" title="有新消息" />}
        {thread.pin === 'main' && <Icon name="spark" />}
        {threadName(thread)}
      </span>
      {thread.hit && <span className="ask-row-hit">{thread.hit}</span>}
    </button>
    {!fixed && <span className="ask-row-acts">
      {!thread.archived && <button type="button" className="ask-row-act" aria-label={`改名：${threadName(thread)}`} title="改名" onClick={() => setRenaming(true)}><Icon name="pencil" /></button>}
      <button type="button" className="ask-row-act" aria-label={`${thread.archived ? '找回' : '归档'}：${threadName(thread)}`} title={thread.archived ? '找回' : '归档'}
        onClick={() => void store.setArchived(thread.id, !thread.archived)}><Icon name={thread.archived ? 'unarchive' : 'archive'} /></button>
    </span>}
  </div>;
}

function Sidebar({snap, onPicked}: {snap: AskSnapshot; onPicked?: () => void}) {
  const {store} = useShared();
  const [text, setText] = useState(snap.query);
  const groups = useMemo(() => groupThreads(snap.threads), [snap.threads]);
  const activeId = snap.active.id;
  const fresh = activeId == null && !snap.active.nodes.length;
  return <nav className="ask-threads" aria-label="对话列表">
    {snap.pinned.length > 0 && !snap.query && <section className="ask-group is-pinned" aria-label="主对话">
      {snap.pinned.map(t => <ThreadRow key={t.id} thread={t} active={t.id === activeId} onPicked={onPicked} />)}
    </section>}
    <button type="button" className={`ask-new${fresh ? ' is-active' : ''}`} onClick={() => { store.open(null); onPicked?.(); }}>
      <Icon name="plus" /><span>{snap.pinned.length > 0 ? '新开话题' : '新对话'}</span>
    </button>
    <label className="ask-search">
      <Icon name="search" />
      <input type="search" value={text} placeholder="搜索" aria-label="搜索对话" enterKeyHint="search" autoComplete="off"
        onChange={e => { setText(e.target.value); store.search(e.target.value); }} />
    </label>
    {groups.map(g => <section key={g.label} className="ask-group" aria-label={g.label}>
      <h2 className="ask-group-label">{g.label}</h2>
      {g.threads.map(t => <ThreadRow key={t.id} thread={t} active={t.id === activeId} onPicked={onPicked} />)}
    </section>)}
    {!groups.length && (snap.query || !snap.pinned.length) && <p className="ask-threads-note" role="status">
      {snap.threadsState === 'loading' || snap.searching ? '正在找…' : snap.threadsState === 'failed'
        ? <>没取到 <button type="button" className="ask-link" onClick={() => store.refresh()}>重试</button></>
        : snap.query ? '没找到' : '还没有其他话题'}
    </p>}
    {snap.more && <button type="button" className="ask-more" onClick={() => void store.loadMore()}>再多看一些</button>}
    {!snap.query && <button type="button" className="ask-more" aria-expanded={snap.archived != null}
      onClick={() => (snap.archived ? store.hideArchived() : void store.loadArchived())}>已归档</button>}
    {snap.archived && <section className="ask-group" aria-label="已归档">
      {snap.archived.map(t => <ThreadRow key={t.id} thread={t} active={t.id === activeId} onPicked={onPicked} />)}
      {!snap.archived.length && <p className="ask-threads-note">没有归档的对话</p>}
    </section>}
  </nav>;
}

// ---------- 浮层：都用原生 dialog。Esc、焦点圈定、点外面关由浏览器管；壳的「回到上一层」见到开着的 dialog 也会先让它关 ----------

function Modal({open, onClose, className, label, children}: {open: boolean; onClose: () => void; className: string; label: string; children: ReactNode}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dlg = ref.current;
    if (!dlg) return;
    if (open && !dlg.open) dlg.showModal();
    else if (!open && dlg.open) dlg.close();
  }, [open]);
  return <dialog ref={ref} className={className} aria-label={label} onClose={onClose}
    onClick={e => { if (e.target === e.currentTarget) onClose(); }}>
    {open && children}
  </dialog>;
}

// 「她这边」出了没料到的错：只收起这一栏，对话照常（2026-11-16 测试夹具回了空对象，整页跟着没了）
class SideFence extends Component<{children: ReactNode}, {broken: boolean}> {
  state = {broken: false};
  static getDerivedStateFromError() { return {broken: true}; }
  componentDidCatch(error: unknown) { console.error('[ask] 画「她这边」时出错', error); }
  render() { return this.state.broken ? null : this.props.children; }
}

// 画消息时出了没料到的错：只把中间这一栏换成一句话，列表还在，能换一段对话或重画，不让整页变白
class Fence extends Component<{children: ReactNode}, {broken: boolean}> {
  state = {broken: false};
  static getDerivedStateFromError() { return {broken: true}; }
  componentDidCatch(error: unknown) { console.error('[ask] 画这段对话时出错', error); }
  render() {
    if (!this.state.broken) return this.props.children;
    return <div className="ask-main"><div className="ask-blank">
      <p className="ask-error" role="alert"><span>这段对话没画出来</span>
        <button type="button" className="ask-link" onClick={() => this.setState({broken: false})}>再试一次</button></p>
    </div></div>;
  }
}

// ---------- 「她这边」（计划阶段 2.6；用户 11-16 在两版里选了「A 右侧面板」，年轮 ） ----------
// 照 Grok Bot 的右边一栏：这段对话带着的页面、她挂着的事、她的电脑、她做过的东西。可收起，记住开关（只记在这台浏览器里）。
// 字浮在壁纸上，没有底和框（样板 4）；右边压一层很淡的暗纱让字看得清。

const SIDE_KEY = 'hk.ask.her-side';
const readSideOpen = () => { try { return localStorage.getItem(SIDE_KEY) !== '0'; } catch { return true; } };
const writeSideOpen = (open: boolean) => { try { localStorage.setItem(SIDE_KEY, open ? '1' : '0'); } catch { /* 无痕窗口：不记 */ } };
const WEEK = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];
const hm = (d: Date) => `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
/** 回看时间：今天 20:00 / 明天 08:30 / 周六 20:00 / 11-28 20:00 */
function whenText(iso: string) {
  const d = new Date(iso);
  if (!Number.isFinite(d.getTime())) return '';
  const days = Math.round((dayStart(d) - dayStart()) / 86400000);
  if (days < 0) return '到点了';
  if (days === 0) return `今天 ${hm(d)}`;
  if (days === 1) return `明天 ${hm(d)}`;
  if (days < 7) return `${WEEK[d.getDay()]} ${hm(d)}`;
  return `${d.getMonth() + 1}-${String(d.getDate()).padStart(2, '0')} ${hm(d)}`;
}
/** 做过的东西的日子：今天 / 昨天 / 11-14 */
function dayText(iso: string) {
  const d = new Date(iso);
  if (!Number.isFinite(d.getTime())) return '';
  const days = Math.round((dayStart() - dayStart(d)) / 86400000);
  return days <= 0 ? '今天' : days === 1 ? '昨天' : `${d.getMonth() + 1}-${String(d.getDate()).padStart(2, '0')}`;
}
function agoText(iso: string) {
  const s = (Date.now() - Date.parse(iso)) / 1000;
  return !Number.isFinite(s) ? '' : s < 90 ? '刚刚' : s < 3600 ? `${Math.round(s / 60)} 分钟前` : `${Math.round(s / 3600)} 小时前`;
}
function screenText(sc: HerScreen | null) {
  if (!sc) return '正在检查远程主机…';
  if (!sc.configured) return '远程屏幕尚未配置';
  if (!sc.reachable) return '远程主机连不上';
  if (!sc.running) return '屏幕没开';
  return sc.lease?.holder === 'human' ? '正在接管远程主机' : '屏幕开着';
}

function HerSidePanel({sideState, onClose, inDrawer}: {sideState: SideState; onClose: () => void; inDrawer?: boolean}) {
  const {host, store} = useShared();
  const {side, failed} = sideState;
  const [screen, setScreen] = useState<HerScreen | null>(null);
  const [thumb, setThumb] = useState('');
  // 她的电脑：状态和缩略图另取，连不上不拖累上面几样；两分钟看一眼
  useEffect(() => {
    const ac = new AbortController();
    const load = async () => {
      try {
        const sc = await chatApi.screen(ac.signal);
        setScreen(sc);
        if (sc.reachable && sc.running && sc.lease?.holder !== 'human') {
          const th = await chatApi.screenThumb(ac.signal).catch(() => null);
          setThumb(th?.data_url || '');
        } else setThumb('');
      } catch (e: any) { if (e?.name !== 'AbortError') setScreen({configured: true, reachable: false, sampled_at: new Date().toISOString()}); }
    };
    void load();
    const t = setInterval(load, 120000);
    return () => { ac.abort(); clearInterval(t); };
  }, []);
  const her = side?.her;
  const herState = !her ? '' : her.online ? (her.busy ? '在忙' : '空着') : (her.line ? '不在线' : '');
  const tasks = side?.tasks ?? [];
  return <aside className="ask-her" aria-label="上下文">
    <header className="ask-her-top">
      <h2 className="ask-her-title">上下文</h2>
      <button type="button" className="ask-tool" aria-label={inDrawer ? '关闭上下文面板' : '收起上下文面板'}
        title={inDrawer ? '关闭' : '收起'} onClick={onClose}><Icon name={inDrawer ? 'close' : 'panel'} /></button>
    </header>
    {failed && !side && <p className="ask-her-note" role="status">这一栏没取到，过一会儿自己再试</p>}
    {side && side.topics.length > 0 && <section className="ask-her-sec" aria-label="这段对话带着">
      <h3 className="ask-her-h">这段对话带着</h3>
      {side.topics.map(t => <p key={t.label} className="ask-her-topic">{t.label}</p>)}
    </section>}
    {tasks.length > 0 && <section className="ask-her-sec" aria-label="后台动态">
      <h3 className="ask-her-h">后台动态</h3>
      {tasks.map(t => {
        const pct = t.progress != null ? Math.max(2, Math.min(100, Math.round(t.progress * 100))) : null;
        return <div key={t.id} className="ask-her-task" title={t.detail ? `${t.title} · ${t.detail}` : t.title}>
          <div className="ask-her-task-top">
            <span className="ask-task-dot" data-phase={t.phase} aria-hidden="true" />
            <span className="ask-her-name">{t.title}</span>
            {t.age_label && <span className="ask-her-meta">{t.age_label}</span>}
          </div>
          <div className="ask-her-task-sub">
            <span className="ask-tasks-state" data-phase={t.phase}>{t.status_text}</span>
            {t.detail && <> · {t.detail}</>}
          </div>
          {pct != null && <div className="ask-task-track" aria-hidden="true">
            <div className="ask-task-fill" data-phase={t.phase} style={{width: `${pct}%`}} />
          </div>}
        </div>;
      })}
    </section>}
    {side && side.outline && side.outline.length > 0 && <section className="ask-her-sec" aria-label="聊到哪了">
      <h3 className="ask-her-h">聊到哪了</h3>
      {side.outline.map(item => <button key={item.message_id} type="button" className="ask-her-row is-link" title={item.summary}
        onClick={() => {
          store.focusMessageId(item.message_id);
          if (inDrawer) onClose();
          requestAnimationFrame(() => {
            const el = document.querySelector<HTMLElement>(`.ask-viewport [data-msg-id="${item.message_id}"]`);
            if (el) {
              el.scrollIntoView({behavior: 'smooth', block: 'center'});
              el.classList.remove('is-anchor-hit');
              void el.offsetWidth;
              el.classList.add('is-anchor-hit');
            }
          });
        }}>
        <span className="ask-her-name">{item.summary}</span>
        <span className="ask-her-meta">{dayText(item.at)}</span>
      </button>)}
    </section>}
    {side && side.memories && side.memories.length > 0 && <section className="ask-her-sec" aria-label="相关记忆">
      <h3 className="ask-her-h">相关记忆</h3>
      {side.memories.map((m, i) => <div key={`${m.kind}-${i}`} className="ask-her-mem" title={m.text}>
        <span className="ask-her-mem-text">{m.text}</span>
        {m.meta && <span className="ask-her-meta">{m.meta}</span>}
      </div>)}
    </section>}
    {side && <section className="ask-her-sec" aria-label={side.memories && side.memories.length > 0 ? '挂在心上' : '相关记忆'}>
      <h3 className="ask-her-h">{side.memories && side.memories.length > 0 ? '挂在心上' : '相关记忆'}</h3>
      {side.remembers.length ? side.remembers.map(r => <div key={r.id} className={`ask-her-row${r.here ? ' is-here' : ''}`} title={r.title}>
        <span className="ask-her-name">{r.title}</span>
        <span className={`ask-her-meta${r.waiting_for && !r.next_look ? ' is-wait' : ''}`}>
          {r.next_look ? `${whenText(r.next_look)} 回来看` : r.waiting_for ? `等${r.waiting_for.slice(0, 10)}` : ''}
        </span>
      </div>) : <p className="ask-her-note">现在没挂着什么事</p>}
      {side.remembers_total > side.remembers.length && <p className="ask-her-note">还有 {side.remembers_total - side.remembers.length} 件</p>}
    </section>}
    <section className="ask-her-sec" aria-label="远程主机">
      <h3 className="ask-her-h">远程主机</h3>
      <button type="button" className="ask-her-screen" aria-label="前往远程屏幕" onClick={() => { if (inDrawer) onClose(); host.openScreen?.(); }}>
        {thumb ? <img src={thumb} alt="远程屏幕实时画面" /> : <span className="ask-her-screen-blank">{screenText(screen)}</span>}
      </button>
      <p className="ask-her-cap"><span>{[herState, thumb ? screenText(screen) : ''].filter(Boolean).join(' · ')}</span><span>{screen ? agoText(screen.sampled_at) : ''}</span></p>
    </section>
    {side && side.made.length > 0 && <section className="ask-her-sec" aria-label="最近动态">
      <h3 className="ask-her-h">最近动态</h3>
      {side.made.map(m => <button key={m.slug || m.file_id} type="button" className="ask-her-row is-link" title={m.name}
        onClick={() => {
          if (m.kind === 'page' && m.slug) { if (inDrawer) onClose(); host.openCreation?.(m.slug); }
          else if (m.file_id) { if (inDrawer) onClose(); window.open(fileUrl(m.file_id), '_blank', 'noopener'); }
        }}>
        <span className="ask-her-name">{m.name || '没起名的文件'}</span><span className="ask-her-meta">{dayText(m.at)}</span>
      </button>)}
    </section>}
  </aside>;
}

// ---------- 整页 ----------

function App({store, toast, host}: {store: AskStore; toast: Toast; host: AskHost}) {
  const snap = useSyncExternalStore(store.subscribe, store.getSnapshot);
  const narrow = useMedia('(max-width: 760px)');
  const touch = useMedia('(hover: none)');
  const [drawer, setDrawer] = useState<null | 'list' | 'her'>(null);
  const [image, setImage] = useState<{src: string; name: string} | null>(null);
  const showImage = useCallback((src: string, name: string) => setImage({src, name}), []);
  useEffect(() => { setImageOpener(showImage); return () => setImageOpener(null); }, [showImage]);
  const handleDeepLink = useCallback((href: string): boolean => {
    try {
      const u = new URL(href);
      if (u.protocol !== 'hakoniwa:') return false;
      const kind = u.hostname.toLowerCase();
      const seg = u.pathname.replace(/^\/+/, '').split('/')[0] || '';
      if (kind === 'creation' && seg) {
        host.openCreation?.(seg);
        return true;
      }
      if (kind === 'space' && seg) {
        const qp = u.searchParams;
        const workRaw = qp.get('work_id') || qp.get('workId');
        host.openPage?.({
          page: seg,
          ...(qp.get('date') ? {date: qp.get('date')!} : {}),
          ...(qp.get('slug') ? {slug: qp.get('slug')!, id: qp.get('slug')!} : {}),
          ...(qp.get('tab') ? {tab: qp.get('tab')!} : {}),
          ...(qp.get('track') ? {track: qp.get('track')!} : {}),
          ...(workRaw && Number(workRaw) > 0 ? {work_id: Number(workRaw)} : {}),
        });
        return true;
      }
    } catch { /* 非法链接忽略 */ }
    return false;
  }, [host]);
  useEffect(() => { setDeepLinkOpener(handleDeepLink); return () => setDeepLinkOpener(null); }, [handleDeepLink]);
  const composerFillRef = useRef<((text: string) => void) | null>(null);
  const fillComposer = useCallback((text: string) => { composerFillRef.current?.(text); }, []);
  const registerComposerFill = useCallback((fn: ((text: string) => void) | null) => { composerFillRef.current = fn; }, []);
  const shared = useMemo<Shared>(() => ({store, toast, touch, showImage, fillComposer, registerComposerFill, host}),
    [store, toast, touch, showImage, fillComposer, registerComposerFill, host]);
  useEffect(() => { if (!narrow) setDrawer(null); }, [narrow]);
  const sideOn = Boolean(host.herSide) && !narrow;
  const [sideOpen, setSideOpen] = useState(readSideOpen);
  const toggleSide = (open: boolean) => { setSideOpen(open); writeSideOpen(open); };
  const herOpen = sideOn && sideOpen;
  const activeHeadId = snap.active.headKey ? (snap.active.nodes.find(n => n.key === snap.active.headKey)?.id ?? null) : null;
  const sideState = useHerSide(snap.active.id, activeHeadId, snap.active.running, Boolean(host.herSide));
  return <SharedContext.Provider value={shared}>
    <div className={`ask${herOpen ? ' has-her' : ''}`}>
      {!narrow && <aside className="ask-side"><Sidebar snap={snap} /></aside>}
      <Fence key={snap.active.uid}><Conversation snap={snap} narrow={narrow} touch={touch} onOpenDrawer={() => setDrawer('list')}
        onOpenHer={host.herSide ? () => setDrawer('her') : undefined} herDrawerOpen={narrow && drawer === 'her'} sideState={sideState} /></Fence>
      {herOpen && <SideFence><HerSidePanel sideState={sideState} onClose={() => toggleSide(false)} /></SideFence>}
      {sideOn && !sideOpen && <button type="button" className="ask-tool ask-her-open" aria-label="打开上下文面板" title="上下文" onClick={() => toggleSide(true)}><Icon name="panel" /></button>}
      <Modal open={narrow && drawer === 'list'} onClose={() => setDrawer(d => (d === 'list' ? null : d))} className="ask-drawer" label="对话列表">
        <Sidebar snap={snap} onPicked={() => setDrawer(null)} />
      </Modal>
      {host.herSide && <Modal open={narrow && drawer === 'her'} onClose={() => setDrawer(d => (d === 'her' ? null : d))} className="ask-drawer is-right" label="上下文">
        <SideFence><HerSidePanel sideState={sideState} onClose={() => setDrawer(null)} inDrawer /></SideFence>
      </Modal>}
      <Modal open={image != null} onClose={() => setImage(null)} className="ask-lightbox" label={image?.name || '图片'}>
        {image && <>
          {/* 点图也退出：看图层上没有别的要点的（2026-11-16 用户嫌放大以后退不出去）。保存用「下载」，不跳走 */}
          <img src={image.src} alt={image.name} onClick={() => setImage(null)} />
          <button type="button" className="ask-lightbox-x" aria-label="关闭" onClick={() => setImage(null)}><Icon name="close" /></button>
          <a className="ask-lightbox-save" href={image.src} download>下载</a>
        </>}
      </Modal>
    </div>
  </SharedContext.Provider>;
}

/** 挂到 ask-view.js 给的容器里。toast 和几个回调由壳传进来（见 AskHost）。 */
export function mountAsk(host: HTMLElement, hooks: AskHost = {}) {
  const toast: Toast = hooks.toast ?? (() => {});
  const store = createAskStore({toast, onRunFinished: (parts) => hooks.onRunFinished?.(parts), pins: Boolean(hooks.pins)});
  const root = createRoot(host);
  root.render(<App store={store} toast={toast} host={hooks} />);
  store.start();
  return {
    refresh: () => store.refresh(),
    focus: () => host.querySelector<HTMLTextAreaElement>('.ask-input')?.focus({preventScroll: true}),
    isBusy: () => store.isBusy(),
    /** 打开旧对话里的一段（台面气泡认的那个根编号）；null = 开一段新的 */
    openRoot: async (rootId: number | null) => { if (rootId == null) store.open(null); else await store.openRoot(rootId); },
    openThread: (threadId: number) => { store.open(threadId); },
    /** 现在开着哪一段（新对话还没发话就是 null）：从这一页退回去时，气泡接着摆出同一段 */
    currentThread: () => store.getSnapshot().active.id,
    /** 把别处正在打的字和已上传附件放进输入框 */
    setDraft: (text: string) => store.setDraft(text),
    setDraftFiles: (files: UploadedFile[]) => store.setDraftFiles(files),
    /** 从别的页面带进来的那一页（输入框上的「在看：…」）；null 去掉 */
    setTopic: (topic: Topic | null) => store.setTopic(topic),
    dispose() { root.unmount(); store.dispose(); },
  };
}
