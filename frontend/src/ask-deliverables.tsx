// Duet Make 富成品按需预览器（Phase B · Principal UI/UX 排版精修版）
// 安全与工程红线：
// 1. 零 dangerouslySetInnerHTML、零外链图片自动加载（严守 OWN_IMAGE 站内白名单）；
// 2. 使用 react-markdown + remark-gfm 完整渲染 GFM 表格、标题、列表、引用、行内代码、加粗与链接；
// 3. 邮件草稿采用信纸排版并自动高亮【待确认：…】占位；表格支持列宽保护、高/中/低优先级胶囊、TSV 公式注入转义复制；
// 4. 切换任务/代际立即清空旧预览并取消在途请求，绝不残留上一任务成品；
// 5. 提供 cleanDeliverableSnippet() 清洗队列与画廊卡片摘要中的 Markdown 管道符与语法噪声。

import { Fragment, useEffect, useMemo, useState } from 'react';
import type React from 'react';
import Markdown, { defaultUrlTransform } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { chatApi } from './ask-api';
import type { TaskDeliverable, TaskDeliverableDetail } from './ask-api';
import { attachmentHref } from './ask-markdown';

const KIND_LABEL: Record<string, string> = {
  markdown: '文档',
  report: '报告',
  diff: '代码 Diff',
  commit: '提交',
  email_draft: '邮件草稿',
  table: '表格',
  file: '文件',
  link: '链接',
  note: '备注',
  artifact: '产物',
};

const OWN_IMAGE = /^\/api\/(?:nijika\/drawings\/\d+\/image|atelier\/images\/\d+\/image|gallery\/media\/\d+\/(?:image|thumb)|chat\/files\/[\w-]+)$/;
const HAKONIWA_DEEP_LINK = /^hakoniwa:\/\/(?:space|creation)\/[^\s<>"]*$/;
const HEX_ID_RE = /^[0-9a-f]{12,32}$/i;
const DATE_TIME_RE = /^\d{1,2}[/-]\d{1,2}(?:\s+\d{1,2}:\d{2})?$/;

export function deliverableKindLabel(kind: string): string {
  return KIND_LABEL[String(kind || 'note').toLowerCase()] || '成品';
}

/** 清洗缩略卡与画廊摘要里的 Markdown 表格管道符、分隔线、标题符与链接语法，返回干净可读文本 */
export function cleanDeliverableSnippet(raw?: string | null): string {
  const s = String(raw || '').trim();
  if (!s) return '';
  const lines = s.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
  const cleaned: string[] = [];
  for (const line of lines) {
    // 跳过 Markdown 表格分隔行 |---|---|
    if (/^\|?[\s:-]+(?:\|[\s:-]+)+\|?$/.test(line)) continue;
    let out = line;
    if (out.includes('|')) {
      const cells = out
        .split('|')
        .map((c) => c.trim())
        .filter((c) => c && !/^:?-{2,}:?$/.test(c));
      if (!cells.length) continue;
      if (cells.length >= 2) out = cells.join(' · ');
      else out = cells[0];
    }
    out = out
      .replace(/^#{1,6}\s+/, '')
      .replace(/^[-*•>]\s+/, '')
      .replace(/\[([^\]]+)\]\([^)]+\)/g, '$1')
      .replace(/[*_`~]/g, '')
      .replace(/\s+/g, ' ')
      .trim();
    if (out) cleaned.push(out);
    if (cleaned.length >= 2) break;
  }
  return cleaned.join(' — ').slice(0, 180);
}

export function isSafeDeliverableUrl(raw?: string): boolean {
  const s = String(raw || '').trim();
  if (!s) return false;
  if (s.startsWith('#/space/') || s.startsWith('/api/')) return true;
  if (HAKONIWA_DEEP_LINK.test(s)) return true;
  try {
    const u = new URL(s);
    return u.protocol === 'https:' || u.protocol === 'http:';
  } catch {
    return false;
  }
}

function escapeTsvCell(raw: string): string {
  const cleaned = String(raw ?? '').replace(/[\r\n\t]+/g, ' ').trim();
  return /^[=+\-@]/.test(cleaned) ? `'${cleaned}` : cleaned;
}

function tableToMarkdown(cols: string[], rows: string[][]): string {
  if (!cols.length && !rows.length) return '';
  const header = cols.length ? cols : (rows[0] || []).map((_, i) => `列 ${i + 1}`);
  const esc = (v: string) => String(v ?? '').replace(/\|/g, '\\|').replace(/[\r\n]+/g, ' ');
  const lines = [
    `| ${header.map(esc).join(' | ')} |`,
    `| ${header.map(() => '---').join(' | ')} |`,
    ...rows.map((r) => `| ${header.map((_, i) => esc(r[i] ?? '')).join(' | ')} |`),
  ];
  return lines.join('\n');
}

function tableToTsv(cols: string[], rows: string[][]): string {
  const lines: string[] = [];
  if (cols.length) lines.push(cols.map(escapeTsvCell).join('\t'));
  for (const r of rows) lines.push(r.map(escapeTsvCell).join('\t'));
  return lines.join('\n');
}

async function copyTextSafe(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // fall back below
  }
  try {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand('copy');
    document.body.removeChild(ta);
    return ok;
  } catch {
    return false;
  }
}

function extractText(node: React.ReactNode): string {
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(extractText).join('');
  if (node && typeof node === 'object' && 'props' in node) {
    return extractText((node as React.ReactElement<{children?: React.ReactNode}>).props?.children);
  }
  return '';
}

function RichCell({ children }: { children?: React.ReactNode }) {
  const plain = extractText(children).trim();
  if (plain === '高' || plain === '紧急' || plain === 'P0') {
    return <td className="is-narrow"><span className="ask-mk-prio is-high">{plain}</span></td>;
  }
  if (plain === '中' || plain === 'P1') {
    return <td className="is-narrow"><span className="ask-mk-prio is-mid">{plain}</span></td>;
  }
  if (plain === '低' || plain === 'P2') {
    return <td className="is-narrow"><span className="ask-mk-prio is-low">{plain}</span></td>;
  }
  if (HEX_ID_RE.test(plain)) {
    return <td className="is-id" title={plain}><code>{plain.slice(0, 8)}…</code></td>;
  }
  if (DATE_TIME_RE.test(plain) || plain === '无' || plain === '—') {
    return <td className="is-num">{children}</td>;
  }
  if (plain.length > 26) {
    return <td className="is-wide">{children}</td>;
  }
  return <td>{children}</td>;
}

const safeUrlTransform = (url: string) => (HAKONIWA_DEEP_LINK.test(url) ? url : defaultUrlTransform(url));

/** 安全富 Markdown 渲染器（react-markdown + remark-gfm：支持 GFM 表格、标题、列表、加粗、行内代码、引用块、链接；零 HTML 注入、零外链追踪图） */
export function DeliverableMarkdown({ text }: { text: string }) {
  const components = useMemo(() => ({
    table: ({ children }: { children?: React.ReactNode }) => (
      <div className="ask-mk-table-wrap">
        <table className="ask-mk-table">{children}</table>
      </div>
    ),
    td: ({ children }: { children?: React.ReactNode }) => <RichCell>{children}</RichCell>,
    a: ({ href, children }: { href?: string; children?: React.ReactNode }) => {
      if (!href || !isSafeDeliverableUrl(href)) return <span>{children}</span>;
      const isLocal = href.startsWith('#/') || href.startsWith('/');
      return <a
        href={isLocal ? href : attachmentHref(href)}
        target={isLocal ? undefined : '_blank'}
        rel={isLocal ? undefined : 'noopener noreferrer'}
      >{children}</a>;
    },
    img: ({ src, alt }: { src?: string; alt?: string }) => {
      if (typeof src === 'string' && OWN_IMAGE.test(src)) {
        return <img className="ask-mk-img" src={attachmentHref(src)} alt={alt || ''} loading="lazy" />;
      }
      if (typeof src === 'string' && isSafeDeliverableUrl(src)) {
        return <a href={src} target="_blank" rel="noopener noreferrer" className="ask-mk-ext-img">[图片：{alt || '查看原图'}]</a>;
      }
      return <span>{alt || '[图片]'}</span>;
    },
  }), []);

  return <div className="ask-mk-md ask-md">
    <Markdown remarkPlugins={[remarkGfm]} urlTransform={safeUrlTransform} components={components}>
      {text}
    </Markdown>
  </div>;
}

/** 邮件草稿正文排版：保留段落换行并高亮【待确认：…】占位符 */
function EmailDraftBody({ text }: { text: string }) {
  const parts = String(text || '').split(/(【[^】\n]{1,120}】)/g);
  return <div className="ask-mk-mail-body">
    {parts.map((seg, i) => {
      if (/^【[^】\n]{1,120}】$/.test(seg)) {
        return <mark key={i} className="ask-mk-placeholder">{seg}</mark>;
      }
      return <Fragment key={i}>{seg}</Fragment>;
    })}
  </div>;
}

export function TaskDeliverablePreview({
  threadId,
  item,
  generation,
  taskDone = false,
  hideClose = false,
  onClose,
}: {
  threadId: number;
  item: TaskDeliverable;
  generation?: number;
  taskDone?: boolean;
  hideClose?: boolean;
  onClose: () => void;
}) {
  const uid = item.artifact_uid || item.id || '';
  const effGen = typeof generation === 'number' ? generation : item.generation;
  const targetKey = `${threadId}:${effGen ?? ''}:${uid}`;
  const [detailEntry, setDetailEntry] = useState<{ key: string; data: TaskDeliverableDetail } | null>(null);
  const [loading, setLoading] = useState(Boolean(uid));
  const [error, setError] = useState('');
  const [copied, setCopied] = useState('');

  useEffect(() => {
    setCopied('');
    if (!uid) {
      setDetailEntry(null);
      setLoading(false);
      setError('');
      return;
    }
    const ac = new AbortController();
    setLoading(true);
    setError('');
    setDetailEntry(null);
    void chatApi.taskDeliverable(threadId, uid, effGen, ac.signal).then((res) => {
      if (ac.signal.aborted) return;
      if (res?.ok && res.deliverable) {
        setDetailEntry({ key: targetKey, data: res.deliverable });
      } else {
        setError('成品详情暂不可用');
      }
    }).catch(() => {
      if (!ac.signal.aborted) setError('读取成品详情失败，请稍后重试');
    }).finally(() => {
      if (!ac.signal.aborted) setLoading(false);
    });
    return () => ac.abort();
  }, [targetKey, threadId, uid, effGen]);

  const detail = detailEntry && detailEntry.key === targetKey ? detailEntry.data : null;
  const active = detail || item;
  const kind = String(active.kind || 'note').toLowerCase();
  const meta = (detail?.meta || item.meta_summary || {}) as Record<string, any>;
  const content = detail?.content || '';
  const url = isSafeDeliverableUrl(active.url) ? String(active.url) : '';
  const prov = String(active.provenance || 'model_candidate');
  const vlevel = String(active.verification_level || '');
  const isVerified = prov === 'verified_server' && (vlevel === 'source_verified' || vlevel === 'acceptance_verified' || !vlevel);
  const isPendingVerify = prov === 'verified_server' && vlevel === 'pending_verify';
  const isModelOut = prov === 'model_output';
  const provLabel = vlevel === 'acceptance_verified'
    ? '已验收'
    : isVerified
      ? '已核原件'
      : isPendingVerify
        ? '待核对'
        : isModelOut
          ? ''
          : (taskDone ? '整理稿' : '草拟中');
  const isTruncated = Boolean(active.truncated || active.status === 'truncated');
  const isStale = active.status === 'stale' || active.delivery_state === 'stale';

  const handleCopy = async (label: string, text: string) => {
    if (!text) return;
    const ok = await copyTextSafe(text);
    if (ok) {
      setCopied(label);
      window.setTimeout(() => setCopied(''), 1800);
    }
  };

  const hasMarkdownBody = Boolean(content) && (kind === 'markdown' || kind === 'report' || kind === 'note' || kind === 'artifact');

  return <div className="ask-mk" role="region" aria-label={`成品预览：${active.title}`}>
    <div className="ask-mk-head">
      <div className="ask-mk-head-main">
        <span className="ask-mk-kind">{deliverableKindLabel(kind)}</span>
        <span className="ask-mk-title">{active.title}</span>
        {provLabel && (
          <span className={`ask-mk-badge ${isVerified ? 'is-verified' : (isPendingVerify ? 'is-warn' : 'is-neutral')}`}>
            {provLabel}
          </span>
        )}
        {isTruncated && <span className="ask-mk-badge is-warn">已截断摘要</span>}
        {isStale && <span className="ask-mk-badge is-warn">已过期</span>}
      </div>
      <div className="ask-mk-actions">
        {hasMarkdownBody && (
          <button type="button" className="ask-mk-btn" onClick={() => void handleCopy('md', content)}>
            {copied === 'md' ? '已复制 ✓' : '复制原文'}
          </button>
        )}
        {(kind === 'diff' || kind === 'commit') && content && (
          <button type="button" className="ask-mk-btn" onClick={() => void handleCopy('diff', content)}>
            {copied === 'diff' ? '已复制 ✓' : '复制 Diff'}
          </button>
        )}
        {kind === 'email_draft' && (() => {
          const extMailUrl = url && /^https?:\/\//i.test(url) ? url : '';
          return (
            <>
              {content && (
                <button type="button" className="ask-mk-btn" onClick={() => void handleCopy('mail', content)}>
                  {copied === 'mail' ? '已复制 ✓' : '复制正文'}
                </button>
              )}
              {extMailUrl && (
                <a className="ask-mk-link-btn" href={extMailUrl} target="_blank" rel="noopener noreferrer">
                  在外部打开 ›
                </a>
              )}
            </>
          );
        })()}
        {kind === 'table' && Array.isArray(meta.rows) && (
          <>
            <button
              type="button"
              className="ask-mk-btn"
              onClick={() => void handleCopy('tmd', tableToMarkdown(meta.columns || [], meta.rows || []))}
            >
              {copied === 'tmd' ? '已复制 ✓' : '复制 Markdown'}
            </button>
            <button
              type="button"
              className="ask-mk-btn"
              onClick={() => void handleCopy('tsv', tableToTsv(meta.columns || [], meta.rows || []))}
            >
              {copied === 'tsv' ? '已复制 ✓' : '复制表格'}
            </button>
          </>
        )}
        {url && kind !== 'email_draft' && (
          <a
            className="ask-mk-link-btn"
            href={url}
            target={url.startsWith('/') || url.startsWith('#') ? undefined : '_blank'}
            rel="noopener noreferrer"
          >
            {kind === 'file' ? '下载文件' : '打开原件'} ›
          </a>
        )}
        {!hideClose && (
          <button type="button" className="ask-mk-close" aria-label="关闭成品预览" title="关闭预览（Esc）" onClick={onClose}>✕</button>
        )}
      </div>
    </div>

    <div className="ask-mk-body">
      {loading && <div className="ask-mk-empty">正在读取成品内容…</div>}
      {!loading && error && <div className="ask-mk-empty is-err">{error}</div>}
      {!loading && !error && (
        <>
          {kind === 'email_draft' && (
            <div className="ask-mk-mail">
              {(meta.to || meta.subject || meta.draft_id || meta.status) && (
                <dl className="ask-mk-mail-meta">
                  {meta.to && <><dt>收件人</dt><dd>{Array.isArray(meta.to) ? meta.to.join(', ') : String(meta.to)}</dd></>}
                  {meta.subject && <><dt>主题</dt><dd>{String(meta.subject)}</dd></>}
                  {meta.draft_id && <><dt>草稿编号</dt><dd>#{String(meta.draft_id)}</dd></>}
                  {meta.status && <><dt>状态</dt><dd>{String(meta.status)}</dd></>}
                </dl>
              )}
              <EmailDraftBody text={content || active.detail || '（草稿正文为空）'} />
            </div>
          )}

          {(kind === 'diff' || kind === 'commit') && (
            <div className="ask-mk-diff-wrap">
              {(meta.project || meta.branch || meta.commit || typeof meta.files_changed === 'number') && (
                <div className="ask-mk-meta-bar">
                  {meta.project && <span>项目：{String(meta.project)}</span>}
                  {meta.branch && <span>分支：{String(meta.branch)}</span>}
                  {meta.commit && <span>提交：{String(meta.commit).slice(0, 10)}</span>}
                  {typeof meta.files_changed === 'number' && <span>改动 {meta.files_changed} 文件</span>}
                </div>
              )}
              {content ? (
                <pre className="ask-mk-diff">
                  {content.split('\n').map((line, idx) => {
                    const cls = line.startsWith('+++') || line.startsWith('---')
                      ? 'is-hdr'
                      : line.startsWith('+')
                        ? 'is-add'
                        : line.startsWith('-')
                          ? 'is-del'
                          : line.startsWith('@@')
                            ? 'is-hunk'
                            : '';
                    return <div key={idx} className={`ask-mk-diff-line ${cls}`}>{line || ' '}</div>;
                  })}
                </pre>
              ) : (
                <div className="ask-mk-empty">{active.detail || '暂无 Diff 正文片段'}</div>
              )}
            </div>
          )}

          {kind === 'table' && (
            Array.isArray(meta.rows) && meta.rows.length > 0 ? (
              <div className="ask-mk-table-wrap">
                <table className="ask-mk-table">
                  {Array.isArray(meta.columns) && meta.columns.length > 0 && (
                    <thead>
                      <tr>{meta.columns.map((c: string, i: number) => <th key={i}>{String(c)}</th>)}</tr>
                    </thead>
                  )}
                  <tbody>
                    {meta.rows.map((row: string[], ri: number) => (
                      <tr key={ri}>{row.map((cell, ci) => <RichCell key={ci}>{String(cell)}</RichCell>)}</tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : content ? (
              <DeliverableMarkdown text={content} />
            ) : (
              <div className="ask-mk-empty">{active.detail || '暂无表格行数据'}</div>
            )
          )}

          {(kind === 'markdown' || kind === 'report' || kind === 'note' || kind === 'artifact') && (
            content
              ? <DeliverableMarkdown text={content} />
              : <div className="ask-mk-empty">{active.detail || '暂无正文'}</div>
          )}

          {kind !== 'email_draft' && kind !== 'diff' && kind !== 'commit' && kind !== 'table' && kind !== 'markdown' && kind !== 'report' && kind !== 'note' && kind !== 'artifact' && (
            content
              ? <DeliverableMarkdown text={content} />
              : <div className="ask-mk-empty">{active.detail || (url ? '点击右上角打开原件' : '暂无可预览内容')}</div>
          )}
        </>
      )}
    </div>
  </div>;
}
