// 箱庭 · 新对话页（2026-11-15）。
// 设计约定：「我感觉我想要能够直接就代替ChatGPT的Chat模式的那种感觉」。这一页最初做成默认由云端模型直接回答，
// 他看过后当天说：「我觉得这个东西不能再做出来第二个大脑了」「它得有足够的智能」。所以这一页只和虹夏说话：
// 每一句都交给她，回复只有一种样子（等的时候是她说的那句和一行状态，答完是正文和她做过的步骤）；胶囊里选的是她用哪个模型。
// 骨架照 ChatGPT / Claude 的对话页：左边会话列表、中间一栏消息、底部输入；样子照箱庭新空间（字浮在壁纸上，不套卡片）。
// 贴底滚动、输入框、改写、分支切换、复制、附件这些用 assistant-ui 的原件，不自己再造；本文件只管把它们接到 /api/chat/*。
// 2026-11-15 晚接进顶部导航、替换旧的整页对话；旧页（chat.tsx / talk-view.js）11-16 删掉了（计划阶段 7.1），#/space/talk-old 进来就是这一页。
// 换之前补齐了旧页里他在用的：她在答时再说一句是插话；回复下面能打开她做的作品、去她写过的页面、撤销她做的事、看到有几件等他定。
// 和壳的往来（打开作品、切页、打开「等你定」、她答完后刷新别的页）都走 mountAsk 的入参回调，不用 window 上的自定义事件。
import { Component, createContext, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import type { ReactNode } from 'react';
import { createRoot } from 'react-dom/client';
import {
  ActionBarPrimitive, AssistantRuntimeProvider, AttachmentPrimitive, BranchPickerPrimitive, ComposerPrimitive,
  MessagePrimitive, ThreadPrimitive, fromThreadMessageLike, generateId, useAui, useAuiEvent, useAuiState, useExternalStoreRuntime,
} from '@assistant-ui/react';
import type { AppendMessage, AttachmentAdapter, ExportedMessageRepository, PendingAttachment, ThreadMessage } from '@assistant-ui/react';
import './ask.css';
import './ask-workbench.css';
import { ApiError, OFFLINE_WORDS, fileUrl, chatApi } from './ask-api';
import type { BackgroundReceipt, BackgroundTask, Effort, HerSide, Mark, Msg, OpItem, Part, SecretRequestPart, Step, TaskDeliverable, TaskThreadSummary, ThreadInfo, UploadedFile, WidgetPart } from './ask-api';
import { createAskStore, textOf } from './ask-store';
import type { AskSnapshot, AskStore, Node, Topic } from './ask-store';
import { Icon } from './ask-icons';
import { InlineWork, SavedWorks, WorkPane, type WorkHost } from './ask-work';
import { AwayDigest, useAwayDigest } from './ask-away';
import {
  ApprovalStrip, InteractDialog, PlaceMapCard, SecretModal, SecretRequestCard, SecretSentBadge, SuggestionsBar, WidgetCard,
  isApprovalCard, isPlaceMapCard, isSecretSentPart, isSuggestionsCard,
} from './ask-interact';
import {
  DuetTasksRail, TaskCapsuleBar, TaskCardInline, TaskReceiptInline, TaskThreadHeader, UnbackedPromiseNotice,
  isStopTaskPrompt, isTaskCardPart, isTaskReceiptPart, isUnbackedPromisePart, useChatTasks, useEventTasksMode,
  type ChatTasksState, type EventModeState,
} from './ask-tasks';
import {
  DeliverablesGalleryView, SidebarWorkshopSessions, TaskDetailHero, TaskDetailTopBar, TasksQueueColumn, useWorkbenchData, useWorkshopSessions,
  type AskViewMode, type WorkshopSessionsState,
} from './ask-workbench';
import { attachmentHref, InlineImage, MarkdownText, ReplyWorks, setDeepLinkOpener, setImageOpener } from './ask-markdown';
import { VoiceInputSession, formatRecElapsed, supportsSelfHostedVoice, type VoicePhase } from './voice-input';

type Toast = (message: string, kind?: string) => void;
/** 壳给的几样：这一页自己不认识别的页面，只管在该点的地方调它们 */
export type AskHost = WorkHost & {
  toast?: Toast;
  /** 她答完一轮：带上这一轮的部件（goto 等），壳可说了就能看见 */
  onRunFinished?: (parts?: unknown[]) => void;
  openPage?: (ui: {
    page: string;
    date?: string;
    slug?: string;
    id?: string;
    tab?: string;
    track?: string;
    play?: string;
    item?: string;
    bring?: string;
    q?: string;
    work_id?: number;
    workId?: number;
    thread_id?: string;
    env_id?: string;
    label?: string;
  }) => void;      // 切到她写过的那一页（日历带日期 / 自留地 slug / 画桌 work_id / 放映厅 play·item·bring）
  openDecide?: () => void;                                     // 打开顶栏的「等你定」
  herSide?: boolean;                                           // 右边「她这边」开不开
  pins?: boolean;                                              // 对话列表顶上的「常驻」一组（计划阶段 2.5，先放在 ?try=pins 的地址验）
  isReadOnly?: () => boolean;                                  // 只读旁观态：隐藏写操作语音入口
};
type TakeComposer = () => {text: string; files: UploadedFile[]} | null;
type ApplySuggestion = (text: string, mode: 'fill' | 'send') => void;
type Shared = {
  working?: string;
  nijikaThread: boolean;
  store: AskStore;
  toast: Toast;
  touch: boolean;
  showImage: (src: string, name: string) => void;
  hasTray: () => boolean;
  applySuggestion: ApplySuggestion;
  registerSuggestion: (fn: ApplySuggestion | null) => void;
  registerComposerTake: (fn: TakeComposer | null) => void;
  host: AskHost;
  tasksState: ChatTasksState;
  eventMode: EventModeState;
  openTaskThread: (threadId: number) => void;
  stoppingBgKeys?: ReadonlySet<string>;
  stopBgTask?: (taskId: number, threadId: number, onDone: () => void) => Promise<void>;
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

// ---------- 选模型：选的是虹夏用哪个模型（就是设置页里的「虹夏对话模型」），对下一句生效 ----------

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
  auto: {label: '自动', tip: '思考挡位：自动（完整思考力，自然调节深浅）'},
  fast: {label: '快答', tip: '思考挡位：快答（低思考预算，轻快直出）'},
  deep: {label: '深想', tip: '思考挡位：深想（全力深挖并展开思考过程）'},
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

/** 虹夏这一轮做过的步骤：平时只是很淡的一行，点开才一步一步列出来（照整页对话的工具条，更轻） */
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
  const steps = Array.isArray(tool.steps) ? tool.steps as Step[] : [];
  if (!node.awaitingServer) return <Steps head={tool.label} steps={steps} />;
  // 旧版启动缓存还没回源：只读展示与 chat_step_labels.saved_tool 一致，不改回复或缓存。
  const head = tool.label.replace(/(^| · )交后台查办(?=(?: [0-9]+ 次)?(?: · |$))/g, '$1调用后台工具');
  return <Steps head={head} steps={steps.map(s => s.label === '交后台查办' ? {...s, label: '调用后台工具'} : s)} />;
}

/** 实时思考过程（像 ChatGPT 那样：思考时实时跳动透出最近两行，出正文或答完后静默收成一行可点开的「思考过程」） */
function Thinking({node, paused}: {node: Node; paused: boolean}) {
  const raw = node.status === 'streaming'
    ? (node.live?.thinking || '')
    : ((node.parts.find(p => p.type === 'thinking') as {text?: string} | undefined)?.text || '');
  const text = raw.trim();
  const active = !paused && node.status === 'streaming' && !textOf(node.parts);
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
function Waiting({node, paused}: {node: Node; paused: boolean}) {
  if (node.status !== 'streaming' || textOf(node.parts)) return null;
  const beats = node.live?.beats && node.live.beats.length >= 2 ? node.live.beats : (node.live?.said ? [node.live.said] : []);
  const steps = node.live?.steps ?? [];
  const hasLiveThink = Boolean(node.live?.thinking?.trim());
  const confirmed = node.id != null;
  const statusHead = node.live?.status || (confirmed ? '正在想…' : '正在发送…');
  const showStatusLine = !hasLiveThink || steps.length > 0 || statusHead !== '正在想…';
  return <>
    {beats.slice(0, -1).map((b, i) => <p key={i} className="ask-her-beat-prev">{b}</p>)}
    {beats.length > 0 && <p className="ask-her-said">{beats[beats.length - 1]}</p>}
    {paused
      ? steps.length > 0 && <Steps head="已收到的步骤" steps={steps} />
      : showStatusLine && <Steps live head={statusHead} steps={steps} />}
    {!paused && <LongWait since={node.createdAt} confirmed={confirmed} />}
  </>;
}

// 本地占位不代表送达。收到本轮回答编号后才能告诉他可以离开，不承诺推送或已转后台。
const LONG_WAIT_MS = 8_000;
function LongWait({since, confirmed}: {since: Date; confirmed: boolean}) {
  // 首帧可能把本地发送时间换成服务端创建时间，不要让他从头再等一次。
  const [sentAt] = useState(() => since.getTime());
  const deadline = Math.min(sentAt, since.getTime()) + LONG_WAIT_MS;
  const [due, setDue] = useState(() => deadline <= Date.now());
  useEffect(() => {
    if (due) return;
    const t = setTimeout(() => setDue(true), Math.max(0, deadline - Date.now()));
    return () => clearTimeout(t);
  }, [due, deadline]);
  return due ? <p className="ask-wait-hint" role="status">{confirmed
    ? '这句还需要一点时间。可以先离开，回来在这段对话接着看。'
    : '还没确认送达。先别关掉页面，也不用重发。'}</p> : null;
}

/** 她答这一轮时你插的话：用你的话的样子（淡金、靠右），小一号。她到结束都没听到的那句照实说 */
function Steers({node}: {node: Node}) {
  const {store, toast} = useShared();
  const stored = node.parts.filter(p => p.type === 'steer' && typeof p.text === 'string') as {text: string; missed?: boolean}[];
  const list = node.status === 'streaming' && node.live ? node.live.steers.map(text => ({text, missed: false})) : stored;
  const local = store.localSteers(node);
  if (!list.length && !local.length) return null;
  return <div className="ask-steers" aria-label="你插的话">
    {list.map((s, i) => <p key={i} className="ask-steer">{s.text}{s.missed && <span className="ask-steer-missed">未收到这句</span>}</p>)}
    {local.map((text, i) => <details key={i} className="ask-steer-recovery">
      <summary>未确认送达的补充 · 仅本页</summary>
      <button type="button" className="ask-link" onClick={async () => {
        try { await navigator.clipboard.writeText(text); toast('已复制补充原文'); }
        catch { toast('请选中原文复制'); }
      }}>复制补充原文</button>
      <p>{text}</p>
    </details>)}
  </div>;
}

const isItems = (p: Part): p is {type: 'items'; items: OpItem[]} => p.type === 'items' && Array.isArray(p.items);
const isWidget = (p: Part): p is WidgetPart => p.type === 'widget' && typeof p.id === 'string' && (Array.isArray(p.options) || Array.isArray(p.questions));
const isSecretReq = (p: Part): p is SecretRequestPart => p.type === 'secret_request' && typeof p.id === 'string' && typeof p.name === 'string';

// 她做的作品直接在回复下面展开（计划阶段 6.1）：用自留地那个沙箱（只给 allow-scripts），不用点开弹窗。
// 刚做好的那几轮默认展开；翻到很早的对话时默认收着，免得一屏开好几个画框
const WORK_OPEN_MS = 30 * 60_000;
function WorkInline({slug, caption, open}: {slug: string; caption?: string; open: boolean}) {
  const {host,store,toast,working}=useShared();
  return <InlineWork slug={slug} caption={caption} initial={open} working={working} host={host} store={store} toast={toast}/>;
}

/** 她做了事之后：做了的事（能撤销的给「撤销」）、做了或改了的作品、写过的页面、就地交互卡/拍板弹窗/备选下一步 */
function Ops({node, isLast, works}: {node: Node; isLast: boolean; works: string[]}) {
  const {store, host, toast, applySuggestion, tasksState, openTaskThread} = useShared();
  const [busy, setBusy] = useState<number | null>(null);
  const parts = node.status === 'streaming' && node.live ? node.live.ops : node.parts;
  const taskCards = parts.filter(isTaskCardPart);
  const taskReceipts = parts.filter(isTaskReceiptPart);
  const unbackedPromises = parts.filter(isUnbackedPromisePart);
  const items = parts.filter(isItems).flatMap(p => p.items).filter(it => it && typeof it.id === 'number');
  const done = items.filter(it => it.state === 'done' || it.state === 'undone');
  const askItems = items.filter(it => it.state === 'ask');
  // goto：她这一轮真去写过的页面；mention：她答话里点到的地方（服务端从正文里认出来的，见 agent_ui.page_mentions）。都给「去看看」
  const pages = parts.filter(p => (p.type === 'goto' || p.type === 'mention') && typeof p.page === 'string') as unknown as Record<string, unknown>[];
  // 开屏快照未核对归属和 show_home 前，不挂载地图或读取本人的参照点。
  const placeMaps = node.awaitingServer ? [] : parts.filter(isPlaceMapCard);
  const widgets = parts.filter(isWidget);
  const secrets = parts.filter(isSecretReq);
  const approvals = parts.filter(isApprovalCard);
  const approvalIds = new Set(approvals.map(a => a.item_id));
  const extraAsks = askItems.filter(it => !approvalIds.has(it.id));
  const askCards = items.filter(it => (it.state === 'ask' || it.state === 'decided') && !approvalIds.has(it.id));
  const hasOpenApproval = extraAsks.length > 0 || approvals.some(a => !a.state || a.state === 'open' || a.state === 'ask');
  const retiredPages = new Set(['books', 'cinema', 'music', 'gallery', 'mail', 'sanctuary']);
  const visiblePages = pages.filter(g => !retiredPages.has(String(g.page || '').toLowerCase()) && (g.page !== 'decide' || (!hasOpenApproval && Boolean(host.openDecide))));
  const suggestions = isLast && node.status !== 'streaming'
    ? parts.filter(isSuggestionsCard).filter(s => (s.state || 'open') === 'open' && s.items.length > 0)
    : [];
  const receiptThreadIds = new Set(taskReceipts.map(rc => rc.task_thread_id));
  const visibleTaskCards = taskCards.filter(tc => !receiptThreadIds.has(tc.task_thread_id));
  const hasAnything = visibleTaskCards.length || taskReceipts.length || unbackedPromises.length || done.length || askCards.length || works.length || visiblePages.length
    || placeMaps.length || widgets.length || secrets.length || approvals.length || suggestions.length;
  if (!hasAnything) return null;
  const streaming = node.status === 'streaming';
  return <div className="ask-ops" aria-label="本轮操作记录">
    {unbackedPromises.map((up, idx) => <UnbackedPromiseNotice key={`up-${idx}`} part={up} />)}
    {visibleTaskCards.map(tc => (
      <TaskCardInline
        key={`tc-${tc.task_thread_id}`}
        part={tc}
        liveTask={tasksState.byThreadId.get(tc.task_thread_id)}
        onOpenTask={openTaskThread}
      />
    ))}
    {taskReceipts.map(rc => (
      <TaskReceiptInline key={rc.id} part={rc} onOpenTask={openTaskThread} />
    ))}
    {placeMaps.map(pm => <PlaceMapCard key={pm.id} card={pm} toast={toast} />)}
    {widgets.map(w => <WidgetCard key={w.id} nodeKey={node.key} nodeId={node.id} streaming={streaming} awaitingServer={node.awaitingServer} card={w} store={store}
      onOpenWorkshop={host.openPage ? (t3 => host.openPage?.({ page: 'workshop', thread_id: String(t3.thread_id || ''), env_id: String(t3.env_id || '') })) : undefined} />)}
    {secrets.map(s => <SecretRequestCard key={s.id} nodeKey={node.key} nodeId={node.id} streaming={streaming} card={s} store={store} />)}
    {approvals.map(a => <ApprovalStrip key={`appr-${a.id}`} nodeKey={node.key} store={store} toast={toast} item={{
      id: a.item_id, title: a.title, kind: a.kind, did: a.did, why: a.why, due: a.due,
      high_risk: a.high_risk, high_impact_reason: a.high_impact_reason, can_allow_24h: a.can_allow_24h,
      options: a.options, state: a.state, result: a.result,
    }} />)}
    {askCards.map(it => <ApprovalStrip key={`ask-${it.id}`} nodeKey={node.key} store={store} toast={toast} item={{
      id: it.id, title: it.title, kind: it.kind, did: it.did, due: it.due,
      high_risk: it.high_risk, options: it.options,
      state: it.state === 'decided' ? it.decisionState || 'decided' : 'open',
      result: it.result,
    }} />)}
    {done.map(it => <p key={it.id} className="ask-op" data-state={it.state}>
      <span>{it.state === 'undone' ? '已撤销' : '已记下'}：{it.title}</span>
      {it.state === 'done' && it.can_undo && <button type="button" className="ask-link" disabled={busy === it.id}
        onClick={() => { setBusy(it.id); void store.undoItem(node.key, it.id).finally(() => setBusy(null)); }}>撤销</button>}
    </p>)}
    {host.embedCreation && works.map(slug => <WorkInline key={slug} slug={slug} open={Date.now() - node.createdAt.getTime() < WORK_OPEN_MS} />)}
    {((!host.embedCreation && works.length > 0) || visiblePages.length > 0 || (askItems.length > 1 && Boolean(host.openDecide))) && <p className="ask-op is-links">
      {!host.embedCreation && works.map(slug => <button key={slug} type="button" className="ask-link" title={slug} onClick={() => host.openCreation?.(slug)}>打开作品 ↗</button>)}
      {visiblePages.map((g, gi) => g.page === 'decide'
        ? <button key={`decide:${String(g.label || '')}:${gi}`} type="button" className="ask-link" onClick={() => host.openDecide?.()}>打开「{String(g.label || '等你定')}」›</button>
        : <button key={JSON.stringify(g)} type="button" className="ask-link"
          onClick={() => host.openPage?.({ ...g, page: String(g.page) })}>去「{String(g.label || g.page)}」看看 ›</button>)}
      {askItems.length > 1 && host.openDecide && <button type="button" className="ask-link" onClick={() => host.openDecide?.()}>去「等你定」总览（{askItems.length} 件）›</button>}
    </p>}
    {suggestions.map(s => <SuggestionsBar key={s.id} card={s} disabled={streaming || store.isBusy()}
      onSend={txt => applySuggestion(txt, 'send')} onFill={txt => applySuggestion(txt, 'fill')} />)}
  </div>;
}

// 她说的每一句话，他都能点一下告诉她落没落到心里（2026-11-22，需求：「让我能够有从下手有地方反馈」）。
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

/** 跳到这段对话里的某一句：切到它所在的分支，滚过去闪一下 */
function jumpToMessage(store: AskStore, messageId: number) {
  if (!store.focusMessageId(messageId)) return false;
  requestAnimationFrame(() => {
    const el = document.querySelector<HTMLElement>(`.ask-viewport [data-msg-id="${messageId}"]`);
    if (!el) return;
    el.scrollIntoView({behavior: 'smooth', block: 'center'});
    el.classList.remove('is-anchor-hit');
    void el.offsetWidth;
    el.classList.add('is-anchor-hit');
  });
  return true;
}

/** 仅展开对话里已经显示的本人原话；不重取、不设为下一轮引用。 */
function ProgressQuote({text}: {text: string}) {
  const [open, setOpen] = useState(false);
  const preview = Array.from(text.slice(0, 160)).slice(0, 80).join('');
  const clipped = preview.length < text.length;
  return <div className="ask-modal-muted">
    <div tabIndex={open ? 0 : undefined} style={{overflowWrap: 'anywhere', whiteSpace: open ? 'pre-wrap' : 'normal',
      maxHeight: '26dvh', overflowY: 'auto'}}>{open ? text : preview + (clipped ? '…' : '')}</div>
    {clipped && <button type="button" className="ask-link" aria-expanded={open}
      onClick={() => setOpen(v => !v)}>{open ? '收起原话' : '展开原话'}</button>}
  </div>;
}

/** 只有点明某句原话才查；既不发送新消息，也不把这句变成下一轮的焦点。 */
function MessageProgress({thread, id, original}: {thread: number; id: number; original?: string}) {
  const {store} = useShared();
  const {active, pageActive} = useSyncExternalStore(store.subscribe, store.getSnapshot);
  const openedAt = useRef(active.receiptEpoch);
  const invalid = active.receiptEpoch !== openedAt.current;
  const watching = pageActive && active.id === thread && !invalid;
  const [refresh, setRefresh] = useState(0);
  // 最新一句的回执没有引文；别的委托尚未结束时，全段的 pending 也不会翻转。
  // 这些变化只作失效信号，内容仍由原话的只读接口核实，不从新消息摘取。
  const signal = useMemo(() => {
    let lastUser: number | null = null, reply = 0, unquoted = 0;
    for (const n of active.nodes) {
      if (n.role === 'user') lastUser = n.id;
      else if (n.id && n.status === 'done') {
        const quote = n.parts.find(p => p.type === 'reply_to');
        if (quote?.type === 'reply_to' && quote.message_id === id) reply = n.id;
        else if (!quote && lastUser === id) unquoted = n.id;
      }
    }
    return {lastUser, reply, unquoted, pending: active.pendingFollowup};
  }, [active.nodes, active.pendingFollowup, id]);
  const previous = useRef(signal);
  useEffect(() => {
    const before = previous.current;
    previous.current = signal;
    const latestChanged = signal.lastUser === id && ((before.pending && !signal.pending) ||
      (signal.pending && signal.unquoted > before.unquoted));
    if (watching && (before.reply !== signal.reply || latestChanged)) setRefresh(n => n + 1);
  }, [watching, signal, id]);
  const [data, setData] = useState<(Awaited<ReturnType<typeof chatApi.progress>> & {offline?: true}) | null>();
  useEffect(() => {
    if (!watching) return;
    const ctl = new AbortController();
    void chatApi.progress(thread, id, ctl.signal).then(result => {
      if (!ctl.signal.aborted) setData(result);
    }).catch(err => {
      if (ctl.signal.aborted) return;
      const offline = err instanceof ApiError && err.status === 0 && err.message === OFFLINE_WORDS;
      setData(offline ? {line: OFFLINE_WORDS + '。联网后再试。', files: [], offline: true} : null);
    });
    return () => ctl.abort();
  }, [thread, id, refresh, watching]);
  if (invalid) return <p className="ask-modal-desc" role="status">当前无法查看这段对话的回执。</p>;
  return <>
    {original && data && !data.offline && <ProgressQuote text={original} />}
    <p className="ask-modal-desc" role="status">{data?.line ?? (data === null ? '暂时查不到进展，请确认这句原话仍然可见。' : '正在核对这句话的回执…')}</p>
    {data?.reply && <div style={{whiteSpace: 'pre-wrap', overflowWrap: 'anywhere'}}>
      <div className="ask-modal-muted">当时的回复</div>{data.reply}
    </div>}
    {!!data?.files.length && <div className="ask-said-files">
      {data.files.map(f => <a key={f.url} className="ask-chip" href={attachmentHref(f.url)} target="_blank" rel="noopener noreferrer">
        <Icon name="file" /><span>{f.name}</span>
      </a>)}
    </div>}
    {data !== undefined && <button type="button" className="ask-link" style={{alignSelf: 'flex-start'}}
      onClick={() => { setData(undefined); setRefresh(n => n + 1); }}>重新核对</button>}
  </>;
}

/** 原话已经滚出分页窗口时，只在点开时取它所在的最小页，不把不连续的消息塞回当前分支。 */
function OriginalQuestion({thread, id, close}: {thread: number; id: number; close: () => void}) {
  const [message, setMessage] = useState<Msg | null>();
  const [progress, setProgress] = useState(false);
  useEffect(() => {
    const ctl = new AbortController();
    void chatApi.thread(thread, {limit: 20, beforeId: id + 1, signal: ctl.signal}).then(result => {
      if (ctl.signal.aborted) return;
      const origin = result.thread.id === thread && result.messages.find(m => m.id === id && m.role === 'user');
      setMessage(origin || null);
    }).catch(() => { if (!ctl.signal.aborted) setMessage(null); });
    return () => ctl.abort();
  }, [thread, id]);
  return <InteractDialog open title="当时的原话" kicker={speakerLabel(message?.author)} onClose={close}>
    {message ? <>
      <SaidFiles parts={message.parts} />
      <div style={{whiteSpace: 'pre-wrap', overflowWrap: 'anywhere'}}>
        {message.parts.some(isSecretSentPart) ? '这句包含安全递交的内容，已隐藏。' : textOf(message.parts)}
      </div>
      {!message.author && message.status === 'done' && !message.parts.some(isSecretSentPart) &&
        (progress ? <MessageProgress thread={thread} id={id} /> :
          <button type="button" className="ask-link" onClick={() => setProgress(true)}>查这句话的进展</button>)}
    </> : <p role="status">{message === null ? '暂时看不到这句原话。请确认仍可访问这段对话，或稍后重试。' : '正在找原话…'}</p>}
  </InteractDialog>;
}

/** 晚到的查办结果回的是哪一句（中间他问过别的才会带） */
function ReplyTo({node}: {node: Node}) {
  const {store} = useShared();
  const [preview, setPreview] = useState(false);
  const part = node.parts.find(p => p.type === 'reply_to') as {message_id?: number; text?: string} | undefined;
  if (!part?.message_id || !part.text) return null;
  const id = part.message_id;
  const thread = store.getSnapshot().active.id;
  return <>
    <button type="button" className="ask-reply-to" aria-label={`回你这句：${part.text}`}
      onClick={() => { if (node.awaitingServer || !jumpToMessage(store, id)) setPreview(true); }}>回「{part.text}」</button>
    {preview && thread != null && <OriginalQuestion key={id} thread={thread} id={id} close={() => setPreview(false)} />}
  </>;
}

function CardFollowup({line, thread, id}: {line: string; thread: number; id: number}) {
  const [open, setOpen] = useState(false);
  return <>
    <div className="ask-note">上次核对：{line}{' '}
      <button type="button" className="ask-link" onClick={() => setOpen(true)}>看回执</button>
    </div>
    {open && <InteractDialog open title="这件事后来呢" onClose={() => setOpen(false)}>
      <MessageProgress thread={thread} id={id} />
    </InteractDialog>}
  </>;
}

function Answer() {
  const node = useNode();
  const isLast = useAuiState(s => s.message.isLast);
  const {store, touch, nijikaThread, host} = useShared();
  const snap = useSyncExternalStore(store.subscribe, store.getSnapshot);
  const divider = useDayDivider(node);
  if (!node) return null;
  const waitNote = node.status !== 'streaming' ? '' : snap.localOffline
    ? (node.id != null ? '已确认送达，进度待核对。' : '还没确认送达。先别关掉页面，也不用重发。')
    : node.note;
  const shownModel = formatModelTag(node.model, snap);
  const streaming = node.status === 'streaming';
  const parts = streaming && node.live ? node.live.ops : node.parts;
  const works = [...new Set(parts.flatMap(p => p.type === 'page' && typeof p.slug === 'string' ? [p.slug] : []))];
  const inText = works.length && host.embedCreation && textOf(node.parts) ? {
    slugs: works, streaming,
    render: (slug: string, caption?: string) => <WorkInline key={slug} slug={slug} caption={caption}
      open={streaming || Date.now() - node.createdAt.getTime() < WORK_OPEN_MS} />,
  } : null;
  const persona = snap.active.persona;
  const followup = !node.awaitingServer && node.cardFollowup;
  const check = !node.awaitingServer && node.dispatchCheck;
  // “重新生成”会再交一次原话，不是核对工坊进展。只认结构化回执，不从调用名或正文猜。
  const workshop = node.parts.some(p => p.type === 'tool' && typeof p.workshop_receipt === 'string' && p.workshop_receipt.trim());
  const isTaskThread = snap.active.threadInfo?.thread_kind === 'task';
  const checkBeforeRetry = workshop || isTaskThread || (node.status === 'failed' && (node.awaitingServer || followup));
  return <>
    {divider && <div className="ask-day-sep" role="separator"><span>{divider}</span></div>}
    <MessagePrimitive.Root className="ask-answer" data-status={node.status} data-msg-id={node.id ?? undefined}>
      {persona && persona.id !== 'nijika' && <span className="ask-meta">{persona.name}</span>}
      {snap.pageActive && <ReplyTo node={node} />}
      <Thinking node={node} paused={Boolean(waitNote)} />
      <StepsDone node={node} />
      <Steers node={node} />
      <Waiting node={node} paused={Boolean(waitNote)} />
      {(followup || check) && node.status !== 'failed' && <span className="ask-modal-muted">当时的回复</span>}
      <ReplyWorks.Provider value={inText}>
        <MessagePrimitive.Parts components={{Text: MarkdownText}} />
      </ReplyWorks.Provider>
      {check && <div className="ask-note">上次核对：{check}</div>}
      {followup && node.rawParentId && snap.active.id &&
        <CardFollowup key={node.rawParentId} line={followup} thread={snap.active.id} id={node.rawParentId} />}
      <SaidFiles parts={node.parts} />
      <Ops node={node} isLast={isLast} works={inText || streaming ? [] : works} />
      {waitNote && <p className="ask-note" role="status">{waitNote}</p>}
      {node.status === 'stopped' && <p className="ask-note">已停止</p>}
      {node.status === 'failed' && <p className="ask-error" role="alert">
        <span>{node.awaitingServer ? '这条回复还没重新核对。' : node.error || '这次没答出来'}</span>
        {nijikaThread && !checkBeforeRetry && <button type="button" className="ask-link" onClick={() => store.retry(node.key)}>重试</button>}
      </p>}
      {node.status !== 'streaming' && <div className="ask-meta">
        {node.hasTime && <time className="ask-time" dateTime={node.createdAt.toISOString()}>{hm(node.createdAt)}</time>}
        {shownModel && <span className="ask-by" title="本次回复使用的模型">{shownModel}</span>}
        {nijikaThread && <BranchPicker label="这一问的几个回答" />}
        {nijikaThread && node.id != null && <MarkChosen node={node} />}
        {node.id != null && <ActionBarPrimitive.Root className="ask-actions" hideWhenRunning autohide={touch ? 'never' : 'not-last'}>
          {node.status !== 'failed' && <CopyAction />}
          {nijikaThread && !checkBeforeRetry && <ActionBarPrimitive.Reload className="ask-act" aria-label="重新生成" title="重新生成"><Icon name="refresh" /></ActionBarPrimitive.Reload>}
          {nijikaThread && <MarkChoices node={node} />}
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
      {images.map(p => <InlineImage key={p.file_id} src={fileUrl(p.file_id)} alt={p.name || ''} showImage={showImage} />)}
    </div>}
    {files.length > 0 && <div className="ask-said-files">
      {files.map(p => <a key={p.file_id} className="ask-chip" href={attachmentHref(fileUrl(p.file_id))} target="_blank" rel="noopener noreferrer">
        <Icon name="file" /><span>{p.name || '附件'}</span>
      </a>)}
    </div>}
  </>;
}

const SECRET_RECEIPT_RE = /^已安全递交密钥「[^」]*」（[^）]*）。(?:请接着往下处理。)?\s*/;

/** 钥匙经代理对话说的话。grokbot 显示成 GrokBot，别的钥匙用它自己的名字。 */
function speakerLabel(raw?: string): string {
  if (!raw?.startsWith('agent:')) return '';
  const name = raw.slice('agent:'.length);
  return name === 'grokbot' ? 'GrokBot' : name;
}

function Said() {
  const [progress, setProgress] = useState<number | null>(null);
  const [handoffOpen, setHandoffOpen] = useState(false);
  const node = useNode();
  const {touch, nijikaThread, store} = useShared();   // 触屏没有悬停，操作一直在
  const divider = useDayDivider(node);
  const pageActive = useSyncExternalStore(store.subscribe, () => store.getSnapshot().pageActive);
  useEffect(() => { if (!pageActive) setProgress(null); }, [pageActive]);
  if (!node) return null;
  const rawText = textOf(node.parts);
  if (node.author === 'system:task_handoff') {
    const firstLine = rawText.split('\n').map(s => s.trim()).find(Boolean) || '主对话任务交接单';
    return <>
      {divider && <div className="ask-day-sep" role="separator"><span>{divider}</span></div>}
      <MessagePrimitive.Root className="ask-handoff" data-msg-id={node.id ?? undefined}>
        <button type="button" className="ask-handoff-head" aria-expanded={handoffOpen} onClick={() => setHandoffOpen(v => !v)}>
          <span className="ask-handoff-tag">任务交接单</span>
          <span className="ask-handoff-preview">{firstLine}</span>
          <span className="ask-handoff-toggle">{handoffOpen ? '收起 ▴' : '展开 ▾'}</span>
        </button>
        {handoffOpen && <pre className="ask-handoff-body">{rawText}</pre>}
      </MessagePrimitive.Root>
    </>;
  }
  const secretSent = node.parts.filter(isSecretSentPart);
  const displayText = secretSent.length ? rawText.replace(SECRET_RECEIPT_RE, '').trim() : rawText;
  const who = speakerLabel(node.author);
  const thread = store.getSnapshot().active.id;
  const id = node.id;
  const canCheck = nijikaThread && thread != null && id != null && !node.author &&
    node.status === 'done' && !node.awaitingServer && !secretSent.length;
  return <>
    {divider && <div className="ask-day-sep" role="separator"><span>{divider}</span></div>}
    <MessagePrimitive.Root className={`ask-said${who ? ' is-agent' : ''}`} data-msg-id={node.id ?? undefined}>
      {who && <div className="ask-said-who">{who}</div>}
      <SaidFiles parts={node.parts} />
      {secretSent.map((s, i) => <SecretSentBadge key={`${s.name}-${i}`} part={s} />)}
      {displayText && <div className="ask-said-text">
        {secretSent.length ? displayText : <MessagePrimitive.Parts components={{Text: PlainText}} />}
      </div>}
      <div className="ask-meta is-said">
        {node.hasTime && <time className="ask-time" dateTime={node.createdAt.toISOString()}>{hm(node.createdAt)}</time>}
        {nijikaThread && <BranchPicker label="这一句的几个版本" />}
        {/* 核对原话是只读操作；另一句还在答也可以查。改写、复制沿用等待时的限制。 */}
        {canCheck && <ActionBarPrimitive.Root className="ask-actions" autohide={touch ? 'never' : 'always'}>
          <button type="button" className="ask-act" style={{width: 'auto', paddingInline: 6, fontSize: 12}}
            aria-label="查这句话的进展" title="查这句话的进展" onClick={() => setProgress(id)}>进展</button>
        </ActionBarPrimitive.Root>}
        <ActionBarPrimitive.Root className="ask-actions" hideWhenRunning autohide={touch ? 'never' : 'always'}>
          {!secretSent.length && <CopyAction />}
          {nijikaThread && node.id != null && !secretSent.length && <ActionBarPrimitive.Edit className="ask-act" aria-label="改写" title="改写"><Icon name="pencil" /></ActionBarPrimitive.Edit>}
        </ActionBarPrimitive.Root>
      </div>
    </MessagePrimitive.Root>
    {pageActive && canCheck && progress === id && <InteractDialog open title="这件事后来呢" onClose={() => setProgress(null)}>
      <MessageProgress key={id} thread={thread} id={id} original={displayText} />
    </InteractDialog>}
  </>;
}

/** 光标处在未闭合 Markdown 代码围栏内时回车换行，不发出半截代码（interactivity-1） */
function isCaretInCodeFence(text: string, pos: number | null | undefined): boolean {
  if (!text) return false;
  const end = typeof pos === 'number' && pos >= 0 ? Math.min(pos, text.length) : text.length;
  let openFence = '';
  for (const line of text.slice(0, end).split('\n')) {
    const m = line.match(/^\s*(`{3,}|~{3,})/);
    if (!m) continue;
    const mark = m[1][0];
    if (!openFence) openFence = mark;
    else if (openFence === mark && /^\s*(`{3,}|~{3,})\s*$/.test(line)) openFence = '';
  }
  return Boolean(openFence);
}

/** 改写：这一句原地变成输入框，发出后是它的兄弟分支，原来那条用 ‹ › 还能切回去 */
function EditSaid() {
  const node = useNode();
  if (!node) return null;
  const onEditKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key !== 'Enter' || e.shiftKey) return;
    if (isImeEnter(e)) {
      if (!e.nativeEvent.isComposing) e.preventDefault();
      e.stopPropagation();
      return;
    }
    const ta = e.currentTarget;
    if (isCaretInCodeFence(ta.value, ta.selectionStart)) {
      e.preventDefault();
      e.stopPropagation();
      ta.setRangeText('\n', ta.selectionStart, ta.selectionEnd, 'end');
      ta.dispatchEvent(new Event('input', {bubbles: true}));
    }
  };
  return <MessagePrimitive.Root className="ask-said is-editing">
    <SaidFiles parts={node.parts} />
    <ComposerPrimitive.Root className="ask-edit">
      <ComposerPrimitive.Input className="ask-edit-input" autoFocus aria-label="改写这一句" maxRows={12} onKeyDown={onEditKeyDown} />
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

function VoiceButton({onDictate, disabled, pageActive}: {onDictate: (chunk: string) => void; disabled?: boolean; pageActive: boolean}) {
  const {toast, host} = useShared();
  const supported = useMemo(supportsSelfHostedVoice, []);
  const [phase, setPhase] = useState<VoicePhase>('idle');
  const [elapsedMs, setElapsedMs] = useState(0);
  const pageActiveRef = useRef(pageActive);
  pageActiveRef.current = pageActive;
  const onDictateRef = useRef(onDictate);
  onDictateRef.current = onDictate;
  const toastRef = useRef(toast);
  toastRef.current = toast;
  const sessionRef = useRef<VoiceInputSession | null>(null);

  useEffect(() => {
    const session = new VoiceInputSession({
      onPhase: (nextPhase, ms) => { setPhase(nextPhase); setElapsedMs(ms); },
      onDictate: (text) => onDictateRef.current(text),
      onNotice: (msg, kind) => toastRef.current(msg, kind),
      isPageActive: () => pageActiveRef.current,
    });
    sessionRef.current = session;
    const onVis = () => {
      if (document.hidden && session.currentPhase !== 'idle') {
        session.abort('background', '切到后台，已暂停语音输入（未转写）');
      }
    };
    const onHide = () => {
      if (session.currentPhase !== 'idle') session.abort('background');
    };
    document.addEventListener('visibilitychange', onVis);
    window.addEventListener('pagehide', onHide);
    return () => {
      document.removeEventListener('visibilitychange', onVis);
      window.removeEventListener('pagehide', onHide);
      session.dispose();
      sessionRef.current = null;
    };
  }, []);

  // 空间切页不会卸载整页组件（ask-view.js:143），pageActive 变 false 时立即释放麦克风并中止转写
  useEffect(() => {
    if (!pageActive && sessionRef.current && sessionRef.current.currentPhase !== 'idle') {
      sessionRef.current.abort('background');
    }
  }, [pageActive]);

  if (!supported || host.isReadOnly?.()) return null;

  if (phase === 'recording' || phase === 'transcribing' || phase === 'acquiring') {
    const isRec = phase === 'recording';
    const label = phase === 'acquiring' ? '开麦…' : isRec ? formatRecElapsed(elapsedMs) : '转写中…';
    return <span className="ask-voice-active" role="status" aria-live="polite">
      <button type="button" className="ask-tool is-listening" disabled={!isRec}
        aria-label={isRec ? '完成语音录入并转写' : label} title={isRec ? '点一下结束并转成文字（不自动发送）' : label}
        onClick={() => sessionRef.current?.finishAndTranscribe()}>
        <Icon name="mic" />
      </button>
      <span className="ask-voice-timer">{label}</span>
      <button type="button" className="ask-voice-cancel" aria-label="取消语音输入" title="取消录音（不转写）"
        onClick={() => sessionRef.current?.abort('cancel', '已取消语音输入')}>
        <Icon name="close" />
      </button>
    </span>;
  }

  return <button type="button" className="ask-tool" disabled={disabled}
    aria-label="多语语音输入" title="语音输入（中/日/英自建转写，仅填入输入框不自动发送）"
    onClick={() => void sessionRef.current?.toggle()}>
    <Icon name="mic" />
  </button>;
}

function Composer({snap, touch, uploads, voiceCallHref}: {snap: AskSnapshot; touch: boolean; uploads: Map<string, UploadedFile>; voiceCallHref?: string | null}) {
  const {store, toast, registerSuggestion, registerComposerTake, nijikaThread} = useShared();
  const aui = useAui();
  const [secretOpen, setSecretOpen] = useState(false);
  const attachments = useAuiState(s => s.composer.attachments);
  const text = useAuiState(s => s.composer.text);
  const uploading = attachments.some(a => a.status.type === 'running');
  const broken = attachments.some(a => a.status.type === 'incomplete');
  const [steering, setSteering] = useState(false);
  const blocked = uploading || broken || steering || Boolean(snap.cardCheck);
  const running = snap.active.running;
  const hasCarriedFiles = snap.draftFiles.length > 0;
  const draftKey = draftKeyOf(snap.active.id);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const composing = useRef(false);
  useLayoutEffect(() => {
    registerSuggestion((nextText, mode) => {
      // 直发同样要核对：store.send 会带走交接附件和当前引用。输入法的字也可能还没进入编辑器状态。
      const now = store.getSnapshot(), input = inputRef.current;
      if (!input || now.active.uid !== snap.active.uid || store.isBusy()) return;
      if (composing.current) return toast('先完成输入法选词');
      const live = aui.composer().getState();
      if (input.value || live.text || live.attachments.length || now.draft || now.draftFiles.length
          || now.topic || now.cardCheck || loadDraft(draftKeyOf(now.active.id))) {
        return toast('先处理输入框里的草稿、附件或引用');
      }
      if (mode === 'send') return store.send(nextText, []);
      aui.composer().setText(nextText);
      requestAnimationFrame(() => {
        if (inputRef.current !== input || composing.current || input.value !== nextText) return;
        input.focus(); input.setSelectionRange(input.value.length, input.value.length);
      });
    });
    return () => registerSuggestion(null);
  }, [aui, registerSuggestion, snap.active.uid, store, toast]);
  useEffect(() => {
    registerComposerTake(() => {
      // 整页新选的文件由编辑器持有。只取仍在托盘的原件，缺一件就整稿留在原处。
      if (steeringRef.current || store.getSnapshot().active.uid !== snap.active.uid) return null;
      const composer = aui.composer();
      const {text, attachments} = composer.getState();
      const files: UploadedFile[] = [];
      for (const attachment of attachments) {
        const file = uploads.get(attachment.id);
        if (attachment.status.type !== 'complete' || !file?.id) return null;
        files.push(file);
      }
      if (attachments.length) {
        void composer.clearAttachments();
        for (const attachment of attachments) uploads.delete(attachment.id);
      }
      if (text) composer.setText('');
      saveDraft(draftKey, '');
      return {text, files};
    });
    return () => registerComposerTake(null);
  }, [aui, draftKey, registerComposerTake, snap.active.uid, store, uploads]);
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
  // 字一变就记下；挂上来那一刻的空框不算（不然会先把要放回去的那份清掉）。
  // 若刚刚断网发出失败，输入框被清空但尾部挂着未送达的 retry==='resend' 失败节点，保留它的草稿供刷新后恢复。
  const lastSaved = useRef(text);
  useEffect(() => {
    if (text === lastSaved.current) return;
    lastSaved.current = text;
    if (!text) {
      const head = snap.active.headKey ? snap.active.nodes.find(n => n.key === snap.active.headKey) : null;
      if (head?.retry === 'resend' && head.draft?.text) {
        saveDraft(draftKey, head.draft.text);
        return;
      }
    }
    saveDraft(draftKey, text);
  }, [text, draftKey, snap.active.headKey, snap.active.nodes]);
  const sendCarriedOnly = () => {
    if (blocked || running || !hasCarriedFiles) return;
    const curText = aui.composer().getState().text.trim();
    aui.composer().setText('');
    store.send(curText, []);
  };
  // 她还在答的时候再说一句 = 插话（旧整页对话的做法，用户 2026-11-14 定的）：插进这一轮，不另开一轮、也不打断。
  // 原件在一轮进行中不接回车，这里自己接
  const steeringRef = useRef<{original: string; edited: boolean} | null>(null);
  useLayoutEffect(() => {
    const pending = steeringRef.current;
    if (pending) pending.edited = text !== pending.original;
  }, [text]);
  const {tasksState} = useShared();
  const steer = () => {
    if (steeringRef.current) return;
    const said = text.trim();
    if (!said) return;
    if (attachments.length || hasCarriedFiles) { toast('请等当前回复完成后再发送附件'); return; }
    // 任务次对话中独立自然语言停止指令：携带当前活跃消息 ID，确认回执后再清稿（红队 P1-3）
    if (snap.active.threadInfo?.thread_kind === 'task' && snap.active.id != null && isStopTaskPrompt(said)) {
      const targetTid = snap.active.id;
      const targetMid = tasksState.byThreadId.get(targetTid)?.active_message_id ?? snap.active.threadInfo.task_active_message_id;
      void tasksState.stopTask(targetTid, targetMid).then((ok) => {
        if (!ok) return;
        if (store.getSnapshot().active.uid === snap.active.uid && aui.composer().getState().text === text) {
          aui.composer().setText('');
        }
        saveDraft(draftKey, '');
      });
      return;
    }
    const pending = {original: text, edited: false};
    steeringRef.current = pending;
    setSteering(true);
    // 等插话回执再清本稿，避免切页丢字、晚回执盖掉新稿，或终帧先到让连按变新发。
    void store.steer(text, () => pending.edited)
      .then(ok => {
        if (!ok) return;
        if (store.getSnapshot().active.uid === snap.active.uid) {
          if (aui.composer().getState().text === text) aui.composer().setText('');
        } else if (loadDraft(draftKey) === text) saveDraft(draftKey, '');
      })
      .finally(() => { steeringRef.current = null; setSteering(false); });
  };
  const onKeyDown = (e: React.KeyboardEvent) => {
    // 和台面气泡对齐：回答中 Esc 停下这一轮（不靠原件 cancelOnEscape，免得把正在打的插话清掉）
    if (e.key === 'Escape' && running && !isImeEnter(e)) {
      e.preventDefault();
      e.stopPropagation();
      void store.stop();
      return;
    }
    if (e.key !== 'Enter' || e.shiftKey) return;
    if (isImeEnter(e)) {
      if (!e.nativeEvent.isComposing) e.preventDefault();   // 兼容 Safari 选词结束后的 229 回车，防止 assistant-ui 提交
      e.stopPropagation();
      return;
    }
    const ta = e.target as HTMLTextAreaElement | null;
    if (steeringRef.current || store.getSnapshot().cardCheck) { e.preventDefault(); return; }
    if (ta && typeof ta.value === 'string' && isCaretInCodeFence(ta.value, ta.selectionStart)) {
      e.preventDefault();
      e.stopPropagation();
      const start = ta.selectionStart;
      const end = ta.selectionEnd ?? start;
      const next = `${ta.value.slice(0, start)}\n${ta.value.slice(end)}`;
      aui.composer().setText(next);
      requestAnimationFrame(() => { ta.selectionStart = ta.selectionEnd = start + 1; });
      return;
    }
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
    <ComposerPrimitive.Root className="ask-composer" onSubmit={e => { if (store.getSnapshot().cardCheck) e.preventDefault(); }}>
      {snap.cardCheck && <p className="ask-away" role="status">
        {snap.cardCheck === 'pending' ? '正在核对这条回答' : '没能接上这条回答，草稿还在这里'}{' '}
        <button type="button" className="ask-link" onClick={() => store.cancelCardCheck(Boolean(text || attachments.length))}>取消接续</button>
      </p>}
      {snap.localOffline
        ? <p className="ask-away is-offline" role="status">当前网络已断开，恢复连接后可发送</p>
        : snap.away && <p className="ask-away" role="status">{snap.away}</p>}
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
      <ComposerPrimitive.Input ref={inputRef} onCompositionStart={() => { composing.current = true; }}
        onCompositionEnd={() => { composing.current = false; }} className="ask-input" rows={1} maxRows={10} placeholder={snap.active.threadInfo?.thread_kind === 'task' ? (running ? '插一句补充给任务' : '回复任务…') : (running ? '插一句' : '说点什么…')} aria-label="输入消息"
        cancelOnEscape={false} autoFocus={false} unstable_focusOnRunStart={!touch} unstable_insertNewlineOnTouchEnter onKeyDown={onKeyDown} />
      <div className="ask-composer-row">
        {nijikaThread && <>
          <ComposerPrimitive.AddAttachment className="ask-tool" aria-label="添加图片或文件" title="添加图片或文件" multiple><Icon name="clip" /></ComposerPrimitive.AddAttachment>
          <button type="button" className="ask-tool ask-secret-btn" disabled={running || blocked}
            aria-label="安全递交密码或密钥" title="安全递交密码 / 密钥（明文不进对话，默认用完即焚）"
            onClick={() => setSecretOpen(true)}>
            <Icon name="lock" />
          </button>
          <ModelPicker snap={snap} />
          <EffortPicker effort={snap.effort} />
        </>}
        <span className="ask-grow" />
        {voiceCallHref && <a className="ask-tool" href={voiceCallHref} aria-label="进入耳机语音对话" title="耳机语音对话（本机朗读 + 语音交互）"><Icon name="headphones" /></a>}
        <VoiceButton disabled={blocked || snap.localOffline} pageActive={snap.pageActive} onDictate={chunk => {
          const cur = aui.composer().getState().text;
          aui.composer().setText(cur ? `${cur}${/\s$/.test(cur) ? '' : ' '}${chunk}` : chunk);
        }} />
        {running
          ? <>
            {text.trim() && <button type="button" className="ask-send" aria-label="补充一句" title="补充进当前回复（回车）" disabled={steering || Boolean(snap.cardCheck)} onClick={steer}><Icon name="send" /></button>}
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

const RECEIPT_COPY: Record<BackgroundReceipt['outcome'], string> = {
  not_started: '已取消，未执行',
  partial: '已停止，保留了已做的部分',
  started: '收到停止请求，有一步可能无法撤回',
  previous_goal: '旧目标的结果，不能算作新目标完成',
  completed: '执行已结束，成果待核实',
  completed_before_stop: '没能停下，这次执行已经结束，成果待核实',
  unknown: '结果未核实，不会自动重试',
};
type SideState = {side: HerSide | null; failed: boolean; refreshing: boolean; refresh: () => void};

function useHerSide(threadId: number | null, headId: number | null, running: boolean, enabled: boolean, localOffline: boolean): SideState {
  const [loaded, setLoaded] = useState<{threadId: number | null; side: HerSide} | null>(null);
  const [failed, setFailed] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [nonce, setNonce] = useState(0);
  const hasLiveTaskRef = useRef(false);
  const refresh = useCallback(() => setNonce(n => n + 1), []);
  // 她答完一句马上重取一次：这一轮里她可能新派了事。答话期间照常轮询，不再停着
  const wasRunning = useRef(running);
  useEffect(() => {
    if (wasRunning.current && !running) refresh();
    wasRunning.current = running;
  }, [running, refresh]);

  // 快速 A→B→A 时 B 可能还没返回。别让旧 A 快照抢先消耗「回来后第一次核对」。
  useEffect(() => {
    setLoaded(prev => prev?.threadId === threadId ? prev : null);
  }, [threadId]);

  useEffect(() => {
    if (!enabled) return undefined;
    const ac = new AbortController();
    let timer = 0;
    let latestRequest = 0;
    const load = async (manual = false) => {
      const request = ++latestRequest;
      const isCurrent = () => !ac.signal.aborted && request === latestRequest;
      if (manual) setRefreshing(true);
      try {
        const s = await chatApi.side(threadId, ac.signal, headId);
        if (!isCurrent()) return;
        const tasks = Array.isArray(s?.tasks) ? s.tasks.filter(t => t.here) : [];
        hasLiveTaskRef.current = tasks.some(t => t.phase === 'running' || t.phase === 'queued' || Boolean(t.stopping));
        setLoaded({threadId, side: {
          topics: s?.topics ?? [],
          outline: s?.outline ?? [],
          memories: s?.memories ?? [],
          remembers: s?.remembers ?? [],
          remembers_total: s?.remembers_total ?? (s?.remembers?.length || 0),
          her: s?.her ?? {online: false, ever: false, last_seen_at: null, busy: false, line: ''},
          made: s?.made ?? [],
          tasks,
          tasks_sampled_at: s?.tasks_sampled_at || '',
          collaboration_receipts: (Array.isArray(s?.collaboration_receipts) ? s.collaboration_receipts : [])
            .filter(r => r && /^receipt:[1-9]\d*$/.test(r.id) && typeof r.title === 'string'
              && Object.hasOwn(RECEIPT_COPY, r.outcome)).slice(0, 3),
        }});
        setFailed(false);
      } catch (e: any) {
        if (isCurrent() && e?.name !== 'AbortError') {
          // 权限确认失效与网络故障不同：不能继续显示这段私有对话的旧快照。
          if ([401, 403, 404].includes(e?.status)) {
            setLoaded(current => current?.threadId === threadId ? null : current);
            hasLiveTaskRef.current = false;
          }
          setFailed(true);
        }
      } finally {
        if (isCurrent()) setRefreshing(false);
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
    // 工坊那边有变化（外壳收到 resource_changed 后转发）和网络恢复：不等下一次轮询，马上重取
    let pushTimer = 0;
    const onWorkshop = (ev: Event) => {
      const detail = (ev as CustomEvent<{collection?: string; reason?: string} | undefined>).detail;
      const collection = detail?.collection;
      const isResync = detail?.reason === 'space_resync' || collection === 'space_resync';
      const isWidgetSettled = collection === 'chat' && detail?.reason === 't3_widget_settled';
      if (collection && collection !== 'workshop' && !isWidgetSettled && !isResync) return;
      window.clearTimeout(pushTimer);
      pushTimer = window.setTimeout(() => { if (!document.hidden) void load(false); }, isResync ? 120 : 400);
    };
    if (typeof document !== 'undefined') document.addEventListener('visibilitychange', onVis);
    window.addEventListener('online', onVis);
    window.addEventListener('hakoniwa:resource-changed', onWorkshop);
    return () => {
      ac.abort();
      window.clearTimeout(timer);
      window.clearTimeout(pushTimer);
      if (typeof document !== 'undefined') document.removeEventListener('visibilitychange', onVis);
      window.removeEventListener('online', onVis);
      window.removeEventListener('hakoniwa:resource-changed', onWorkshop);
    };
  }, [threadId, headId, enabled, nonce]);

  // 两处共用同一份展示：断联只保留任务线索和既有回执，不能用旧快照断言仍在跑或仍需用户决定。
  let side = enabled && loaded?.threadId === threadId ? loaded.side : null;
  if ((failed || localOffline) && side?.tasks?.length) {
    side = {...side, tasks: side.tasks.map((t): BackgroundTask =>
      t.phase === 'done' || t.phase === 'failed' ? {...t, stoppable: false} :
        {...t, phase: 'stalled', status_text: '暂时连不上，进度待核对', stale: true,
          stoppable: false, needs_owner: false, detail: '', progress: null, progress_label: '', age_label: ''})};
  }
  return {side, failed, refreshing, refresh};
}

/** 说话栏保留还在跑、卡住、待处理，以及刚完工待验收的工坊在盯事务。 */
function composerTasks(tasks: BackgroundTask[]): BackgroundTask[] {
  const rank = (t: BackgroundTask) => t.needs_owner ? 0 : t.phase === 'running' ? 1
    : t.phase === 'queued' || t.phase === 'waiting' ? 2 : 3;
  return tasks.filter(t => t.phase !== 'done' || t.kind === 't3_watch').sort((a, b) => rank(a) - rank(b));
}

function summarizeTasks(tasks: BackgroundTask[]): string {
  const nRun = tasks.filter(t => t.phase === 'running' && !t.needs_owner).length;
  const nUnknown = tasks.filter(t => t.phase === 'stalled' && !t.needs_owner).length;
  const nBad = tasks.filter(t => t.phase === 'failed' && !t.needs_owner).length;
  const nOwner = tasks.filter(t => t.needs_owner).length;
  const nWait = tasks.filter(t => !t.needs_owner && (t.phase === 'waiting' || t.phase === 'queued')).length;
  const nCheck = tasks.filter(t => t.phase === 'done' && t.kind === 't3_watch').length;
  const parts: string[] = [];
  if (nOwner) parts.push(`${nOwner} 等你定`);
  if (nRun) parts.push(`${nRun} 进行中`);
  if (nWait) parts.push(`${nWait} 等候`);
  if (nUnknown) parts.push(`${nUnknown} 待核对`);
  if (nBad) parts.push(`${nBad} 失败`);
  if (nCheck) parts.push(`${nCheck} 待验收`);
  return parts.join(' · ') || `共 ${tasks.length} 项`;
}

// 在盯任务只标识工坊会话，不是原话引用；同名时也不往输入框里塞标题。
function workshopKey(t: BackgroundTask) {
  return t.t3_thread_id ? JSON.stringify([t.t3_env_id, t.t3_thread_id]) : t.id;
}

function WorkshopLink({task, tasks, onLeave}: {task: BackgroundTask; tasks: BackgroundTask[]; onLeave?: () => void}) {
  const {host, store, toast, hasTray} = useShared();
  const thread = task.t3_thread_id?.trim(), env = task.t3_env_id?.trim();
  if (!thread || !env || !host.openPage) return <span>无法定位工坊会话</span>;
  const same = tasks.filter(t => t.title === task.title && t.t3_thread_id);
  const keys = same.map(workshopKey).sort();
  const suffix = same.length > 1 ? ` · 同名 ${keys.indexOf(workshopKey(task)) + 1}/${keys.length}` : '';
  const label = [task.title, task.kind_label || task.project].filter(Boolean).join(' · ');
  return <button type="button" className="ask-link" aria-label={`查看工坊${suffix}：${label}`} onClick={() => {
    const now = store.getSnapshot();
    if (!now.pageActive) return;
    if (now.cardCheck || now.topic?.cardHead) return toast('先处理输入框里的卡片引用，再去工坊');
    if (now.draftFiles.length || hasTray()) return toast('输入框里还有附件，先留在这里');
    onLeave?.();
    host.openPage?.({page: 'workshop', thread_id: thread, env_id: env});
  }}>查看工坊{suffix}</button>;
}

function StopBgTaskButton({task, threadId, onStopped}: {task: BackgroundTask; threadId: number | null; onStopped: () => void}) {
  const {toast, store, stoppingBgKeys, stopBgTask} = useShared();
  const [localBusy, setLocalBusy] = useState(false);
  const tid = task.task_id;
  if (task.kind !== 'subconscious' || !tid || !task.stoppable || threadId == null) return null;
  const key = `${threadId}:${tid}`;
  const busy = Boolean(stoppingBgKeys?.has(key)) || localBusy;
  return <button type="button" className="ask-link" disabled={busy} aria-label={`停止后台任务：${task.title}`} onClick={async () => {
    if (busy) return;
    if (stopBgTask) {
      await stopBgTask(tid, threadId, onStopped);
      return;
    }
    setLocalBusy(true);
    try {
      const res = await chatApi.stopBackgroundTask(tid, threadId);
      if (store.getSnapshot().active.id !== threadId) return;
      if (res.stopped) toast(res.detail || '已取消，未执行');
      else if (res.ok && res.state === 'stopping') toast(res.detail || '已记录停止请求，等待后台回执');
      else toast(res.error || '未能停止该后台任务', 'error');
    } catch (err: any) {
      if (store.getSnapshot().active.id === threadId) {
        toast(err?.message || '停止请求未能送达，后台可能仍在运行', 'error');
      }
    } finally {
      setLocalBusy(false);
      onStopped();
    }
  }}>{busy ? '停止中…' : '停止'}</button>;
}

export function LiveTasksBar({tasks, sampledAt, refreshing, onRefresh, threadId = null}: {
  tasks: BackgroundTask[];
  sampledAt?: string;
  refreshing: boolean;
  onRefresh: () => void;
  threadId?: number | null;
}) {
  const {host} = useShared();
  const [open, setOpen] = useState(false);
  const live = composerTasks(tasks);
  const listRef = useRef<HTMLDivElement>(null);
  const order = open ? JSON.stringify(live.map(workshopKey)) : '';
  // 另一项插到前面时，React 会还原按钮焦点却保留旧滚动位置。只挪动明细，不抢对话焦点。
  useLayoutEffect(() => {
    const list = listRef.current;
    const button = list?.querySelector('button:focus-visible');
    if (!list || !button) return;
    const box = list.getBoundingClientRect(), b = button.getBoundingClientRect();
    if (b.bottom > box.bottom) list.scrollTop += b.bottom - box.bottom + 4;
    else if (b.top < box.top) list.scrollTop += b.top - box.top - 4;
  }, [order]);
  if (!live.length) return null;
  const primary = live[0];
  const pct = primary.progress != null ? Math.max(2, Math.min(100, Math.round(primary.progress * 100))) : null;
  const sampledAge = sampledAt ? agoText(sampledAt) : '';
  return <section className={`ask-tasks${open ? ' is-open' : ''}`} aria-label="后台任务进度">
    {/* 文件计数和等待时长仍可查阅；只有任务状态变化才更新实时播报。 */}
    <span role="status" aria-atomic="true" style={{position: 'absolute', width: 1, height: 1, clipPath: 'inset(50%)', overflow: 'hidden'}}>
      {`${live.length === 1 ? primary.title : '后台任务'}，${summarizeTasks(live)}`}
    </span>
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
      <div ref={listRef} className="ask-tasks-list" role="group" aria-label="后台任务明细" tabIndex={0}>
        {live.map(t => {
          const rowPct = t.progress != null ? Math.max(2, Math.min(100, Math.round(t.progress * 100))) : null;
          const canDecide = Boolean(t.deliverable_id && t.needs_owner && host.openDecide);
          return <div key={workshopKey(t)} className="ask-task-row">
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
              {(t.kind === 't3_watch' || t.t3_thread_id) && <WorkshopLink task={t} tasks={tasks} />}
              <StopBgTaskButton task={t} threadId={threadId} onStopped={onRefresh} />
              {canDecide && <button type="button" className="ask-link" aria-label={`去处理 ›：${t.title}`} onClick={() => host.openDecide?.()}>去处理 ›</button>}
            </div>
            {rowPct != null && <div className="ask-task-track" aria-hidden="true">
              <div className="ask-task-fill" data-phase={t.phase} style={{width: `${rowPct}%`}} />
            </div>}
          </div>;
        })}
      </div>
      <div className="ask-tasks-foot">
        <span>{live.some(t => t.phase === 'running' || t.phase === 'queued')
          ? '每 8 秒自动核对' : live.some(t => t.phase === 'stalled') ? '等待更新' : '当前无运行中任务'}</span>
        <span>{sampledAge ? `${sampledAge}核对` : ''}</span>
      </div>
    </>}
  </section>;
}

// ---------- 一段对话 ----------

/** 超过 4 秒还没取回数据时，在同一行补一个轻淡的「重试」，点一下直接打断挂死请求重拉 */
function SlowLoading({text, onRetry}: {text: string; onRetry: () => void}) {
  const [slow, setSlow] = useState(false);
  useEffect(() => {
    setSlow(false);
    const t = window.setTimeout(() => setSlow(true), 4000);
    return () => window.clearTimeout(t);
  }, [text]);
  return <>{text}{slow && <> <button type="button" className="ask-link" onClick={onRetry}>重试</button></>}</>;
}

function Conversation({
  snap, narrow, touch, leftOpen, onToggleLeft, rightOpen, onToggleRight, onOpenDrawer, onOpenHer, herDrawerOpen, sideState,
  workbenchTask, workbenchAllTasks, focusedDeliverable, onClearFocusedDeliverable, onStepTask, onBackToTaskList, onOpenOriginChat,
}: {
  snap: AskSnapshot; narrow: boolean; touch: boolean; leftOpen: boolean; onToggleLeft: () => void; rightOpen: boolean; onToggleRight?: () => void; onOpenDrawer: () => void; onOpenHer?: () => void; herDrawerOpen?: boolean; sideState: SideState;
  workbenchTask?: TaskThreadSummary;
  workbenchAllTasks?: TaskThreadSummary[];
  focusedDeliverable?: {threadId: number; generation?: number; item: TaskDeliverable} | null;
  onClearFocusedDeliverable?: () => void;
  onStepTask?: (threadId: number) => void;
  onBackToTaskList?: () => void;
  onOpenOriginChat?: () => void;
}) {
  const {store, toast, nijikaThread, host, tasksState, eventMode, openTaskThread, applySuggestion} = useShared();
  const {active} = snap;
  const isTaskThread = active.threadInfo?.thread_kind === 'task';
  const liveTask = active.id != null ? tasksState.byThreadId.get(active.id) : undefined;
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
      const said = appendText(message);
      if (isTaskThread && active.id != null && (active.running || liveTask?.raw_status === 'running')) {
        const targetTid = active.id;
        const targetMid = liveTask?.active_message_id ?? active.threadInfo?.task_active_message_id ?? null;
        if (isStopTaskPrompt(said)) {
          await tasksState.stopTask(targetTid, targetMid);
          return;
        }
        if (!active.running && !files.length && said) {
          try {
            const steered = await chatApi.steerTask(targetTid, said);
            if (steered.ok) {
              toast('已补充到正在执行的任务中', 'info');
              tasksState.refresh();
              store.refresh();
              return;
            }
          } catch (err: any) {
            // 红队 P1-3：409（含 steer_unconfirmed）绝不静默转成 store.send 错发到其他会话，保留草稿让用户确认
            saveDraft(draftKeyOf(targetTid), said);
            toast(err?.status === 409 ? '任务状态刚刚变化，未自动重发，草稿已保留' : (err?.message || '插话发送失败，草稿已保留'), 'error');
            tasksState.refresh();
            store.refresh();
            return;
          }
        }
      }
      store.send(said, files);
    },
    onEdit: async (message) => { if (message.sourceId) store.edit(message.sourceId, appendText(message)); },
    onReload: async (_parentId, config) => { if (config.sourceId) store.regenerate(config.sourceId); },
    onCancel: async () => store.stop(),
    adapters: nijikaThread ? {attachments: attachmentAdapter} : {},
  });

  const empty = !active.nodes.length;
  const activePinned = snap.pinned.find(t => t.id === active.id);
  const mainThreadId = snap.pinned.find(t => t.pin === 'main')?.id ?? active.threadInfo?.parent_thread_id ?? null;
  const backToMain = () => {
    if (mainThreadId != null) store.open(mainThreadId);
    else store.open(null);
  };
  const cardName = active.persona && active.persona.id !== 'nijika' ? active.persona.name : '';
  const title = isTaskThread
    ? (liveTask?.title || active.threadInfo?.title || '任务次对话')
    : (cardName || activePinned?.title || snap.threads.find(t => t.id === active.id)?.title || '新话题');
  const isMain = activePinned?.pin === 'main';
  const canOpenVoiceCall = Boolean(
    active.id != null
    && Number.isInteger(active.id)
    && active.id > 0
    && active.voiceEligible
    && !isTaskThread
    && !host.isReadOnly?.()
    && !snap.localOffline,
  );
  const voiceCallHref = canOpenVoiceCall ? `/static/space/voice-call.html?thread=${active.id}` : null;
  const taskStopping = active.id != null && (Boolean(liveTask?.stopping) || tasksState.stoppingIds.has(active.id));
  return <AssistantRuntimeProvider runtime={runtime}>
    <AttachErrors toast={toast} />
    <ComposerPrimitive.AttachmentDropzone className="ask-main" data-empty={empty && !active.loading && !active.error ? '1' : undefined}>
      {narrow && <header className="ask-bar">
        <button type="button" className="ask-tool" aria-label="对话列表" onClick={onOpenDrawer}><Icon name="list" /></button>
        <span className="ask-bar-title">{title}</span>
        <div className="ask-bar-acts">
          {voiceCallHref && <a className="ask-tool" href={voiceCallHref} aria-label="进入耳机语音对话" title="耳机语音对话"><Icon name="headphones" /></a>}
          <button type="button" className="ask-tool" aria-label="新开话题" title="新开话题" onClick={() => store.open(null)}><Icon name="plus" /></button>
          {onOpenHer && <button type="button" className="ask-tool" aria-label="打开上下文面板" title="上下文"
            aria-expanded={Boolean(herDrawerOpen)} onClick={onOpenHer}><Icon name="panel" /></button>}
        </div>
      </header>}
      {workbenchTask ? (
        <TaskDetailTopBar
          task={workbenchTask}
          allTasks={workbenchAllTasks ?? []}
          running={active.running}
          stopping={taskStopping}
          onBackToList={onBackToTaskList}
          onStepTask={(tid) => onStepTask?.(tid)}
          onOpenOriginChat={() => (onOpenOriginChat ? onOpenOriginChat() : backToMain())}
          onStop={() => { void tasksState.stopTask(workbenchTask.thread_id, workbenchTask.active_message_id ?? active.threadInfo?.task_active_message_id); }}
        />
      ) : isTaskThread && active.threadInfo ? (
        <TaskThreadHeader
          threadInfo={active.threadInfo}
          liveTask={liveTask}
          running={active.running}
          stopping={taskStopping}
          onBackToMain={backToMain}
          onStop={() => { if (active.id != null) void tasksState.stopTask(active.id, liveTask?.active_message_id ?? active.threadInfo?.task_active_message_id); }}
        />
      ) : narrow ? (
        <TaskCapsuleBar
          state={tasksState}
          activeThreadId={active.id}
          onOpenTask={openTaskThread}
          onOpenHistory={onOpenDrawer}
          onQuickLaunch={(prompt, mode) => applySuggestion(prompt, mode)}
          eventMode={eventMode}
          showHistoryButton={false}
          readOnly={Boolean(host.isReadOnly?.())}
        />
      ) : (
        <header className="ask-center-head">
          <div className="ask-center-left">
            {!leftOpen && (
              <button type="button" className="ask-tool" aria-label="展开左侧栏" title="展开会话与任务侧栏" onClick={onToggleLeft}>
                <Icon name="list" />
              </button>
            )}
          </div>
          <div className="ask-center-title">
            {activePinned?.pin && activePinned.pin !== 'main' ? (
              <>
                <span className="ask-sb-chan-hash" aria-hidden="true">#</span>
                <span>{title}</span>
                <span className="ask-center-tag">常驻频道</span>
              </>
            ) : (
              <>
                <span className="ask-center-dot" aria-hidden="true" />
                <span>{title}</span>
              </>
            )}
          </div>
          <div className="ask-center-right">
            {voiceCallHref && (
              <a className="ask-call-pill" href={voiceCallHref} aria-label="进入耳机语音对话" title="给小夏打电话">
                <Icon name="headphones" />
                <span>通话</span>
              </a>
            )}
            {onToggleRight && !rightOpen && (
              <button type="button" className="ask-tasks-toggle-pill" aria-label="展开右侧脉络面板" title="展开当前对话脉络与后台进度（⌃⌘I）" onClick={onToggleRight}>
                <span>脉络{tasksState.counts.total_active > 0 ? ` · ${tasksState.counts.total_active}` : ''}</span>
                {tasksState.counts.waiting_user > 0 && <span className="ask-pill-dot" aria-hidden="true" />}
              </button>
            )}
          </div>
        </header>
      )}
      {empty && !workbenchTask ? <div className="ask-blank">
        {active.error
          ? <p className="ask-error" role="alert"><span>这段对话没取到：{active.error}</span><button type="button" className="ask-link" onClick={() => store.retryLoad()}>重试</button></p>
          : active.loading ? <p className="ask-note" role="status"><SlowLoading text="正在取这段对话…" onRetry={() => store.retryLoad()} /></p>
            : <>
              {(!narrow || !cardName) && <h1 className="ask-hello">{cardName || (isMain ? '小夏在这儿呢' : '想聊点什么？')}</h1>}
              {!cardName && <p className="ask-hello-hint">{isMain ? '什么都可以跟她说，这一段会一直留着' : '单开一段新话题；回车发送，Esc 停止'}</p>}
              {!cardName && !host.isReadOnly?.() && <div className="ask-quick-links" aria-label="快捷派单">
                <button type="button" className="ask-quick-link" onClick={() => applySuggestion('帮我起一个独立任务：查一下最近 3 天需要我回复的重要邮件，整理成优先级表格，并为最紧急的那封起草一版回复草稿供我审阅（绝不发送）。', 'send')}>
                  <span className="ask-quick-arrow" aria-hidden="true">↗</span>
                  <span className="ask-quick-text">整理近 3 天重要邮件优先级并起草回复</span>
                  <span className="ask-quick-meta">邮件专才</span>
                </button>
                <button type="button" className="ask-quick-link" onClick={() => applySuggestion('帮我起一个独立任务：结合我这周的日程、账目和近期记录，梳理一份本周重点复盘简报和下周需要提前准备的事项清单。', 'send')}>
                  <span className="ask-quick-arrow" aria-hidden="true">↗</span>
                  <span className="ask-quick-text">盘点本周日程、账目与重点复盘简报</span>
                  <span className="ask-quick-meta">复盘</span>
                </button>
                <button type="button" className="ask-quick-link" onClick={() => applySuggestion('帮我起一个独立任务：', 'fill')}>
                  <span className="ask-quick-arrow" aria-hidden="true">↗</span>
                  <span className="ask-quick-text">派 Kettu 工坊改造或发起深度调研…</span>
                  <span className="ask-quick-meta">工坊</span>
                </button>
              </div>}
            </>}
      </div> : <ThreadPrimitive.Root className="ask-thread">
        <ThreadPrimitive.Viewport className="ask-viewport">
          <div className="ask-col">
            {workbenchTask && (
              <TaskDetailHero
                task={workbenchTask}
                stopping={taskStopping}
                focusedDeliverable={focusedDeliverable ?? null}
                onClearFocusedDeliverable={() => onClearFocusedDeliverable?.()}
              />
            )}
            {active.hasMore && <button type="button" className="ask-earlier" disabled={active.loadingEarlier}
              onClick={() => void store.loadEarlierMessages()}>
              {active.loadingEarlier ? '正在取更早的对话…' : '加载更早的对话'}
            </button>}
            {empty && workbenchTask && active.error && (
              <p className="ask-error" role="alert">
                <span>这段任务对话没取到：{active.error}</span>
                <button type="button" className="ask-link" onClick={() => store.retryLoad()}>重试</button>
              </p>
            )}
            {empty && workbenchTask && !active.error && active.loading && (
              <p className="ask-note" role="status"><SlowLoading text="正在取任务对话记录…" onRetry={() => store.retryLoad()} /></p>
            )}
            <ThreadPrimitive.Messages components={MESSAGE_COMPONENTS} />
          </div>
        </ThreadPrimitive.Viewport>
        <ThreadPrimitive.ScrollToBottom className="ask-latest" aria-label="回到最新"><Icon name="arrowDown" /></ThreadPrimitive.ScrollToBottom>
      </ThreadPrimitive.Root>}
      <div className="ask-foot">
        <LiveTasksBar tasks={sideState.side?.tasks ?? []} sampledAt={sideState.side?.tasks_sampled_at}
          refreshing={sideState.refreshing} onRefresh={sideState.refresh} threadId={active.id} />
        <Composer snap={snap} touch={touch} uploads={uploads} voiceCallHref={null} />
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
  const isCustomChannel = Boolean(thread.pin && thread.pin.startsWith('ch:'));
  const fixed = Boolean(thread.pin) && !isCustomChannel;   // 仅锁定系统主对话；自定义常驻频道支持改名与归档
  const {store} = useShared();
  const [renaming, setRenaming] = useState(false);
  const [archiving, setArchiving] = useState(false);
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
        {isCustomChannel && <span className="ask-sb-chan-hash" aria-hidden="true">#</span>}
        {threadName(thread)}
        {speakerLabel(thread.by) && <span className="ask-row-by">{speakerLabel(thread.by)}</span>}
      </span>
      {thread.hit && <span className="ask-row-hit">{thread.hit}</span>}
    </button>
    {!fixed && <span className="ask-row-acts">
      {!thread.archived && <button type="button" className="ask-row-act" aria-label={`改名：${threadName(thread)}`} title="改名" onClick={() => { skipBlur.current = false; setRenaming(true); }}><Icon name="pencil" /></button>}
      <button type="button" className="ask-row-act" disabled={archiving} aria-label={`${thread.archived ? '找回' : '归档'}：${threadName(thread)}`} title={thread.archived ? '找回' : '归档'}
        onClick={() => { if (archiving) return; setArchiving(true); void store.setArchived(thread.id, !thread.archived).finally(() => setArchiving(false)); }}><Icon name={thread.archived ? 'unarchive' : 'archive'} /></button>
    </span>}
  </div>;
}

function Sidebar({
  snap, viewMode, onSelectView, suggestionsCount, deliverablesCount, workshopSessions, onPicked, onCollapse,
}: {
  snap: AskSnapshot;
  viewMode: AskViewMode;
  onSelectView: (mode: AskViewMode) => void;
  suggestionsCount: number;
  deliverablesCount: number;
  workshopSessions: WorkshopSessionsState;
  onPicked?: () => void;
  onCollapse?: () => void;
}) {
  const {store,host,toast,nijikaThread,tasksState} = useShared();
  const [text, setText] = useState(snap.query);
  const [creatingChan, setCreatingChan] = useState(false);
  const [chanDraft, setChanDraft] = useState('');
  const [chanSaving, setChanSaving] = useState(false);
  const groups = useMemo(() => groupThreads(snap.threads), [snap.threads]);
  const activeId = snap.active.id;
  const fresh = viewMode === 'chat' && activeId == null && !snap.active.nodes.length;
  const mainPin = snap.pinned.find(t => t.pin === 'main');
  const channelPins = snap.pinned.filter(t => t.pin !== 'main');
  const taskAttentionCount = tasksState.counts.waiting_user + tasksState.counts.running + suggestionsCount;
  const openMainChat = () => {
    onSelectView('chat');
    if (mainPin) store.open(mainPin.id);
    else if (snap.active.threadInfo?.thread_kind === 'task') store.open(null);
    onPicked?.();
  };
  const onThreadPicked = () => {
    onSelectView('chat');
    onPicked?.();
  };
  const submitChannel = async () => {
    const name = chanDraft.trim();
    if (!name || chanSaving) return;
    setChanSaving(true);
    try {
      const res = await chatApi.createChannel(name);
      setChanDraft('');
      setCreatingChan(false);
      store.refresh();
      if (res?.thread?.id) {
        onSelectView('chat');
        store.open(res.thread.id);
        onPicked?.();
      }
      toast(`已建常驻频道「${name}」`);
    } catch (err: any) {
      toast(err?.message || '没建成功，再试一次', 'error');
    } finally {
      setChanSaving(false);
    }
  };

  return <nav className="ask-threads" aria-label="对话与工作区导航">
    <div className="ask-sb-top">
      {onCollapse && (
        <button type="button" className="ask-tool" aria-label="收起左侧栏" title="收起侧栏" onClick={onCollapse}>
          <Icon name="panel" />
        </button>
      )}
      <label className="ask-search ask-sb-search">
        <Icon name="search" />
        <input type="search" value={text} placeholder="搜索" aria-label="搜索对话" enterKeyHint="search" autoComplete="off"
          onChange={e => { setText(e.target.value); store.search(e.target.value); }} />
      </label>
      <button type="button" className={`ask-tool${fresh ? ' is-active' : ''}`} aria-label={snap.pinned.length > 0 ? '新开话题' : '新对话'} title="新开话题"
        onClick={() => { onSelectView('chat'); store.open(null); onPicked?.(); }}>
        <Icon name="plus" />
      </button>
    </div>

    {!snap.query && (
      <div className="ask-nav-primary" aria-label="主要视图">
        <button
          type="button"
          className={`ask-nav-item${viewMode === 'chat' && (activeId === mainPin?.id || (!mainPin && snap.active.threadInfo?.thread_kind !== 'task')) ? ' is-active' : ''}`}
          aria-current={viewMode === 'chat' && activeId === mainPin?.id ? 'page' : undefined}
          onClick={openMainChat}
        >
          <span className="ask-nav-ico" aria-hidden="true"><Icon name="spark" /></span>
          <span className="ask-nav-label">小夏</span>
          {mainPin?.unread && activeId !== mainPin.id && <span className="ask-nav-dot" aria-hidden="true" />}
        </button>
        {nijikaThread && (
          <>
            <button
              type="button"
              className={`ask-nav-item${viewMode === 'tasks' ? ' is-active' : ''}`}
              aria-current={viewMode === 'tasks' ? 'page' : undefined}
              onClick={() => { onSelectView('tasks'); onPicked?.(); }}
            >
              <span className="ask-nav-ico" aria-hidden="true">
                <svg viewBox="0 0 18 18" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.6">
                  <circle cx="4.5" cy="5.2" r="1.8" /><path d="M8.5 5.2h6.5" strokeLinecap="round" />
                  <circle cx="4.5" cy="12.6" r="1.8" /><path d="M8.5 12.6h6.5" strokeLinecap="round" />
                </svg>
              </span>
              <span className="ask-nav-label">任务</span>
              {tasksState.counts.waiting_user > 0 && <span className="ask-nav-dot is-wait" title="需要你输入" />}
              {taskAttentionCount > 0 && <span className="ask-nav-badge">{taskAttentionCount}</span>}
            </button>
            <button
              type="button"
              className={`ask-nav-item${viewMode === 'deliverables' ? ' is-active' : ''}`}
              aria-current={viewMode === 'deliverables' ? 'page' : undefined}
              onClick={() => { onSelectView('deliverables'); onPicked?.(); }}
            >
              <span className="ask-nav-ico" aria-hidden="true">
                <svg viewBox="0 0 18 18" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.6">
                  <rect x="3" y="3" width="5" height="5" rx="1.2" /><rect x="10" y="3" width="5" height="5" rx="1.2" />
                  <rect x="3" y="10" width="5" height="5" rx="1.2" /><rect x="10" y="10" width="5" height="5" rx="1.2" />
                </svg>
              </span>
              <span className="ask-nav-label">成品</span>
              {deliverablesCount > 0 && <span className="ask-nav-badge">{deliverablesCount}</span>}
            </button>
          </>
        )}
      </div>
    )}

    {!snap.query && nijikaThread && (
      <section className="ask-group is-pinned" aria-label="常驻频道">
        <div className="ask-sb-sec-head">
          <h2 className="ask-group-label">常驻频道</h2>
          {!host.isReadOnly?.() && (
            <button
              type="button"
              className="ask-sb-sec-act"
              title="新建长期领地频道（如 卡牌生意 / 学业面谈 / 煤炉）"
              onClick={() => setCreatingChan((v) => !v)}
            >
              {creatingChan ? '取消' : '+ 新建'}
            </button>
          )}
        </div>
        {creatingChan && (
          <form className="ask-sb-chan-add" onSubmit={(e) => { e.preventDefault(); void submitChannel(); }}>
            <input
              type="text"
              maxLength={48}
              value={chanDraft}
              disabled={chanSaving}
              placeholder="输入频道名，如「卡牌生意」…"
              aria-label="新常驻频道名称"
              autoFocus
              onChange={(e) => setChanDraft(e.target.value)}
              onKeyDown={(e) => { if (e.key === 'Escape') { e.preventDefault(); setCreatingChan(false); } }}
            />
          </form>
        )}
        {channelPins.map(t => <ThreadRow key={t.id} thread={t} active={viewMode === 'chat' && t.id === activeId} onPicked={onThreadPicked} />)}
        {!channelPins.length && !creatingChan && (
          <p className="ask-sb-chan-hint">按主题建长期领地，上下文不混进主对话</p>
        )}
      </section>
    )}
    {!snap.query && nijikaThread && host.openPage && (
      <SidebarWorkshopSessions
        state={workshopSessions}
        onOpenSession={(s) => {
          onPicked?.();
          host.openPage?.({page: 'workshop', thread_id: s.thread_id, env_id: s.environment_id});
        }}
        onOpenAll={() => {
          onPicked?.();
          host.openPage?.({page: 'workshop'});
        }}
      />
    )}
    {nijikaThread && <SavedWorks host={host} store={store} toast={toast} onPicked={onThreadPicked}/>}
    {groups.map(g => <section key={g.label} className="ask-group" aria-label={g.label}>
      <h2 className="ask-group-label">{g.label}</h2>
      {g.threads.map(t => <ThreadRow key={t.id} thread={t} active={viewMode === 'chat' && t.id === activeId} onPicked={onThreadPicked} />)}
    </section>)}
    {!groups.length && (snap.query || !snap.pinned.length) && <p className="ask-threads-note" role="status">
      {snap.threadsState === 'loading' || snap.searching
        ? <SlowLoading text="正在找…" onRetry={() => store.retryLoad()} />
        : snap.threadsState === 'failed'
          ? <>没取到 <button type="button" className="ask-link" onClick={() => store.retryLoad()}>重试</button></>
          : snap.query ? '没找到' : '还没有其他话题'}
    </p>}
    {snap.more && <button type="button" className="ask-more" onClick={() => void store.loadMore()}>再多看一些</button>}
    {!snap.query && <button type="button" className="ask-more" aria-expanded={snap.archived != null}
      onClick={() => (snap.archived ? store.hideArchived() : void store.loadArchived())}>已归档</button>}
    {snap.archived && <section className="ask-group" aria-label="已归档">
      {snap.archived.map(t => <ThreadRow key={t.id} thread={t} active={viewMode === 'chat' && t.id === activeId} onPicked={onThreadPicked} />)}
      {snap.archivedMore && <button type="button" className="ask-more" onClick={() => void store.loadArchived()}>更早的归档</button>}
      {!snap.archived.length && !snap.archivedMore && <p className="ask-threads-note">没有归档的对话</p>}
    </section>}
  </nav>;
}

// ---------- 浮层：都用原生 dialog。Esc、焦点圈定、点外面关由浏览器管；壳的「回到上一层」见到开着的 dialog 也会先让它关 ----------

// 同页内存里的缩略图即使已失效仍能再次显示。主动看大图时向原站复核，解码成功再提供下载。
function ImagePreview({src, name, close}: {src: string; name: string; close: () => void}) {
  const [attempt, retry] = useState(0);
  const [url, setUrl] = useState('');
  const [error, setError] = useState('');
  const closeRef = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    const ac = new AbortController();
    let objectUrl = '';
    const timer = window.setTimeout(() => { ac.abort(); setError('图片加载超时'); }, 15000);
    void (async () => {
      try {
        const response = await fetch(src, {mode: 'same-origin', cache: 'no-cache', redirect: 'error', signal: ac.signal});
        if (!response.ok) {
          if (!ac.signal.aborted) setError(response.status === 404 ? '暂时找不到这张图' :
            [401, 403].includes(response.status) ? '请确认箱庭登录状态和访问权限' : '图片暂时打不开');
          return;
        }
        const blob = await response.blob();
        if (ac.signal.aborted) return;
        const img = new Image();
        img.src = objectUrl = URL.createObjectURL(blob);
        await img.decode();
        if (!ac.signal.aborted) setUrl(objectUrl);
      } catch {
        if (!ac.signal.aborted) setError('图片暂时打不开');
      } finally { window.clearTimeout(timer); }
    })();
    return () => { ac.abort(); window.clearTimeout(timer); if (objectUrl) URL.revokeObjectURL(objectUrl); };
  }, [src, attempt]);
  return <>
    <button ref={closeRef} type="button" className="ask-lightbox-x" aria-label="关闭" onClick={close}><Icon name="close" /></button>
    {url ? <>
      {/* 2026-11-16：点图也退出，避免在主屏 App 中打开后回不来。 */}
      <img src={url} alt={name} onClick={close} />
      <a className="ask-lightbox-save" href={src} download>下载</a>
    </> : <div role="status">
      {error || '正在打开图片…'} {error && <button type="button" className="ask-pill is-primary" onClick={() => {
        closeRef.current?.focus({preventScroll: true});
        setError(''); retry(n => n + 1);
      }}>重试</button>}
    </div>}
  </>;
}

function Modal({open, onClose, className, label, children}: {open: boolean; onClose: () => void; className: string; label: string; children: ReactNode}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dlg = ref.current;
    if (!dlg) return;
    if (open && !dlg.open) {
      dlg.showModal();
      if (className.includes('ask-drawer')) dlg.focus({preventScroll: true});
    } else if (!open && dlg.open) dlg.close();
  }, [open, className]);
  return <dialog ref={ref} tabIndex={-1} className={className} aria-label={label} onClose={onClose}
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

// ---------- 「她这边」（计划阶段 2.6；用户 11-16 在两版里选了「A 右侧面板」，年轮 ref） ----------
// 照 Grok Bot 的右边一栏：这段对话带着的页面、她挂着的事、她的电脑、她做过的东西。可收起，记住开关（只记在这台浏览器里）。
// 字浮在壁纸上，没有底和框（样板 4）；右边压一层很淡的暗纱让字看得清。

const LEFT_KEY = 'hk.ask.left-side';
const readLeftOpen = () => { try { return localStorage.getItem(LEFT_KEY) !== '0'; } catch { return true; } };
const writeLeftOpen = (open: boolean) => { try { localStorage.setItem(LEFT_KEY, open ? '1' : '0'); } catch { /* ignore */ } };
const SIDE_KEY = 'hk.ask.her-side.v4';
const readSideOpen = () => { try { return localStorage.getItem(SIDE_KEY) === '1'; } catch { return false; } };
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
function HerSidePanel({sideState, away, onClose, inDrawer, localOffline = false, threadId = null}: {sideState: SideState; away: ReturnType<typeof useAwayDigest>; onClose: () => void; inDrawer?: boolean; localOffline?: boolean; threadId?: number | null}) {
  const {host, store, tasksState, eventMode, openTaskThread, applySuggestion} = useShared();
  const [railTab, setRailTab] = useState<'tasks' | 'context'>('tasks');
  const {side, failed} = sideState;
  const tasks = side?.tasks ?? [];
  const activeCount = tasksState.counts.waiting_user + tasksState.counts.running;
  return <aside className="ask-her ask-duet-rail" aria-label="Tasks 与上下文">
    <header className="ask-her-top">
      <div className="ask-rail-switcher" role="tablist" aria-label="右侧栏视图">
        <button type="button" role="tab" aria-selected={railTab === 'tasks'} className={`ask-rail-tab${railTab === 'tasks' ? ' is-active' : ''}`} onClick={() => setRailTab('tasks')}>
          <span>Tasks</span>
          {activeCount > 0 && <span className="ask-pill-dot" aria-hidden="true" />}
        </button>
        <button type="button" role="tab" aria-selected={railTab === 'context'} className={`ask-rail-tab${railTab === 'context' ? ' is-active' : ''}`} onClick={() => setRailTab('context')}>
          <span>上下文</span>
        </button>
      </div>
      <button type="button" className="ask-tool" aria-label={inDrawer ? '关闭右侧面板' : '收起右侧面板'}
        title={inDrawer ? '关闭' : '收起'} onClick={onClose}><Icon name={inDrawer ? 'close' : 'panel'} /></button>
    </header>
    {railTab === 'tasks' ? (
      <DuetTasksRail
        state={tasksState}
        eventMode={eventMode}
        activeThreadId={threadId}
        onOpenTask={(tid) => { openTaskThread(tid); if (inDrawer) onClose(); }}
        onQuickSpawn={(text) => { applySuggestion(text, 'send'); if (inDrawer) onClose(); }}
        readOnly={Boolean(host.isReadOnly?.())}
      />
    ) : <>
    {localOffline ? <p className="ask-her-note" role="status">当前网络已断开，恢复连接后自动更新</p> : <>
      {failed && !side && <p className="ask-her-note" role="status">这一栏没取到，过一会儿自己再试</p>}
      {failed && side && <p className="ask-her-note" role="status">连不上，下面可能不是最新的</p>}
    </>}
    {side && side.topics.length > 0 && <section className="ask-her-sec" aria-label="这段对话带着">
      <h3 className="ask-her-h">这段对话带着</h3>
      {side.topics.map(t => <p key={t.label} className="ask-her-topic">{t.label}</p>)}
    </section>}
    {tasks.length > 0 && <section className="ask-her-sec" aria-label="后台动态">
      <h3 className="ask-her-h">后台动态</h3>
      {tasks.map(t => {
        const pct = t.progress != null ? Math.max(2, Math.min(100, Math.round(t.progress * 100))) : null;
        return <div key={workshopKey(t)} className="ask-her-task" title={t.detail ? `${t.title} · ${t.detail}` : t.title}>
          <div className="ask-her-task-top">
            <span className="ask-task-dot" data-phase={t.phase} aria-hidden="true" />
            <span className="ask-her-name">{t.title}</span>
            {t.age_label && <span className="ask-her-meta">{t.age_label}</span>}
          </div>
          <div className="ask-her-task-sub">
            <span className="ask-tasks-state" data-phase={t.phase}>{t.status_text}</span>
            {t.detail && <> · {t.detail}</>}
            {(t.kind === 't3_watch' || t.t3_thread_id) && <> · <WorkshopLink task={t} tasks={tasks} onLeave={inDrawer ? onClose : undefined} /></>}
            {t.kind === 'subconscious' && t.stoppable && threadId != null && <> · <StopBgTaskButton task={t} threadId={threadId} onStopped={sideState.refresh} /></>}
          </div>
          {pct != null && <div className="ask-task-track" aria-hidden="true">
            <div className="ask-task-fill" data-phase={t.phase} style={{width: `${pct}%`}} />
          </div>}
        </div>;
      })}
    </section>}
    {Boolean(side?.collaboration_receipts?.length) && <section className="ask-her-sec" aria-label="这段对话的工作回执">
      <h3 className="ask-her-h">工作回执</h3>
      {side?.collaboration_receipts?.map(r => <div key={r.id} className="ask-her-task">
        <div className="ask-her-task-top"><span className="ask-her-name">{r.title}</span>
          <span className="ask-her-meta">{dayText(r.updated_at)}</span></div>
        <div className="ask-her-task-sub">{r.outcome === 'previous_goal' && r.stale_stop_requested === true && '已记录叫停，但这不是停止确认。'}{RECEIPT_COPY[r.outcome]}</div>
        {r.files?.filter(f => f?.file_id).map(f => <a key={f.file_id} className="ask-link" href={attachmentHref(fileUrl(f.file_id))}
          target="_blank" rel="noopener noreferrer">{f.name || '打开成果'}</a>)}
      </div>)}
    </section>}
    {side && side.outline && side.outline.length > 0 && <section className="ask-her-sec" aria-label="聊到哪了">
      <h3 className="ask-her-h">聊到哪了</h3>
      {side.outline.map(item => <button key={item.message_id} type="button" className="ask-her-row is-link" title={item.summary}
        onClick={() => {
          jumpToMessage(store, item.message_id);
          if (inDrawer) onClose();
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
    <AwayDigest digest={away} />
    {side && side.made.length > 0 && <section className="ask-her-sec" aria-label="最近动态">
      <h3 className="ask-her-h">最近动态</h3>
      {side.made.map(m => <button key={m.slug || m.file_id} type="button" className="ask-her-row is-link" title={m.name}
        onClick={() => {
          if (m.kind === 'page' && m.slug) { if (inDrawer) onClose(); host.openCreation?.(m.slug); }
          else if (m.file_id) { if (inDrawer) onClose(); window.open(attachmentHref(fileUrl(m.file_id)), '_blank', 'noopener'); }
        }}>
        <span className="ask-her-name">{m.name || '没起名的文件'}</span><span className="ask-her-meta">{dayText(m.at)}</span>
      </button>)}
    </section>}
    </>}
  </aside>;
}

// ---------- 整页 ----------

function App({store, toast, host, composerTakeRef}: {store: AskStore; toast: Toast; host: AskHost; composerTakeRef: {current: TakeComposer | null}}) {
  const snap = useSyncExternalStore(store.subscribe, store.getSnapshot);
  const working = snap.topic?.working && snap.topic.scope.area === 'sanctuary' ? snap.topic.scope.object.slice(5) : undefined;
  const narrow = useMedia('(max-width: 760px)') || Boolean(working);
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
          ...(qp.get('play') ? {play: qp.get('play')!} : {}),
          ...(qp.get('item') ? {item: qp.get('item')!} : {}),
          ...(qp.get('bring') ? {bring: qp.get('bring')!} : {}),
          ...(qp.get('q') ? {q: qp.get('q')!} : {}),
          ...(workRaw && Number(workRaw) > 0 ? {work_id: Number(workRaw)} : {}),
        });
        return true;
      }
    } catch { /* 非法链接忽略 */ }
    return false;
  }, [host]);
  useEffect(() => { setDeepLinkOpener(handleDeepLink); return () => setDeepLinkOpener(null); }, [handleDeepLink]);
  const rootRef = useRef<HTMLDivElement>(null);
  const suggestionRef = useRef<ApplySuggestion | null>(null);
  const pendingDispatchRef = useRef<{text: string; mode: 'fill' | 'send'} | null>(null);
  const applySuggestion = useCallback<ApplySuggestion>((text, mode) => {
    if (suggestionRef.current) suggestionRef.current(text, mode);
    else pendingDispatchRef.current = {text, mode};
  }, []);
  const registerSuggestion = useCallback((fn: ApplySuggestion | null) => {
    suggestionRef.current = fn;
    if (fn && pendingDispatchRef.current) {
      const p = pendingDispatchRef.current;
      pendingDispatchRef.current = null;
      window.setTimeout(() => fn(p.text, p.mode), 40);
    }
  }, []);
  useEffect(() => {
    const onDeskDispatch = (ev: Event) => {
      const detail = (ev as CustomEvent)?.detail;
      const text = typeof detail?.text === 'string' ? detail.text : '';
      if (!text) return;
      applySuggestion(text, detail?.autoSend === false ? 'fill' : 'send');
    };
    window.addEventListener('hk-desk-dispatch', onDeskDispatch);
    return () => window.removeEventListener('hk-desk-dispatch', onDeskDispatch);
  }, [applySuggestion]);
  const registerComposerTake = useCallback((fn: TakeComposer | null) => { composerTakeRef.current = fn; }, [composerTakeRef]);
  const [stoppingBgKeys, setStoppingBgKeys] = useState<Set<string>>(() => new Set());
  const stoppingBgRef = useRef<Set<string>>(new Set());
  const stopBgTask = useCallback(async (taskId: number, threadId: number, onDone: () => void) => {
    const key = `${threadId}:${taskId}`;
    if (stoppingBgRef.current.has(key)) return;
    stoppingBgRef.current.add(key);
    setStoppingBgKeys(new Set(stoppingBgRef.current));
    try {
      const res = await chatApi.stopBackgroundTask(taskId, threadId);
      if (store.getSnapshot().active.id !== threadId) return;
      if (res.stopped) toast(res.detail || '已取消，未执行');
      else if (res.ok && res.state === 'stopping') toast(res.detail || '已记录停止请求，等待后台回执');
      else toast(res.error || '未能停止该后台任务', 'error');
    } catch (err: any) {
      if (store.getSnapshot().active.id === threadId) {
        toast(err?.message || '停止请求未能送达，后台可能仍在运行', 'error');
      }
    } finally {
      stoppingBgRef.current.delete(key);
      setStoppingBgKeys(new Set(stoppingBgRef.current));
      onDone();
    }
  }, [store, toast]);
  const nijikaThread = snap.active.id == null || snap.active.persona?.id === 'nijika';
  const tasksEnabled = snap.pageActive && !host.isReadOnly?.() && !snap.localOffline;
  const tasksState = useChatTasks(tasksEnabled, toast);
  const eventMode = useEventTasksMode(tasksEnabled, toast);
  const workbench = useWorkbenchData(tasksEnabled, tasksState.tasks);
  const workshopSessions = useWorkshopSessions(tasksEnabled);
  const [viewMode, setViewMode] = useState<AskViewMode>('chat');
  const [selectedTaskId, setSelectedTaskId] = useState<number | null>(null);
  const [narrowTaskDetailOpen, setNarrowTaskDetailOpen] = useState<boolean>(false);
  const [focusedDeliverable, setFocusedDeliverable] = useState<{threadId: number; generation?: number; item: TaskDeliverable} | null>(null);
  const narrowTasksSplit = useMedia('(max-width: 980px)');

  const orderedTasks = useMemo(() => {
    const wait = tasksState.tasks.filter(t => t.raw_status === 'waiting_user');
    const run = tasksState.tasks.filter(t => t.raw_status === 'running');
    const rest = tasksState.tasks.filter(t => t.raw_status !== 'waiting_user' && t.raw_status !== 'running');
    return [...wait, ...run, ...rest];
  }, [tasksState.tasks]);

  const totalDeliverablesCount = useMemo(
    () => tasksState.tasks.reduce((sum, t) => sum + (t.deliverables?.length || t.deliverables_count || 0), 0),
    [tasksState.tasks],
  );

  const selectTaskInWorkbench = useCallback((threadId: number) => {
    setDrawer(null);
    setSelectedTaskId(threadId);
    setNarrowTaskDetailOpen(true);
    setViewMode('tasks');
    store.open(threadId);
  }, [store]);

  const openTaskThread = useCallback((threadId: number) => {
    selectTaskInWorkbench(threadId);
  }, [selectTaskInWorkbench]);

  const openOriginOfTask = useCallback((task?: TaskThreadSummary) => {
    setFocusedDeliverable(null);
    setNarrowTaskDetailOpen(false);
    setViewMode('chat');
    const originId = task?.parent_thread_id
      ?? snap.active.threadInfo?.parent_thread_id
      ?? snap.pinned.find(t => t.pin === 'main')?.id
      ?? null;
    store.open(originId);
  }, [snap.active.threadInfo?.parent_thread_id, snap.pinned, store]);

  const handleSelectView = useCallback((next: AskViewMode) => {
    setViewMode(next);
    if (next === 'tasks') {
      const currentIsTask = snap.active.threadInfo?.thread_kind === 'task' && snap.active.id != null;
      const targetId = currentIsTask
        ? snap.active.id!
        : (selectedTaskId && tasksState.byThreadId.has(selectedTaskId) ? selectedTaskId : orderedTasks[0]?.thread_id ?? null);
      if (targetId != null && !narrowTasksSplit) {
        setSelectedTaskId(targetId);
        if (snap.active.id !== targetId) store.open(targetId);
      } else if (narrowTasksSplit) {
        setNarrowTaskDetailOpen(false);
      }
      workbench.refresh();
    } else if (next === 'chat') {
      setFocusedDeliverable(null);
      setNarrowTaskDetailOpen(false);
      if (snap.active.threadInfo?.thread_kind === 'task') {
        const mainId = snap.pinned.find(t => t.pin === 'main')?.id ?? snap.active.threadInfo?.parent_thread_id ?? null;
        store.open(mainId);
      }
    }
  }, [narrowTasksSplit, orderedTasks, selectedTaskId, snap.active.id, snap.active.threadInfo, snap.pinned, store, tasksState.byThreadId, workbench]);

  const quickSpawnFromWorkbench = useCallback((prompt: string) => {
    const mainId = snap.pinned.find(t => t.pin === 'main')?.id ?? null;
    setViewMode('chat');
    if (mainId != null && snap.active.id !== mainId) store.open(mainId);
    window.setTimeout(() => applySuggestion(prompt, 'send'), 60);
  }, [applySuggestion, snap.active.id, snap.pinned, store]);

  const lastSyncedTaskThreadRef = useRef<number | null>(null);
  useEffect(() => {
    const activeIsTask = snap.active.threadInfo?.thread_kind === 'task' && snap.active.id != null;
    if (activeIsTask) {
      if (lastSyncedTaskThreadRef.current !== snap.active.id) {
        lastSyncedTaskThreadRef.current = snap.active.id;
        setSelectedTaskId(snap.active.id);
        setViewMode('tasks');
        return;
      }
    } else {
      lastSyncedTaskThreadRef.current = null;
    }
    if (viewMode === 'tasks' && orderedTasks.length > 0 && !narrowTasksSplit) {
      const validSelected = selectedTaskId != null && tasksState.byThreadId.has(selectedTaskId) ? selectedTaskId : null;
      const target = validSelected ?? orderedTasks[0].thread_id;
      if (selectedTaskId !== target) setSelectedTaskId(target);
      if (!activeIsTask && snap.active.id !== target) store.open(target);
    }
  }, [viewMode, orderedTasks, selectedTaskId, tasksState.byThreadId, snap.active.id, snap.active.threadInfo?.thread_kind, store, narrowTasksSplit]);

  const wasActiveRunning = useRef(snap.active.running);
  useEffect(() => {
    if (wasActiveRunning.current && !snap.active.running) {
      tasksState.refresh();
      workbench.refresh();
    }
    wasActiveRunning.current = snap.active.running;
  }, [snap.active.running, tasksState, workbench]);
  const shared = useMemo<Shared>(() => ({hasTray: () => Boolean(rootRef.current?.querySelector('.ask-tray')), nijikaThread, store, toast, touch, showImage, applySuggestion, registerSuggestion, registerComposerTake, host, working, tasksState, eventMode, openTaskThread, stoppingBgKeys, stopBgTask}),
    [nijikaThread, store, toast, touch, showImage, applySuggestion, registerSuggestion, registerComposerTake, host, working, tasksState, eventMode, openTaskThread, stoppingBgKeys, stopBgTask]);
  useEffect(() => { if (!narrow && drawer === 'her') setDrawer(null); }, [narrow, drawer]);
  const wideEnoughForRight = !useMedia('(max-width: 1060px)');
  const showHerSide = (Boolean(host.herSide) || tasksEnabled) && nijikaThread && viewMode === 'chat';
  const sideOn = showHerSide && !narrow && wideEnoughForRight;
  const [leftOpen, setLeftOpen] = useState(readLeftOpen);
  const toggleLeft = (open: boolean) => { setLeftOpen(open); writeLeftOpen(open); };
  const [sideOpen, setSideOpen] = useState(readSideOpen);
  const toggleSide = useCallback((open: boolean) => { setSideOpen(open); writeSideOpen(open); }, []);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.ctrlKey && e.metaKey && e.key.toLowerCase() === 'i') {
        e.preventDefault();
        if (viewMode === 'chat' && sideOn) toggleSide(!sideOpen);
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [viewMode, sideOn, sideOpen, toggleSide]);
  const showLeft = !narrow && leftOpen;
  const herOpen = sideOn && sideOpen;
  const activeTaskSummary = selectedTaskId != null ? tasksState.byThreadId.get(selectedTaskId) : (snap.active.id != null ? tasksState.byThreadId.get(snap.active.id) : undefined);
  const taskThreadAligned = !activeTaskSummary || snap.active.id === activeTaskSummary.thread_id;
  const expandSidebarAction = !showLeft ? () => (narrow ? setDrawer('list') : toggleLeft(true)) : undefined;
  const activeHeadId = snap.active.headKey ? (snap.active.nodes.find(n => n.key === snap.active.headKey)?.id ?? null) : null;
  // 已有对话正在首屏加载正文时先等正文拿回 headId 再拉侧栏，避免刚发出去 20ms 又立刻掐断重发；切离对话页时暂停侧栏轮询
  const sideEnabled = Boolean(host.herSide) && nijikaThread && snap.pageActive && (snap.active.id == null || !snap.active.loading || activeHeadId != null);
  const sideState = useHerSide(snap.active.id, activeHeadId, snap.active.running, sideEnabled, snap.localOffline);
  const away = useAwayDigest(showHerSide ? snap.active.id : null, snap.pageActive, sideState.side, sideState.failed || snap.localOffline);
  return <SharedContext.Provider value={shared}>
    <div ref={rootRef} className={`ask${showLeft ? ' has-left' : ''}${herOpen ? ' has-her' : ''}${working ? ' has-work' : ''}${viewMode === 'tasks' ? ' is-tasks-mode' : ''}`}>
      {showLeft && (
        <aside className="ask-side">
          <Sidebar
            snap={snap}
            viewMode={viewMode}
            onSelectView={handleSelectView}
            suggestionsCount={workbench.suggestions.length}
            deliverablesCount={totalDeliverablesCount}
            workshopSessions={workshopSessions}
            onCollapse={() => toggleLeft(false)}
          />
        </aside>
      )}
      {viewMode === 'tasks' ? (
        <div className={`ask-wb-shell${activeTaskSummary && (!narrowTasksSplit || narrowTaskDetailOpen) ? ' has-detail' : ''}`}>
          <TasksQueueColumn
            tasksState={tasksState}
            workbench={workbench}
            eventMode={eventMode}
            selectedTaskId={activeTaskSummary?.thread_id ?? null}
            onSelectTask={selectTaskInWorkbench}
            onSelectDeliverable={(tid, item, generation) => {
              setFocusedDeliverable({threadId: tid, item, generation});
            }}
            onQuickSpawn={quickSpawnFromWorkbench}
            onExpandSidebar={expandSidebarAction}
            readOnly={Boolean(host.isReadOnly?.())}
          />
          <div className="ask-wb-detail-wrap">
            {activeTaskSummary ? (
              taskThreadAligned ? (
                <Fence key={snap.active.uid}>
                  <Conversation
                    snap={snap}
                    narrow={narrow}
                    touch={touch}
                    leftOpen={showLeft}
                    onToggleLeft={() => toggleLeft(!leftOpen)}
                    rightOpen={false}
                    onOpenDrawer={() => setDrawer('list')}
                    sideState={sideState}
                    workbenchTask={activeTaskSummary}
                    workbenchAllTasks={orderedTasks}
                    focusedDeliverable={focusedDeliverable}
                    onClearFocusedDeliverable={() => setFocusedDeliverable(null)}
                    onStepTask={selectTaskInWorkbench}
                    onBackToTaskList={narrowTasksSplit ? () => setNarrowTaskDetailOpen(false) : undefined}
                    onOpenOriginChat={() => openOriginOfTask(activeTaskSummary)}
                  />
                </Fence>
              ) : (
                <div className="ask-wb-detail-empty" role="status">
                  <p>正在同步任务线程…</p>
                </div>
              )
            ) : (
              <div className="ask-wb-detail-empty">
                <p>从左侧选一个任务查看进展与成品，或直接在上方输入新任务让小夏开跑。</p>
              </div>
            )}
          </div>
        </div>
      ) : viewMode === 'deliverables' ? (
        <DeliverablesGalleryView
          tasksState={tasksState}
          onOpenTask={selectTaskInWorkbench}
          onQuickCreate={quickSpawnFromWorkbench}
          onExpandSidebar={expandSidebarAction}
          readOnly={Boolean(host.isReadOnly?.())}
        />
      ) : (
        <Fence key={snap.active.uid}><Conversation snap={snap} narrow={narrow} touch={touch}
          leftOpen={showLeft} onToggleLeft={() => toggleLeft(!leftOpen)}
          rightOpen={herOpen} onToggleRight={sideOn ? () => toggleSide(!sideOpen) : (showHerSide ? () => setDrawer('her') : undefined)}
          onOpenDrawer={() => setDrawer('list')}
          onOpenHer={showHerSide ? () => setDrawer('her') : undefined} herDrawerOpen={drawer === 'her'} sideState={sideState} /></Fence>
      )}
      {working && viewMode === 'chat' && snap.topic && <WorkPane key={working} slug={working} title={snap.topic.label}
        store={store} toast={toast} host={host} syncedTurn={snap.active.running ? undefined : snap.active.headKey ?? undefined}/>}
      {herOpen && <SideFence><HerSidePanel sideState={sideState} away={away} onClose={() => toggleSide(false)} localOffline={snap.localOffline} threadId={snap.active.id} /></SideFence>}
      <Modal open={narrow && drawer === 'list'} onClose={() => setDrawer(d => (d === 'list' ? null : d))} className="ask-drawer" label="对话列表">
        <Sidebar
          snap={snap}
          viewMode={viewMode}
          onSelectView={handleSelectView}
          suggestionsCount={workbench.suggestions.length}
          deliverablesCount={totalDeliverablesCount}
          workshopSessions={workshopSessions}
          onPicked={() => setDrawer(null)}
        />
      </Modal>
      {showHerSide && <Modal open={(narrow || !wideEnoughForRight) && drawer === 'her'} onClose={() => setDrawer(d => (d === 'her' ? null : d))} className="ask-drawer is-right" label="Tasks 与上下文">
        <SideFence><HerSidePanel sideState={sideState} away={away} onClose={() => setDrawer(null)} inDrawer localOffline={snap.localOffline} threadId={snap.active.id} /></SideFence>
      </Modal>}
      <Modal open={image != null} onClose={() => setImage(null)} className="ask-lightbox" label={image?.name || '图片'}>
        {image && <ImagePreview key={image.src} {...image} close={() => setImage(null)} />}
      </Modal>
    </div>
  </SharedContext.Provider>;
}

/** 挂到 ask-view.js 给的容器里。toast 和几个回调由壳传进来（见 AskHost）。 */
export function mountAsk(host: HTMLElement, hooks: AskHost = {}) {
  const toast: Toast = hooks.toast ?? (() => {});
  const store = createAskStore({toast, onRunFinished: (parts) => hooks.onRunFinished?.(parts), pins: Boolean(hooks.pins)});
  const focusKit = (event: Event) => {
    const ctx = (event as CustomEvent).detail;
    const active = store.getSnapshot().topic;
    const working = active?.working && active.scope.area === ctx?.scope?.area && active.scope.object === ctx.scope.object;
    if (ctx?.readKitSnapshot) store.setTopic({label: ctx.title, focus: {title: ctx.title}, scope: ctx.scope, readKitSnapshot: ctx.readKitSnapshot, working});
  };
  host.addEventListener("hakoniwa:kit-focus", focusKit);
  const composerTakeRef: {current: TakeComposer | null} = {current: null};
  const root = createRoot(host);
  root.render(<App store={store} toast={toast} host={hooks} composerTakeRef={composerTakeRef} />);
  store.start();
  return {
    refresh: () => store.refresh(),
    setActive: (on: boolean) => store.setActive(on),
    focus: () => host.querySelector<HTMLTextAreaElement>('.ask-input')?.focus({preventScroll: true}),
    isBusy: () => store.isBusy(),
    /** 打开旧对话里的一段（台面气泡认的那个根编号）；null = 开一段新的 */
    openRoot: async (rootId: number | null) => { if (rootId == null) store.open(null); else await store.openRoot(rootId); },
    openThread: (threadId: number) => { store.open(threadId); },
    continueCard: (threadId: number, card: Parameters<typeof store.continueCard>[1]) =>
      store.continueCard(threadId, card, () => Boolean(loadDraft(draftKeyOf(store.getSnapshot().active.id))
        || host.querySelector<HTMLTextAreaElement>('.ask-input')?.value || host.querySelector('.ask-tray'))),
    /** 现在开着哪一段（新对话还没发话就是 null）：从这一页退回去时，气泡接着摆出同一段 */
    currentThread: () => store.getSnapshot().active.id,
    /** 把别处正在打的字和已上传附件放进输入框 */
    setDraft: (text: string) => store.setDraft(text),
    setDraftFiles: (files: UploadedFile[]) => store.setDraftFiles(files),
    /** 从整页退回原页气泡时，取出并清空尚未发出的草稿与已上传附件 */
    takeComposerDraft: () => {
      const live = composerTakeRef.current?.();
      if (live === null) return {held: true};
      const pendingText = store.takeDraft();
      const liveText = live?.text ?? host.querySelector<HTMLTextAreaElement>('.ask-input')?.value;
      const text = liveText || pendingText || '';
      const all = [...store.takeDraftFiles(), ...(live?.files ?? [])];
      const files = [...new Map(all.map(f => [f.id, f])).values()];
      // 取交回时仍在看的项，不能复活用户在整页移除的标签。
      const topic = store.getSnapshot().topic;
      const deskTopic = topic?.scope.area === 'desk' && topic.focus.kind === 'butler_item'
        && topic.focus.id === topic.scope.object ? topic : null;
      const sourceTopic = topic && ['mail', 'music', 'books'].includes(topic.scope.area) ? topic : null;
      if (deskTopic || sourceTopic) store.setTopic(null);
      return {text, files, deskTopic, sourceTopic};
    },
    /** 从别的页面带进来的那一页（输入框上的「在看：…」）；null 去掉 */
    setTopic: (topic: Topic | null) => store.setTopic(topic),
    dispose() { host.removeEventListener("hakoniwa:kit-focus", focusKit); root.unmount(); store.dispose(); },
  };
}
