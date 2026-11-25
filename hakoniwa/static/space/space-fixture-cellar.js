// Demo fixture data for the cellar detail sheet.
export function buildFixtureCellarSheet({ kind, id, label, txs = [] }) {
  if (kind === 'mail') {
    return {
      title: '【例会】周三分享顺序与设备确认',
      subtitle: '发件人：项目协调人 · 11月8日 16:20',
      kindLabel: '信件原件',
      summary: '助手提炼：分享时长 15 分钟加 5 分钟问答，会议室已备好 USB-C 直连线，周四前回复最终题目即可。',
      fields: [
        { label: '分享排期', value: '周三第 3 顺位 15:10–15:30' },
        { label: '地点与设备', value: '示例会议室 B · USB-C 投影直连' },
      ],
      bodyText: '各位好，现确认下周三例会的分享安排，每人 15 分钟加 5 分钟问答。请于周四前回复最终题目。',
      items: [],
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
        { id: 's2', kind: 'shield', title: '服务更新常规公告', subtitle: '邮件 · 已按静音规则收起 · 低优先级通知', amount: '', at: '今天 08:15' },
        { id: 's3', kind: 'shield', title: '交通卡自动充值电子凭条', subtitle: '邮件 · 已自动记入账本 · 交通出行', amount: '', at: '今天 08:42' },
      ],
    };
  }
  if (kind === 'personal_finance' && String(id) === 'subscriptions') {
    return {
      title: '个人固定订阅明细',
      subtitle: '个人自动续费项目（示例数据）',
      kindLabel: '个人固定订阅',
      sheetMode: 'subscriptions',
      summary: '点按任意订阅可修改金额、周期、下次扣费或停订，也可以直接新增。',
      fields: [{ label: '在订项数', value: '3 项' }],
      bodyText: '',
      items: [
        { id: '1', kind: 'subscription', title: '房租', subtitle: '固定订阅 · 每月 · 下次 11/27', amount: '¥68,000' },
        { id: '2', kind: 'subscription', title: '宽带网络', subtitle: '固定订阅 · 每月 · 下次 11/28', amount: '¥4,800' },
        { id: '3', kind: 'subscription', title: '云存储会员', subtitle: '固定订阅 · 每月 · 下次 12/01', amount: '¥450' },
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
    subtitle: '仅统计本人日常消费',
    kindLabel: '个人账原件',
    summary: '本月节奏健康，预算余量充足。',
    fields: [
      { label: '统计口径', value: '个人日常开销' },
      { label: '记录状态', value: '已与电子凭条和随手记对齐' },
    ],
    bodyText: '',
    items: [
      { id: 'p1', kind: 'personal_finance', title: '示例书店 · 技术参考书', subtitle: '书籍与学习', amount: '-¥3,200', at: '11/10' },
      { id: 'p2', kind: 'personal_finance', title: '街角咖啡馆 · 手冲咖啡', subtitle: '日常餐饮', amount: '-¥680', at: '11/11' },
      { id: 'p3', kind: 'personal_finance', title: '公共交通通勤', subtitle: '日常交通', amount: '-¥420', at: '11/12' },
    ],
  };
}
