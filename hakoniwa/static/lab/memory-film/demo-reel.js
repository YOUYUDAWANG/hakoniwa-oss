/**
 * 记忆底片 · 演示胶卷（虚构示例）
 *
 * 仅在未登录（401/403）或实库暂无多模态交叉记录时使用，
 * 绝不冒充真实经历；所有曲目不携带音频流（stream_url 留空）。
 */

function encodeSvg(svg) {
  return `data:image/svg+xml,${encodeURIComponent(svg)}`;
}

/** 生成 35mm 暗房柔焦色温光影底片（纯抽象光晕，无廉价插画与文字） */
function makeFilmPlate([base, glowA, glowB, streak], seed = 0) {
  const cx1 = 22 + ((seed * 17) % 44);
  const cy1 = 24 + ((seed * 23) % 36);
  const cx2 = 58 + ((seed * 13) % 28);
  const cy2 = 54 + ((seed * 19) % 30);
  const yLine = 62 + ((seed * 11) % 18);
  const svg = [
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 540">',
    '<defs>',
    `<radialGradient id="g1" cx="${cx1}%" cy="${cy1}%" r="58%">`,
    `<stop offset="0%" stop-color="${glowA}" stop-opacity="0.82"/>`,
    `<stop offset="60%" stop-color="${glowA}" stop-opacity="0.18"/>`,
    `<stop offset="100%" stop-color="${base}" stop-opacity="0"/>`,
    '</radialGradient>',
    `<radialGradient id="g2" cx="${cx2}%" cy="${cy2}%" r="54%">`,
    `<stop offset="0%" stop-color="${glowB}" stop-opacity="0.72"/>`,
    `<stop offset="62%" stop-color="${glowB}" stop-opacity="0.14"/>`,
    `<stop offset="100%" stop-color="${base}" stop-opacity="0"/>`,
    '</radialGradient>',
    '<linearGradient id="v" x1="0" y1="0" x2="0" y2="1">',
    '<stop offset="0%" stop-color="#000" stop-opacity="0.06"/>',
    '<stop offset="100%" stop-color="#000" stop-opacity="0.34"/>',
    '</linearGradient>',
    '</defs>',
    `<rect width="800" height="540" fill="${base}"/>`,
    '<rect width="800" height="540" fill="url(#g1)"/>',
    '<rect width="800" height="540" fill="url(#g2)"/>',
    `<path d="M0 ${yLine * 5} Q 290 ${(yLine - 9) * 5} 530 ${(yLine + 4) * 5} T 800 ${(yLine - 3) * 5}" fill="none" stroke="${streak}" stroke-width="2.2" stroke-opacity="0.28"/>`,
    `<circle cx="${cx1 * 8}" cy="${cy1 * 5.2}" r="42" fill="${streak}" fill-opacity="0.14"/>`,
    '<rect width="800" height="540" fill="url(#v)"/>',
    '</svg>',
  ].join('');
  return encodeSvg(svg);
}

const PLATES = {
  lateNov: makeFilmPlate(['#1b1715', '#7c5534', '#394654', '#e4b36d'], 1),
  shimokitaNov: makeFilmPlate(['#1c1816', '#9a6234', '#4a3d49', '#e2ac63'], 2),
  wasedaNov: makeFilmPlate(['#181b1d', '#4f6d6b', '#875c38', '#d9a45c'], 3),
  koenjiOct: makeFilmPlate(['#1e1718', '#8d4c3e', '#514154', '#e3b26a'], 4),
  wasedaOct: makeFilmPlate(['#171b22', '#476580', '#7c5d41', '#e0b370'], 5),
  kaguraOct: makeFilmPlate(['#1d1915', '#7d6941', '#464d52', '#e4bc7a'], 6),
  shimokitaSep: makeFilmPlate(['#171c1b', '#527366', '#8a623d', '#dfb06d'], 7),
  kaguraSep: makeFilmPlate(['#1a1820', '#5b5678', '#8a5d42', '#e3b677'], 8),
  wasedaAug: makeFilmPlate(['#1c1915', '#966838', '#425e68', '#ebc17e'], 9),
};

const SONG_CATALOG = {
  rain_gate: {
    song_key: 'demo:rain-gate',
    song_id: '',
    title: '雨声留在改札口',
    artist: '浅川灯（示例）',
    cover_url: PLATES.shimokitaNov,
    stream_url: '',
    art_url: PLATES.shimokitaNov,
    notes: ['每次在下雨的电车站台等车都会顺手点开这首。'],
  },
  orange_line: {
    song_key: 'demo:orange-line',
    song_id: '',
    title: '橘色电车终点站',
    artist: '午夜站台（示例）',
    cover_url: PLATES.koenjiOct,
    stream_url: '',
    art_url: PLATES.koenjiOct,
    notes: ['副歌前的电吉他很像高架桥外掠过的灯。'],
  },
  iced_coffee: {
    song_key: 'demo:iced-coffee',
    song_id: '',
    title: '隔夜冰美式',
    artist: '青木游（示例）',
    cover_url: PLATES.wasedaNov,
    stream_url: '',
    art_url: PLATES.wasedaNov,
    notes: [],
  },
  half_hour: {
    song_key: 'demo:half-hour',
    song_id: '',
    title: '关灯前的半小时',
    artist: '浅川灯（示例）',
    cover_url: PLATES.lateNov,
    stream_url: '',
    art_url: PLATES.lateNov,
    notes: ['只适合调到两格音量听。'],
  },
  alley_lamp: {
    song_key: 'demo:alley-lamp',
    song_id: '',
    title: '斜坡路灯还没灭',
    artist: '北口信号（示例）',
    cover_url: PLATES.kaguraOct,
    stream_url: '',
    art_url: PLATES.kaguraOct,
    notes: [],
  },
};

function songPlay(id, plays, band) {
  return { ...SONG_CATALOG[id], plays, band };
}

const DEMO_NIGHTS = [
  {
    date: '2026-11-26',
    weekday: '周四',
    songs: [songPlay('half_hour', 5, '深夜'), songPlay('iced_coffee', 2, '傍晚')],
    places: [],
    route_arc: [],
    photos: { count: 0, favorites: 0, places: [], first_at: '', last_at: '' },
    quotes: [
      { source: 'journal', at: '', text: '外面起风了，今天哪儿也没去，把桌上的旧票据和书架理了一遍。' },
      { source: 'song_note', at: '关灯前的半小时', text: '只适合调到两格音量听。' },
    ],
    accent_art_url: PLATES.lateNov,
    missing: ['places', 'photos'],
  },
  {
    date: '2026-11-18',
    weekday: '周三',
    songs: [songPlay('rain_gate', 4, '深夜'), songPlay('orange_line', 2, '晚间')],
    places: [
      { name: '下北泽', area: '世田谷', first_at: '19:15', last_at: '22:05' },
      { name: '世田谷代田', area: '小田急线', first_at: '22:15', last_at: '22:40' },
    ],
    route_arc: [
      [0.14, 0.78], [0.23, 0.68], [0.34, 0.64], [0.46, 0.52],
      [0.57, 0.44], [0.68, 0.49], [0.79, 0.34], [0.88, 0.24],
    ],
    photos: { count: 11, favorites: 2, places: ['下北泽'], first_at: '19:40', last_at: '21:52' },
    quotes: [
      { source: 'words', at: '21:48', text: '二手唱片店门帘后面有一台老音响，刚推门进去正好切到鼓点。' },
      { source: 'journal', at: '', text: '十一月的下北泽明显冷下来了，买完热玉米汤沿着铁道走到代田站才上车。' },
      { source: 'song_note', at: '雨声留在改札口', text: '每次在下雨的电车站台等车都会顺手点开这首。' },
    ],
    accent_art_url: PLATES.shimokitaNov,
    missing: [],
  },
  {
    date: '2026-11-04',
    weekday: '周三',
    songs: [songPlay('iced_coffee', 3, '晚间'), songPlay('alley_lamp', 2, '深夜')],
    places: [{ name: '西早稻田', area: '新宿', first_at: '18:20', last_at: '20:45' }],
    route_arc: [[0.18, 0.62], [0.35, 0.54], [0.54, 0.48], [0.72, 0.36], [0.84, 0.41]],
    photos: { count: 0, favorites: 0, places: [], first_at: '', last_at: '' },
    quotes: [
      { source: 'words', at: '20:10', text: '路过旧书店看见一本九十年代的排版杂志，翻了二十分钟还是放回去了。' },
    ],
    accent_art_url: PLATES.wasedaNov,
    missing: ['photos'],
  },
  {
    date: '2026-10-29',
    weekday: '周四',
    songs: [songPlay('orange_line', 5, '晚间'), songPlay('alley_lamp', 1, '深夜')],
    places: [
      { name: '高円寺', area: '杉并', first_at: '17:50', last_at: '20:10' },
      { name: '下北泽', area: '世田谷', first_at: '20:45', last_at: '22:20' },
    ],
    route_arc: [
      [0.12, 0.32], [0.26, 0.37], [0.42, 0.51], [0.58, 0.62], [0.74, 0.71], [0.88, 0.76],
    ],
    photos: { count: 7, favorites: 1, places: ['高円寺', '下北泽'], first_at: '18:15', last_at: '21:10' },
    quotes: [
      { source: 'journal', at: '', text: '高架桥底下的拉面店排了七八个人，吃完顺路坐车去下北泽拿修好的胶片机。' },
    ],
    accent_art_url: PLATES.koenjiOct,
    missing: [],
  },
  {
    date: '2026-10-14',
    weekday: '周三',
    songs: [songPlay('rain_gate', 6, '傍晚'), songPlay('iced_coffee', 2, '晚间')],
    places: [{ name: '西早稻田', area: '新宿', first_at: '17:30', last_at: '21:05' }],
    route_arc: [[0.22, 0.25], [0.36, 0.39], [0.51, 0.56], [0.64, 0.69], [0.78, 0.78]],
    photos: { count: 5, favorites: 1, places: ['西早稻田'], first_at: '18:05', last_at: '19:30' },
    quotes: [
      { source: 'words', at: '18:12', text: '刚出地铁口就下起细雨，没带伞在屋檐下站了十分钟，把整张单曲听了两遍。' },
    ],
    accent_art_url: PLATES.wasedaOct,
    missing: [],
  },
  {
    date: '2026-10-03',
    weekday: '周六',
    songs: [songPlay('alley_lamp', 4, '晚间'), songPlay('half_hour', 2, '深夜')],
    places: [{ name: '神乐坂', area: '新宿', first_at: '16:40', last_at: '20:30' }],
    route_arc: [[0.16, 0.76], [0.31, 0.65], [0.47, 0.54], [0.63, 0.41], [0.82, 0.26]],
    photos: { count: 14, favorites: 3, places: ['神乐坂'], first_at: '17:10', last_at: '19:55' },
    quotes: [
      { source: 'journal', at: '', text: '石板斜坡刚亮起路灯的时候最安静，在巷子深处的咖啡馆改完了一页草图。' },
    ],
    accent_art_url: PLATES.kaguraOct,
    missing: [],
  },
  {
    date: '2026-09-21',
    weekday: '周一',
    songs: [songPlay('iced_coffee', 4, '下午'), songPlay('rain_gate', 2, '晚间')],
    places: [{ name: '下北泽', area: '世田谷', first_at: '15:10', last_at: '19:40' }],
    route_arc: [[0.15, 0.52], [0.32, 0.41], [0.50, 0.46], [0.69, 0.35], [0.85, 0.49]],
    photos: { count: 9, favorites: 2, places: ['下北泽'], first_at: '16:02', last_at: '18:45' },
    quotes: [
      { source: 'words', at: '17:20', text: '初秋的风已经不粘人了，点了一杯去冰美式坐在窗边看楼下人来人往。' },
    ],
    accent_art_url: PLATES.shimokitaSep,
    missing: [],
  },
  {
    date: '2026-09-05',
    weekday: '周六',
    songs: [songPlay('rain_gate', 3, '晚间')],
    places: [{ name: '神乐坂', area: '新宿', first_at: '19:00', last_at: '21:15' }],
    route_arc: [[0.20, 0.74], [0.42, 0.58], [0.61, 0.43], [0.80, 0.30]],
    photos: { count: 4, favorites: 0, places: ['神乐坂'], first_at: '19:22', last_at: '20:40' },
    quotes: [],
    accent_art_url: PLATES.kaguraSep,
    missing: ['quotes'],
  },
  {
    date: '2026-08-27',
    weekday: '周四',
    songs: [songPlay('orange_line', 3, '傍晚'), songPlay('alley_lamp', 2, '晚间')],
    places: [{ name: '西早稻田', area: '新宿', first_at: '18:05', last_at: '20:50' }],
    route_arc: [[0.15, 0.44], [0.34, 0.52], [0.56, 0.46], [0.74, 0.34], [0.87, 0.28]],
    photos: { count: 6, favorites: 1, places: ['西早稻田'], first_at: '18:30', last_at: '19:48' },
    quotes: [
      { source: 'journal', at: '', text: '夏末傍晚的云是橘粉色的，坐车回去的路上戴着耳机把整段高架路看完了。' },
    ],
    accent_art_url: PLATES.wasedaAug,
    missing: [],
  },
];

function buildThreads(nights) {
  const songMap = new Map();
  const placeMap = new Map();

  for (const night of nights) {
    for (const s of night.songs) {
      let slot = songMap.get(s.song_key);
      if (!slot) {
        slot = {
          song_key: s.song_key,
          song_id: s.song_id,
          title: s.title,
          artist: s.artist,
          total_plays: 0,
          cover_url: s.cover_url,
          stream_url: '',
          art_url: s.art_url,
          notes: [...(s.notes || [])],
          dates: [],
        };
        songMap.set(s.song_key, slot);
      }
      slot.total_plays += s.plays;
      if (!slot.dates.includes(night.date)) slot.dates.push(night.date);
    }

    for (const pl of night.places) {
      let slot = placeMap.get(pl.name);
      if (!slot) {
        slot = { name: pl.name, dates: [], songCounts: new Map() };
        placeMap.set(pl.name, slot);
      }
      if (!slot.dates.includes(night.date)) slot.dates.push(night.date);
      for (const s of night.songs) {
        slot.songCounts.set(s.title, (slot.songCounts.get(s.title) || 0) + s.plays);
      }
    }
  }

  const song_threads = [...songMap.values()].sort(
    (a, b) => b.dates.length - a.dates.length || b.total_plays - a.total_plays || a.title.localeCompare(b.title),
  );
  const place_threads = [...placeMap.values()]
    .map((p) => ({
      name: p.name,
      dates: p.dates,
      songs: [...p.songCounts.entries()]
        .sort((a, b) => b[1] - a[1])
        .slice(0, 4)
        .map(([title]) => title),
    }))
    .sort((a, b) => b.dates.length - a.dates.length || a.name.localeCompare(b.name));

  return { song_threads, place_threads };
}

export function createDemoReel() {
  const nights = DEMO_NIGHTS.map((n) => ({
    ...n,
    songs: n.songs.map((s) => ({ ...s, notes: [...s.notes] })),
    places: n.places.map((p) => ({ ...p })),
    route_arc: n.route_arc.map((pt) => [...pt]),
    photos: { ...n.photos, places: [...n.photos.places] },
    quotes: n.quotes.map((q) => ({ ...q })),
    missing: [...n.missing],
  }));
  const { song_threads, place_threads } = buildThreads(nights);
  return {
    ok: true,
    is_demo: true,
    window_days: 120,
    has_real_memories: false,
    nights,
    song_threads,
    place_threads,
  };
}
