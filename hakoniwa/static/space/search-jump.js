// 全局搜索本地直达（页面别名 + 高频快捷动作）目录与匹配器（search-jump.js）
// 独立于 space-shell.js 维护，避免外壳文件继续膨胀，同时供 cellar-dialog.js 0ms 同步匹配。

export const POSTURE_SEARCH_ALIASES = {
  desk: ['desk', 'taimian', 'home', 'zhuye', 'shouye', '首页', '主页'],
  music: ['music', 'tingge', 'yinyue', 'song', 'gequ', '音乐', '歌曲', '播放器'],
  talk: ['talk', 'duihua', 'chat', 'liaotian', 'ask', 'hongxia', 'nijika', '聊天', '助手'],
  economy: ['economy', 'econ', 'jingji', 'zhangdan', 'finance', 'ledger', 'mercari', 'meilu', '账单', '账本', '财务', '个人账', '煤炉', '收支'],
  review: ['review', 'fupan', 'rhythm', 'huigu', 'riji', 'luyin', '回顾', '日记', '节律', '录音'],
  projects: ['projects', 'project', 'xiangmu', 'goal', 'todo', '目标', '主线', '任务'],
  fleet: ['fleet', 'jiqi', 'server', 'machine', 'device', '算力', '服务器', '设备'],
  sanctuary: ['sanctuary', 'ziliudi', 'garden', 'tools', '小工具', '手记'],
  calendar: ['calendar', 'cal', 'rili', 'schedule', 'richeng', '月历', '日程', '行程'],
  mail: ['mail', 'email', 'youxiang', 'inbox', 'gmail', '邮件', '信箱', '收件箱'],
  gallery: ['gallery', 'kantu', 'wallpaper', 'bizhi', 'photo', 'pixiv', 'pinpix', '图库', '相册', '壁纸', '图片'],
  atelier: ['atelier', 'huazhuo', 'draw', 'paint', '画画', '生图', '作画'],
  cinema: ['cinema', 'fangying', 'fangyingting', 'video', 'movie', 'shipin', '视频', '电影'],
  growth: ['growth', 'chengzhang', '成长页', '习惯'],
};

function scoreJumpTarget(item, needle) {
  const label = String(item?.label || '').trim().toLowerCase();
  const id = String(item?.id || '').trim().toLowerCase();
  const kws = Array.isArray(item?.keywords) ? item.keywords.map((k) => String(k || '').trim().toLowerCase()).filter(Boolean) : [];
  const isAction = item?.group === 'action';
  const allowSub = needle.length >= 2 || /[^\x00-\x7f]/.test(needle);

  if (label === needle) return 100;
  if (id === needle || kws.includes(needle)) return isAction ? 88 : 92;
  if (label.startsWith(needle)) return 82;
  if (id.startsWith(needle) || kws.some((k) => k.startsWith(needle))) return isAction ? 68 : 72;
  if (allowSub && label.includes(needle)) return 60;
  if (allowSub && (id.includes(needle) || kws.some((k) => k.includes(needle)))) return isAction ? 42 : 46;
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
      keywords: ['jiyibi', 'jizhang', 'zhangdan', 'finance', 'tx', 'bill', '记账', '流水', '开销', '花销', '支出', '收入'],
      onRun: () => openFinance(),
    },
    {
      id: 'quick.calendar',
      label: '记日程',
      icon: 'calendar',
      group: 'action',
      kindLabel: '快捷动作',
      hint: '新建日程',
      keywords: ['jiricheng', 'richeng', 'event', 'schedule', 'cal', 'rili', '日程', '新建日程', '添加日程', '加日程', '约会'],
      onRun: () => openNewEvent(),
    },
    {
      id: 'quick.mail',
      label: '写信',
      icon: 'mail',
      group: 'action',
      kindLabel: '快捷动作',
      hint: '写新邮件',
      keywords: ['xiexin', 'fayoujian', 'compose', 'mail', 'email', 'youxiang', '发信', '写邮件', '发邮件', '邮件', '邮箱'],
      onRun: () => openCompose(),
    },
    {
      id: 'quick.wallpaper',
      label: '换壁纸',
      icon: 'image',
      group: 'action',
      kindLabel: '快捷动作',
      hint: '打开看图',
      keywords: ['huanbizhi', 'bizhi', 'wallpaper', 'gallery', 'kantu', '壁纸', '换背景', '背景', '看图'],
      onRun: () => switchPosture('gallery'),
    },
  ];

  const jumpTargets = () => [
    ...(postures || []).map(([id, , label, icon]) => ({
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
      keywords: ['settings', 'setting', 'shezhi', 'config', 'prefs', 'shortcut', 'kuaijiejian', '偏好', '快捷键', '账号', '连接'],
      onRun: () => openSettings(),
    },
    ...quickActions(),
  ];

  return { quickActions, jumpTargets };
}
