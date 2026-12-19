// 邮箱发件人署名与纯文本正文链接化辅助（供 space/mail-view.js 与 space/decide-sheet.js 复用）
import { el } from '../lib.js';

export const byWho = (s = '') => {
  const str = String(s || 'butler:');
  if (str === 'owner' || str.startsWith('owner:')) return '你';
  if (str === 'nijika' || str.startsWith('nijika:')) return '虹夏';
  if (str === 'butler' || str.startsWith('butler:')) return '管家';
  return str.replace(/^key:/, '');
};

export const wrote = (s) => {
  const n = byWho(s);
  return /[a-z0-9]$/i.test(n) ? `${n} ` : n;
};

export function bodyText(text) {
  const box = el('div', { class: 'mail-body' });
  const re = /https?:\/\/[^\s<>（）()「」"'，。]+/g;
  let last = 0;
  for (const m of String(text || '').matchAll(re)) {
    if (m.index > last) box.append(document.createTextNode(text.slice(last, m.index)));
    box.append(el('a', { href: m[0], target: '_blank', rel: 'noopener noreferrer' }, m[0].length > 80 ? m[0].slice(0, 77) + '…' : m[0]));
    last = m.index + m[0].length;
  }
  box.append(document.createTextNode(String(text || '').slice(last)));
  return box;
}
