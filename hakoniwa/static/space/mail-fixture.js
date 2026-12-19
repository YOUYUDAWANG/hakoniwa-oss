// 箱庭邮局 v3 本地夹具数据与筛选匹配（供 ?fixture=1 回归验收与截图使用，不碰真实数据）

export const FIXTURE_ACCOUNT = 'me@example.com';
const FIXTURE_SCHOOL_ACCOUNT = 'me@example.com';
const FIXTURE_QQ_ACCOUNT = 'user@example.com';


function makeLongTimeline(count = 8) {
  const baseTs = Date.parse('2026-11-10T09:00:00+09:00');
  const out = [];
  for (let i = 0; i < count; i += 1) {
    const isOut = i % 2 === 1;
    out.push({
      id: isOut ? `outbox:70${i}` : `long-msg-${i + 1}`,
      ...(isOut ? { outbox_id: 700 + i, status: 'sent', created_by: 'owner:fixture' } : {}),
      direction: isOut ? 'outbound' : 'inbound',
      account: FIXTURE_SCHOOL_ACCOUNT,
      from: isOut ? FIXTURE_SCHOOL_ACCOUNT : '及川研究室 助教 <ta@example.com>',
      from_name: isOut ? '我' : '及川研究室 助教',
      from_addr: isOut ? FIXTURE_SCHOOL_ACCOUNT : 'ta@example.com',
      to: isOut ? 'ta@example.com' : FIXTURE_SCHOOL_ACCOUNT,
      subject: 'Re: 音频降噪实验数据与中期汇报定稿',
      snippet: `第 ${i + 1} 轮往来：确认 SNR 对比表与实验脚本版本`,
      date: new Date(baseTs + i * 6 * 3_600_000).toISOString(),
      body: `第 ${i + 1} 轮确认：\n已更新最新一批实测数据，SNR 对比图表已放进共享目录，请确认下周三汇报终版。`,
      unread: i === count - 1,
      can_reply: true,
      can_modify: true,
      box: 'inbox',
      attachments: i === count - 1 ? [{ name: 'snr_report_v8.pdf', type: 'application/pdf', size: 52400, part_id: '3' }] : [],
      links: [],
      finance_links: { transactions: [], subscriptions: [] },
    });
  }
  return out;
}

function buildInitialFixtureState() {
  const todayIso = new Date(Date.now() - 45 * 60_000).toISOString();
  const yestIso = new Date(Date.now() - 26 * 3_600_000).toISOString();
  const weekIso = new Date(Date.now() - 4 * 86_400_000).toISOString();

  const accounts = [
    { email: FIXTURE_ACCOUNT, label: '主邮箱', display_label: '主', badge_label: '主', color_tag: 'amber', kind: 'gmail', can_send: true, can_modify: true, primary: true },
    { email: FIXTURE_SCHOOL_ACCOUNT, label: '学校邮箱', display_label: '早大', badge_label: '早大', color_tag: 'sky', kind: 'gmail', can_send: true, can_modify: true, primary: false },
    { email: FIXTURE_QQ_ACCOUNT, label: 'QQ 邮箱', display_label: 'QQ', badge_label: 'QQ', color_tag: 'emerald', kind: 'imap', can_send: true, can_modify: true, primary: false },
  ];

  const threads = [
    {
      thread_key: 'th-oikawa',
      id: 'oikawa-1108',
      latest_msg_id: 'oikawa-1108',
      account: FIXTURE_SCHOOL_ACCOUNT,
      account_label: '早大',
      account_color: 'sky',
      can_reply: true,
      can_modify: true,
      from: '干事 佐藤 <sato@example.com>',
      from_name: '干事 佐藤',
      from_addr: 'sato@example.com',
      sender_domain: 'example.com',
      platform_name: '早稻田大学',
      subject: '【及川研】11月19日ゼミ発表順・プロジェクター確認',
      snippet: '周四前确认ゼミ发表题目与投影转接头',
      summary: '及川研 11/19 ゼミ安排',
      action: '周四前确认ゼミ发表题目与投影转接头',
      kind: 'school',
      date: todayIso,
      box: 'inbox',
      lane: 'focus',
      route_rule_id: null,
      reviewed: false,
      message_count: 3,
      unread_count: 1,
      unread: true,
      has_attachments: true,
      has_action: true,
      is_important: true,
      direct: true,
      has_unsubscribe: false,
      one_click_unsubscribe: false,
      snoozed_until: null,
      is_snoozed: false,
      waiting_reply_since: null,
      waiting_reply_due: null,
      waiting_overdue: false,
      timeline: [
        {
          id: 'oikawa-1105',
          direction: 'inbound',
          account: FIXTURE_SCHOOL_ACCOUNT,
          from: '干事 佐藤 <sato@example.com>',
          from_name: '干事 佐藤',
          from_addr: 'sato@example.com',
          to: FIXTURE_SCHOOL_ACCOUNT,
          subject: '【及川研】11月19日ゼミ発表順・プロジェクター確認',
          snippet: '下周发表的同学请先准备题目概要',
          date: weekIso,
          body: '各位同学：\n\n11月19日的发表请提前准备题目概要。\n\n佐藤',
          unread: false,
          can_reply: true,
          can_modify: true,
          attachments: [],
          links: [],
          finance_links: { transactions: [], subscriptions: [] },
        },
        {
          id: 'outbox:880',
          outbox_id: 880,
          direction: 'outbound',
          status: 'sent',
          account: FIXTURE_SCHOOL_ACCOUNT,
          from: FIXTURE_SCHOOL_ACCOUNT,
          from_name: '我',
          from_addr: FIXTURE_SCHOOL_ACCOUNT,
          to: '干事 佐藤 <sato@example.com>',
          subject: 'Re: 【及川研】11月19日ゼミ発表順・プロジェクター確認',
          snippet: '收到，我周三前把最终题目发给你。',
          date: yestIso,
          body: '佐藤さん\n\n收到，我周三前把最终题目发给你。\n\n劉',
          created_by: 'owner:fixture',
          attachments: [],
          links: [],
          finance_links: { transactions: [], subscriptions: [] },
        },
        {
          id: 'oikawa-1108',
          direction: 'inbound',
          account: FIXTURE_SCHOOL_ACCOUNT,
          from: '干事 佐藤 <sato@example.com>',
          from_name: '干事 佐藤',
          from_addr: 'sato@example.com',
          to: FIXTURE_SCHOOL_ACCOUNT,
          subject: '【及川研】11月19日ゼミ発表順・プロジェクター確認',
          snippet: '请于周四前确认发表题目与连接线需求',
          date: todayIso,
          body: '各位同学：\n\n11月19日ゼミの発表順を確認します。投影転接頭が必要な方は木曜までに教えてください。\n\n佐藤',
          unread: true,
          can_reply: true,
          can_modify: true,
          box: 'inbox',
          attachments: [{ name: 'schedule_1119.pdf', type: 'application/pdf', size: 18432, part_id: '2' }],
          links: [],
          finance_links: { transactions: [], subscriptions: [] },
        },
      ],
    },
    {
      thread_key: 'th-long-proj',
      id: 'long-msg-8',
      latest_msg_id: 'long-msg-8',
      account: FIXTURE_SCHOOL_ACCOUNT,
      account_label: '早大',
      account_color: 'sky',
      can_reply: true,
      can_modify: true,
      from: '及川研究室 助教 <ta@example.com>',
      from_name: '及川研究室 助教',
      from_addr: 'ta@example.com',
      sender_domain: 'example.com',
      platform_name: '早稻田大学',
      subject: 'Re: 音频降噪实验数据与中期汇报定稿',
      snippet: '第 8 轮往来：请确认下周三汇报终版',
      summary: '中期汇报终版数据确认',
      action: '确认终版 SNR 图表',
      kind: 'school',
      date: yestIso,
      box: 'inbox',
      lane: 'focus',
      route_rule_id: null,
      reviewed: false,
      message_count: 8,
      unread_count: 0,
      unread: false,
      has_attachments: true,
      has_action: true,
      is_important: false,
      direct: true,
      has_unsubscribe: false,
      one_click_unsubscribe: false,
      snoozed_until: null,
      is_snoozed: false,
      waiting_reply_since: null,
      waiting_reply_due: null,
      waiting_overdue: false,
      timeline: makeLongTimeline(8),
    },
    {
      thread_key: 'th-mercari-1',
      id: 'mercari-sold',
      latest_msg_id: 'mercari-sold',
      account: FIXTURE_ACCOUNT,
      account_label: '主',
      account_color: 'amber',
      can_reply: false,
      can_modify: true,
      from: 'メルカリ <user@example.com>',
      from_name: 'メルカリ',
      from_addr: 'user@example.com',
      sender_domain: 'mercari.jp',
      platform_name: 'メルカリ · 煤炉',
      subject: '商品が売れました「結束バンド 初回限定」',
      snippet: '煤炉商品「結束バンド 初回限定」已以 ¥4,200 售出，请在 24 小时内打包并通过匿名配送发出，发货后系统会自动通知买家并更新物流进度。',
      summary: '煤炉商品「結束バンド 初回限定」已以 ¥4,200 售出，请在 24 小时内打包并通过匿名配送发出，发货后系统会自动通知买家并更新物流进度。',
      action: '',
      kind: 'shipping',
      date: todayIso,
      box: 'inbox',
      lane: 'bundle',
      route_rule_id: null,
      reviewed: false,
      message_count: 1,
      unread_count: 1,
      unread: true,
      has_attachments: false,
      has_action: false,
      is_important: false,
      direct: false,
      has_unsubscribe: true,
      one_click_unsubscribe: true,
      snoozed_until: null,
      is_snoozed: false,
      waiting_reply_since: null,
      waiting_reply_due: null,
      waiting_overdue: false,
      timeline: [{
        id: 'mercari-sold',
        direction: 'inbound',
        account: FIXTURE_ACCOUNT,
        from: 'メルカリ <user@example.com>',
        from_name: 'メルカリ',
        from_addr: 'user@example.com',
        to: FIXTURE_ACCOUNT,
        subject: '商品が売れました「結束バンド 初回限定」',
        date: todayIso,
        body: '出品した商品が購入されました。\n商品名：結束バンド 初回限定\n金額：¥4,200\n発送の準備をお願いします。',
        html: `\n          <div style="width: 1040px; background: #ffffff; color: #222222; padding: 36px; border-radius: 20px;">\n            <h3 style="margin: 0 0 16px; font-size: 28px;">商品が購入されました</h3>\n            <p style="margin: 0 0 20px;">出品した商品が購入されました。発送の準備をお願いします。</p>\n            <table width="968" style="width: 968px;">\n              <tr><td><strong>商品名</strong></td><td>結束バンド 初回限定</td></tr>\n              <tr><td><strong>商品代金</strong></td><td>¥4,200</td></tr>\n            </table>\n            <div style="margin-top: 24px; width: 968px; padding: 18px; border-radius: 999px; background: #a8cdd6; text-align: center; font-weight: 700;">アプリで確認する</div>\n          </div>\n        `,
        unread: true,
        can_reply: false,
        can_modify: true,
        box: 'inbox',
        list_unsubscribe: 'https://mercari.jp/unsub',
        list_unsubscribe_post: true,
        attachments: [],
        links: [],
        finance_links: { transactions: [], subscriptions: [] },
      }],
    },
    {
      thread_key: 'th-mercari-2',
      id: 'mercari-like',
      latest_msg_id: 'mercari-like',
      account: FIXTURE_ACCOUNT,
      account_label: '主',
      account_color: 'amber',
      can_reply: false,
      can_modify: true,
      from: 'メルカリ <user@example.com>',
      from_name: 'メルカリ',
      from_addr: 'user@example.com',
      sender_domain: 'mercari.jp',
      platform_name: 'メルカリ · 煤炉',
      subject: '【メルカリ】いいね！した商品が値下げされました',
      snippet: 'お気に入り商品が 10% OFF になりました',
      summary: '煤炉降价促销自动推送',
      action: '',
      kind: 'notice',
      date: yestIso,
      box: 'inbox',
      lane: 'bundle',
      route_rule_id: null,
      reviewed: false,
      message_count: 1,
      unread_count: 0,
      unread: false,
      has_attachments: false,
      has_action: false,
      is_important: false,
      direct: false,
      has_unsubscribe: true,
      one_click_unsubscribe: true,
      snoozed_until: null,
      is_snoozed: false,
      waiting_reply_since: null,
      waiting_reply_due: null,
      waiting_overdue: false,
      timeline: [{
        id: 'mercari-like',
        direction: 'inbound',
        account: FIXTURE_ACCOUNT,
        from: 'メルカリ <user@example.com>',
        from_name: 'メルカリ',
        from_addr: 'user@example.com',
        to: FIXTURE_ACCOUNT,
        subject: '【メルカリ】いいね！した商品が値下げされました',
        date: yestIso,
        body: 'いいね！した商品が値下げされました。今すぐチェック！',
        unread: false,
        can_reply: false,
        can_modify: true,
        box: 'inbox',
        attachments: [],
        links: [],
        finance_links: { transactions: [], subscriptions: [] },
      }],
    },
    {
      thread_key: 'th-paypay-1',
      id: 'paypay-notice',
      latest_msg_id: 'paypay-notice',
      account: FIXTURE_QQ_ACCOUNT,
      account_label: 'QQ',
      account_color: 'emerald',
      can_reply: false,
      can_modify: true,
      from: 'Yahoo!フリマ <user@example.com>',
      from_name: 'Yahoo!フリマ',
      from_addr: 'user@example.com',
      sender_domain: 'mail.yahoo.co.jp',
      platform_name: 'Yahoo! / 佩佩フリマ',
      subject: '【PayPayフリマ】クーポン配布のお知らせ',
      snippet: '今週末限定 5% OFF クーポンが届きました',
      summary: '佩佩优惠券自动推送',
      action: '',
      kind: 'notice',
      date: todayIso,
      box: 'inbox',
      lane: 'bundle',
      route_rule_id: null,
      reviewed: false,
      message_count: 1,
      unread_count: 1,
      unread: true,
      has_attachments: false,
      has_action: false,
      is_important: false,
      direct: false,
      has_unsubscribe: true,
      one_click_unsubscribe: false,
      snoozed_until: null,
      is_snoozed: false,
      waiting_reply_since: null,
      waiting_reply_due: null,
      waiting_overdue: false,
      timeline: [{
        id: 'paypay-notice',
        direction: 'inbound',
        account: FIXTURE_QQ_ACCOUNT,
        from: 'Yahoo!フリマ <user@example.com>',
        from_name: 'Yahoo!フリマ',
        from_addr: 'user@example.com',
        to: FIXTURE_QQ_ACCOUNT,
        subject: '【PayPayフリマ】クーポン配布のお知らせ',
        date: todayIso,
        body: '今週末限定クーポンが届きました。',
        unread: true,
        can_reply: false,
        can_modify: true,
        box: 'inbox',
        attachments: [],
        links: [],
        finance_links: { transactions: [], subscriptions: [] },
      }],
    },
    {
      thread_key: 'th-apple',
      id: 'apple-receipt',
      latest_msg_id: 'apple-receipt',
      account: FIXTURE_ACCOUNT,
      account_label: '主',
      account_color: 'amber',
      can_reply: false,
      can_modify: true,
      from: 'Apple <user@example.com>',
      from_name: 'Apple',
      from_addr: 'user@example.com',
      sender_domain: 'email.apple.com',
      platform_name: 'Apple 收据与订阅',
      subject: 'Your receipt from Apple.',
      snippet: 'iCloud+ ¥450',
      summary: 'iCloud+ 月费扣款',
      action: '',
      kind: 'receipt',
      date: weekIso,
      box: 'inbox',
      lane: 'bundle',
      route_rule_id: null,
      reviewed: false,
      message_count: 1,
      unread_count: 0,
      unread: false,
      has_attachments: false,
      has_action: false,
      is_important: false,
      direct: false,
      has_unsubscribe: false,
      one_click_unsubscribe: false,
      snoozed_until: null,
      is_snoozed: false,
      waiting_reply_since: null,
      waiting_reply_due: null,
      waiting_overdue: false,
      timeline: [{
        id: 'apple-receipt',
        direction: 'inbound',
        account: FIXTURE_ACCOUNT,
        from: 'Apple <user@example.com>',
        from_name: 'Apple',
        from_addr: 'user@example.com',
        to: FIXTURE_ACCOUNT,
        subject: 'Your receipt from Apple.',
        date: weekIso,
        body: 'Thank you for your purchase.\niCloud+ with 50GB storage\n¥450',
        html: '<div><h2>Apple Invoice</h2><table><tr><td><strong>Plan</strong></td><td>iCloud+ with 50GB storage</td></tr><tr><td><strong>Total</strong></td><td>¥450</td></tr></table></div>',
        unread: false,
        can_reply: false,
        can_modify: true,
        box: 'inbox',
        attachments: [],
        links: [],
        finance_links: { transactions: [], subscriptions: [] },
      }],
    },
  ];

  const outbox = {
    pending: [{
      id: 901,
      account: FIXTURE_SCHOOL_ACCOUNT,
      subject: 'Re: 【及川研】発表題目確認',
      to: ['"干事 佐藤" <sato@example.com>'],
      cc: [],
      body: '佐藤さん\n\n発表題目は「音声信号の雑音除去」でお願いします。HDMI 変換器を持参します。\n\n劉',
      created_by: 'butler:',
      created_at: yestIso,
      why: '回干事确认发表题目',
      status: 'pending',
    }],
    recent: [],
  };

  const state = {
    accounts,
    threads,
    outbox,
    senderRoutes: [],
    attentionRules: [
      { id: 1, kind: 'mute', scope: 'mail', sender_domain: 'github.com', keyword: 'workflow', note: 'GitHub Actions 自动通知静音', active: true },
      { id: 2, kind: 'allow', scope: 'mail', sender_domain: 'example.com', keyword: '', note: '早稻田大学教务与研究室来信强制放行', active: true },
    ],
    trustedImages: [],
    nextRouteId: 10,
    getStats() {
      return {
        focus_threads: this.threads.filter((t) => t.box === 'inbox' && t.lane === 'focus').length,
        bundle_threads: this.threads.filter((t) => t.box === 'inbox' && t.lane === 'bundle').length,
        archived_noise_threads: this.threads.filter((t) => t.box !== 'trash' && t.lane === 'archive').length,
      };
    },
    applyRoute(payload) {
      const mv = String(payload.match_value || '').toLowerCase();
      let existing = this.senderRoutes.find((r) => r.match_type === payload.match_type && r.match_value === mv);
      if (existing) {
        existing.route = payload.route;
        existing.allow_urgent = Boolean(payload.allow_urgent);
        existing.display_name = payload.display_name || existing.display_name;
      } else {
        existing = {
          id: this.nextRouteId++,
          match_type: payload.match_type || 'domain',
          match_value: mv,
          display_name: payload.display_name || mv,
          route: payload.route,
          allow_urgent: Boolean(payload.allow_urgent),
          hit_count: 0,
        };
        this.senderRoutes.unshift(existing);
      }
      let kept = 0; let bundled = 0; let archived = 0;
      for (const t of this.threads) {
        if (t.box === 'trash') continue;
        const hit = (payload.match_type === 'sender' && t.from_addr === mv)
          || (payload.match_type !== 'sender' && (t.sender_domain === mv || t.sender_domain.endsWith(`.${mv}`)));
        if (!hit) continue;
        t.route_rule_id = existing.id;
        if (payload.route === 'focus') { t.lane = 'focus'; kept += 1; }
        else if (payload.allow_urgent && t.has_action) { t.lane = 'focus'; kept += 1; }
        else if (payload.route === 'archive') { t.lane = 'archive'; t.unread = false; t.unread_count = 0; archived += 1; }
        else { t.lane = 'bundle'; bundled += 1; }
      }
      existing.hit_count = kept + bundled + archived;
      return { ok: true, rule: existing, kept_focus: kept, moved_bundle: bundled, archived_noise: archived, affected: kept + bundled + archived };
    },
    updateRoute(id, nextRoute) {
      const hit = this.senderRoutes.find((r) => r.id === id);
      if (hit) this.applyRoute({ ...hit, route: nextRoute });
    },
    deleteRoute(id) {
      this.senderRoutes = this.senderRoutes.filter((r) => r.id !== id);
      for (const t of this.threads) {
        if (t.route_rule_id === id) {
          t.route_rule_id = null;
          t.lane = ['mercari.jp', 'mail.yahoo.co.jp', 'email.apple.com'].includes(t.sender_domain) ? 'bundle' : 'focus';
        }
      }
    },
    deleteAttention(id) {
      this.attentionRules = this.attentionRules.filter((r) => r.id !== id);
    },
    removeImageTrust(k) {
      this.trustedImages = this.trustedImages.filter((x) => x.sender_key !== k);
    },
    runSweep(mode, dryRun) {
      if (mode === 'read_noise') {
        const cands = this.threads.filter((t) => t.box === 'inbox' && t.lane === 'bundle' && !t.unread && !t.has_action);
        if (!dryRun) {
          for (const t of cands) t.lane = 'archive';
        }
        return { ok: true, mode, dry_run: dryRun, affected: cands.length, platforms: cands.map((c) => ({ domain: c.sender_domain, display_name: c.platform_name, count: 1 })) };
      }
      const map = new Map();
      for (const t of this.threads) {
        if (t.box !== 'inbox' || t.lane !== 'bundle') continue;
        if (this.senderRoutes.some((r) => r.match_value === t.sender_domain)) continue;
        map.set(t.sender_domain, (map.get(t.sender_domain) || 0) + 1);
      }
      const platforms = [...map.entries()].map(([domain, thread_count]) => ({ domain, display_name: domain, thread_count }));
      let archived = 0;
      if (!dryRun) {
        for (const p of platforms) {
          archived += this.applyRoute({ match_type: 'domain', match_value: p.domain, route: 'archive', allow_urgent: false }).archived_noise;
        }
      } else {
        archived = platforms.reduce((a, p) => a + p.thread_count, 0);
      }
      return { ok: true, mode, dry_run: dryRun, platforms, rules_count: platforms.length, archived_noise: archived, kept_focus: 0 };
    },
  };
  return state;
}

export const FIXTURE = buildInitialFixtureState();

export function fixtureMatchesTab(t, tab, q, { unreadOnly = false, hasAttachment = false, domain = '' } = {}) {
  if (t.box === 'trash') return false;
  if (unreadOnly && !t.unread) return false;
  if (hasAttachment && !t.has_attachments) return false;
  if (domain && t.sender_domain !== domain) return false;
  if (q) {
    const hay = `${t.subject} ${t.from_name} ${t.from} ${t.snippet} ${(t.timeline || []).map((x) => x.body || '').join(' ')}`.toLowerCase();
    return hay.includes(String(q).toLowerCase());
  }
  const snoozed = Boolean(t.snoozed_until && new Date(t.snoozed_until).getTime() > Date.now());
  if (tab === 'snoozed') return snoozed;
  if (tab === 'waiting') return Boolean(t.waiting_reply_since);
  if (tab === 'finance') return ['receipt', 'order', 'shipping', 'bill'].includes(t.kind);
  if (tab === 'school') return ['school', 'deadline', 'appointment'].includes(t.kind);
  if (tab === 'archived_noise') return t.lane === 'archive';
  if (t.box !== 'inbox' || snoozed) return false;
  if (tab === 'unread') return t.unread === true && t.lane !== 'archive';
  if (tab === 'bundle') return t.lane === 'bundle';
  if (tab === 'todo' || tab === 'focus') {
    return t.lane === 'focus' && Boolean(t.has_action || t.is_important || (t.unread_count > 0 && t.direct) || t.route_rule_id);
  }
  return true;
}

