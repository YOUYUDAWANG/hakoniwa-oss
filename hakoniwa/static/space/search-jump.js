// 全局搜索本地直达（页面别名 + 高频快捷动作）目录与匹配器（search-jump.js）
// 独立于 space-shell.js 维护，避免外壳文件继续膨胀，同时供 cellar-dialog.js 0ms 同步匹配。

export const POSTURE_SEARCH_ALIASES = {
  desk: ['desk', 'taimian', 'tai mian', 'home', 'zhuye', 'zhu ye', 'shouye', 'shou ye', '首页', '主页'],
  talk: ['talk', 'duihua', 'dui hua', 'chat', 'liaotian', 'liao tian', 'ask', 'xiaoxia', 'xiao xia', '小夏', 'hongxia', 'hong xia', 'nijika', '聊天', '虹夏'],
  economy: ['economy', 'econ', 'jingji', 'jing ji', 'zhangdan', 'zhang dan', 'geren ji zhang', 'finance', 'ledger', 'mercari', 'meilu', 'mei lu', '账单', '账本', '财务', '个人账', '煤炉', '收支'],
  review: ['review', 'fupan', 'fu pan', 'rhythm', 'huigu', 'hui gu', 'riji', 'ri ji', 'luyin', 'lu yin', 'ri yue yin', '回顾', '日记', '节律', '录音'],
  projects: ['projects', 'project', 'xiangmu', 'xiang mu', 'goal', 'todo', '目标', '主线', '任务', '工坊', '委托', '交付', 'workshop', 'gongfang', '工作台', '会话', 'kettu'],
  fleet: ['fleet', 'jiqi', 'ji qi', 'server', 'machine', 'device', '算力', '服务器', '设备'],
  calendar: ['calendar', 'cal', 'rili', 'ri li', 'schedule', 'richeng', 'ri cheng', '月历', '日程', '行程'],
  atelier: ['atelier', 'huazhuo', 'hua zhuo', 'draw', 'paint', 'hua hua', '画画', '生图', '作画'],
  growth: ['growth', 'chengzhang', 'cheng zhang', '成长页', '习惯'],
  workshop: ['workshop', 't3', 'code', 'gongfang', 'gong fang', 'gongzuotai', 'gong zuo tai', '工坊', '工作台', '写代码', '编程', '会话'],
};

// 提炼自 dip/cmdk command-score.ts（MIT）的严格词边界记忆化跳字打分原语
// 仅承认连续匹配与空格/分隔符词首跳字，拒绝任意字内跳字与转置补分，防止普通短词误命中直达。
const SCORE_CONTINUE = 1;
const SCORE_SPACE_JUMP = 0.9;
const SCORE_GAP_JUMP = 0.8;
const PENALTY_SKIP = 0.999;
const PENALTY_CASE = 0.9999;
const PENALTY_INCOMPLETE = 0.99;
const GAP_RE = /[\\/_+.#"@[\]({&]/;
const SPACE_RE = /[\s-]/;
const SPACE_ALL_RE = /[\s-]/g;

function scoreInner(str, abbr, lowStr, lowAbbr, si, ai, jumped, requireJump, memo) {
  if (ai === abbr.length) {
    if (requireJump && !jumped) return 0;
    return si === str.length ? SCORE_CONTINUE : PENALTY_INCOMPLETE;
  }
  const key = `${si},${ai},${jumped ? 1 : 0}`;
  if (memo[key] !== undefined) return memo[key];

  const ch = lowAbbr.charAt(ai);
  let idx = lowStr.indexOf(ch, si);
  let best = 0;

  while (idx >= 0) {
    const isStart = idx === si && (si > 0 || idx === 0);
    const prev = idx > 0 ? str.charAt(idx - 1) : '';
    const isSpaceBoundary = idx > 0 && SPACE_RE.test(prev);
    const isGapBoundary = idx > 0 && GAP_RE.test(prev);

    if (isStart || isSpaceBoundary || isGapBoundary) {
      const nextJumped = jumped || (ai > 0 && (isSpaceBoundary || isGapBoundary));
      let sc = scoreInner(str, abbr, lowStr, lowAbbr, idx + 1, ai + 1, nextJumped, requireJump, memo);
      if (sc > 0) {
        if (isStart) {
          sc *= SCORE_CONTINUE;
        } else if (isSpaceBoundary) {
          sc *= SCORE_SPACE_JUMP;
          if (si > 0) sc *= Math.pow(PENALTY_SKIP, idx - si);
        } else {
          sc *= SCORE_GAP_JUMP;
          if (si > 0) sc *= Math.pow(PENALTY_SKIP, idx - si);
        }
        if (str.charAt(idx) !== abbr.charAt(ai)) sc *= PENALTY_CASE;
        if (sc > best) best = sc;
      }
    }
    idx = lowStr.indexOf(ch, idx + 1);
  }

  memo[key] = best;
  return best;
}

export function commandScore(text, query, { requireWordJump = false } = {}) {
  const s = String(text || '').trim();
  const q = String(query || '').trim();
  if (!s || !q || q.length > s.length) return 0;
  return scoreInner(
    s,
    q,
    s.toLowerCase().replace(SPACE_ALL_RE, ' '),
    q.toLowerCase().replace(SPACE_ALL_RE, ' '),
    0,
    0,
    false,
    requireWordJump,
    {},
  );
}

function scoreJumpTarget(item, needle) {
  const label = String(item?.label || '').trim().toLowerCase();
  const id = String(item?.id || '').trim().toLowerCase();
  const kws = Array.isArray(item?.keywords) ? item.keywords.map((k) => String(k || '').trim().toLowerCase()).filter(Boolean) : [];
  const isAction = item?.group === 'action';
  const isAscii = /^[\x00-\x7f]+$/.test(needle);
  const allowPrefix = !isAscii || needle.length >= 3;
  const allowSub = !isAscii ? needle.length >= 2 : needle.length >= 3;

  if (label === needle) return 100;
  if (id === needle || kws.includes(needle)) return isAction ? 88 : 92;
  if (label.startsWith(needle)) return 82;
  if (allowPrefix && (id.startsWith(needle) || kws.some((k) => k.startsWith(needle)))) return isAction ? 68 : 72;
  if (allowSub && label.includes(needle)) return 60;
  if (allowSub && (id.includes(needle) || kws.some((k) => k.includes(needle)))) return isAction ? 42 : 46;

  // 严格词首边界跳字缩写匹配（如 gjz / ryy / kbz / tg / ml / jyb / gzt），必须跨词首跳字防单词前 2 字母（如 zh）误命中
  if (isAscii && !/\s/.test(needle) && needle.length >= 2 && needle.length <= 12) {
    let bestFuzzy = 0;
    for (const candidate of kws) {
      if (!SPACE_RE.test(candidate) && !GAP_RE.test(candidate)) continue;
      const sc = commandScore(candidate, needle, { requireWordJump: true });
      if (sc > bestFuzzy) bestFuzzy = sc;
    }
    if (bestFuzzy >= 0.65) {
      return (isAction ? 20 : 24) + bestFuzzy * 18;
    }
  }
  return 0;
}

export function matchJumpTargets(query, targets = [], limit = 6) {
  const needle = String(query || '').trim().toLowerCase();
  if (!needle || !Array.isArray(targets) || !targets.length) return [];
  return targets
    .map((item, idx) => ({ item, idx, score: scoreJumpTarget(item, needle) }))
    .filter((entry) => entry.score > 0)
    .sort((a, b) => (b.score - a.score) || (a.idx - b.idx))
    .slice(0, limit)
    .map((entry) => entry.item);
}

export function createSearchCatalog({
  postures,
  switchPosture,
  openFinance,
  openNewEvent,
  openCompose,
  openSettings,
}) {
  const quickActions = () => [
    {
      id: 'quick.finance',
      label: '记一笔',
      icon: 'wallet',
      group: 'action',
      kindLabel: '快捷动作',
      hint: '原地记账',
      keywords: ['jiyibi', 'ji yi bi', 'jizhang', 'ji zhang', 'zhangdan', 'finance', 'tx', 'bill', '记账', '流水', '开销', '花销', '支出', '收入'],
      onRun: () => openFinance(),
    },
    {
      id: 'quick.calendar',
      label: '记日程',
      icon: 'calendar',
      group: 'action',
      kindLabel: '快捷动作',
      hint: '新建日程',
      keywords: ['jiricheng', 'ji ri cheng', 'richeng', 'ri cheng', 'event', 'schedule', 'cal', 'rili', '日程', '新建日程', '添加日程', '加日程', '约会'],
      onRun: () => openNewEvent(),
    },
    {
      id: 'quick.wallpaper',
      label: '换壁纸',
      icon: 'image',
      group: 'action',
      kindLabel: '快捷动作',
      hint: '更换空间背景壁纸',
      keywords: ['huanbizhi', 'huan bi zhi', 'bizhi', 'bi zhi', 'wallpaper', '壁纸', '换背景', '背景'],
      onRun: () => switchPosture('gallery', { wallpaperPicker: true }),
    },
  ];

  const jumpTargets = () => [
    ...(postures || []).map(([id, label, icon]) => ({
      id,
      label,
      icon,
      group: 'page',
      kindLabel: '页面',
      keywords: POSTURE_SEARCH_ALIASES[id] || [id],
      onRun: () => switchPosture(id),
    })),
    {
      id: 'settings',
      label: '设置',
      icon: 'settings',
      group: 'page',
      kindLabel: '页面',
      keywords: ['settings', 'setting', 'shezhi', 'she zhi', 'config', 'prefs', 'shortcut', 'kuaijiejian', 'kuai jie jian', '偏好', '快捷键', '账号', '连接'],
      onRun: () => openSettings(),
    },
    ...quickActions(),
  ];

  return { quickActions, jumpTargets };
}
