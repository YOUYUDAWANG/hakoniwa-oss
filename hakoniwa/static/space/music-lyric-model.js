// 歌词的时间模型（不碰界面，node 里能直接测）。
// 服务端给的每一行：{ t: 开始毫秒 | null, text, sub?: 译文, d?: 这一行唱多久, w?: [[相对行首毫秒, 唱多久, 字], ...],
//   duet?: true（双人对唱副唱）, bg?: [{ t, text, d?, w?, sub? }, ...]（背景和声） }。
// 这里把它整理成界面要画的一条条：歌词行（line）和间奏（gap）。
// 只用真实的时间：没有逐字时间的行不伪造逐字效果；没有对唱/和声标注的独唱不伪造；间奏只在数据里看得出来时才画。

export const GAP_MIN = 4000;       // 空行到下一句至少隔这么久，才当成一段间奏画出来
export const GAP_AFTER_LINE = 8000; // 知道一行唱到哪（有 d）时，唱完到下一句隔这么久也算间奏
export const INTRO_MIN = 4000;     // 第一句之前至少有这么久的前奏，才画前奏的点

function cleanWords(ln, text) {
  if (!Array.isArray(ln.w) || ln.w.length < 2 || ln.t == null) return null;
  const words = [];
  for (const w of ln.w) {
    if (!Array.isArray(w) || typeof w[2] !== 'string') return null;
    const off = Number(w[0]), dur = Number(w[1]);
    if (!Number.isFinite(off) || !Number.isFinite(dur) || off < 0 || dur < 0) return null;
    words.push({ off, dur, text: w[2] });
  }
  // 拼回去要和整行一字不差，不然字和时间对不上
  return words.map((w) => w.text).join('').trim() === text ? words : null;
}

// 歌词文件开头常带的歌名行和署名行（「Ditto – 250 Remix - NewJeans」「曲：250/Ylva Dimberg」「制作人：250」）。
// 顶栏那一小条只该放正在唱的那句：2026-11-16 线上暂停在开头时左上角第二行是重复的歌名或「曲：…」。
// 署名的词表照服务端 music_media._CREDIT_LINE（歌词候选预览用的那份）。
const CREDIT_LINE = new RegExp('^\\s*(作?词|作?曲|编曲|作詞|編曲|唄|歌|演唱|原唱|制作人?|監製|监制|出品|混音|母带|录音|和声|吉他|贝斯|鼓|键盘|弦乐|'
  + 'vocals?|lyrics?|music|arrange[a-z]*|produc[a-z]*|mix[a-z]*|master[a-z]*|op|sp)\\s*[:：]', 'i');
const PURE_MUSIC_LINE = /^(?:此歌曲为没有填词的纯音乐[，,\s]*请(?:您)?欣赏|纯音乐[，,\s]*(?:请欣赏|无歌词)?|純音樂[，,\s]*(?:請欣賞|無歌詞)?|instrumental(?:\s+only)?)$/i;
const squash = (x) => String(x || '').toLowerCase().replace(/[\s\-–—_·・\/()（）「」『』《》'"]+/g, '');

export function isCreditLine(text) {
  return CREDIT_LINE.test(String(text || ''));
}

export function isPureMusicLine(text) {
  return PURE_MUSIC_LINE.test(String(text || '').trim());
}

// 有些歌词把读音用括号写在汉字后面：「言(い)い聞(き)かせた」。读着很吵，默认去掉（2026-11-28 听歌页改字幕式时一起定的）。
// 只在整首里出现至少 3 处时才去，免得把偶尔一句汉字后面的括号和声误删。
const RUBY = /([\p{Script=Han}々〆ヶ])[（(][\p{Script=Hiragana}\p{Script=Katakana}ー]{1,8}[)）]/gu;
const RUBY_ONLY = /^[（(][\p{Script=Hiragana}\p{Script=Katakana}ー]{1,8}[)）]$/u;
const HAN_END = /[\p{Script=Han}々〆ヶ]$/u;
export const stripRuby = (text) => String(text ?? '').replace(RUBY, '$1');

function hasInlineRuby(lines) {
  let n = 0;
  for (const ln of lines) {
    n += (String(ln?.text || '').match(RUBY) || []).length;
    if (n >= 3) return true;
  }
  return false;
}

// 逐字时间里读音常常单独成一块（「聞」「(き)」）：跟在汉字后面的那块整块丢掉，其余块里夹着的照样去掉
function dropRuby(ln) {
  if (!ln || typeof ln.text !== 'string') return ln;
  const out = { ...ln, text: stripRuby(ln.text) };
  if (Array.isArray(ln.w)) {
    out.w = ln.w.filter((w, i) => !(Array.isArray(w) && RUBY_ONLY.test(String(w[2] || '')) && HAN_END.test(String(ln.w[i - 1]?.[2] || ''))))
      .map((w) => (Array.isArray(w) && typeof w[2] === 'string' ? [w[0], w[1], stripRuby(w[2])] : w));
  }
  if (Array.isArray(ln.bg)) {
    out.bg = ln.bg.map(dropRuby);
  }
  return out;
}

function cleanBgEntries(rawBg, synced) {
  if (!Array.isArray(rawBg) || !rawBg.length) return null;
  const out = [];
  for (const b of rawBg) {
    if (!b || typeof b !== 'object') continue;
    const text = String(b.text || '').trim();
    if (!text) continue;
    const t = synced && b.t != null && Number.isFinite(Number(b.t)) ? Number(b.t) : null;
    const entry = { t, text };
    const sub = typeof b.sub === 'string' ? b.sub.trim() : '';
    if (sub) entry.sub = sub;
    const d = Number(b.d);
    if (t != null && Number.isFinite(d) && d > 0) entry.d = d;
    const words = t != null ? cleanWords({ ...b, t }, text) : null;
    if (words) entry.words = words;
    out.push(entry);
  }
  return out.length ? out : null;
}

/** 单行（含其内嵌背景和声）真实唱完的绝对毫秒；无时长信息时返回 null。 */
export function lineEndMs(item) {
  if (!item || item.kind !== 'line' || item.t == null) return null;
  let end = null;
  if (Number.isFinite(item.d) && item.d > 0) {
    end = item.t + item.d;
  } else if (Array.isArray(item.words) && item.words.length) {
    const last = item.words[item.words.length - 1];
    end = item.t + last.off + last.dur;
  }
  if (Array.isArray(item.bg)) {
    for (const b of item.bg) {
      if (b.t == null) continue;
      let bEnd = null;
      if (Number.isFinite(b.d) && b.d > 0) bEnd = b.t + b.d;
      else if (Array.isArray(b.words) && b.words.length) {
        const last = b.words[b.words.length - 1];
        bEnd = b.t + last.off + last.dur;
      }
      if (bEnd != null && (end == null || bEnd > end)) end = bEnd;
    }
  }
  return end;
}

/** 顶栏歌词用的行：去掉署名行，和开头几行里只是歌名（或「歌名 - 歌手」）的那一行。以歌名开头的真歌词不动。 */
export function topLyricLines(lines, song = {}) {
  const title = squash(song.title);
  const artist = squash(song.artist);
  const src = Array.isArray(lines) ? lines : [];
  const isTitle = (text) => {
    const x = squash(text);
    return Boolean(title) && (x === title || (Boolean(artist) && x.startsWith(title) && x.endsWith(artist)));
  };
  return src.filter((ln, i) => {
    const text = String(ln?.text || '').trim();
    if (!text) return true;
    if (isCreditLine(text) || isPureMusicLine(text)) return false;
    if (i < 3 && isTitle(text)) return false;
    return true;
  });
}

/** 把服务端的行整理成要画的条目。synced=false 时只留有字的行，都不带时间。 */
export function buildItems(lines, synced = true) {
  const src0 = Array.isArray(lines) ? lines : [];
  const src = hasInlineRuby(src0) ? src0.map(dropRuby) : src0;
  const out = [];
  const nextSungAt = (from) => {
    for (let j = from; j < src.length; j++) {
      const l = src[j];
      if (l && l.t != null && String(l.text || '').trim()) return Number(l.t);
    }
    return null;
  };
  for (let i = 0; i < src.length; i++) {
    const ln = src[i];
    if (!ln) continue;
    const text = String(ln.text || '').trim();
    const t = synced && ln.t != null && Number.isFinite(Number(ln.t)) ? Number(ln.t) : null;
    if (!text) {
      // 带时间的空行是歌词文件里标出来的间奏
      if (t == null) continue;
      const until = nextSungAt(i + 1);
      if (until != null && until - t >= GAP_MIN && out[out.length - 1]?.kind !== 'gap') out.push({ kind: 'gap', t, until });
      continue;
    }
    const item = { kind: 'line', t, text };
    const sub = typeof ln.sub === 'string' ? ln.sub.trim() : '';
    if (sub) item.sub = sub;
    const d = Number(ln.d);
    if (t != null && Number.isFinite(d) && d > 0) item.d = d;
    const words = t != null ? cleanWords(ln, text) : null;
    if (words) item.words = words;
    if (ln.duet) item.duet = true;
    const bg = cleanBgEntries(ln.bg, synced);
    if (bg) item.bg = bg;
    out.push(item);
    // 这一行（含背景和声）唱到哪是知道的：唱完以后隔很久才有下一句，中间就是间奏
    const end = lineEndMs(item);
    if (end != null) {
      const until = nextSungAt(i + 1);
      if (until != null && until - end >= GAP_AFTER_LINE) out.push({ kind: 'gap', t: end, until });
    }
  }
  if (synced) {
    const first = out[0];
    if (first?.kind === 'line' && first.t != null && first.t >= INTRO_MIN) out.unshift({ kind: 'gap', t: 0, until: first.t });
    else if (first?.kind === 'gap') first.t = 0;
  }
  return out;
}

/** 现在唱到第几条（没开始是 -1）。 */
export function activeIndex(items, ms) {
  let idx = -1;
  for (let i = 0; i < items.length; i++) {
    const t = items[i].t;
    if (t != null && t <= ms) idx = i;
  }
  return idx;
}

/**
 * 并发重叠高亮解算（对唱抢拍 / 主唱尾音叠背景和声）：
 * - primary：主焦点行索引（决定弹簧滚动锚点与景深中心），与 activeIndex(items, ms + lead) 一致；
 * - active：所有当前活跃行索引（升序），除 primary 外还包含仍在真实演唱/和声时间窗内的邻近前序行。
 */
export function activeIndices(items, ms, lead = 0) {
  const primary = activeIndex(items, ms + lead);
  if (primary < 0) return { primary: -1, active: [] };
  const active = [];
  const start = Math.max(0, primary - 4);
  for (let i = start; i < primary; i++) {
    const it = items[i];
    if (it?.kind !== 'line' || it.t == null || it.t > ms + lead) continue;
    const end = lineEndMs(it);
    if (end != null && ms < end - 40) active.push(i);
  }
  active.push(primary);
  return { primary, active };
}

const clamp01 = (v) => (v < 0 ? 0 : v > 1 ? 1 : v);

/** 这一行每个字唱到了多少（0 到 1）。 */
export function wordProgress(item, ms) {
  if (!item?.words) return [];
  return item.words.map((w) => clamp01((ms - item.t - w.off) / Math.max(60, w.dur)));
}

/** 间奏走到了多少（0 到 1）。 */
export function gapProgress(item, ms) {
  if (item?.kind !== 'gap') return 0;
  return clamp01((ms - item.t) / Math.max(1, item.until - item.t));
}

// 保持逐字时间片原样，只在可换行位置分组。超长个别词仍允许浏览器折行。
let jaSegmenter;
export function lyricPhrases(text) {
  if (!text || text.length < 10 || !/[ぁ-んァ-ヶ]/.test(text) || typeof Intl.Segmenter !== 'function') return [text];
  jaSegmenter ??= new Intl.Segmenter('ja', { granularity: 'word' });
  const groups = [];
  for (const { segment } of jaSegmenter.segment(text)) {
    const prev = groups.at(-1);
    const join = /^[っゃゅょぁぃぅぇぉー、。！？…」』]/.test(segment) || /[っ「『]$/.test(prev)
      || /^(を|は|に|が|へ|で|と|も|の|なか|ない|られる|た|て|なら|かな)$/.test(segment);
    if (prev && join && prev.length + segment.length <= 7 && !/\s/.test(prev)) groups[groups.length - 1] += segment;
    else groups.push(segment);
  }
  return groups;
}

// parts 可以是文字，也可以是与时间片一一对应的节点。分词边界不能切开时间片。
export function wrapLyricParts(parts, wrap) {
  const strings = parts.map(p => typeof p === 'string' ? p : p.textContent);
  const groups = lyricPhrases(strings.join(''));
  if (groups.length < 2) return parts;
  const result = [];
  let start = 0, end = 0, limit = 0;
  for (const group of groups) {
    limit += group.length;
    while (start < parts.length && end < limit) {
      const i = start;
      do { end += strings[start++].length; } while (start < parts.length && end < limit);
      if (start - i > 1 && end === limit) result.push(wrap(parts.slice(i, start)));
      else result.push(...parts.slice(i, start));
    }
  }
  return result;
}

/** 一个字拆成：前面的空白、字本身、后面的空白（空白不画进逐字的那一层里，免得行内块把它吃掉）。 */
export function splitWord(text) {
  const m = /^(\s*)([\s\S]*?)(\s*)$/.exec(String(text));
  return { lead: m[1], core: m[2], tail: m[3] };
}

/**
 * Apple Music / AMLL 纵向滚动物理弹簧参数策略（getPosYSpringPolicy）：
 * - 手动跳转（isSeeking）、间奏行（isInterlude）、首尾行或慢句无紧邻间隔时：
 *   采用低刚度丝绒弹簧 { stiffness: 90, damping: 15, mass: 1 }（ζ ≈ 0.79，约 800ms 柔顺落位）；
 * - 常规连续跟唱时按相邻两句间隔 intervalMs（100..800ms）自适应插值刚度 170..220，
 *   配合软着陆临界阻尼 damping = sqrt(stiffness) * 2.2，快歌跟得紧、慢歌浮得稳。
 */
export function getPosYSpringPolicy({ isSeeking = false, isInterlude = false, intervalMs = null } = {}) {
  if (isSeeking || isInterlude || intervalMs == null || !Number.isFinite(intervalMs) || intervalMs <= 0) {
    return { stiffness: 90, damping: 15, mass: 1 };
  }
  const clamped = Math.max(100, Math.min(800, intervalMs));
  const ratio = (1 - (clamped - 100) / 700) ** 0.2;
  const stiffness = +(170 + ratio * 50).toFixed(2);
  const damping = +(Math.sqrt(stiffness) * 2.2).toFixed(2);
  return { stiffness, damping, mass: 1 };
}

/**
 * Apple Music 焦点即时响应 + 后续行 45ms 波浪级联（computeStaggerDelays）：
 * - 当前唱到的焦点行（focalIndex）及其上方正在退场的行一律 0ms 立刻起步，绝不拖慢正在唱的这一句；
 * - 焦点行下方的可见后续行自上而下按 45ms 起步并按 /= 1.05 渐进收敛，保留绵密传导的波浪节奏；
 * - 手动点按跳转（disableStagger = true）时全屏 0ms 齐整滑向目标。
 */
export function computeStaggerDelays(rowsMeta, focalIndex = 0, disableStagger = false) {
  if (!Array.isArray(rowsMeta) || !rowsMeta.length) return [];
  if (disableStagger) return rowsMeta.map(() => 0);
  const out = new Array(rowsMeta.length).fill(0);
  let delay = 0;
  let step = 45;
  const pivot = Math.max(0, Number(focalIndex) || 0);
  for (let i = pivot + 1; i < rowsMeta.length; i++) {
    const m = rowsMeta[i];
    const h = Number(m?.height) || 0;
    const restY = Number(m?.restY) || 0;
    if (h > 0 && restY + h >= 0) {
      delay += step;
      step /= 1.05;
    }
    out[i] = Math.min(380, Math.round(delay));
  }
  return out;
}

const CJK_RE = /[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff\uac00-\ud7af]/;

/** 判定单个音节是否触发 Apple Music 长音强调呼吸光晕（时长 >= 1000ms 且非整句未切分长串）。 */
export function shouldEmphasizeWord(w) {
  if (!w || !(w.dur >= 1000)) return false;
  const trimmed = String(w.text || '').trim();
  if (!trimmed) return false;
  if (CJK_RE.test(trimmed)) return [...trimmed].length <= 6;
  if (/\s/.test(trimmed)) return false;
  return [...trimmed].length <= 12;
}

/**
 * 逐字音节运动解算（Apple Music 持续托举 + 长音强调光晕）：
 * - p：字面扫光进度 0..1（按真实音节时长 w.dur 推进）；
 * - lift：上浮曲线按 Math.max(1000, w.dur) 柔和抬升并保持托举（fill: both），彻底根治短音节上下打地鼠乱跳；
 * - glow：仅满足长音条件（>= 1000ms）的词触发钟形呼吸放大与漫射光晕。
 */
export function wordMotion(item, ms) {
  if (!item?.words) return [];
  return item.words.map((w) => {
    const elapsed = ms - item.t - w.off;
    const p = clamp01(elapsed / Math.max(60, w.dur));
    const fp = clamp01(elapsed / Math.max(1000, w.dur));
    const lift = fp <= 0 ? 0 : 1 - (1 - fp) ** 2.6;
    const glow = shouldEmphasizeWord(w) && p > 0.02 && p < 0.99
      ? Math.sin(Math.PI * p) ** 0.9
      : 0;
    return { p, lift, glow };
  });
}

/**
 * 前奏 / 间奏三圆点状态机（顺序渐亮 + 柔和呼吸 + 开唱前 650ms 两段式蓄力收拢退场）：
 * - 主体阶段：三颗圆点依次充盈点亮，整体以 1.0 <-> 1.07 缓慢呼吸；
 * - 距下一句开唱 <= 650ms 时：前 220ms 轻吸气膨胀至 1.13，后 430ms 收拢至 0.56 并淡出让位。
 */
export function interludeState(item, ms) {
  if (item?.kind !== 'gap') {
    return { dotOpacities: [0.25, 0.25, 0.25], scale: 1, leaving: false, containerOpacity: 0 };
  }
  const total = Math.max(1, item.until - item.t);
  const remain = item.until - ms;
  const leaveWindow = Math.min(650, total * 0.25);
  const bodySpan = Math.max(1, total - leaveWindow);
  const bodyP = clamp01((ms - item.t) / bodySpan);
  const dotOpacities = [0, 1, 2].map((n) => +(0.25 + 0.75 * clamp01(bodyP * 3 - n)).toFixed(3));

  if (remain <= 0) {
    return { dotOpacities: [1, 1, 1], scale: 0.56, leaving: true, containerOpacity: 0 };
  }
  if (remain < leaveWindow) {
    const lp = clamp01(1 - remain / leaveWindow);
    if (lp < 0.34) {
      const u = lp / 0.34;
      const swell = 1 + 0.13 * Math.sin((u * Math.PI) / 2);
      return { dotOpacities: [1, 1, 1], scale: +swell.toFixed(4), leaving: false, containerOpacity: 1 };
    }
    const v = (lp - 0.34) / 0.66;
    const eased = 1 - (1 - v) ** 2.2;
    const shrink = 1.13 - (1.13 - 0.56) * eased;
    const op = +(1 - eased).toFixed(3);
    return { dotOpacities: [1, 1, 1], scale: +shrink.toFixed(4), leaving: true, containerOpacity: op };
  }
  const breath = 1 + 0.04 * (1 - Math.cos(((ms - item.t) / 1400) * Math.PI));
  return {
    dotOpacities,
    scale: +breath.toFixed(4),
    leaving: false,
    containerOpacity: 1,
  };
}
