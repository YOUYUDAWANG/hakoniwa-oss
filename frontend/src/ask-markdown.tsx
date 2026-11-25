// 回复正文：Markdown 用 assistant-ui 的原件（流式中半截的代码块、表格由它和 react-markdown 兜住），
// 表格等 GFM 语法靠 remark-gfm，代码高亮用 highlight.js 的核心加常用语言。
// 只带这十几种语言是为了包体积：全量 highlight.js 近 1MB，这样约 60KB；别的语言照常显示，只是不上色。
import { memo, useMemo, useState } from 'react';
import type React from 'react';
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

const OWN_IMAGE = /^\/api\/(?:nijika\/drawings\/\d+\/image|chat\/files\/[\w-]+)$/;
const HAKONIWA_DEEP_LINK = /^hakoniwa:\/\/(?:space|creation)\/[a-zA-Z0-9_/?=&.-]*$/;

// 点开她发的图在本页的看图层里放大（App 挂上 showImage），不开新标签页：装到主屏的箱庭里新开的一页没有返回，
// 看完回不来（2026-11-16 需求说明：「现在对话里点开图 放大看就退不出去了」）。⌘ 点、中键照旧在新标签开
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
const components = memoizeMarkdownComponents({
  // hakoniwa://space/<page>?... 与 hakoniwa://creation/<slug> 渲染为就地切页胶囊，不开空白新窗口；其余外链新窗口开
  a: ({node: _node, href, children, ...props}: MdProps<'a'>) => (typeof href === 'string' && HAKONIWA_DEEP_LINK.test(href)
    ? <button type="button" className="ask-capsule" onClick={() => openDeepLink?.(href)}>
      <span>{children}</span><span className="ask-capsule-arr" aria-hidden="true">›</span>
    </button>
    : <a {...props} href={href} target="_blank" rel="noopener noreferrer">{children}</a>),
  // 宽表格自己横向滚，不撑破消息列
  table: ({node: _node, ...props}: MdProps<'table'>) => <div className="ask-table"><table {...props} /></div>,
  // 回复里的图只加载箱庭自己的两种地址（助手画的图、存进箱庭的文件）；外链图不加载，改成可点的链接——
  // 加载外链图等于把「谁在什么时候看了这段回复」告诉那个网站（2026-11-15，和整页对话、气泡同一条规则）
  img: ({node: _node, src, alt, ...props}: MdProps<'img'>) => (typeof src === 'string' && OWN_IMAGE.test(src)
    ? <a href={src} className="ask-img" target="_blank" rel="noopener noreferrer" onClick={zoom(src, alt || '')}><img {...props} src={src} alt={alt || ''} loading="lazy" /></a>
    : <a href={typeof src === 'string' ? src : undefined} target="_blank" rel="noopener noreferrer">{alt || '图片'}</a>),
  CodeHeader,
  SyntaxHighlighter: Highlighted,
});
// 单个换行按换行显示（soft-breaks.js 里有起因）：聊天里一行就是一行，清单不再被挤成一段
const remarkPlugins = [remarkGfm, remarkSoftBreaks];

// 流式到一半的链接「[名字](https://exa」会把半截地址原样露出来：结尾这种没闭合的先只显示名字
const hideHalfLink = (text: string) => text.replace(/\[([^\]\n]*)\]\([^)\s]*$/, '$1');

export function MarkdownText() {
  return <MarkdownTextPrimitive className="ask-md" remarkPlugins={remarkPlugins} components={components} urlTransform={safeUrlTransform} preprocess={hideHalfLink} />;
}
