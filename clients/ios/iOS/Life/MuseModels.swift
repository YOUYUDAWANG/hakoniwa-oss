import Foundation

// MARK: - Muse 质感 × 箱庭三格纯图标核心导航与二级空间

enum AppTab: String, CaseIterable, Identifiable, Hashable {
    case chat
    case today
    case workshop

    var id: String { rawValue }

    var title: String {
        switch self {
        case .chat: "聊天"
        case .today: "今天"
        case .workshop: "工坊"
        }
    }

    var symbol: String {
        switch self {
        case .chat: "bubble.left"
        case .today: "sun.horizon"
        case .workshop: "terminal"
        }
    }

    var activeSymbol: String {
        switch self {
        case .chat: "bubble.left.fill"
        case .today: "sun.horizon.fill"
        case .workshop: "terminal.fill"
        }
    }
}

/// 顶栏虹夏活头像姿态（绝不含架子鼓）
enum NijikaAvatarMood: Equatable {
    case idle
    case thinking
    case working
    case celebrating
    case focusing
    case sleepy

    var imageName: String {
        switch self {
        case .idle: "NijikaSmile"
        case .thinking: "NijikaWrite"
        case .working: "NijikaDetective"
        case .celebrating: "NijikaOk"
        case .focusing: "NijikaFocus"
        case .sleepy: "NijikaSleepy"
        }
    }

    var isFullPortrait: Bool {
        self == .idle
    }

    var pillLabel: String {
        switch self {
        case .idle: "虹夏"
        case .thinking: "在想…"
        case .working: "虹夏"
        case .celebrating: "搞定！"
        case .focusing: "陪你做"
        case .sleepy: "虹夏"
        }
    }

    var showLiveDot: Bool {
        self == .working || self == .thinking || self == .focusing
    }
}

enum MuseSpaceKind: String, CaseIterable, Identifiable, Codable, Hashable {
    case activity
    case today
    case economy
    case review
    case mail
    case projects
    case sanctuary
    case atelier

    var id: String { rawValue }

    var title: String {
        switch self {
        case .activity: "待定与推进"
        case .today: "今天"
        case .economy: "账本"
        case .review: "足迹与复盘"
        case .mail: "邮箱"
        case .projects: "项目"
        case .sanctuary: "自留地"
        case .atelier: "画桌"
        }
    }

    var symbol: String {
        switch self {
        case .activity: "checklist"
        case .today: "sun.horizon"
        case .economy: "yensign.circle"
        case .review: "map"
        case .mail: "envelope"
        case .projects: "square.stack.3d.up"
        case .sanctuary: "sparkles.rectangle.stack"
        case .atelier: "paintbrush.pointed"
        }
    }

    var scopeArea: String {
        switch self {
        case .activity: "decide"
        case .today: "desk"
        case .economy: "economy"
        case .review: "review"
        case .mail: "mail"
        case .projects: "projects"
        case .sanctuary: "sanctuary"
        case .atelier: "atelier"
        }
    }
}

enum MuseDestination: Hashable {
    case chat
    case space(MuseSpaceKind)
}

private extension KeyedDecodingContainer {
    func firstPresent<T: Decodable>(_ type: T.Type, keys: [Key]) -> T? {
        for key in keys {
            if let val = try? decodeIfPresent(type, forKey: key) {
                return val
            }
        }
        return nil
    }
}

// MARK: - 「她这边」后台动态 (/api/chat/side)

struct HerSideRemember: Decodable, Identifiable, Equatable {
    var id: Int
    var title: String
    var nextLook: String?
    var waitingFor: String
    var status: String
    var here: Bool

    enum CodingKeys: String, CodingKey { case id, title, nextLook, waitingFor, status, here }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = (try? c.decodeIfPresent(Int.self, forKey: .id)) ?? 0
        title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? ""
        nextLook = try? c.decodeIfPresent(String.self, forKey: .nextLook)
        waitingFor = (try? c.decodeIfPresent(String.self, forKey: .waitingFor)) ?? ""
        status = (try? c.decodeIfPresent(String.self, forKey: .status)) ?? ""
        here = (try? c.decodeIfPresent(Bool.self, forKey: .here)) ?? false
    }
}

struct HerSideMade: Decodable, Identifiable, Equatable {
    var kind: String
    var slug: String?
    var fileId: String?
    var name: String
    var at: String

    var id: String { "\(kind):\(slug ?? fileId ?? name):\(at)" }

    enum CodingKeys: String, CodingKey { case kind, slug, fileId, name, at }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        kind = (try? c.decodeIfPresent(String.self, forKey: .kind)) ?? "file"
        slug = try? c.decodeIfPresent(String.self, forKey: .slug)
        fileId = try? c.decodeIfPresent(String.self, forKey: .fileId)
        name = (try? c.decodeIfPresent(String.self, forKey: .name)) ?? ""
        at = (try? c.decodeIfPresent(String.self, forKey: .at)) ?? ""
    }
}

struct HerSideStatus: Decodable, Equatable {
    var online: Bool
    var busy: Bool
    var lastSeenAt: String?
    var line: String

    enum CodingKeys: String, CodingKey { case online, busy, lastSeenAt, line }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        online = (try? c.decodeIfPresent(Bool.self, forKey: .online)) ?? false
        busy = (try? c.decodeIfPresent(Bool.self, forKey: .busy)) ?? false
        lastSeenAt = try? c.decodeIfPresent(String.self, forKey: .lastSeenAt)
        line = (try? c.decodeIfPresent(String.self, forKey: .line)) ?? ""
    }
}

struct HerSideSnapshot: Decodable, Equatable {
    var remembers: [HerSideRemember]
    var remembersTotal: Int
    var her: HerSideStatus?
    var made: [HerSideMade]
    var tasks: [ChatBackgroundTask]
    var tasksSampledAt: String?

    enum CodingKeys: String, CodingKey { case remembers, remembersTotal, her, made, tasks, tasksSampledAt }
    init(remembers: [HerSideRemember] = [], remembersTotal: Int? = nil, her: HerSideStatus? = nil, made: [HerSideMade] = [], tasks: [ChatBackgroundTask] = [], tasksSampledAt: String? = nil) {
        self.remembers = remembers
        self.remembersTotal = remembersTotal ?? remembers.count
        self.her = her
        self.made = made
        self.tasks = tasks
        self.tasksSampledAt = tasksSampledAt
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        remembers = (try? c.decodeIfPresent([HerSideRemember].self, forKey: .remembers)) ?? []
        remembersTotal = (try? c.decodeIfPresent(Int.self, forKey: .remembersTotal)) ?? remembers.count
        her = try? c.decodeIfPresent(HerSideStatus.self, forKey: .her)
        made = (try? c.decodeIfPresent([HerSideMade].self, forKey: .made)) ?? []
        tasks = (try? c.decodeIfPresent([ChatBackgroundTask].self, forKey: .tasks)) ?? []
        tasksSampledAt = try? c.decodeIfPresent(String.self, forKey: .tasksSampledAt)
    }
}

// MARK: - 经济四本账与项目 (/api/observatory/snapshot)

struct EconomyDailyPoint: Decodable, Identifiable, Equatable {
    var date: String
    var amount: Double
    var count: Int
    var label: String

    var id: String { date }
    enum CodingKeys: String, CodingKey { case date, amount, spent, revenue, count, label }
    init(date: String, amount: Double, count: Int = 0, label: String = "") {
        self.date = date
        self.amount = amount
        self.count = count
        self.label = label
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        date = (try? c.decodeIfPresent(String.self, forKey: .date)) ?? ""
        amount = c.firstPresent(Double.self, keys: [.amount, .spent, .revenue]) ?? 0
        count = (try? c.decodeIfPresent(Int.self, forKey: .count)) ?? 0
        label = (try? c.decodeIfPresent(String.self, forKey: .label)) ?? ""
    }
}

struct EconomyCategory: Decodable, Identifiable, Equatable {
    var name: String
    var amount: Double
    var currency: String
    var ratio: Int

    var id: String { "\(name):\(currency)" }

    enum CodingKeys: String, CodingKey { case name, category, amount, spent, currency, ratio, pct }
    init(name: String, amount: Double, currency: String = "JPY", ratio: Int = 0) {
        self.name = name
        self.amount = amount
        self.currency = currency
        self.ratio = ratio
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = c.firstPresent(String.self, keys: [.name, .category]) ?? "其他"
        amount = c.firstPresent(Double.self, keys: [.amount, .spent]) ?? 0
        currency = (c.firstPresent(String.self, keys: [.currency]) ?? "JPY").uppercased()
        let rawRatio = c.firstPresent(Double.self, keys: [.ratio, .pct]) ?? 0
        ratio = rawRatio > 0 && rawRatio <= 1 ? Int((rawRatio * 100).rounded()) : Int(rawRatio.rounded())
    }
}

struct EconomyRecentItem: Decodable, Identifiable, Equatable {
    var id: String
    var date: String
    var merchant: String
    var category: String
    var direction: String
    var book: String
    var note: String
    var amount: Double
    var currency: String
    var person: String

    enum CodingKeys: String, CodingKey {
        case id, date, day, onDate, merchant, title, note, category, direction, book, amount, spent, currency, person
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        if let intID = try? c.decode(Int.self, forKey: .id) {
            id = String(intID)
        } else if let strID = try? c.decode(String.self, forKey: .id), !strID.isEmpty {
            id = strID
        } else {
            id = UUID().uuidString
        }
        date = c.firstPresent(String.self, keys: [.date, .onDate, .day]) ?? ""
        merchant = c.firstPresent(String.self, keys: [.merchant, .title, .note]) ?? "记录"
        category = (try? c.decodeIfPresent(String.self, forKey: .category)) ?? ""
        direction = (try? c.decodeIfPresent(String.self, forKey: .direction)) ?? "支出"
        book = (try? c.decodeIfPresent(String.self, forKey: .book)) ?? "个人收支"
        note = (try? c.decodeIfPresent(String.self, forKey: .note)) ?? ""
        amount = c.firstPresent(Double.self, keys: [.amount, .spent]) ?? 0
        currency = ((try? c.decodeIfPresent(String.self, forKey: .currency)) ?? "JPY").uppercased()
        person = (try? c.decodeIfPresent(String.self, forKey: .person)) ?? ""
    }
}

struct OwnerFinanceBlock: Decodable, Equatable {
    var monthSpent: Double?
    var monthSpentByCurrency: [String: Double]
    var budgetTotal: Double
    var budgetRemaining: Double?
    var upcomingSubTotal: Double
    var currency: String
    var note: String
    var expenseNote: String
    var dailySeries: [EconomyDailyPoint]
    var categories: [EconomyCategory]
    var recentItems: [EconomyRecentItem]

    enum CodingKeys: String, CodingKey {
        case monthSpent, totalSpent, monthSpentByCurrency, budgetTotal, budgetRemaining
        case upcomingSubscriptionsTotal, subscriptionsMonth, currency, note, expenseNote, dailySeries, categories, recentItems, items
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        monthSpent = c.firstPresent(Double.self, keys: [.monthSpent, .totalSpent])
        monthSpentByCurrency = (try? c.decodeIfPresent([String: Double].self, forKey: .monthSpentByCurrency)) ?? [:]
        budgetTotal = (try? c.decodeIfPresent(Double.self, forKey: .budgetTotal)) ?? 0
        budgetRemaining = try? c.decodeIfPresent(Double.self, forKey: .budgetRemaining)
        upcomingSubTotal = c.firstPresent(Double.self, keys: [.upcomingSubscriptionsTotal, .subscriptionsMonth]) ?? 0
        currency = ((try? c.decodeIfPresent(String.self, forKey: .currency)) ?? "JPY").uppercased()
        note = (try? c.decodeIfPresent(String.self, forKey: .note)) ?? ""
        expenseNote = (try? c.decodeIfPresent(String.self, forKey: .expenseNote)) ?? ""
        dailySeries = (try? c.decodeIfPresent([EconomyDailyPoint].self, forKey: .dailySeries)) ?? []
        categories = (try? c.decodeIfPresent([EconomyCategory].self, forKey: .categories)) ?? []
        recentItems = c.firstPresent([EconomyRecentItem].self, keys: [.recentItems, .items]) ?? []
    }
}

struct DaigouBookBlock: Decodable, Equatable {
    var count: Int
    var paidByCurrency: [String: Double]
    var backByCurrency: [String: Double]
    var outstandingByCurrency: [String: Double]
    var paidMonthByCurrency: [String: Double]
    var items: [EconomyRecentItem]
    var note: String

    enum CodingKeys: String, CodingKey {
        case count, paidByCurrency, backByCurrency, outstandingByCurrency, paidMonthByCurrency, items, note
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        count = (try? c.decodeIfPresent(Int.self, forKey: .count)) ?? 0
        paidByCurrency = (try? c.decodeIfPresent([String: Double].self, forKey: .paidByCurrency)) ?? [:]
        backByCurrency = (try? c.decodeIfPresent([String: Double].self, forKey: .backByCurrency)) ?? [:]
        outstandingByCurrency = (try? c.decodeIfPresent([String: Double].self, forKey: .outstandingByCurrency)) ?? [:]
        paidMonthByCurrency = (try? c.decodeIfPresent([String: Double].self, forKey: .paidMonthByCurrency)) ?? [:]
        items = (try? c.decodeIfPresent([EconomyRecentItem].self, forKey: .items)) ?? []
        note = (try? c.decodeIfPresent(String.self, forKey: .note)) ?? ""
    }
}

struct BusinessBookBlock: Decodable, Equatable {
    var book: String
    var currency: String
    var profitJpy: Double?
    var received30d: Double
    var orders30d: Int
    var spent30d: Double
    var costMissing: Int
    var series: [EconomyDailyPoint]
    var categories: [EconomyCategory]
    var recentItems: [EconomyRecentItem]
    var gaps: [String]
    var note: String

    enum CodingKeys: String, CodingKey {
        case book, currency, profitJpy
        case received30d = "received_30d"
        case received30dCamel = "received30d"
        case received30D = "received30D"
        case orders30d = "orders_30d"
        case orders30dCamel = "orders30d"
        case orders30D = "orders30D"
        case spent30d = "spent_30d"
        case spent30dCamel = "spent30d"
        case spent30D = "spent30D"
        case costMissing, series, categories, recentItems, gaps, note
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        book = (try? c.decodeIfPresent(String.self, forKey: .book)) ?? ""
        currency = ((try? c.decodeIfPresent(String.self, forKey: .currency)) ?? "JPY").uppercased()
        profitJpy = try? c.decodeIfPresent(Double.self, forKey: .profitJpy)
        received30d = c.firstPresent(Double.self, keys: [.received30D, .received30dCamel, .received30d]) ?? 0
        orders30d = c.firstPresent(Int.self, keys: [.orders30D, .orders30dCamel, .orders30d]) ?? 0
        spent30d = c.firstPresent(Double.self, keys: [.spent30D, .spent30dCamel, .spent30d]) ?? 0
        costMissing = (try? c.decodeIfPresent(Int.self, forKey: .costMissing)) ?? 0
        series = (try? c.decodeIfPresent([EconomyDailyPoint].self, forKey: .series)) ?? []
        categories = (try? c.decodeIfPresent([EconomyCategory].self, forKey: .categories)) ?? []
        recentItems = (try? c.decodeIfPresent([EconomyRecentItem].self, forKey: .recentItems)) ?? []
        gaps = (try? c.decodeIfPresent([String].self, forKey: .gaps)) ?? []
        note = (try? c.decodeIfPresent(String.self, forKey: .note)) ?? ""
    }
}

struct ObservatoryBooks: Decodable, Equatable {
    var daigou: DaigouBookBlock?
    var partner: BusinessBookBlock?
    var own: BusinessBookBlock?
}

struct MercariFunnelStage: Decodable, Identifiable, Equatable {
    var stage: String
    var label: String
    var count: Int
    var amount: Double

    var id: String { stage.isEmpty ? label : stage }

    enum CodingKeys: String, CodingKey { case stage, id, label, name, count, amount, total }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        stage = c.firstPresent(String.self, keys: [.stage, .id]) ?? ""
        label = c.firstPresent(String.self, keys: [.label, .name]) ?? ""
        count = (try? c.decodeIfPresent(Int.self, forKey: .count)) ?? 0
        amount = c.firstPresent(Double.self, keys: [.amount, .total]) ?? 0
    }
}

struct MercariShopMine: Decodable, Equatable {
    var profitJpy: Double?
    var costMissing: Int

    enum CodingKeys: String, CodingKey { case profitJpy, costMissing }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        profitJpy = try? c.decodeIfPresent(Double.self, forKey: .profitJpy)
        costMissing = (try? c.decodeIfPresent(Int.self, forKey: .costMissing)) ?? 0
    }
}

struct MercariShopSummary: Decodable, Equatable {
    var mine: MercariShopMine?
    var netMissing: Int

    enum CodingKeys: String, CodingKey { case mine, netMissing }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        mine = try? c.decodeIfPresent(MercariShopMine.self, forKey: .mine)
        netMissing = (try? c.decodeIfPresent(Int.self, forKey: .netMissing)) ?? 0
    }
}

/// 严格对齐后端 /api/observatory/snapshot -> mercari_studio 真实契约（不再伪造 revenue_30d/profit_30d）。
struct MercariStudioBlock: Decodable, Equatable {
    var received30d: Double
    var purchases30d: Double
    var inTransitTotal: Double
    var settledCount: Int
    var dailySeries: [EconomyDailyPoint]
    var funnel: [MercariFunnelStage]
    var shop: MercariShopSummary?

    var awaitingShipmentCount: Int {
        funnel.first(where: { $0.stage == "awaiting_shipment" })?.count ?? 0
    }

    enum CodingKeys: String, CodingKey {
        case received30d = "received_30d"
        case received30dCamel = "received30d"
        case received30D = "received30D"
        case purchases30d = "purchases_30d"
        case purchases30dCamel = "purchases30d"
        case purchases30D = "purchases30D"
        case inTransitTotal, settledCount, dailySeries, funnel, shop
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        received30d = c.firstPresent(Double.self, keys: [.received30D, .received30dCamel, .received30d]) ?? 0
        purchases30d = c.firstPresent(Double.self, keys: [.purchases30D, .purchases30dCamel, .purchases30d]) ?? 0
        inTransitTotal = (try? c.decodeIfPresent(Double.self, forKey: .inTransitTotal)) ?? 0
        settledCount = (try? c.decodeIfPresent(Int.self, forKey: .settledCount)) ?? 0
        dailySeries = (try? c.decodeIfPresent([EconomyDailyPoint].self, forKey: .dailySeries)) ?? []
        funnel = (try? c.decodeIfPresent([MercariFunnelStage].self, forKey: .funnel)) ?? []
        shop = try? c.decodeIfPresent(MercariShopSummary.self, forKey: .shop)
    }
}

struct ProjectActivityDay: Decodable, Identifiable, Equatable {
    var date: String
    var count: Int
    var id: String { date }
    enum CodingKeys: String, CodingKey { case date, day, count, value }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        date = c.firstPresent(String.self, keys: [.date, .day]) ?? ""
        count = c.firstPresent(Int.self, keys: [.count, .value]) ?? 0
    }
}

struct ProjectMomentumItem: Decodable, Identifiable, Equatable {
    var id: String
    var slug: String
    var name: String
    var milestone: String
    var activeDays: Int
    var deliverables7d: Int
    var awaitingCount: Int
    var openCount: Int
    var openFailuresCount: Int
    var openNextCount: Int
    var failuresPreview: [String]
    var nextPreview: String
    var series: [ProjectActivityDay]
    var statusLabel: String
    var activityLabel: String

    enum CodingKeys: String, CodingKey {
        case id, slug, name, title, milestone, summary, nextStep
        case activeDays7d = "active_days_7d"
        case activeDays7dCamel = "activeDays7d"
        case activeDays7DCamel = "activeDays7D"
        case activeDays
        case deliverables7d = "deliverables_7d"
        case deliverables7dCamel = "deliverables7d"
        case deliverables7DCamel = "deliverables7D"
        case awaitingCount, openCount, openFailuresCount, openNextCount
        case failuresPreview, nextPreview, series, statusLabel, activityLabel
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let decodedName = c.firstPresent(String.self, keys: [.name, .title]) ?? "项目"
        name = decodedName
        slug = (try? c.decodeIfPresent(String.self, forKey: .slug)) ?? decodedName
        if let strID = try? c.decode(String.self, forKey: .id), !strID.isEmpty {
            id = strID
        } else if let intID = try? c.decode(Int.self, forKey: .id) {
            id = String(intID)
        } else {
            id = slug
        }
        milestone = c.firstPresent(String.self, keys: [.milestone, .summary, .nextStep]) ?? ""
        activeDays = c.firstPresent(Int.self, keys: [.activeDays7DCamel, .activeDays7dCamel, .activeDays7d, .activeDays]) ?? 0
        deliverables7d = c.firstPresent(Int.self, keys: [.deliverables7DCamel, .deliverables7dCamel, .deliverables7d]) ?? 0
        awaitingCount = (try? c.decodeIfPresent(Int.self, forKey: .awaitingCount)) ?? 0
        openCount = (try? c.decodeIfPresent(Int.self, forKey: .openCount)) ?? 0
        openFailuresCount = (try? c.decodeIfPresent(Int.self, forKey: .openFailuresCount)) ?? 0
        openNextCount = (try? c.decodeIfPresent(Int.self, forKey: .openNextCount)) ?? 0
        failuresPreview = (try? c.decodeIfPresent([String].self, forKey: .failuresPreview)) ?? []
        nextPreview = (try? c.decodeIfPresent(String.self, forKey: .nextPreview)) ?? ""
        series = (try? c.decodeIfPresent([ProjectActivityDay].self, forKey: .series)) ?? []
        statusLabel = (try? c.decodeIfPresent(String.self, forKey: .statusLabel)) ?? "常驻项目"
        activityLabel = (try? c.decodeIfPresent(String.self, forKey: .activityLabel)) ?? ""
    }
}

struct FleetNodeBrief: Decodable, Identifiable, Equatable {
    var id: String
    var name: String
    var online: Bool
    var subtitle: String

    enum CodingKeys: String, CodingKey { case id, name, online, role, subtitle }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = (try? c.decodeIfPresent(String.self, forKey: .id)) ?? UUID().uuidString
        name = (try? c.decodeIfPresent(String.self, forKey: .name)) ?? id
        online = (try? c.decodeIfPresent(Bool.self, forKey: .online)) ?? false
        subtitle = (try? c.decodeIfPresent(String.self, forKey: .role))
            ?? (try? c.decodeIfPresent(String.self, forKey: .subtitle))
            ?? ""
    }
}

struct FleetTelemetryBrief: Decodable, Equatable {
    var nodes: [FleetNodeBrief]
    enum CodingKeys: String, CodingKey { case nodes }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        nodes = (try? c.decodeIfPresent([FleetNodeBrief].self, forKey: .nodes)) ?? []
    }
}

struct ObservatorySnapshot: Decodable, Equatable {
    var generatedAt: String?
    var personalFinance: OwnerFinanceBlock?
    var companyFinance: OwnerFinanceBlock?
    var mercariStudio: MercariStudioBlock?
    var books: ObservatoryBooks?
    var projects: [ProjectMomentumItem]
    var fleet: FleetTelemetryBrief?

    enum CodingKeys: String, CodingKey {
        case generatedAt, personalFinance, personal, companyFinance, company, mercariStudio, mercari, books, projectsMomentum, projects, fleetTelemetry
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        generatedAt = try? c.decodeIfPresent(String.self, forKey: .generatedAt)
        personalFinance = c.firstPresent(OwnerFinanceBlock.self, keys: [.personalFinance, .personal])
        companyFinance = c.firstPresent(OwnerFinanceBlock.self, keys: [.companyFinance, .company])
        mercariStudio = c.firstPresent(MercariStudioBlock.self, keys: [.mercariStudio, .mercari])
        books = try? c.decodeIfPresent(ObservatoryBooks.self, forKey: .books)
        projects = c.firstPresent([ProjectMomentumItem].self, keys: [.projectsMomentum, .projects]) ?? []
        fleet = try? c.decodeIfPresent(FleetTelemetryBrief.self, forKey: .fleetTelemetry)
    }
}

// MARK: - 复盘与完整日页 (/api/day-page 全部板块)

struct DayPageWord: Decodable, Identifiable, Equatable {
    var at: String
    var text: String
    var wherePlace: String?

    var id: String { "\(at):\(text.prefix(24))" }
    enum CodingKeys: String, CodingKey { case at, text, wherePlace = "where" }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        at = (try? c.decodeIfPresent(String.self, forKey: .at)) ?? ""
        text = (try? c.decodeIfPresent(String.self, forKey: .text)) ?? ""
        wherePlace = try? c.decodeIfPresent(String.self, forKey: .wherePlace)
    }
}

struct DayPageJournal: Decodable, Identifiable, Equatable {
    var body: String
    var mood: String?
    var source: String?

    var id: String { String(body.prefix(40)) }
    enum CodingKeys: String, CodingKey { case body, mood, source }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        body = (try? c.decodeIfPresent(String.self, forKey: .body)) ?? ""
        mood = try? c.decodeIfPresent(String.self, forKey: .mood)
        source = try? c.decodeIfPresent(String.self, forKey: .source)
    }
}

struct DayPagePlace: Decodable, Identifiable, Equatable {
    var name: String
    var area: String?
    var arrived: String
    var departed: String?

    var id: String { "\(arrived):\(name)" }
    enum CodingKeys: String, CodingKey { case name, area, arrived, departed }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = (try? c.decodeIfPresent(String.self, forKey: .name)) ?? ""
        area = try? c.decodeIfPresent(String.self, forKey: .area)
        arrived = (try? c.decodeIfPresent(String.self, forKey: .arrived)) ?? ""
        departed = try? c.decodeIfPresent(String.self, forKey: .departed)
    }
}

struct DayPageMusicTrack: Decodable, Identifiable, Equatable {
    var title: String
    var artist: String
    var times: Int

    var id: String { "\(title):\(artist)" }
    enum CodingKeys: String, CodingKey { case title, artist, times }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? ""
        artist = (try? c.decodeIfPresent(String.self, forKey: .artist)) ?? ""
        times = (try? c.decodeIfPresent(Int.self, forKey: .times)) ?? 1
    }
}

struct DayPageMusic: Decodable, Equatable {
    var plays: Int
    var top: [DayPageMusicTrack]
    enum CodingKeys: String, CodingKey { case plays, top }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        plays = (try? c.decodeIfPresent(Int.self, forKey: .plays)) ?? 0
        top = (try? c.decodeIfPresent([DayPageMusicTrack].self, forKey: .top)) ?? []
    }
}

struct DayPageEvent: Decodable, Identifiable, Equatable {
    var title: String
    var detail: String
    var place: String
    var id: String { "\(title):\(place)" }
    enum CodingKeys: String, CodingKey { case title, detail, place }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? ""
        detail = (try? c.decodeIfPresent(String.self, forKey: .detail)) ?? ""
        place = (try? c.decodeIfPresent(String.self, forKey: .place)) ?? ""
    }
}

struct DayPagePerson: Decodable, Identifiable, Equatable {
    var name: String
    var summary: String
    var id: String { "\(name):\(summary.prefix(20))" }
    enum CodingKeys: String, CodingKey { case name, summary }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = (try? c.decodeIfPresent(String.self, forKey: .name)) ?? ""
        summary = (try? c.decodeIfPresent(String.self, forKey: .summary)) ?? ""
    }
}

struct DayPageMade: Decodable, Identifiable, Equatable {
    var project: String
    var title: String
    var id: String { "\(project):\(title)" }
}

struct DayPagePhotos: Decodable, Equatable {
    var count: Int
    var favorites: Int
    enum CodingKeys: String, CodingKey { case count, favorites }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        count = (try? c.decodeIfPresent(Int.self, forKey: .count)) ?? 0
        favorites = (try? c.decodeIfPresent(Int.self, forKey: .favorites)) ?? 0
    }
}

struct DayPageScreens: Decodable, Equatable {
    var computerMinutes: Int?
    var phoneMinutes: Int?
    var phoneTopApps: [String]

    enum CodingKeys: String, CodingKey { case computerMinutes, phoneMinutes, phoneTopApps }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        computerMinutes = try? c.decodeIfPresent(Int.self, forKey: .computerMinutes)
        phoneMinutes = try? c.decodeIfPresent(Int.self, forKey: .phoneMinutes)
        phoneTopApps = (try? c.decodeIfPresent([String].self, forKey: .phoneTopApps)) ?? []
    }
}

struct DayPageMoney: Decodable, Equatable {
    var totals: [String: [String: Double]]
    var items: [EconomyRecentItem]
    enum CodingKeys: String, CodingKey { case totals, items }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        totals = (try? c.decodeIfPresent([String: [String: Double]].self, forKey: .totals)) ?? [:]
        items = (try? c.decodeIfPresent([EconomyRecentItem].self, forKey: .items)) ?? []
    }
}

struct DayPageDecision: Decodable, Identifiable, Equatable {
    var project: String
    var text: String
    var id: String { "\(project):\(text.prefix(24))" }
}

struct DayPageDecided: Decodable, Equatable {
    var facts: Int
    var decisions: [DayPageDecision]
    enum CodingKeys: String, CodingKey { case facts, decisions }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        facts = (try? c.decodeIfPresent(Int.self, forKey: .facts)) ?? 0
        decisions = (try? c.decodeIfPresent([DayPageDecision].self, forKey: .decisions)) ?? []
    }
}

struct DayPageTechoFeedback: Decodable, Equatable {
    var verdict: String
    var note: String

    enum CodingKeys: String, CodingKey { case verdict, note }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        verdict = (try? c.decodeIfPresent(String.self, forKey: .verdict)) ?? ""
        note = (try? c.decodeIfPresent(String.self, forKey: .note)) ?? ""
    }
}

struct DayPageTechoChapter: Decodable, Identifiable, Equatable {
    var id: String
    var time: String
    var title: String
    var doing: String
    var guess: String
    var clues: [String]
    var feedback: DayPageTechoFeedback?

    enum CodingKeys: String, CodingKey { case id, time, title, doing, guess, clues, feedback }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        time = (try? c.decodeIfPresent(String.self, forKey: .time)) ?? ""
        title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? ""
        id = (try? c.decodeIfPresent(String.self, forKey: .id)) ?? "\(time):\(title)"
        doing = (try? c.decodeIfPresent(String.self, forKey: .doing)) ?? ""
        guess = (try? c.decodeIfPresent(String.self, forKey: .guess)) ?? ""
        clues = (try? c.decodeIfPresent([String].self, forKey: .clues)) ?? []
        feedback = try? c.decodeIfPresent(DayPageTechoFeedback.self, forKey: .feedback)
    }
}

struct DayPageTecho: Decodable, Equatable {
    var lead: String
    var chapters: [DayPageTechoChapter]
    var overallGuess: String
    var overallFeedback: DayPageTechoFeedback?

    enum CodingKeys: String, CodingKey {
        case lead, chapters, overallGuess, overallFeedback
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        lead = (try? c.decodeIfPresent(String.self, forKey: .lead)) ?? ""
        chapters = (try? c.decodeIfPresent([DayPageTechoChapter].self, forKey: .chapters)) ?? []
        overallGuess = (try? c.decodeIfPresent(String.self, forKey: .overallGuess)) ?? ""
        overallFeedback = try? c.decodeIfPresent(DayPageTechoFeedback.self, forKey: .overallFeedback)
    }
}

struct DayPageContent: Decodable, Equatable {
    var date: String
    var weekday: String
    var techo: DayPageTecho?
    var words: [DayPageWord]
    var journal: [DayPageJournal]
    var events: [DayPageEvent]
    var people: [DayPagePerson]
    var places: [DayPagePlace]
    var photos: DayPagePhotos?
    var music: DayPageMusic?
    var money: DayPageMoney?
    var screens: DayPageScreens?
    var made: [DayPageMade]
    var decided: DayPageDecided?
    var unavailable: [String: String]

    enum CodingKeys: String, CodingKey {
        case date, weekday, techo, words, journal, events, people, places, photos, music, money, screens, made, decided, unavailable
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        date = (try? c.decodeIfPresent(String.self, forKey: .date)) ?? ""
        weekday = (try? c.decodeIfPresent(String.self, forKey: .weekday)) ?? ""
        techo = try? c.decodeIfPresent(DayPageTecho.self, forKey: .techo)
        words = (try? c.decodeIfPresent([DayPageWord].self, forKey: .words)) ?? []
        journal = (try? c.decodeIfPresent([DayPageJournal].self, forKey: .journal)) ?? []
        events = (try? c.decodeIfPresent([DayPageEvent].self, forKey: .events)) ?? []
        people = (try? c.decodeIfPresent([DayPagePerson].self, forKey: .people)) ?? []
        places = (try? c.decodeIfPresent([DayPagePlace].self, forKey: .places)) ?? []
        photos = try? c.decodeIfPresent(DayPagePhotos.self, forKey: .photos)
        music = try? c.decodeIfPresent(DayPageMusic.self, forKey: .music)
        money = try? c.decodeIfPresent(DayPageMoney.self, forKey: .money)
        screens = try? c.decodeIfPresent(DayPageScreens.self, forKey: .screens)
        made = (try? c.decodeIfPresent([DayPageMade].self, forKey: .made)) ?? []
        decided = try? c.decodeIfPresent(DayPageDecided.self, forKey: .decided)
        unavailable = (try? c.decodeIfPresent([String: String].self, forKey: .unavailable)) ?? [:]
    }
}

struct DayPageResponse: Decodable, Equatable {
    var frozen: Bool
    var date: String
    var version: Int?
    var page: DayPageContent?

    enum CodingKeys: String, CodingKey { case frozen, date, version, page }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        frozen = (try? c.decodeIfPresent(Bool.self, forKey: .frozen)) ?? false
        version = try? c.decodeIfPresent(Int.self, forKey: .version)
        if let p = try? c.decodeIfPresent(DayPageContent.self, forKey: .page) {
            page = p
            date = (try? c.decodeIfPresent(String.self, forKey: .date)) ?? p.date
        } else {
            let fallback = try? DayPageContent(from: decoder)
            page = fallback
            date = (try? c.decodeIfPresent(String.self, forKey: .date)) ?? fallback?.date ?? ""
        }
    }
}

// MARK: - 邮箱 (/api/mailbox)

struct MailboxAccountInfo: Decodable, Identifiable, Equatable {
    var email: String
    var kind: String
    var needsReauth: Bool

    var id: String { email }
    enum CodingKeys: String, CodingKey { case email, kind, needsReauth }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        email = (try? c.decodeIfPresent(String.self, forKey: .email)) ?? ""
        kind = (try? c.decodeIfPresent(String.self, forKey: .kind)) ?? "gmail"
        needsReauth = (try? c.decodeIfPresent(Bool.self, forKey: .needsReauth)) ?? false
    }
}

struct MailboxMessageSummary: Decodable, Identifiable, Equatable {
    var id: String
    var account: String?
    var subject: String
    var from: String
    var date: String
    var snippet: String
    var unread: Bool
    var important: Bool
    var kind: String?

    enum CodingKeys: String, CodingKey { case id, account, subject, from, sender, date, receivedAt, snippet, summary, unread, isUnread, important, kind }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = (try? c.decodeIfPresent(String.self, forKey: .id)) ?? UUID().uuidString
        account = try? c.decodeIfPresent(String.self, forKey: .account)
        subject = (try? c.decodeIfPresent(String.self, forKey: .subject)) ?? "（无主题）"
        from = c.firstPresent(String.self, keys: [.from, .sender]) ?? ""
        date = c.firstPresent(String.self, keys: [.date, .receivedAt]) ?? ""
        snippet = c.firstPresent(String.self, keys: [.snippet, .summary]) ?? ""
        unread = c.firstPresent(Bool.self, keys: [.unread, .isUnread]) ?? false
        important = (try? c.decodeIfPresent(Bool.self, forKey: .important)) ?? false
        kind = try? c.decodeIfPresent(String.self, forKey: .kind)
    }

    var senderName: String {
        let head = from.split(separator: "<").first.map(String.init)?.trimmingCharacters(in: .whitespacesAndNewlines.union(CharacterSet(charactersIn: "\""))) ?? ""
        return head.isEmpty ? from : head
    }
}

struct MailboxListResponse: Decodable, Equatable {
    var filter: String
    var account: String?
    var accounts: [MailboxAccountInfo]
    var needsReauth: Bool
    var nextPage: String?
    var messages: [MailboxMessageSummary]
    var error: String?

    enum CodingKeys: String, CodingKey { case filter, account, accounts, needsReauth, nextPage, messages, error }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        filter = (try? c.decodeIfPresent(String.self, forKey: .filter)) ?? "useful"
        account = try? c.decodeIfPresent(String.self, forKey: .account)
        accounts = (try? c.decodeIfPresent([MailboxAccountInfo].self, forKey: .accounts)) ?? []
        needsReauth = (try? c.decodeIfPresent(Bool.self, forKey: .needsReauth)) ?? false
        nextPage = try? c.decodeIfPresent(String.self, forKey: .nextPage)
        messages = (try? c.decodeIfPresent([MailboxMessageSummary].self, forKey: .messages)) ?? []
        error = try? c.decodeIfPresent(String.self, forKey: .error)
    }
}

struct MailboxMessageDetail: Decodable, Identifiable, Equatable {
    var id: String
    var subject: String
    var from: String
    var to: String
    var date: String
    var text: String
    var html: String?
    var account: String?

    enum CodingKeys: String, CodingKey { case id, subject, from, to, date, text, body, html, safeHtml, account }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = (try? c.decodeIfPresent(String.self, forKey: .id)) ?? ""
        subject = (try? c.decodeIfPresent(String.self, forKey: .subject)) ?? "（无主题）"
        from = (try? c.decodeIfPresent(String.self, forKey: .from)) ?? ""
        to = (try? c.decodeIfPresent(String.self, forKey: .to)) ?? ""
        date = (try? c.decodeIfPresent(String.self, forKey: .date)) ?? ""
        text = c.firstPresent(String.self, keys: [.text, .body]) ?? ""
        html = c.firstPresent(String.self, keys: [.safeHtml, .html])
        account = try? c.decodeIfPresent(String.self, forKey: .account)
    }
}

// MARK: - 虹夏自留地 (/api/sanctuary/creations)

struct DeskWidgetAction: Codable, Identifiable, Equatable {
    var id: String
    var label: String
    var prompt: String
}

struct DeskChecklistItem: Codable, Identifiable, Equatable {
    var id: String
    var label: String
    var note: String?
    var qty: String?
}

struct DeskMetricItem: Codable, Identifiable, Equatable {
    var id: String
    var label: String
    var value: String
    var tone: String?
    var delta: String?
    var hint: String?
}

struct DeskCompareOption: Codable, Identifiable, Equatable {
    var id: String
    var title: String
    var badge: String?
    var price: String?
    var note: String?
    var pros: [String]?
    var cons: [String]?
    var url: String?
}

struct DeskScheduleBlock: Codable, Identifiable, Equatable {
    var id: String
    var time: String
    var title: String
    var note: String?
}

struct DeskBoardSection: Codable, Identifiable, Equatable {
    var id: String
    var type: String
    var title: String?
    var text: String?
    var allowAdd: Bool?
    var allowPick: Bool?
    var items: [DeskChecklistItem]?
    var metrics: [DeskMetricItem]?
    var options: [DeskCompareOption]?
    var blocks: [DeskScheduleBlock]?

    enum CodingKeys: String, CodingKey {
        case id, type, title, text, allowAdd, allowPick, items, options, blocks
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = (try? c.decode(String.self, forKey: .id)) ?? UUID().uuidString
        type = (try? c.decode(String.self, forKey: .type)) ?? "note"
        title = try? c.decodeIfPresent(String.self, forKey: .title)
        text = try? c.decodeIfPresent(String.self, forKey: .text)
        allowAdd = try? c.decodeIfPresent(Bool.self, forKey: .allowAdd)
        allowPick = try? c.decodeIfPresent(Bool.self, forKey: .allowPick)
        options = try? c.decodeIfPresent([DeskCompareOption].self, forKey: .options)
        blocks = try? c.decodeIfPresent([DeskScheduleBlock].self, forKey: .blocks)
        if type == "metrics" {
            metrics = try? c.decodeIfPresent([DeskMetricItem].self, forKey: .items)
            items = nil
        } else {
            items = try? c.decodeIfPresent([DeskChecklistItem].self, forKey: .items)
            metrics = nil
        }
    }
    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(id, forKey: .id)
        try c.encode(type, forKey: .type)
        try c.encodeIfPresent(title, forKey: .title)
        try c.encodeIfPresent(text, forKey: .text)
        try c.encodeIfPresent(allowAdd, forKey: .allowAdd)
        try c.encodeIfPresent(allowPick, forKey: .allowPick)
        if type == "metrics" {
            try c.encodeIfPresent(metrics, forKey: .items)
        } else {
            try c.encodeIfPresent(items, forKey: .items)
        }
        try c.encodeIfPresent(options, forKey: .options)
        try c.encodeIfPresent(blocks, forKey: .blocks)
    }
}

struct DeskWidgetSpec: Codable, Equatable {
    var title: String
    var subtitle: String?
    var label: String?
    var seconds: Int?
    var allowAdd: Bool?
    var allowPick: Bool?
    var checklistItems: [DeskChecklistItem]?
    var metricItems: [DeskMetricItem]?
    var options: [DeskCompareOption]?
    var blocks: [DeskScheduleBlock]?
    var sections: [DeskBoardSection]?
    var actions: [DeskWidgetAction]?

    enum CodingKeys: String, CodingKey {
        case title, subtitle, label, seconds, allowAdd, allowPick, items, options, blocks, sections, actions
    }
    init(title: String) {
        self.title = title
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        title = (try? c.decode(String.self, forKey: .title)) ?? "手头工具"
        subtitle = try? c.decodeIfPresent(String.self, forKey: .subtitle)
        label = try? c.decodeIfPresent(String.self, forKey: .label)
        seconds = try? c.decodeIfPresent(Int.self, forKey: .seconds)
        allowAdd = try? c.decodeIfPresent(Bool.self, forKey: .allowAdd)
        allowPick = try? c.decodeIfPresent(Bool.self, forKey: .allowPick)
        options = try? c.decodeIfPresent([DeskCompareOption].self, forKey: .options)
        blocks = try? c.decodeIfPresent([DeskScheduleBlock].self, forKey: .blocks)
        sections = try? c.decodeIfPresent([DeskBoardSection].self, forKey: .sections)
        actions = try? c.decodeIfPresent([DeskWidgetAction].self, forKey: .actions)
        if let m = try? c.decodeIfPresent([DeskMetricItem].self, forKey: .items), m.first?.value != nil {
            metricItems = m
            checklistItems = nil
        } else {
            checklistItems = try? c.decodeIfPresent([DeskChecklistItem].self, forKey: .items)
            metricItems = nil
        }
    }
    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(title, forKey: .title)
        try c.encodeIfPresent(subtitle, forKey: .subtitle)
        try c.encodeIfPresent(label, forKey: .label)
        try c.encodeIfPresent(seconds, forKey: .seconds)
        try c.encodeIfPresent(allowAdd, forKey: .allowAdd)
        try c.encodeIfPresent(allowPick, forKey: .allowPick)
        if let m = metricItems {
            try c.encode(m, forKey: .items)
        } else {
            try c.encodeIfPresent(checklistItems, forKey: .items)
        }
        try c.encodeIfPresent(options, forKey: .options)
        try c.encodeIfPresent(blocks, forKey: .blocks)
        try c.encodeIfPresent(sections, forKey: .sections)
        try c.encodeIfPresent(actions, forKey: .actions)
    }
}

struct DeskKitState: Codable, Equatable {
    var checked: [String: Bool]?
    var added: [DeskChecklistItem]?
    var selected: String?
    var done: [String: Bool]?
    var remaining: Int?
    var sections: [String: DeskKitState]?

    @discardableResult
    mutating func apply(_ change: Self, section: String? = nil) -> Self {
        if let section {
            var current = sections?[section] ?? Self()
            current.apply(change)
            sections = (sections ?? [:]).merging([section: current]) { _, new in new }
            return Self(sections: [section: change])
        }
        if let values = change.checked { checked = (checked ?? [:]).merging(values) { _, new in new } }
        if let values = change.added { added = (added ?? []) + values }
        if let value = change.selected { selected = value }
        if let values = change.done { done = (done ?? [:]).merging(values) { _, new in new } }
        if let value = change.remaining { remaining = value }
        return change
    }
}

struct SanctuaryCreation: Decodable, Identifiable, Equatable {
    var id: Int
    var slug: String
    var kind: String
    var title: String
    var nijikaWords: String
    var pinned: Bool
    var heart: Bool
    var shelfArea: String?
    var preview: Bool
    var seen: Bool
    var version: Int
    var placement: String
    var widgetType: String?
    var widgetSpec: DeskWidgetSpec?
    var isSample: Bool
    var updatedAt: String?
    var codeHtml: String?
    var readerScript: String?

    var isDeskKit: Bool {
        guard let wt = widgetType?.lowercased(), widgetSpec != nil else { return false }
        return ["checklist", "countdown", "metrics", "compare", "schedule", "board"].contains(wt)
    }

    var kindLabel: String {
        if isSample { return "内置示例" }
        switch kind {
        case "mini_tool": return "趁手小工具"
        case "interactive_note": return "互动手记"
        case "taste_board": return "品味陈列"
        case "surprise": return "小惊喜"
        default: return "小工具"
        }
    }

    enum CodingKeys: String, CodingKey {
        case id, slug, kind, title, nijikaWords, pinned, heart, userHeart, shelfArea, preview, seen, seenAt, version, placement, widgetType, widgetSpec, isSample, updatedAt, codeHtml, readerScript
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = (try? c.decodeIfPresent(Int.self, forKey: .id)) ?? 0
        slug = (try? c.decodeIfPresent(String.self, forKey: .slug)) ?? String(id)
        kind = (try? c.decodeIfPresent(String.self, forKey: .kind)) ?? "mini_tool"
        title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? "作品"
        nijikaWords = (try? c.decodeIfPresent(String.self, forKey: .nijikaWords)) ?? ""
        pinned = (try? c.decodeIfPresent(Bool.self, forKey: .pinned)) ?? false
        if let rating = try? c.decode(Int.self, forKey: .userHeart) {
            heart = rating > 0
        } else {
            heart = (try? c.decodeIfPresent(Bool.self, forKey: .heart)) ?? false
        }
        shelfArea = try? c.decodeIfPresent(String.self, forKey: .shelfArea)
        preview = (try? c.decode(Bool.self, forKey: .preview)) ?? false
        if let s = try? c.decodeIfPresent(Bool.self, forKey: .seen) {
            seen = s
        } else if let seenAt = try? c.decodeIfPresent(String.self, forKey: .seenAt) {
            seen = !seenAt.isEmpty
        } else {
            seen = true
        }
        version = (try? c.decodeIfPresent(Int.self, forKey: .version)) ?? 1
        placement = (try? c.decodeIfPresent(String.self, forKey: .placement)) ?? "library"
        widgetType = try? c.decodeIfPresent(String.self, forKey: .widgetType)
        widgetSpec = try? c.decodeIfPresent(DeskWidgetSpec.self, forKey: .widgetSpec)
        isSample = (try? c.decodeIfPresent(Bool.self, forKey: .isSample)) ?? false
        updatedAt = try? c.decodeIfPresent(String.self, forKey: .updatedAt)
        codeHtml = try? c.decodeIfPresent(String.self, forKey: .codeHtml)
        readerScript = try? c.decodeIfPresent(String.self, forKey: .readerScript)
    }
}
