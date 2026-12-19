// 仅 ?fixture=1 时按需动态加载的本地夹具集（从 space-api.js 外拆，零生产首屏负载）
import { buildFixtureCellarSheet, FIXTURE_SEARCH_ITEMS } from './space-fixture-cellar.js';
import { addPlainDays, REPEAT_RULES, repeatDates } from './space-api.js';

export { buildFixtureCellarSheet, FIXTURE_SEARCH_ITEMS };

function toValidDate(raw) {
  if (raw instanceof Date) return Number.isNaN(raw.getTime()) ? null : raw;
  const s = String(raw ?? '').trim();
  if (!s) return null;
  const d = /^\d{4}-\d{2}-\d{2}$/.test(s) ? new Date(`${s}T00:00:00+09:00`) : new Date(s);
  return Number.isNaN(d.getTime()) ? null : d;
}

const fixtureUndoneScheduleIds = new Set();
const fixtureDismissedThoughtIds = new Set();
const fixtureDismissedWhisperKeys = new Set();

function buildFixtureCompanionPulse(now = new Date()) {
  const baseMs = (toValidDate(now) || new Date()).getTime();
  const isoPlusHours = (h) => new Date(baseMs + h * 3600 * 1000).toISOString();
  return {
    ok: true,
    upcoming_schedule: [
      {
        id: 'sched-waseda-1',
        title: '早稻田及川研组会讨论',
        start_at: isoPlusHours(4),
        end_at: isoPlusHours(5.5),
        all_day: false,
        location: '西早稻田 63 号馆',
        is_local: true,
        undo_item_id: 199,
      },
      {
        id: 'sched-shimokita-2',
        title: '下北泽唱片店取预订黑胶',
        start_at: isoPlusHours(26),
        end_at: isoPlusHours(27),
        all_day: false,
        location: '下北泽',
        is_local: false,
        undo_item_id: null,
      },
      {
        id: 'sched-slides-3',
        title: '核对实验章定稿幻灯片',
        start_at: isoPlusHours(96),
        end_at: isoPlusHours(98),
        all_day: false,
        location: '研究室',
        is_local: true,
        undo_item_id: 203,
      },
    ].filter((s) => !fixtureUndoneScheduleIds.has(s.undo_item_id)),
    nijika_thoughts: [
      {
        id: 14,
        key: 'sleep-and-paper-pace',
        origin: 'self',
        title: '这几天写论文到深夜后的晨间节奏',
        view: '我留意到你前两天过了凌晨一点才睡，但第二天下午改实验表那两个小时反而特别顺，说明你适合把机械核对留在上午，整块推导放在午后。',
        question: '周五组会前要不要把周四晚上的提醒调早半小时，留一点散步听歌的空档？',
        to_say: '实验数据已经跑得很扎实啦，今晚别熬太晚，早点歇着我也陪你听张专辑。',
        updated_at: isoPlusHours(-2),
      },
      {
        id: 15,
        key: 'vinyl-wish-watch',
        origin: 'self',
        title: '蹲守清单里那张初回黑胶降进心理价了',
        view: '最近日元汇率和二手盘挂牌价刚好同时松了一点，品相写着带侧标无划痕，比上周看的几张都干净。',
        question: '',
        to_say: '要是这周预算宽裕，这张可以顺手收下来犒劳一下写完第三节的自己。',
        updated_at: isoPlusHours(-5),
      },
    ].filter((t) => !fixtureDismissedThoughtIds.has(t.id)),
    hit_wishes: [
      {
        id: 1,
        slug: 'kessoku-vinyl-first-press',
        title: '结束乐队 初回限定黑胶特典盘',
        target_price: 5000,
        current_price: 4500,
        currency: 'JPY',
        hit_summary: '品相带侧标，比你的心理价低了 ¥500',
        url: 'https://jp.mercari.com/item/m123456789',
      },
    ],
    dismissed_whispers: [...fixtureDismissedWhisperKeys],
    health_highlights: [
      { metric: 'sleep_hours', label: '睡眠时长', category: '睡眠与恢复', value: 6.8, unit: '小时', recorded_at: isoPlusHours(-3), trend_7d: [6.2, 6.5, 7.1, 6.4, 6.0, 7.2, 6.8] },
      { metric: 'deep_sleep_hours', label: '深睡时长', category: '睡眠与恢复', value: 1.4, unit: '小时', recorded_at: isoPlusHours(-3), trend_7d: [1.1, 1.3, 1.5, 1.2, 1.0, 1.6, 1.4] },
      { metric: 'resting_heart_rate', label: '静息心率', category: '心肺与体能', value: 58, unit: '次/分', recorded_at: isoPlusHours(-1), trend_7d: [60, 59, 58, 61, 59, 57, 58] },
      { metric: 'heart_rate_variability', label: '心率变异性', category: '心肺与体能', value: 54, unit: '毫秒', recorded_at: isoPlusHours(-1), trend_7d: [48, 51, 53, 46, 50, 56, 54] },
      { metric: 'steps', label: '今日步数', category: '日常活动', value: 6840, unit: '步', recorded_at: isoPlusHours(-0.4), trend_7d: [5200, 7400, 8100, 4900, 6300, 9200, 6840] },
      { metric: 'active_energy_kcal', label: '活动能量', category: '日常活动', value: 386, unit: '千卡', recorded_at: isoPlusHours(-0.4), trend_7d: [310, 420, 460, 290, 355, 510, 386] },
      { metric: 'time_in_daylight', label: '日照时长', category: '日常活动', value: 42, unit: '分钟', recorded_at: isoPlusHours(-2), trend_7d: [25, 38, 50, 20, 35, 65, 42] },
      { metric: 'weight_kg', label: '体重', category: '身体测量', value: 63.4, unit: '千克', recorded_at: isoPlusHours(-6), trend_7d: [63.8, 63.6, 63.5, 63.5, 63.4, 63.5, 63.4] },
    ],
  };
}

const FIXTURE_DESK = {
  version: 4,
  can_rollback: true,
  mode: 'flow',
  reason_note: '上午论文实验章刚收尾，我先把发表对比表搭好了，顺手填完最轻松',
  manifest: {
    lead_compass: {
      id: 'dossier-waseda-1119',
      kicker: '眼下最顺手的一步 · 距 11/19 及川研发表还有 7 天',
      title: '核对第 3 节消融实验对比表，顺手定下周五组会幻灯片主轴',
      why_now: '你昨晚把核心跑分跑完了，趁记忆最热把结论句定下来，晚上就能安心听歌歇着。',
      half_step_title: '虹夏已替你先铺好的半步底稿',
      half_step: '已按及川研惯用体例整理好「基线组 / 蒸馏门控组 / 端到端延迟」三列 Markdown 对照表，并从上周干事来信里摘出了 15 分钟发表加 5 分钟提问的时间分配提示。',
      next_label: '展开底稿接着完善',
      dossier_slug: 'waseda-seminar-1119',
      evidence_refs: [
        { kind: 'mail', id: 'oikawa-1108', label: '干事日程原信' },
        { kind: 'goal', id: 'waseda-2026', label: '发表里程碑' },
      ],
    },
    curated_cards: [
      {
        id: 'card-mail-oikawa',
        kind: 'mail_draft',
        badge: '待点头回信',
        title: '回复及川研干事：确认下周三发表题目与投影转接头',
        summary: '已按自然研究室敬语拟好简短回信，核对题目日文表述无误即可直接发出。',
        action_label: '审阅并发送',
        evidence_refs: [{ kind: 'mail', id: 'oikawa-1108', label: '来信原文' }],
      },
      {
        id: 'card-wish-lens',
        kind: 'wish',
        badge: '心愿好价',
        title: '你上月提过的富士 XF 35mm F1.4 在中野相机店刚降到良品的低位',
        summary: '成色 AB+ 带原厂遮光罩，比平时均价低了约 ¥6,800，顺手替你把商品页留好了。',
        action_label: '查看详情页',
        evidence_refs: [{ kind: 'wish', id: 'xf35-f14', label: '比价记录' }],
      },
    ],
    workshop_strip: {
      active_count: 1,
      items: [
        {
          id: 19,
          deliverable_id: 19,
          item_id: 108,
          project: '煤炉管家',
          title: '补上日元汇率跌破阈值时的锁汇醒目提醒条',
          summary: '昨晚巡检发现最近汇率波动快，已在独立分支试做出锁汇提醒开关，14 项关联检查全部通过。',
          coder_hand: 'cursor-grok',
          state: 'ready',
          touches_ui: true,
          test_passed: 14,
          test_failed: 0,
          diff_stat: '3 files changed, +118 -14',
          files_changed: ['mercari_web/fx_banner.js', 'mercari_web/fx_banner.css', 'tests/test_fx_threshold.py'],
          screenshots: [
            {
              label: '改前 · 经营台顶栏',
              url: 'data:image/svg+xml;utf8,' + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1280 800"><rect width="1280" height="800" fill="#181412"/><rect x="80" y="72" width="1120" height="68" rx="16" fill="#26201c"/><text x="120" y="114" fill="#d8cfc4" font-size="24" font-family="sans-serif">煤炉经营台 · 当前汇率 0.0471</text><rect x="80" y="180" width="540" height="240" rx="20" fill="#241e1a"/><text x="120" y="246" fill="#9c9084" font-size="20" font-family="sans-serif">近 30 日落袋净利</text><text x="120" y="320" fill="#fffdf8" font-size="52" font-weight="700" font-family="sans-serif">+¥142,800</text><rect x="660" y="180" width="540" height="240" rx="20" fill="#241e1a"/><text x="700" y="246" fill="#9c9084" font-size="20" font-family="sans-serif">国际在途包裹</text><text x="700" y="320" fill="#fffdf8" font-size="52" font-weight="700" font-family="sans-serif">9 单 · ¥86,500</text></svg>'),
            },
            {
              label: '改后 · 经营台顶栏',
              url: 'data:image/svg+xml;utf8,' + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1280 800"><rect width="1280" height="800" fill="#181412"/><rect x="80" y="72" width="1120" height="68" rx="16" fill="#26201c"/><text x="120" y="114" fill="#d8cfc4" font-size="24" font-family="sans-serif">煤炉经营台 · 当前汇率 0.0471</text><rect x="80" y="164" width="1120" height="76" rx="16" fill="#463018"/><circle cx="122" cy="202" r="8" fill="#ffb86c"/><text x="148" y="210" fill="#ffe4c2" font-size="22" font-weight="600" font-family="sans-serif">当前汇率 0.0471 已入好价区间 · 2 件蹲守清单可锁汇拍下</text><rect x="980" y="182" width="184" height="40" rx="20" fill="#e59a46"/><text x="1022" y="209" fill="#241608" font-size="18" font-weight="700" font-family="sans-serif">查看待拍清单</text><rect x="80" y="268" width="540" height="240" rx="20" fill="#241e1a"/><text x="120" y="334" fill="#9c9084" font-size="20" font-family="sans-serif">近 30 日落袋净利</text><text x="120" y="408" fill="#fffdf8" font-size="52" font-weight="700" font-family="sans-serif">+¥142,800</text><rect x="660" y="268" width="540" height="240" rx="20" fill="#241e1a"/><text x="700" y="334" fill="#9c9084" font-size="20" font-family="sans-serif">国际在途包裹</text><text x="700" y="408" fill="#fffdf8" font-size="52" font-weight="700" font-family="sans-serif">9 单 · ¥86,500</text></svg>'),
            },
          ],
        },
      ],
    },
    sanctuary_peek: {
      id: 1,
      slug: 'movie-scratch',
      title: '待看电影刮刮卡',
      nijika_words: '周末想放松时刮开涂层挑一部好片子吧~',
      unseen_count: 2,
    },
    shield_whisper: {
      muted_count: 16,
      auto_ledger_count: 2,
      auto_fixed_count: 1,
      ref_kind: 'shield',
    },
  },
};

const FIXTURE_OBSERVATORY = {
  personal_finance: {
    month_spent: 84600,
    budget_total: 160000,
    budget_remaining: 75400,
    upcoming_subscriptions_total: 79045,
    upcoming_subscriptions_by_currency: { JPY: 79045 },
    undated_subscriptions: [
      { service: 'So-net', plan: '网费', amount: 8470, currency: 'JPY', period: 'month', monthly: 8470 },
      { service: '谷歌 20X Ultra', plan: '', amount: 420, currency: 'CNY', period: 'month', monthly: 420 },
    ],
    note: '仅计个人开销与订阅 · 代购周转金独立分轨',
    daily_series: [
      { date: '10/30', amount: 3200, label: '早稻田生协午餐与专业书' },
      { date: '11/01', amount: 5800, label: '纪伊国屋书店文献与咖啡' },
      { date: '11/03', amount: 2450, label: '日常买菜与地铁通勤' },
      { date: '11/05', amount: 8900, label: '下北泽黑胶唱片与晚餐' },
      { date: '11/07', amount: 3100, label: '超市食材采购' },
      { date: '11/09', amount: 4600, label: '朋友聚餐分摊' },
      { date: '11/10', amount: 2180, label: '日常茶饮与便当' },
      { date: '11/12', amount: 2950, label: '今日研究室咖啡与交通' },
    ],
    categories: [
      { name: '日常餐饮与茶叙', amount: 36400, ratio: 43 },
      { name: '研究书刊与黑胶', amount: 24800, ratio: 29 },
      { name: '东京交通出行', amount: 13200, ratio: 16 },
      { name: '个人数字订阅', amount: 10200, ratio: 12 },
    ],
  },
  mercari_studio: {
    received_30d: 142800,
    in_transit_total: 86500,
    settled_count: 18,
    shop: {
      orders: 18,
      mine: { profit_jpy: 61200, unassigned: { orders: 2 } },
      cost: { known_orders: 6, estimated_orders: 1, missing_orders: 10 },
      gaps: ['10 笔没登记进货成本，先按 0 算，补上以后利润会变少', '2 笔看不出是卡牌还是谷子，没算进来'],
    },
    daily_series: [
      { date: '10/31', revenue: 6800, count: 1, label: '实收 ¥6,800 · 1 单' },
      { date: '11/02', revenue: 14200, count: 3, label: '实收 ¥14,200 · 3 单' },
      { date: '11/04', revenue: 9500, count: 2, label: '实收 ¥9,500 · 2 单' },
      { date: '11/06', revenue: 19600, count: 4, label: '实收 ¥19,600 · 4 单' },
      { date: '11/08', revenue: 11400, count: 2, label: '实收 ¥11,400 · 2 单' },
      { date: '11/10', revenue: 16800, count: 3, label: '实收 ¥16,800 · 3 单' },
      { date: '11/11', revenue: 18200, count: 2, label: '实收 ¥18,200 · 2 单' },
      { date: '11/12', revenue: 9300, count: 2, label: '实收 ¥9,300 · 2 单' },
    ],
    funnel: [
      { stage: 'watch', label: '锁汇蹲守待拍', count: 2, amount: 14800 },
      { stage: 'paid', label: '已拍待卖家发货', count: 4, amount: 31200 },
      { stage: 'shipping', label: '国际与日本在途', count: 9, amount: 86500 },
      { stage: 'settled', label: '本周已收货落袋', count: 18, amount: 142800 },
    ],
  },
  rhythm_telemetry: {
    score_pct: 87,
    rings: {
      focus: { current: 4.8, target: 5.5, label: '深度创造', display: '4.8h / 5.5h' },
      sleep: { current: 7.4, target: 7.5, label: '昨夜睡眠', display: '7h 25m', detail: '23:40 入睡 · 恢复良好' },
      walk: { current: 42, target: 45, label: '离屏透气', display: '42m / 45m' },
    },
    hourly_spectrum: [
      { hour: '09', minutes: 48, kind: 'create', label: '论文消融实验核验 48m' },
      { hour: '10', minutes: 55, kind: 'create', label: '箱庭空间视觉打磨 55m' },
      { hour: '11', minutes: 44, kind: 'read', label: '及川研文献精读 44m' },
      { hour: '12', minutes: 20, kind: 'rest', label: '午休散步与午餐' },
      { hour: '13', minutes: 50, kind: 'create', label: '实验图表排版 50m' },
      { hour: '14', minutes: 52, kind: 'create', label: '代购汇率模块联调 52m' },
      { hour: '15', minutes: 28, kind: 'rest', label: '下午茶与听歌放空' },
      { hour: '16', minutes: 46, kind: 'read', label: '日语发表讲稿润色 46m' },
      { hour: '17', minutes: 38, kind: 'talk', label: '邮件与日常整理 38m' },
      { hour: '19', minutes: 32, kind: 'rest', label: '晚餐与音栖慢听' },
    ],
    nijika_note: '昨晚十一点四十就睡了，今天上午连续心流时长比周二高出不少！四点半左右记得离开屏幕去窗边伸个懒腰哦。',
  },
  projects_momentum: [
    { id: 'project:箱庭', slug: '箱庭', name: '箱庭', milestone: '全景视界去假数与四机实时波动图合流', progress_pct: null, active_days_7d: 3, deliverables_7d: 9, awaiting_count: 1, series: [0, 0, 0, 0, 2, 4, 3], status_label: '1 份等你点头', activity_label: '7日 9 次改动' },
    { id: 'project:Mercari补货与经营系统', slug: 'Mercari补货与经营系统', name: 'Mercari补货与经营系统', milestone: '在途单与实收核对分轨运行', progress_pct: null, active_days_7d: 2, deliverables_7d: 2, awaiting_count: 0, series: [0, 0, 1, 0, 0, 1, 0], status_label: '近7日有推进', activity_label: '7日 2 次改动' },
    { id: 'project:早稻田研究与组会', slug: '早稻田研究与组会', name: '早稻田研究与组会', milestone: '11/19 及川研发表评测对照表整理中', progress_pct: null, active_days_7d: 0, deliverables_7d: 0, awaiting_count: 0, series: [0, 0, 0, 0, 0, 0, 0], status_label: '在推进', activity_label: '11/12 更新' },
    { id: 'project:年轮', slug: '年轮', name: '年轮', milestone: '长期共同记忆读写运行中', progress_pct: null, active_days_7d: 0, deliverables_7d: 0, awaiting_count: 0, series: [0, 0, 0, 0, 0, 0, 0], status_label: '在推进', activity_label: '11/11 更新' },
  ],
  fleet_telemetry: {
    nodes: [
      {
        id: 'wsl-nijika',
        sample_key: 'home',
        name: '虹夏书房（WSL）',
        role: '唯一对话与策展主脑',
        spec_summary: 'Ryzen 7 7700X · RTX 5070 Ti · 31 GB',
        latency_ms: null,
        online: true,
        status_label: '在线',
        samples: [
          { hm: '23:20', cpu_pct: 12.4, mem_pct: 54.2, mem_used_gb: 16.9, mem_total_gb: 31.1, gpu_pct: 6.0, vram_pct: 71.2, vram_used_gb: 11.35, vram_total_gb: 15.92, gpu_temp_c: 31 },
          { hm: '23:30', cpu_pct: 18.6, mem_pct: 55.8, mem_used_gb: 17.4, mem_total_gb: 31.1, gpu_pct: 14.0, vram_pct: 71.3, vram_used_gb: 11.36, vram_total_gb: 15.92, gpu_temp_c: 34 },
          { hm: '23:40', cpu_pct: 9.8, mem_pct: 54.9, mem_used_gb: 17.1, mem_total_gb: 31.1, gpu_pct: 2.0, vram_pct: 71.2, vram_used_gb: 11.35, vram_total_gb: 15.92, gpu_temp_c: 31 },
          { hm: '23:50', cpu_pct: 14.1, mem_pct: 55.3, mem_used_gb: 17.2, mem_total_gb: 31.1, gpu_pct: 4.0, vram_pct: 71.3, vram_used_gb: 11.35, vram_total_gb: 15.92, gpu_temp_c: 32 },
        ],
      },
      {
        id: 'oci',
        sample_key: 'oci',
        name: '云端中枢（OCI）',
        role: '数据库与静音护盾网关',
        spec_summary: 'aarch64 4核 · 22 GB',
        latency_ms: null,
        online: true,
        status_label: '在线',
        samples: [
          { hm: '23:20', cpu_pct: 6.2, mem_pct: 38.4, mem_used_gb: 8.6, mem_total_gb: 22.4, load_1m: 0.24 },
          { hm: '23:30', cpu_pct: 8.5, mem_pct: 38.9, mem_used_gb: 8.7, mem_total_gb: 22.4, load_1m: 0.31 },
          { hm: '23:40', cpu_pct: 5.1, mem_pct: 38.6, mem_used_gb: 8.6, mem_total_gb: 22.4, load_1m: 0.19 },
          { hm: '23:50', cpu_pct: 7.3, mem_pct: 39.1, mem_used_gb: 8.8, mem_total_gb: 22.4, load_1m: 0.27 },
        ],
      },
      {
        id: 'macbook',
        sample_key: 'macbook',
        name: '随身工坊（MacBook）',
        role: '多编码手与实时预览台',
        spec_summary: 'Apple M1 Max · 32 GB',
        latency_ms: null,
        online: true,
        status_label: '在线',
        samples: [
          { hm: '23:20', cpu_pct: 22.5, mem_pct: 68.0, mem_used_gb: 21.8, mem_total_gb: 32.0, load_1m: 2.8 },
          { hm: '23:30', cpu_pct: 34.1, mem_pct: 71.4, mem_used_gb: 22.8, mem_total_gb: 32.0, load_1m: 3.6 },
          { hm: '23:40', cpu_pct: 19.3, mem_pct: 69.2, mem_used_gb: 22.1, mem_total_gb: 32.0, load_1m: 2.4 },
          { hm: '23:50', cpu_pct: 25.0, mem_pct: 70.1, mem_used_gb: 22.4, mem_total_gb: 32.0, load_1m: 2.9 },
        ],
      },
      {
        id: 'macmini',
        sample_key: 'macmini',
        name: '家庭网关（Mac mini）',
        role: '模型配额巡检与音乐库',
        spec_summary: 'Apple M1 · 8 GB',
        latency_ms: null,
        online: true,
        status_label: '在线',
        samples: [
          { hm: '23:20', cpu_pct: 8.4, mem_pct: 62.5, mem_used_gb: 5.0, mem_total_gb: 8.0, load_1m: 1.1 },
          { hm: '23:30', cpu_pct: 11.2, mem_pct: 64.0, mem_used_gb: 5.1, mem_total_gb: 8.0, load_1m: 1.3 },
          { hm: '23:40', cpu_pct: 7.6, mem_pct: 63.1, mem_used_gb: 5.0, mem_total_gb: 8.0, load_1m: 1.0 },
          { hm: '23:50', cpu_pct: 9.1, mem_pct: 63.5, mem_used_gb: 5.1, mem_total_gb: 8.0, load_1m: 1.2 },
        ],
      },
    ],
    hands: [
      { id: 'claude-5h', name: 'Claude · ni…@example.com · 5 小时', quota_label: '剩余 78%', has_ratio: true, remaining_pct: 78, usage_pct: 22, tone: 'ok', healthy: true, outdated: false },
      { id: 'claude-week', name: 'Claude · ni…@example.com · 每周', quota_label: '剩余 34%', has_ratio: true, remaining_pct: 34, usage_pct: 66, tone: 'ok', healthy: true, outdated: false },
      { id: 'codex-5h', name: 'Codex (GPT) · ni…@example.com · 5 小时', quota_label: '剩余 3.4%', has_ratio: true, remaining_pct: 3.4, usage_pct: 97, tone: 'danger', healthy: false, outdated: false },
      { id: 'codex-week', name: 'Codex (GPT) · ni…@example.com · 每周', quota_label: '剩余 95%', has_ratio: true, remaining_pct: 95, usage_pct: 5, tone: 'ok', healthy: true, outdated: false },
    ],
    quota_sync: { ok: true, label: '和 HG 同步 · 3 分钟前' },
    shield_today: { muted: 16, archived: 5 },
  },
};

const FIXTURE_SANCTUARY_LIST = [
  {
    id: 1,
    slug: 'movie-scratch',
    kind: 'mini_tool',
    title: '待看电影刮刮卡',
    nijika_words: '为你准备的周末电影盲盒！用鼠标轻轻刮开银色涂层看看今晚看哪一部，想看哪部点一下就能直接告诉我~',
    version: 1,
    pinned: true,
    seen_at: null,
    user_heart: 1,
    code_html: `<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><style>
      body{margin:0;font-family:-apple-system,"PingFang SC",sans-serif;background:#FAF7F0;color:#1F1C19;display:grid;place-items:center;min-height:100vh;padding:12px 16px;box-sizing:border-box}
      .box{width:100%;max-width:436px;background:#FFF;border:1px solid rgba(40,30,20,.10);border-radius:16px;padding:18px 20px;box-shadow:0 8px 22px rgba(40,30,20,.05)}
      .eyebrow{display:inline-block;padding:3px 10px;border-radius:999px;background:#FEF3C7;color:#92400E;font-size:11.5px;font-weight:600;margin-bottom:8px}
      h2{margin:0 0 4px;font-size:18.5px;letter-spacing:-0.02em}
      p.sub{margin:0 0 12px;font-size:12.5px;color:#6B625A}
      .stage{position:relative;height:136px;border-radius:12px;background:linear-gradient(135deg,#FFFBEB,#FDE68A);display:flex;flex-direction:column;align-items:center;justify-content:center;overflow:hidden;border:1px solid rgba(180,83,9,.16)}
      .m-title{font-size:22px;font-weight:700;margin-bottom:6px}
      .m-meta{font-size:13px;color:#6B625A;margin-bottom:8px}
      .m-tag{font-size:12px;padding:3px 10px;border-radius:99px;background:rgba(255,255,255,.75);color:#92400E;font-weight:600}
      canvas{position:absolute;inset:0;width:100%;height:100%;cursor:crosshair}
      .acts{display:flex;justify-content:space-between;align-items:center;margin-top:16px;gap:10px}
      button{border:0;border-radius:999px;padding:9px 16px;font:600 13px inherit;cursor:pointer}
      .b-sec{background:#EFECE7;color:#1F1C19}
      .b-pri{background:#B45309;color:#FFF}
    </style></head><body><div class="box">
      <span class="eyebrow">虹夏手作小礼物</span>
      <h2>周末待看电影刮刮卡</h2>
      <p class="sub">滑动鼠标刮开涂层，挑一部今晚配热茶看的电影吧</p>
      <div class="stage"><div class="m-title" id="t">利兹与青鸟</div><div class="m-meta" id="m">山田尚子 · 90 分钟 · 双簧管与长笛</div><span class="m-tag" id="g">安静细腻的光影杰作</span><canvas id="c"></canvas></div>
      <div class="acts"><button class="b-sec" id="next">换一张盲盒</button><button class="b-pri" id="tell">就看这部，告诉虹夏</button></div>
    </div><script>
      const M=[
        {t:'利兹与青鸟',m:'山田尚子 · 90 分钟 · 双簧管与长笛',g:'安静细腻的光影杰作'},
        {t:'言叶之庭',m:'新海诚 · 46 分钟 · 梅雨亭阁',g:'雨夜独处首选'},
        {t:'千年女优',m:'今敏 · 87 分钟 · 穿梭时空的奔跑',g:'分镜与配乐封神'},
        {t:'海街日记',m:'是枝裕和 · 127 分钟 · 镰仓四季梅酒',g:'温柔治愈日常'}
      ];
      let i=0;const c=document.getElementById('c'),x=c.getContext('2d');
      function paint(){c.width=c.offsetWidth||390;c.height=c.offsetHeight||168;x.globalCompositeOperation='source-over';x.fillStyle='#E6DEC8';x.fillRect(0,0,c.width,c.height);x.fillStyle='#5C534A';x.font='600 14px -apple-system,sans-serif';x.textAlign='center';x.fillText('按住轻刮揭开今日推荐',c.width/2,c.height/2+5);}
      function set(n){i=n%M.length;document.getElementById('t').textContent=M[i].t;document.getElementById('m').textContent=M[i].m;document.getElementById('g').textContent=M[i].g;paint();}
      let down=false;c.onpointerdown=e=>{down=true;scratch(e)};c.onpointermove=e=>{if(down)scratch(e)};window.onpointerup=()=>{down=false};
      function scratch(e){const r=c.getBoundingClientRect();x.globalCompositeOperation='destination-out';x.beginPath();x.arc(e.clientX-r.left,e.clientY-r.top,24,0,6.28);x.fill();}
      document.getElementById('next').onclick=()=>{set(i+1);parent.postMessage({type:'kv.set',key:'idx',value:String(i)},'*')};
      document.getElementById('tell').onclick=()=>{parent.postMessage({type:'talk.tell_nijika',text:'今晚我想看《'+M[i].t+'》，陪我聊聊这部吧！'},'*')};
      window.onmessage=ev=>{if(ev.data&&ev.data.type==='kv.get.result'&&ev.data.value!=null){const v=parseInt(ev.data.value,10);if(!isNaN(v))set(v)}};
      paint();parent.postMessage({type:'kv.get',key:'idx'},'*');
    </script></body></html>`,
  },
  {
    id: 2,
    slug: 'currency-calc',
    kind: 'mini_tool',
    title: '日淘与煤炉到手速算盘',
    nijika_words: '拍谷子和镜头前按两下就能算出含手续费与国际拼邮的实付人民币，再也不用临时切计算器啦！',
    version: 1,
    pinned: false,
    seen_at: null,
    user_heart: 0,
    code_html: `<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><style>
      body{margin:0;font-family:-apple-system,"PingFang SC",sans-serif;background:#FAF7F0;color:#1F1C19;display:grid;place-items:center;min-height:100vh;padding:20px;box-sizing:border-box}
      .box{width:100%;max-width:440px;background:#FFF;border:1px solid rgba(40,30,20,.12);border-radius:18px;padding:24px}
      h2{margin:0 0 14px;font-size:19px}
      label{display:block;font-size:12px;color:#6B625A;margin:10px 0 4px}
      input{width:100%;box-sizing:border-box;padding:9px 12px;border-radius:10px;border:1px solid #D9D3CB;background:#F7F5F2;color:#1F1C19;font:600 15px inherit;font-variant-numeric:tabular-nums}
      .res{margin-top:16px;padding:14px;border-radius:12px;background:#FEF3C7;color:#78350F;display:flex;justify-content:space-between;align-items:baseline}
      .res strong{font-size:24px;font-variant-numeric:tabular-nums}
    </style></head><body><div class="box">
      <h2>日淘煤炉到手速算盘</h2>
      <label>煤炉标价（日元 ¥）</label><input id="jpy" type="number" value="12800">
      <label>实时参考汇率</label><input id="fx" type="number" step="0.0001" value="0.0471">
      <label>国际拼邮预估（人民币 RMB）</label><input id="ship" type="number" value="28">
      <div class="res"><span>预计到手总计</span><strong id="out">RMB 630.88</strong></div>
    </div><script>
      const calc=()=>{const j=Number(document.getElementById('jpy').value)||0,f=Number(document.getElementById('fx').value)||0.0471,s=Number(document.getElementById('ship').value)||0;document.getElementById('out').textContent='RMB '+(j*f+s).toFixed(2);};
      document.querySelectorAll('input').forEach(el=>el.addEventListener('input',calc));calc();
    </script></body></html>`,
  },
];

const FIXTURE_CURTAIN = {
  deliverable: FIXTURE_DESK.manifest.workshop_strip.items[0],
  events: [
    { id: 1, step: '创建独立工作副本 feat/fx-lock-banner', status: 'done', created_at: '14:12' },
    { id: 2, step: 'Cursor 完成锁汇阈值组件与样式编写', status: 'done', created_at: '14:14' },
    { id: 3, step: '运行关联测试集：14 项全部通过（0 失败）', status: 'done', created_at: '14:15' },
    { id: 4, step: 'Claude 独立复查通过：交互清晰，未触碰资金入账表', status: 'done', created_at: '14:16' },
    { id: 5, step: '受控实时预览槽已就绪，等你点按体验', status: 'ready', created_at: '14:16' },
  ],
  diff: `--- a/mercari_web/fx_banner.js\n+++ b/mercari_web/fx_banner.js\n@@ -12,4 +12,19 @@ export function renderFxBanner(rate, threshold = 0.0475) {\n+  if (rate <= threshold) {\n+    return createLockAlert({\n+      title: \`当前汇率 \${rate.toFixed(4)} 已入好价区间\`,\n+      cta: '查看 2 件蹲守待拍清单'\n+    });\n+  }\n   return null;\n }`,
};

const WEEKDAY_NAMES_CN = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'];

/** Sakamoto 纯整数星期算法：0=周一 .. 6=周日，零时区转换风险。 */
function isoWeekdayMon0(isoDate) {
  const m = String(isoDate || '').match(/^(\d{4})-(\d{2})-(\d{2})$/);
  if (!m) return 0;
  if (typeof globalThis.Temporal !== 'undefined' && globalThis.Temporal.PlainDate) {
    return globalThis.Temporal.PlainDate.from(isoDate).dayOfWeek - 1;
  }
  let y = Number(m[1]);
  const mo = Number(m[2]);
  const d = Number(m[3]);
  const t = [0, 3, 2, 5, 0, 3, 5, 1, 4, 6, 2, 4];
  if (mo < 3) y -= 1;
  const sun0 = (y + Math.floor(y / 4) - Math.floor(y / 100) + Math.floor(y / 400) + t[mo - 1] + d) % 7;
  return (sun0 + 6) % 7;
}

const FIXTURE_CAL_STATE = {
  today: '2026-11-14',
  tokenReady: true,
  token: 'hkcal_fixture_demo_8x92kLpQ',
  events: [
    {
      id: 'me@example.com/primary/ev-semi', uid: 'user@example.com', title: '及川研 ゼミ发表彩排',
      location: '西早稻田 63 号馆 4F', description: '核对 15 分钟声学模型幻灯与投影转接线', date: '2026-11-14', end_date: '2026-11-14',
      start_time: '15:00', end_time: '16:30', all_day: false, source_kind: 'gcal',
      source_label: 'Google 日历', account: 'me@example.com', organizer_self: false, editable: false, gcal_recurring: false, readonly_reason: '他人组织的谷歌日历邀请不能在这里改或删', link: '', sync_state: 'synced',
    },
    { id: 'me@example.com/primary/ev-weekly_20261118', uid: 'ev-weekly', title: '每周例会', location: '', description: '', date: '2026-11-18', end_date: '2026-11-18', start_time: '09:00', end_time: '09:30', all_day: false, source_kind: 'gcal', source_label: 'Google 日历', account: 'me@example.com', organizer_self: true, editable: false, gcal_recurring: true, readonly_reason: '从 Google 日历同步来的重复日程目前设为只读（暂不支持安全写回重复规则），请在 Google 日历中修改或删除', link: '', sync_state: 'synced' },
    { id: 'me@example.com/primary/ev-once_20261119', uid: 'ev-once', title: '自己的单次会面', location: '', description: '', date: '2026-11-19', end_date: '2026-11-19', start_time: '11:00', end_time: '11:30', all_day: false, source_kind: 'gcal', source_label: 'Google 日历', account: 'me@example.com', organizer_self: true, editable: true, gcal_recurring: false, link: '', sync_state: 'synced' },
    {
      id: 'caldav/default/ev-dentist', uid: 'apple-dentist-01', title: '高田马场 齿科定期洗牙',
      location: '站前诊所 3F', description: '带健康保险证', date: '2026-11-16', end_date: '2026-11-16',
      start_time: '10:30', end_time: '11:30', all_day: false, source_kind: 'caldav',
      source_label: 'Apple 日历', account: 'caldav', organizer_self: true, link: '', sync_state: 'synced',
    },
    {
      id: 'local/hakoniwa/ev-shimokita', uid: 'hk-shimokita', title: '下北泽 SHELTER 现场演出',
      location: '下北泽南口', description: '18:30 入场，提前换零钱买饮品券', date: '2026-11-20', end_date: '2026-11-20',
      start_time: '19:00', end_time: '21:30', all_day: false, source_kind: 'local',
      source_label: '箱庭日程', account: 'local', organizer_self: true, link: '', sync_state: 'synced',
    },
  ],
  txs: [
    { id: 101, on_date: '2026-11-10', direction: '支出', amount: 3420, currency: 'JPY', category: '学业科研', merchant: '早稻田生协书店', book: '个人收支', owner: '个人', note: '语音信号处理参考书' },
    { id: 102, on_date: '2026-11-12', direction: '支出', amount: 1250, currency: 'JPY', category: '餐饮', merchant: '下北泽 喫茶店', book: '个人收支', owner: '个人', note: '奶油苏打与手冲咖啡' },
    { id: 103, on_date: '2026-11-12', direction: '支出', amount: 980, currency: 'JPY', category: '交通', merchant: 'Suica 通勤', book: '个人收支', owner: '个人', note: '' },
    { id: 104, on_date: '2026-11-14', direction: '支出', amount: 640, currency: 'JPY', category: '餐饮', merchant: '生协咖啡角', book: '个人收支', owner: '个人', note: '冰美式与三明治' },
  ],
};

function buildFixturePanoramicCalendar({ month = '', selected = '' } = {}) {
  const todayIso = FIXTURE_CAL_STATE.today;
  const ym = /^\d{4}-\d{2}$/.test(month) ? month : todayIso.slice(0, 7);
  const [yStr, mStr] = ym.split('-');
  const year = Number(yStr);
  const monthNum = Number(mStr);
  const firstIso = `${ym}-01`;
  const gridStart = addPlainDays(firstIso, -isoWeekdayMon0(firstIso));
  const selectedIso = /^\d{4}-\d{2}-\d{2}$/.test(selected)
    ? selected
    : (todayIso.startsWith(ym) ? todayIso : firstIso);

  const staticMarkers = {
    [`${ym}-15`]: [{ id: 'sub:claude', kind: 'subscription', badge: '订阅续费', title: 'Anthropic 续费', subtitle: 'Claude Max', amount_text: '$200' }],
    [`${ym}-18`]: [{ id: 'goal:paper', kind: 'todo', badge: '目标截止', title: '声学实验对比章节定稿', subtitle: '学业 · 进度 75%', amount_text: '' }],
    [`${ym}-24`]: [{ id: 'doc:zairyu', kind: 'expiry', badge: '证件到期', title: '研究经费报销单截止', subtitle: '个人 · 证件与合同', amount_text: '' }],
    [`${ym}-29`]: [{ id: 'bday:ryo', kind: 'birthday', badge: '生日', title: '佐藤前辈 生日', subtitle: '研究室同门', amount_text: '' }],
  };
  const pastExpenses = {};
  for (const t of FIXTURE_CAL_STATE.txs) {
    if (t.void_reason) continue;
    const slot = (pastExpenses[t.on_date] ||= { exp: 0, cnt: 0, items: [] });
    const sign = t.direction === '收入' ? '+' : '-';
    if (t.direction !== '收入') slot.exp += Number(t.amount) || 0;
    slot.cnt += 1;
    slot.items.push({ ...t, amount_text: `${sign}¥${Math.round(Number(t.amount) || 0).toLocaleString('en-US')}` });
  }

  const evByDay = (iso) => FIXTURE_CAL_STATE.events
    .filter((e) => e.date <= iso && (e.end_date || e.date) >= iso)
    .sort((a, b) => (b.all_day - a.all_day) || (a.start_time || '').localeCompare(b.start_time || ''));

  const cells = [];
  for (let i = 0; i < 42; i += 1) {
    const iso = addPlainDays(gridStart, i);
    const wd = isoWeekdayMon0(iso);
    const tx = pastExpenses[iso];
    cells.push({
      date: iso,
      day: Number(iso.slice(8, 10)),
      in_month: iso.slice(0, 7) === ym,
      is_today: iso === todayIso,
      is_past: iso < todayIso,
      is_weekend: wd >= 5,
      weekday: wd,
      events: evByDay(iso),
      markers: staticMarkers[iso] || [],
      expense_jpy: tx ? tx.exp : 0,
      tx_count: tx ? tx.cnt : 0,
      has_traces: iso === '2026-11-12' || iso === '2026-11-14',
      trace_counts: iso === '2026-11-12' ? { journal: 1 } : {},
    });
  }

  const selWd = isoWeekdayMon0(selectedIso);
  const selTx = pastExpenses[selectedIso] || { exp: 0, cnt: 0, items: [] };
  const selected_detail = {
    date: selectedIso,
    weekday_label: WEEKDAY_NAMES_CN[selWd],
    rel_label: selectedIso === todayIso ? '今天' : WEEKDAY_NAMES_CN[selWd],
    is_today: selectedIso === todayIso,
    is_past: selectedIso < todayIso,
    events: evByDay(selectedIso),
    markers: staticMarkers[selectedIso] || [],
    finance: {
      expense_jpy: selTx.exp,
      income_jpy: 0,
      expense_text: selTx.exp ? `¥${selTx.exp.toLocaleString('ja-JP')}` : '',
      income_text: '',
      items: selTx.items,
    },
    traces: {
      life_events: selectedIso === '2026-11-12'
        ? [{ id: 1, title: '跑通声学特征基线实验', kind: '学业', place: '63 号馆研究室', people: '', detail: '信噪比提升 1.8dB' }]
        : [],
      journal: selectedIso === '2026-11-12'
        ? [{ id: 1, mood: 4, body: '傍晚从西早稻田散步回高田马场，秋风很清爽。', tags: '日常' }]
        : [],
      recordings_count: selectedIso === '2026-11-14' ? 2 : 0,
      recordings_flagged: 0,
    },
  };

  const agenda_7d = [];
  for (let i = 0; i < 7; i += 1) {
    const iso = addPlainDays(todayIso, i);
    const wd = isoWeekdayMon0(iso);
    agenda_7d.push({
      date: iso,
      weekday_label: WEEKDAY_NAMES_CN[wd],
      rel_label: i === 0 ? '今天' : (i === 1 ? '明天' : (i === 2 ? '后天' : WEEKDAY_NAMES_CN[wd])),
      is_today: i === 0,
      events: evByDay(iso),
      markers: staticMarkers[iso] || [],
    });
  }

  return {
    ok: true,
    today: todayIso,
    month: ym,
    year,
    month_num: monthNum,
    selected_date: selectedIso,
    cells,
    selected_detail,
    agenda_7d,
    undated_subscriptions: [
      { service: 'So-net', plan: '网费', amount: 8470, currency: 'JPY', period: 'month', amount_text: '¥8,470' },
      { service: '谷歌 20X Ultra', plan: '', amount: 420, currency: 'CNY', period: 'month', amount_text: 'RMB 420' },
    ],
    sync: {
      google: {
        connected: true,
        writable: true,
        last_sync: '2026-11-14T01:40:00+09:00',
        stale: false,
        pending_count: 0,
        accounts: [
          { email: 'me@example.com', calendar: true, calendar_write: true, needs_reauth: false, error: '' },
          { email: 'school@example.edu', calendar: true, calendar_write: true, needs_reauth: false, error: '该账号未开通 Google 日历' },
          { email: 'sub@example.com', calendar: true, calendar_write: true, needs_reauth: false, error: '日历 Holidays in Japan返回 404：{\n "error": {\n  "code": 404,\n  "message": "Not Found"\n }\n}' },
        ],
        readonly_accounts: [],
        missing_accounts: [],
        reauth_path: '/#/settings?tab=mail',
      },
      caldav: {
        enabled: true,
        token_ready: FIXTURE_CAL_STATE.tokenReady,
        token_masked: 'hkcal_fix…LpQ',
        server_host: location.host,
        server_url: `${location.origin}/dav/calendar/`,
        principal_url: `${location.origin}/dav/calendar/principal/`,
        calendar_url: `${location.origin}/dav/calendar/calendars/default/`,
        username: 'owner',
      },
    },
  };
}

function fixtureClock(payload) {
  const start = String(payload.start_time || '').trim();
  const allDay = Boolean(payload.all_day) || !start;
  return {
    all_day: allDay,
    start_time: allDay ? '' : start,
    end_time: allDay ? '' : String(payload.end_time || '').trim(),
  };
}

function fixtureRejectGoogle(id, scope = 'one') {
  const ev = FIXTURE_CAL_STATE.events.find((e) => e.id === id);
  if (!ev) return;
  const blocked = [ev, ...fixtureSeriesTargets(ev, scope)].find((row) => row && row.editable === false);
  if (blocked) throw new Error(blocked.readonly_reason || '这件日程不能在这里改或删');
}

const isoShift = (dateISO, days) => {
  const [y, m, d] = dateISO.split('-').map(Number);
  return new Date(Date.UTC(y, m - 1, d + days)).toISOString().slice(0, 10);
};
const isoDiff = (a, b) => Math.round((Date.parse(`${a}T00:00:00Z`) - Date.parse(`${b}T00:00:00Z`)) / 86400000);
/** 改 / 删作用到哪几条（夹具里用；真接口由后端判） */
function fixtureSeriesTargets(ev, scope) {
  if (!ev?.series || scope === 'one' || !scope) return ev ? [ev] : [];
  return FIXTURE_CAL_STATE.events.filter((e) => e.series?.id === ev.series.id && (scope === 'all' || e.date >= ev.date));
}

function fixtureEvent(payload, key) {
  const id = `local/hakoniwa/fx-${key}`;
  const clock = fixtureClock(payload);
  const ev = {
    id,
    uid: id,
    title: String(payload.title || '').trim() || '（无标题）',
    location: String(payload.location || '').trim(),
    description: String(payload.description || '').trim(),
    date: payload.date,
    end_date: payload.end_date || payload.date,
    start_time: clock.start_time,
    end_time: clock.end_time,
    all_day: clock.all_day,
    source_kind: 'local',
    source_label: '箱庭日程',
    account: 'local',
    organizer_self: true,
    link: '',
    sync_state: payload.sync_target === 'local' ? 'local_only' : 'synced',
  };
  return ev;
}

const FIXTURE_REVIEW_STATE = {
  nextButlerId: 901,
  butlerItems: new Map(),
  dailyApplied: {},
  people: [
    { id: 11, name: '及川先生', relation: '早稻田指导教授' },
    { id: 12, name: '田中健太', relation: '研究室前辈' },
  ],
  // 声纹确认页：两个还没认的声音（一个像认过的人），三个认过的
  voices: [
    {
      id: 12, code: '声纹 12', kind: 'unknown', pending: true, name: '', person_id: null,
      seconds: 4741, sentences: 1075, days: ['11-10', '11-11'], suggest: null,
      clips: [
        { chunk: 'fanear:fx-a', seq: 14, seconds: 6.2, at: '11-10 19:32', text: '这个事情我觉得还是得先把账算清楚，不然后面没法谈。' },
        { chunk: 'fanear:fx-b', seq: 40, seconds: 8.0, at: '11-10 21:05', text: '上次他们报的那个价，其实是含税的。' },
        { chunk: 'fanear:fx-c', seq: 7, seconds: 5.1, at: '11-11 12:48', text: '行，那就下周三之前给我一个准话。' },
      ],
    },
    {
      id: 13, code: '声纹 13', kind: 'unknown', pending: true, name: '', person_id: null,
      seconds: 1300, sentences: 338, days: ['11-14'],
      suggest: { as: 'person', person_id: 11, name: '及川先生', score: 0.66 },
      clips: [
        { chunk: 'fanear:fx-d', seq: 3, seconds: 7.4, at: '11-14 15:12', text: '采样率这边先统一成 48k，再看混响的影响。' },
        { chunk: 'fanear:fx-d', seq: 55, seconds: 4.6, at: '11-14 15:31', text: '消融表要在发表前一周给我。' },
      ],
    },
    { id: 3, code: '声纹 3', kind: 'self', pending: false, name: '我', person_id: null, seconds: 5100, sentences: 1851, days: ['11-08', '11-14'], suggest: null, clips: [] },
    { id: 4, code: '声纹 4', kind: 'person', pending: false, name: '田中健太', person_id: 12, seconds: 7370, sentences: 1779, days: ['11-10', '11-14'], suggest: null,
      clips: [{ chunk: 'fanear:fx-e', seq: 9, seconds: 6.0, at: '11-10 20:01', text: '基线我昨天又跑了一遍，结果差不多。' }] },
    { id: 1, code: '声纹 1', kind: 'nonspeech', pending: false, name: '环境声', person_id: null, seconds: 9180, sentences: 92, days: ['11-09'], suggest: null, clips: [] },
  ],
  sessions: [
    {
      id: 101,
      session_key: '2026-11-14:rec-oikawa-01',
      on_date: '2026-11-14',
      started_at: '2026-11-14T15:10:00+09:00',
      ended_at: '2026-11-14T15:48:00+09:00',
      start_time: '15:10',
      end_time: '15:48',
      duration_minutes: 38,
      offset_pct: 46.53,
      span_pct: 2.64,
      session_kind: 'substantive',
      chunk_count: 2,
      char_count: 682,
      flagged: true,
      ja_ratio: 0.64,
      ja_active: true,
      place: '西早稻田 63 号馆研究室',
      title: '及川研ゼミ・声学基线与采样率核对',
      review_state: 'ready',
      analysis_source: 'llm_verified',
      lead_conclusion: '中间发表定在 11 月 26 日，需补齐 48kHz 双通道混响消融表后再定稿。',
      promise_count: 2,
      gap_count: 2,
      speaker_map: { 说话人A: { name: '及川先生', person_id: 11, is_self: false } },
      applied_items: {},
      speakers: [
        { raw_speaker: '我', speaker_label: '我', person_id: null, is_self: true },
        { raw_speaker: '说话人A', speaker_label: '及川先生', person_id: 11, is_self: false },
      ],
      speaker_stats: [
        { speaker_label: '及川先生', raw_speaker: '说话人A', is_self: false, person_id: 11, turn_count: 3, char_count: 142, share_pct: 52 },
        { speaker_label: '我', raw_speaker: '我', is_self: true, person_id: null, turn_count: 3, char_count: 131, share_pct: 48 },
      ],
      chapters: [
        { index: 1, chunk_id: 'rec-zemi-01a', start_time: '15:10', end_time: '15:28', label: '15:10–15:28', turn_idx: 0, flagged: true },
        { index: 2, chunk_id: 'rec-zemi-01b', start_time: '15:30', end_time: '15:48', label: '15:30–15:48', turn_idx: 4, flagged: false },
      ],
      turns: [
        {
          idx: 0,
          raw_speaker: '我',
          speaker_label: '我',
          person_id: null,
          is_self: true,
          has_explicit_speaker: true,
          time_label: '15:10',
          flagged: false,
          text: 'あの、えっと、先週からノイズ除去のパラメータをいろいろ試してみたんですけど、まだちょっと整理しきれていなくて……',
        },
        {
          idx: 1,
          raw_speaker: '说话人A',
          speaker_label: '及川先生',
          person_id: 11,
          is_self: false,
          has_explicit_speaker: true,
          time_label: '15:14',
          flagged: false,
          text: 'まず結論から言うと、16kHz の単一チャネルでは中間発表の比較として弱いので、最初から 48kHz の2チャネル収録で統一すべきだったね。',
          clean_tidy: '結論から言うと、16kHz の単一チャネルでは中間発表の比較として弱い。48kHz の2チャネル収録に統一すべきだった。',
        },
        {
          idx: 2,
          raw_speaker: '我',
          speaker_label: '我',
          person_id: null,
          is_self: true,
          has_explicit_speaker: true,
          time_label: '15:19',
          flagged: true,
          text: 'あ、なるほど。私の実験の結果は SNR が 1.8dB 上がりましたが、48kHz の再測定は今週の日曜までに全部やり直して送ります。',
        },
        {
          idx: 3,
          raw_speaker: '说话人A',
          speaker_label: '及川先生',
          person_id: 11,
          is_self: false,
          has_explicit_speaker: true,
          time_label: '15:26',
          flagged: true,
          text: '日曜は無理しなくていいよ。水曜の午前までに残響時間ごとの比較表だけメールで出してくれれば、木曜に私が添削して返すから。',
        },
        {
          idx: 4,
          raw_speaker: '我',
          speaker_label: '我',
          person_id: null,
          is_self: true,
          has_explicit_speaker: true,
          time_label: '15:33',
          flagged: false,
          text: '承知しました。ところで評価用の実環境ノイズデータセットは、研究室の共有NASにある最新版を使えばよろしいでしょうか。',
          clean_tidy: '承知しました。評価用の実環境ノイズデータセットは、研究室の共有NASにある最新版を使えばよろしいでしょうか。',
        },
        {
          idx: 5,
          raw_speaker: '说话人A',
          speaker_label: '及川先生',
          person_id: 11,
          is_self: false,
          has_explicit_speaker: true,
          time_label: '15:41',
          flagged: false,
          started_at: '2026-11-14T15:41:02+09:00',
          ended_at: '2026-11-14T15:41:20+09:00',
          text: 'うん、田中くんが先週アップしたフォルダを使って。11月26日の中間発表はスライド12枚以内で構成を固めよう。',
        },
        {
          idx: 6,
          raw_speaker: '我',
          speaker_label: '我',
          person_id: null,
          is_self: true,
          has_explicit_speaker: true,
          time_label: '15:42',
          flagged: false,
          text: 'はい、はい。',
          clean_filler: true,      // 整行只是应声：「整理后」里收起，「全部原话」里还在
        },
        {
          idx: 7,
          raw_speaker: '说话人A',
          speaker_label: '及川先生',
          person_id: 11,
          is_self: false,
          has_explicit_speaker: true,
          time_label: '15:42',
          flagged: false,
          started_at: '2026-11-14T15:42:05+09:00',      // 同一个人一分半钟内接着说：「整理后」里并成一段
          ended_at: '2026-11-14T15:42:12+09:00',
          text: 'じゃあ、今日はここまでにしよう。',
        },
      ],
      clean: { ready: true, source: 'llm_clean', usable_summary: '', kept_count: 8, dropped_count: 0, tidy_ready: true, filler_count: 1 },
      analysis: {
        source: 'llm_verified',
        ja_active: true,
        dropped_hallucinated_anchors: 0,
        history_refs_checked: 3,
        conclusions: [
          {
            text: '11 月 26 日中间发表定在 12 页以内，需补测 48kHz 双通道混响对比。',
            quote_anchor: '11月26日の中間発表はスライド12枚以内で構成を固めよう。',
            turn_idx: 5,
            similarity: 1.0,
          },
          {
            text: '周三上午前只需先交混响时间对比表，无需在周日前重跑全量实验。',
            quote_anchor: '水曜の午前までに残響時間ごとの比較表だけメールで出してくれれば、木曜に私が添削して返すから。',
            turn_idx: 3,
            similarity: 1.0,
          },
          {
            text: '16kHz 基线信噪比已提升 1.8dB，评估统一改用田中上周上传的共享 NAS 数据集。',
            quote_anchor: '私の実験の結果は SNR が 1.8dB 上がりました',
            turn_idx: 2,
            similarity: 0.96,
          },
        ],
        four_dimensions: {
          my_expression: {
            conclusion_first: {
              verdict: '开场连续铺垫试错过程且带犹豫词，迟迟没先亮出「SNR 提升 1.8dB」的核心结果，导致直接被教授打断追问结论。',
              opening_rewrite: '結論から申し上げますと、現行の16kHz条件でSNRが1.8dB改善しました。本日は次の比較軸についてご相談したいです。',
              quote_anchor: '先週からノイズ除去のパラメータをいろいろ試してみたんですけど、まだちょっと整理しきれていなくて',
              turn_idx: 0,
            },
            hedging_and_fillers: [
              {
                issue: '「あの、えっと」「まだちょっと整理しきれていなくて」先自我削弱可信度',
                better: '删去铺垫词，直接报已完成指标与未决卡点',
                quote_anchor: 'あの、えっと、先週からノイズ除去のパラメータをいろいろ試してみたんですけど',
                turn_idx: 0,
              },
            ],
            ja_corrections: [
              {
                item_key: 'ja_expr_0_8a91f2',
                original: '私の実験の結果は SNR が 1.8dB 上がりましたが、48kHz の再測定は今週の日曜までに全部やり直して送ります。',
                hint: '研究汇报里少用生硬的「私の実験の結果は…上がりました」，想想怎么用「今回の検証では」搭「向上する / 改善が見られる」和「お送りいたします」？',
                natural_ja: '今回の検証では SNR が 1.8dB 向上しました。48kHz での再測定結果も日曜までにとりまとめてお送りいたします。',
                why: '学术ゼミ汇报用「今回の検証では〜向上しました」更客观洗练；对指导教授交材料用「とりまとめてお送りいたします」分寸更稳。',
                quote_anchor: '私の実験の結果は SNR が 1.8dB 上がりましたが、48kHz の再測定は今週の日曜までに全部やり直して送ります。',
                turn_idx: 2,
              },
            ],
          },
          my_gaps: {
            items: [
              {
                item_key: 'my_gap_0_3c18b4',
                category: '过度承诺与漏追问',
                point: '被指出采样率问题后脱口承诺「周日前全部重跑完」，既高估周末算力排期，也没当场确认共享 NAS 新数据集的具体路径与噪声标注格式。',
                remedy: '顺着教授给的台阶收缩到周三中午前只交混响分档对比表，并立即向田中确认 NAS 目录。',
                followup_draft: '田中さん、お疲れ様です。先ほど及川先生から伺った共有NASの最新ノイズデータセットについて、格納パスと推奨の分割条件を教えていただけますでしょうか。',
                quote_anchor: '48kHz の再測定は今週の日曜までに全部やり直して送ります。',
                turn_idx: 2,
              },
            ],
          },
          counterparty_gaps: {
            items: [
              {
                item_key: 'cp_gap_0_7f40d1',
                category: '跨期前后矛盾',
                speaker: '及川先生',
                person_id: 11,
                point: '今天称「从一开始就该统一用 48kHz 双通道」，但与 10 月下旬面谈时明确拍板的口风不一致，后续重要实验口径需留邮件文字确认。',
                quote_anchor: '最初から 48kHz の2チャネル収録で統一すべきだったね。',
                turn_idx: 1,
                history_ref: 'interaction:18',
                history_label: '10月28日 见面记录（及川先生）',
                history_excerpt: '面谈确认中间发表前先固定 16kHz 单声道基线即可，暂不扩双麦克风阵列以免分散精力。',
              },
            ],
          },
          info_analysis: {
            facts: [
              {
                item_key: 'fact_0_51be09',
                text: '中间发表定于 11 月 26 日，幻灯片上限 12 页，实验评测改接田中上周上传的 NAS 数据集。',
                domain: '目标',
                quote_anchor: '11月26日の中間発表はスライド12枚以内で構成を固めよう。',
                turn_idx: 5,
              },
            ],
            verify: [
              {
                item_key: 'verify_0_92cd11',
                text: '核实共享 NAS 里田中上传的数据集是否本身包含 48kHz 双通道原始波形。',
                quote_anchor: '田中くんが先週アップしたフォルダを使って。',
                turn_idx: 5,
              },
            ],
            subtext: [
              {
                text: '教授并非要推翻现有降噪算法，而是担心中间发表时被其他老师挑剔全频段听感指标，重点在补一张混响梯度表即可过关。',
                quote_anchor: '水曜の午前までに残響時間ごとの比較表だけメールで出してくれれば',
                turn_idx: 3,
              },
            ],
            delta: {
              score: 'high',
              summary: '高增量：把盲目「周末重跑全量实验」收敛为「周三前只交混响时间对比表」，并锁定了 11/26 发表页数上限与批改死线。',
            },
          },
        },
        promises: [
          {
            item_key: 'promise_0_a19d22',
            direction: '我答应的',
            what: '周三上午前邮件提交 48kHz 混响时间分档对比表',
            due: '2026-11-18',
            person_id: 11,
            speaker: '我',
            quote_anchor: '水曜の午前までに残響時間ごとの比較表だけメールで出してくれれば',
            turn_idx: 3,
          },
          {
            item_key: 'promise_1_b28e33',
            direction: '对方答应的',
            what: '周四内批改返回混响对比表与发表框架意见',
            due: '2026-11-19',
            person_id: 11,
            speaker: '及川先生',
            quote_anchor: '木曜に私が添削して返すから。',
            turn_idx: 3,
          },
        ],
        people_increments: [
          {
            item_key: 'person_inc_0_c37f44',
            person_id: 11,
            person_name: '及川先生',
            kind: '见面',
            summary: '63 号馆ゼミ个别相谈：拍板 11/26 中间发表限 12 页，周三交 48kHz 混响对比表、周四批改返还。',
            note_append: '看重结论先行与高采样率对比表，实验口径变更建议邮件留痕确认。',
            quote_anchor: '水曜の午前までに残響時間ごとの比較表だけメールで出してくれれば、木曜に私が添削して返すから。',
            turn_idx: 3,
          },
        ],
      },
    },
    {
      id: 102,
      session_key: '2026-11-14:rec-monologue-02',
      on_date: '2026-11-14',
      started_at: '2026-11-14T18:22:00+09:00',
      ended_at: '2026-11-14T18:36:00+09:00',
      start_time: '18:22',
      end_time: '18:36',
      duration_minutes: 14,
      offset_pct: 59.86,
      span_pct: 0.97,
      session_kind: 'monologue',
      chunk_count: 1,
      char_count: 218,
      flagged: false,
      ja_ratio: 0.08,
      ja_active: false,
      place: '高田马场步道',
      title: '散步独白 · 复盘模块双栏布局灵感',
      review_state: 'pending',
      analysis_source: 'deterministic',
      lead_conclusion: '复盘页右栏要像音栖歌词流一样只高亮锚点句，不套一层层灰卡片框。',
      promise_count: 0,
      gap_count: 0,
      speaker_map: {},
      applied_items: {},
      speakers: [
        { raw_speaker: '我', speaker_label: '我', person_id: null, is_self: true },
      ],
      speaker_stats: [
        { speaker_label: '我', raw_speaker: '我', is_self: true, person_id: null, turn_count: 2, char_count: 96, share_pct: 100 },
      ],
      chapters: [],
      turns: [
        {
          idx: 0,
          raw_speaker: '我',
          speaker_label: '我',
          person_id: null,
          is_self: true,
          has_explicit_speaker: true,
          time_label: '18:22',
          flagged: true,
          text: '复盘页右栏要像音栖歌词流一样只高亮锚点句，不套一层层灰卡片框，点左边的漏洞右边直接滚到那句原话。',
        },
        {
          idx: 1,
          raw_speaker: '我',
          speaker_label: '我',
          person_id: null,
          is_self: true,
          has_explicit_speaker: true,
          time_label: '18:29',
          flagged: false,
          text: '一日复盘里的个人花销必须跟煤炉公司经营账彻底隔开，不然进货款一混进来当天的生活支出就没法看了。',
        },
      ],
      analysis: {
        source: 'deterministic',
        ja_active: false,
        conclusions: [
          {
            text: '复盘页右栏采用音栖歌词流式高亮锚点句，点击左侧点评平滑滚动定位原话。',
            quote_anchor: '复盘页右栏要像音栖歌词流一样只高亮锚点句，不套一层层灰卡片框',
            turn_idx: 0,
            similarity: 1.0,
          },
        ],
        four_dimensions: {
          my_expression: { conclusion_first: null, hedging_and_fillers: [], ja_corrections: [] },
          my_gaps: { items: [] },
          counterparty_gaps: { items: [] },
          info_analysis: {
            facts: [
              {
                item_key: 'fact_mono_0',
                text: '一日复盘个人花销严格限定个人账，与煤炉经营流水物理隔离。',
                domain: '钱',
                quote_anchor: '一日复盘里的个人花销必须跟煤炉公司经营账彻底隔开',
                turn_idx: 1,
              },
            ],
            verify: [],
            subtext: [],
            delta: { score: 'high', summary: '单人步行思考备忘：明确了复盘界面交互与个人账隔离两项设计边界。' },
          },
        },
        promises: [],
        people_increments: [],
      },
    },
  ],
  noiseSessions: [
    {
      id: 103,
      session_key: '2026-11-14:rec-noise-03',
      on_date: '2026-11-14',
      start_time: '12:41',
      end_time: '12:42',
      duration_minutes: 1,
      session_kind: 'noise',
      chunk_count: 1,
      char_count: 14,
      flagged: false,
      place: '早稻田生协',
      title: '12:41 环境碎片段（袋はご利用ですか）',
      review_state: 'pending',
    },
  ],
};

const _FIXTURE_WEEKDAYS = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];

function buildFixtureRibbon14d(selectedDate) {
  const target = selectedDate || '2026-11-14';
  const endD = new Date('2026-11-14T12:00:00+09:00');
  const out = [];
  for (let i = 13; i >= 0; i -= 1) {
    const cur = new Date(endD.getTime() - i * 86400000);
    const yyyy = cur.getUTCFullYear();
    const mm = String(cur.getUTCMonth() + 1).padStart(2, '0');
    const dd = String(cur.getUTCDate()).padStart(2, '0');
    const iso = `${yyyy}-${mm}-${dd}`;
    const idx = 13 - i;
    const screenMin = [210, 295, 340, 180, 315, 260, 145, 330, 380, 275, 310, 225, 355, 384][idx];
    const steps = [6210, 8420, 9130, 5120, 7890, 8640, 4320, 9540, 10210, 7180, 8350, 6090, 8920, 7420][idx];
    const sleep = [7.1, 6.6, 7.4, 7.8, 6.2, 6.9, 8.1, 7.0, 6.4, 7.3, 6.9, 7.6, 6.5, 6.8][idx];
    const hasAudio = [false, true, false, false, true, false, false, true, true, false, true, false, true, true][idx];
    const hasGps = [false, true, true, false, true, true, false, true, true, false, true, true, true, true][idx];
    const pct = Math.min(100, Math.round((screenMin / 380) * 62 + (steps / 10000) * 34));
    const wk = _FIXTURE_WEEKDAYS[cur.getUTCDay()];
    out.push({
      date: iso,
      label: `${Number(mm)}/${Number(dd)}`,
      day_num: dd,
      weekday: wk,
      is_today: iso === '2026-11-14',
      is_selected: iso === target,
      screen_minutes: screenMin,
      steps,
      sleep_hours: sleep,
      audio_count: hasAudio ? 2 : 0,
      note_count: hasAudio ? 1 : 0,
      has_audio: hasAudio,
      has_gps: hasGps,
      intensity_pct: pct,
      tooltip: `${iso} ${wk} · 屏幕 ${screenMin}m · ${steps.toLocaleString()} 步 · 睡眠 ${sleep}h${hasGps ? ' · 含 GPS 轨迹' : ''}${hasAudio ? ' · 含录音' : ''}`,
    });
  }
  return out;
}

function buildFixtureRhythmReview(dateStr, days = 14) {
  const target = dateStr || '2026-11-14';
  const span = Math.max(7, Math.min(30, Number(days) || 14));
  const baseEnd = new Date('2026-11-14T12:00:00+09:00');
  const series = [];
  for (let i = span - 1; i >= 0; i -= 1) {
    const cur = new Date(baseEnd.getTime() - i * 86400000);
    const yyyy = cur.getUTCFullYear();
    const mm = String(cur.getUTCMonth() + 1).padStart(2, '0');
    const dd = String(cur.getUTCDate()).padStart(2, '0');
    const iso = `${yyyy}-${mm}-${dd}`;
    const seed = (cur.getUTCDate() * 7 + i * 3) % 11;
    const macTot = 160 + seed * 18;
    const macDeep = Math.round(macTot * 0.76);
    const phoneMin = 58 + ((seed * 9) % 68);
    const steps = 5400 + seed * 490;
    const dist = Number((steps * 0.00074).toFixed(2));
    const sleep = Number((6.1 + (seed % 5) * 0.45).toFixed(1));
    const rhr = 56 + (seed % 6);
    const hrv = 48 + ((10 - seed) * 3);
    const hpDb = 61 + (seed % 9);
    const envDb = 52 + (seed % 7);
    const kcal = 380 + seed * 28;
    series.push({
      date: iso,
      label: `${Number(mm)}/${Number(dd)}`,
      day_num: dd,
      weekday: _FIXTURE_WEEKDAYS[cur.getUTCDay()],
      is_today: iso === '2026-11-14',
      is_selected: iso === target,
      mac_synced: true,
      mac_minutes: iso === '2026-11-14' ? 288 : macTot,
      mac_deep_minutes: iso === '2026-11-14' ? 240 : macDeep,
      phone_synced: true,
      phone_minutes: iso === '2026-11-14' ? 96 : phoneMin,
      screen_total_minutes: iso === '2026-11-14' ? 384 : (macTot + phoneMin),
      steps: iso === '2026-11-14' ? 7420 : steps,
      distance_km: iso === '2026-11-14' ? 5.48 : dist,
      sleep_hours: iso === '2026-11-14' ? 6.8 : sleep,
      resting_hr: iso === '2026-11-14' ? 58 : rhr,
      hrv_ms: iso === '2026-11-14' ? 64 : hrv,
      active_kcal: iso === '2026-11-14' ? 520 : kcal,
      exercise_minutes: 34,
      headphone_db: iso === '2026-11-14' ? 64 : hpDb,
      env_db: envDb,
    });
  }

  const selRow = series.find((s) => s.date === target) || series[series.length - 1];
  const isToday = target === '2026-11-14';
  const hourly = Array.from({ length: 24 }, (_, h) => {
    const future = isToday && h > 20;
    let mins = 0;
    let kind = 'rest';
    let topApp = '';
    if (!future) {
      if (h >= 10 && h <= 12) { mins = 46; kind = 'deep_code'; topApp = 'Cursor'; }
      else if (h >= 14 && h <= 16) { mins = 38; kind = 'reading'; topApp = 'Preview'; }
      else if (h === 17 || h === 19) { mins = 24; kind = 'comms'; topApp = 'Slack'; }
      else if (h === 20) { mins = 44; kind = 'deep_code'; topApp = 'Ghostty'; }
    }
    return {
      hour: h,
      minutes: mins,
      kind,
      top_app: topApp,
      label: future ? '还没到' : (mins > 0 ? `${topApp} 等 ${mins} 分钟` : '没有屏幕活动'),
      future,
      ref: { kind: 'rhythm', id: `${target}@hour:${String(h).padStart(2, '0')}` },
    };
  });

  const mkGroupItem = (metric, label, category, unit, pickFn, fmtFn) => {
    const pts = series.map((s) => ({
      date: s.date,
      label: s.label,
      is_selected: s.date === target,
      value: pickFn(s),
    }));
    const vals = pts.map((p) => p.value).filter((v) => v != null);
    const avg = vals.reduce((a, b) => a + b, 0) / Math.max(1, vals.length);
    const minV = Math.min(...vals);
    const maxV = Math.max(...vals);
    const dayV = pickFn(selRow);
    return {
      metric,
      label,
      category,
      unit,
      day_measured: dayV != null,
      day_value: dayV,
      day_display: fmtFn(dayV, true),
      latest_date: target,
      latest_display: fmtFn(dayV, true),
      recorded_days: vals.length,
      avg_display: fmtFn(avg, true),
      range_display: `${fmtFn(minV, false)} – ${fmtFn(maxV, true)}`,
      max_value: maxV,
      points: pts,
    };
  };

  return {
    ok: true,
    date: target,
    weekday: selRow.weekday,
    today: '2026-11-14',
    is_today: isToday,
    days: span,
    window_start: series[0].date,
    window_end: series[series.length - 1].date,
    ribbon_14d: buildFixtureRibbon14d(target),
    selected_day: {
      score_pct: Math.round(((Math.min(100, (selRow.mac_deep_minutes / 240) * 100)) + Math.min(100, (selRow.sleep_hours / 7.5) * 100) + Math.min(100, (selRow.steps / 8000) * 100)) / 3),
      nijika_note: `Mac 深度专注 ${(selRow.mac_deep_minutes / 60).toFixed(1)}h（总亮屏 ${selRow.mac_minutes}m） · 手机 ${selRow.phone_minutes}m · 睡眠 ${selRow.sleep_hours}h · 步数 ${selRow.steps.toLocaleString()}`,
      rings: {
        focus: { label: '深度专注', measured: true, pct: Math.min(100, Math.round((selRow.mac_deep_minutes / 240) * 100)), value_display: `${(selRow.mac_deep_minutes / 60).toFixed(1)}h`, target_display: '目标 4.0h' },
        sleep: { label: '睡眠恢复', measured: true, pct: Math.min(100, Math.round((selRow.sleep_hours / 7.5) * 100)), value_display: `${selRow.sleep_hours.toFixed(1)}h`, target_display: '目标 7.5h' },
        walk: { label: '日常步数', measured: true, pct: Math.min(100, Math.round((selRow.steps / 8000) * 100)), value_display: selRow.steps.toLocaleString(), target_display: '目标 8,000 步' },
      },
      vitals: [
        { label: '静息心率', value: `${selRow.resting_hr} bpm` },
        { label: 'HRV', value: `${selRow.hrv_ms} ms` },
        { label: '活动能量', value: `${selRow.active_kcal} kcal` },
        { label: '步行距离', value: `${selRow.distance_km} km` },
        { label: '耳机音量', value: `${selRow.headphone_db} dB` },
      ],
      mac: {
        synced: true,
        total_minutes: selRow.mac_minutes,
        deep_minutes: selRow.mac_deep_minutes,
        hourly_spectrum: hourly,
        top_apps: [
          { app: 'Cursor', minutes: 142, kind: 'deep_code' },
          { app: 'Ghostty', minutes: 58, kind: 'deep_code' },
          { app: 'Preview', minutes: 40, kind: 'reading' },
          { app: 'Arc', minutes: 32, kind: 'general' },
          { app: 'Slack', minutes: 16, kind: 'comms' },
        ],
      },
      phone: {
        synced: true,
        synced_until: isToday ? '2026-11-14T20:00:00+09:00' : `${target}T23:59:00+09:00`,
        unknown_from_hour: isToday ? 20 : 24,
        day_usage: {
          minutes: selRow.phone_minutes,
          hours: [
            { hour: 8, minutes: 14, top_app: 'LINE' },
            { hour: 12, minutes: 26, top_app: 'YouTube' },
            { hour: 18, minutes: 32, top_app: 'YouTube', live: isToday },
            { hour: 19, minutes: 24, top_app: 'X', live: isToday },
          ],
          top_apps: [
            { app: 'YouTube', minutes: 44 },
            { app: 'X', minutes: 28 },
            { app: 'LINE', minutes: 16 },
            { app: 'メルカリ', minutes: 8 },
          ],
        },
      },
      places: [
        { id: 1, label: '西早稻田 63 号馆研究室', start_time: '14:30', end_time: '16:20' },
        { id: 2, label: '高田马场步道', start_time: '18:15', end_time: '18:45' },
      ],
    },
    history: {
      days: span,
      window_start: series[0].date,
      window_end: series[series.length - 1].date,
      series,
      day_strips: series.map((row, idx) => {
        const wakeSlot = 5 + ((idx * 2 + 1) % 3); // 09:00–11:00 起床自然波动
        const bedSlot = 21 + (idx % 3);           // 01:00–03:00 入睡自然波动
        const rowToday = row.date === '2026-11-14';
        const cells = Array.from({ length: 24 }, (_, sl) => {
          const hr = (sl + 4) % 24;
          const isFut = rowToday && sl >= 17;
          let track = 'rest';
          if (isFut) track = 'future';
          else if (sl < wakeSlot || (!rowToday && sl >= bedSlot)) track = 'sleep';
          else if (sl === wakeSlot) track = 'phone';
          else if (sl >= wakeSlot + 1 && sl <= wakeSlot + 3) track = 'mac_deep';
          else if (idx % 2 === 0 && sl >= 10 && sl <= 12) track = 'place';
          else if (sl === 13 || sl === 16) track = 'phone';
          else if (sl >= 14 && sl <= 15) track = idx % 3 === 0 ? 'place' : 'mac_deep';
          else if (sl >= 17 && sl <= 19) track = 'mac_light';
          return {
            slot: sl,
            hour: hr,
            hour_label: `${String(hr).padStart(2, '0')}:00`,
            track,
            future: isFut,
            mac_minutes: track === 'mac_deep' ? 48 : (track === 'mac_light' ? 26 : 0),
            phone_minutes: track === 'phone' ? 28 : 4,
          };
        });
        const wakeH = String((wakeSlot + 4) % 24).padStart(2, '0');
        const bedH = String((bedSlot + 4) % 24).padStart(2, '0');
        return {
          date: row.date,
          label: row.label,
          weekday: row.weekday,
          is_today: rowToday,
          is_selected: row.date === target,
          sleep_hours: row.sleep_hours,
          sleep_window: rowToday ? `04:00–${wakeH}:15` : `04:00–${wakeH}:15 / ${bedH}:30–04:00`,
          mac_deep_minutes: row.mac_deep_minutes,
          screen_total_minutes: row.screen_total_minutes,
          cells,
        };
      }),
      health_groups: [
        {
          category: '睡眠与恢复',
          items: [
            mkGroupItem('sleep', '睡眠时长', '睡眠与恢复', '小时', (s) => s.sleep_hours, (v, u) => `${v.toFixed(1)}${u ? ' 小时' : ''}`),
          ],
        },
        {
          category: '日常活动',
          items: [
            mkGroupItem('steps', '步数', '日常活动', '步', (s) => s.steps, (v, u) => `${Math.round(v).toLocaleString()}${u ? ' 步' : ''}`),
            mkGroupItem('distance', '步行跑步距离', '日常活动', 'km', (s) => s.distance_km, (v, u) => `${v.toFixed(2)}${u ? ' km' : ''}`),
            mkGroupItem('active_energy', '活动能量', '日常活动', 'kcal', (s) => s.active_kcal, (v, u) => `${Math.round(v)}${u ? ' kcal' : ''}`),
          ],
        },
        {
          category: '心血管与呼吸',
          items: [
            mkGroupItem('resting_hr', '静息心率', '心血管与呼吸', 'bpm', (s) => s.resting_hr, (v, u) => `${Math.round(v)}${u ? ' bpm' : ''}`),
            mkGroupItem('hrv', '心率变异性', '心血管与呼吸', 'ms', (s) => s.hrv_ms, (v, u) => `${Math.round(v)}${u ? ' ms' : ''}`),
          ],
        },
        {
          category: '听觉与环境',
          items: [
            mkGroupItem('headphone_audio', '耳机音量', '听觉与环境', 'dB', (s) => s.headphone_db, (v, u) => `${Math.round(v)}${u ? ' dB' : ''}`),
          ],
        },
      ],
    },
  };
}

function buildFixtureFootprintsSummary(dateStr, compact = false) {
  const target = dateStr || '2026-11-14';
  if (target === '2026-11-01') {
    return {
      has_gps: false,
      point_count: 0,
      stop_count: 0,
      photo_pin_count: 0,
      session_pin_count: 0,
      distance_m: 0,
      distance_display: '0 m',
      moving_minutes: 0,
      walking_m: 0,
      walking_display: '0 m',
      transit_m: 0,
      transit_display: '0 m',
      max_speed_kmh: 0,
      start_time: '',
      end_time: '',
      bounds: null,
      segments: [],
      stops: [],
      session_pins: [],
      unlocated_places: [
        { id: 11, name: '早稻田大学图书馆', area: '新宿区', start_time: '14:00', end_time: '16:30', duration_minutes: 150 },
      ],
      ...(compact ? {} : { photo_pins: [], itinerary: [], replay_points: [] }),
    };
  }

  const baseEpoch = Math.floor(new Date(`${target}T12:15:00+09:00`).getTime() / 1000);
  const walk1 = [
    [35.7094, 139.7204, baseEpoch, 4.4],
    [35.7089, 139.7191, baseEpoch + 240, 4.6],
    [35.7082, 139.7166, baseEpoch + 510, 4.5],
    [35.7075, 139.7138, baseEpoch + 780, 4.8],
    [35.7068, 139.7104, baseEpoch + 1050, 4.7],
    [35.7061, 139.7068, baseEpoch + 1320, 4.2],
  ];
  const subwayGap = [
    [35.7061, 139.7068, baseEpoch + 14760, 0.0],
    [35.7128, 139.7039, baseEpoch + 15360, 28.0],
  ];
  const transitLeg = [
    [35.7128, 139.7039, baseEpoch + 15360, 24.5],
    [35.7142, 139.7062, baseEpoch + 15540, 26.8],
    [35.7151, 139.7096, baseEpoch + 15720, 22.0],
    [35.7139, 139.7118, baseEpoch + 15900, 18.4],
  ];
  const riverWalk = [
    [35.7139, 139.7118, baseEpoch + 21300, 4.5],
    [35.7134, 139.7092, baseEpoch + 21660, 4.8],
    [35.7129, 139.7064, baseEpoch + 22080, 4.6],
    [35.7125, 139.7036, baseEpoch + 22560, 4.4],
    [35.7131, 139.7019, baseEpoch + 23100, 4.2],
  ];

  const stops = [
    {
      index: 1,
      lat: 35.7089,
      lon: 139.7191,
      start_time: '12:25',
      end_time: '13:05',
      duration_minutes: 40,
      duration_display: '40m',
      name: '早稻田生协食堂',
      is_unnamed: false,
      area: '新宿区',
      sessions: [],
      photo_count: 1,
    },
    {
      index: 2,
      lat: 35.7061,
      lon: 139.7068,
      start_time: '14:30',
      end_time: '16:20',
      duration_minutes: 110,
      duration_display: '1h50m',
      name: '西早稻田 63 号馆研究室',
      is_unnamed: false,
      area: '新宿区',
      sessions: [
        { id: 101, title: '及川研ゼミ・声学基线与采样率核对', start_time: '15:10', duration_minutes: 38 },
      ],
      photo_count: 2,
    },
    {
      index: 3,
      lat: 35.7126,
      lon: 139.7038,
      start_time: '18:15',
      end_time: '18:48',
      duration_minutes: 33,
      duration_display: '33m',
      name: '高田马场步道',
      is_unnamed: false,
      area: '新宿区',
      sessions: [
        { id: 102, title: '散步独白 · 复盘模块双栏布局灵感', start_time: '18:22', duration_minutes: 14 },
      ],
      photo_count: 1,
    },
  ];

  const segments = [
    {
      mode: 'walking',
      mode_label: '步行',
      is_gap: false,
      start_time: '12:15',
      end_time: '14:28',
      distance_m: 1580,
      duration_s: 980,
      points: walk1,
    },
    {
      mode: 'gap',
      mode_label: '地下/断信号',
      is_gap: true,
      start_time: '16:21',
      end_time: '16:31',
      distance_m: 820,
      duration_s: 600,
      points: subwayGap,
    },
    {
      mode: 'transit',
      mode_label: '乘车',
      is_gap: false,
      start_time: '16:31',
      end_time: '16:40',
      distance_m: 2240,
      duration_s: 540,
      points: transitLeg,
    },
    {
      mode: 'walking',
      mode_label: '步行',
      is_gap: false,
      start_time: '18:10',
      end_time: '18:50',
      distance_m: 2310,
      duration_s: 1200,
      points: riverWalk,
    },
  ];

  const sessionPins = [
    {
      id: 101,
      session_key: `${target}:rec-zemi-01`,
      title: '及川研ゼミ・声学基线与采样率核对',
      start_time: '15:10',
      end_time: '15:48',
      duration_minutes: 38,
      lat: 35.7061,
      lon: 139.7068,
      stop_index: 2,
      place: '西早稻田 63 号馆研究室',
    },
    {
      id: 102,
      session_key: `${target}:rec-walk-02`,
      title: '散步独白 · 复盘模块双栏布局灵感',
      start_time: '18:22',
      end_time: '18:36',
      duration_minutes: 14,
      lat: 35.7126,
      lon: 139.7038,
      stop_index: 3,
      place: '高田马场步道',
    },
  ];

  const bounds = {
    min_lat: 35.7061,
    max_lat: 35.7151,
    min_lon: 139.7019,
    max_lon: 139.7204,
    center_lat: 35.7106,
    center_lon: 139.7111,
  };

  const out = {
    has_gps: true,
    point_count: 201,
    stop_count: stops.length,
    photo_pin_count: 3,
    session_pin_count: sessionPins.length,
    distance_m: 6130,
    distance_display: '6.13 km',
    moving_minutes: 29,
    walking_m: 3890,
    walking_display: '3.89 km',
    transit_m: 2240,
    transit_display: '2.24 km',
    max_speed_kmh: 28.4,
    start_time: '12:15',
    end_time: '18:50',
    bounds,
    segments,
    stops,
    session_pins: sessionPins,
    unlocated_places: [],
  };

  if (!compact) {
    out.photo_pins = [
      { lat: 35.7089, lon: 139.7191, time: '12:40', count: 1, favorite_count: 0, place: '早稻田生协食堂' },
      { lat: 35.7063, lon: 139.7071, time: '15:52', count: 2, favorite_count: 1, place: '63 号馆声学实验台' },
      { lat: 35.7128, lon: 139.7046, time: '18:34', count: 1, favorite_count: 0, place: '神田川樱桥' },
    ];
    out.itinerary = [
      { kind: 'stop', ...stops[0] },
      { kind: 'move', mode: 'walking', mode_label: '步行', start_time: '13:05', end_time: '14:30', duration_minutes: 16, distance_m: 1580, distance_display: '1.58 km' },
      { kind: 'stop', ...stops[1] },
      { kind: 'move', mode: 'transit', mode_label: '乘车', start_time: '16:20', end_time: '18:15', duration_minutes: 19, distance_m: 2240, distance_display: '2.24 km' },
      { kind: 'stop', ...stops[2] },
    ];
    const fmtClock = (ep) => {
      const d = new Date(ep * 1000);
      const p = Object.fromEntries(new Intl.DateTimeFormat('zh-CN', {
        timeZone: 'Asia/Tokyo', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
      }).formatToParts(d).map((x) => [x.type, x.value]));
      return `${p.hour}:${p.minute}`;
    };
    out.replay_points = [...walk1, ...transitLeg, ...riverWalk].map((pt, idx) => ({
      lat: pt[0],
      lon: pt[1],
      t: pt[2],
      time: fmtClock(pt[2]),
      speed_kmh: pt[3],
      mode: idx >= walk1.length && idx < walk1.length + transitLeg.length ? 'transit' : 'walking',
    }));
  }
  return out;
}

function buildFixtureFootprintsReview(dateStr, days = 1) {
  const target = dateStr || '2026-11-14';
  const span = days >= 14 ? 14 : (days >= 7 ? 7 : 1);
  const selectedDay = buildFixtureFootprintsSummary(target, false);
  const trails = span > 1 ? [
    {
      date: '2026-11-13',
      label: '11/13',
      weekday: '周五',
      distance_m: 2230,
      distance_display: '2.23 km',
      stop_count: 3,
      points: [
        [35.7062, 139.7068],
        [35.7044, 139.7041],
        [35.7019, 139.7026],
        [35.6996, 139.7034],
      ],
    },
    {
      date: '2026-11-10',
      label: '11/10',
      weekday: '周二',
      distance_m: 11260,
      distance_display: '11.26 km',
      stop_count: 6,
      points: [
        [35.7089, 139.7191],
        [35.7056, 139.7262],
        [35.7022, 139.7348],
        [35.7005, 139.7412],
      ],
    },
    {
      date: '2026-11-09',
      label: '11/09',
      weekday: '周一',
      distance_m: 6560,
      distance_display: '6.56 km',
      stop_count: 3,
      points: [
        [35.7126, 139.7038],
        [35.7178, 139.7065],
        [35.7235, 139.7098],
        [35.7289, 139.7114],
      ],
    },
  ] : [];

  const overlayBounds = span > 1 ? {
    min_lat: 35.6996,
    max_lat: 35.7289,
    min_lon: 139.7019,
    max_lon: 139.7412,
    center_lat: 35.7142,
    center_lon: 139.7215,
  } : selectedDay.bounds;

  return {
    ok: true,
    date: target,
    weekday: '周六',
    today: '2026-11-14',
    is_today: target === '2026-11-14',
    days: span,
    ribbon_14d: buildFixtureRibbon14d(target),
    selected_day: selectedDay,
    overlay: {
      days: span,
      window_start: span >= 14 ? '2026-11-01' : '2026-11-08',
      window_end: '2026-11-14',
      bounds: overlayBounds,
      trails,
      days_with_gps_14d: 10,
      total_distance_14d_m: 48620,
      total_distance_14d_display: '48.62 km',
    },
  };
}

function buildFixtureDailyReview(dateStr) {
  const target = dateStr || '2026-11-14';
  const trackPlan = [
    'sleep', 'sleep', 'sleep', 'rest',
    'place', 'mac_light', 'mac_deep', 'mac_deep',
    'phone', 'mac_deep', 'mac_deep', 'place',
    'mac_light', 'phone', 'place', 'mac_deep',
    'phone', 'future', 'future', 'future',
    'future', 'future', 'future', 'future',
  ];
  const slots = trackPlan.map((track, sl) => {
    const h = (sl + 4) % 24;
    const lbl = `${String(h).padStart(2, '0')}:00`;
    const macMin = track === 'mac_deep' ? 48 : (track === 'mac_light' ? 24 : 0);
    const phoneMin = track === 'phone' ? 32 : 4;
    const place = (sl >= 10 && sl <= 12) ? '西早稻田 63 号馆研究室' : (sl === 14 ? '高田马场步道' : '');
    const parts = [lbl];
    if (track === 'sleep') parts.push('睡眠段');
    if (macMin) parts.push(`Mac Cursor ${macMin}分`);
    if (phoneMin >= 15) parts.push(`手机 YouTube ${phoneMin}分`);
    if (place) parts.push(`在 ${place}`);
    return {
      slot: sl,
      hour_label: lbl,
      track,
      future: track === 'future',
      mac_minutes: macMin,
      mac_app: macMin ? 'Cursor' : '',
      phone_minutes: track === 'future' ? 0 : phoneMin,
      phone_app: phoneMin >= 15 ? 'YouTube' : '',
      place,
      tooltip: parts.join(' · '),
    };
  });

  const s101 = FIXTURE_REVIEW_STATE.sessions[0];
  const unappliedPromises = (s101.analysis.promises || []).filter(
    (p) => !s101.applied_items[p.item_key]?.active,
  );

  const batchKey = `daily_batch_promises:${target}`;
  const journalKey = `daily_save_journal:${target}`;

  const fpSummary = buildFixtureFootprintsSummary(target, true);
  const fpStops = fpSummary.stops || [];
  const s102 = FIXTURE_REVIEW_STATE.sessions[1];
  const segments96 = Array.from({ length: 96 }, (_, q) => {
    const sl = Math.floor(q / 4);
    const base = slots[sl] || slots[0];
    const startMin = q * 15;
    const fmtQ = (m) => {
      const tot = (240 + m) % 1440;
      return `${String(Math.floor(tot / 60)).padStart(2, '0')}:${String(tot % 60).padStart(2, '0')}`;
    };
    const stLbl = fmtQ(startMin);
    const etLbl = fmtQ(startMin + 15);
    let track = base.track;
    if (q >= 0 && q < 23) track = 'sleep';
    else if (q >= 23 && q < 26) track = 'phone';
    else if (q >= 26 && q < 33) track = 'mac_deep';
    else if (q === 33) track = 'transit';
    else if (q >= 34 && q < 36) track = 'place';
    else if (q >= 36 && q < 42) track = 'mac_deep';
    else if (q >= 42 && q < 50) track = 'place';
    else if (q === 50) track = 'transit';
    else if (q >= 51 && q < 57) track = 'mac_light';
    else if (q >= 57 && q < 60) track = 'place';
    else if (q >= 60 && q < 66) track = 'mac_deep';
    else if (q >= 66 && q < 68) track = 'phone';
    const isFut = track === 'future';
    const macM = isFut ? 0 : (track === 'mac_deep' ? 13 : (track === 'mac_light' ? 8 : (track === 'place' && q >= 43 && q <= 46 ? 7 : 0)));
    const phM = isFut ? 0 : (track === 'phone' ? 11 : ((q === 34 || q === 50 || q === 53) ? 6 : 0));
    const plName = (q >= 34 && q < 36 && fpStops[0]) ? fpStops[0].name
      : ((q >= 42 && q < 50 && fpStops[1]) ? fpStops[1].name
        : ((q >= 57 && q < 60 && fpStops[2]) ? fpStops[2].name : ''));
    const tipBits = [`${stLbl}–${etLbl}`];
    if (track === 'sleep') tipBits.push('睡眠 · 按起床活动对齐');
    if (plName) tipBits.push(`在 ${plName}`);
    else if (track === 'transit') tipBits.push('步行 / 乘车移动');
    if (macM > 0) tipBits.push(`Mac Cursor ${macM}m`);
    if (phM > 0) tipBits.push(`手机 ${q < 26 ? 'LINE' : 'YouTube'} ${phM}m`);
    return {
      idx: q,
      start_time: stLbl,
      end_time: etLbl,
      track,
      future: isFut,
      mac_minutes: macM,
      mac_pct: Math.min(100, Math.round((macM / 15) * 100)),
      mac_kind: track === 'mac_deep' ? 'deep_code' : 'general',
      mac_app: macM > 0 ? 'Cursor' : '',
      phone_minutes: phM,
      phone_pct: Math.min(100, Math.round((phM / 15) * 100)),
      phone_app: phM > 0 ? (q < 26 ? 'LINE' : 'YouTube') : '',
      phone_live: false,
      place: plName,
      tooltip: tipBits.join(' · '),
    };
  });

  const dayBlocks = [
    {
      start_time: '00:00', end_time: '08:45', duration_minutes: 525, duration_label: '8h 45m',
      kind: 'sleep', badge: '睡眠', title: '夜间睡眠', sub: '静息 58 bpm',
      carry_prev: '承接前夜 23:30 · 整觉 9.2h',
      companions: [],
    },
    {
      start_time: '09:45', end_time: '10:30', duration_minutes: 45, duration_label: '45m',
      kind: 'phone', badge: '醒来缓冲', title: '醒来缓冲 · LINE / X', sub: '手机 LINE 16m · X 14m',
      companions: [],
    },
    {
      start_time: '10:30', end_time: '12:15', duration_minutes: 105, duration_label: '1h 45m',
      kind: 'mac_deep', badge: '深度创作', title: '桌面深度创作 · Cursor / Ghostty',
      sub: 'Cursor 68m · Ghostty 28m',
      hour_ref: { kind: 'rhythm', id: `${target}@hour:11` },
      hour_ref_label: `${target} 11:00 桌面窗口采样`,
      companions: [],
    },
    {
      start_time: '12:15', end_time: '13:05', duration_minutes: 50, duration_label: '50m',
      kind: 'place', badge: '外出驻留', title: fpStops[0]?.name || '午间外出',
      place_name: fpStops[0]?.name || '',
      sub: '步行 12m · 期间手机 YouTube 14m',
      companions: [],
    },
    {
      start_time: '13:05', end_time: '14:30', duration_minutes: 85, duration_label: '1h 25m',
      kind: 'mac_deep', badge: '深度创作', title: '桌面深度创作 · Cursor / Preview',
      sub: 'Cursor 44m · Preview 26m',
      hour_ref: { kind: 'rhythm', id: `${target}@hour:13` },
      hour_ref_label: `${target} 13:00 桌面窗口采样`,
      companions: [],
    },
    {
      start_time: '14:30', end_time: '16:20', duration_minutes: 110, duration_label: '1h 50m',
      kind: 'place', badge: '外出驻留', title: fpStops[1]?.name || '下午驻留',
      place_name: fpStops[1]?.name || '',
      sub: 'Mac Cursor 28m · 手机 6m',
      companions: [
        { kind: 'event', time: '15:00–16:00', badge: '日程', title: '研究个别讨论', sub: fpStops[1]?.area || '' },
        {
          kind: 'session', time: `${s101.start_time}–${s101.end_time}`, badge: '★ 重点录音',
          title: s101.title, sub: `${s101.duration_minutes}m · 2 项约定`,
          session_id: s101.id, flagged: true,
        },
        { kind: 'talk', time: '16:05', badge: '对话', title: '刚把双通道采样和周三截止时间对完。', sub: '' },
      ],
    },
    {
      start_time: '16:20', end_time: '18:15', duration_minutes: 115, duration_label: '1h 55m',
      kind: 'mac_light', badge: '移动与桌面', title: '乘车折返与桌面资料整理 · Arc / Slack',
      sub: '乘车 2.24 km · Mac Arc 32m · 手机 16m',
      hour_ref: { kind: 'rhythm', id: `${target}@hour:17` },
      hour_ref_label: `${target} 17:00 桌面窗口采样`,
      companions: [],
    },
    {
      start_time: '18:15', end_time: '18:50', duration_minutes: 35, duration_label: '35m',
      kind: 'place', badge: '外出驻留', title: fpStops[2]?.name || '傍晚散步',
      place_name: fpStops[2]?.name || '',
      sub: '步行 2.31 km',
      companions: s102 ? [{
        kind: 'session', time: `${s102.start_time}–${s102.end_time}`, badge: '录音对话',
        title: s102.title, sub: `${s102.duration_minutes}m`,
        session_id: s102.id, flagged: false,
      }] : [],
    },
    {
      start_time: '18:50', end_time: '21:00', duration_minutes: 130, duration_label: '2h 10m',
      kind: 'mac_deep', badge: '深度创作', title: '桌面深度创作 · Cursor / Ghostty',
      sub: 'Cursor 62m · Ghostty 30m · 手机 YouTube 24m',
      hour_ref: { kind: 'rhythm', id: `${target}@hour:19` },
      hour_ref_label: `${target} 19:00 桌面窗口采样`,
      companions: [
        { kind: 'deliverable', time: '19:40', badge: '箱庭上线', title: '复盘模块四维参谋底座与防幻觉门禁', sub: '', deliverable_id: 9 },
        { kind: 'event', time: '20:00–21:30', badge: '日程', title: '整理 48kHz 混响消融脚本', sub: '' },
      ],
    },
  ];

  return {
    ok: true,
    date: target,
    weekday: '周六',
    today: '2026-11-14',
    is_today: target === '2026-11-14',
    cutoff_label: '00:00 – 24:00',
    llm_ready: true,
    ribbon_14d: buildFixtureRibbon14d(target),
    footprints: fpSummary,
    day_notes: [],
    day_blocks: dayBlocks,
    timeline: [
      { time: '14:30', end_time: '16:20', kind: 'place', badge: '足迹', title: '西早稻田 63 号馆研究室', sub: '新宿区' },
      { time: '15:00', end_time: '16:00', kind: 'event', badge: '日程', title: '及川研ゼミ個別相談', sub: '63 号馆' },
      { time: '15:10', end_time: '15:48', kind: 'session', badge: '★ 重点录音', title: '及川研ゼミ・声学基线与采样率核对', sub: '38 分钟 · 西早稻田 63 号馆研究室 · 2 项承诺 · 中间发表定在 11 月 26 日', session_id: 101, flagged: true, review_state: 'ready' },
      { time: '16:05', end_time: '', kind: 'talk', badge: '对话', title: '及川老师今天突然改口说一开始就该上 48kHz 双通道，还好把死线谈到了周三中午前。', sub: '' },
      { time: '18:15', end_time: '18:45', kind: 'place', badge: '足迹', title: '高田马场步道', sub: '新宿区' },
      { time: '18:22', end_time: '18:36', kind: 'session', badge: '录音对话', title: '散步独白 · 复盘模块双栏布局灵感', sub: '14 分钟 · 高田马场步道 · 复盘页右栏要像音栖歌词流一样只高亮锚点句', session_id: 102, flagged: false, review_state: 'pending' },
      { time: '19:40', end_time: '', kind: 'deliverable', badge: '工坊交付', title: '[箱庭] 复盘模块四维参谋底座与防幻觉门禁', sub: 'verified · 28 通过', deliverable_id: 9 },
      { time: '20:00', end_time: '21:30', kind: 'event', badge: '日程', title: '整理 48kHz 混响消融脚本', sub: '' },
    ],
    spectrum: {
      window_start: `${target}T04:00:00+09:00`,
      window_end: '2026-11-15T04:00:00+09:00',
      slots,
      segments: segments96,
      place_spans: fpStops.map((st, idx) => ({
        kind: 'place',
        label: st.name,
        start_time: st.start_time,
        end_time: st.end_time,
        offset_pct: idx === 0 ? 35.1 : (idx === 1 ? 43.8 : 59.4),
        span_pct: idx === 0 ? 3.5 : (idx === 1 ? 7.6 : 2.5),
      })),
      sleep_spans: [
        { start_time: '04:00', end_time: '09:45', minutes: 345, hours: 5.8, source: 'health_aligned', label: '睡眠 · 按起床活动对齐' },
      ],
      places: [
        { id: 1, label: '西早稻田 63 号馆研究室', area: '新宿区', start_time: '14:30', end_time: '16:20' },
        { id: 2, label: '高田马场步道', area: '新宿区', start_time: '18:15', end_time: '18:45' },
      ],
      session_anchors: FIXTURE_REVIEW_STATE.sessions.map((s) => ({
        id: s.id,
        title: s.title,
        start_time: s.start_time,
        end_time: s.end_time,
        offset_pct: s.offset_pct,
        span_pct: s.span_pct,
        flagged: s.flagged,
        session_kind: s.session_kind,
      })),
    },
    kpis: {
      mac_screen: {
        synced: true,
        total_minutes: 288,
        deep_minutes: 240,
        display: '4.0h',
        sub: '总亮屏 288 分钟 · Cursor / 终端为主',
      },
      phone_screen: {
        synced: true,
        minutes: 96,
        display: '96m',
        sub: 'YouTube 44m · X 28m',
      },
      sleep: {
        synced: true,
        any_body_synced: true,
        hours: 6.8,
        steps: 7420,
        resting_hr: 58,
        display: '6.8h',
        sub: '步数 7,420 · 静息 58 bpm',
      },
      conversations: {
        session_count: 2,
        note_count: 0,
        talk_lines: 3,
        display: '2 场',
        sub: '2 件约定待记下',
      },
      personal_spend: {
        expense_jpy: 1680,
        income_jpy: 0,
        other_currencies: {},
        tx_count: 2,
        display: '¥1,680',
        sub: '个人账 2 笔（不含煤炉公司账）',
      },
    },
    reconcile: {
      events: [
        { id: 'ev-1', title: '及川研ゼミ個別相談', start_time: '15:00', end_time: '16:00', all_day: false, location: '63 号馆' },
        { id: 'ev-2', title: '整理 48kHz 混响消融脚本', start_time: '20:00', end_time: '21:30', all_day: false, location: '' },
      ],
      carryovers: [],
      deliverables: [
        { id: 9, project: '箱庭', title: '复盘模块四维参谋底座与防幻觉门禁', state: 'verified', test_passed: 28, test_failed: 0 },
      ],
    },
    finance: {
      items: [
        { id: 301, direction: '支出', amount: 980, currency: 'JPY', amount_text: '-¥980', title: '早稻田生协食堂', category: '餐饮', note: '午饭定食' },
        { id: 302, direction: '支出', amount: 700, currency: 'JPY', amount_text: '-¥700', title: '猿田彦珈琲', category: '咖啡', note: '手冲黑咖' },
      ],
      expense_text: '¥1,680',
      income_text: '',
    },
    sessions: {
      items: FIXTURE_REVIEW_STATE.sessions.map(({ speakers, speaker_stats, chapters, turns, analysis, applied_items, ...summary }) => summary),
      noise_count: FIXTURE_REVIEW_STATE.noiseSessions.length,
    },
    daytalk: {
      total_lines: 3,
      web_lines: 2,
      qq_lines: 1,
      samples: [
        { at: '16:05', where: '对话', text: '及川老师今天突然改口说一开始就该上 48kHz 双通道，还好把死线谈到了周三中午前。' },
        { at: '19:12', where: 'QQ', text: '晚饭后把复盘页的无框透明玻璃骨架理顺。' },
      ],
      journals: [],
    },
    mentor: {
      headline: '主线编码推进扎实（Mac 深度 4.0h），15:10 ゼミ面谈拿下了周三中午前的新节点。',
      body: `今天 15:10 ゼミ面谈新产生 ${unappliedPromises.length} 项约定（周三交 48kHz 混响对比表），午后与傍晚两段手机使用共 96 分钟。`,
      calibration: '先用下方收口胶囊把今日ゼミ约定记下；明天上午优先跑完 48kHz 消融脚本的第一组对照。',
      source: 'llm',
    },
    wrapup_actions: [
      {
        item_key: batchKey,
        label: '把今天录音里答应的 2 件事记下',
        sub: '首项：周三上午前邮件提交 48kHz 混响时间分档对比表',
        payload: { scope: 'daily', on_date: target, item_key: batchKey, kind: 'batch_promises', rows: s101.analysis.promises },
        applied: FIXTURE_REVIEW_STATE.dailyApplied[batchKey] || null,
      },
      {
        item_key: `daily_diary_interview:${target}`,
        label: '聊聊今天，写成日记',
        sub: '围绕今天的重点对话和行程聊几句，把你的想法聊完再写成日记',
        payload: {
          scope: 'daily',
          on_date: target,
          item_key: `daily_diary_interview:${target}`,
          kind: 'diary_interview',
          title: `${target} 日记采访`,
          prompt: `帮我做一下 ${target} 的日记采访。请先围绕今天发生的事问我 2 到 3 个问题，等我回答完再整理成第一人称日记。`,
        },
        applied: null,
      },
    ],
  };
}

function fixtureVoicesPack() {
  const voices = FIXTURE_REVIEW_STATE.voices.map((v) => ({ ...v }))
    .sort((a, b) => (Number(b.pending) - Number(a.pending)) || (b.seconds - a.seconds));
  return { ok: true, voices, pending: voices.filter((v) => v.pending).length, people: [...FIXTURE_REVIEW_STATE.people] };
}

const _fxDay = (d = 0) => new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Tokyo' }).format(new Date(Date.now() + d * 86_400_000));
const FIXTURE_BRIEFS = [
  { id: 903, kind: '早报', on_date: _fxDay(0), title: '今日早报', body: '今日重点：完成及川研发表消融实验对照表，午后留 20 分钟轻休。', clean_body: '今日重点：完成及川研发表消融实验对照表，午后留 20 分钟轻休。', waiting: ['确认投影接口要求'], is_making: false, seen_at: null },
  { id: 901, kind: '周回顾', on_date: _fxDay(-2), title: '本周推进与节律周回顾', body: '本周主线推进稳定，重点完成了声学基线校准与复盘模块重构。\n\n- 周中睡眠略有后移，周末需回补\n- 待结清的双向承诺共 2 项', clean_body: '本周主线推进稳定，重点完成了声学基线校准与复盘模块重构。\n\n- 周中睡眠略有后移，周末需回补\n- 待结清的双向承诺共 2 项', is_making: false, seen_at: null },
  { id: 904, kind: '月报', on_date: _fxDay(0), title: '本月复盘与月报', body: '本月主线按计划推进，周期简报现已在主页直出，读完可直接发反馈。', clean_body: '本月主线按计划推进，周期简报现已在主页直出，读完可直接发反馈。', is_making: false, seen_at: null },
  { id: 902, kind: '自由时间', on_date: _fxDay(-3), title: '自由时间手记：把零散记录串成一天', body: '把一天的屏幕、足迹和对话放回 00:00–24:00 的同一把标尺里看，哪些时间真花在了主线上、哪些只是惯性刷屏，一眼就能分辨。', clean_body: '把一天的屏幕、足迹和对话放回 00:00–24:00 的同一把标尺里看，哪些时间真花在了主线上、哪些只是惯性刷屏，一眼就能分辨。', is_making: true, seen_at: '2026-11-13T22:00:00+09:00', meta_lines: ['归类：自由时间制物'] },
];

export function fixtureCellarSheet({ kind, id, label = '' }) {
  return buildFixtureCellarSheet({ kind, id, label, txs: FIXTURE_CAL_STATE.txs });
}

export function fixtureCreateFinanceRecord(collection, payload) {
  const item = { id: `fix-${Date.now()}`, ...(payload || {}), amount: Number(payload?.amount ?? 0) };
  if (collection === 'transactions') FIXTURE_CAL_STATE.txs.unshift(item);
  window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed', { detail: { collection, id: item.id } }));
  return item;
}

export function fixtureUpdateFinanceRecord(collection, id, payload) {
  const hit = FIXTURE_CAL_STATE.txs.find((t) => String(t.id) === String(id));
  if (hit) Object.assign(hit, payload, { amount: Number(payload?.amount ?? hit.amount) });
  window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed', { detail: { collection, id } }));
  return hit || { id, ...payload };
}

export function fixtureDeleteFinanceRecord(collection, id) {
  FIXTURE_CAL_STATE.txs = FIXTURE_CAL_STATE.txs.filter((t) => String(t.id) !== String(id));
  window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed', { detail: { collection, id } }));
  return { ok: true };
}

export function fixtureSearchCellar(query, kind = 'all') {
  const q = String(query || '').trim().toLowerCase();
  const group = { chat: ['chat_thread'], calendar: ['calendar_event'], life: ['journal', 'life_event'], decision: ['decision', 'project'] }[kind] || [kind];
  const items = FIXTURE_SEARCH_ITEMS.filter((it) => {
    if (kind !== 'all' && !group.includes(it.kind)) return false;
    if (!q) return true;
    return it.title.toLowerCase().includes(q) || it.subtitle.toLowerCase().includes(q);
  });
  return { unavailable: false, items };
}

export function fixtureSanctuaryDetail(idOrSlug) {
  return FIXTURE_SANCTUARY_LIST.find((x) => String(x.id) === String(idOrSlug) || x.slug === idOrSlug) || FIXTURE_SANCTUARY_LIST[0];
}

export function fixtureUndoSchedule(numId) {
  fixtureUndoneScheduleIds.add(numId);
  return { ok: true, item: { id: numId } };
}

export function fixtureDismissWhisper(clean) {
  fixtureDismissedWhisperKeys.add(clean);
  return { ok: true, dismissed_whispers: [...fixtureDismissedWhisperKeys] };
}

export function fixtureDismissThought(numId) {
  fixtureDismissedThoughtIds.add(numId);
  return { ok: true, id: numId, status: 'muted' };
}

export function fixtureCreateCalendarEvent(payload) {
  const rule = payload.repeat?.rule;
  const days = rule && rule !== 'none' ? repeatDates(payload.date, rule, payload.repeat.until) : [];
  if (days.length > 1) {
    const series = { id: `fx-s${Date.now()}`, rule, label: REPEAT_RULES[rule] };
    const made = days.map((d, i) => {
      const shift = isoDiff(d, payload.date);
      return { ...fixtureEvent({ ...payload, date: d, end_date: isoShift(payload.end_date || payload.date, shift) }, `${Date.now()}-${i}`), series };
    });
    FIXTURE_CAL_STATE.events.push(...made);
    return { ok: true, event: { ...made[0], series_count: made.length }, sync_result: 'synced' };
  }
  const ev = fixtureEvent(payload, String(Date.now()));
  FIXTURE_CAL_STATE.events.push(ev);
  return { ok: true, event: ev, sync_result: 'synced' };
}

export function fixtureUpdateCalendarEvent(id, payload) {
  fixtureRejectGoogle(id, payload.scope);
  const cur = FIXTURE_CAL_STATE.events.find((e) => e.id === id);
  if (cur) {
    const clock = fixtureClock(payload);
    const shift = payload.date ? isoDiff(payload.date, cur.date) : 0;
    for (const t of fixtureSeriesTargets(cur, payload.scope)) {
      const idx = FIXTURE_CAL_STATE.events.indexOf(t);
      const date = t.id === id ? (payload.date || t.date) : isoShift(t.date, shift);
      FIXTURE_CAL_STATE.events[idx] = {
        ...t,
        title: String(payload.title || '').trim() || t.title,
        location: String(payload.location ?? ''),
        description: String(payload.description ?? ''),
        date,
        end_date: t.id === id ? (payload.end_date || payload.date || t.date) : date,
        all_day: clock.all_day,
        start_time: clock.start_time,
        end_time: clock.end_time,
      };
    }
    return { ok: true, event: FIXTURE_CAL_STATE.events.find((e) => e.id === id), sync_result: 'synced' };
  }
  throw new Error('找不到那条日程');
}

export function fixtureDeleteCalendarEvent(id, scope = 'one') {
  fixtureRejectGoogle(id, scope);
  const cur = FIXTURE_CAL_STATE.events.find((e) => e.id === id);
  const drop = new Set(fixtureSeriesTargets(cur, scope).map((e) => e.id));
  FIXTURE_CAL_STATE.events = FIXTURE_CAL_STATE.events.filter((e) => !drop.has(e.id));
  return { ok: true, deleted: id, count: drop.size };
}

export function fixtureRequestCaldavToken(rotate = false) {
  if (rotate) FIXTURE_CAL_STATE.token = `hkcal_rotated_${Date.now().toString(36)}`;
  FIXTURE_CAL_STATE.tokenReady = true;
  return {
    ok: true,
    token: FIXTURE_CAL_STATE.token,
    server_host: location.host,
    server_url: `${location.origin}/dav/calendar/`,
    username: 'owner',
  };
}

export function fixtureFetchDayPage(date = '') {
  return {
    frozen: true, date: date || '2026-11-14', version: 1, versions: 1, frozen_at: '2026-11-15T00:12:00+09:00', counts: {},
    page: {
      words: [
        { at: '10:20', text: '今天把论文的实验部分重新理了一遍，比想的顺。' },
        { at: '21:40', text: '有点累，但是这一天过得挺扎实的。\n想把这种感觉记下来。', where: '虹夏书房' },
      ],
      journal: [{ body: '上午理顺了论文的实验部分。\n晚上有点累，但觉得这一天过得扎实。', tags: '聊天' }],
      music: { plays: 42, top: [{ title: 'Nevermore', artist: '理芽', times: 6 }, { title: '星座になれたら', artist: '結束バンド', times: 3 }] },
      photos: { count: 13, places: [{ name: 'Chiyoda', count: 3 }] },
    },
  };
}

export function fixtureFetchReviewSessions(date = '') {
  const d = date || '2026-11-14';
  return {
    ok: true,
    date: d,
    weekday: '周六',
    today: '2026-11-14',
    llm_ready: true,
    ribbon_14d: buildFixtureRibbon14d(d),
    day_notes: [],
    sessions: FIXTURE_REVIEW_STATE.sessions.map(({ speakers, speaker_stats, chapters, turns, analysis, applied_items, ...s }) => ({ ...s, on_date: d })),
    noise_sessions: FIXTURE_REVIEW_STATE.noiseSessions,
    voices_pending: FIXTURE_REVIEW_STATE.voices.filter((v) => v.pending).length,
    people: [...FIXTURE_REVIEW_STATE.people],
  };
}

export function fixtureConfirmReviewVoice(voiceId, payload) {
  const v = FIXTURE_REVIEW_STATE.voices.find((x) => x.id === Number(voiceId));
  if (!v) throw new Error('找不到这个声音');
  const as = String(payload.as || '');
  Object.assign(v, { pending: as === 'pending', suggest: null, person_id: null, mixed: as === 'mixed' });
  if (as === 'self') Object.assign(v, { kind: 'self', name: '我' });
  else if (as === 'noise') Object.assign(v, { kind: 'nonspeech', name: '环境声或广播' });
  else if (as === 'person') {
    let p = payload.person_id ? FIXTURE_REVIEW_STATE.people.find((x) => x.id === Number(payload.person_id)) : null;
    const typed = String(payload.new_person_name || '').trim();
    if (!p && typed) {
      p = FIXTURE_REVIEW_STATE.people.find((x) => x.name === typed);
      if (!p) {
        p = { id: FIXTURE_REVIEW_STATE.people.length + 20, name: typed, relation: '' };
        FIXTURE_REVIEW_STATE.people.push(p);
      }
    }
    if (!p) throw new Error('要选一个人或写个名字');
    Object.assign(v, { kind: 'person', name: p.name, person_id: p.id });
  } else Object.assign(v, { kind: 'unknown', name: as === 'mixed' ? '多人混着说' : '' });
  return { done: { id: v.id, kind: v.kind }, ...fixtureVoicesPack() };
}

export function fixtureFetchReviewSessionDetail(sessionId) {
  const found = FIXTURE_REVIEW_STATE.sessions.find((s) => Number(s.id) === Number(sessionId))
    || FIXTURE_REVIEW_STATE.noiseSessions.find((s) => Number(s.id) === Number(sessionId))
    || FIXTURE_REVIEW_STATE.sessions[0];
  return {
    ok: true,
    session: { turns: [], speakers: [], chapters: [], applied_items: {}, analysis: {}, clean: {}, ...found, llm_ready: true },
    people: [...FIXTURE_REVIEW_STATE.people],
  };
}

export function fixtureBindReviewSpeaker(payload) {
  const found = FIXTURE_REVIEW_STATE.sessions.find((s) => Number(s.id) === Number(payload.session_id)) || FIXTURE_REVIEW_STATE.sessions[0];
  const raw = String(payload.raw_speaker || '');
  const unbind = Boolean(payload.unbind);
  let pid = unbind ? null : (payload.person_id ? Number(payload.person_id) : null);
  let label = unbind ? raw : '我';
  const isSelf = !unbind && Boolean(payload.is_self);
  if (!unbind && !isSelf) {
    if (pid) {
      const p = FIXTURE_REVIEW_STATE.people.find((x) => x.id === pid);
      label = p ? p.name : '对方';
    } else if (payload.new_person_name) {
      pid = FIXTURE_REVIEW_STATE.people.length + 20;
      label = String(payload.new_person_name).trim();
      FIXTURE_REVIEW_STATE.people.push({ id: pid, name: label, relation: String(payload.new_person_relation || '').trim() });
    }
  }
  found.speaker_map[raw] = unbind ? { name: raw, person_id: null, is_self: false, unbound: true } : { name: label, person_id: pid, is_self: isSelf };
  found.speakers = found.speakers.map((sp) => (sp.raw_speaker === raw
    ? { ...sp, speaker_label: label, person_id: pid, is_self: isSelf, ...(unbind ? { trust: 'anon', hint_person_id: null, hint_name: '', unbound: true } : { unbound: false }) }
    : sp));
  found.turns = found.turns.map((t) => (t.raw_speaker === raw ? { ...t, speaker_label: label, person_id: pid, is_self: isSelf } : t));
  if (Array.isArray(found.speaker_stats)) found.speaker_stats = found.speaker_stats.map((st) => (st.raw_speaker === raw ? { ...st, speaker_label: label, person_id: pid, is_self: isSelf } : st));
  if (unbind && found.analysis?.self_speaker === raw) found.analysis = { ...found.analysis, self_speaker: '' };
  return { ok: true, session: { ...found, llm_ready: true }, people: [...FIXTURE_REVIEW_STATE.people] };
}

export function fixtureApplyReviewItem(payload) {
  const itemKey = String(payload.item_key || '');
  const bid = FIXTURE_REVIEW_STATE.nextButlerId++;
  const stateObj = { butler_item_id: bid, status: 'done', active: true, can_undo: true, result: '已入库' };
  FIXTURE_REVIEW_STATE.butlerItems.set(bid, { scope: payload.scope, sessionId: payload.session_id, itemKey });
  if (payload.scope === 'daily') {
    FIXTURE_REVIEW_STATE.dailyApplied[itemKey] = stateObj;
  } else {
    const s = FIXTURE_REVIEW_STATE.sessions.find((x) => Number(x.id) === Number(payload.session_id)) || FIXTURE_REVIEW_STATE.sessions[0];
    s.applied_items[itemKey] = stateObj;
    s.review_state = 'reviewed';
  }
  return { ok: true, item_key: itemKey, butler_item_id: bid, can_undo: true, result: '已入库' };
}

export function fixtureUndoReviewItem(butlerItemId) {
  let nextReviewState = null;
  const rec = FIXTURE_REVIEW_STATE.butlerItems.get(Number(butlerItemId));
  if (rec) {
    if (rec.scope === 'daily') {
      delete FIXTURE_REVIEW_STATE.dailyApplied[rec.itemKey];
    } else {
      const s = FIXTURE_REVIEW_STATE.sessions.find((x) => Number(x.id) === Number(rec.sessionId)) || FIXTURE_REVIEW_STATE.sessions[0];
      delete s.applied_items[rec.itemKey];
      if (!Object.keys(s.applied_items || {}).length) {
        s.review_state = s.analysis_source === 'llm_verified' ? 'ready' : 'pending';
      }
      nextReviewState = s.review_state;
    }
    FIXTURE_REVIEW_STATE.butlerItems.delete(Number(butlerItemId));
  }
  return { ok: true, butler_item_id: Number(butlerItemId), status: 'undone', result: '已撤销', session_review_state: nextReviewState };
}

export function fixtureFetchReviewAudioTrends(days = 30) {
  return {
    ok: true, days: Number(days) || 30, sessions_covered: 2, total_items: 5, sampled_items: 5,
    my_gaps_top: [{ category: '承诺截止时间未说死', count: 2 }, { category: '节奏过快', count: 1 }],
    my_gap_samples: [{ session_id: 101, date: '2026-11-14', category: '承诺截止时间未说死', point: '尽快发给你 → 改成明晚 20:00 前', remedy: '' }],
    expression_habits: [{ session_id: 101, date: '2026-11-14', issue: '背景铺垫偏长', better: '先抛结论再给依据' }],
    ja_corrections: [{ session_id: 101, date: '2026-11-14', original: '確認させていただきます', natural_ja: '確認いたします', hint: '', why: '' }],
    counterparty_patterns: [],
    recent_sessions: [{ session_id: 101, on_date: '2026-11-14', title: '研究讨论与参数核对', item_count: 4 }],
  };
}

export function fixtureFetchReviewBriefs({ kind = '全部', q = '' } = {}) {
  const k = String(kind || '全部');
  const query = String(q || '').trim().toLowerCase();
  const PERIODIC_KINDS = new Set(['早报', '晚间整理', '周回顾', '月报', '年度回顾']);
  const list = FIXTURE_BRIEFS.filter((b) => {
    if (k !== '全部') {
      if (k === '自由时间') {
        if (!b.is_making) return false;
      } else if (k === '周期简报') {
        if (!PERIODIC_KINDS.has(b.kind)) return false;
      } else if (b.kind !== k) {
        return false;
      }
    }
    if (query) {
      const hay = `${b.title} ${b.body} ${b.on_date} ${b.kind}`.toLowerCase();
      if (!hay.includes(query)) return false;
    }
    return true;
  });
  return { ok: true, briefs: list };
}

export function fixtureMarkReviewBriefSeen(id) {
  const b = FIXTURE_BRIEFS.find((x) => Number(x.id) === Number(id));
  if (b) b.seen_at = new Date().toISOString();
  return { ok: true };
}

export {
  FIXTURE_DESK,
  FIXTURE_OBSERVATORY,
  FIXTURE_SANCTUARY_LIST,
  FIXTURE_CURTAIN,
  buildFixtureCompanionPulse,
  buildFixturePanoramicCalendar,
  buildFixtureDailyReview,
  buildFixtureFootprintsReview,
  buildFixtureRhythmReview,
  fixtureVoicesPack,
};
