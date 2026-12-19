// 2026-12-16 Wave 41：5 个独立原生消费 App（书箱 books / 影厅 cinema / 音栖 music / 画廊 gallery / 邮箱 mail）
// 已从箱庭主 App 导航与快捷入口收起，主空间仅保留核心能力（台面 / 对话 / 日历 / 经济 / 项目 / 复盘 / 画桌 / 工坊 / 机器 / 自留地 / 成长）。
// 实现：桌面分组为空表示进启动台，手机分组为空表示常驻；最后一列只用于标记子页的父页。
export const RETIRED_CONSUMER_POSTURES = new Set(['books', 'cinema', 'music', 'gallery', 'mail']);
export const RETIRED_SHOWCASE_POSTURES = new Set(['sanctuary']);

export const POSTURES = [
  ['desk', '台面', 'home', 'now'],
  ['talk', '对话', 'chats', 'now'],
  ['workshop', '工坊', 'code', 'now', '看与做'],
  ['calendar', '日历', 'calendar', 'boards', '打理'],
  ['economy', '经济', 'wallet', 'boards', '打理'],
  ['projects', '项目', 'flag', 'boards', '打理'],
  ['review', '复盘', 'review', 'boards', '回看'],
  ['atelier', '画桌', 'pencil', 'studio', '看与做'],
  ['fleet', '机器', 'server', 'studio', '打理'],
  ['growth', '成长', 'activity', 'studio', '看与做'],
];

export const NAV_POSTURES = POSTURES.filter(([, , , , , parent]) => !parent);
const byId = new Map(POSTURES.map((row) => [row[0], row]));
export const postureLabel = (id) => byId.get(id)?.[1];
export const parentPosture = (id) => byId.get(id)?.[5];
export const navPosture = (id) => parentPosture(id) || id;
export const postureNavIndex = (id) => NAV_POSTURES.findIndex(([page]) => page === navPosture(id));
export const isPrimaryPosture = ([, , , group, mobileGroup], mobile) => mobile ? !mobileGroup : Boolean(group);
export const launchGroups = (mobile) => {
  if (mobile) {
    return ['打理', '看与做', '回看'].map((label) => ({
      label, rows: NAV_POSTURES.filter(([, , , , group]) => group === label),
    }));
  }
  const more = NAV_POSTURES.filter((row) => !isPrimaryPosture(row, false));
  return more.length ? [{ label: '更多', rows: more }] : allLaunchGroups();
};

/** 启动台搜索全集：工坊保留兼容路由，搜索并入项目。 */
export const allLaunchGroups = () => {
  const by = (ids) => ids.map((id) => byId.get(id)).filter(Boolean);
  return [
    { label: '日常', rows: by(['desk', 'talk', 'workshop']) },
    { label: '打理', rows: by(['calendar', 'economy', 'projects', 'fleet']) },
    { label: '看与做', rows: by(['atelier', 'growth']) },
    { label: '回看', rows: by(['review']) },
  ].filter((g) => g.rows.length > 0);
};

// 启动台和顶栏取同一份页面表，未搜索保持清爽；输入搜索词时覆盖全部核心主页面与子页。
export const LAUNCH_KEYWORDS = {
  desk: '主页 首页 台面',
  talk: '聊天 说话',
  calendar: '日程 安排',
  economy: '账本 财务 煤炉 记账 预算',
  workshop: '工坊 会话 Kettu t3 代码 开发 委托',
  projects: '项目 脉络 进度 委托 交付 目标',
  review: '总结 日记 足迹 节律',
  fleet: '算力 服务器 节点 额度 AI 资源 助手 模型 GrokBot Duet Muse',
  atelier: '画画 绘本 插画',
  growth: '身体 目标 习惯',
};
