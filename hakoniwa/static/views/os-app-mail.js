// 邮件原信外链提取与智能自适应高度沙箱 HTML 预览辅助（供 space/mail-view.js 与 space/mail-studio.js 复用）
import { el } from '../lib.js';

const URL_FALLBACK_RE = /https?:\/\/[^\s<>"')\]）】]+/gi;
const RICH_HTML_TAG_RE = /<(table|img|h[1-6]|ul|ol|blockquote|hr|section|article|header|footer|strong|b|a\b)/i;

export function extractMailLinks(m) {
  const out = [];
  const seen = new Set();
  const pushLink = (rawUrl, rawLabel = '') => {
    const url = String(rawUrl || '').trim().replace(/[.,;:!?。，；！）\]]+$/, '');
    if (!/^https?:\/\//i.test(url) || seen.has(url)) return;
    if (/unsubscribe|退订|配信停止|tracking\/pixel|\.gif(\?|$)|\.png(\?|$)/i.test(url + ' ' + rawLabel)) return;
    seen.add(url);
    let host = '';
    try { host = new URL(url).hostname.replace(/^www\./, ''); } catch { host = '外部链接'; }
    const label = String(rawLabel || '').trim() || host;
    out.push({ label: label.slice(0, 28), host, url });
  };

  if (Array.isArray(m?.links)) {
    for (const item of m.links) {
      if (typeof item === 'string') pushLink(item);
      else if (item && typeof item === 'object') pushLink(item.url || item.href, item.label || item.text || item.title);
    }
  }
  if (!out.length && m?.body) {
    const matches = String(m.body).match(URL_FALLBACK_RE) || [];
    for (const u of matches.slice(0, 6)) pushLink(u);
  }
  return out.slice(0, 6);
}

/**
 * 智能判断一封邮件是否应默认使用 HTML 排版视图：
 * 含结构化标签（表格/图片/标题/列表/链接等）且非空时默认启用智能 HTML，纯文本来信仍保持透气纯文本。
 */
export function shouldAutoHtml(m) {
  const raw = String(m?.html || m?.html_body || '').trim();
  if (!raw || raw.length < 48) return false;
  if (RICH_HTML_TAG_RE.test(raw)) return true;
  return raw.length > 260 && /<(p|div)\b/i.test(raw);
}

/**
 * 在不放宽 iframe sandbox 的前提下，用纯离屏 DOMParser（不执行脚本、不发外链请求）测量安全 HTML 的渲染高度，
 * 彻底消除双滚动条。
 */
export function measureSafeHtmlHeight(rawHtml, widthPx = 640) {
  try {
    const w = Math.max(260, Math.min(Math.round(Number(widthPx) || 640), 1200));
    const parsed = new DOMParser().parseFromString(`<div>${String(rawHtml || '')}</div>`, 'text/html');
    const host = document.createElement('div');
    host.setAttribute('aria-hidden', 'true');
    host.style.cssText = [
      'position:fixed',
      'left:-99999px',
      'top:0',
      `width:${w}px`,
      'padding:14px 16px',
      'box-sizing:border-box',
      'visibility:hidden',
      'pointer-events:none',
      'font-family:-apple-system,BlinkMacSystemFont,"Hiragino Sans","PingFang SC",sans-serif',
      'font-size:14px',
      'line-height:1.65',
      'word-break:break-word',
      'overflow-wrap:anywhere',
    ].join(';');
    const frag = parsed.body.firstElementChild;
    if (frag) {
      // 防御性移除任何潜在脚本/样式/外链网络触发源
      for (const bad of frag.querySelectorAll('script,style,iframe,object,embed,link,meta,base,svg')) bad.remove();
      for (const img of frag.querySelectorAll('img')) {
        const src = img.getAttribute('src') || '';
        if (!src.startsWith('data:')) {
          img.removeAttribute('src');
          img.style.display = 'inline-block';
          img.style.minHeight = '24px';
        }
        img.style.maxWidth = '100%';
        img.style.height = 'auto';
      }
      for (const tbl of frag.querySelectorAll('table')) tbl.style.maxWidth = '100%';
      for (const n of frag.querySelectorAll('*')) {
        for (const attr of [...n.attributes]) {
          if (/^on/i.test(attr.name)) n.removeAttribute(attr.name);
        }
      }
      host.append(...frag.childNodes);
    }
    document.body.append(host);
    const h = Math.ceil(host.scrollHeight || host.getBoundingClientRect().height || 0);
    host.remove();
    return Math.max(140, Math.min(h + 36, 2400));
  } catch {
    return 420;
  }
}

export function buildSafeHtmlFrame(rawHtml, { theme = 'paper', widthPx = 640 } = {}) {
  const isDark = theme === 'dark';
  const styleBody = isDark
    ? `
      html,body{margin:0;padding:14px 16px;font-family:-apple-system,BlinkMacSystemFont,"Hiragino Sans","PingFang SC",sans-serif;font-size:14px;line-height:1.65;color:#ece5da;background:#1a1816;word-break:break-word;overflow-wrap:anywhere;}
      a{color:#f5b864;text-decoration:underline;text-underline-offset:2px;}
      hr{border:0;border-top:1px solid rgba(255,248,235,0.12);margin:14px 0;}
      blockquote{margin:10px 0;padding:4px 12px;border-left:2px solid rgba(245,184,100,0.45);color:rgba(236,229,218,0.78);}
      table{max-width:100%!important;border-collapse:collapse;}
      td,th{border-color:rgba(255,248,235,0.14);}
      img{max-width:100%;height:auto;border-radius:8px;background:rgba(255,255,255,0.04);}
      pre,code{white-space:pre-wrap;word-break:break-all;background:rgba(255,255,255,0.06);border-radius:6px;padding:2px 5px;}
    `
    : `
      html,body{margin:0;padding:14px 16px;font-family:-apple-system,BlinkMacSystemFont,"Hiragino Sans","PingFang SC",sans-serif;font-size:14px;line-height:1.65;color:#1c1917;background:#faf8f4;word-break:break-word;overflow-wrap:anywhere;}
      a{color:#b45309;text-decoration:underline;text-underline-offset:2px;}
      hr{border:0;border-top:1px solid rgba(28,25,23,0.12);margin:14px 0;}
      blockquote{margin:10px 0;padding:4px 12px;border-left:2px solid rgba(180,83,9,0.4);color:#57534e;}
      table{max-width:100%!important;border-collapse:collapse;}
      img{max-width:100%;height:auto;border-radius:8px;}
      pre,code{white-space:pre-wrap;word-break:break-all;background:rgba(28,25,23,0.05);border-radius:6px;padding:2px 5px;}
    `;
  const doc = `<!doctype html><html><head><meta charset="utf-8"><base target="_blank"><style>${styleBody}</style></head><body>${String(rawHtml || '')}</body></html>`;
  const heightPx = measureSafeHtmlHeight(rawHtml, widthPx);
  return el('iframe', {
    class: `os-mail-safe-html-frame${isDark ? ' is-dark-frame' : ' is-paper-frame'}`,
    sandbox: 'allow-popups allow-popups-to-escape-sandbox',
    referrerpolicy: 'no-referrer',
    title: '原信安全排版预览',
    style: `height:${heightPx}px`,
    srcdoc: doc,
  });
}
