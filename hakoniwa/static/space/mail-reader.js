// 箱庭主力邮箱 · 高保真安全阅读器、反钓鱼提示、原排版双语对照与日程邀请卡（mail-reader.js）
// 继承 OM-1 / OM-2 / OM-4 工程不变量：Shadow DOM 样式隔离 + 自适应无双滚动条 + 引文折叠 + 外链域名核对。

import { confirmDialog, el, toast } from '../lib.js';

const TRUSTED_LINK_DOMAINS = new Set();
const HARD_QUOTE_SPLIT_PATTERNS = [
  /^-{2,}\s*Original Message\s*-{2,}$/i,
  /^-{2,}\s*原始邮件\s*-{2,}$/,
  /^-{2,}\s*Forwarded message\s*-{2,}$/i,
  /^差出人[:：]\s*.+/,
];
const SOFT_QUOTE_LEAD_PATTERNS = [
  /^On .{6,160} wrote:\s*$/i,
  /^在 .{6,160} 写道[:：]\s*$/,
];

const MULTI_PART_TLDS = new Set([
  'co.jp', 'ne.jp', 'or.jp', 'ac.jp', 'go.jp', 'co.uk', 'org.uk',
  'com.cn', 'net.cn', 'org.cn', 'com.au', 'com.tw', 'com.hk', 'co.kr',
]);

function hostnameOf(url) {
  try {
    return (new URL(url).hostname || '').toLowerCase().replace(/\.$/, '');
  } catch {
    return '';
  }
}

function registrableDomain(host) {
  const h = String(host || '').toLowerCase().replace(/\.$/, '');
  if (!h || !h.includes('.')) return h;
  const parts = h.split('.');
  if (parts.length >= 3 && MULTI_PART_TLDS.has(parts.slice(-2).join('.'))) {
    return parts.slice(-3).join('.');
  }
  return parts.slice(-2).join('.');
}

function sameSite(a, b) {
  if (!a || !b) return false;
  return registrableDomain(a) === registrableDomain(b);
}

/** 统一外链域名核对弹窗（阅读器正文与「链接 · N」折页共用，防钓鱼误触） */
export async function confirmExternalLink(href, senderDomain = '') {
  const url = String(href || '').trim();
  if (!/^https?:\/\//i.test(url)) return false;
  const targetDom = hostnameOf(url);
  if (!targetDom || sameSite(targetDom, senderDomain) || TRUSTED_LINK_DOMAINS.has(targetDom)) {
    window.open(url, '_blank', 'noopener,noreferrer');
    return true;
  }
  const ok = await confirmDialog(
    `即将打开外部链接，请确认目标域名是否可信：\n${targetDom}\n\n${url.slice(0, 180)}`,
    { title: '打开外部链接', confirm: '信任并打开' },
  );
  if (ok) {
    TRUSTED_LINK_DOMAINS.add(targetDom);
    window.open(url, '_blank', 'noopener,noreferrer');
  }
  return Boolean(ok);
}

/** 客户端二次安全清洗 DOM（配合服务端 mail_safety.py 形成纵深防御，确保 Shadow DOM 零 XSS） */
function scrubFragment(frag) {
  for (const bad of frag.querySelectorAll('script,iframe,object,embed,form,input,textarea,button,select,svg,math,link,meta,base')) {
    bad.remove();
  }
  for (const node of frag.querySelectorAll('*')) {
    for (const attr of [...node.attributes]) {
      const k = attr.name.toLowerCase();
      const v = String(attr.value || '').trim();
      if (k.startsWith('on') || k === 'srcdoc') {
        node.removeAttribute(attr.name);
      } else if ((k === 'href' || k === 'src') && /^\s*(?:javascript|vbscript|data:text\/html|data:image\/svg)/i.test(v)) {
        node.removeAttribute(attr.name);
      }
    }
  }
}

/** 折叠长邮件中的嵌套引用块（仅折明确引用标记或非全文主体的 blockquote，防误伤收据/海报正文） */
function foldBlockquotes(root) {
  const totalLen = (root.textContent || '').trim().length;
  const quotes = [...root.querySelectorAll('blockquote')].filter((bq) => {
    if (bq.parentElement?.closest('blockquote')) return false;
    const len = (bq.textContent || '').trim().length;
    if (len < 80) return false;
    const cls = `${bq.className || ''} ${bq.parentElement?.className || ''}`.toLowerCase();
    const isMarkedQuote = bq.getAttribute('type') === 'cite'
      || /\b(?:gmail_quote|yahoo_quoted|protonmail_quote|quote|quoted)\b/.test(cls);
    if (isMarkedQuote) return true;
    // 无明确引用标记时，若几乎占满全文（> 65%）绝不折叠，避免把整封收据/通知藏起来
    return totalLen > 0 && len / totalLen <= 0.65 && len >= 120;
  });
  for (const bq of quotes) {
    const wrap = document.createElement('div');
    wrap.className = 'hk-mail-quote-fold';
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'hk-mail-quote-toggle';
    btn.textContent = '··· 展开引用原文';
    bq.hidden = true;
    btn.addEventListener('click', () => {
      bq.hidden = !bq.hidden;
      btn.textContent = bq.hidden ? '··· 展开引用原文' : '收起引用原文';
    });
    bq.parentNode?.insertBefore(wrap, bq);
    wrap.append(btn, bq);
  }
}

/** 按文本节点原地应用译文或双语对照，100% 保留原 HTML 表格、按钮与链接排版（OM-4） */
function applyTranslationToRoot(root, translationMap, mode) {
  if (!translationMap || !(translationMap instanceof Map) || !translationMap.size || mode === 'original') return;
  const skipTags = new Set(['SCRIPT', 'STYLE', 'PRE', 'CODE', 'TEXTAREA']);
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const targets = [];
  let cur = walker.nextNode();
  while (cur) {
    const parent = cur.parentElement;
    if (parent && !skipTags.has(parent.tagName) && !parent.closest('.hk-mail-tr-line')) {
      const norm = (cur.nodeValue || '').replace(/\s+/g, ' ').trim();
      if (norm && translationMap.has(norm)) {
        const dst = translationMap.get(norm);
        if (dst && dst !== norm) targets.push({ node: cur, dst });
      }
    }
    cur = walker.nextNode();
  }
  for (const { node, dst } of targets) {
    if (mode === 'translated') {
      node.nodeValue = dst;
    } else if (mode === 'bilingual') {
      const span = document.createElement('span');
      span.className = 'hk-mail-tr-line';
      span.textContent = ` ${dst}`;
      node.parentNode?.insertBefore(span, node.nextSibling);
    }
  }
}

function isLightColorValue(raw) {
  const s = String(raw || '').trim().toLowerCase();
  if (!s) return false;
  if (s === 'white' || s === 'ivory' || s === 'snow' || s === 'ghostwhite' || s === 'whitesmoke' || s === 'linen' || s === 'floralwhite' || s === 'beige') {
    return true;
  }
  const hex = s.match(/^#([0-9a-f]{3}|[0-9a-f]{6})$/i);
  if (hex) {
    const h = hex[1].length === 3 ? hex[1].split('').map((c) => c + c).join('') : hex[1];
    const r = parseInt(h.slice(0, 2), 16);
    const g = parseInt(h.slice(2, 4), 16);
    const b = parseInt(h.slice(4, 6), 16);
    return (0.2126 * r + 0.7152 * g + 0.0722 * b) >= 185;
  }
  const rgb = s.match(/^rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})(?:\s*,\s*([0-9.]+))?\s*\)$/);
  if (rgb) {
    const alpha = rgb[4] !== undefined ? Number(rgb[4]) : 1;
    if (Number.isFinite(alpha) && alpha < 0.5) return false;
    const lum = 0.2126 * Number(rgb[1]) + 0.7152 * Number(rgb[2]) + 0.0722 * Number(rgb[3]);
    return lum >= 185;
  }
  return false;
}

function markLightSurfaces(root) {
  for (const node of root.querySelectorAll('[bgcolor], [style*="background"]')) {
    const bgAttr = node.getAttribute('bgcolor') || '';
    const bgStyle = node.style?.backgroundColor || '';
    if (isLightColorValue(bgStyle) || isLightColorValue(bgAttr)) {
      node.setAttribute('data-hk-light-bg', '1');
    }
  }
}

const SHADOW_BASE_CSS = `
:host {
  display: block;
  width: 100%;
  max-width: 100%;
  box-sizing: border-box;
  white-space: normal;
  text-shadow: none;
  letter-spacing: normal;
  font-weight: 400;
  text-align: left;
}
*, *::before, *::after { box-sizing: border-box; }
.hk-mail-viewport {
  width: 100%;
  max-width: 100%;
  overflow-x: hidden;
  overflow-y: visible;
  border-radius: 12px;
}
.hk-mail-viewport.is-scrollable {
  overflow-x: auto;
}
.hk-mail-scale-box {
  position: relative;
  width: 100%;
}
.hk-mail-doc {
  margin: 0; padding: 14px 16px; border-radius: 12px;
  font-family: -apple-system, BlinkMacSystemFont, "Hiragino Sans", "PingFang SC", sans-serif;
  font-size: 14.5px; line-height: 1.68; word-break: break-word; overflow-wrap: anywhere;
  white-space: normal; text-shadow: none;
  transition: background-color 140ms ease, color 140ms ease;
}
.hk-mail-doc[data-mail-theme="dark"] {
  color: #ece5da; background: rgba(24, 22, 20, 0.72);
}
.hk-mail-doc[data-mail-theme="paper"] {
  color: #1c1917; background: #faf8f4;
}
:where(.hk-mail-doc[data-mail-theme="dark"] [data-hk-light-bg="1"]) {
  color: #1c1917;
}
.hk-mail-doc a { color: #e5a952; text-decoration: underline; text-underline-offset: 2px; cursor: pointer; }
.hk-mail-doc[data-mail-theme="paper"] a,
:where(.hk-mail-doc[data-mail-theme="dark"] [data-hk-light-bg="1"]) a { color: #b45309; }
.hk-mail-doc img { max-width: 100%; height: auto; border-radius: 6px; }
.hk-mail-doc[data-mail-theme="dark"] img { background: rgba(255, 255, 255, 0.08); }
.hk-mail-doc table { max-width: 100% !important; border-collapse: collapse; }
.hk-mail-doc pre, .hk-mail-doc code { white-space: pre-wrap; word-break: break-all; border-radius: 6px; padding: 2px 5px; background: rgba(128,128,128,0.14); }
.hk-mail-doc blockquote { margin: 10px 0; padding: 4px 12px; border-left: 2px solid rgba(229,169,82,0.5); opacity: 0.85; }
.hk-mail-quote-toggle {
  display: inline-flex; align-items: center; padding: 2px 10px; margin: 6px 0;
  border-radius: 999px; border: 1px solid rgba(150,140,125,0.28); background: rgba(150,140,125,0.12);
  color: inherit; font-size: 12px; cursor: pointer; opacity: 0.8;
}
.hk-mail-quote-toggle:hover { opacity: 1; }
.hk-mail-tr-line {
  display: block; margin-top: 3px; padding-left: 8px;
  border-left: 2px solid rgba(229, 169, 82, 0.55);
  font-size: 0.94em; opacity: 0.92; color: #f4d6a0;
}
.hk-mail-doc[data-mail-theme="paper"] .hk-mail-tr-line,
:where(.hk-mail-doc[data-mail-theme="dark"] [data-hk-light-bg="1"]) .hk-mail-tr-line {
  color: #78350f; border-left-color: rgba(180, 83, 9, 0.45);
}
`;

/**
 * 构建高保真 Shadow DOM 邮件阅读容器（零双滚动条、动态等比缩放适配宽版 HTML 邮件、支持暗黑/纸白与原排版双语对照）。
 */
export function buildSafeMailReader(rawHtml, {
  theme = 'paper',
  senderDomain = '',
  translationMap = null,
  translationMode = 'original',
} = {}) {
  const host = el('div', { class: 'sp-mail-shadow-host' });
  const shadow = typeof host.attachShadow === 'function' ? host.attachShadow({ mode: 'open' }) : null;
  const viewport = document.createElement('div');
  viewport.className = 'hk-mail-viewport';
  const scaleBox = document.createElement('div');
  scaleBox.className = 'hk-mail-scale-box';
  const container = document.createElement('div');
  container.className = 'hk-mail-doc';
  container.setAttribute('data-mail-theme', theme === 'dark' ? 'dark' : 'paper');

  const tpl = document.createElement('template');
  tpl.innerHTML = String(rawHtml || '');
  scrubFragment(tpl.content);
  container.append(tpl.content);
  markLightSurfaces(container);
  foldBlockquotes(container);
  applyTranslationToRoot(container, translationMap, translationMode);

  // 宽版固定像素 HTML 邮件（如信用卡/日系商户 750px–1200px 模板）自动等比缩放适配阅读栏宽度，杜绝右侧裁切
  let lastAvailW = 0;
  let fitRaf = 0;
  const fitMailWidth = (force = false) => {
    fitRaf = 0;
    const availW = Math.floor(viewport.clientWidth);
    if (!availW || availW < 120) return;
    if (!force && availW === lastAvailW) return;
    lastAvailW = availW;

    container.style.transform = '';
    container.style.transformOrigin = '';
    container.style.width = '';
    scaleBox.style.width = '';
    scaleBox.style.height = '';
    viewport.classList.remove('is-scrollable');

    const naturalW = Math.ceil(Math.max(container.scrollWidth, container.offsetWidth));
    if (naturalW > availW + 2) {
      const scale = Math.max(0.35, availW / naturalW);
      container.style.width = `${naturalW}px`;
      container.style.transformOrigin = 'top left';
      container.style.transform = `scale(${scale})`;
      const scaledW = Math.ceil(naturalW * scale);
      const scaledH = Math.ceil(container.scrollHeight * scale);
      scaleBox.style.width = `${scaledW}px`;
      scaleBox.style.height = `${scaledH}px`;
      if (scaledW > availW + 2) viewport.classList.add('is-scrollable');
    }
  };
  const scheduleFit = (force = false) => {
    if (fitRaf) cancelAnimationFrame(fitRaf);
    fitRaf = requestAnimationFrame(() => fitMailWidth(force));
  };

  // 外链域名核对防钓鱼误触（复用统一 confirmExternalLink）
  container.addEventListener('click', (ev) => {
    if (ev.target?.closest?.('.hk-mail-quote-toggle')) {
      scheduleFit(true);
      return;
    }
    const anchor = ev.target?.closest?.('a[href]');
    if (!anchor) return;
    const href = anchor.getAttribute('href') || '';
    if (!/^https?:\/\//i.test(href)) return;
    const targetDom = hostnameOf(href);
    if (!targetDom || sameSite(targetDom, senderDomain) || TRUSTED_LINK_DOMAINS.has(targetDom)) return;
    ev.preventDefault();
    void confirmExternalLink(href, senderDomain);
  });

  for (const img of container.querySelectorAll('img')) {
    if (!img.complete) {
      img.addEventListener('load', () => scheduleFit(true), { once: true });
      img.addEventListener('error', () => scheduleFit(true), { once: true });
    }
  }

  scaleBox.append(container);
  viewport.append(scaleBox);

  if (shadow) {
    const baseStyle = document.createElement('style');
    baseStyle.textContent = SHADOW_BASE_CSS;
    shadow.append(baseStyle, viewport);
  } else {
    host.append(viewport);
  }

  if (typeof ResizeObserver === 'function') {
    const ro = new ResizeObserver(() => scheduleFit(false));
    ro.observe(viewport);
  }
  scheduleFit(true);
  return host;
}

/** 纯文本正文引文折叠（收严正则防误伤日期正文，且纯文本行内对齐 HTML 分段译文） */
export function buildPlainBodyWithFold(rawText, { translationMap = null, translationMode = 'original' } = {}) {
  const lines = String(rawText || '').replace(/\r\n/g, '\n').split('\n');
  let splitIdx = -1;
  const nextNonEmpty = (from) => {
    for (let j = from; j < lines.length; j += 1) {
      const t = lines[j].trim();
      if (t) return t;
    }
    return '';
  };
  for (let i = 1; i < lines.length; i += 1) {
    const ln = lines[i].trim();
    if (!ln) continue;
    if (HARD_QUOTE_SPLIT_PATTERNS.some((rx) => rx.test(ln))) {
      splitIdx = i;
      break;
    }
    if (SOFT_QUOTE_LEAD_PATTERNS.some((rx) => rx.test(ln)) && nextNonEmpty(i + 1).startsWith('>')) {
      splitIdx = i;
      break;
    }
    if (ln.startsWith('>') && (lines[i + 1]?.trim().startsWith('>') || lines[i + 2]?.trim().startsWith('>'))) {
      splitIdx = i;
      break;
    }
  }
  const mainLines = splitIdx > 0 ? lines.slice(0, splitIdx) : lines;
  const quotedLines = splitIdx > 0 ? lines.slice(splitIdx) : [];

  // 预排译文条目（长片段优先），用于 HTML 分段在纯文本视图下的行内对齐
  const sortedEntries = (translationMap && translationMap instanceof Map && translationMap.size && translationMode !== 'original')
    ? [...translationMap.entries()].filter(([k, v]) => k && v && k !== v).sort((a, b) => b[0].length - a[0].length)
    : [];

  const translatePlainLine = (norm) => {
    if (!norm || !sortedEntries.length) return null;
    const direct = translationMap.get(norm);
    if (direct && direct !== norm) return direct;
    let out = norm;
    let hit = false;
    for (const [src, dst] of sortedEntries) {
      if (src.length < 2) continue;
      if (out.includes(src)) {
        out = out.split(src).join(dst);
        hit = true;
      }
    }
    return hit && out !== norm ? out : null;
  };

  const renderLines = (arr) => {
    const box = el('div', { class: 'sp-mail-plain-body' });
    for (const ln of arr) {
      const norm = ln.replace(/\s+/g, ' ').trim();
      const dst = translatePlainLine(norm);
      if (dst && dst !== norm && translationMode === 'translated') {
        box.append(el('div', { class: 'sp-mail-plain-line' }, dst));
      } else {
        box.append(el('div', { class: 'sp-mail-plain-line' }, ln || '\u00a0'));
        if (dst && dst !== norm && translationMode === 'bilingual') {
          box.append(el('div', { class: 'sp-mail-plain-tr' }, dst));
        }
      }
    }
    return box;
  };

  const wrap = el('div', { class: 'sp-mail-plain-wrap' }, renderLines(mainLines));
  if (quotedLines.length) {
    const qBox = el('div', { class: 'sp-mail-plain-quoted', hidden: true }, renderLines(quotedLines));
    const toggle = el('button', {
      type: 'button',
      class: 'sp-mail-chip sp-mail-quote-chip',
      onclick: () => {
        qBox.hidden = !qBox.hidden;
        toggle.textContent = qBox.hidden ? `··· 展开引用（${quotedLines.length} 行）` : '收起引用';
      },
    }, `··· 展开引用（${quotedLines.length} 行）`);
    wrap.append(toggle, qBox);
  }
  return wrap;
}

/** 渲染 6 维本地反钓鱼警示条（OM-2） */
export function buildPhishingBanner(security) {
  if (!security || !security.level) return null;
  const isDanger = security.level === 'danger';
  const authSummary = `SPF: ${security.spf || 'unknown'} · DKIM: ${security.dkim || 'unknown'} · DMARC: ${security.dmarc || 'unknown'}`;
  const detailNode = el('p', { class: 'sp-mail-sec-detail' }, security.detail || '');
  const metaNode = el('p', { class: 'sp-mail-sec-auth num', hidden: true }, authSummary);
  const toggleBtn = el('button', {
    type: 'button',
    class: 'sp-mail-chip',
    onclick: () => {
      metaNode.hidden = !metaNode.hidden;
      toggleBtn.textContent = metaNode.hidden ? '验真详情' : '收起';
    },
  }, '验真详情');
  return el('div', { class: `sp-mail-sec-banner ${isDanger ? 'is-danger' : 'is-warning'}`, role: 'alert' },
    el('div', { class: 'sp-mail-sec-head' },
      el('strong', {}, security.title || (isDanger ? '高危钓鱼邮件预警' : '发件身份校验提醒')),
      toggleBtn,
    ),
    detailNode,
    metaNode,
  );
}

/** 渲染邮件内 .ics 日程邀请卡片（冲突检测 + 一键写入箱庭日历与发回执，OM-4） */
export function buildIcsCard(invite, { onRespond } = {}) {
  if (!invite || !invite.start_at) return null;
  const fmt = (iso) => {
    try {
      return new Date(iso).toLocaleString('zh-CN', { month: 'short', day: 'numeric', weekday: 'short', hour: '2-digit', minute: '2-digit' });
    } catch {
      return iso;
    }
  };
  const conflicts = invite.conflicts || [];
  const conflictTxt = conflicts.length
    ? `与 ${conflicts.length} 项现有日程冲突（${conflicts[0].summary || '已有日程'}）`
    : '该时段空闲';
  const statusEl = el('span', { class: `sp-mail-ics-status ${conflicts.length ? 'is-conflict' : 'is-free'}` }, conflictTxt);
  let busy = false;
  let responded = false;
  const actionBtns = [];
  const mkBtn = (act, label, cls = 'sp-mail-chip') => {
    const btn = el('button', {
      type: 'button',
      class: cls,
      onclick: async () => {
        if (busy || responded || !onRespond) return;
        busy = true;
        for (const b of actionBtns) b.disabled = true;
        try {
          const res = await onRespond(act);
          responded = true;
          const skipped = res?.calendar_updated === false;
          const note = skipped
            ? (res.calendar_note || '这场是 Google 上的重复日程，日历没有改')
            : res?.reply_error
              ? `已${label}（已入日历，回执未发：${res.reply_error}）`
              : `已${label}`;
          statusEl.textContent = note;
          statusEl.className = `sp-mail-ics-status ${skipped || res?.reply_error ? 'is-conflict' : 'is-free'}`;
        } catch (err) {
          toast(err?.message || '日程响应失败，请重试', 'error');
          for (const b of actionBtns) b.disabled = false;
        } finally {
          busy = false;
        }
      },
    }, label);
    actionBtns.push(btn);
    return btn;
  };

  return el('div', { class: 'sp-mail-ics-card' },
    el('div', { class: 'sp-mail-ics-head' },
      el('strong', {}, invite.title || '日程邀请'),
      statusEl,
    ),
    el('div', { class: 'sp-mail-ics-meta num' }, `${fmt(invite.start_at)} — ${fmt(invite.end_at)}${invite.rrule ? ' · 周期会议' : ''}${invite.tz_unknown ? ' · 原时区未识别(按 UTC 换算)' : ''}`),
    invite.location ? el('div', { class: 'sp-mail-ics-meta' }, `地点：${invite.location}`) : null,
    invite.meeting_link
      ? el('button', {
        type: 'button',
        class: 'sp-mail-ics-link',
        onclick: () => void confirmExternalLink(invite.meeting_link, ''),
      }, '进入线上会议 ↗')
      : null,
    el('div', { class: 'sp-mail-ics-acts' },
      mkBtn('accept', '接受并入日历', 'sp-mail-chip is-on'),
      mkBtn('tentative', '暂定'),
      mkBtn('decline', '谢绝'),
    ),
  );
}

export function fmtMailMoney(amount, currency = 'JPY') {
  const n = Number(amount);
  if (!Number.isFinite(n)) return '';
  const cur = String(currency || 'JPY').toUpperCase();
  return cur === 'JPY' ? `¥${Math.round(n).toLocaleString('ja-JP')}` : `${n.toLocaleString('en-US', { maximumFractionDigits: 2 })} ${cur}`;
}

export function rowFinancePrefix(m) {
  const tx = m?.finance_links?.transactions?.[0];
  if (tx && !tx.voided) return `已记账 ${fmtMailMoney(tx.amount, tx.currency)} · `;
  const subs = m?.finance_links?.subscriptions;
  return Array.isArray(subs) && subs.length ? '已核对固定消费 · ' : '';
}

/** 组装列表行摘要文案（保留完整待办与 AI 摘要，避免彼此覆盖） */
export function formatThreadSnippet(t, financePrefix = '') {
  const rawSummary = String(t?.summary || '').trim();
  const rawAction = String(t?.action || '').trim();
  const rawSnip = String(t?.snippet || '').trim();
  let bodyLine = rawSummary || rawAction || rawSnip;
  if (t?.has_action && rawAction && rawSummary && !rawSummary.includes(rawAction) && !rawAction.includes(rawSummary)) {
    bodyLine = `${rawAction} · ${rawSummary}`;
  } else if (t?.has_action && rawAction) {
    bodyLine = rawAction;
  }
  return `${financePrefix || ''}${bodyLine}`;
}

/** 渲染阅读台顶部完整不截断摘要条 */
export function buildSummaryStrip(summary, { due = '' } = {}) {
  const txt = String(summary || '').trim();
  if (!txt) return null;
  return el('div', { class: 'sp-mail-summary-strip' },
    el('span', { class: 'sp-mail-summary-label' }, '摘要'),
    el('p', { class: 'sp-mail-summary-text' }, txt),
    due ? el('span', { class: 'sp-mail-status-pill num sp-mail-summary-due' }, `截止 ${String(due).slice(0, 10)}`) : null);
}
