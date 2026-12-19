// 回复正文：Markdown 用 assistant-ui 的原件（流式中半截的代码块、表格由它和 react-markdown 兜住），
// 表格等 GFM 语法靠 remark-gfm，代码高亮用 highlight.js 的核心加常用语言。
// 只带这十几种语言是为了包体积：全量 highlight.js 近 1MB，这样约 60KB；别的语言照常显示，只是不上色。
import { createContext, memo, useContext, useMemo, useState } from 'react';
import type React from 'react';
import type { Paragraph, Root } from 'mdast';
import { MarkdownTextPrimitive, memoizeMarkdownComponents } from '@assistant-ui/react-markdown';
import type { CodeHeaderProps, SyntaxHighlighterProps } from '@assistant-ui/react-markdown';
import { defaultUrlTransform } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import hljs from 'highlight.js/lib/core';
import bash from 'highlight.js/lib/languages/bash';
import c from 'highlight.js/lib/languages/c';
import cpp from 'highlight.js/lib/languages/cpp';
import css from 'highlight.js/lib/languages/css';
import diff from 'highlight.js/lib/languages/diff';
import go from 'highlight.js/lib/languages/go';
import java from 'highlight.js/lib/languages/java';
import javascript from 'highlight.js/lib/languages/javascript';
import json from 'highlight.js/lib/languages/json';
import markdown from 'highlight.js/lib/languages/markdown';
import python from 'highlight.js/lib/languages/python';
import rust from 'highlight.js/lib/languages/rust';
import sql from 'highlight.js/lib/languages/sql';
import swift from 'highlight.js/lib/languages/swift';
import typescript from 'highlight.js/lib/languages/typescript';
import xml from 'highlight.js/lib/languages/xml';
import yaml from 'highlight.js/lib/languages/yaml';
import { Icon } from './ask-icons';
import { remarkSoftBreaks } from './soft-breaks.js';
import { attachmentHref } from '../../hakoniwa/static/space/converse-core.js';
export { attachmentHref };

const LANGUAGES = {bash, c, cpp, css, diff, go, java, javascript, json, markdown, python, rust, sql, swift, typescript, xml, yaml};
for (const [name, grammar] of Object.entries(LANGUAGES)) hljs.registerLanguage(name, grammar);

export async function copyText(text: string) {
  try { await navigator.clipboard.writeText(text); return true; } catch { /* 非安全上下文或没给权限：退回老办法 */ }
  const area = document.createElement('textarea');
  area.value = text;
  area.style.cssText = 'position:fixed;opacity:0;pointer-events:none';
  document.body.append(area);
  area.select();
  let ok = false;
  try { ok = document.execCommand('copy'); } catch { ok = false; }
  area.remove();
  return ok;
}

function CodeHeader({language, code}: CodeHeaderProps) {
  const [copied, setCopied] = useState(false);
  return <div className="ask-code-head">
    <span className="ask-code-lang">{language || ''}</span>
    <button type="button" className="ask-code-copy" aria-label={copied ? '已复制' : '复制这段代码'}
      onClick={async () => { if (await copyText(code)) { setCopied(true); setTimeout(() => setCopied(false), 1600); } }}>
      <Icon name={copied ? 'check' : 'copy'} /><span>{copied ? '已复制' : '复制'}</span>
    </button>
  </div>;
}

// highlight.js 的输出是它自己转义过的 HTML（只有 span 和文字），所以可以直接放进去；长代码块（> 28 行）支持折叠/展开
const FOLD_LINES = 28;
const Highlighted = memo(function Highlighted({code, language, components: {Pre, Code}}: SyntaxHighlighterProps) {
  const lineCount = useMemo(() => (code ? code.split('\n').length : 0), [code]);
  const canFold = lineCount > FOLD_LINES;
  const [folded, setFolded] = useState(false);
  const shown = useMemo(() => (canFold && folded ? code.split('\n').slice(0, 18).join('\n') : code), [code, canFold, folded]);
  const html = useMemo(() => {
    if (!language || !hljs.getLanguage(language)) return null;
    try { return hljs.highlight(shown, {language, ignoreIllegals: true}).value; } catch { return null; }
  }, [shown, language]);
  return <>
    <Pre className={`ask-code${canFold && folded ? ' is-folded' : ''}`}>
      {html == null ? <Code>{shown}</Code> : <Code className="hljs" dangerouslySetInnerHTML={{__html: html}} />}
    </Pre>
    {canFold && <button type="button" className="ask-code-fold" aria-expanded={!folded} onClick={() => setFolded(f => !f)}>
      <span>{folded ? `展开全部（${lineCount} 行）` : '收起长代码'}</span>
    </button>}
  </>;
});

const OWN_IMAGE = /^\/api\/(?:nijika\/drawings\/\d+\/image|atelier\/images\/\d+\/image|gallery\/media\/\d+\/(?:image|thumb)|chat\/files\/[\w-]+)$/;
const HAKONIWA_DEEP_LINK = /^hakoniwa:\/\/(?:space|creation)\/[^\s<>"]*$/;
const OWN_HOST_RE = 'https?:\\/\\/(?:alife|hakoniwa)\\.example\\.com';
const OWN_DIRECT_IMG_PATH = '\\/api\\/(?:nijika\\/drawings\\/\\d+\\/image|atelier\\/images\\/\\d+\\/image|gallery\\/media\\/\\d+\\/(?:image|thumb))';

function normalizeOwnMediaMarkdown(text: string): string {
  if (!text || !text.includes('/api/')) return text;
  const codeRe = /```[\s\S]*?```|`[^`\n]+`/g;
  const fixSeg = (seg: string) => {
    if (!seg.includes('/api/')) return seg;
    // 1) ![alt](https://hakoniwa.example.com/api/...) -> ![alt](/api/...)
    let out = seg.replace(
      new RegExp(`!\\[([^\\]\\n]*)\\]\\(\\s*(?:${OWN_HOST_RE})(\\/api\\/(?:nijika\\/drawings\\/\\d+\\/image|atelier\\/images\\/\\d+\\/image|gallery\\/media\\/\\d+\\/(?:image|thumb)|chat\\/files\\/[\\w-]+))\\s*\\)`, 'gi'),
      '![$1]($2)',
    );
    // 2) [alt](https://alife.../api/...image) -> ![alt](/api/...image)
    out = out.replace(
      new RegExp(`(?<!!)\\[([^\\]\\n]*)\\]\\(\\s*(?:${OWN_HOST_RE})?(${OWN_DIRECT_IMG_PATH})\\s*\\)`, 'gi'),
      '![$1]($2)',
    );
    // 3) 保护已有 Markdown 括号后，将裸写的站内图片 URL / 路径转为 ![](/api/...)
    const stash: string[] = [];
    out = out.replace(/!?\[[^\]\n]*\]\([^)\n]*\)/g, (m) => { stash.push(m); return `\x00M${stash.length - 1}\x00`; });
    out = out.replace(
      new RegExp(`<(?:${OWN_HOST_RE})?(${OWN_DIRECT_IMG_PATH})>|(?<![(\\[<\`"A-Za-z0-9_/:.-])(?:${OWN_HOST_RE})?(${OWN_DIRECT_IMG_PATH})(?![A-Za-z0-9_/-])|(?<![(\\[<\`"A-Za-z0-9_/:.-])(?:${OWN_HOST_RE})(\\/api\\/chat\\/files\\/[\\w-]+)(?![A-Za-z0-9_/-])`, 'gi'),
      (_m, p0, p1, p2) => `![](${p0 || p1 || p2})`,
    );
    return out.replace(/\x00M(\d+)\x00/g, (_m, i) => stash[Number(i)]);
  };
  let res = '', last = 0, m: RegExpExecArray | null;
  while ((m = codeRe.exec(text)) !== null) {
    if (m.index > last) res += fixSeg(text.slice(last, m.index));
    res += m[0];
    last = m.index + m[0].length;
  }
  if (last < text.length) res += fixSeg(text.slice(last));
  return res;
}

// 点开她发的图在本页的看图层里放大（App 挂上 showImage），不开新标签页：装到主屏的箱庭里新开的一页没有返回，
// 看完回不来（2026-11-16 需求：「现在对话里点开图 放大看就退不出去了」）。⌘ 点、中键照旧在新标签开
let openImage: ((src: string, alt: string) => void) | null = null;
export function setImageOpener(fn: ((src: string, alt: string) => void) | null) { openImage = fn; }

let openDeepLink: ((href: string) => boolean) | null = null;
export function setDeepLinkOpener(fn: ((href: string) => boolean) | null) { openDeepLink = fn; }

const safeUrlTransform = (url: string) => (HAKONIWA_DEEP_LINK.test(url) ? url : defaultUrlTransform(url));

const zoom = (src: string, alt: string) => (e: React.MouseEvent) => {
  if (!openImage || e.metaKey || e.ctrlKey || e.shiftKey || e.button > 0) return;
  e.preventDefault();
  openImage(src, alt);
};

// react-markdown 会多塞一个 node（语法树节点）进来，不能原样落到 DOM 上
type MdProps<T extends keyof React.JSX.IntrinsicElements> = React.JSX.IntrinsicElements[T] & {node?: unknown};
/** 原消息仍保留入口，失败只在用户重试时再加载；保持按钮/链接本身和键盘焦点。 */
export function InlineImage({src, alt, showImage, ...props}: MdProps<'img'> & {
  src: string; alt: string; showImage?: (src: string, alt: string) => void;
}) {
  const [failed, setFailed] = useState(false);
  const label = (failed ? '图片暂时打不开，重试：' : '看大图：') + (alt || '图片');
  const body = failed ? <span className="ask-chip">图片暂时打不开 · 重试</span>
    : <img {...props} src={attachmentHref(src)} alt={alt} loading="lazy" onError={() => setFailed(true)} />;
  if (showImage) return <button type="button" className="ask-thumb" aria-label={label}
    onClick={() => failed ? setFailed(false) : showImage(src, alt)}>{body}</button>;
  return <a href={attachmentHref(src)} className="ask-img" target="_blank" rel="noopener noreferrer" aria-label={label} onClick={e => {
    if (failed && !e.metaKey && !e.ctrlKey && !e.shiftKey && e.button === 0) { e.preventDefault(); setFailed(false); }
    else zoom(src, alt)(e);
  }}>{body}</a>;
}

// 只有本轮收到的 page 回执能变成运行中的演示。直接用 Markdown 语法树，
// 避免误认代码、引用、表格或句中的链接，也不必拆开原文再解析一遍。
export const ReplyWorks = createContext<{
  slugs: string[];
  streaming: boolean;
  render: (slug: string, caption?: string) => React.ReactNode;
} | null>(null);

function placeWorks(slugs: string[], streaming: boolean) {
  return () => (root: Root) => {
    const remaining = new Set(slugs);
    const figure = (slug: string, caption = ''): Paragraph => ({
      type: 'paragraph', children: [],
      data: {hName: 'figure', hProperties: {'data-slug': slug, 'data-caption': caption}},
    });
    for (const [i, block] of root.children.entries()) {
      if (block.type !== 'paragraph' || block.children.length !== 1) continue;
      const link = block.children[0];
      if (link.type !== 'link' || link.children.length !== 1 || link.children[0].type !== 'text') continue;
      const slug = /^hakoniwa:\/\/creation\/([a-zA-Z0-9_.-]{1,100})$/.exec(link.url)?.[1];
      if (slug && remaining.delete(slug)) root.children[i] = figure(slug, link.children[0].value);
    }
    // 兼容旧消息和漏写链接的回合。流式尚未到达指示位置时不提前挂载第二份。
    if (!streaming) for (const slug of remaining) root.children.push(figure(slug));
  };
}

function WorkFigure(props: MdProps<'figure'> & {'data-slug'?: string; 'data-caption'?: string}) {
  const works = useContext(ReplyWorks);
  const slug = props['data-slug'];
  return works && slug && works.slugs.includes(slug) ? works.render(slug, props['data-caption']) : null;
}

const components = memoizeMarkdownComponents({
  figure: WorkFigure,
  // hakoniwa://space/<page>?... 与 hakoniwa://creation/<slug> 渲染为就地切页胶囊，不开空白新窗口；其余外链新窗口开
  a: ({node: _node, href, children, ...props}: MdProps<'a'>) => (typeof href === 'string' && HAKONIWA_DEEP_LINK.test(href)
    ? <button type="button" className="ask-capsule" onClick={() => openDeepLink?.(href)}>
      <span>{children}</span><span className="ask-capsule-arr" aria-hidden="true">›</span>
    </button>
    : <a {...props} href={href && attachmentHref(href)} target="_blank" rel="noopener noreferrer">{children}</a>),
  // 宽表格自己横向滚，不撑破消息列
  table: ({node: _node, ...props}: MdProps<'table'>) => <div className="ask-table"><table {...props} /></div>,
  // 回复里的图只加载箱庭自己的两种地址（虹夏画的图、存进箱庭的文件）；外链图不加载，改成可点的链接——
  // 加载外链图等于把「谁在什么时候看了这段回复」告诉那个网站（2026-11-15，和整页对话、气泡同一条规则）
  img: ({node: _node, src, alt, ...props}: MdProps<'img'>) => (typeof src === 'string' && OWN_IMAGE.test(src)
    ? <InlineImage key={src} {...props} src={src} alt={alt || ''} />
    : <a href={typeof src === 'string' ? src : undefined} target="_blank" rel="noopener noreferrer">{alt || '图片'}</a>),
  CodeHeader,
  SyntaxHighlighter: Highlighted,
});
// 单个换行按换行显示（soft-breaks.js 里有起因）：聊天里一行就是一行，清单不再被挤成一段
const remarkPlugins = [remarkGfm, remarkSoftBreaks];

// 流式到一半的链接「[名字](https://exa」会把半截地址原样露出来：结尾这种没闭合的先只显示名字；同时归一站内图片地址并编码深链括号/空白
const preprocessMarkdown = (text: string) => normalizeOwnMediaMarkdown(text)
  .replace(/\]\(\s*hakoniwa:\/\/(space|creation)\/((?:[^\s()<>"]|\([^\s()<>"]*\))*)\s*\)/g, (_m, kind, rest) => {
    let encoded = String(rest);
    try { encoded = encodeURI(decodeURI(encoded)); } catch { encoded = encodeURI(encoded); }
    return `](hakoniwa://${kind}/${encoded.replace(/\(/g, '%28').replace(/\)/g, '%29')})`;
  })
  .replace(/\[([^\]\n]*)\]\((?:[^\s()\n]|\([^\s()\n]*\))*$/, '$1');

// 快照会一次补齐一大段；只平滑相邻帧，不让已收到的结论继续排队逐字播放。
const replyReveal = {drainMs: 48, maxCharIntervalMs: 2, minCommitMs: 16};

export function MarkdownText() {
  const works = useContext(ReplyWorks);
  const plugins = useMemo(() => works
    ? [...remarkPlugins, placeWorks(works.slugs, works.streaming)] : remarkPlugins, [works]);
  return <MarkdownTextPrimitive className="ask-md" smooth={replyReveal} remarkPlugins={plugins} components={components} urlTransform={safeUrlTransform} preprocess={preprocessMarkdown} />;
}
