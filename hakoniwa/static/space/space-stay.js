// 新空间里说话时留在当前画面（2026-11-12）。
// 呼出对话、带着这首歌跟她聊、发送，都不改姿态、不改地址。
// 地址如果没写姿态，保持眼前这一页，不要因为重画掉回当下台面。
// 「说说这首」仍是她在听歌页里说一句（主干已上线），不从这里改道进对话。

import { POSTURES, RETIRED_CONSUMER_POSTURES, RETIRED_SHOWCASE_POSTURES } from './space-postures.js';

export const SPACE_POSTURES = [...POSTURES.map(([id]) => id), 'mercari', 'ledger', 'rhythm'];
// 旧链接还写着全景视界、t3 或已收起的消费/展示页；这里只负责认出来，换成哪一个入口由壳层的 resolvePosture 决定。
const HASH_POSTURES = new Set([...SPACE_POSTURES, 'observatory', 't3', ...RETIRED_CONSUMER_POSTURES, ...RETIRED_SHOWCASE_POSTURES]);

export function postureInHash(hash) {
  const raw = String(hash || '');
  if (!raw.startsWith('#/space')) return '';
  const q = raw.includes('?') ? raw.split('?')[1] : '';
  const named = (new URLSearchParams(q).get('posture') || '').toLowerCase();
  if (HASH_POSTURES.has(named)) return named;
  const base = raw.split('?')[0];
  if (base === '#/space' || base === '#/space/') return q ? '' : 'desk';
  const sub = base.match(/^#\/space\/([a-z0-9_-]+)/i);
  const fromPath = sub ? sub[1].toLowerCase() : '';
  return HASH_POSTURES.has(fromPath) ? fromPath : '';
}

/** 识别设置深链（#/space/settings 或旧链接 #/settings），保留分页与邮箱 OAuth 回调参数。 */
export function parseSettingsHash(hash) {
  const raw = String(hash || '');
  const m = raw.match(/^#\/(?:space\/)?settings(?:\?(.*))?$/i);
  if (!m) return null;
  const params = new URLSearchParams(m[1] || '');
  const mail = (params.get('mail') || '').trim();
  const mailError = (params.get('mail_error') || '').trim();
  const tab = (params.get('tab') || '').trim() || ((mail || mailError) ? 'connections' : '');
  return { tab, mail, mailError };
}

/** 已经在新空间里、地址仍是 #/space 或设置深链：不要拆掉重画。重画时地址没写姿态会掉回当下台面。 */
export function keepSpaceMounted(hash, { inSpace = false, hasRoot = false } = {}) {
  const raw = String(hash || '');
  return Boolean(inSpace && hasRoot && (raw.startsWith('#/space') || parseSettingsHash(raw)));
}

/** 地址里写了姿态就跟着走；没写就留在当前页，不要当成当下台面。 */
export function postureAfterHash(current, hash) {
  const next = postureInHash(hash);
  if (next) return next;
  return SPACE_POSTURES.includes(current) ? current : 'desk';
}

export function hashWithPosture(hash, posture) {
  const raw = String(hash || '');
  const q = raw.includes('?') ? raw.split('?')[1] : '';
  const params = new URLSearchParams(q);
  params.set('posture', posture);
  return `#/space?${params.toString()}`;
}

/**
 * 页面进入记录。只记在内存里，不调用 history.pushState / back，
 * 浏览器自己的后退和地址栏维持原样。
 * 已经在台面，或没有来处时，retreat 返回 null。
 */
export function createPostureTrail(homeId = 'desk') {
  const stack = [];
  const limit = 40;
  return {
    note(from, to, { record = true } = {}) {
      if (!record || from == null || from === '' || from === to) return;
      stack.push(from);
      if (stack.length > limit) stack.shift();
    },
    retreat(current) {
      if (current === homeId || stack.length === 0) return null;
      return stack.pop();
    },
    depth() { return stack.length; },
  };
}

// An explicitly requested draft may still save after leaving; opening it needs the same visit.
export async function continueGalleryWork({ src, title, item, generation }, { isCurrent, loadAtelier, open, onSaved }) {
  if (item?.kind === 'atelier') {
    if (isCurrent(generation)) open({ workId: item.workId, versionId: item.versionId });
    return;
  }
  const atelier = await loadAtelier();
  const workId = await atelier.startFromImage(src, title);
  const openWork = () => open({ workId });
  if (isCurrent(generation)) openWork();
  else onSaved(openWork);
}

/** 「跟她聊这首」和顶栏、侧面、⌘K 用同一条对话。autoSend 才把这句话送出去。 */
export function songTalkContext(song, { autoSend = false, focusInput = true } = {}) {
  const name = String(song?.title || '').trim();
  const artist = String(song?.artist || '').trim();
  const title = name ? `《${name}》` : '听歌';
  const prompt = autoSend && name ? `说说这首${title}${artist ? `（${artist}）` : ''}` : '';
  return {
    area: '同听音乐',
    scope: {area:'music', object:String(song?.id || `${name}|${artist}`)},
    focus: {app_label:'听歌',title:name,subtitle:artist,kind:'song',id:String(song?.id || '')},
    title,
    prompt,
    focusInput,
    autoSend: Boolean(prompt),
  };
}

/**
 * 把「叫出对话 / 带着话题问」包起来。
 * 里面就算误把姿态改回当下台面、或把地址改掉，也会在同一次调用里拨回去。
 */
export function createSpaceTalkController({
  getPosture,
  restorePosture,
  getHash,
  setHash,
  applySummon,
  askWithContext,
}) {
  function preserve(run) {
    const posture = getPosture();
    const hash = getHash();
    let result;
    try {
      result = run();
    } finally {
      if (getPosture() !== posture) restorePosture(posture);
      if (getHash() !== hash) setHash(hash);
    }
    return result;
  }
  return {
    summon(open, opts) {
      return preserve(() => applySummon(open, opts));
    },
    ask(ctx) {
      return preserve(() => {
        applySummon(true, { focus: ctx?.focusInput !== false });
        return askWithContext(ctx || {});
      });
    },
  };
}
