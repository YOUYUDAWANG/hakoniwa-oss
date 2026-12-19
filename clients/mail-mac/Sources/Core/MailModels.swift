import Foundation

// MARK: - Navigation Tabs

enum MailTab: String, CaseIterable, Identifiable, Codable, Sendable {
    // 核心视图
    case todo
    case unread
    case flagged
    case waiting
    case snoozed
    // 智能与文件夹
    case bundle
    case finance
    case school
    case archivedNoise = "archived_noise"
    case sent
    case spam
    case trash
    case all
    // 发件箱 / 草稿箱（本地虚拟入口，走 /api/mailbox/outbox）
    case outbox

    var id: String { rawValue }

    static let coreTabs: [MailTab] = [.todo, .unread, .flagged, .waiting, .snoozed]
    static let smartTabs: [MailTab] = [.bundle, .finance, .school, .archivedNoise, .sent, .spam, .trash, .all]

    /// 侧栏重构分组：高频核心直达 + 轻盈可折叠二级分组
    static let primarySidebarTabs: [MailTab] = [.todo, .unread, .flagged, .all, .outbox]
    static let trackingSidebarTabs: [MailTab] = [.waiting, .snoozed]
    static let folderSidebarTabs: [MailTab] = [.finance, .school, .bundle, .archivedNoise, .sent, .spam, .trash]

    var label: String {
        switch self {
        case .todo: return "值得看"
        case .unread: return "未读"
        case .flagged: return "旗标"
        case .waiting: return "等回复"
        case .snoozed: return "已延后"
        case .bundle: return "自动聚合"
        case .finance: return "账单物流"
        case .school: return "学校日程"
        case .archivedNoise: return "分流存档"
        case .sent: return "已发送"
        case .spam: return "垃圾箱"
        case .trash: return "废纸篓"
        case .all: return "全部收件"
        case .outbox: return "发件箱与草稿"
        }
    }

    var systemImage: String {
        switch self {
        case .todo: return "tray.fill"
        case .unread: return "envelope.badge"
        case .flagged: return "flag"
        case .waiting: return "clock.arrow.circlepath"
        case .snoozed: return "moon.zzz"
        case .bundle: return "square.stack.3d.up"
        case .finance: return "creditcard"
        case .school: return "graduationcap"
        case .archivedNoise: return "archivebox"
        case .sent: return "paperplane"
        case .spam: return "exclamationmark.shield"
        case .trash: return "trash"
        case .all: return "tray.2"
        case .outbox: return "doc.text"
        }
    }

    var isThreadTab: Bool { self != .outbox }

    var emptyHint: String {
        switch self {
        case .todo: return "当下没有需要你操心的重点来信"
        case .unread: return "所有收件箱邮件均已读完"
        case .flagged: return "尚未给任何邮件添加旗标，按 ⇧⌘L 或右键邮件即可标记"
        case .waiting: return "没有正在等待对方回复的邮件"
        case .snoozed: return "没有已延后待提醒的邮件"
        case .bundle: return "自动聚合里暂无平台通知"
        case .finance: return "近期没有账单、扣费或物流邮件"
        case .school: return "近期没有学校或日程相关邮件"
        case .archivedNoise: return "分流存档里目前为空"
        case .sent: return "尚未同步到已发送邮件"
        case .spam: return "垃圾箱很干净"
        case .trash: return "废纸篓为空"
        case .all: return "当前范围内暂无收件"
        case .outbox: return "发件箱与草稿箱为空"
        }
    }
}

// MARK: - Account & Sync

enum MailAccountColor: String, CaseIterable, Identifiable, Codable, Sendable {
    case amber, sky, emerald, violet, rose, teal

    var id: String { rawValue }

    var label: String {
        switch self {
        case .amber: return "琥珀"
        case .sky: return "晴空"
        case .emerald: return "松翠"
        case .violet: return "暮紫"
        case .rose: return "茜红"
        case .teal: return "青黛"
        }
    }

    init(rawOrDefault raw: String?) {
        if let raw, let matched = MailAccountColor(rawValue: raw.lowercased()) {
            self = matched
        } else {
            self = .amber
        }
    }
}

struct MailAccount: Codable, Identifiable, Hashable, Sendable {
    var id: String { email.lowercased() }
    let email: String
    let kind: String
    let label: String
    let displayLabel: String
    let badgeLabel: String
    let colorTag: String
    let canSend: Bool
    let canModify: Bool
    let needsReauth: Bool
    let primary: Bool
    var unreadCount: Int
    let lastSync: String?
    let lastError: String?
    let provider: String?

    enum CodingKeys: String, CodingKey {
        case email, kind, label, primary, provider
        case displayLabel = "display_label"
        case badgeLabel = "badge_label"
        case colorTag = "color_tag"
        case canSend = "can_send"
        case canModify = "can_modify"
        case needsReauth = "needs_reauth"
        case unreadCount = "unread_count"
        case lastSync = "last_sync"
        case lastError = "last_error"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        email = try c.decodeIfPresent(String.self, forKey: .email) ?? ""
        kind = try c.decodeIfPresent(String.self, forKey: .kind) ?? "gmail"
        label = try c.decodeIfPresent(String.self, forKey: .label) ?? "邮箱"
        displayLabel = try c.decodeIfPresent(String.self, forKey: .displayLabel) ?? ""
        badgeLabel = try c.decodeIfPresent(String.self, forKey: .badgeLabel) ?? (displayLabel.isEmpty ? email : displayLabel)
        colorTag = try c.decodeIfPresent(String.self, forKey: .colorTag) ?? "amber"
        canSend = try c.decodeIfPresent(Bool.self, forKey: .canSend) ?? false
        canModify = try c.decodeIfPresent(Bool.self, forKey: .canModify) ?? false
        needsReauth = try c.decodeIfPresent(Bool.self, forKey: .needsReauth) ?? false
        primary = try c.decodeIfPresent(Bool.self, forKey: .primary) ?? false
        unreadCount = try c.decodeIfPresent(Int.self, forKey: .unreadCount) ?? 0
        lastSync = try c.decodeIfPresent(String.self, forKey: .lastSync)
        lastError = try c.decodeIfPresent(String.self, forKey: .lastError)
        provider = try c.decodeIfPresent(String.self, forKey: .provider)
    }

    init(
        email: String,
        kind: String = "gmail",
        label: String = "Gmail",
        displayLabel: String = "",
        badgeLabel: String = "",
        colorTag: String = "amber",
        canSend: Bool = true,
        canModify: Bool = true,
        needsReauth: Bool = false,
        primary: Bool = false,
        unreadCount: Int = 0,
        lastSync: String? = nil,
        lastError: String? = nil,
        provider: String? = nil
    ) {
        self.email = email
        self.kind = kind
        self.label = label
        self.displayLabel = displayLabel
        self.badgeLabel = badgeLabel.isEmpty ? (displayLabel.isEmpty ? email : displayLabel) : badgeLabel
        self.colorTag = colorTag
        self.canSend = canSend
        self.canModify = canModify
        self.needsReauth = needsReauth
        self.primary = primary
        self.unreadCount = unreadCount
        self.lastSync = lastSync
        self.lastError = lastError
        self.provider = provider
    }

    var shortName: String {
        if !displayLabel.isEmpty { return displayLabel }
        if !badgeLabel.isEmpty { return badgeLabel }
        return email.split(separator: "@").first.map(String.init) ?? email
    }
}

struct MailSyncErrorItem: Codable, Hashable, Sendable {
    let email: String
    let error: String
}

struct MailSyncState: Codable, Hashable, Sendable {
    let total: Int
    let oldestSync: String?
    let needsReauth: [String]
    let never: [String]
    let errors: [MailSyncErrorItem]
    let checkedAt: String?

    enum CodingKeys: String, CodingKey {
        case total, never, errors
        case oldestSync = "oldest_sync"
        case needsReauth = "needs_reauth"
        case checkedAt = "checked_at"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        total = try c.decodeIfPresent(Int.self, forKey: .total) ?? 0
        oldestSync = try c.decodeIfPresent(String.self, forKey: .oldestSync)
        needsReauth = try c.decodeIfPresent([String].self, forKey: .needsReauth) ?? []
        never = try c.decodeIfPresent([String].self, forKey: .never) ?? []
        errors = try c.decodeIfPresent([MailSyncErrorItem].self, forKey: .errors) ?? []
        checkedAt = try c.decodeIfPresent(String.self, forKey: .checkedAt)
    }

    static let empty = MailSyncState(total: 0, oldestSync: nil, needsReauth: [], never: [], errors: [], checkedAt: nil)

    init(total: Int, oldestSync: String?, needsReauth: [String], never: [String], errors: [MailSyncErrorItem], checkedAt: String?) {
        self.total = total
        self.oldestSync = oldestSync
        self.needsReauth = needsReauth
        self.never = never
        self.errors = errors
        self.checkedAt = checkedAt
    }

    var hasIssues: Bool { !needsReauth.isEmpty || !errors.isEmpty }
}

struct MailRefreshResult: Codable, Hashable, Sendable {
    let ran: Bool
    let busy: Bool
    let newCount: Int

    enum CodingKeys: String, CodingKey {
        case ran, busy
        case newCount = "new"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ran = try c.decodeIfPresent(Bool.self, forKey: .ran) ?? false
        busy = try c.decodeIfPresent(Bool.self, forKey: .busy) ?? false
        newCount = try c.decodeIfPresent(Int.self, forKey: .newCount) ?? 0
    }
}

struct MailTabCounts: Codable, Hashable, Sendable {
    var todo: Int = 0
    var focus: Int = 0
    var unread: Int = 0
    var flagged: Int = 0
    var waiting: Int = 0
    var snoozed: Int = 0
    var bundle: Int = 0
    var bundlePlatforms: Int = 0
    var finance: Int = 0
    var school: Int = 0
    var archivedNoise: Int = 0
    var sent: Int = 0
    var spam: Int = 0
    var trash: Int = 0
    var all: Int = 0
    var pendingOutbox: Int = 0
    var shieldRules: Int = 0

    enum CodingKeys: String, CodingKey {
        case todo, focus, unread, waiting, snoozed, bundle, finance, school, sent, spam, trash, all
        case bundlePlatforms = "bundle_platforms"
        case archivedNoise = "archived_noise"
        case pendingOutbox = "pending_outbox"
        case shieldRules = "shield_rules"
    }

    init() {}

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        todo = try c.decodeIfPresent(Int.self, forKey: .todo) ?? 0
        focus = try c.decodeIfPresent(Int.self, forKey: .focus) ?? todo
        unread = try c.decodeIfPresent(Int.self, forKey: .unread) ?? 0
        flagged = 0
        waiting = try c.decodeIfPresent(Int.self, forKey: .waiting) ?? 0
        snoozed = try c.decodeIfPresent(Int.self, forKey: .snoozed) ?? 0
        bundle = try c.decodeIfPresent(Int.self, forKey: .bundle) ?? 0
        bundlePlatforms = try c.decodeIfPresent(Int.self, forKey: .bundlePlatforms) ?? 0
        finance = try c.decodeIfPresent(Int.self, forKey: .finance) ?? 0
        school = try c.decodeIfPresent(Int.self, forKey: .school) ?? 0
        archivedNoise = try c.decodeIfPresent(Int.self, forKey: .archivedNoise) ?? 0
        sent = try c.decodeIfPresent(Int.self, forKey: .sent) ?? 0
        spam = try c.decodeIfPresent(Int.self, forKey: .spam) ?? 0
        trash = try c.decodeIfPresent(Int.self, forKey: .trash) ?? 0
        all = try c.decodeIfPresent(Int.self, forKey: .all) ?? 0
        pendingOutbox = try c.decodeIfPresent(Int.self, forKey: .pendingOutbox) ?? 0
        shieldRules = try c.decodeIfPresent(Int.self, forKey: .shieldRules) ?? 0
    }

    func count(for tab: MailTab) -> Int {
        switch tab {
        case .todo: return todo
        case .unread: return unread
        case .flagged: return flagged
        case .waiting: return waiting
        case .snoozed: return snoozed
        case .bundle: return bundle
        case .finance: return finance
        case .school: return school
        case .archivedNoise: return archivedNoise
        case .sent: return sent
        case .spam: return spam
        case .trash: return trash
        case .all: return all
        case .outbox: return pendingOutbox
        }
    }
}

struct MailMarkAllReadResponse: Codable, Sendable {
    let ok: Bool
    let tab: String
    let account: String
    let affectedMessages: Int
    let affectedThreads: Int
    let remoteSynced: Int

    enum CodingKeys: String, CodingKey {
        case ok, tab, account
        case affectedMessages = "affected_messages"
        case affectedThreads = "affected_threads"
        case remoteSynced = "remote_synced"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ok = try c.decodeIfPresent(Bool.self, forKey: .ok) ?? true
        tab = try c.decodeIfPresent(String.self, forKey: .tab) ?? "all"
        account = try c.decodeIfPresent(String.self, forKey: .account) ?? "all"
        affectedMessages = try c.decodeIfPresent(Int.self, forKey: .affectedMessages) ?? 0
        affectedThreads = try c.decodeIfPresent(Int.self, forKey: .affectedThreads) ?? 0
        remoteSynced = try c.decodeIfPresent(Int.self, forKey: .remoteSynced) ?? 0
    }
}

// MARK: - Finance Links

struct MailFinanceTransaction: Codable, Hashable, Sendable {
    let amount: Double?
    let currency: String?
    let voided: Bool?
}

struct MailFinanceSubscription: Codable, Hashable, Sendable {
    let name: String?
    let subKey: String?

    enum CodingKeys: String, CodingKey {
        case name
        case subKey = "sub_key"
    }
}

struct MailFinanceLinks: Codable, Hashable, Sendable {
    let transactions: [MailFinanceTransaction]
    let subscriptions: [MailFinanceSubscription]

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        transactions = try c.decodeIfPresent([MailFinanceTransaction].self, forKey: .transactions) ?? []
        subscriptions = try c.decodeIfPresent([MailFinanceSubscription].self, forKey: .subscriptions) ?? []
    }

    init(transactions: [MailFinanceTransaction] = [], subscriptions: [MailFinanceSubscription] = []) {
        self.transactions = transactions
        self.subscriptions = subscriptions
    }

    var badgeText: String? {
        if let tx = transactions.first, tx.voided != true, let amt = tx.amount {
            let cur = (tx.currency ?? "JPY").uppercased()
            if cur == "JPY" {
                let f = NumberFormatter()
                f.numberStyle = .decimal
                f.maximumFractionDigits = 0
                let str = f.string(from: NSNumber(value: amt.rounded())) ?? "\(Int(amt.rounded()))"
                return "已记账 ¥\(str)"
            }
            return "已记账 \(String(format: "%.2f", amt)) \(cur)"
        }
        if !subscriptions.isEmpty {
            return "已核对固定消费"
        }
        return nil
    }
}

// MARK: - Thread Summary & Bundle Cluster

struct MailThreadSection: Identifiable, Hashable, Sendable {
    let id: String
    let label: String
    let items: [MailThreadSummary]

    static func group(_ threads: [MailThreadSummary], now: Date = Date()) -> [MailThreadSection] {
        var result: [MailThreadSection] = []
        for t in threads {
            let lbl = MailDateFormatter.timeGroup(date: t.parsedDate, now: now)
            if let last = result.last, last.label == lbl {
                var items = last.items
                items.append(t)
                result[result.count - 1] = MailThreadSection(id: lbl, label: lbl, items: items)
            } else {
                result.append(MailThreadSection(id: lbl, label: lbl, items: [t]))
            }
        }
        return result
    }
}

struct MailThreadSummary: Codable, Identifiable, Hashable, Sendable {
    var id: String { "\(account.lowercased())::\(threadKey)" }
    let threadKey: String
    let messageID: String
    let latestMsgID: String
    let account: String
    let accountLabel: String
    let accountColor: String
    let canReply: Bool
    let canModify: Bool
    let from: String
    let fromName: String
    let fromAddr: String
    let senderDomain: String
    let platformName: String
    let subject: String
    let snippet: String
    let summary: String
    let action: String
    let kind: String
    let date: String?
    let box: String
    let lane: String
    let routeRuleID: Int?
    let reviewed: Bool
    let messageCount: Int
    var unreadCount: Int
    var unread: Bool?
    let hasAttachments: Bool
    let hasAction: Bool
    let isImportant: Bool
    let direct: Bool
    let hasUnsubscribe: Bool
    let oneClickUnsubscribe: Bool
    let snoozedUntil: String?
    let isSnoozed: Bool
    let waitingReplySince: String?
    let waitingReplyDue: String?
    let waitingOverdue: Bool
    let financeLinks: MailFinanceLinks
    let remoteHit: Bool

    // 预解析日期与展示字段（零重复 ISO8601 解析，同时支持跨午夜动态刷新相对分组）
    let parsedDate: Date?
    let parsedSnoozeDate: Date?
    let cachedListTime: String
    let cachedTimeGroup: String
    let cachedDisplaySnippet: String
    let cachedWaitingBadge: String?
    let cachedSnoozeShortTime: String?

    enum CodingKeys: String, CodingKey {
        case account, from, subject, snippet, summary, action, kind, date, box, lane, reviewed, unread, direct
        case threadKey = "thread_key"
        case messageID = "id"
        case latestMsgID = "latest_msg_id"
        case accountLabel = "account_label"
        case accountColor = "account_color"
        case canReply = "can_reply"
        case canModify = "can_modify"
        case fromName = "from_name"
        case fromAddr = "from_addr"
        case senderDomain = "sender_domain"
        case platformName = "platform_name"
        case routeRuleID = "route_rule_id"
        case messageCount = "message_count"
        case unreadCount = "unread_count"
        case hasAttachments = "has_attachments"
        case hasAction = "has_action"
        case isImportant = "is_important"
        case hasUnsubscribe = "has_unsubscribe"
        case oneClickUnsubscribe = "one_click_unsubscribe"
        case snoozedUntil = "snoozed_until"
        case isSnoozed = "is_snoozed"
        case waitingReplySince = "waiting_reply_since"
        case waitingReplyDue = "waiting_reply_due"
        case waitingOverdue = "waiting_overdue"
        case financeLinks = "finance_links"
        case remoteHit = "remote_hit"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let rawID = try c.decodeIfPresent(String.self, forKey: .messageID) ?? ""
        let rawTK = try c.decodeIfPresent(String.self, forKey: .threadKey) ?? rawID
        threadKey = rawTK
        messageID = rawID.isEmpty ? rawTK : rawID
        latestMsgID = try c.decodeIfPresent(String.self, forKey: .latestMsgID) ?? messageID
        account = try c.decodeIfPresent(String.self, forKey: .account) ?? ""
        accountLabel = try c.decodeIfPresent(String.self, forKey: .accountLabel) ?? account
        accountColor = try c.decodeIfPresent(String.self, forKey: .accountColor) ?? "amber"
        canReply = try c.decodeIfPresent(Bool.self, forKey: .canReply) ?? false
        canModify = try c.decodeIfPresent(Bool.self, forKey: .canModify) ?? false
        from = try c.decodeIfPresent(String.self, forKey: .from) ?? ""
        fromName = try c.decodeIfPresent(String.self, forKey: .fromName) ?? (from.isEmpty ? "未知发件人" : from)
        fromAddr = try c.decodeIfPresent(String.self, forKey: .fromAddr) ?? ""
        senderDomain = try c.decodeIfPresent(String.self, forKey: .senderDomain) ?? ""
        platformName = try c.decodeIfPresent(String.self, forKey: .platformName) ?? ""
        subject = try c.decodeIfPresent(String.self, forKey: .subject) ?? "（无主题）"
        snippet = try c.decodeIfPresent(String.self, forKey: .snippet) ?? ""
        summary = try c.decodeIfPresent(String.self, forKey: .summary) ?? ""
        action = try c.decodeIfPresent(String.self, forKey: .action) ?? ""
        kind = try c.decodeIfPresent(String.self, forKey: .kind) ?? ""
        date = try c.decodeIfPresent(String.self, forKey: .date)
        box = try c.decodeIfPresent(String.self, forKey: .box) ?? "inbox"
        lane = try c.decodeIfPresent(String.self, forKey: .lane) ?? "focus"
        routeRuleID = try c.decodeIfPresent(Int.self, forKey: .routeRuleID)
        reviewed = try c.decodeIfPresent(Bool.self, forKey: .reviewed) ?? false
        messageCount = try c.decodeIfPresent(Int.self, forKey: .messageCount) ?? 1
        unreadCount = try c.decodeIfPresent(Int.self, forKey: .unreadCount) ?? 0
        unread = try c.decodeIfPresent(Bool.self, forKey: .unread)
        hasAttachments = try c.decodeIfPresent(Bool.self, forKey: .hasAttachments) ?? false
        hasAction = try c.decodeIfPresent(Bool.self, forKey: .hasAction) ?? false
        isImportant = try c.decodeIfPresent(Bool.self, forKey: .isImportant) ?? false
        direct = try c.decodeIfPresent(Bool.self, forKey: .direct) ?? false
        hasUnsubscribe = try c.decodeIfPresent(Bool.self, forKey: .hasUnsubscribe) ?? false
        oneClickUnsubscribe = try c.decodeIfPresent(Bool.self, forKey: .oneClickUnsubscribe) ?? false
        snoozedUntil = try c.decodeIfPresent(String.self, forKey: .snoozedUntil)
        isSnoozed = try c.decodeIfPresent(Bool.self, forKey: .isSnoozed) ?? false
        waitingReplySince = try c.decodeIfPresent(String.self, forKey: .waitingReplySince)
        waitingReplyDue = try c.decodeIfPresent(String.self, forKey: .waitingReplyDue)
        waitingOverdue = try c.decodeIfPresent(Bool.self, forKey: .waitingOverdue) ?? false
        financeLinks = try c.decodeIfPresent(MailFinanceLinks.self, forKey: .financeLinks) ?? MailFinanceLinks()
        remoteHit = try c.decodeIfPresent(Bool.self, forKey: .remoteHit) ?? false

        let now = Date()
        parsedDate = MailDateFormatter.parseISO(date)
        parsedSnoozeDate = MailDateFormatter.parseISO(snoozedUntil)
        cachedListTime = MailDateFormatter.listTime(date: parsedDate, now: now)
        cachedTimeGroup = MailDateFormatter.timeGroup(date: parsedDate, now: now)
        cachedSnoozeShortTime = parsedSnoozeDate.map { MailDateFormatter.listTime(date: $0, now: now) }

        let finPrefix = financeLinks.badgeText.map { "\($0) · " } ?? ""
        let rawSummary = summary.trimmingCharacters(in: .whitespacesAndNewlines)
        let rawAction = action.trimmingCharacters(in: .whitespacesAndNewlines)
        let rawSnip = snippet.trimmingCharacters(in: .whitespacesAndNewlines)
        let bodyLine: String
        if hasAction, !rawAction.isEmpty, !rawSummary.isEmpty,
           !rawSummary.contains(rawAction), !rawAction.contains(rawSummary) {
            bodyLine = "\(rawAction) · \(rawSummary)"
        } else if hasAction, !rawAction.isEmpty {
            bodyLine = rawAction
        } else {
            bodyLine = !rawSummary.isEmpty ? rawSummary : (!rawAction.isEmpty ? rawAction : rawSnip)
        }
        cachedDisplaySnippet = "\(finPrefix)\(bodyLine)"

        if waitingReplySince != nil {
            if let dueISO = waitingReplyDue, let dueDate = MailDateFormatter.parseISO(dueISO) {
                let days = Int(ceil(dueDate.timeIntervalSince(now) / 86_400))
                cachedWaitingBadge = days <= 0 ? "已逾期 \(max(1, abs(days))) 天" : "等回复 · 还剩 \(days) 天"
            } else {
                cachedWaitingBadge = "等回复"
            }
        } else {
            cachedWaitingBadge = nil
        }
    }

    var isUnread: Bool {
        if let unread { return unread }
        return unreadCount > 0
    }

    var isArchived: Bool {
        box == "archived" || box == "archive"
    }

    var isTrashed: Bool {
        box == "trash"
    }

    func formattedListTime(now: Date = Date()) -> String {
        MailDateFormatter.listTime(date: parsedDate, now: now)
    }

    var displaySnippet: String { cachedDisplaySnippet }
    var waitingBadgeText: String? { cachedWaitingBadge }
}

struct MailBundleCluster: Codable, Identifiable, Hashable, Sendable {
    var id: String { domain }
    let domain: String
    let displayName: String
    let threadCount: Int
    let messageCount: Int
    let unreadCount: Int
    let latestAt: String?
    let latestSubject: String
    let latestSnippet: String
    let route: String

    enum CodingKeys: String, CodingKey {
        case domain, route
        case displayName = "display_name"
        case threadCount = "thread_count"
        case messageCount = "message_count"
        case unreadCount = "unread_count"
        case latestAt = "latest_at"
        case latestSubject = "latest_subject"
        case latestSnippet = "latest_snippet"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        domain = try c.decodeIfPresent(String.self, forKey: .domain) ?? ""
        displayName = try c.decodeIfPresent(String.self, forKey: .displayName) ?? domain
        threadCount = try c.decodeIfPresent(Int.self, forKey: .threadCount) ?? 0
        messageCount = try c.decodeIfPresent(Int.self, forKey: .messageCount) ?? threadCount
        unreadCount = try c.decodeIfPresent(Int.self, forKey: .unreadCount) ?? 0
        latestAt = try c.decodeIfPresent(String.self, forKey: .latestAt)
        latestSubject = try c.decodeIfPresent(String.self, forKey: .latestSubject) ?? ""
        latestSnippet = try c.decodeIfPresent(String.self, forKey: .latestSnippet) ?? ""
        route = try c.decodeIfPresent(String.self, forKey: .route) ?? "bundle"
    }

    var glyph: String {
        let trimmed = displayName.trimmingCharacters(in: CharacterSet(charactersIn: "【[「 \t"))
        if let first = trimmed.first { return String(first).uppercased() }
        if let first = domain.first { return String(first).uppercased() }
        return "M"
    }
}

struct MailThreadsResponse: Codable, Sendable {
    let account: String?
    let kind: String
    let view: String
    let tab: String
    let accounts: [MailAccount]
    let primary: String?
    let canSend: Bool
    let needsReauth: Bool
    let sync: MailSyncState?
    let refresh: MailRefreshResult?
    let threads: [MailThreadSummary]
    let clusters: [MailBundleCluster]
    let counts: MailTabCounts
    let perAccountUnread: [String: Int]
    let offset: Int
    let limit: Int
    let hasMore: Bool
    let unreadKnown: Bool
    let searchIndexed: Bool?
    let searchTruncated: Bool?

    enum CodingKeys: String, CodingKey {
        case account, kind, view, tab, accounts, primary, sync, refresh, threads, clusters, counts, offset, limit
        case canSend = "can_send"
        case needsReauth = "needs_reauth"
        case perAccountUnread = "per_account_unread"
        case hasMore = "has_more"
        case unreadKnown = "unread_known"
        case searchIndexed = "search_indexed"
        case searchTruncated = "search_truncated"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        account = try c.decodeIfPresent(String.self, forKey: .account)
        kind = try c.decodeIfPresent(String.self, forKey: .kind) ?? "aggregate"
        view = try c.decodeIfPresent(String.self, forKey: .view) ?? "aggregate"
        tab = try c.decodeIfPresent(String.self, forKey: .tab) ?? "todo"
        accounts = try c.decodeIfPresent([MailAccount].self, forKey: .accounts) ?? []
        primary = try c.decodeIfPresent(String.self, forKey: .primary)
        canSend = try c.decodeIfPresent(Bool.self, forKey: .canSend) ?? false
        needsReauth = try c.decodeIfPresent(Bool.self, forKey: .needsReauth) ?? false
        sync = try c.decodeIfPresent(MailSyncState.self, forKey: .sync)
        refresh = try c.decodeIfPresent(MailRefreshResult.self, forKey: .refresh)
        threads = try c.decodeIfPresent([MailThreadSummary].self, forKey: .threads) ?? []
        clusters = try c.decodeIfPresent([MailBundleCluster].self, forKey: .clusters) ?? []
        counts = try c.decodeIfPresent(MailTabCounts.self, forKey: .counts) ?? MailTabCounts()
        perAccountUnread = try c.decodeIfPresent([String: Int].self, forKey: .perAccountUnread) ?? [:]
        offset = try c.decodeIfPresent(Int.self, forKey: .offset) ?? 0
        limit = try c.decodeIfPresent(Int.self, forKey: .limit) ?? 60
        hasMore = try c.decodeIfPresent(Bool.self, forKey: .hasMore) ?? false
        unreadKnown = try c.decodeIfPresent(Bool.self, forKey: .unreadKnown) ?? true
        searchIndexed = try c.decodeIfPresent(Bool.self, forKey: .searchIndexed)
        searchTruncated = try c.decodeIfPresent(Bool.self, forKey: .searchTruncated)
    }
}

// MARK: - Thread Detail & Message

struct MailAttachment: Codable, Identifiable, Hashable, Sendable {
    var id: String { "\(partID)::\(name)" }
    let name: String
    let type: String
    let size: Int
    let partID: String

    enum CodingKeys: String, CodingKey {
        case name, type, size
        case partID = "part_id"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = try c.decodeIfPresent(String.self, forKey: .name) ?? "attachment"
        type = try c.decodeIfPresent(String.self, forKey: .type) ?? "application/octet-stream"
        size = try c.decodeIfPresent(Int.self, forKey: .size) ?? 0
        partID = try c.decodeIfPresent(String.self, forKey: .partID) ?? ""
    }

    var formattedSize: String {
        ByteCountFormatter.string(fromByteCount: Int64(max(0, size)), countStyle: .file)
    }
}

struct MailSecurityReport: Codable, Hashable, Sendable {
    let level: String  // "danger" | "warning"
    let title: String
    let detail: String
    let spf: String
    let dkim: String
    let dmarc: String

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        level = try c.decodeIfPresent(String.self, forKey: .level) ?? "warning"
        title = try c.decodeIfPresent(String.self, forKey: .title) ?? "发件身份校验提醒"
        detail = try c.decodeIfPresent(String.self, forKey: .detail) ?? ""
        spf = try c.decodeIfPresent(String.self, forKey: .spf) ?? "unknown"
        dkim = try c.decodeIfPresent(String.self, forKey: .dkim) ?? "unknown"
        dmarc = try c.decodeIfPresent(String.self, forKey: .dmarc) ?? "unknown"
    }

    var isDanger: Bool { level.lowercased() == "danger" }
}

struct MailICSConflict: Codable, Identifiable, Hashable, Sendable {
    let id: String
    let summary: String
    let startAt: String
    let endAt: String

    enum CodingKeys: String, CodingKey {
        case id, summary
        case startAt = "start_at"
        case endAt = "end_at"
    }
}

struct MailICSInvite: Codable, Hashable, Sendable {
    let uid: String
    let title: String
    let startAt: String
    let endAt: String
    let allDay: Bool
    let location: String
    let description: String
    let organizerEmail: String
    let meetingLink: String
    let rrule: String
    let tzUnknown: Bool
    let conflicts: [MailICSConflict]
    let conflictStatus: String

    enum CodingKeys: String, CodingKey {
        case uid, title, location, description, rrule, conflicts
        case startAt = "start_at"
        case endAt = "end_at"
        case allDay = "all_day"
        case organizerEmail = "organizer_email"
        case meetingLink = "meeting_link"
        case tzUnknown = "tz_unknown"
        case conflictStatus = "conflict_status"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        uid = try c.decodeIfPresent(String.self, forKey: .uid) ?? ""
        title = try c.decodeIfPresent(String.self, forKey: .title) ?? "日程邀请"
        startAt = try c.decodeIfPresent(String.self, forKey: .startAt) ?? ""
        endAt = try c.decodeIfPresent(String.self, forKey: .endAt) ?? ""
        allDay = try c.decodeIfPresent(Bool.self, forKey: .allDay) ?? false
        location = try c.decodeIfPresent(String.self, forKey: .location) ?? ""
        description = try c.decodeIfPresent(String.self, forKey: .description) ?? ""
        organizerEmail = try c.decodeIfPresent(String.self, forKey: .organizerEmail) ?? ""
        meetingLink = try c.decodeIfPresent(String.self, forKey: .meetingLink) ?? ""
        rrule = try c.decodeIfPresent(String.self, forKey: .rrule) ?? ""
        tzUnknown = try c.decodeIfPresent(Bool.self, forKey: .tzUnknown) ?? false
        conflicts = try c.decodeIfPresent([MailICSConflict].self, forKey: .conflicts) ?? []
        conflictStatus = try c.decodeIfPresent(String.self, forKey: .conflictStatus) ?? "unknown"
    }
}

struct MailMessage: Codable, Identifiable, Hashable, Sendable {
    let id: String
    let outboxID: Int?
    let direction: String  // "inbound" | "outbound"
    let status: String?
    let account: String
    let accountLabel: String
    let accountColor: String
    let from: String
    let fromName: String
    let fromAddr: String
    let to: String
    let cc: String
    let replyTo: String
    let subject: String
    let date: String
    let snippet: String
    let summary: String
    let action: String
    let due: String?
    let body: String
    let html: String
    let unread: Bool?
    let box: String
    let canReply: Bool
    let canModify: Bool
    let hasRemoteImages: Bool
    let imagesLoaded: Bool
    let imageSenderTrusted: Bool
    let attachments: [MailAttachment]
    let financeLinks: MailFinanceLinks
    let security: MailSecurityReport?
    let icsInvite: MailICSInvite?
    let why: String
    let error: String
    let listUnsubscribe: String
    let listUnsubscribePost: Bool
    let gmailURL: String

    enum CodingKeys: String, CodingKey {
        case id, direction, status, account, from, to, cc, subject, date, snippet, summary, action, due, body, html, unread, box, attachments, security, why, error
        case outboxID = "outbox_id"
        case accountLabel = "account_label"
        case accountColor = "account_color"
        case fromName = "from_name"
        case fromAddr = "from_addr"
        case replyTo = "reply_to"
        case canReply = "can_reply"
        case canModify = "can_modify"
        case hasRemoteImages = "has_remote_images"
        case imagesLoaded = "images_loaded"
        case imageSenderTrusted = "image_sender_trusted"
        case financeLinks = "finance_links"
        case icsInvite = "ics_invite"
        case listUnsubscribe = "list_unsubscribe"
        case listUnsubscribePost = "list_unsubscribe_post"
        case gmailURL = "gmail_url"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decodeIfPresent(String.self, forKey: .id) ?? UUID().uuidString
        outboxID = try c.decodeIfPresent(Int.self, forKey: .outboxID)
        direction = try c.decodeIfPresent(String.self, forKey: .direction) ?? "inbound"
        status = try c.decodeIfPresent(String.self, forKey: .status)
        account = try c.decodeIfPresent(String.self, forKey: .account) ?? ""
        accountLabel = try c.decodeIfPresent(String.self, forKey: .accountLabel) ?? account
        accountColor = try c.decodeIfPresent(String.self, forKey: .accountColor) ?? "amber"
        from = try c.decodeIfPresent(String.self, forKey: .from) ?? ""
        fromName = try c.decodeIfPresent(String.self, forKey: .fromName) ?? (from.isEmpty ? "发件人" : from)
        fromAddr = try c.decodeIfPresent(String.self, forKey: .fromAddr) ?? ""
        to = try c.decodeIfPresent(String.self, forKey: .to) ?? ""
        cc = try c.decodeIfPresent(String.self, forKey: .cc) ?? ""
        replyTo = try c.decodeIfPresent(String.self, forKey: .replyTo) ?? ""
        subject = try c.decodeIfPresent(String.self, forKey: .subject) ?? "（无主题）"
        date = try c.decodeIfPresent(String.self, forKey: .date) ?? ""
        snippet = try c.decodeIfPresent(String.self, forKey: .snippet) ?? ""
        summary = try c.decodeIfPresent(String.self, forKey: .summary) ?? ""
        action = try c.decodeIfPresent(String.self, forKey: .action) ?? ""
        due = try c.decodeIfPresent(String.self, forKey: .due)
        body = try c.decodeIfPresent(String.self, forKey: .body) ?? ""
        html = try c.decodeIfPresent(String.self, forKey: .html) ?? ""
        unread = try c.decodeIfPresent(Bool.self, forKey: .unread)
        box = try c.decodeIfPresent(String.self, forKey: .box) ?? "inbox"
        canReply = try c.decodeIfPresent(Bool.self, forKey: .canReply) ?? false
        canModify = try c.decodeIfPresent(Bool.self, forKey: .canModify) ?? false
        hasRemoteImages = try c.decodeIfPresent(Bool.self, forKey: .hasRemoteImages) ?? false
        imagesLoaded = try c.decodeIfPresent(Bool.self, forKey: .imagesLoaded) ?? false
        imageSenderTrusted = try c.decodeIfPresent(Bool.self, forKey: .imageSenderTrusted) ?? false
        attachments = try c.decodeIfPresent([MailAttachment].self, forKey: .attachments) ?? []
        financeLinks = try c.decodeIfPresent(MailFinanceLinks.self, forKey: .financeLinks) ?? MailFinanceLinks()
        security = try c.decodeIfPresent(MailSecurityReport.self, forKey: .security)
        icsInvite = try c.decodeIfPresent(MailICSInvite.self, forKey: .icsInvite)
        why = try c.decodeIfPresent(String.self, forKey: .why) ?? ""
        error = try c.decodeIfPresent(String.self, forKey: .error) ?? ""
        listUnsubscribe = try c.decodeIfPresent(String.self, forKey: .listUnsubscribe) ?? ""
        listUnsubscribePost = try c.decodeIfPresent(Bool.self, forKey: .listUnsubscribePost) ?? false
        gmailURL = try c.decodeIfPresent(String.self, forKey: .gmailURL) ?? ""
    }

    var isOutbound: Bool { direction == "outbound" }
    var hasHTML: Bool { !html.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }

    var senderDomain: String {
        let addr = fromAddr.isEmpty ? from : fromAddr
        if let at = addr.lastIndex(of: "@") {
            let tail = addr[addr.index(after: at)...]
            return tail.trimmingCharacters(in: CharacterSet(charactersIn: "> \t\n\"")).lowercased()
        }
        return ""
    }
}

struct MailSenderRoute: Codable, Identifiable, Hashable, Sendable {
    let id: Int
    let matchType: String
    let matchValue: String
    let displayName: String
    let route: String   // focus | bundle | archive
    let category: String
    let allowUrgent: Bool
    let hitCount: Int

    enum CodingKeys: String, CodingKey {
        case id, route, category
        case matchType = "match_type"
        case matchValue = "match_value"
        case displayName = "display_name"
        case allowUrgent = "allow_urgent"
        case hitCount = "hit_count"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decodeIfPresent(Int.self, forKey: .id) ?? 0
        matchType = try c.decodeIfPresent(String.self, forKey: .matchType) ?? "domain"
        matchValue = try c.decodeIfPresent(String.self, forKey: .matchValue) ?? ""
        displayName = try c.decodeIfPresent(String.self, forKey: .displayName) ?? matchValue
        route = try c.decodeIfPresent(String.self, forKey: .route) ?? "bundle"
        category = try c.decodeIfPresent(String.self, forKey: .category) ?? "auto"
        allowUrgent = try c.decodeIfPresent(Bool.self, forKey: .allowUrgent) ?? false
        hitCount = try c.decodeIfPresent(Int.self, forKey: .hitCount) ?? 0
    }

    var routeLabel: String {
        switch route {
        case "focus": return "值得看"
        case "bundle": return "平台聚合"
        case "archive": return "分流存档"
        default: return route
        }
    }
}

struct MailSenderProfile: Codable, Hashable, Sendable {
    let domain: String
    let baseDomain: String
    let senderEmail: String
    let senderName: String
    let platformName: String
    let inboxThreadCount: Int
    let inboxMessageCount: Int
    let unreadThreadCount: Int
    let actionThreadCount: Int
    let currentRoute: MailSenderRoute?
    let effectiveLane: String
    let isAutomated: Bool
    let reviewed: Bool
    let recommendedRoute: String
    let recommendedReason: String

    enum CodingKeys: String, CodingKey {
        case domain, reviewed
        case baseDomain = "base_domain"
        case senderEmail = "sender_email"
        case senderName = "sender_name"
        case platformName = "platform_name"
        case inboxThreadCount = "inbox_thread_count"
        case inboxMessageCount = "inbox_message_count"
        case unreadThreadCount = "unread_thread_count"
        case actionThreadCount = "action_thread_count"
        case currentRoute = "current_route"
        case effectiveLane = "effective_lane"
        case isAutomated = "is_automated"
        case recommendedRoute = "recommended_route"
        case recommendedReason = "recommended_reason"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        domain = try c.decodeIfPresent(String.self, forKey: .domain) ?? ""
        baseDomain = try c.decodeIfPresent(String.self, forKey: .baseDomain) ?? ""
        senderEmail = try c.decodeIfPresent(String.self, forKey: .senderEmail) ?? ""
        senderName = try c.decodeIfPresent(String.self, forKey: .senderName) ?? ""
        platformName = try c.decodeIfPresent(String.self, forKey: .platformName) ?? ""
        inboxThreadCount = try c.decodeIfPresent(Int.self, forKey: .inboxThreadCount) ?? 0
        inboxMessageCount = try c.decodeIfPresent(Int.self, forKey: .inboxMessageCount) ?? 0
        unreadThreadCount = try c.decodeIfPresent(Int.self, forKey: .unreadThreadCount) ?? 0
        actionThreadCount = try c.decodeIfPresent(Int.self, forKey: .actionThreadCount) ?? 0
        currentRoute = try c.decodeIfPresent(MailSenderRoute.self, forKey: .currentRoute)
        effectiveLane = try c.decodeIfPresent(String.self, forKey: .effectiveLane) ?? "focus"
        isAutomated = try c.decodeIfPresent(Bool.self, forKey: .isAutomated) ?? false
        reviewed = try c.decodeIfPresent(Bool.self, forKey: .reviewed) ?? false
        recommendedRoute = try c.decodeIfPresent(String.self, forKey: .recommendedRoute) ?? "bundle"
        recommendedReason = try c.decodeIfPresent(String.self, forKey: .recommendedReason) ?? ""
    }

    var displayName: String {
        if !platformName.isEmpty { return platformName }
        if !senderName.isEmpty { return senderName }
        return !domain.isEmpty ? domain : senderEmail
    }
}

struct MailThreadMeta: Codable, Hashable, Sendable {
    let threadKey: String
    let account: String
    let accountLabel: String
    let accountColor: String
    let subject: String
    let summary: String
    let action: String
    let actionMsgID: String
    let due: String?
    let latestMsgID: String
    let targetMsgID: String
    let box: String
    let lane: String
    let senderDomain: String
    let primaryKind: String
    let reviewed: Bool
    let messageCount: Int
    let unreadCount: Int
    let hasAction: Bool
    let isImportant: Bool
    let canReply: Bool
    let canModify: Bool
    let modifyNeedsReconnect: Bool
    let snoozedUntil: String?
    let isSnoozed: Bool
    let waitingReplySince: String?
    let waitingReplyDue: String?
    let waitingOverdue: Bool
    let gmailURL: String
    let hasUnsubscribe: Bool
    let oneClickUnsubscribe: Bool

    enum CodingKeys: String, CodingKey {
        case account, subject, summary, action, due, box, lane, reviewed
        case threadKey = "thread_key"
        case accountLabel = "account_label"
        case accountColor = "account_color"
        case actionMsgID = "action_msg_id"
        case latestMsgID = "latest_msg_id"
        case targetMsgID = "target_msg_id"
        case senderDomain = "sender_domain"
        case primaryKind = "primary_kind"
        case messageCount = "message_count"
        case unreadCount = "unread_count"
        case hasAction = "has_action"
        case isImportant = "is_important"
        case canReply = "can_reply"
        case canModify = "can_modify"
        case modifyNeedsReconnect = "modify_needs_reconnect"
        case snoozedUntil = "snoozed_until"
        case isSnoozed = "is_snoozed"
        case waitingReplySince = "waiting_reply_since"
        case waitingReplyDue = "waiting_reply_due"
        case waitingOverdue = "waiting_overdue"
        case gmailURL = "gmail_url"
        case hasUnsubscribe = "has_unsubscribe"
        case oneClickUnsubscribe = "one_click_unsubscribe"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        threadKey = try c.decodeIfPresent(String.self, forKey: .threadKey) ?? ""
        account = try c.decodeIfPresent(String.self, forKey: .account) ?? ""
        accountLabel = try c.decodeIfPresent(String.self, forKey: .accountLabel) ?? account
        accountColor = try c.decodeIfPresent(String.self, forKey: .accountColor) ?? "amber"
        subject = try c.decodeIfPresent(String.self, forKey: .subject) ?? "（无主题）"
        summary = try c.decodeIfPresent(String.self, forKey: .summary) ?? ""
        action = try c.decodeIfPresent(String.self, forKey: .action) ?? ""
        actionMsgID = try c.decodeIfPresent(String.self, forKey: .actionMsgID) ?? ""
        due = try c.decodeIfPresent(String.self, forKey: .due)
        latestMsgID = try c.decodeIfPresent(String.self, forKey: .latestMsgID) ?? ""
        targetMsgID = try c.decodeIfPresent(String.self, forKey: .targetMsgID) ?? latestMsgID
        box = try c.decodeIfPresent(String.self, forKey: .box) ?? "inbox"
        lane = try c.decodeIfPresent(String.self, forKey: .lane) ?? "focus"
        senderDomain = try c.decodeIfPresent(String.self, forKey: .senderDomain) ?? ""
        primaryKind = try c.decodeIfPresent(String.self, forKey: .primaryKind) ?? ""
        reviewed = try c.decodeIfPresent(Bool.self, forKey: .reviewed) ?? true
        messageCount = try c.decodeIfPresent(Int.self, forKey: .messageCount) ?? 1
        unreadCount = try c.decodeIfPresent(Int.self, forKey: .unreadCount) ?? 0
        hasAction = try c.decodeIfPresent(Bool.self, forKey: .hasAction) ?? false
        isImportant = try c.decodeIfPresent(Bool.self, forKey: .isImportant) ?? false
        canReply = try c.decodeIfPresent(Bool.self, forKey: .canReply) ?? false
        canModify = try c.decodeIfPresent(Bool.self, forKey: .canModify) ?? false
        modifyNeedsReconnect = try c.decodeIfPresent(Bool.self, forKey: .modifyNeedsReconnect) ?? false
        snoozedUntil = try c.decodeIfPresent(String.self, forKey: .snoozedUntil)
        isSnoozed = try c.decodeIfPresent(Bool.self, forKey: .isSnoozed) ?? false
        waitingReplySince = try c.decodeIfPresent(String.self, forKey: .waitingReplySince)
        waitingReplyDue = try c.decodeIfPresent(String.self, forKey: .waitingReplyDue)
        waitingOverdue = try c.decodeIfPresent(Bool.self, forKey: .waitingOverdue) ?? false
        gmailURL = try c.decodeIfPresent(String.self, forKey: .gmailURL) ?? ""
        hasUnsubscribe = try c.decodeIfPresent(Bool.self, forKey: .hasUnsubscribe) ?? false
        oneClickUnsubscribe = try c.decodeIfPresent(Bool.self, forKey: .oneClickUnsubscribe) ?? false
    }

    var isArchived: Bool { box == "archived" || box == "archive" }
    var isTrashed: Bool { box == "trash" }
}

struct MailThreadDetail: Codable, Hashable, Sendable {
    let thread: MailThreadMeta
    let senderProfile: MailSenderProfile?
    let messages: [MailMessage]

    enum CodingKeys: String, CodingKey {
        case thread, messages
        case senderProfile = "sender_profile"
    }
}

// MARK: - Outbox, Drafts, Attachments & Composer

struct MailOutboxAttachment: Codable, Identifiable, Hashable, Sendable {
    var id: String { blobKey.isEmpty ? filename : blobKey }
    let blobKey: String
    let filename: String
    let mime: String
    let size: Int

    enum CodingKeys: String, CodingKey {
        case filename, mime, size
        case blobKey = "blob_key"
    }

    init(blobKey: String, filename: String, mime: String, size: Int) {
        self.blobKey = blobKey
        self.filename = filename
        self.mime = mime
        self.size = size
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        blobKey = try c.decodeIfPresent(String.self, forKey: .blobKey) ?? ""
        filename = try c.decodeIfPresent(String.self, forKey: .filename) ?? "attachment"
        mime = try c.decodeIfPresent(String.self, forKey: .mime) ?? "application/octet-stream"
        size = try c.decodeIfPresent(Int.self, forKey: .size) ?? 0
    }

    var formattedSize: String {
        ByteCountFormatter.string(fromByteCount: Int64(max(0, size)), countStyle: .file)
    }

    var jsonPayload: [String: Any] {
        ["blob_key": blobKey, "filename": filename, "mime": mime, "size": size]
    }
}

struct MailOutboxItem: Codable, Identifiable, Hashable, Sendable {
    let id: Int
    let account: String
    let to: [String]
    let cc: [String]
    let bcc: [String]
    let subject: String
    let body: String
    let attachments: [MailOutboxAttachment]
    let replyTo: String
    let threadID: String
    let why: String
    let status: String // draft | pending | queued | sending | sent | failed | unknown | cancelled
    let createdBy: String
    let createdAt: String
    let decidedBy: String?
    let sentAt: String?
    let sendAfter: String?
    let error: String

    enum CodingKeys: String, CodingKey {
        case id, account, to, cc, bcc, subject, body, attachments, why, status, error
        case replyTo = "reply_to"
        case threadID = "thread_id"
        case createdBy = "created_by"
        case createdAt = "created_at"
        case decidedBy = "decided_by"
        case sentAt = "sent_at"
        case sendAfter = "send_after"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decodeIfPresent(Int.self, forKey: .id) ?? 0
        account = try c.decodeIfPresent(String.self, forKey: .account) ?? ""
        to = try c.decodeIfPresent([String].self, forKey: .to) ?? []
        cc = try c.decodeIfPresent([String].self, forKey: .cc) ?? []
        bcc = try c.decodeIfPresent([String].self, forKey: .bcc) ?? []
        subject = try c.decodeIfPresent(String.self, forKey: .subject) ?? ""
        body = try c.decodeIfPresent(String.self, forKey: .body) ?? ""
        attachments = try c.decodeIfPresent([MailOutboxAttachment].self, forKey: .attachments) ?? []
        replyTo = try c.decodeIfPresent(String.self, forKey: .replyTo) ?? ""
        threadID = try c.decodeIfPresent(String.self, forKey: .threadID) ?? ""
        why = try c.decodeIfPresent(String.self, forKey: .why) ?? ""
        status = try c.decodeIfPresent(String.self, forKey: .status) ?? "draft"
        createdBy = try c.decodeIfPresent(String.self, forKey: .createdBy) ?? ""
        createdAt = try c.decodeIfPresent(String.self, forKey: .createdAt) ?? ""
        decidedBy = try c.decodeIfPresent(String.self, forKey: .decidedBy)
        sentAt = try c.decodeIfPresent(String.self, forKey: .sentAt)
        sendAfter = try c.decodeIfPresent(String.self, forKey: .sendAfter)
        error = try c.decodeIfPresent(String.self, forKey: .error) ?? ""
    }

    var isAgentDraft: Bool { !createdBy.hasPrefix("owner:") }

    var statusLabel: String {
        switch status {
        case "draft": return "草稿"
        case "pending": return isAgentDraft ? "虹夏拟稿 · 待你发" : "待发送"
        case "queued": return "倒计时待发"
        case "sending": return "发送中"
        case "sent": return "已发出"
        case "failed": return "发送失败"
        case "unknown": return "状态不明"
        case "cancelled": return "已取消"
        default: return status
        }
    }
}

struct MailOutboxResponse: Codable, Sendable {
    let pending: [MailOutboxItem]
    let drafts: [MailOutboxItem]
    let queued: [MailOutboxItem]
    let recent: [MailOutboxItem]

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        pending = try c.decodeIfPresent([MailOutboxItem].self, forKey: .pending) ?? []
        drafts = try c.decodeIfPresent([MailOutboxItem].self, forKey: .drafts) ?? []
        queued = try c.decodeIfPresent([MailOutboxItem].self, forKey: .queued) ?? []
        recent = try c.decodeIfPresent([MailOutboxItem].self, forKey: .recent) ?? []
    }

    static let empty = MailOutboxResponse(pending: [], drafts: [], queued: [], recent: [])

    init(pending: [MailOutboxItem], drafts: [MailOutboxItem], queued: [MailOutboxItem], recent: [MailOutboxItem]) {
        self.pending = pending
        self.drafts = drafts
        self.queued = queued
        self.recent = recent
    }

    var actionableCount: Int { pending.count + drafts.count + queued.count }
}

struct MailLocalDraft: Codable, Identifiable, Hashable, Sendable {
    var id: String { draftKey }
    let draftKey: String
    var mode: String
    var outboxID: Int?
    var account: String
    var to: String
    var cc: String
    var bcc: String
    var subject: String
    var body: String
    var replyToMsgID: String
    var attachments: [MailOutboxAttachment]
    var updatedAt: Date
    var syncState: String  // "local_only" | "synced" | "failed"
    var lastError: String?

    func toSeed() -> MailComposeDraftSeed {
        MailComposeDraftSeed(
            mode: mode,
            outboxID: outboxID,
            account: account,
            to: to,
            cc: cc,
            bcc: bcc,
            subject: subject,
            body: body,
            replyToMsgID: replyToMsgID,
            attachments: attachments,
            draftKey: draftKey
        )
    }
}

struct MailComposeDraftSeed: Codable, Hashable, Identifiable, Sendable {
    let id: UUID
    var draftKey: String
    var mode: String  // new | reply | reply_all | forward | edit_draft | edit_pending | edit_failed
    var outboxID: Int?
    var account: String
    var to: String
    var cc: String
    var bcc: String
    var subject: String
    var body: String
    var replyToMsgID: String
    var attachments: [MailOutboxAttachment]
    var forwardSourceMsgID: String?
    var forwardSourceAccount: String?
    var forwardAttachments: [MailAttachment]

    init(
        id: UUID = UUID(),
        mode: String = "new",
        outboxID: Int? = nil,
        account: String = "",
        to: String = "",
        cc: String = "",
        bcc: String = "",
        subject: String = "",
        body: String = "",
        replyToMsgID: String = "",
        attachments: [MailOutboxAttachment] = [],
        forwardSourceMsgID: String? = nil,
        forwardSourceAccount: String? = nil,
        forwardAttachments: [MailAttachment] = [],
        draftKey: String? = nil
    ) {
        self.id = id
        self.draftKey = draftKey ?? (outboxID.map { "outbox-\($0)" } ?? id.uuidString)
        self.mode = mode
        self.outboxID = outboxID
        self.account = account
        self.to = to
        self.cc = cc
        self.bcc = bcc
        self.subject = subject
        self.body = body
        self.replyToMsgID = replyToMsgID
        self.attachments = attachments
        self.forwardSourceMsgID = forwardSourceMsgID
        self.forwardSourceAccount = forwardSourceAccount
        self.forwardAttachments = forwardAttachments
    }

    static func reply(to msg: MailMessage, all: Bool, selfAccount: String, signature: String = "") -> MailComposeDraftSeed {
        let rawTo = msg.replyTo.isEmpty ? (msg.fromAddr.isEmpty ? msg.from : msg.fromAddr) : msg.replyTo
        let subj = MailComposeHelper.prefixedSubject(msg.subject, prefix: "Re: ")
        var ccStr = ""
        if all {
            let selfLower = selfAccount.lowercased()
            let existingTo = Set(MailComposeHelper.splitAddresses(rawTo).map { MailComposeHelper.extractEmail($0).lowercased() })
            let allOthers = (MailComposeHelper.splitAddresses(msg.to) + MailComposeHelper.splitAddresses(msg.cc))
                .filter { raw in
                    let email = MailComposeHelper.extractEmail(raw).lowercased()
                    return !email.isEmpty && email != selfLower && !existingTo.contains(email)
                }
            var seen = Set<String>()
            let deduped = allOthers.filter { seen.insert(MailComposeHelper.extractEmail($0).lowercased()).inserted }
            ccStr = deduped.joined(separator: ", ")
        }
        let cleanSig = signature.trimmingCharacters(in: .whitespacesAndNewlines)
        let sigPart = cleanSig.isEmpty ? "" : "\n\n--\n\(cleanSig)"
        let quoted = MailComposeHelper.quotedReplyBody(from: msg.from.isEmpty ? msg.fromName : msg.from, date: msg.date, body: msg.body, html: msg.html)
        let fullBody = quoted.isEmpty ? sigPart : "\(sigPart)\n\n\(quoted)"
        return MailComposeDraftSeed(
            mode: all ? "reply_all" : "reply",
            account: msg.account.isEmpty ? selfAccount : msg.account,
            to: rawTo,
            cc: ccStr,
            subject: subj,
            body: fullBody,
            replyToMsgID: msg.id
        )
    }

    static func forward(msg: MailMessage, selfAccount: String, signature: String = "") -> MailComposeDraftSeed {
        let subj = MailComposeHelper.prefixedSubject(msg.subject, prefix: "Fwd: ")
        let cleanSig = signature.trimmingCharacters(in: .whitespacesAndNewlines)
        let sigPrefix = cleanSig.isEmpty ? "" : "\n\n--\n\(cleanSig)"
        let rawBody = msg.body.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            ? MailComposeHelper.stripHTMLForPlainQuote(msg.html)
            : msg.body
        var headerLines = [
            "---------- 转发的邮件 ----------",
            "发件人：\(msg.from.isEmpty ? msg.fromName : msg.from)",
            "日期：\(MailDateFormatter.fullDateTime(msg.date))",
            "主题：\(msg.subject)",
            "收件人：\(msg.to)",
        ]
        if !msg.cc.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            headerLines.append("抄送：\(msg.cc)")
        }
        let body = "\(sigPrefix)\n\n\(headerLines.joined(separator: "\n"))\n\n\(rawBody)"
        return MailComposeDraftSeed(
            mode: "forward",
            account: msg.account.isEmpty ? selfAccount : msg.account,
            to: "",
            subject: subj,
            body: body,
            forwardSourceMsgID: msg.id,
            forwardSourceAccount: msg.account,
            forwardAttachments: msg.attachments
        )
    }

    static func fromOutbox(_ item: MailOutboxItem) -> MailComposeDraftSeed {
        let resolvedMode: String
        switch item.status {
        case "pending": resolvedMode = "edit_pending"
        case "failed", "unknown": resolvedMode = "edit_failed"
        default: resolvedMode = "edit_draft"
        }
        return MailComposeDraftSeed(
            mode: resolvedMode,
            outboxID: item.id,
            account: item.account,
            to: item.to.joined(separator: ", "),
            cc: item.cc.joined(separator: ", "),
            bcc: item.bcc.joined(separator: ", "),
            subject: item.subject,
            body: item.body,
            replyToMsgID: item.replyTo,
            attachments: item.attachments
        )
    }
}

// MARK: - Contacts, Translation, Remote Search, Shield & Accounts

struct MailContactSuggestion: Codable, Identifiable, Hashable, Sendable {
    var id: String { email }
    let email: String
    let name: String
    let score: Int
    let source: String

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        email = try c.decodeIfPresent(String.self, forKey: .email) ?? ""
        name = try c.decodeIfPresent(String.self, forKey: .name) ?? ""
        score = try c.decodeIfPresent(Int.self, forKey: .score) ?? 0
        source = try c.decodeIfPresent(String.self, forKey: .source) ?? "mail"
    }

    var formattedAddress: String {
        name.isEmpty ? email : "\(name) <\(email)>"
    }
}

struct MailTranslationSegment: Codable, Hashable, Sendable {
    let src: String
    let dst: String
}

struct MailTranslationResponse: Codable, Sendable {
    let msgID: String
    let targetLang: String
    let segments: [MailTranslationSegment]
    let partialError: String?

    enum CodingKeys: String, CodingKey {
        case segments
        case msgID = "msg_id"
        case targetLang = "target_lang"
        case partialError = "partial_error"
    }

    var mapping: [String: String] {
        var out: [String: String] = [:]
        for seg in segments where !seg.src.isEmpty && !seg.dst.isEmpty {
            out[seg.src] = seg.dst
        }
        return out
    }
}

enum MailTranslationMode: String, CaseIterable, Identifiable, Sendable {
    case original
    case bilingual
    case translated

    var id: String { rawValue }
    var label: String {
        switch self {
        case .original: return "原文"
        case .bilingual: return "双语"
        case .translated: return "译文"
        }
    }
}

struct MailRemoteSearchError: Codable, Hashable, Sendable {
    let account: String
    let error: String
}

struct MailRemoteSearchResponse: Codable, Sendable {
    let query: String
    let messages: [MailThreadSummary]
    let errors: [MailRemoteSearchError]

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        query = try c.decodeIfPresent(String.self, forKey: .query) ?? ""
        messages = try c.decodeIfPresent([MailThreadSummary].self, forKey: .messages) ?? []
        errors = try c.decodeIfPresent([MailRemoteSearchError].self, forKey: .errors) ?? []
    }
}

struct MailAttentionRule: Codable, Identifiable, Hashable, Sendable {
    let id: Int
    let kind: String
    let senderEmail: String
    let senderDomain: String
    let listID: String
    let keyword: String
    let note: String
    let ruleKey: String

    enum CodingKeys: String, CodingKey {
        case id, kind, keyword, note
        case senderEmail = "sender_email"
        case senderDomain = "sender_domain"
        case listID = "list_id"
        case ruleKey = "rule_key"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decodeIfPresent(Int.self, forKey: .id) ?? 0
        kind = try c.decodeIfPresent(String.self, forKey: .kind) ?? "mute"
        senderEmail = try c.decodeIfPresent(String.self, forKey: .senderEmail) ?? ""
        senderDomain = try c.decodeIfPresent(String.self, forKey: .senderDomain) ?? ""
        listID = try c.decodeIfPresent(String.self, forKey: .listID) ?? ""
        keyword = try c.decodeIfPresent(String.self, forKey: .keyword) ?? ""
        note = try c.decodeIfPresent(String.self, forKey: .note) ?? ""
        ruleKey = try c.decodeIfPresent(String.self, forKey: .ruleKey) ?? ""
    }

    var targetDisplay: String {
        if !senderEmail.isEmpty { return senderEmail }
        if !senderDomain.isEmpty { return senderDomain }
        if !listID.isEmpty { return listID }
        if !keyword.isEmpty { return keyword }
        return "规则 #\(id)"
    }

    var kindLabel: String {
        switch kind {
        case "mute": return "静音"
        case "allow": return "强制放行"
        default: return "安静"
        }
    }
}

struct MailTrustedImageSender: Codable, Identifiable, Hashable, Sendable {
    var id: String { senderKey }
    let senderKey: String

    enum CodingKeys: String, CodingKey {
        case senderKey = "sender_key"
    }
}

struct MailShieldStats: Codable, Hashable, Sendable {
    let focusThreads: Int
    let bundleThreads: Int
    let archivedNoiseThreads: Int

    enum CodingKeys: String, CodingKey {
        case focusThreads = "focus_threads"
        case bundleThreads = "bundle_threads"
        case archivedNoiseThreads = "archived_noise_threads"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        focusThreads = try c.decodeIfPresent(Int.self, forKey: .focusThreads) ?? 0
        bundleThreads = try c.decodeIfPresent(Int.self, forKey: .bundleThreads) ?? 0
        archivedNoiseThreads = try c.decodeIfPresent(Int.self, forKey: .archivedNoiseThreads) ?? 0
    }
}

struct MailShieldOverview: Codable, Sendable {
    let senderRoutes: [MailSenderRoute]
    let attentionRules: [MailAttentionRule]
    let trustedImageSenders: [MailTrustedImageSender]
    let stats: MailShieldStats

    enum CodingKeys: String, CodingKey {
        case stats
        case senderRoutes = "sender_routes"
        case attentionRules = "attention_rules"
        case trustedImageSenders = "trusted_image_senders"
    }
}

struct MailSweepPlatform: Codable, Identifiable, Hashable, Sendable {
    var id: String { domain }
    let domain: String
    let displayName: String
    let count: Int
    let threadCount: Int

    enum CodingKeys: String, CodingKey {
        case domain, count
        case displayName = "display_name"
        case threadCount = "thread_count"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        domain = try c.decodeIfPresent(String.self, forKey: .domain) ?? ""
        displayName = try c.decodeIfPresent(String.self, forKey: .displayName) ?? domain
        count = try c.decodeIfPresent(Int.self, forKey: .count) ?? 0
        threadCount = try c.decodeIfPresent(Int.self, forKey: .threadCount) ?? count
    }

    var shownCount: Int { count > 0 ? count : threadCount }
}

struct MailTriageSweepResult: Codable, Sendable {
    let ok: Bool
    let mode: String
    let dryRun: Bool
    let affected: Int
    let rulesCount: Int
    let archivedNoise: Int
    let keptFocus: Int
    let platforms: [MailSweepPlatform]

    enum CodingKeys: String, CodingKey {
        case ok, mode, affected, platforms
        case dryRun = "dry_run"
        case rulesCount = "rules_count"
        case archivedNoise = "archived_noise"
        case keptFocus = "kept_focus"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ok = try c.decodeIfPresent(Bool.self, forKey: .ok) ?? false
        mode = try c.decodeIfPresent(String.self, forKey: .mode) ?? "read_noise"
        dryRun = try c.decodeIfPresent(Bool.self, forKey: .dryRun) ?? true
        affected = try c.decodeIfPresent(Int.self, forKey: .affected) ?? 0
        rulesCount = try c.decodeIfPresent(Int.self, forKey: .rulesCount) ?? 0
        archivedNoise = try c.decodeIfPresent(Int.self, forKey: .archivedNoise) ?? 0
        keptFocus = try c.decodeIfPresent(Int.self, forKey: .keptFocus) ?? 0
        platforms = try c.decodeIfPresent([MailSweepPlatform].self, forKey: .platforms) ?? []
    }
}

struct MailAccountStatusResponse: Codable, Sendable {
    let hasClient: Bool
    let hasSecret: Bool
    let accounts: [MailAccount]
    let primary: String?

    enum CodingKeys: String, CodingKey {
        case accounts, primary
        case hasClient = "has_client"
        case hasSecret = "has_secret"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        hasClient = try c.decodeIfPresent(Bool.self, forKey: .hasClient) ?? false
        hasSecret = try c.decodeIfPresent(Bool.self, forKey: .hasSecret) ?? false
        accounts = try c.decodeIfPresent([MailAccount].self, forKey: .accounts) ?? []
        primary = try c.decodeIfPresent(String.self, forKey: .primary)
    }
}

struct MailICSRSVPResponse: Codable, Sendable {
    let ok: Bool
    let status: String
    let calendarUpdated: Bool
    let calendarNote: String
    let replied: Bool
    let replyError: String

    enum CodingKeys: String, CodingKey {
        case ok, status, replied
        case calendarUpdated = "calendar_updated"
        case calendarNote = "calendar_note"
        case replyError = "reply_error"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ok = try c.decodeIfPresent(Bool.self, forKey: .ok) ?? false
        status = try c.decodeIfPresent(String.self, forKey: .status) ?? ""
        calendarUpdated = try c.decodeIfPresent(Bool.self, forKey: .calendarUpdated) ?? true
        calendarNote = try c.decodeIfPresent(String.self, forKey: .calendarNote) ?? ""
        replied = try c.decodeIfPresent(Bool.self, forKey: .replied) ?? false
        replyError = try c.decodeIfPresent(String.self, forKey: .replyError) ?? ""
    }
}

struct MailIMAPProviderPreset: Identifiable, Hashable, Sendable {
    let id: String
    let label: String
    let host: String
    let port: Int
    let guide: String

    static let all: [MailIMAPProviderPreset] = [
        .init(id: "qq", label: "QQ 邮箱", host: "imap.qq.com", port: 993, guide: "QQ 邮箱网页版 → 设置 → 账号与安全 → 开启 IMAP/SMTP 服务 → 生成授权码"),
        .init(id: "icloud", label: "iCloud 邮件", host: "imap.mail.me.com", port: 993, guide: "account.apple.com → 登录与安全 → App 专用密码 → 生成；邮箱填 @icloud.com"),
        .init(id: "yahoojp", label: "Yahoo! JAPAN メール", host: "imap.mail.yahoo.co.jp", port: 993, guide: "Yahoo!メール → 設定 → IMAP/POP/SMTPアクセス → 允许外部服务接入"),
        .init(id: "163", label: "163 邮箱", host: "imap.163.com", port: 993, guide: "163 邮箱网页版 → 设置 → POP3/SMTP/IMAP → 开启 IMAP → 新增授权密码"),
        .init(id: "126", label: "126 邮箱", host: "imap.126.com", port: 993, guide: "126 邮箱网页版 → 设置 → POP3/SMTP/IMAP → 开启 IMAP → 新增授权密码"),
        .init(id: "aliyun", label: "阿里云企业邮箱", host: "imap.qiye.aliyun.com", port: 993, guide: "企业邮箱网页版 → 设置 → 账户与安全 → 客户端专用密码"),
        .init(id: "custom", label: "其他（自定义 IMAP）", host: "", port: 993, guide: "填写服务商的 IMAP 服务器和端口（通常为 993），密码使用授权码或应用专用密码"),
    ]
}

enum MailSnoozePreset: String, CaseIterable, Identifiable, Sendable {
    case tonight
    case tomorrow
    case nextWeek = "next_week"

    var id: String { rawValue }
    var label: String {
        switch self {
        case .tonight: return "今晚 20:00"
        case .tomorrow: return "明早 09:00"
        case .nextWeek: return "下周一 09:00"
        }
    }
}

// MARK: - Helpers (Pure Functions)

enum MailComposeHelper {
    static func prefixedSubject(_ subject: String, prefix: String) -> String {
        let trimmed = subject.trimmingCharacters(in: .whitespacesAndNewlines)
        let lower = trimmed.lowercased()
        if prefix.lowercased().hasPrefix("re"),
           lower.hasPrefix("re:") || lower.hasPrefix("回复:") || lower.hasPrefix("回复：") || lower.hasPrefix("返信:") || lower.hasPrefix("返信：") {
            return trimmed
        }
        if prefix.lowercased().hasPrefix("fwd"),
           lower.hasPrefix("fwd:") || lower.hasPrefix("fw:") || lower.hasPrefix("转发:") || lower.hasPrefix("转发：") {
            return trimmed
        }
        return "\(prefix)\(trimmed)"
    }

    static func splitAddresses(_ raw: String) -> [String] {
        raw.split(whereSeparator: { $0 == "," || $0 == ";" || $0 == "、" || $0 == "\n" })
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
    }

    static func extractEmail(_ raw: String) -> String {
        if let start = raw.lastIndex(of: "<"), let end = raw.lastIndex(of: ">"), start < end {
            return String(raw[raw.index(after: start)..<end]).trimmingCharacters(in: .whitespacesAndNewlines)
        }
        return raw.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    static func isValidEmail(_ raw: String) -> Bool {
        let email = extractEmail(raw)
        guard !email.isEmpty, email.count <= 254, !email.contains(" "), !email.contains("\n"), !email.contains("\r") else {
            return false
        }
        let parts = email.split(separator: "@", omittingEmptySubsequences: false)
        guard parts.count == 2 else { return false }
        let local = parts[0]
        let domain = parts[1]
        guard !local.isEmpty, local.count <= 64, !domain.isEmpty, domain.contains("."),
              !domain.hasPrefix("."), !domain.hasSuffix("."), !domain.contains("..") else {
            return false
        }
        let tld = domain.split(separator: ".").last ?? ""
        return tld.count >= 2
    }

    static func invalidAddresses(in rawAddresses: [String]) -> [String] {
        rawAddresses.filter { !isValidEmail($0) }
    }

    static func mentionsMissingAttachment(subject: String, body: String, attachmentCount: Int) -> Bool {
        guard attachmentCount == 0 else { return false }
        let normalizedBody = body.replacingOccurrences(of: "\r\n", with: "\n")
        var freshLines: [String] = []
        for line in normalizedBody.components(separatedBy: "\n") {
            let t = line.trimmingCharacters(in: .whitespaces)
            if t.hasPrefix("---------- 转发的邮件") || t.hasPrefix("-----Original Message") || t.hasPrefix("-----原始邮件") {
                break
            }
            if t.hasPrefix(">") { continue }
            if t.hasPrefix("在 ") && t.hasSuffix("写道：") { break }
            freshLines.append(line)
        }
        let hay = (subject + "\n" + freshLines.joined(separator: "\n")).lowercased()
        let cues = ["附件", "附上", "随信附", "附在邮件", "attached", "attachment", "please find attached", "添付"]
        return cues.contains(where: { hay.contains($0) })
    }

    static func stripHTMLForPlainQuote(_ html: String) -> String {
        guard !html.isEmpty else { return "" }
        var s = html
        s = s.replacingOccurrences(of: "(?is)<(script|style)[^>]*>.*?</\\1>", with: "", options: .regularExpression)
        s = s.replacingOccurrences(of: "(?i)<br\\s*/?>", with: "\n", options: .regularExpression)
        s = s.replacingOccurrences(of: "(?i)</(p|div|li|tr|h[1-6])>", with: "\n", options: .regularExpression)
        s = s.replacingOccurrences(of: "<[^>]+>", with: "", options: .regularExpression)
        s = s.replacingOccurrences(of: "&nbsp;", with: " ")
            .replacingOccurrences(of: "&amp;", with: "&")
            .replacingOccurrences(of: "&lt;", with: "<")
            .replacingOccurrences(of: "&gt;", with: ">")
            .replacingOccurrences(of: "&quot;", with: "\"")
            .replacingOccurrences(of: "&#39;", with: "'")
        s = s.replacingOccurrences(of: "\n{3,}", with: "\n\n", options: .regularExpression)
        return s.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    static func quotedReplyBody(from: String, date: String, body: String, html: String = "") -> String {
        let raw = body.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            ? stripHTMLForPlainQuote(html)
            : body.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !raw.isEmpty else { return "" }
        let clipped = raw.count > 4000 ? String(raw.prefix(4000)) + "\n…" : raw
        let quotedLines = clipped
            .replacingOccurrences(of: "\r\n", with: "\n")
            .components(separatedBy: "\n")
            .map { $0.isEmpty ? ">" : "> \($0)" }
            .joined(separator: "\n")
        let when = MailDateFormatter.fullDateTime(date)
        let who = from.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? "发件人" : from
        return "在 \(when)，\(who) 写道：\n\(quotedLines)"
    }

    static func parseMailtoURL(_ url: URL) -> MailComposeDraftSeed? {
        guard url.scheme?.lowercased() == "mailto" else { return nil }
        let comps = URLComponents(url: url, resolvingAgainstBaseURL: false)
        var toList = splitAddresses(comps?.path ?? "")
        var ccList: [String] = []
        var bccList: [String] = []
        var subject = ""
        var body = ""
        for item in comps?.queryItems ?? [] {
            let val = item.value ?? ""
            switch item.name.lowercased() {
            case "to":
                for addr in splitAddresses(val) where !toList.contains(addr) {
                    toList.append(addr)
                }
            case "cc":
                for addr in splitAddresses(val) where !ccList.contains(addr) {
                    ccList.append(addr)
                }
            case "bcc":
                for addr in splitAddresses(val) where !bccList.contains(addr) {
                    bccList.append(addr)
                }
            case "subject": subject = val
            case "body": body = val
            default: break
            }
        }
        return MailComposeDraftSeed(
            mode: "new",
            to: toList.joined(separator: ", "),
            cc: ccList.joined(separator: ", "),
            bcc: bccList.joined(separator: ", "),
            subject: subject,
            body: body
        )
    }
}

enum MailExternalLinkPolicy {
    private static let multiPartTLDs: Set<String> = [
        "co.jp", "ne.jp", "or.jp", "ac.jp", "go.jp", "co.uk", "org.uk",
        "com.cn", "net.cn", "org.cn", "com.au", "com.tw", "com.hk", "co.kr",
    ]

    static func registrableDomain(for host: String) -> String {
        let h = host.lowercased().trimmingCharacters(in: CharacterSet(charactersIn: "."))
        let parts = h.split(separator: ".").map(String.init)
        guard parts.count >= 2 else { return h }
        if parts.count >= 3 {
            let tail2 = "\(parts[parts.count - 2]).\(parts[parts.count - 1])"
            if multiPartTLDs.contains(tail2) {
                return "\(parts[parts.count - 3]).\(tail2)"
            }
        }
        return "\(parts[parts.count - 2]).\(parts[parts.count - 1])"
    }

    static func needsConfirmation(url: URL, senderDomain: String, trustedHosts: Set<String>) -> Bool {
        guard let scheme = url.scheme?.lowercased(), scheme == "http" || scheme == "https" else { return false }
        guard let host = url.host?.lowercased(), !host.isEmpty else { return false }
        if trustedHosts.contains(host) { return false }
        let senderClean = senderDomain.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if !senderClean.isEmpty && registrableDomain(for: host) == registrableDomain(for: senderClean) {
            return false
        }
        return true
    }
}

enum MailDateFormatter {
    private static let isoWithFractional: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return f
    }()

    private static let isoStandard: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        return f
    }()

    private static let hmFormatter: DateFormatter = {
        let f = DateFormatter()
        f.locale = Locale(identifier: "zh_Hans_CN")
        f.dateFormat = "HH:mm"
        return f
    }()

    private static let mdFormatter: DateFormatter = {
        let f = DateFormatter()
        f.locale = Locale(identifier: "zh_Hans_CN")
        f.dateFormat = "M/d"
        return f
    }()

    private static let ymdFormatter: DateFormatter = {
        let f = DateFormatter()
        f.locale = Locale(identifier: "zh_Hans_CN")
        f.dateFormat = "yyyy/M/d"
        return f
    }()

    private static let fullFormatter: DateFormatter = {
        let f = DateFormatter()
        f.locale = Locale(identifier: "zh_Hans_CN")
        f.dateFormat = "yyyy年M月d日 HH:mm"
        return f
    }()

    private static let shortDateTimeFormatter: DateFormatter = {
        let f = DateFormatter()
        f.locale = Locale(identifier: "zh_Hans_CN")
        f.dateFormat = "M月d日 E HH:mm"
        return f
    }()

    static func parseISO(_ iso: String?) -> Date? {
        guard let raw = iso?.trimmingCharacters(in: .whitespacesAndNewlines), !raw.isEmpty else { return nil }
        return isoWithFractional.date(from: raw) ?? isoStandard.date(from: raw)
    }

    static func listTime(_ iso: String?, now: Date = Date()) -> String {
        listTime(date: parseISO(iso), now: now)
    }

    static func listTime(date: Date?, now: Date = Date()) -> String {
        guard let d = date else { return "" }
        let cal = Calendar.current
        if cal.isDate(d, inSameDayAs: now) {
            return hmFormatter.string(from: d)
        }
        if let yesterday = cal.date(byAdding: .day, value: -1, to: now), cal.isDate(d, inSameDayAs: yesterday) {
            return "昨天"
        }
        if cal.component(.year, from: d) == cal.component(.year, from: now) {
            return mdFormatter.string(from: d)
        }
        return ymdFormatter.string(from: d)
    }

    static func timeGroup(_ iso: String?, now: Date = Date()) -> String {
        timeGroup(date: parseISO(iso), now: now)
    }

    static func timeGroup(date: Date?, now: Date = Date()) -> String {
        guard let d = date else { return "更早" }
        let cal = Calendar.current
        let startToday = cal.startOfDay(for: now)
        if d >= startToday { return "今天" }
        if let startYesterday = cal.date(byAdding: .day, value: -1, to: startToday), d >= startYesterday {
            return "昨天"
        }
        if let startWeek = cal.date(byAdding: .day, value: -6, to: startToday), d >= startWeek {
            return "本周"
        }
        return "更早"
    }

    static func relativeAgo(_ iso: String?, now: Date = Date()) -> String {
        guard let d = parseISO(iso) else { return "从未同步" }
        let mins = Int(now.timeIntervalSince(d) / 60)
        if mins < 1 { return "刚刚" }
        if mins < 60 { return "\(mins) 分钟前" }
        let hours = mins / 60
        if hours < 24 { return "\(hours) 小时前" }
        return mdFormatter.string(from: d)
    }

    static func fullDateTime(_ iso: String?) -> String {
        guard let d = parseISO(iso) else { return iso ?? "" }
        return fullFormatter.string(from: d)
    }

    static func icsRange(start: String, end: String) -> String {
        let s = parseISO(start).map { shortDateTimeFormatter.string(from: $0) } ?? start
        let e = parseISO(end).map { hmFormatter.string(from: $0) } ?? end
        return "\(s) — \(e)"
    }
}
