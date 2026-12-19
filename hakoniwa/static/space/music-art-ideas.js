// Local instant preview only. A draw consumes no provider quota until the user submits an explicit request.
const PREMISES = {
  encounter: [
    ['借来的排练室', '不同世界的角色第一次同台，把陌生感留给彼此的眼神，不要摆合影。'],
    ['错过末班车', '不同世界的角色在同一个空站台等车，歌曲把这次偶遇变成故事。'],
    ['交换歌本', '两个世界的乐手临时换了彼此的歌本，用重新理解这首歌表现人物关系。'],
    ['雨停之前', '把相遇放到雨后漫反射的安静街口，用人物之间留出的距离讲故事。'],
    ['天台分一副耳机', '暮色降临时两位陌生角色各戴一边耳机听同一首副歌，风把视线吹向远处的城市灯火。'],
    ['旧唱片店同伸一手', '在光线偏暖的中古唱片架前同时停在同一张黑胶前，人物微侧头保持安静距离。'],
  ],
  parallel: [
    ['把舞台留在身后', '像演出结束之后的一个电影镜头，用场景光线回应这首歌。'],
    ['没有观众的彩排', '把歌曲当作一次只唱给自己听的彩排，动作自然克制。'],
    ['另一座城的回声', '像在另一座城市重新听见这首歌，把旋律变成记录当晚的片段。'],
    ['灯亮前一刻', '围绕歌曲的情绪拍下戏剧开始之前的一刻，不强行定格为海报。'],
    ['散场后的便利店窗边', '把原曲的余韵带进深夜微亮街角，保留熟悉人物或画风气质但完全换一种时刻与光影。'],
  ],
};
const MODES = new Set(['encounter', 'parallel', 'lyric', 'mystery']);
const roleId = ({ team, name }) => JSON.stringify([team, name]);

function weighted(items, metric, random) {
  if (!items.length) return null;
  const w = items.map(item => 1 / (1 + metric(item)));
  let draw = random() * w.reduce((n, v) => n + v, 0);
  return items.find((_, i) => (draw -= w[i]) < 0) ?? items.at(-1);
}

function collect(catalog) {
  return (catalog || []).flatMap(work => (work.units || []).flatMap(unit => (unit.members || [])
    .filter(role => role.name && unit.key)
    .map(role => ({ team: unit.key, name: role.name, unit: unit.label, work: work.label }))));
}

function pickLyricLine(lyricLines, currentLyric, lastLyric, random) {
  const clean = (Array.isArray(lyricLines) ? lyricLines : [])
    .map(s => String(s || '').replace(/\s+/g, ' ').trim())
    .filter(s => s.length >= 4 && s.length <= 64 && !/^[\[\(（【]/.test(s) && !/作词|作曲|编曲|混音|制作|Lyric|Music/i.test(s));
  const cur = String(currentLyric || '').replace(/\s+/g, ' ').trim();
  if (cur.length >= 4 && cur !== lastLyric && !clean.length) return cur;
  if (cur.length >= 4 && !lastLyric) return cur;
  const pool = [...new Set([cur, ...clean].filter(s => s.length >= 4))];
  if (!pool.length) return '';
  const fresh = pool.filter(s => s !== lastLyric);
  return weighted(fresh.length ? fresh : pool, () => 0, random) || pool[0];
}

export function createArtIdeaSession(random = Math.random) {
  const visits = new Map();
  let lastSongId = '', lastStyle = '', lastPremise = '', lastLyric = '';
  return ({
    mode,
    songId,
    catalog,
    styles,
    carry = {},
    locked = [],
    lockedStyle = '',
    lockedPremise = '',
    repriseKeep = 'roles',   // 'roles' | 'style'（旧作再演保要素方向）
    sourceStyle = '',
    excludeStyle = '',
    lyricLines = [],
    currentLyric = '',
  }) => {
    if (!MODES.has(mode) || !songId) return null;
    const sid = String(songId);
    if (sid !== lastSongId) {
      lastSongId = sid;
      lastLyric = '';
      lastPremise = '';
    }
    // 命运盲盒必须彻底随机，不继承其他模式留下的任何角色/画风/场景锁
    const effLocked = mode === 'mystery' ? [] : locked;
    const effLockedStyle = mode === 'mystery' ? '' : lockedStyle;
    const effLockedPremise = mode === 'mystery' ? '' : lockedPremise;
    const roles = collect(catalog);
    if (!roles.length || !styles?.length) return null;
    const lookup = new Map(roles.map(role => [roleId(role), role]));
    const keepStyleFromSource = mode === 'parallel' && repriseKeep === 'style' && Boolean(sourceStyle);
    const carried = (mode === 'parallel' && !keepStyleFromSource
      ? Object.entries(carry).flatMap(([team, names]) => (names || []).map(name => ({ team, name })))
      : []);
    const selected = [...new Map([...effLocked, ...carried].map(role => [roleId(role), lookup.get(roleId(role))]))
      .values()].filter(Boolean).slice(0, 3);
    const across = mode === 'encounter'
      || keepStyleFromSource
      || (mode === 'lyric' && random() < 0.55)
      || (mode === 'mystery' && random() < 0.65);
    const count = (mode === 'parallel' && !keepStyleFromSource && selected.length && carried.length)
      ? selected.length
      : Math.max(selected.length, across ? (random() < 0.25 ? 3 : 2) : (random() < 0.35 ? 2 : 1));
    while (selected.length < count) {
      const fresh = roles.filter(role => !selected.some(x => roleId(x) === roleId(role))
        && (!across || !selected.some(x => x.work === role.work)));
      const next = weighted(fresh, role => visits.get(roleId(role)) || 0, random);
      if (!next) break;
      selected.push(next);
    }
    if (!selected.length || (mode === 'encounter' && new Set(selected.map(role => role.work)).size < 2)) return null;

    let name = '';
    let note = '';
    let lyricLine = '';
    if (mode === 'lyric') {
      lyricLine = effLockedPremise || pickLyricLine(lyricLines, currentLyric, lastLyric, random);
      if (lyricLine) {
        lastLyric = lyricLine;
        name = `歌词瞬间「${lyricLine.slice(0, 22)}${lyricLine.length > 22 ? '…' : ''}」`;
        note = `以这句歌词为唯一视觉锚点：「${lyricLine}」。把这句里的情绪转折拍成换一首歌就不成立的单幕电影镜头，画面不要写歌词文字。`;
      } else {
        const scenes = PREMISES.parallel;
        [name, note] = weighted(scenes.filter(s => s[0] !== lastPremise), () => 0, random);
      }
    } else {
      const scenes = PREMISES[across && mode !== 'parallel' ? 'encounter' : 'parallel'];
      const fixedScene = effLockedPremise ? [...PREMISES.encounter, ...PREMISES.parallel].find(s => s[0] === effLockedPremise) : null;
      [name, note] = fixedScene || weighted(scenes.filter(scene => scene[0] !== lastPremise), () => 0, random);
      if (mode === 'parallel' && keepStyleFromSource) {
        note = `${note}（保留旧作画风气质，改由新跨作品角色重新演绎这一幕）`;
      }
    }

    let style = null;
    if (effLockedStyle) {
      style = styles.find(([id]) => id === effLockedStyle) || null;
    } else if (keepStyleFromSource) {
      style = styles.find(([id]) => id === sourceStyle) || null;
    }
    if (!style) {
      const distinct = styles.filter(([id]) => id !== lastStyle && id !== excludeStyle);
      style = weighted(distinct.length ? distinct : styles, () => 0, random);
    }
    if (!style) return null;

    lastPremise = name;
    lastStyle = style[0];
    const cast = Object.create(null);
    for (const role of selected) {
      const id = roleId(role);
      visits.set(id, (visits.get(id) || 0) + 1);
      (cast[role.team] ||= []).push(role.name);
    }
    return {
      songId: String(songId),
      mode,
      name,
      note,
      lyricLine,
      repriseKeep: mode === 'parallel' ? repriseKeep : '',
      style,
      cast,
      roles: selected,
      blind: mode === 'mystery',
    };
  };
}
