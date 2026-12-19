import Foundation

// MARK: - 壁纸与曲绘兜底

struct SpaceWallpaperMeta: Decodable, Equatable {
    var ok: Bool?
    var present: Bool
    var url: String?
    var updatedAt: String?
    var contentType: String?
    var bytes: Int?
}

struct SongArtSettings: Decodable, Equatable {
    struct Pinned: Decodable, Equatable {
        var url: String?
    }
    var ok: Bool?
    var pinned: Pinned?
}

// MARK: - 轻台面与伴随脉冲

struct DeskActionPayload: Decodable, Equatable {
    var kind: String?
    var itemId: Int?
    var slug: String?
}

struct LeadCompass: Decodable, Identifiable, Equatable {
    var id: String
    var markToken: String?
    var kicker: String?
    var title: String
    var whyNow: String?
    var halfStep: String?
    var nextLabel: String?
    var dossierSlug: String?
    var actionPayload: DeskActionPayload?

    var isPlaceholder: Bool {
        if id == "empty" || id == "calm-desk" { return true }
        let trimmed = title.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty || trimmed == "现在没有等你定的事"
    }
}

struct CuratedDeskCard: Decodable, Identifiable, Equatable {
    var id: String
    var markToken: String?
    var kind: String?
    var title: String
    var summary: String?
    var badge: String?
    var actionLabel: String?
    var actionPayload: DeskActionPayload?
}

struct DevHandoff: Decodable, Identifiable, Equatable {
    var deliverableId: Int
    var itemId: Int?
    var project: String?
    var title: String
    var taskTitle: String?
    var summary: String?
    var coderHand: String?
    var coderLabel: String?
    var state: String?
    var stateWords: String?
    var stateShort: String?
    var whyWaiting: String?
    var filesCount: Int?
    var checksWords: String?
    var reviewed: Bool?
    var reviewWords: String?
    var nijikaNote: String?
    var note: String?
    var canMerge: Bool?
    var canRevise: Bool?
    var canDiscard: Bool?
    var previewUrl: String?
    var diffStat: String?
    var filesChanged: [String]
    var screenshots: [DeliverableScreenshot]
    var reviewNote: String?

    var id: Int { deliverableId }
    var deskCardID: String { "ws:\(deliverableId)" }

    enum CodingKeys: String, CodingKey {
        case id, deliverableId, itemId, project, title, taskTitle, summary
        case coderHand, coderLabel, state, stateWords, stateShort, whyWaiting
        case filesCount, checksWords, reviewed, reviewWords, reviewNote, nijikaNote, note
        case canMerge, canRevise, canDiscard, previewUrl, diffStat, filesChanged, screenshots
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let rawDeliverable = try c.decodeIfPresent(Int.self, forKey: .deliverableId)
        let rawId = try c.decodeIfPresent(Int.self, forKey: .id)
        self.deliverableId = rawDeliverable ?? rawId ?? 0
        self.itemId = try c.decodeIfPresent(Int.self, forKey: .itemId)
        self.project = try c.decodeIfPresent(String.self, forKey: .project)
        self.title = (try c.decodeIfPresent(String.self, forKey: .title)) ?? "工坊改单"
        self.taskTitle = try c.decodeIfPresent(String.self, forKey: .taskTitle)
        self.summary = try c.decodeIfPresent(String.self, forKey: .summary)
        self.coderHand = try c.decodeIfPresent(String.self, forKey: .coderHand)
        self.coderLabel = try c.decodeIfPresent(String.self, forKey: .coderLabel)
        self.state = try c.decodeIfPresent(String.self, forKey: .state)
        self.stateWords = try c.decodeIfPresent(String.self, forKey: .stateWords)
        self.stateShort = try c.decodeIfPresent(String.self, forKey: .stateShort)
        self.whyWaiting = try c.decodeIfPresent(String.self, forKey: .whyWaiting)
        self.filesCount = try c.decodeIfPresent(Int.self, forKey: .filesCount)
        self.checksWords = try c.decodeIfPresent(String.self, forKey: .checksWords)
        self.reviewed = try c.decodeIfPresent(Bool.self, forKey: .reviewed)
        self.reviewWords = try c.decodeIfPresent(String.self, forKey: .reviewWords)
        self.reviewNote = try c.decodeIfPresent(String.self, forKey: .reviewNote)
        self.nijikaNote = try c.decodeIfPresent(String.self, forKey: .nijikaNote)
        self.note = try c.decodeIfPresent(String.self, forKey: .note)
        self.canMerge = try c.decodeIfPresent(Bool.self, forKey: .canMerge)
        self.canRevise = try c.decodeIfPresent(Bool.self, forKey: .canRevise)
        self.canDiscard = try c.decodeIfPresent(Bool.self, forKey: .canDiscard)
        self.previewUrl = try c.decodeIfPresent(String.self, forKey: .previewUrl)
        self.diffStat = try c.decodeIfPresent(String.self, forKey: .diffStat)
        self.filesChanged = (try? c.decodeIfPresent([String].self, forKey: .filesChanged)) ?? []
        self.screenshots = (try? c.decodeIfPresent([DeliverableScreenshot].self, forKey: .screenshots)) ?? []
    }
}

struct WorkshopStrip: Decodable, Equatable {
    var activeCount: Int?
    var items: [DevHandoff]

    enum CodingKeys: String, CodingKey { case activeCount, items }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.activeCount = try c.decodeIfPresent(Int.self, forKey: .activeCount)
        self.items = (try c.decodeIfPresent([DevHandoff].self, forKey: .items)) ?? []
    }
}

struct SpaceDeskManifest: Decodable, Equatable {
    var leadCompass: LeadCompass?
    var curatedCards: [CuratedDeskCard]
    var workshopStrip: WorkshopStrip?

    enum CodingKeys: String, CodingKey { case leadCompass, curatedCards, workshopStrip }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.leadCompass = try c.decodeIfPresent(LeadCompass.self, forKey: .leadCompass)
        self.curatedCards = (try c.decodeIfPresent([CuratedDeskCard].self, forKey: .curatedCards)) ?? []
        self.workshopStrip = try c.decodeIfPresent(WorkshopStrip.self, forKey: .workshopStrip)
    }
}

struct DesktopPinItem: Decodable, Identifiable, Equatable {
    var id: String
    var kind: String?
    var title: String?
    var device: String?
    var deferredAt: String?
}

struct DesktopPinsEnvelope: Decodable, Equatable {
    var ok: Bool?
    var desktopPins: [DesktopPinItem]?
}

struct SpaceDeskSnapshot: Decodable, Equatable {
    var version: Int
    var mode: String?
    var reasonNote: String
    var actor: String?
    var curatedBy: String
    var reasonHidden: Bool
    var cleared: Bool?
    var updatedAt: String?
    var awaitingHandoffs: [DevHandoff]
    var desktopPins: [DesktopPinItem]
    var manifest: SpaceDeskManifest
    // 只标记冷启动恢复的本地副本；在线响应重新解码时自然复位，不随接口传递。
    var fromSnapshot = false

    func sameEdition(as other: Self) -> Bool {
        version == other.version && updatedAt == other.updatedAt
    }

    var visibleReasonNote: String? {
        guard curatedBy != "system", !reasonHidden else { return nil }
        let trimmed = reasonNote.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? nil : trimmed
    }

    enum CodingKeys: String, CodingKey {
        case ok, version, mode, reasonNote, actor, curatedBy, reasonHidden, cleared, updatedAt, awaitingHandoffs, desktopPins, manifest
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        guard try c.decodeIfPresent(Bool.self, forKey: .ok) != false else { throw LifeFailure.decode }
        self.version = (try c.decodeIfPresent(Int.self, forKey: .version)) ?? 0
        self.mode = try c.decodeIfPresent(String.self, forKey: .mode)
        self.reasonNote = (try c.decodeIfPresent(String.self, forKey: .reasonNote)) ?? ""
        self.actor = try c.decodeIfPresent(String.self, forKey: .actor)
        self.curatedBy = (try c.decodeIfPresent(String.self, forKey: .curatedBy)) ?? (self.actor ?? "system")
        self.reasonHidden = (try c.decodeIfPresent(Bool.self, forKey: .reasonHidden)) ?? false
        self.cleared = try c.decodeIfPresent(Bool.self, forKey: .cleared)
        self.updatedAt = try c.decodeIfPresent(String.self, forKey: .updatedAt)
        self.awaitingHandoffs = (try c.decodeIfPresent([DevHandoff].self, forKey: .awaitingHandoffs)) ?? []
        self.desktopPins = (try c.decodeIfPresent([DesktopPinItem].self, forKey: .desktopPins)) ?? []
        self.manifest = try c.decode(SpaceDeskManifest.self, forKey: .manifest)
    }
}

struct ScheduleBrief: Decodable, Identifiable, Equatable {
    var isLocal: Bool? = nil
    var id: String
    var title: String
    var startAt: String
    var endAt: String?
    var allDay: Bool
    var location: String?
}

struct NijikaThoughtItem: Decodable, Identifiable, Equatable {
    var key: String
    var title: String
    var toSay: String
    var view: String
    var question: String

    var id: String { key.isEmpty ? "\(title):\(toSay.prefix(20))" : key }
    var displayLine: String {
        for cand in [question, toSay, view, title] where !cand.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return cand.trimmingCharacters(in: .whitespacesAndNewlines)
        }
        return ""
    }

    enum CodingKeys: String, CodingKey { case key, id, title, toSay, view, question, text }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        key = (try? c.decodeIfPresent(String.self, forKey: .key))
            ?? (try? c.decodeIfPresent(String.self, forKey: .id))
            ?? ""
        title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? ""
        toSay = (try? c.decodeIfPresent(String.self, forKey: .toSay))
            ?? (try? c.decodeIfPresent(String.self, forKey: .text))
            ?? ""
        view = (try? c.decodeIfPresent(String.self, forKey: .view)) ?? ""
        question = (try? c.decodeIfPresent(String.self, forKey: .question)) ?? ""
    }
}

struct CompanionPulse: Decodable, Equatable {
    struct Renewal: Decodable, Identifiable, Equatable {
        let key, kind, title, date, label: String
        var id: String { key }
    }

    private(set) var renewals: [Renewal] = []
    private(set) var renewalSource: String?
    private(set) var calendarSource: String?

    var calendarNote: String? {
        if fromSnapshot { return upcomingSchedule.isEmpty ? nil : "上次日程，尚未刷新" }
        switch calendarSource {
        case "unknown": return "Google 日历暂未核实"
        case "stale": return "Google 日历暂用上次记录"
        default: return nil
        }
    }
    var fromSnapshot = false

    var renewalNote: String? {
        if fromSnapshot {
            switch renewalSource {
            case "current": return renewals.isEmpty ? "上次未见近期续费，尚未刷新" : "上次记录，尚未刷新"
            case "stale": return "上次记录，年轮续费仍待更新"
            case "unknown": return "上次记录，年轮续费尚未核实"
            default: return "续费信息暂未更新"
            }
        }
        switch renewalSource {
        case "stale": return "年轮续费暂用上次记录"
        case "current": return nil
        default: return "年轮续费暂未核实"
        }
    }

    func cached(hasSession: Bool) -> Self {
        var result = self
        result.fromSnapshot = true
        if !hasSession { result.renewals = []; result.renewalSource = nil }
        return result
    }

    // 紧凑入口不能像今日页那样把整份旧列表和来源提示并排展示。
    var widgetCalendarNote: String? {
        if fromSnapshot { return "日程尚未刷新" }
        if upcomingSchedule.first?.isLocal == true { return nil }
        if let calendarNote { return calendarNote }
        return calendarSource == "current" || calendarSource == "unconfigured" ? nil : "日程尚未核实"
    }

    var upcomingSchedule: [ScheduleBrief]
    var nijikaThoughts: [NijikaThoughtItem]

    enum CodingKeys: String, CodingKey { case upcomingSchedule, nijikaThoughts, dueSoon, renewalSource, calendarSource }
    init(upcomingSchedule: [ScheduleBrief] = [], nijikaThoughts: [NijikaThoughtItem] = []) {
        self.upcomingSchedule = upcomingSchedule
        self.nijikaThoughts = nijikaThoughts
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        calendarSource = try? c.decode(String.self, forKey: .calendarSource)
        let due = try? c.decode([Renewal].self, forKey: .dueSoon)
        renewals = (due ?? []).filter { $0.kind == "renew" && !$0.key.isEmpty && !$0.title.isEmpty && !$0.date.isEmpty }
        renewalSource = due == nil ? "unknown" : (try? c.decode(String.self, forKey: .renewalSource))
        self.upcomingSchedule = (try? c.decodeIfPresent([ScheduleBrief].self, forKey: .upcomingSchedule)) ?? []
        self.nijikaThoughts = (try? c.decodeIfPresent([NijikaThoughtItem].self, forKey: .nijikaThoughts)) ?? []
    }
}

// MARK: - 待拍板事项 (/api/space/decide)

struct DecideOption: Decodable, Equatable {
    var label: String
    var does: String?
    var recommended: Bool?

    enum CodingKeys: String, CodingKey { case label, does, recommended }

    init(label: String, does: String? = nil, recommended: Bool? = nil) {
        self.label = label
        self.does = does
        self.recommended = recommended
    }

    init(from decoder: Decoder) throws {
        if let single = try? decoder.singleValueContainer(), let str = try? single.decode(String.self) {
            self.label = str
            self.does = nil
            self.recommended = nil
            return
        }
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.label = try c.decode(String.self, forKey: .label)
        self.does = try c.decodeIfPresent(String.self, forKey: .does)
        self.recommended = try c.decodeIfPresent(Bool.self, forKey: .recommended)
    }
}

struct DecideItemAction: Decodable, Equatable {
    var type: String?
    var deliverableId: Int?
    var environmentId: String?
    var threadId: String?
    var requestId: String?
    var options: [DecideOption]?
}

struct DecideButlerItem: Decodable, Identifiable, Equatable {
    var id: Int
    var key: String?
    var mode: String?
    var kind: String?
    var title: String
    var why: String?
    var did: String?
    var detail: String?
    var due: String?
    var status: String?
    var options: [DecideOption]?
    var action: DecideItemAction?
    var evidence: [DecideEvidence]?

    var isQuestion: Bool { action?.type == "inquire" }
    var allOptions: [DecideOption] {
        (options ?? action?.options ?? []).filter { !$0.label.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
    }
    var recommendedAnswerText: String {
        if let rec = allOptions.first(where: { $0.recommended == true })?.label {
            return rec
        }
        if let first = allOptions.first?.label {
            return first
        }
        let cleanTitle = title.trimmingCharacters(in: .whitespacesAndNewlines)
        return cleanTitle.isEmpty ? "确认" : cleanTitle
    }
    var t3JumpTarget: T3ThreadJumpTarget? {
        guard let actType = action?.type,
              actType.hasPrefix("t3_"),
              let tid = action?.threadId?.trimmingCharacters(in: .whitespacesAndNewlines),
              !tid.isEmpty else { return nil }
        return T3ThreadJumpTarget(
            threadId: tid,
            environmentId: action?.environmentId ?? "",
            title: title
        )
    }
    var isActionableOnDecide: Bool {
        if let key, key.hasPrefix("mail-todo:") { return false }
        if kind == "提醒", (action?.type == nil || action?.type == "none") { return false }
        return true
    }
}

struct LoopAskCard: Decodable, Identifiable, Equatable {
    var id: Int
    var kind: String?
    var state: String?
    var title: String
    var text: String?
    var options: [String]
    var recommend: Int?

    enum CodingKeys: String, CodingKey { case id, kind, state, title, text, options, recommend }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        if let intID = try? c.decode(Int.self, forKey: .id) {
            self.id = intID
        } else if let strID = try? c.decode(String.self, forKey: .id), let parsed = Int(strID) {
            self.id = parsed
        } else {
            self.id = 0
        }
        self.kind = try c.decodeIfPresent(String.self, forKey: .kind)
        self.state = try c.decodeIfPresent(String.self, forKey: .state)
        self.title = (try c.decodeIfPresent(String.self, forKey: .title)) ?? ""
        self.text = try c.decodeIfPresent(String.self, forKey: .text)
        self.options = (try c.decodeIfPresent([String].self, forKey: .options)) ?? []
        self.recommend = try c.decodeIfPresent(Int.self, forKey: .recommend)
    }
}

struct OutboxDraft: Decodable, Identifiable, Equatable {
    var id: Int
    var subject: String?
    var to: [String]
    var cc: [String]
    var account: String?
    var createdBy: String?
    var why: String?
    var body: String?
    var createdAt: String?

    enum CodingKeys: String, CodingKey { case id, subject, to, cc, account, createdBy, why, body, createdAt }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = try c.decode(Int.self, forKey: .id)
        self.subject = try c.decodeIfPresent(String.self, forKey: .subject)
        self.to = (try c.decodeIfPresent([String].self, forKey: .to)) ?? []
        self.cc = (try c.decodeIfPresent([String].self, forKey: .cc)) ?? []
        self.account = try c.decodeIfPresent(String.self, forKey: .account)
        self.createdBy = try c.decodeIfPresent(String.self, forKey: .createdBy)
        self.why = try c.decodeIfPresent(String.self, forKey: .why)
        self.body = try c.decodeIfPresent(String.self, forKey: .body)
        self.createdAt = try c.decodeIfPresent(String.self, forKey: .createdAt)
    }
}

struct SpaceDecideSnapshot: Decodable, Equatable {
    var sampledAt: String?
    var pending: [DecideButlerItem]
    var cards: [LoopAskCard]
    var drafts: [OutboxDraft]
    var mailTodo: [DecideMailTodoItem]
    var promises: [DecidePromiseItem]
    var portrait: [DecidePortraitItem]

    enum CodingKeys: String, CodingKey { case sampledAt, pending, cards, drafts, mailTodo, promises, portrait }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.sampledAt = try c.decodeIfPresent(String.self, forKey: .sampledAt)
        self.pending = (try? c.decodeIfPresent([DecideButlerItem].self, forKey: .pending)) ?? []
        self.cards = (try? c.decodeIfPresent([LoopAskCard].self, forKey: .cards)) ?? []
        self.drafts = (try? c.decodeIfPresent([OutboxDraft].self, forKey: .drafts)) ?? []
        self.mailTodo = (try? c.decodeIfPresent([DecideMailTodoItem].self, forKey: .mailTodo)) ?? []
        self.promises = (try? c.decodeIfPresent([DecidePromiseItem].self, forKey: .promises)) ?? []
        self.portrait = (try? c.decodeIfPresent([DecidePortraitItem].self, forKey: .portrait)) ?? []
    }
}

// MARK: - 手机本机「留回电脑看」集合（严禁发网络 hide 请求）

final class PhoneDeskDeferStore {
    static let key = "desk.deferredOnPhone"
    private let defaults: UserDefaults

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
    }

    static func token(version: Int, cardID: String) -> String {
        "\(version):\(cardID)"
    }

    var allTokens: Set<String> {
        Set(defaults.stringArray(forKey: Self.key) ?? [])
    }

    func isDeferred(version: Int, cardID: String) -> Bool {
        allTokens.contains(Self.token(version: version, cardID: cardID))
    }

    func deferOnPhone(version: Int, cardID: String) {
        let trimmed = cardID.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        var list = defaults.stringArray(forKey: Self.key) ?? []
        let tok = Self.token(version: version, cardID: trimmed)
        if !list.contains(tok) {
            list.append(tok)
        }
        if list.count > 200 {
            list = Array(list.suffix(200))
        }
        defaults.set(list, forKey: Self.key)
    }

    func takeBack(version: Int, cardID: String) {
        let token = Self.token(version: version, cardID: cardID)
        let list = defaults.stringArray(forKey: Self.key) ?? []
        if list.contains(token) { defaults.set(list.filter { $0 != token }, forKey: Self.key) }
    }

    // 手摆卡可以取任意 id。约定等拍板项的留回记录不是另一个卷宗的留回记录。
    static func appliesToCard(_ id: String, payload: DeskActionPayload?, dossier: String? = nil) -> Bool {
        guard dossier?.isEmpty == false || (payload?.kind == "open_dossier" && payload?.slug?.isEmpty == false)
        else { return true }
        return !["butler:", "ask:", "draft:", "mail:", "promise:", "ws:"].contains(where: id.hasPrefix)
    }

    func filterHandoffs(_ items: [DevHandoff], version: Int) -> [DevHandoff] {
        let set = allTokens
        return items.filter {
            !set.contains(Self.token(version: version, cardID: $0.deskCardID))
                && !set.contains(Self.token(version: version, cardID: String($0.deliverableId)))
        }
    }
}

// MARK: - 同一个 Hermes 虹夏主脑多会话对话 (/api/chat/*)

struct HerPresence: Decodable, Equatable {
    var online: Bool
    var ever: Bool?
    var lastSeenAt: String?
    var line: String

    enum CodingKeys: String, CodingKey { case online, ever, lastSeenAt, line }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.online = (try c.decodeIfPresent(Bool.self, forKey: .online)) ?? false
        self.ever = try c.decodeIfPresent(Bool.self, forKey: .ever)
        self.lastSeenAt = try c.decodeIfPresent(String.self, forKey: .lastSeenAt)
        self.line = (try c.decodeIfPresent(String.self, forKey: .line)) ?? ""
    }
}

struct ChatUnread: Decodable, Equatable {
    var threads: Int
}

struct ChatThreadSummary: Decodable, Identifiable, Equatable {
    var id: Int
    var title: String
    var model: String?
    var archived: Bool
    var updatedAt: String?
    var preview: String?
    var unread: Bool
    var pin: String?

    var displayTitle: String {
        let t = title.trimmingCharacters(in: .whitespacesAndNewlines)
        if !t.isEmpty { return t }
        let p = (preview ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        return p.isEmpty ? "新对话" : String(p.prefix(24))
    }

    enum CodingKeys: String, CodingKey {
        case id, title, model, archived, updatedAt, preview, unread, pin
    }

    init(id: Int, title: String = "", model: String? = nil, archived: Bool = false, updatedAt: String? = nil, preview: String? = nil, unread: Bool = false, pin: String? = nil) {
        self.id = id
        self.title = title
        self.model = model
        self.archived = archived
        self.updatedAt = updatedAt
        self.preview = preview
        self.unread = unread
        self.pin = pin
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = try c.decode(Int.self, forKey: .id)
        self.title = (try c.decodeIfPresent(String.self, forKey: .title)) ?? ""
        self.model = try c.decodeIfPresent(String.self, forKey: .model)
        self.archived = (try c.decodeIfPresent(Bool.self, forKey: .archived)) ?? false
        self.updatedAt = try c.decodeIfPresent(String.self, forKey: .updatedAt)
        self.preview = try c.decodeIfPresent(String.self, forKey: .preview)
        self.unread = (try c.decodeIfPresent(Bool.self, forKey: .unread)) ?? false
        self.pin = try c.decodeIfPresent(String.self, forKey: .pin)
    }
}

struct ChatThreadsResponse: Decodable, Equatable {
    var threads: [ChatThreadSummary]
    var pinned: [ChatThreadSummary]
    var more: Bool

    enum CodingKeys: String, CodingKey { case threads, pinned, more }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.threads = (try c.decodeIfPresent([ChatThreadSummary].self, forKey: .threads)) ?? []
        self.pinned = (try c.decodeIfPresent([ChatThreadSummary].self, forKey: .pinned)) ?? []
        self.more = (try c.decodeIfPresent(Bool.self, forKey: .more)) ?? false
    }
}

struct ChatThreadEnvelope: Decodable, Equatable {
    var thread: ChatThreadSummary
}

struct ChatThreadDetailResponse: Decodable, Equatable {
    var thread: ChatThreadSummary
    var messages: [ChatMessage]
    var hasMore: Bool
    var earliestId: Int?
    var pendingFollowup: Bool
    var presentationPending: Bool

    enum CodingKeys: String, CodingKey { case thread, messages, hasMore, earliestId, pendingFollowup, presentationPending }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        thread = try c.decode(ChatThreadSummary.self, forKey: .thread)
        messages = (try c.decodeIfPresent([ChatMessage].self, forKey: .messages)) ?? []
        hasMore = (try c.decodeIfPresent(Bool.self, forKey: .hasMore)) ?? false
        earliestId = try c.decodeIfPresent(Int.self, forKey: .earliestId)
        pendingFollowup = (try c.decodeIfPresent(Bool.self, forKey: .pendingFollowup)) ?? false
        presentationPending = try c.decodeIfPresent(Bool.self, forKey: .presentationPending) ?? false
    }
}

struct ChatStep: Decodable, Equatable {
    var label: String
    var ok: Bool

    enum CodingKeys: String, CodingKey { case label, ok }
    init(label: String, ok: Bool = true) {
        self.label = label
        self.ok = ok
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.label = (try c.decodeIfPresent(String.self, forKey: .label)) ?? ""
        self.ok = (try c.decodeIfPresent(Bool.self, forKey: .ok)) ?? true
    }
}

struct ChatWidgetOption: Decodable, Equatable, Identifiable {
    var label: String
    var value: String
    var description: String?
    var style: String?

    var id: String { "\(value):\(label)" }
}

struct ChatOpItem: Decodable, Equatable, Identifiable {
    var id: Int
    var title: String
    var state: String
    var canUndo: Bool?
}

struct ChatWidgetT3Target: Decodable, Equatable {
    var envId: String?
    var threadId: String?
    var requestId: String?
    var kind: String?
    var isApproval: Bool?
}

struct ChatPart: Decodable, Equatable {
    // 异常引用不能让整页历史解码失败。
    struct MessageReference: Decodable, Equatable {
        let value: Int?
        init(from decoder: Decoder) throws {
            value = try? decoder.singleValueContainer().decode(Int.self)
        }
    }
    // 非工坊消息也可能有数字 thread_id，不让它破坏整段历史。
    struct WorkshopKey: Decodable, Equatable {
        let value: String?
        init(from decoder: Decoder) throws {
            value = try? decoder.singleValueContainer().decode(String.self)
        }
    }
    var threadId: WorkshopKey?
    var envId: WorkshopKey?
    var messageId: MessageReference?
    var type: String
    var text: String?
    var fileId: String?
    var name: String?
    var label: String?
    var ok: Bool?
    var steps: [ChatStep]?
    var missed: Bool?
    var page: String?
    var slug: String?
    var target: String?
    var title: String?
    var key: String?
    var hint: String?
    var mime: String?
    var url: String?
    var src: String?
    // 对话内嵌交互选项卡（widget）与操作项（items）
    var id: String?
    var prompt: String?
    var helpText: String?
    var options: [ChatWidgetOption]?
    var allowCustom: Bool?
    var required: Bool?
    var questions: [ChatWidgetQuestion]?
    var mode: String?
    var minSelect: Int?
    var maxSelect: Int?
    var state: String?
    var chosen: String?
    var discussed: Bool?
    var reopenable: Bool?
    var deliveryDetail: String?
    var t3Target: ChatWidgetT3Target?
    var items: [ChatOpItem]?
    var places: ChatMapPlaces?
    var showHome: Bool?
    var subtitle: String?
}

struct ChatMessage: Decodable, Identifiable, Equatable {
    var id: Int
    var threadId: Int? = nil
    var parentId: Int?
    var role: String
    var speaker: String?
    var model: String?
    var parts: [ChatPart]
    var status: String
    var error: String?
    var createdAt: String?
    var mark: String?

    var plainText: String {
        let joined = parts.compactMap { $0.type == "text" ? $0.text : nil }.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
        if !joined.isEmpty { return joined }
        if status == "failed", let error, !error.isEmpty { return error }
        return ""
    }

    var originalRequestID: Int? {
        let references = parts.filter { $0.type == "reply_to" }
        guard role == "assistant", references.count == 1, let target = references.first?.messageId?.value,
              target > 0, target < id else { return nil }
        return target
    }

    var thinkingText: String? {
        let joined = parts.compactMap { $0.type == "thinking" ? $0.text : nil }.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
        return joined.isEmpty ? nil : joined
    }

    struct MediaAttachment: Equatable, Identifiable {
        enum Kind: String, Equatable {
            case image, audio, video, document
        }
        var id: String
        var path: String
        var name: String
        var mime: String
        var kind: Kind
    }

    var mediaAttachments: [MediaAttachment] {
        parts.compactMap { p in
            let pType = p.type.lowercased()
            guard ["image", "audio", "video", "voice", "file"].contains(pType) else { return nil }
            let path: String
            if let fid = p.fileId, !fid.isEmpty {
                path = "api/chat/files/\(fid)"
            } else if let raw = p.url ?? p.src, !raw.isEmpty {
                path = raw
            } else {
                return nil
            }
            let displayName = p.name ?? p.label ?? p.title ?? "附件"
            let mimeLow = (p.mime ?? "").lowercased()
            let kind = Self.classifyMediaKind(partType: pType, mime: mimeLow, name: displayName, path: path)
            return MediaAttachment(id: "\(pType):\(path)", path: path, name: displayName, mime: mimeLow, kind: kind)
        }
    }

    static func classifyMediaKind(partType: String, mime: String, name: String, path: String) -> MediaAttachment.Kind {
        if partType == "image" || mime.hasPrefix("image/") { return .image }
        if partType == "audio" || partType == "voice" || mime.hasPrefix("audio/") { return .audio }
        if partType == "video" || mime.hasPrefix("video/") { return .video }
        let ext = ((name as NSString).pathExtension.isEmpty ? (path as NSString).pathExtension : (name as NSString).pathExtension).lowercased()
        if ["png", "jpg", "jpeg", "webp", "gif", "heic", "heif"].contains(ext) { return .image }
        if ["mp3", "wav", "m4a", "aac", "ogg", "opus", "flac", "caf"].contains(ext) { return .audio }
        if ["mp4", "mov", "m4v", "webm"].contains(ext) { return .video }
        if path.contains("/nijika/drawings/") || path.contains("/atelier/images/") || path.contains("/gallery/media/") {
            return .image
        }
        return .document
    }

    var imageFileIDs: [String] {
        parts.compactMap { $0.type == "image" ? $0.fileId : nil }
    }

    var documentFiles: [(fileID: String, name: String)] {
        parts.compactMap { p in
            guard p.type == "file", let fid = p.fileId, !fid.isEmpty else { return nil }
            return (fileID: fid, name: p.name ?? p.label ?? "附件")
        }
    }

    var gotoTargets: [(target: String, label: String, workshop: T3ThreadJumpTarget?)] {
        parts.compactMap { p in
            guard p.type == "goto" || p.type == "mention" else { return nil }
            let t = p.page ?? p.target ?? p.slug ?? ""
            guard !t.isEmpty else { return nil }
            let label = p.label ?? p.title ?? p.name ?? t
            var workshop: T3ThreadJumpTarget?
            if p.type == "goto", p.page == "workshop",
               let env = p.envId?.value, !env.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
               let tid = p.threadId?.value, !tid.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                workshop = T3ThreadJumpTarget(threadId: tid, environmentId: env, title: label, openFullWorkbench: true)
            }
            return (target: t, label: label, workshop: workshop)
        }
    }

    var secretRequests: [ChatPart] {
        parts.filter { $0.type == "secret_request" }
    }

    var toolLabel: String? {
        parts.first(where: { $0.type == "tool" })?.label
    }

    var toolSteps: [ChatStep] {
        parts.first(where: { $0.type == "tool" })?.steps ?? []
    }

    var steers: [String] {
        parts.compactMap { $0.type == "steer" ? $0.text : nil }
    }

    var widgets: [ChatPart] {
        parts.filter { $0.type == "widget" && ($0.id?.isEmpty == false) }
    }

    var opItems: [ChatOpItem] {
        parts.filter { $0.type == "items" }.flatMap { $0.items ?? [] }
    }

    var pageSlugs: [(slug: String, title: String)] {
        parts.compactMap { part in
            guard part.type == "page", let slug = part.slug, !slug.isEmpty else { return nil }
            return (slug: slug, title: part.name ?? part.label ?? slug)
        }
    }

    /// 自然日标识 YYYY-MM-DD（用于长主对话自动插跨天日期分界线）
    var dayKey: String? {
        guard let createdAt, createdAt.count >= 10 else { return nil }
        return String(createdAt.prefix(10))
    }

    /// 轻柔时间戳 HH:mm
    var timeLabel: String? {
        guard let createdAt, createdAt.count >= 16, let tIdx = createdAt.firstIndex(of: "T") else { return nil }
        let start = createdAt.index(after: tIdx)
        guard let end = createdAt.index(start, offsetBy: 5, limitedBy: createdAt.endIndex) else { return nil }
        return String(createdAt[start..<end])
    }

    enum CodingKeys: String, CodingKey {
        case id, threadId, parentId, role, speaker, model, parts, status, error, createdAt, mark
    }

    init(id: Int, parentId: Int? = nil, role: String, parts: [ChatPart] = [], status: String = "done", error: String? = nil, createdAt: String? = nil, mark: String? = nil) {
        self.id = id
        self.parentId = parentId
        self.role = role
        self.parts = parts
        self.status = status
        self.error = error
        self.createdAt = createdAt
        self.mark = mark
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = try c.decode(Int.self, forKey: .id)
        self.threadId = try c.decodeIfPresent(Int.self, forKey: .threadId)
        self.parentId = try c.decodeIfPresent(Int.self, forKey: .parentId)
        self.role = (try c.decodeIfPresent(String.self, forKey: .role)) ?? "assistant"
        self.speaker = try c.decodeIfPresent(String.self, forKey: .speaker)
        self.model = try c.decodeIfPresent(String.self, forKey: .model)
        self.parts = (try c.decodeIfPresent([ChatPart].self, forKey: .parts)) ?? []
        self.status = (try c.decodeIfPresent(String.self, forKey: .status)) ?? "done"
        self.error = try c.decodeIfPresent(String.self, forKey: .error)
        self.createdAt = try c.decodeIfPresent(String.self, forKey: .createdAt)
        self.mark = try c.decodeIfPresent(String.self, forKey: .mark)
    }
}

struct ChatUploadedFile: Decodable, Identifiable, Equatable {
    var id: String
    var name: String
    var mime: String
    var size: Int
    var kind: String
}

struct ChatFileUploadEnvelope: Decodable {
    var file: ChatUploadedFile
}

// MARK: - /api/chat/* SSE 帧解码

struct ChatStartPayload: Decodable, Equatable {
    var thread: ChatThreadSummary
    var user: ChatMessage?
    var assistant: ChatMessage
}

struct ChatNijikaSnapshot: Decodable, Equatable {
    var messageId: Int
    var thinking: String
    var said: String
    var beats: [String]
    var status: String
    var text: String
    var steps: [ChatStep]
    var steers: [String]
    var screen: Bool

    enum CodingKeys: String, CodingKey { case messageId, thinking, said, beats, status, text, steps, steers, screen }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.messageId = (try c.decodeIfPresent(Int.self, forKey: .messageId)) ?? 0
        self.thinking = (try c.decodeIfPresent(String.self, forKey: .thinking)) ?? ""
        self.said = (try c.decodeIfPresent(String.self, forKey: .said)) ?? ""
        self.beats = (try c.decodeIfPresent([String].self, forKey: .beats)) ?? []
        self.status = (try c.decodeIfPresent(String.self, forKey: .status)) ?? ""
        self.text = (try c.decodeIfPresent(String.self, forKey: .text)) ?? ""
        self.steps = (try c.decodeIfPresent([ChatStep].self, forKey: .steps)) ?? []
        self.steers = (try c.decodeIfPresent([String].self, forKey: .steers)) ?? []
        self.screen = (try c.decodeIfPresent(Bool.self, forKey: .screen)) ?? false
    }
}

struct ChatDonePayload: Decodable, Equatable {
    var message: ChatMessage
}

struct ChatErrorPayload: Decodable, Equatable {
    var message: ChatMessage?
    var detail: String?
}

struct ChatTitlePayload: Decodable, Equatable {
    var threadId: Int
    var title: String
}

enum ChatSSEFrame: Equatable {
    case start(seq: Int?, payload: ChatStartPayload)
    case nijika(seq: Int?, snapshot: ChatNijikaSnapshot)
    case done(seq: Int?, message: ChatMessage)
    case error(seq: Int?, message: ChatMessage?, detail: String?)
    case title(seq: Int?, threadID: Int, title: String)

    var seq: Int? {
        switch self {
        case let .start(s, _), let .nijika(s, _), let .done(s, _), let .error(s, _, _), let .title(s, _, _):
            return s
        }
    }
}

enum ChatSSEDecoder {
    static func decode(_ event: SSEEvent) throws -> ChatSSEFrame? {
        guard let data = event.data.data(using: .utf8) else { return nil }
        switch event.event {
        case "start":
            return .start(seq: event.id, payload: try LifeJSON.decode(ChatStartPayload.self, from: data))
        case "nijika":
            return .nijika(seq: event.id, snapshot: try LifeJSON.decode(ChatNijikaSnapshot.self, from: data))
        case "done":
            return .done(seq: event.id, message: try LifeJSON.decode(ChatDonePayload.self, from: data).message)
        case "error":
            let err = try LifeJSON.decode(ChatErrorPayload.self, from: data)
            return .error(seq: event.id, message: err.message, detail: err.detail ?? err.message?.error)
        case "title":
            let t = try LifeJSON.decode(ChatTitlePayload.self, from: data)
            return .title(seq: event.id, threadID: t.threadId, title: t.title)
        default:
            return nil
        }
    }

    static func parseAll(_ rawStream: String) throws -> [ChatSSEFrame] {
        var parser = SSEParser()
        var out: [ChatSSEFrame] = []
        let lines = rawStream.components(separatedBy: "\n")
        for line in lines {
            if let ev = parser.consume(line), let frame = try decode(ev) {
                out.append(frame)
            }
        }
        return out
    }
}
