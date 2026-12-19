import Foundation

// MARK: - 1. 主对话后台任务与模型选择 (/api/chat/side & /api/chat/models)

struct ChatBackgroundTask: Decodable, Identifiable, Equatable {
    var id: String
    var kind: String
    var title: String
    var project: String
    var state: String
    var statusLabel: String
    var stepLabel: String
    var progressPct: Int?
    var deliverableId: Int?
    var t3ThreadId: String?
    var t3EnvId: String?
    var round: Int?
    var updatedAt: String?

    enum CodingKeys: String, CodingKey {
        case id, taskId, key, kind, title, name, project, state, status, statusLabel, phase, stepLabel, detail, progressPct, pct, deliverableId, t3ThreadId, t3EnvId, round, updatedAt
    }

    init(id: String, kind: String = "", title: String, project: String = "", state: String = "running", statusLabel: String = "进行中", stepLabel: String = "", progressPct: Int? = nil, deliverableId: Int? = nil, t3ThreadId: String? = nil, t3EnvId: String? = nil, round: Int? = nil, updatedAt: String? = nil) {
        self.id = id
        self.kind = kind
        self.title = title
        self.project = project
        self.state = state
        self.statusLabel = statusLabel
        self.stepLabel = stepLabel
        self.progressPct = progressPct
        self.deliverableId = deliverableId
        self.t3ThreadId = t3ThreadId
        self.t3EnvId = t3EnvId
        self.round = round
        self.updatedAt = updatedAt
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        if let s = try? c.decodeIfPresent(String.self, forKey: .id), !s.isEmpty {
            id = s
        } else if let i = try? c.decodeIfPresent(Int.self, forKey: .id) {
            id = String(i)
        } else if let s = try? c.decodeIfPresent(String.self, forKey: .taskId), !s.isEmpty {
            id = s
        } else {
            id = (try? c.decodeIfPresent(String.self, forKey: .key)) ?? UUID().uuidString
        }
        kind = (try? c.decodeIfPresent(String.self, forKey: .kind)) ?? ""
        title = (try? c.decodeIfPresent(String.self, forKey: .title))
            ?? (try? c.decodeIfPresent(String.self, forKey: .name))
            ?? "后台任务"
        project = (try? c.decodeIfPresent(String.self, forKey: .project)) ?? ""
        state = (try? c.decodeIfPresent(String.self, forKey: .state))
            ?? (try? c.decodeIfPresent(String.self, forKey: .status))
            ?? "running"
        statusLabel = (try? c.decodeIfPresent(String.self, forKey: .statusLabel))
            ?? (try? c.decodeIfPresent(String.self, forKey: .phase))
            ?? "进行中"
        stepLabel = (try? c.decodeIfPresent(String.self, forKey: .stepLabel))
            ?? (try? c.decodeIfPresent(String.self, forKey: .detail))
            ?? ""
        if let p = try? c.decodeIfPresent(Double.self, forKey: .progressPct) {
            progressPct = max(0, min(100, Int(p.rounded())))
        } else if let p = try? c.decodeIfPresent(Double.self, forKey: .pct) {
            progressPct = max(0, min(100, Int(p.rounded())))
        } else {
            progressPct = nil
        }
        deliverableId = try? c.decodeIfPresent(Int.self, forKey: .deliverableId)
        t3ThreadId = try? c.decodeIfPresent(String.self, forKey: .t3ThreadId)
        t3EnvId = try? c.decodeIfPresent(String.self, forKey: .t3EnvId)
        round = try? c.decodeIfPresent(Int.self, forKey: .round)
        updatedAt = try? c.decodeIfPresent(String.self, forKey: .updatedAt)
    }
}

struct ChatDefaultModelMeta: Decodable, Equatable {
    var managed: Bool
    var resolvedModel: String
    var displayName: String
    var fallbacks: [String]

    enum CodingKeys: String, CodingKey {
        case managed, resolvedModel, displayName, fallbacks
    }

    init(managed: Bool = false, resolvedModel: String = "", displayName: String = "", fallbacks: [String] = []) {
        self.managed = managed
        self.resolvedModel = resolvedModel
        self.displayName = displayName
        self.fallbacks = fallbacks
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        managed = (try? c.decodeIfPresent(Bool.self, forKey: .managed)) ?? false
        resolvedModel = (try? c.decodeIfPresent(String.self, forKey: .resolvedModel)) ?? ""
        displayName = (try? c.decodeIfPresent(String.self, forKey: .displayName)) ?? ""
        fallbacks = (try? c.decodeIfPresent([String].self, forKey: .fallbacks)) ?? []
    }
}

struct ChatModelsResponse: Decodable, Equatable {
    var models: [String]
    var defaultModel: String
    var defaultMeta: ChatDefaultModelMeta?
    var error: String?

    enum CodingKeys: String, CodingKey {
        case models
        case defaultModel = "default"
        case defaultMeta
        case error
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        models = (try? c.decodeIfPresent([String].self, forKey: .models)) ?? []
        defaultModel = (try? c.decodeIfPresent(String.self, forKey: .defaultModel)) ?? ""
        defaultMeta = try? c.decodeIfPresent(ChatDefaultModelMeta.self, forKey: .defaultMeta)
        error = try? c.decodeIfPresent(String.self, forKey: .error)
    }
}

enum ChatEffortLevel: String, CaseIterable, Identifiable {
    case auto
    case fast
    case deep

    var id: String { rawValue }
    var title: String {
        switch self {
        case .auto: "自动"
        case .fast: "快答"
        case .deep: "深想"
        }
    }
    var apiValue: String? {
        switch self {
        case .auto: nil
        case .fast: "low"
        case .deep: "high"
        }
    }
}

// MARK: - 2. 拍板扩展：来信待办 / 到期约定 / 画像纠偏 / 交付详情

struct DecideMailTodoItem: Decodable, Identifiable, Equatable {
    var id: String
    var ids: [String]
    var domain: String
    var action: String
    var summary: String
    var due: String?
    var inDays: Int?
    var count: Int
    var account: String?

    // 数量、截止提示与提交的范围都取自当前卡片，不重查后来的同组新信。
    var completionTitle: String { ids.count > 1 ? "这 \(ids.count) 封都处理了" : "处理了" }
    var deadlineLabel: String? {
        guard let due, !due.isEmpty else { return nil }
        return ids.count > 1 ? "组内最早截止：\(due)" : due
    }

    enum CodingKeys: String, CodingKey { case id, ids, domain, action, summary, due, inDays, count, account }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let decodedIDs = (try? c.decodeIfPresent([String].self, forKey: .ids)) ?? []
        ids = decodedIDs
        if let s = try? c.decodeIfPresent(String.self, forKey: .id), !s.isEmpty {
            id = s
        } else if let i = try? c.decodeIfPresent(Int.self, forKey: .id) {
            id = String(i)
        } else {
            id = decodedIDs.first ?? UUID().uuidString
        }
        domain = (try? c.decodeIfPresent(String.self, forKey: .domain)) ?? ""
        action = (try? c.decodeIfPresent(String.self, forKey: .action)) ?? "待处理来信"
        summary = (try? c.decodeIfPresent(String.self, forKey: .summary)) ?? ""
        due = try? c.decodeIfPresent(String.self, forKey: .due)
        inDays = try? c.decodeIfPresent(Int.self, forKey: .inDays)
        count = (try? c.decodeIfPresent(Int.self, forKey: .count)) ?? max(1, decodedIDs.count)
        account = try? c.decodeIfPresent(String.self, forKey: .account)
    }
}

struct DecidePromiseItem: Decodable, Identifiable, Equatable {
    var id: Int
    var person: String
    var what: String
    var direction: String
    var inDays: Int?
    var due: String?

    enum CodingKeys: String, CodingKey { case id, person, what, direction, inDays, due }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = (try? c.decodeIfPresent(Int.self, forKey: .id)) ?? 0
        person = (try? c.decodeIfPresent(String.self, forKey: .person)) ?? ""
        what = (try? c.decodeIfPresent(String.self, forKey: .what)) ?? ""
        direction = (try? c.decodeIfPresent(String.self, forKey: .direction)) ?? "我答应的"
        inDays = try? c.decodeIfPresent(Int.self, forKey: .inDays)
        due = try? c.decodeIfPresent(String.self, forKey: .due)
    }
}

// 画像不是普通的待办拍板。不附带 share，也不把纠正原话发给其他动作。
enum PortraitDecision {
    case confirm, correct(String), drop

    var payload: [String: String]? {
        switch self {
        case .confirm: return ["verdict": "confirm"]
        case .drop: return ["verdict": "drop"]
        case .correct(let text):
            let words = text.trimmingCharacters(in: .whitespacesAndNewlines)
            return words.isEmpty ? nil : ["verdict": "correct", "words": words]
        }
    }
}

struct DecidePortraitQuote: Decodable, Equatable {
    var quote: String
}

struct DecidePortraitItem: Decodable, Identifiable, Equatable {
    var id: Int
    var facetLabel: String
    var text: String
    var quotes: [DecidePortraitQuote]

    enum CodingKeys: String, CodingKey { case id, facetLabel, text, quotes }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = (try? c.decodeIfPresent(Int.self, forKey: .id)) ?? 0
        facetLabel = (try? c.decodeIfPresent(String.self, forKey: .facetLabel)) ?? "对你的理解"
        text = (try? c.decodeIfPresent(String.self, forKey: .text)) ?? ""
        quotes = (try? c.decodeIfPresent([DecidePortraitQuote].self, forKey: .quotes)) ?? []
    }
}

struct DecideEvidence: Decodable, Equatable, Identifiable {
    var label: String
    var text: String
    var id: String { "\(label):\(text.prefix(24))" }

    enum CodingKeys: String, CodingKey { case label, text, summary }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        label = (try? c.decodeIfPresent(String.self, forKey: .label)) ?? "依据"
        text = (try? c.decodeIfPresent(String.self, forKey: .text))
            ?? (try? c.decodeIfPresent(String.self, forKey: .summary))
            ?? ""
    }
}

struct DeliverableScreenshot: Decodable, Identifiable, Equatable {
    var label: String
    var url: String
    var kind: String // before / after / single
    var id: String { "\(kind):\(url):\(label)" }

    enum CodingKeys: String, CodingKey { case label, title, url, path, src, kind, role }
    init(from decoder: Decoder) throws {
        if let s = try? decoder.singleValueContainer(), let raw = try? s.decode(String.self) {
            label = ""
            url = raw
            kind = "single"
            return
        }
        let c = try decoder.container(keyedBy: CodingKeys.self)
        label = (try? c.decodeIfPresent(String.self, forKey: .label))
            ?? (try? c.decodeIfPresent(String.self, forKey: .title))
            ?? ""
        url = (try? c.decodeIfPresent(String.self, forKey: .url))
            ?? (try? c.decodeIfPresent(String.self, forKey: .src))
            ?? (try? c.decodeIfPresent(String.self, forKey: .path))
            ?? ""
        kind = (try? c.decodeIfPresent(String.self, forKey: .kind))
            ?? (try? c.decodeIfPresent(String.self, forKey: .role))
            ?? "single"
    }
}

struct DeliverableDetailResponse: Decodable, Equatable {
    var deliverable: DevHandoff
    var diff: String

    enum CodingKeys: String, CodingKey { case deliverable, diff }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        deliverable = try c.decode(DevHandoff.self, forKey: .deliverable)
        diff = (try? c.decodeIfPresent(String.self, forKey: .diff)) ?? ""
    }
}

// MARK: - 3. 全景日历 (/api/space/calendar)

struct CalendarEventItem: Decodable, Identifiable, Equatable {
    var id: String
    var title: String
    var location: String
    var description: String
    var date: String
    var endDate: String
    var startTime: String
    var endTime: String
    var allDay: Bool
    var sourceLabel: String
    var editable: Bool

    enum CodingKeys: String, CodingKey {
        case id, title, location, description, date, endDate, startTime, endTime, startAt, allDay, sourceLabel, editable
    }
    init(id: String, title: String, location: String = "", description: String = "", date: String, endDate: String? = nil, startTime: String = "", endTime: String = "", allDay: Bool = false, sourceLabel: String = "箱庭", editable: Bool = true) {
        self.id = id
        self.title = title
        self.location = location
        self.description = description
        self.date = date
        self.endDate = endDate ?? date
        self.startTime = startTime
        self.endTime = endTime
        self.allDay = allDay
        self.sourceLabel = sourceLabel
        self.editable = editable
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        if let s = try? c.decodeIfPresent(String.self, forKey: .id) {
            id = s
        } else if let i = try? c.decodeIfPresent(Int.self, forKey: .id) {
            id = String(i)
        } else {
            id = UUID().uuidString
        }
        title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? "（无标题）"
        location = (try? c.decodeIfPresent(String.self, forKey: .location)) ?? ""
        description = (try? c.decodeIfPresent(String.self, forKey: .description)) ?? ""
        date = (try? c.decodeIfPresent(String.self, forKey: .date)) ?? ""
        endDate = (try? c.decodeIfPresent(String.self, forKey: .endDate)) ?? date
        let rawStart = (try? c.decodeIfPresent(String.self, forKey: .startTime)) ?? ""
        if !rawStart.isEmpty {
            startTime = rawStart
        } else if let iso = try? c.decodeIfPresent(String.self, forKey: .startAt),
                  let tIdx = iso.firstIndex(of: "T") {
            let afterT = iso[iso.index(after: tIdx)...]
            startTime = String(afterT.prefix(5))
        } else {
            startTime = ""
        }
        endTime = (try? c.decodeIfPresent(String.self, forKey: .endTime)) ?? ""
        allDay = (try? c.decodeIfPresent(Bool.self, forKey: .allDay)) ?? false
        sourceLabel = (try? c.decodeIfPresent(String.self, forKey: .sourceLabel)) ?? ""
        editable = (try? c.decodeIfPresent(Bool.self, forKey: .editable)) ?? false
    }
}

struct CalendarMarkerItem: Decodable, Identifiable, Equatable {
    var id: String
    var kind: String
    var title: String
    var badge: String

    var plan: String
    var displayTitle: String { plan.isEmpty ? title : "\(title) · \(plan)" }

    enum CodingKeys: String, CodingKey { case id, kind, title, label, badge, subtitle, amountText }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        title = (try? c.decodeIfPresent(String.self, forKey: .title))
            ?? (try? c.decodeIfPresent(String.self, forKey: .label))
            ?? ""
        kind = (try? c.decodeIfPresent(String.self, forKey: .kind)) ?? ""
        badge = (try? c.decodeIfPresent(String.self, forKey: .badge)) ?? kind
        var label = kind == "subscription" ? (try? c.decode(String.self, forKey: .subtitle)) ?? "" : ""
        if let amount = try? c.decode(String.self, forKey: .amountText), !amount.isEmpty {
            label = label.replacingOccurrences(of: amount, with: "")
        }
        label = label.trimmingCharacters(in: .whitespacesAndNewlines.union(CharacterSet(charactersIn: "·・")))
        plan = label == title ? "" : label
        id = (try? c.decodeIfPresent(String.self, forKey: .id)) ?? "\(kind):\(title)"
    }
}

struct CalendarMonthCell: Decodable, Identifiable, Equatable {
    var date: String
    var day: Int
    var inMonth: Bool
    var isToday: Bool
    var eventCount: Int
    var markerCount: Int

    var id: String { date }
    enum CodingKeys: String, CodingKey { case date, day, dayNum, inMonth, isCurrentMonth, isToday, eventCount, eventsCount, markerCount, markersCount, events, markers }
    init(date: String, day: Int, inMonth: Bool, isToday: Bool, eventCount: Int = 0, markerCount: Int = 0) {
        self.date = date
        self.day = day
        self.inMonth = inMonth
        self.isToday = isToday
        self.eventCount = eventCount
        self.markerCount = markerCount
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        date = (try? c.decodeIfPresent(String.self, forKey: .date)) ?? ""
        if let d = try? c.decodeIfPresent(Int.self, forKey: .day) {
            day = d
        } else if let s = try? c.decodeIfPresent(String.self, forKey: .dayNum), let d = Int(s) {
            day = d
        } else {
            day = Int(date.suffix(2)) ?? 0
        }
        inMonth = (try? c.decodeIfPresent(Bool.self, forKey: .inMonth))
            ?? (try? c.decodeIfPresent(Bool.self, forKey: .isCurrentMonth))
            ?? true
        isToday = (try? c.decodeIfPresent(Bool.self, forKey: .isToday)) ?? false
        let evs = (try? c.decodeIfPresent([CalendarEventItem].self, forKey: .events)) ?? []
        let mks = (try? c.decodeIfPresent([CalendarMarkerItem].self, forKey: .markers)) ?? []
        eventCount = (try? c.decodeIfPresent(Int.self, forKey: .eventCount))
            ?? (try? c.decodeIfPresent(Int.self, forKey: .eventsCount))
            ?? evs.count
        markerCount = (try? c.decodeIfPresent(Int.self, forKey: .markerCount))
            ?? (try? c.decodeIfPresent(Int.self, forKey: .markersCount))
            ?? mks.count
    }
}

struct CalendarAgendaDay: Decodable, Identifiable, Equatable {
    var date: String
    var weekdayLabel: String
    var relLabel: String
    var isToday: Bool
    var events: [CalendarEventItem]
    var markers: [CalendarMarkerItem]

    var id: String { date }
    enum CodingKeys: String, CodingKey { case date, weekdayLabel, relLabel, isToday, events, markers }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        date = (try? c.decodeIfPresent(String.self, forKey: .date)) ?? ""
        weekdayLabel = (try? c.decodeIfPresent(String.self, forKey: .weekdayLabel)) ?? ""
        relLabel = (try? c.decodeIfPresent(String.self, forKey: .relLabel)) ?? ""
        isToday = (try? c.decodeIfPresent(Bool.self, forKey: .isToday)) ?? false
        events = (try? c.decodeIfPresent([CalendarEventItem].self, forKey: .events)) ?? []
        markers = (try? c.decodeIfPresent([CalendarMarkerItem].self, forKey: .markers)) ?? []
    }
}

struct CalendarSelectedDetail: Decodable, Equatable {
    var date: String
    var events: [CalendarEventItem]
    var markers: [CalendarMarkerItem]

    enum CodingKeys: String, CodingKey { case date, events, markers }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        date = (try? c.decodeIfPresent(String.self, forKey: .date)) ?? ""
        events = (try? c.decodeIfPresent([CalendarEventItem].self, forKey: .events)) ?? []
        markers = (try? c.decodeIfPresent([CalendarMarkerItem].self, forKey: .markers)) ?? []
    }
}

struct PanoramicCalendarResponse: Decodable, Equatable {
    var today: String
    var month: String
    var selectedDate: String
    var cells: [CalendarMonthCell]
    var selectedDetail: CalendarSelectedDetail?
    var agenda7d: [CalendarAgendaDay]
    var fromSnapshot = false
    private(set) var googleNote: String?
    var sourceNote: String? { fromSnapshot ? "上次日历，尚未刷新" : googleNote }
    var emptyDayText: String { sourceNote == nil ? "这一天没有排定日程。" : "现有记录中未见日程。" }

    // 只读同步状态，不把账号和错误原文带进界面。
    private struct Sync: Decodable {
        struct Google: Decodable {
            struct Entry: Decodable {}
            var connected, stale: Bool?
            var lastSync: String?
            var accounts: [Entry]?
            var missingAccounts: [String]?
        }
        var google: Google?
    }

    enum CodingKeys: String, CodingKey {
        case today, month, selectedDate, cells, selectedDetail, sync
        case agenda7d = "agenda7d"
        case agenda7D = "agenda7D"
        case agenda7dSnake = "agenda_7d"
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        today = (try? c.decodeIfPresent(String.self, forKey: .today)) ?? HakoniwaModel.todayDateString()
        month = (try? c.decodeIfPresent(String.self, forKey: .month)) ?? String(today.prefix(7))
        selectedDate = (try? c.decodeIfPresent(String.self, forKey: .selectedDate)) ?? today
        if let g = (try? c.decode(Sync.self, forKey: .sync))?.google {
            let missing = g.missingAccounts?.isEmpty == false
            if g.connected == true {
                if g.stale == true || missing { googleNote = "Google 日历暂用上次记录" }
            } else if g.accounts?.isEmpty == false || g.lastSync?.isEmpty == false || missing {
                googleNote = "Google 日历暂未核实"
            }
        }
        cells = (try? c.decodeIfPresent([CalendarMonthCell].self, forKey: .cells)) ?? []
        selectedDetail = try? c.decodeIfPresent(CalendarSelectedDetail.self, forKey: .selectedDetail)
        agenda7d = (try? c.decodeIfPresent([CalendarAgendaDay].self, forKey: .agenda7D))
            ?? (try? c.decodeIfPresent([CalendarAgendaDay].self, forKey: .agenda7d))
            ?? (try? c.decodeIfPresent([CalendarAgendaDay].self, forKey: .agenda7dSnake))
            ?? []
    }
}

// MARK: - 4. 底册核对单 (/api/cellar/sheet)

struct CellarField: Decodable, Identifiable, Equatable {
    var label: String
    var value: String
    var id: String { "\(label):\(value)" }
}

struct CellarRecordItem: Decodable, Identifiable, Equatable {
    var id: String
    var title: String
    var subtitle: String
    var amountText: String
    var date: String

    enum CodingKeys: String, CodingKey { case id, title, merchant, name, subtitle, detail, category, amountText, amount, currency, value, date, onDate, at }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        if let s = try? c.decodeIfPresent(String.self, forKey: .id), !s.isEmpty {
            id = s
        } else if let i = try? c.decodeIfPresent(Int.self, forKey: .id) {
            id = String(i)
        } else {
            id = UUID().uuidString
        }
        title = (try? c.decodeIfPresent(String.self, forKey: .title))
            ?? (try? c.decodeIfPresent(String.self, forKey: .merchant))
            ?? (try? c.decodeIfPresent(String.self, forKey: .name))
            ?? "记录"
        subtitle = (try? c.decodeIfPresent(String.self, forKey: .subtitle))
            ?? (try? c.decodeIfPresent(String.self, forKey: .detail))
            ?? (try? c.decodeIfPresent(String.self, forKey: .category))
            ?? ""
        let rawAmountText = (try? c.decodeIfPresent(String.self, forKey: .amountText))
            ?? (try? c.decodeIfPresent(String.self, forKey: .value))
            ?? ""
        if !rawAmountText.isEmpty {
            amountText = rawAmountText
        } else if let num = try? c.decodeIfPresent(Double.self, forKey: .amount) {
            let curr = (try? c.decodeIfPresent(String.self, forKey: .currency)) ?? "JPY"
            amountText = SpaceMoneyFormat.format(num, currency: curr)
        } else {
            amountText = ""
        }
        date = (try? c.decodeIfPresent(String.self, forKey: .date))
            ?? (try? c.decodeIfPresent(String.self, forKey: .onDate))
            ?? (try? c.decodeIfPresent(String.self, forKey: .at))
            ?? ""
    }
}

struct CellarSheetResponse: Decodable, Equatable {
    var title: String
    var subtitle: String
    var summary: String
    var bodyText: String
    var fields: [CellarField]
    var items: [CellarRecordItem]

    enum CodingKeys: String, CodingKey { case title, subtitle, summary, bodyText, fields, items }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? "原件核对"
        subtitle = (try? c.decodeIfPresent(String.self, forKey: .subtitle)) ?? ""
        summary = (try? c.decodeIfPresent(String.self, forKey: .summary)) ?? ""
        bodyText = (try? c.decodeIfPresent(String.self, forKey: .bodyText)) ?? ""
        fields = (try? c.decodeIfPresent([CellarField].self, forKey: .fields)) ?? []
        items = (try? c.decodeIfPresent([CellarRecordItem].self, forKey: .items)) ?? []
    }
}

// MARK: - 5. 复盘四工作台模型 (/api/space/review/*)

struct ReviewDayBlock: Decodable, Identifiable, Equatable {
    var startTime: String
    var endTime: String
    var durationLabel: String
    var kind: String
    var badge: String
    var title: String
    var sub: String

    var id: String { "\(startTime)-\(endTime):\(title)" }
    enum CodingKeys: String, CodingKey { case startTime, endTime, durationLabel, kind, badge, title, sub }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        startTime = (try? c.decodeIfPresent(String.self, forKey: .startTime)) ?? ""
        endTime = (try? c.decodeIfPresent(String.self, forKey: .endTime)) ?? ""
        durationLabel = (try? c.decodeIfPresent(String.self, forKey: .durationLabel)) ?? ""
        kind = (try? c.decodeIfPresent(String.self, forKey: .kind)) ?? "general"
        badge = (try? c.decodeIfPresent(String.self, forKey: .badge)) ?? ""
        title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? ""
        sub = (try? c.decodeIfPresent(String.self, forKey: .sub)) ?? ""
    }
}

struct ReviewRibbonDay: Decodable, Identifiable, Equatable {
    var date: String
    var label: String
    var weekday: String
    var hasSignal: Bool

    var id: String { date }
    enum CodingKeys: String, CodingKey { case date, label, dayNum, weekday, hasSignal, hasData, active }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        date = (try? c.decodeIfPresent(String.self, forKey: .date)) ?? ""
        label = (try? c.decodeIfPresent(String.self, forKey: .label))
            ?? (try? c.decodeIfPresent(String.self, forKey: .dayNum))
            ?? String(date.suffix(2))
        weekday = (try? c.decodeIfPresent(String.self, forKey: .weekday)) ?? ""
        hasSignal = (try? c.decodeIfPresent(Bool.self, forKey: .hasSignal))
            ?? (try? c.decodeIfPresent(Bool.self, forKey: .hasData))
            ?? (try? c.decodeIfPresent(Bool.self, forKey: .active))
            ?? false
    }
}

struct DailyReviewResponse: Decodable, Equatable {
    var date: String
    var weekday: String
    var ribbon14d: [ReviewRibbonDay]
    var dayBlocks: [ReviewDayBlock]
    var summaryLine: String

    enum CodingKeys: String, CodingKey {
        case date, weekday
        case ribbon14d = "ribbon14d"
        case ribbon14D = "ribbon14D"
        case ribbon14dSnake = "ribbon_14d"
        case dayBlocks, summaryLine, headline
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        date = (try? c.decodeIfPresent(String.self, forKey: .date)) ?? ""
        weekday = (try? c.decodeIfPresent(String.self, forKey: .weekday)) ?? ""
        ribbon14d = (try? c.decodeIfPresent([ReviewRibbonDay].self, forKey: .ribbon14D))
            ?? (try? c.decodeIfPresent([ReviewRibbonDay].self, forKey: .ribbon14d))
            ?? (try? c.decodeIfPresent([ReviewRibbonDay].self, forKey: .ribbon14dSnake))
            ?? []
        dayBlocks = (try? c.decodeIfPresent([ReviewDayBlock].self, forKey: .dayBlocks)) ?? []
        summaryLine = (try? c.decodeIfPresent(String.self, forKey: .summaryLine))
            ?? (try? c.decodeIfPresent(String.self, forKey: .headline))
            ?? ""
    }
}

struct FootprintStop: Decodable, Identifiable, Equatable {
    var name: String
    var area: String
    var arrived: String
    var departed: String
    var durationLabel: String
    var lat: Double?
    var lon: Double?

    var id: String { "\(arrived):\(name)" }
    enum CodingKeys: String, CodingKey { case name, placeName, area, arrived, startTime, departed, endTime, durationLabel, lat, latitude, lon, lng, longitude }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = (try? c.decodeIfPresent(String.self, forKey: .name))
            ?? (try? c.decodeIfPresent(String.self, forKey: .placeName))
            ?? "停留点"
        area = (try? c.decodeIfPresent(String.self, forKey: .area)) ?? ""
        arrived = (try? c.decodeIfPresent(String.self, forKey: .arrived))
            ?? (try? c.decodeIfPresent(String.self, forKey: .startTime))
            ?? ""
        departed = (try? c.decodeIfPresent(String.self, forKey: .departed))
            ?? (try? c.decodeIfPresent(String.self, forKey: .endTime))
            ?? ""
        durationLabel = (try? c.decodeIfPresent(String.self, forKey: .durationLabel)) ?? ""
        lat = (try? c.decodeIfPresent(Double.self, forKey: .lat))
            ?? (try? c.decodeIfPresent(Double.self, forKey: .latitude))
        lon = (try? c.decodeIfPresent(Double.self, forKey: .lon))
            ?? (try? c.decodeIfPresent(Double.self, forKey: .lng))
            ?? (try? c.decodeIfPresent(Double.self, forKey: .longitude))
    }
}

struct FootprintSegment: Decodable, Identifiable, Equatable {
    var mode: String
    var points: [[Double]]
    var id: String { "\(mode):\(points.count):\(points.first?.first ?? 0)" }

    enum CodingKeys: String, CodingKey { case mode, kind, points, coords }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        mode = (try? c.decodeIfPresent(String.self, forKey: .mode))
            ?? (try? c.decodeIfPresent(String.self, forKey: .kind))
            ?? "walk"
        points = (try? c.decodeIfPresent([[Double]].self, forKey: .points))
            ?? (try? c.decodeIfPresent([[Double]].self, forKey: .coords))
            ?? []
    }
}

struct FootprintDaySummary: Decodable, Equatable {
    var distanceDisplay: String
    var stopCount: Int
    var stops: [FootprintStop]
    var segments: [FootprintSegment]
    var rawPoints: [[Double]]

    enum CodingKeys: String, CodingKey { case distanceDisplay, stopCount, stops, segments, points }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        distanceDisplay = (try? c.decodeIfPresent(String.self, forKey: .distanceDisplay)) ?? "0 km"
        stops = (try? c.decodeIfPresent([FootprintStop].self, forKey: .stops)) ?? []
        stopCount = (try? c.decodeIfPresent(Int.self, forKey: .stopCount)) ?? stops.count
        segments = (try? c.decodeIfPresent([FootprintSegment].self, forKey: .segments)) ?? []
        rawPoints = (try? c.decodeIfPresent([[Double]].self, forKey: .points)) ?? []
    }
}

struct FootprintOverlayTrail: Decodable, Identifiable, Equatable {
    var date: String
    var label: String
    var distanceM: Double
    var points: [[Double]]

    var id: String { date }
    enum CodingKeys: String, CodingKey { case date, label, distanceM, points }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        date = (try? c.decodeIfPresent(String.self, forKey: .date)) ?? ""
        label = (try? c.decodeIfPresent(String.self, forKey: .label)) ?? date
        distanceM = (try? c.decodeIfPresent(Double.self, forKey: .distanceM)) ?? 0
        points = (try? c.decodeIfPresent([[Double]].self, forKey: .points)) ?? []
    }
}

struct FootprintOverlay: Decodable, Equatable {
    var days: Int
    var trails: [FootprintOverlayTrail]
    var totalDistance14dDisplay: String

    enum CodingKeys: String, CodingKey { case days, trails, totalDistance14dDisplay }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        days = (try? c.decodeIfPresent(Int.self, forKey: .days)) ?? 1
        trails = (try? c.decodeIfPresent([FootprintOverlayTrail].self, forKey: .trails)) ?? []
        totalDistance14dDisplay = (try? c.decodeIfPresent(String.self, forKey: .totalDistance14dDisplay)) ?? ""
    }
}

struct FootprintsReviewResponse: Decodable, Equatable {
    var date: String
    var days: Int
    var selectedDay: FootprintDaySummary?
    var overlay: FootprintOverlay?

    enum CodingKeys: String, CodingKey { case date, days, selectedDay, overlay }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        date = (try? c.decodeIfPresent(String.self, forKey: .date)) ?? ""
        days = (try? c.decodeIfPresent(Int.self, forKey: .days)) ?? 1
        selectedDay = try? c.decodeIfPresent(FootprintDaySummary.self, forKey: .selectedDay)
        overlay = try? c.decodeIfPresent(FootprintOverlay.self, forKey: .overlay)
    }
}

struct RhythmRing: Decodable, Equatable {
    var label: String
    var measured: Bool
    var pct: Int
    var valueDisplay: String
    var targetDisplay: String

    enum CodingKeys: String, CodingKey { case label, measured, pct, valueDisplay, targetDisplay }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        label = (try? c.decodeIfPresent(String.self, forKey: .label)) ?? ""
        measured = (try? c.decodeIfPresent(Bool.self, forKey: .measured)) ?? false
        pct = (try? c.decodeIfPresent(Int.self, forKey: .pct)) ?? 0
        valueDisplay = (try? c.decodeIfPresent(String.self, forKey: .valueDisplay)) ?? "—"
        targetDisplay = (try? c.decodeIfPresent(String.self, forKey: .targetDisplay)) ?? ""
    }
}

struct RhythmVital: Decodable, Identifiable, Equatable {
    var label: String
    var value: String
    var id: String { label }
}

struct RhythmSeriesPoint: Decodable, Identifiable, Equatable {
    var date: String
    var label: String
    var steps: Double?
    var sleepHours: Double?
    var restingHr: Double?
    var hrvMs: Double?
    var macMinutes: Double?
    var phoneMinutes: Double?

    var id: String { date }
    enum CodingKeys: String, CodingKey { case date, label, steps, sleepHours, restingHr, hrvMs, macMinutes, phoneMinutes }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        date = (try? c.decodeIfPresent(String.self, forKey: .date)) ?? ""
        label = (try? c.decodeIfPresent(String.self, forKey: .label)) ?? String(date.suffix(5))
        steps = try? c.decodeIfPresent(Double.self, forKey: .steps)
        sleepHours = try? c.decodeIfPresent(Double.self, forKey: .sleepHours)
        restingHr = try? c.decodeIfPresent(Double.self, forKey: .restingHr)
        hrvMs = try? c.decodeIfPresent(Double.self, forKey: .hrvMs)
        macMinutes = try? c.decodeIfPresent(Double.self, forKey: .macMinutes)
        phoneMinutes = try? c.decodeIfPresent(Double.self, forKey: .phoneMinutes)
    }
}

struct RhythmSelectedDay: Decodable, Equatable {
    struct Rings: Decodable, Equatable {
        var focus: RhythmRing?
        var sleep: RhythmRing?
        var walk: RhythmRing?
    }
    var scorePct: Int?
    var nijikaNote: String
    var rings: Rings?
    var vitals: [RhythmVital]

    enum CodingKeys: String, CodingKey { case scorePct, nijikaNote, rings, vitals }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        scorePct = try? c.decodeIfPresent(Int.self, forKey: .scorePct)
        nijikaNote = (try? c.decodeIfPresent(String.self, forKey: .nijikaNote)) ?? ""
        rings = try? c.decodeIfPresent(Rings.self, forKey: .rings)
        vitals = (try? c.decodeIfPresent([RhythmVital].self, forKey: .vitals)) ?? []
    }
}

struct RhythmReviewResponse: Decodable, Equatable {
    var date: String
    var selectedDay: RhythmSelectedDay?
    var series: [RhythmSeriesPoint]

    enum CodingKeys: String, CodingKey { case date, selectedDay, series }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        date = (try? c.decodeIfPresent(String.self, forKey: .date)) ?? ""
        selectedDay = try? c.decodeIfPresent(RhythmSelectedDay.self, forKey: .selectedDay)
        series = (try? c.decodeIfPresent([RhythmSeriesPoint].self, forKey: .series)) ?? []
    }
}

struct ReviewSessionSummary: Decodable, Identifiable, Equatable {
    var id: Int
    var title: String
    var startTime: String
    var endTime: String
    var durationMinutes: Int
    var placeLabel: String
    var summary: String
    var reviewState: String

    enum CodingKeys: String, CodingKey { case id, title, startTime, endTime, durationMinutes, placeLabel, summary, reviewState }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = (try? c.decodeIfPresent(Int.self, forKey: .id)) ?? 0
        title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? "录音场次"
        startTime = (try? c.decodeIfPresent(String.self, forKey: .startTime)) ?? ""
        endTime = (try? c.decodeIfPresent(String.self, forKey: .endTime)) ?? ""
        durationMinutes = (try? c.decodeIfPresent(Int.self, forKey: .durationMinutes)) ?? 0
        placeLabel = (try? c.decodeIfPresent(String.self, forKey: .placeLabel)) ?? ""
        summary = (try? c.decodeIfPresent(String.self, forKey: .summary)) ?? ""
        reviewState = (try? c.decodeIfPresent(String.self, forKey: .reviewState)) ?? ""
    }
}

struct ReviewSessionTurn: Decodable, Identifiable, Equatable {
    var idx: Int?
    var speaker: String
    var text: String
    var time: String
    var chunkId: String
    var sentenceFrom: Int?

    var canPlayAudio: Bool {
        !chunkId.isEmpty && sentenceFrom != nil
    }

    var id: String {
        if let idx { return "turn-\(idx)-\(chunkId)-\(sentenceFrom ?? -1)" }
        return "\(time):\(speaker):\(text.prefix(24))"
    }

    enum CodingKeys: String, CodingKey {
        case idx, speaker, speakerLabel, text, time, timeLabel, at, chunkId, sentenceFrom, seqFrom
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        idx = try? c.decodeIfPresent(Int.self, forKey: .idx)
        speaker = (try? c.decodeIfPresent(String.self, forKey: .speakerLabel))
            ?? (try? c.decodeIfPresent(String.self, forKey: .speaker))
            ?? ""
        text = (try? c.decodeIfPresent(String.self, forKey: .text)) ?? ""
        time = (try? c.decodeIfPresent(String.self, forKey: .timeLabel))
            ?? (try? c.decodeIfPresent(String.self, forKey: .time))
            ?? (try? c.decodeIfPresent(String.self, forKey: .at))
            ?? ""
        chunkId = (try? c.decodeIfPresent(String.self, forKey: .chunkId)) ?? ""
        sentenceFrom = (try? c.decodeIfPresent(Int.self, forKey: .sentenceFrom))
            ?? (try? c.decodeIfPresent(Int.self, forKey: .seqFrom))
    }
}

struct ReviewSessionDetail: Decodable, Equatable {
    var id: Int
    var title: String
    var summary: String
    var turns: [ReviewSessionTurn]

    enum CodingKeys: String, CodingKey { case id, title, summary, turns }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = (try? c.decodeIfPresent(Int.self, forKey: .id)) ?? 0
        title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? "录音场次"
        summary = (try? c.decodeIfPresent(String.self, forKey: .summary)) ?? ""
        turns = (try? c.decodeIfPresent([ReviewSessionTurn].self, forKey: .turns)) ?? []
    }
}

struct ReviewSessionDetailEnvelope: Decodable, Equatable {
    var session: ReviewSessionDetail
}

struct ReviewSessionsResponse: Decodable, Equatable {
    var date: String
    var sessions: [ReviewSessionSummary]
    var voicesPending: Int

    enum CodingKeys: String, CodingKey { case date, sessions, voicesPending }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        date = (try? c.decodeIfPresent(String.self, forKey: .date)) ?? ""
        sessions = (try? c.decodeIfPresent([ReviewSessionSummary].self, forKey: .sessions)) ?? []
        voicesPending = (try? c.decodeIfPresent(Int.self, forKey: .voicesPending)) ?? 0
    }
}
