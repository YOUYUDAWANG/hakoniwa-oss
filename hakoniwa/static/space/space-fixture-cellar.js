// 演示用的底册原件与搜索示例。从 space-api.js 拆出来，避免那份接口文件继续变长。
// txs 是日历夹具里的流水，只有点开某一笔时才用到。

export const FIXTURE_SEARCH_ITEMS = [
  { id: 'oikawa-1108', kind: 'mail', kindLabel: '信件原件', title: '【及川研】11月19日ゼミ発表順・プロジェクター確認', subtitle: '干事 佐藤 · 请于周四前确认发表题目与连接线需求', at: '11/08 16:20' },
  { id: 'tx-1105', kind: 'personal_finance', kindLabel: '个人账目', title: '下北泽 Flash Disc Ranch 黑胶两张', subtitle: '个人生活账 · 研究书刊与黑胶 · ¥8,900', at: '11/05 19:15' },
  { id: 'mc-batch-18', kind: 'mercari', kindLabel: '煤炉单据', title: '本周已收货落袋结算批次（18 单）', subtitle: '煤炉经营台 · 扣除国际运费与手续费净入 +¥142,800', at: '11/12 08:30' },
  { id: 'shield-today', kind: 'shield', kindLabel: '静音护盾', title: '今日静默归档的 16 条通知明细', subtitle: '含促销邮件 11 封、构建通知 3 条、账单自动入账 2 笔', at: '今日实时' },
  { id: '41', kind: 'chat_thread', kindLabel: '对话', title: '组会发表的准备', subtitle: '…周四组会要讲的那几页', at: '2026-11-10T12:00:00+00:00' },
  { id: 'acct/primary/ev-zemi', kind: 'calendar_event', kindLabel: '日程', title: '研究室组会', subtitle: '日程 · 2026-11-19 14:00 · 63 号馆', at: '2026-11-19T05:00:00+00:00', date: '2026-11-19' },
  { id: '7', kind: 'life_event', kindLabel: '经历', title: '第一次去组会发表', subtitle: '经历 · 2026-10-20', at: '2026-10-20', date: '2026-10-20' },
  { id: '3324', kind: 'decision', kindLabel: '决定', title: '画桌名字叫「画桌」', subtitle: '决定 · 箱庭 · 2026-11-16', at: '2026-11-16' },
];

export function buildFixtureCellarSheet({ kind, id, label, txs = [] }) {
  if (kind === 'mail') {
    return {
      title: '【及川研】11月19日ゼミ発表順・プロジェクター確認',
      subtitle: '发件人：及川研究室 ゼミ幹事 · 11月8日 16:20',
      kindLabel: '信件原件',
      summary: '虹夏提炼：发表时长为 15 分钟加 5 分钟问答，教室已备有 Type-C 直连线，周四前回复最终题目即可。',
      fields: [
        { label: '发表排期', value: '11月19日（周三）第 3 顺位 15:10–15:30' },
        { label: '地点与设备', value: '西早稻田校区 63 号馆 · USB-C 投影直连' },
      ],
      bodyText: 'お疲れ様です。来週11月19日（水）のゼミ発表についてご連絡いたします。\n発表時間は1人15分＋質疑応答5分となります。水曜夕方までに最終タイトルをご返信いただけますと幸いです。よろしくお願いいたします。',
      items: [],
    };
  }
  if (kind === 'mercari') {
    return {
      title: label || '煤炉经营台 · 批次与在途明细核对',
      subtitle: '独立经营台账 · 与个人生活开销物理分轨',
      kindLabel: '煤炉经营原件',
      summary: '所有在途包裹物流单号已自动追踪，0 单超时滞留。',
      fields: [
        { label: '近30日落袋净利', value: '+¥142,800（共 18 单已妥投结算）' },
        { label: '当前参考锁汇', value: '0.0471（含手续费实算）' },
      ],
      bodyText: '',
      items: [
        { id: 'm1', kind: 'mercari', title: '结束乐队 初回限定黑胶特典盘', subtitle: '今早签收结算 · 净毛利 26.8%', amount: '+¥5,100', at: '11/12' },
        { id: 'm2', kind: 'mercari', title: '山田尚子分镜原画集 第一刷', subtitle: '今早签收结算 · 净毛利 23.4%', amount: '+¥4,200', at: '11/12' },
        { id: 'm3', kind: 'mercari', title: '下北泽限定金属徽章整盒（在途）', subtitle: 'EMS 已达东京国际交换局', amount: '¥24,600', at: '运输中' },
      ],
    };
  }
  if (kind === 'shield') {
    return {
      title: '今天收起的提醒',
      subtitle: '按静音规则收起 2 条 · 自动记入账本 1 条',
      kindLabel: '静音记录',
      summary: '',
      fields: [
        { label: '统计范围', value: '今天' },
        { label: '静音收起', value: '2 条' },
        { label: '自动入账', value: '1 条' },
      ],
      bodyText: '',
      items: [
        { id: 's1', kind: 'shield', title: '电商会员周末促销周刊', subtitle: '邮件 · 已按静音规则收起 · 推广促销自动静音', amount: '', at: '今天 07:10' },
        { id: 's2', kind: 'shield', title: 'メルカリ 交易进度提醒', subtitle: '邮件 · 已按静音规则收起 · 二手交易平台通知静音', amount: '', at: '今天 08:15' },
        { id: 's3', kind: 'shield', title: 'Suica 交通卡自动充值电子凭条', subtitle: '邮件 · 已自动记入账本 · 交通出行', amount: '', at: '今天 08:42' },
      ],
    };
  }
  if (kind === 'personal_finance' && String(id) === 'subscriptions') {
    return {
      title: '个人固定订阅明细',
      subtitle: '个人自动续费项目（在订 5 / 共 6 项）',
      kindLabel: '个人固定订阅',
      sheetMode: 'subscriptions',
      summary: '点按任意订阅可修改金额、周期、下次扣费或停订，也可以直接新增。',
      fields: [{ label: '在订项数', value: '5 项' }],
      bodyText: '',
      items: [
        { id: '1', kind: 'subscription', title: '房租', subtitle: '固定订阅 · 每月 · 下次 11/27', amount: '¥73,440' },
        { id: '2', kind: 'subscription', title: 'Paidy', subtitle: '固定订阅 · 每月 · 下次 11/27', amount: '¥4,994' },
        { id: '3', kind: 'subscription', title: 'Paidy', subtitle: '固定订阅 · 每月 · 下次 11/27', amount: '¥611' },
        { id: '4', kind: 'subscription', title: 'So-net', subtitle: '固定订阅 · 每月 · 没写下次扣款', amount: '¥8,470' },
        { id: '5', kind: 'subscription', title: '谷歌 20X Ultra', subtitle: '固定订阅 · 每月 · 没写下次扣款', amount: '420 人民币' },
        { id: '6', kind: 'subscription', title: 'Google One', subtitle: '固定订阅 · 每月 · 已停', amount: '¥250' },
      ],
    };
  }
  if (kind === 'personal_finance' && /^\d+$/.test(String(id || ''))) {
    const tx = (txs || []).find((t) => String(t.id) === String(id));
    if (tx) {
      return {
        kind: 'personal_finance', id: String(tx.id), kindLabel: '个人账原件', sheetMode: 'tx_edit',
        defaultBook: tx.book || '个人收支', owner: '个人',
        record: { collection: 'transactions', book: tx.book || '个人收支', ...tx },
        title: tx.merchant || tx.category || '个人收支记录',
        subtitle: `${tx.on_date} · ${tx.direction} · ${tx.book || '个人收支'}`,
        fields: [], bodyText: tx.note || '', items: [],
      };
    }
  }
  return {
    title: label || '个人生活账 · 原件流水核对',
    subtitle: '仅统计本人日常消费（owner = 个人）',
    kindLabel: '个人账原件',
    summary: '本月节奏健康，预算余量充足（剩余 ¥75,400）。',
    fields: [
      { label: '统计口径', value: '个人日常开销（不含任何代购进货垫资）' },
      { label: '记录状态', value: '已由电子凭条与随手记核验对齐' },
    ],
    bodyText: '',
    items: [
      { id: 'p1', kind: 'personal_finance', title: '早稻田生协书店 · 语音信号处理参考书', subtitle: '研究书刊 · 9 折学生优惠已抵扣', amount: '-¥3,420', at: '11/10' },
      { id: 'p2', kind: 'personal_finance', title: '下北泽 喫茶店 奶油苏打与手冲咖啡', subtitle: '日常餐饮与茶叙', amount: '-¥1,250', at: '11/11' },
      { id: 'p3', kind: 'personal_finance', title: '西早稻田通勤与咖啡', subtitle: '日常餐饮与交通', amount: '-¥980', at: '11/12' },
    ],
  };
}
