import Foundation

// MARK: - 箱庭 · iOS 端 T3 多机工坊契约与辅助路由（对齐 /api/t3/* 与 /t3-app/）

enum ProjectsSegment: String, CaseIterable, Identifiable, Hashable {
    case workshop
    case projects

    var id: String { rawValue }

    var title: String {
        switch self {
        case .workshop: "工坊"
        case .projects: "项目与验收"
        }
    }
}

struct T3ThreadJumpTarget: Identifiable, Equatable, Hashable {
    var threadId: String
    var environmentId: String = ""
    var title: String = ""
    var openFullWorkbench: Bool = false

    var id: String {
        "\(environmentId):\(threadId):\(openFullWorkbench ? "full" : "detail")"
    }
}

struct T3QuickComposeRequest: Identifiable, Equatable, Hashable {
    var id = UUID()
    var project: String = "箱庭"
    var environmentId: String = ""
    var initialPrompt: String = ""
}

enum T3WorkbenchURLBuilder {
    static let pathSafeCharacters = CharacterSet.alphanumerics.union(CharacterSet(charactersIn: "-._~"))

    static func encodeSegment(_ raw: String) -> String {
        raw.addingPercentEncoding(withAllowedCharacters: pathSafeCharacters) ?? raw
    }

    static func makeURL(origin: String, environmentId: String = "", threadId: String = "", isLight: Bool) -> URL? {
        let base = origin.trimmingCharacters(in: .whitespacesAndNewlines).trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard !base.isEmpty else { return nil }
        let appearance = isLight ? "light" : "dark"
        let cleanTid = threadId.trimmingCharacters(in: .whitespacesAndNewlines)
        let cleanEid = environmentId.trimmingCharacters(in: .whitespacesAndNewlines)
        let hashPath: String
        if !cleanTid.isEmpty && !cleanEid.isEmpty {
            hashPath = "/\(encodeSegment(cleanEid))/\(encodeSegment(cleanTid))"
        } else {
            hashPath = "/"
        }
        return URL(string: "\(base)/t3-app/?surface=ios&appearance=\(appearance)#\(hashPath)")
    }
}

enum T3TimeFormat {
    private static let isoWithFrac: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return f
    }()

    private static let isoPlain: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        return f
    }()

    static func parse(_ raw: String) -> Date? {
        let s = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !s.isEmpty else { return nil }
        return isoWithFrac.date(from: s) ?? isoPlain.date(from: s)
    }

    private static let clockFormatter: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "HH:mm"
        return f
    }()

    static func relative(_ raw: String, now: Date = Date()) -> String {
        guard let dt = parse(raw) else { return "" }
        let sec = max(0, Int(now.timeIntervalSince(dt).rounded()))
        if sec < 45 { return "刚刚" }
        if sec < 3600 { return "\(sec / 60) 分钟前" }
        if sec < 86_400 { return "\(sec / 3600) 小时前" }
        return "\(sec / 86_400) 天前"
    }

    static func shortClock(_ raw: String) -> String {
        guard let dt = parse(raw) else { return "" }
        return clockFormatter.string(from: dt)
    }

    static func elapsed(since raw: String, now: Date = Date()) -> String {
        guard let dt = parse(raw) else { return "" }
        let sec = max(0, Int(now.timeIntervalSince(dt)))
        if sec < 60 { return "\(sec)s" }
        let min = sec / 60
        let rem = sec % 60
        if min < 60 { return "\(min)m \(rem)s" }
        let hr = min / 60
        let remMin = min % 60
        return "\(hr)h \(remMin)m"
    }
}

struct T3DeviceChip: Identifiable, Equatable {
    var id: String
    var label: String
    var online: Bool
    var isPrimary: Bool
}

struct T3ProviderChoice: Identifiable, Equatable {
    var id: String
    var label: String
}

enum T3DeviceLabel {
    static func short(_ raw: String) -> String {
        let s = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if s.isEmpty { return "Kettu" }
        let low = s.lowercased()
        if low.contains("kettu") || low.contains("studio") { return "Studio · Kettu" }
        if s == "🐝" || low.contains("macbook") { return "MacBook 🐝" }
        if low.contains("oci") || low.contains("macmini") { return "OCI" }
        if low.contains("wsl") || low.contains("nijika") { return "WSL" }
        return s
    }
}

struct KettuAgentSummary: Decodable, Identifiable, Equatable {
    var id: String
    var name: String
    var status: String
    var isReady: Bool { status.lowercased() == "ready" }

    enum CodingKeys: String, CodingKey { case id, name, status }
    init(id: String, name: String = "", status: String = "ready") {
        self.id = id
        self.name = name.isEmpty ? id : name
        self.status = status
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = (try? c.decodeIfPresent(String.self, forKey: .id)) ?? ""
        self.name = (try? c.decodeIfPresent(String.self, forKey: .name)) ?? self.id
        self.status = (try? c.decodeIfPresent(String.self, forKey: .status)) ?? "unknown"
    }
}

struct WorkshopDeliverySummary: Decodable, Identifiable, Equatable {
    var environmentId: String
    var threadId: String
    var current: String
    var title: String
    var project: String
    var phase: String
    var label: String
    var reason: String
    var engine: String
    var waiting: Bool

    var id: String { "\(environmentId):\(threadId)" }
    var displayTitle: String { title.replacingOccurrences(of: "虹夏派活 · ", with: "") }
    var targetThreadId: String { current.isEmpty ? threadId : current }

    enum CodingKeys: String, CodingKey {
        case environmentId, threadId, current, title, project, phase, label, reason, engine, waiting
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.environmentId = (try? c.decodeIfPresent(String.self, forKey: .environmentId)) ?? ""
        self.threadId = (try? c.decodeIfPresent(String.self, forKey: .threadId)) ?? ""
        self.current = (try? c.decodeIfPresent(String.self, forKey: .current)) ?? ""
        self.title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? ""
        self.project = (try? c.decodeIfPresent(String.self, forKey: .project)) ?? ""
        self.phase = (try? c.decodeIfPresent(String.self, forKey: .phase)) ?? ""
        self.label = (try? c.decodeIfPresent(String.self, forKey: .label)) ?? ""
        self.reason = (try? c.decodeIfPresent(String.self, forKey: .reason)) ?? ""
        self.engine = (try? c.decodeIfPresent(String.self, forKey: .engine)) ?? "t3"
        self.waiting = (try? c.decodeIfPresent(Bool.self, forKey: .waiting)) ?? false
    }
}

// MARK: - /api/t3/overview

struct T3EnvironmentInfo: Decodable, Equatable {
    var id: String
    var label: String
    var version: String?

    enum CodingKeys: String, CodingKey { case id, label, version }

    init(id: String = "", label: String = "WSL T3", version: String? = nil) {
        self.id = id
        self.label = label
        self.version = version
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = (try? c.decodeIfPresent(String.self, forKey: .id)) ?? ""
        self.label = (try? c.decodeIfPresent(String.self, forKey: .label)) ?? "WSL T3"
        self.version = try? c.decodeIfPresent(String.self, forKey: .version)
    }
}

struct T3PeerStatus: Decodable, Identifiable, Equatable {
    var environmentId: String
    var label: String
    var connected: Bool
    var mode: String?
    var expiresAt: String?

    var id: String { environmentId }

    enum CodingKeys: String, CodingKey { case environmentId, label, connected, mode, expiresAt }

    init(environmentId: String, label: String, connected: Bool, mode: String? = nil, expiresAt: String? = nil) {
        self.environmentId = environmentId
        self.label = label
        self.connected = connected
        self.mode = mode
        self.expiresAt = expiresAt
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.environmentId = (try? c.decodeIfPresent(String.self, forKey: .environmentId)) ?? ""
        self.label = (try? c.decodeIfPresent(String.self, forKey: .label)) ?? self.environmentId
        self.connected = (try? c.decodeIfPresent(Bool.self, forKey: .connected)) ?? false
        self.mode = try? c.decodeIfPresent(String.self, forKey: .mode)
        self.expiresAt = try? c.decodeIfPresent(String.self, forKey: .expiresAt)
    }
}

struct T3PoolProvider: Decodable, Identifiable, Equatable {
    var provider: String
    var label: String
    var state: String
    var cooldownRemaining: String
    var todayOk: Int
    var lastError: String

    var id: String { provider.isEmpty ? label : provider }
    var isCooling: Bool { state.lowercased() == "cooling" }
    var displayLabel: String { label.isEmpty ? provider : label }

    enum CodingKeys: String, CodingKey { case provider, label, state, cooldownRemaining, todayOk, lastError }

    init(provider: String, label: String = "", state: String = "ready", cooldownRemaining: String = "", todayOk: Int = 0, lastError: String = "") {
        self.provider = provider
        self.label = label
        self.state = state
        self.cooldownRemaining = cooldownRemaining
        self.todayOk = todayOk
        self.lastError = lastError
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.provider = (try? c.decodeIfPresent(String.self, forKey: .provider)) ?? ""
        self.label = (try? c.decodeIfPresent(String.self, forKey: .label)) ?? ""
        self.state = (try? c.decodeIfPresent(String.self, forKey: .state)) ?? "ready"
        self.cooldownRemaining = (try? c.decodeIfPresent(String.self, forKey: .cooldownRemaining)) ?? ""
        self.todayOk = (try? c.decodeIfPresent(Int.self, forKey: .todayOk)) ?? 0
        self.lastError = (try? c.decodeIfPresent(String.self, forKey: .lastError)) ?? ""
    }
}

struct T3PoolSummary: Decodable, Equatable {
    var providers: [T3PoolProvider]

    enum CodingKeys: String, CodingKey { case providers }

    init(providers: [T3PoolProvider] = []) {
        self.providers = providers
    }

    init(from decoder: Decoder) throws {
        let c = try? decoder.container(keyedBy: CodingKeys.self)
        self.providers = (try? c?.decodeIfPresent([T3PoolProvider].self, forKey: .providers)) ?? []
    }
}

struct T3ProjectEntry: Decodable, Identifiable, Equatable {
    var projectId: String
    var environmentId: String
    var environmentLabel: String
    var title: String
    var project: String
    var workspace: String

    var id: String { "\(environmentId):\(projectId.isEmpty ? project : projectId)" }

    enum CodingKeys: String, CodingKey { case projectId, environmentId, environmentLabel, title, project, workspace }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.projectId = (try? c.decodeIfPresent(String.self, forKey: .projectId)) ?? ""
        self.environmentId = (try? c.decodeIfPresent(String.self, forKey: .environmentId)) ?? ""
        self.environmentLabel = (try? c.decodeIfPresent(String.self, forKey: .environmentLabel)) ?? ""
        self.title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? ""
        self.project = (try? c.decodeIfPresent(String.self, forKey: .project)) ?? ""
        self.workspace = (try? c.decodeIfPresent(String.self, forKey: .workspace)) ?? ""
    }
}

struct T3AnswerOption: Decodable, Equatable, Hashable {
    let label: String
    let value: String
    let description: String?
}

enum T3Answer: Equatable, ExpressibleByStringLiteral {
    case single(String)
    case multiple([String])

    init(stringLiteral value: String) { self = .single(value) }

    var wire: Any {
        switch self {
        case let .single(value): return value
        case let .multiple(values): return values
        }
    }

    var draft: String {
        switch self {
        case let .single(value): return value
        case let .multiple(values): return values.joined(separator: "\n")
        }
    }
}

struct T3PendingQuestion: Decodable, Identifiable, Equatable, Hashable {
    var questionId: String
    var header: String
    var question: String
    var optionItems: [T3AnswerOption]
    var multiSelect: Bool
    var required: Bool
    var minSelections: Int
    var canSelectNone: Bool
    var allowCustomAnswer: Bool
    var requiresFullForm: Bool

    var id: String { questionId.isEmpty ? question : questionId }

    enum CodingKeys: String, CodingKey {
        case id, header, question, options, optionItems, multiSelect, required, minSelections, allowCustomAnswer, requiresFullForm
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        questionId = try c.decodeIfPresent(String.self, forKey: .id) ?? ""
        header = try c.decodeIfPresent(String.self, forKey: .header) ?? ""
        question = try c.decodeIfPresent(String.self, forKey: .question) ?? ""
        // options 是旧版展示节选，不能据此构造答复。只有题内 option_items 携带原值。
        optionItems = try c.decodeIfPresent([T3AnswerOption].self, forKey: .optionItems) ?? []
        let legacyPreview = optionItems.isEmpty && c.contains(.options)
            && ((try? c.decode([String].self, forKey: .options))?.isEmpty != true)
        let fullForm = try c.decodeIfPresent(Bool.self, forKey: .requiresFullForm) ?? false
        requiresFullForm = fullForm || legacyPreview || Set(optionItems.map(\.value)).count != optionItems.count
        multiSelect = try c.decodeIfPresent(Bool.self, forKey: .multiSelect) ?? false
        let requiredFlag = try c.decodeIfPresent(Bool.self, forKey: .required)
        required = requiredFlag ?? true
        // ACP 的多选题未指定 required 时，必须提交这个键，但可明确选零项。
        canSelectNone = multiSelect && requiredFlag != true
        minSelections = try c.decodeIfPresent(Int.self, forKey: .minSelections) ?? 0
        allowCustomAnswer = try c.decodeIfPresent(Bool.self, forKey: .allowCustomAnswer) ?? true
    }

    func caption(for option: T3AnswerOption) -> String {
        var lines = [option.label]
        if let hint = option.description, !hint.isEmpty { lines.append(hint) }
        if optionItems.contains(where: { $0.label == option.label && $0.value != option.value }) {
            lines.append(String(reflecting: option.value))
        }
        return lines.joined(separator: "\n")
    }

    func accepts(_ answer: T3Answer?) -> Bool {
        guard let answer else { return !required }
        let values: [String]
        switch answer {
        case let .multiple(items) where multiSelect:
            if items.isEmpty { return canSelectNone }
            guard Set(items).count == items.count, items.count >= max(1, minSelections) else { return false }
            values = items
        case let .single(value) where !multiSelect:
            values = [value]
        default:
            return false
        }
        return values.allSatisfy { value in
            if optionItems.contains(where: { $0.value.utf8.elementsEqual(value.utf8) }) { return true }
            return allowCustomAnswer && !optionItems.contains { $0.label == value }
                && !value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        }
    }
}

struct T3PendingRequest: Decodable, Equatable, Hashable {
    var requestId: String
    var requestVersion: String = ""
    var isApproval: Bool = false
    var kind: String
    var title: String
    var prompt: String
    var detail: String
    var questions: [T3PendingQuestion]
    var options: [String]
    var userOnly: Bool
    var responseCapability: String

    var displayPrompt: String {
        for cand in [prompt, title, questions.first?.question ?? ""] {
            let trimmed = cand.trimmingCharacters(in: .whitespacesAndNewlines)
            if !trimmed.isEmpty { return trimmed }
        }
        return "这条会话正在等待你的确认或答复"
    }

    var effectiveOptions: [T3AnswerOption] { questions.first?.optionItems ?? [] }

    func acceptsAnswers(_ answers: [String: T3Answer]) -> Bool {
        !answers.isEmpty && Set(answers.keys).isSubset(of: Set(questions.map(\.questionId)))
            && questions.allSatisfy { $0.accepts(answers[$0.questionId]) }
    }

    // 只用看到的题目投递，不从当前活动轮次重新猜题或给无题号的输入补编号。
    var canRespond: Bool {
        guard !requestId.isEmpty, !requestVersion.isEmpty else { return false }
        if isApproval { return !prompt.isEmpty || !title.isEmpty || !detail.isEmpty }
        return !questions.isEmpty && questions.allSatisfy {
            !$0.questionId.isEmpty && !$0.question.isEmpty && !$0.requiresFullForm
                && ($0.allowCustomAnswer || !$0.optionItems.isEmpty)
        } && (options.isEmpty || questions.contains { !$0.optionItems.isEmpty })
            && Set(questions.map(\.questionId)).count == questions.count
    }

    func responseBody(environment: String, decision: String = "", answers: [String: T3Answer] = [:]) throws -> [String: Any] {
        guard canRespond, !environment.isEmpty,
              isApproval ? !decision.isEmpty && answers.isEmpty
                  : decision.isEmpty && acceptsAnswers(answers)
        else { throw LifeFailure.http(409, "请刷新工坊，核对当前问题。") }
        var body: [String: Any] = ["environment_id": environment, "request_id": requestId, "request_version": requestVersion]
        if isApproval { body["decision"] = decision } else { body["answers"] = answers.mapValues(\.wire) }
        return body
    }

    enum CodingKeys: String, CodingKey {
        case requestId, requestVersion, isApproval, kind, title, prompt, detail, questions, options, userOnly, responseCapability
    }

    init(
        requestId: String = "",
        kind: String = "",
        title: String = "",
        prompt: String = "",
        detail: String = "",
        questions: [T3PendingQuestion] = [],
        options: [String] = [],
        userOnly: Bool = false,
        responseCapability: String = ""
    ) {
        self.requestId = requestId
        self.kind = kind
        self.title = title
        self.prompt = prompt
        self.detail = detail
        self.questions = questions
        self.options = options
        self.userOnly = userOnly
        self.responseCapability = responseCapability
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.requestId = (try? c.decodeIfPresent(String.self, forKey: .requestId)) ?? ""
        self.requestVersion = (try? c.decodeIfPresent(String.self, forKey: .requestVersion)) ?? ""
        self.isApproval = (try? c.decodeIfPresent(Bool.self, forKey: .isApproval)) ?? false
        self.kind = (try? c.decodeIfPresent(String.self, forKey: .kind)) ?? ""
        self.title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? ""
        self.prompt = (try? c.decodeIfPresent(String.self, forKey: .prompt)) ?? ""
        self.detail = (try? c.decodeIfPresent(String.self, forKey: .detail)) ?? ""
        self.questions = (try? c.decodeIfPresent([T3PendingQuestion].self, forKey: .questions)) ?? []
        if let strs = try? c.decodeIfPresent([String].self, forKey: .options) {
            self.options = strs.filter { !$0.isEmpty }
        } else {
            self.options = []
        }
        self.userOnly = (try? c.decodeIfPresent(Bool.self, forKey: .userOnly)) ?? false
        self.responseCapability = (try? c.decodeIfPresent(String.self, forKey: .responseCapability)) ?? ""
    }
}

struct T3PullRequestLink: Decodable, Identifiable, Equatable, Hashable {
    var number: Int?
    var repository: String
    var url: String
    var state: String
    var watching: Bool

    var id: String { "\(repository)#\(number ?? 0):\(url)" }

    enum CodingKeys: String, CodingKey { case number, repository, url, state, watching }

    init(number: Int? = nil, repository: String = "", url: String = "", state: String = "", watching: Bool = false) {
        self.number = number
        self.repository = repository
        self.url = url
        self.state = state
        self.watching = watching
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.number = try? c.decodeIfPresent(Int.self, forKey: .number)
        self.repository = (try? c.decodeIfPresent(String.self, forKey: .repository)) ?? ""
        self.url = (try? c.decodeIfPresent(String.self, forKey: .url)) ?? ""
        self.state = (try? c.decodeIfPresent(String.self, forKey: .state)) ?? ""
        self.watching = (try? c.decodeIfPresent(Bool.self, forKey: .watching)) ?? false
    }
}

struct T3ThreadSummary: Decodable, Identifiable, Equatable, Hashable {
    var threadId: String
    var environmentId: String
    var environmentLabel: String
    var project: String
    var projectTitle: String
    var title: String
    var status: String
    var settled: Bool
    var archived: Bool
    var pinned: Bool
    var branch: String
    var worktreePath: String
    var provider: String
    var providerLabel: String
    var model: String
    var modelOptions: [String: String]
    var runtimeMode: String
    var interactionMode: String
    var pullRequests: [T3PullRequestLink]
    var runCount: Int
    var isDispatch: Bool
    var hasPendingRequest: Bool
    var pendingRequest: T3PendingRequest?
    var latestMessage: String
    var lastError: String
    var activeRunId: String
    var activeRunStartedAt: String
    var createdAt: String
    var updatedAt: String

    var id: String { "\(environmentId):\(threadId)" }

    var normalizedStatus: String { status.lowercased() }

    var isLive: Bool {
        ["running", "starting", "queued"].contains(normalizedStatus)
    }

    var isWaiting: Bool {
        normalizedStatus == "waiting" || hasPendingRequest || pendingRequest != nil
    }

    var isFailed: Bool {
        normalizedStatus == "failed" && !settled
    }

    enum Priority: String, CaseIterable {
        case attention = "等你处理"
        case live = "运行中"
    }

    var priority: Priority? {
        if needsAttention { return .attention }
        return isLive ? .live : nil
    }

    var needsAttention: Bool {
        (isWaiting || isFailed) && !settled
    }

    var isPlanMode: Bool {
        interactionMode.lowercased() == "plan"
    }

    var shortModelLabel: String {
        let raw = model.trimmingCharacters(in: .whitespacesAndNewlines)
        if raw.isEmpty { return providerLabel }
        let cleaned = raw
            .replacingOccurrences(of: "cpa/", with: "")
            .replacingOccurrences(of: "gemini-", with: "Gemini ")
            .replacingOccurrences(of: "claude-", with: "Claude ")
        if let bracket = cleaned.firstIndex(of: "[") {
            return String(cleaned[..<bracket])
        }
        return cleaned
    }

    var effortValue: String {
        modelOptions["thought_level"]
            ?? modelOptions["reasoningEffort"]
            ?? modelOptions["reasoning_effort"]
            ?? modelOptions["effort"]
            ?? ""
    }

    /// 详情页输入栏 `[cpu]` 旁展示的超短模型与思考档位标签（如 `4 Carbon · High`）。
    var compactModelBadge: String {
        let raw = model.trimmingCharacters(in: .whitespacesAndNewlines)
        var eff = effortValue.trimmingCharacters(in: .whitespacesAndNewlines)
        if raw.isEmpty {
            let p = providerLabel.trimmingCharacters(in: .whitespacesAndNewlines)
            if p.isEmpty { return "" }
            return eff.isEmpty ? p : "\(p) · \(Self.formatEffortLabel(eff))"
        }
        var base = raw
        if let slash = base.lastIndex(of: "/") {
            base = String(base[base.index(after: slash)...])
        }
        if let bracket = base.firstIndex(of: "[") {
            base = String(base[..<bracket])
        }
        base = base.trimmingCharacters(in: .whitespacesAndNewlines)
        for prefix in ["gemini-", "claude-"] {
            if base.lowercased().hasPrefix(prefix) {
                base = String(base.dropFirst(prefix.count))
                break
            }
        }
        var tokens = base.split(separator: "-").map(String.init)
        let effortSuffixes: Set<String> = ["low", "medium", "high", "xhigh", "max", "minimal", "none"]
        if let last = tokens.last, effortSuffixes.contains(last.lowercased()), tokens.count >= 2 {
            if eff.isEmpty { eff = last }
            tokens.removeLast()
        }
        var formatted: [String] = []
        var i = 0
        while i < tokens.count {
            let cur = tokens[i]
            if i + 1 < tokens.count,
               cur.allSatisfy(\.isNumber),
               tokens[i + 1].allSatisfy(\.isNumber),
               cur.count <= 2, tokens[i + 1].count <= 2 {
                formatted.append("\(cur).\(tokens[i + 1])")
                i += 2
                continue
            }
            let low = cur.lowercased()
            if low == "gpt" {
                formatted.append("GPT")
            } else if cur.first?.isLetter == true {
                formatted.append(cur.prefix(1).uppercased() + cur.dropFirst())
            } else {
                formatted.append(cur)
            }
            i += 1
        }
        let modelName = formatted.joined(separator: " ")
        if eff.isEmpty { return modelName }
        return "\(modelName) · \(Self.formatEffortLabel(eff))"
    }

    private static func formatEffortLabel(_ raw: String) -> String {
        switch raw.lowercased() {
        case "xhigh": return "XHigh"
        case "medium", "med": return "Med"
        case "high": return "High"
        case "low": return "Low"
        case "max": return "Max"
        case "minimal": return "Min"
        default: return raw.prefix(1).uppercased() + raw.dropFirst()
        }
    }

    var statusLabel: String {
        if isWaiting { return "等答复" }
        if settled && !isLive { return "已收尾" }
        switch normalizedStatus {
        case "running": return "进行中"
        case "starting": return "启动中"
        case "queued": return "排队中"
        case "failed": return "出错了"
        case "completed": return "刚跑完"
        case "interrupted": return "已中断"
        case "cancelled": return "已取消"
        default: return "待命"
        }
    }

    var deviceShortLabel: String {
        T3DeviceLabel.short(environmentLabel.isEmpty ? environmentId : environmentLabel)
    }

    var previewLine: String {
        if let req = pendingRequest {
            return req.displayPrompt
        }
        if isFailed && !lastError.isEmpty {
            return lastError
        }
        return latestMessage.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    var jumpTarget: T3ThreadJumpTarget {
        T3ThreadJumpTarget(threadId: threadId, environmentId: environmentId, title: title)
    }

    enum CodingKeys: String, CodingKey {
        case threadId, environmentId, environmentLabel, project, projectTitle, title, status
        case settled, archived, pinned, branch, worktreePath, provider, providerLabel, model
        case modelOptions, runtimeMode, interactionMode, pullRequests, runCount
        case isDispatch, hasPendingRequest, pendingRequest, latestMessage, lastError
        case activeRunId, activeRunStartedAt, createdAt, updatedAt
    }

    init(
        threadId: String,
        environmentId: String = "",
        environmentLabel: String = "WSL T3",
        project: String = "箱庭",
        projectTitle: String = "",
        title: String,
        status: String = "idle",
        settled: Bool = false,
        archived: Bool = false,
        pinned: Bool = false,
        branch: String = "",
        worktreePath: String = "",
        provider: String = "",
        providerLabel: String = "T3",
        model: String = "",
        modelOptions: [String: String] = [:],
        runtimeMode: String = "full-access",
        interactionMode: String = "default",
        pullRequests: [T3PullRequestLink] = [],
        runCount: Int = 0,
        isDispatch: Bool = false,
        hasPendingRequest: Bool = false,
        pendingRequest: T3PendingRequest? = nil,
        latestMessage: String = "",
        lastError: String = "",
        activeRunId: String = "",
        activeRunStartedAt: String = "",
        createdAt: String = "",
        updatedAt: String = ""
    ) {
        self.threadId = threadId
        self.environmentId = environmentId
        self.environmentLabel = environmentLabel
        self.project = project
        self.projectTitle = projectTitle.isEmpty ? project : projectTitle
        self.title = title
        self.status = status
        self.settled = settled
        self.archived = archived
        self.pinned = pinned
        self.branch = branch
        self.worktreePath = worktreePath
        self.provider = provider
        self.providerLabel = providerLabel
        self.model = model
        self.modelOptions = modelOptions
        self.runtimeMode = runtimeMode
        self.interactionMode = interactionMode
        self.pullRequests = pullRequests
        self.runCount = runCount
        self.isDispatch = isDispatch
        self.hasPendingRequest = hasPendingRequest
        self.pendingRequest = pendingRequest
        self.latestMessage = latestMessage
        self.lastError = lastError
        self.activeRunId = activeRunId
        self.activeRunStartedAt = activeRunStartedAt
        self.createdAt = createdAt
        self.updatedAt = updatedAt
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.threadId = (try? c.decodeIfPresent(String.self, forKey: .threadId)) ?? ""
        self.environmentId = (try? c.decodeIfPresent(String.self, forKey: .environmentId)) ?? ""
        self.environmentLabel = (try? c.decodeIfPresent(String.self, forKey: .environmentLabel)) ?? ""
        let proj = (try? c.decodeIfPresent(String.self, forKey: .project)) ?? "箱庭"
        self.project = proj.isEmpty ? "箱庭" : proj
        self.projectTitle = (try? c.decodeIfPresent(String.self, forKey: .projectTitle)) ?? self.project
        let rawTitle = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? ""
        self.title = rawTitle.isEmpty ? "未命名会话" : rawTitle
        self.status = (try? c.decodeIfPresent(String.self, forKey: .status)) ?? "idle"
        self.settled = (try? c.decodeIfPresent(Bool.self, forKey: .settled)) ?? false
        self.archived = (try? c.decodeIfPresent(Bool.self, forKey: .archived)) ?? false
        self.pinned = (try? c.decodeIfPresent(Bool.self, forKey: .pinned)) ?? false
        self.branch = (try? c.decodeIfPresent(String.self, forKey: .branch)) ?? ""
        self.worktreePath = (try? c.decodeIfPresent(String.self, forKey: .worktreePath)) ?? ""
        self.provider = (try? c.decodeIfPresent(String.self, forKey: .provider)) ?? ""
        self.providerLabel = (try? c.decodeIfPresent(String.self, forKey: .providerLabel)) ?? (self.provider.isEmpty ? "T3" : self.provider)
        self.model = (try? c.decodeIfPresent(String.self, forKey: .model)) ?? ""
        self.modelOptions = (try? c.decodeIfPresent([String: String].self, forKey: .modelOptions)) ?? [:]
        self.runtimeMode = (try? c.decodeIfPresent(String.self, forKey: .runtimeMode)) ?? "full-access"
        self.interactionMode = (try? c.decodeIfPresent(String.self, forKey: .interactionMode)) ?? "default"
        self.pullRequests = (try? c.decodeIfPresent([T3PullRequestLink].self, forKey: .pullRequests)) ?? []
        self.runCount = (try? c.decodeIfPresent(Int.self, forKey: .runCount)) ?? 0
        self.isDispatch = (try? c.decodeIfPresent(Bool.self, forKey: .isDispatch)) ?? false
        self.pendingRequest = try? c.decodeIfPresent(T3PendingRequest.self, forKey: .pendingRequest)
        self.hasPendingRequest = ((try? c.decodeIfPresent(Bool.self, forKey: .hasPendingRequest)) ?? false) || (self.pendingRequest != nil)
        self.latestMessage = (try? c.decodeIfPresent(String.self, forKey: .latestMessage)) ?? ""
        self.lastError = (try? c.decodeIfPresent(String.self, forKey: .lastError)) ?? ""
        self.activeRunId = (try? c.decodeIfPresent(String.self, forKey: .activeRunId)) ?? ""
        self.activeRunStartedAt = (try? c.decodeIfPresent(String.self, forKey: .activeRunStartedAt)) ?? ""
        self.createdAt = (try? c.decodeIfPresent(String.self, forKey: .createdAt)) ?? ""
        self.updatedAt = (try? c.decodeIfPresent(String.self, forKey: .updatedAt)) ?? ""
    }
}

struct T3OverviewResponse: Decodable, Equatable {
    static let defaultProjects = ["箱庭", "年轮", "抽卡工坊", "日谷自拼盒", "煤炉管家", "随手对话"]

    /// 严守年轮 ref：绝不把额度极少的 Codex 放入默认或候选自动顺位列表。
    static let safeProviderChoices: [T3ProviderChoice] = [
        T3ProviderChoice(id: "", label: "自动顺位"),
        T3ProviderChoice(id: "antigravity_hifumi", label: "AGY"),
        T3ProviderChoice(id: "grok", label: "Grok"),
        T3ProviderChoice(id: "cursor-cli", label: "Cursor"),
        T3ProviderChoice(id: "devin", label: "Devin"),
        T3ProviderChoice(id: "claudeAgent", label: "Claude"),
    ]

    var ok: Bool
    var engine: String
    var kettuOnline: Bool
    var kettuAgents: [KettuAgentSummary]
    var configured: Bool
    var reachable: Bool
    var primaryReachable: Bool
    var sampledAt: String
    var detail: String?
    var environment: T3EnvironmentInfo?
    var peers: [T3PeerStatus]
    var pool: T3PoolSummary?
    var projects: [T3ProjectEntry]
    var threads: [T3ThreadSummary]
    var deliveries: [WorkshopDeliverySummary]

    var deviceChips: [T3DeviceChip] {
        var out: [T3DeviceChip] = []
        if let env = environment, !env.id.isEmpty {
            out.append(T3DeviceChip(
                id: env.id,
                label: T3DeviceLabel.short(env.label),
                online: primaryReachable,
                isPrimary: true
            ))
        }
        for peer in peers where !peer.environmentId.isEmpty && !out.contains(where: { $0.id == peer.environmentId }) {
            out.append(T3DeviceChip(
                id: peer.environmentId,
                label: T3DeviceLabel.short(peer.label),
                online: peer.connected,
                isPrimary: false
            ))
        }
        return out
    }

    var knownProjectNames: [String] {
        var seen = Set<String>()
        var list: [String] = []
        for name in Self.defaultProjects + projects.map(\.project) {
            let trimmed = name.trimmingCharacters(in: .whitespacesAndNewlines)
            if !trimmed.isEmpty, seen.insert(trimmed).inserted {
                list.append(trimmed)
            }
        }
        return list
    }

    /// 按目标设备返回可选项目名（优先展示该设备真实登记的项目，保留通用默认项兜底）。
    func projectNames(for environmentId: String) -> [String] {
        let eid = environmentId.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !eid.isEmpty else { return knownProjectNames }
        let matched = projects.filter { $0.environmentId == eid }
        if matched.isEmpty { return knownProjectNames }
        var seen = Set<String>()
        var list: [String] = []
        for pr in matched {
            let name = (pr.project.isEmpty ? pr.title : pr.project).trimmingCharacters(in: .whitespacesAndNewlines)
            if !name.isEmpty, seen.insert(name).inserted {
                list.append(name)
            }
        }
        for fallback in ["随手对话"] + Self.defaultProjects {
            if seen.insert(fallback).inserted {
                list.append(fallback)
            }
        }
        return list
    }

    var providerChoices: [T3ProviderChoice] {
        var choices = [T3ProviderChoice(id: "", label: "自动顺位")]
        var seen: Set<String> = [""]
        for p in (pool?.providers ?? []) {
            let pid = p.provider.trimmingCharacters(in: .whitespacesAndNewlines)
            if pid.isEmpty || pid.lowercased().contains("codex") { continue }
            if seen.insert(pid).inserted {
                choices.append(T3ProviderChoice(id: pid, label: p.displayLabel))
            }
        }
        for fallback in Self.safeProviderChoices where !fallback.id.lowercased().contains("codex") {
            if seen.insert(fallback.id).inserted {
                choices.append(fallback)
            }
        }
        return choices
    }

    enum CodingKeys: String, CodingKey {
        case ok, engine, kettuOnline, kettuAgents, configured, reachable, primaryReachable, sampledAt, detail, environment, peers, pool, projects, threads, deliveries
    }

    init(
        ok: Bool = true,
        engine: String = "kettu",
        kettuOnline: Bool = false,
        kettuAgents: [KettuAgentSummary] = [],
        configured: Bool = true,
        reachable: Bool = true,
        primaryReachable: Bool? = nil,
        sampledAt: String = "",
        detail: String? = nil,
        environment: T3EnvironmentInfo? = nil,
        peers: [T3PeerStatus] = [],
        pool: T3PoolSummary? = nil,
        projects: [T3ProjectEntry] = [],
        threads: [T3ThreadSummary] = [],
        deliveries: [WorkshopDeliverySummary] = []
    ) {
        self.ok = ok
        self.engine = engine
        self.kettuOnline = kettuOnline
        self.kettuAgents = kettuAgents
        self.configured = configured
        self.reachable = reachable
        self.primaryReachable = primaryReachable ?? reachable
        self.sampledAt = sampledAt
        self.detail = detail
        self.environment = environment
        self.peers = peers
        self.pool = pool
        self.projects = projects
        self.threads = threads
        self.deliveries = deliveries
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = (try? c.decodeIfPresent(Bool.self, forKey: .ok)) ?? true
        self.engine = (try? c.decodeIfPresent(String.self, forKey: .engine)) ?? "t3"
        self.kettuOnline = (try? c.decodeIfPresent(Bool.self, forKey: .kettuOnline)) ?? false
        self.kettuAgents = (try? c.decodeIfPresent([KettuAgentSummary].self, forKey: .kettuAgents)) ?? []
        self.configured = (try? c.decodeIfPresent(Bool.self, forKey: .configured)) ?? true
        self.reachable = (try? c.decodeIfPresent(Bool.self, forKey: .reachable)) ?? false
        self.primaryReachable = (try? c.decodeIfPresent(Bool.self, forKey: .primaryReachable)) ?? self.reachable
        self.sampledAt = (try? c.decodeIfPresent(String.self, forKey: .sampledAt)) ?? ""
        self.detail = try? c.decodeIfPresent(String.self, forKey: .detail)
        self.environment = try? c.decodeIfPresent(T3EnvironmentInfo.self, forKey: .environment)
        self.peers = (try? c.decodeIfPresent([T3PeerStatus].self, forKey: .peers)) ?? []
        self.pool = try? c.decodeIfPresent(T3PoolSummary.self, forKey: .pool)
        self.projects = (try? c.decodeIfPresent([T3ProjectEntry].self, forKey: .projects)) ?? []
        self.threads = (try? c.decodeIfPresent([T3ThreadSummary].self, forKey: .threads)) ?? []
        self.deliveries = (try? c.decodeIfPresent([WorkshopDeliverySummary].self, forKey: .deliveries)) ?? []
    }
}

// MARK: - /api/t3/threads/{id} 与动作返回

struct T3DiffFile: Decodable, Identifiable, Equatable, Hashable {
    var path: String
    var status: String
    var additions: Int
    var deletions: Int
    var patch: String

    var id: String { path }

    var fileName: String {
        (path as NSString).lastPathComponent
    }

    var directoryPath: String {
        let dir = (path as NSString).deletingLastPathComponent
        return dir == "." ? "" : dir
    }

    enum CodingKeys: String, CodingKey { case path, status, additions, deletions, patch }

    init(path: String, status: String = "modified", additions: Int = 0, deletions: Int = 0, patch: String = "") {
        self.path = path
        self.status = status
        self.additions = additions
        self.deletions = deletions
        self.patch = patch
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.path = (try? c.decodeIfPresent(String.self, forKey: .path)) ?? ""
        self.status = (try? c.decodeIfPresent(String.self, forKey: .status)) ?? "modified"
        self.additions = (try? c.decodeIfPresent(Int.self, forKey: .additions)) ?? 0
        self.deletions = (try? c.decodeIfPresent(Int.self, forKey: .deletions)) ?? 0
        self.patch = (try? c.decodeIfPresent(String.self, forKey: .patch)) ?? ""
    }
}

struct T3GitSnapshot: Decodable, Equatable {
    var cwd: String
    var branch: String
    var status: String
    var diffStat: String
    var diffExcerpt: String
    var filesChanged: [String]
    var recentCommits: [String]
    var diffFiles: [T3DiffFile]
    var totalAdditions: Int
    var totalDeletions: Int

    var hasAnySummary: Bool {
        !filesChanged.isEmpty || !diffFiles.isEmpty || !diffStat.isEmpty || !diffExcerpt.isEmpty || !recentCommits.isEmpty
    }

    var effectiveFileCount: Int {
        max(diffFiles.count, filesChanged.count)
    }

    enum CodingKeys: String, CodingKey {
        case cwd, branch, status, diffStat, diffExcerpt, filesChanged, recentCommits
        case diffFiles, totalAdditions, totalDeletions
    }

    init(
        cwd: String = "",
        branch: String = "",
        status: String = "",
        diffStat: String = "",
        diffExcerpt: String = "",
        filesChanged: [String] = [],
        recentCommits: [String] = [],
        diffFiles: [T3DiffFile] = [],
        totalAdditions: Int = 0,
        totalDeletions: Int = 0
    ) {
        self.cwd = cwd
        self.branch = branch
        self.status = status
        self.diffStat = diffStat
        self.diffExcerpt = diffExcerpt
        self.filesChanged = filesChanged
        self.recentCommits = recentCommits
        self.diffFiles = diffFiles
        self.totalAdditions = totalAdditions
        self.totalDeletions = totalDeletions
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.cwd = (try? c.decodeIfPresent(String.self, forKey: .cwd)) ?? ""
        self.branch = (try? c.decodeIfPresent(String.self, forKey: .branch)) ?? ""
        self.status = (try? c.decodeIfPresent(String.self, forKey: .status)) ?? ""
        self.diffStat = (try? c.decodeIfPresent(String.self, forKey: .diffStat)) ?? ""
        self.diffExcerpt = (try? c.decodeIfPresent(String.self, forKey: .diffExcerpt)) ?? ""
        self.filesChanged = (try? c.decodeIfPresent([String].self, forKey: .filesChanged)) ?? []
        self.recentCommits = (try? c.decodeIfPresent([String].self, forKey: .recentCommits)) ?? []
        self.diffFiles = (try? c.decodeIfPresent([T3DiffFile].self, forKey: .diffFiles)) ?? []
        self.totalAdditions = (try? c.decodeIfPresent(Int.self, forKey: .totalAdditions)) ?? 0
        self.totalDeletions = (try? c.decodeIfPresent(Int.self, forKey: .totalDeletions)) ?? 0
    }
}

struct T3StartDraft: Equatable {
    var project: String
    var prompt: String
    var environmentID = ""
    var provider = ""
    var model = ""
    var modelOptions: [String: String] = [:]
    var interactionMode = "default"
    var runtimeMode = "full-access"
    var worktree = true
    var injectCapsule = true
    var attachments: [T3MessageAttachment] = []

    func payload(initialMessageID: String) -> [String: Any] {
        var body: [String: Any] = [
            "project": project.isEmpty ? "箱庭" : project,
            "prompt": prompt,
            "initial_message_id": initialMessageID,
            "worktree": worktree,
            "inject_capsule": injectCapsule,
            "interaction_mode": interactionMode,
            "runtime_mode": runtimeMode,
        ]
        if !environmentID.isEmpty { body["environment_id"] = environmentID }
        // 年轮 ref：禁止默认或无意使用额度稀缺的 Codex。
        if !provider.isEmpty && !provider.lowercased().contains("codex") { body["provider"] = provider }
        if !model.isEmpty { body["model"] = model }
        if !modelOptions.isEmpty { body["model_options"] = modelOptions }
        if !attachments.isEmpty { body["attachments"] = attachments.map(\.jsonPayload) }
        return body
    }
}

struct T3StartAttempt {
    private var draft: T3StartDraft?
    private var id = ""
    private(set) var uncertain = false
    var pendingDraft: T3StartDraft? { uncertain ? draft : nil }

    mutating func begin(_ draft: T3StartDraft) -> String? {
        if uncertain { return self.draft == draft ? id : nil }
        if self.draft != draft {
            self.draft = draft
            id = UUID().uuidString
        }
        return id
    }

    mutating func recordFailure(_ error: Error) {
        switch error as? LifeFailure {
        case .notConfigured where !uncertain:
            self = T3StartAttempt()
        case .t3StartRejected:
            self = T3StartAttempt()
        default:
            uncertain = true
        }
    }
}

struct T3MessageAttachment: Codable, Identifiable, Equatable, Hashable {
    var id: String
    var type: String
    var name: String
    var mimeType: String
    var sizeBytes: Int

    enum CodingKeys: String, CodingKey { case id, type, name, mimeType, sizeBytes }

    init(id: String, type: String = "image", name: String = "photo.jpg", mimeType: String = "image/jpeg", sizeBytes: Int = 0) {
        self.id = id
        self.type = type
        self.name = name
        self.mimeType = mimeType
        self.sizeBytes = sizeBytes
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = (try? c.decodeIfPresent(String.self, forKey: .id)) ?? UUID().uuidString
        self.type = (try? c.decodeIfPresent(String.self, forKey: .type)) ?? "image"
        self.name = (try? c.decodeIfPresent(String.self, forKey: .name)) ?? "附件"
        self.mimeType = (try? c.decodeIfPresent(String.self, forKey: .mimeType)) ?? ""
        self.sizeBytes = (try? c.decodeIfPresent(Int.self, forKey: .sizeBytes)) ?? 0
    }

    var jsonPayload: [String: Any] {
        [
            "type": type,
            "id": id,
            "name": name,
            "mimeType": mimeType,
            "sizeBytes": sizeBytes,
        ]
    }
}

struct T3ThreadMessage: Decodable, Identifiable, Equatable {
    var id: String
    var role: String
    var text: String
    var createdAt: String
    var runId: String
    var ordinal: Int
    var attachments: [T3MessageAttachment]

    var isUser: Bool { role.lowercased() == "user" }

    enum CodingKeys: String, CodingKey { case id, role, text, createdAt, runId, ordinal, attachments }

    init(
        id: String,
        role: String,
        text: String,
        createdAt: String = "",
        runId: String = "",
        ordinal: Int = -1,
        attachments: [T3MessageAttachment] = []
    ) {
        self.id = id
        self.role = role
        self.text = text
        self.createdAt = createdAt
        self.runId = runId
        self.ordinal = ordinal
        self.attachments = attachments
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let rawId = (try? c.decodeIfPresent(String.self, forKey: .id)) ?? ""
        self.role = (try? c.decodeIfPresent(String.self, forKey: .role)) ?? "assistant"
        self.text = (try? c.decodeIfPresent(String.self, forKey: .text)) ?? ""
        self.createdAt = (try? c.decodeIfPresent(String.self, forKey: .createdAt)) ?? ""
        self.runId = (try? c.decodeIfPresent(String.self, forKey: .runId)) ?? ""
        self.ordinal = (try? c.decodeIfPresent(Int.self, forKey: .ordinal)) ?? -1
        self.attachments = (try? c.decodeIfPresent([T3MessageAttachment].self, forKey: .attachments)) ?? []
        self.id = rawId.isEmpty ? "\(self.role):\(self.createdAt):\(self.text.prefix(24))" : rawId
    }
}

struct T3ThreadActivity: Decodable, Identifiable, Equatable {
    var id: String
    var runId: String
    var ordinal: Int
    var type: String
    var status: String
    var title: String
    var toolName: String
    var summary: String
    var detail: String
    var updatedAt: String

    var isRunning: Bool {
        ["running", "in_progress", "pending", "starting"].contains(status.lowercased())
    }

    var isFailed: Bool {
        type.lowercased() == "error" || status.lowercased() == "failed"
    }

    var isReasoning: Bool {
        type.lowercased() == "reasoning"
    }

    var iconName: String {
        switch type.lowercased() {
        case "reasoning": return "brain"
        case "command_execution": return "terminal"
        case "file_change": return "doc.badge.gearshape"
        case "subagent": return "person.2"
        case "web_search": return "globe"
        case "plan": return "list.bullet.clipboard"
        case "error": return "exclamationmark.triangle"
        default: return "hammer"
        }
    }

    enum CodingKeys: String, CodingKey {
        case id, runId, ordinal, type, status, title, toolName, summary, detail, updatedAt
    }

    init(
        id: String,
        runId: String = "",
        ordinal: Int = -1,
        type: String = "dynamic_tool",
        status: String = "completed",
        title: String,
        toolName: String = "",
        summary: String = "",
        detail: String = "",
        updatedAt: String = ""
    ) {
        self.id = id
        self.runId = runId
        self.ordinal = ordinal
        self.type = type
        self.status = status
        self.title = title
        self.toolName = toolName
        self.summary = summary
        self.detail = detail
        self.updatedAt = updatedAt
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = (try? c.decodeIfPresent(String.self, forKey: .id)) ?? UUID().uuidString
        self.runId = (try? c.decodeIfPresent(String.self, forKey: .runId)) ?? ""
        self.ordinal = (try? c.decodeIfPresent(Int.self, forKey: .ordinal)) ?? -1
        self.type = (try? c.decodeIfPresent(String.self, forKey: .type)) ?? "dynamic_tool"
        self.status = (try? c.decodeIfPresent(String.self, forKey: .status)) ?? "completed"
        self.title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? self.type
        self.toolName = (try? c.decodeIfPresent(String.self, forKey: .toolName)) ?? ""
        self.summary = (try? c.decodeIfPresent(String.self, forKey: .summary)) ?? ""
        self.detail = (try? c.decodeIfPresent(String.self, forKey: .detail)) ?? ""
        self.updatedAt = (try? c.decodeIfPresent(String.self, forKey: .updatedAt)) ?? ""
    }
}

struct T3QueuedMessage: Decodable, Identifiable, Equatable {
    var runId: String
    var text: String
    var createdAt: String

    var id: String { runId }

    enum CodingKeys: String, CodingKey { case runId, text, createdAt }

    init(runId: String, text: String, createdAt: String = "") {
        self.runId = runId
        self.text = text
        self.createdAt = createdAt
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.runId = (try? c.decodeIfPresent(String.self, forKey: .runId)) ?? ""
        self.text = (try? c.decodeIfPresent(String.self, forKey: .text)) ?? ""
        self.createdAt = (try? c.decodeIfPresent(String.self, forKey: .createdAt)) ?? ""
    }
}

struct T3PlanStep: Decodable, Identifiable, Equatable {
    var text: String
    var status: String

    var id: String { "\(status):\(text)" }
    var isDone: Bool { ["done", "completed"].contains(status.lowercased()) }
    var isActive: Bool { ["in_progress", "running", "active"].contains(status.lowercased()) }

    enum CodingKeys: String, CodingKey { case text, status }

    init(text: String, status: String = "pending") {
        self.text = text
        self.status = status
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.text = (try? c.decodeIfPresent(String.self, forKey: .text)) ?? ""
        self.status = (try? c.decodeIfPresent(String.self, forKey: .status)) ?? "pending"
    }
}

struct T3ThreadPlan: Decodable, Identifiable, Equatable {
    var id: String
    var kind: String
    var status: String
    var title: String
    var markdown: String
    var steps: [T3PlanStep]
    var explanation: String
    var runId: String

    var isProposedPlan: Bool {
        kind.lowercased() == "proposed_plan" || !markdown.isEmpty
    }

    var isActionable: Bool {
        isProposedPlan && !["completed", "superseded"].contains(status.lowercased())
    }

    enum CodingKeys: String, CodingKey { case id, kind, status, title, markdown, steps, explanation, runId }

    init(
        id: String,
        kind: String = "proposed_plan",
        status: String = "active",
        title: String = "",
        markdown: String = "",
        steps: [T3PlanStep] = [],
        explanation: String = "",
        runId: String = ""
    ) {
        self.id = id
        self.kind = kind
        self.status = status
        self.title = title
        self.markdown = markdown
        self.steps = steps
        self.explanation = explanation
        self.runId = runId
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = (try? c.decodeIfPresent(String.self, forKey: .id)) ?? UUID().uuidString
        self.kind = (try? c.decodeIfPresent(String.self, forKey: .kind)) ?? "proposed_plan"
        self.status = (try? c.decodeIfPresent(String.self, forKey: .status)) ?? "active"
        self.title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? ""
        self.markdown = (try? c.decodeIfPresent(String.self, forKey: .markdown)) ?? ""
        self.steps = (try? c.decodeIfPresent([T3PlanStep].self, forKey: .steps)) ?? []
        self.explanation = (try? c.decodeIfPresent(String.self, forKey: .explanation)) ?? ""
        self.runId = (try? c.decodeIfPresent(String.self, forKey: .runId)) ?? ""
    }
}

struct T3RunSummary: Decodable, Identifiable, Equatable, Hashable {
    var id: String
    var ordinal: Int
    var status: String
    var createdAt: String
    var completedAt: String

    enum CodingKeys: String, CodingKey { case id, ordinal, status, createdAt, completedAt }

    init(id: String, ordinal: Int, status: String = "completed", createdAt: String = "", completedAt: String = "") {
        self.id = id
        self.ordinal = ordinal
        self.status = status
        self.createdAt = createdAt
        self.completedAt = completedAt
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = (try? c.decodeIfPresent(String.self, forKey: .id)) ?? ""
        self.ordinal = (try? c.decodeIfPresent(Int.self, forKey: .ordinal)) ?? 1
        self.status = (try? c.decodeIfPresent(String.self, forKey: .status)) ?? ""
        self.createdAt = (try? c.decodeIfPresent(String.self, forKey: .createdAt)) ?? ""
        self.completedAt = (try? c.decodeIfPresent(String.self, forKey: .completedAt)) ?? ""
    }
}

struct T3SubagentSummary: Decodable, Identifiable, Equatable {
    var id: String
    var threadId: String
    var runId: String
    var title: String
    var prompt: String
    var status: String
    var provider: String
    var providerLabel: String
    var model: String
    var lastError: String
    var updatedAt: String

    var isRunning: Bool {
        ["running", "starting", "queued", "in_progress", "waiting"].contains(status.lowercased())
    }

    var isFailed: Bool {
        ["failed", "error"].contains(status.lowercased())
    }

    var isDone: Bool {
        ["completed", "done"].contains(status.lowercased())
    }

    enum CodingKeys: String, CodingKey {
        case id, threadId, runId, title, prompt, status, provider, providerLabel, model, lastError, updatedAt
    }

    init(
        id: String,
        threadId: String = "",
        runId: String = "",
        title: String,
        prompt: String = "",
        status: String = "running",
        provider: String = "",
        providerLabel: String = "",
        model: String = "",
        lastError: String = "",
        updatedAt: String = ""
    ) {
        self.id = id
        self.threadId = threadId
        self.runId = runId
        self.title = title
        self.prompt = prompt
        self.status = status
        self.provider = provider
        self.providerLabel = providerLabel
        self.model = model
        self.lastError = lastError
        self.updatedAt = updatedAt
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = (try? c.decodeIfPresent(String.self, forKey: .id)) ?? UUID().uuidString
        self.threadId = (try? c.decodeIfPresent(String.self, forKey: .threadId)) ?? ""
        self.runId = (try? c.decodeIfPresent(String.self, forKey: .runId)) ?? ""
        self.title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? "子代理"
        self.prompt = (try? c.decodeIfPresent(String.self, forKey: .prompt)) ?? ""
        self.status = (try? c.decodeIfPresent(String.self, forKey: .status)) ?? "idle"
        self.provider = (try? c.decodeIfPresent(String.self, forKey: .provider)) ?? ""
        self.providerLabel = (try? c.decodeIfPresent(String.self, forKey: .providerLabel)) ?? ""
        self.model = (try? c.decodeIfPresent(String.self, forKey: .model)) ?? ""
        self.lastError = (try? c.decodeIfPresent(String.self, forKey: .lastError)) ?? ""
        self.updatedAt = (try? c.decodeIfPresent(String.self, forKey: .updatedAt)) ?? ""
    }
}

struct T3TurnDiffResponse: Decodable, Equatable {
    var ok: Bool
    var threadId: String
    var environmentId: String
    var fromTurn: Int
    var toTurn: Int
    var totalAdditions: Int
    var totalDeletions: Int
    var diffFiles: [T3DiffFile]
    var diffExcerpt: String

    enum CodingKeys: String, CodingKey {
        case ok, threadId, environmentId, fromTurn, toTurn, totalAdditions, totalDeletions, diffFiles, diffExcerpt
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = (try? c.decodeIfPresent(Bool.self, forKey: .ok)) ?? true
        self.threadId = (try? c.decodeIfPresent(String.self, forKey: .threadId)) ?? ""
        self.environmentId = (try? c.decodeIfPresent(String.self, forKey: .environmentId)) ?? ""
        self.fromTurn = (try? c.decodeIfPresent(Int.self, forKey: .fromTurn)) ?? 0
        self.toTurn = (try? c.decodeIfPresent(Int.self, forKey: .toTurn)) ?? 0
        self.totalAdditions = (try? c.decodeIfPresent(Int.self, forKey: .totalAdditions)) ?? 0
        self.totalDeletions = (try? c.decodeIfPresent(Int.self, forKey: .totalDeletions)) ?? 0
        self.diffFiles = (try? c.decodeIfPresent([T3DiffFile].self, forKey: .diffFiles)) ?? []
        self.diffExcerpt = (try? c.decodeIfPresent(String.self, forKey: .diffExcerpt)) ?? ""
    }
}

struct T3ArchivedListResponse: Decodable, Equatable {
    var ok: Bool
    var threads: [T3ThreadSummary]

    enum CodingKeys: String, CodingKey { case ok, threads }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = (try? c.decodeIfPresent(Bool.self, forKey: .ok)) ?? true
        self.threads = (try? c.decodeIfPresent([T3ThreadSummary].self, forKey: .threads)) ?? []
    }
}

enum T3TimelineItem: Identifiable, Equatable {
    case message(T3ThreadMessage)
    /// 对标原生 T3：连续已完成的工具步骤折叠为单行干净摘要（无白框卡片）
    case workSummary(id: String, summary: String, items: [T3ThreadActivity])
    /// 对标原生 T3：尾部最新一条思考摘录（纯文字安静展示，不套框、不转圈）
    case reasoningNote(T3ThreadActivity)
    /// 对标原生 T3：当前正在执行的那 1–2 个步骤（单行轻展示）
    case liveStep(T3ThreadActivity)

    var id: String {
        switch self {
        case .message(let m): return "msg:\(m.id)"
        case .workSummary(let gid, _, _): return "work:\(gid)"
        case .reasoningNote(let a): return "reason:\(a.id)"
        case .liveStep(let a): return "live:\(a.id)"
        }
    }
}

enum T3TimelineBuilder {
    /// 生成对标原生 T3 风格的简洁中文步骤摘要（如「执行了 7 条命令、改了 3 个文件」）。
    static func summarizeWork(_ items: [T3ThreadActivity]) -> String {
        var cmdCount = 0
        var fileCount = 0
        var toolCount = 0
        var searchCount = 0
        var errCount = 0
        var reasonOnly: T3ThreadActivity?

        for a in items {
            switch a.type.lowercased() {
            case "command_execution": cmdCount += 1
            case "file_change": fileCount += 1
            case "web_search": searchCount += 1
            case "error": errCount += 1
            case "reasoning": reasonOnly = a
            default: toolCount += 1
            }
        }
        var parts: [String] = []
        if cmdCount > 0 { parts.append("执行了 \(cmdCount) 条命令") }
        if fileCount > 0 { parts.append("改了 \(fileCount) 个文件") }
        if toolCount > 0 { parts.append("调用了 \(toolCount) 次工具") }
        if searchCount > 0 { parts.append("搜索了 \(searchCount) 次") }
        if errCount > 0 { parts.append("\(errCount) 处报错") }
        if !parts.isEmpty {
            return parts.joined(separator: "、")
        }
        if let r = reasonOnly {
            let txt = r.summary.trimmingCharacters(in: .whitespacesAndNewlines)
            return txt.isEmpty ? "思考了 \(items.count) 步" : String(txt.prefix(54))
        }
        return "完成了 \(items.count) 步操作"
    }

    private enum RawEvent {
        case msg(T3ThreadMessage)
        case act(T3ThreadActivity)
    }

    /// 按真实时间线序号（或按 runId 兜底）排布消息与工具步骤：
    /// - 消息之间连续已完成的工具步骤折叠成单行干净摘要；
    /// - 运行中尾部仅保留「已完成摘要 + 最新 1 条思考 + 真正仍在跑的当前步骤」，杜绝满屏转圈卡片。
    static func build(
        messages: [T3ThreadMessage],
        activities: [T3ThreadActivity],
        isThreadLive: Bool = false
    ) -> [T3TimelineItem] {
        guard !activities.isEmpty else { return messages.map { .message($0) } }

        let hasOrdinals = messages.contains(where: { $0.ordinal >= 0 }) && activities.contains(where: { $0.ordinal >= 0 })
        var ordered: [RawEvent] = []

        if hasOrdinals {
            var keyed: [(ord: Int, tie: Int, ev: RawEvent)] = []
            for (idx, m) in messages.enumerated() {
                let ord = m.ordinal >= 0 ? m.ordinal : (100_000 + idx)
                keyed.append((ord, 1, .msg(m)))
            }
            for (idx, a) in activities.enumerated() {
                let ord = a.ordinal >= 0 ? a.ordinal : (100_000 + messages.count + idx)
                keyed.append((ord, 0, .act(a)))
            }
            keyed.sort { lhs, rhs in
                if lhs.ord != rhs.ord { return lhs.ord < rhs.ord }
                return lhs.tie < rhs.tie
            }
            ordered = keyed.map(\.ev)
        } else {
            var actsByRun: [String: [T3ThreadActivity]] = [:]
            var runOrder: [String] = []
            var unkeyed: [T3ThreadActivity] = []
            for act in activities {
                let rid = act.runId.trimmingCharacters(in: .whitespacesAndNewlines)
                if rid.isEmpty {
                    unkeyed.append(act)
                } else {
                    if actsByRun[rid] == nil { runOrder.append(rid) }
                    actsByRun[rid, default: []].append(act)
                }
            }
            var emittedRuns = Set<String>()
            for msg in messages {
                let rid = msg.runId.trimmingCharacters(in: .whitespacesAndNewlines)
                if !msg.isUser, !rid.isEmpty, !emittedRuns.contains(rid), let runActs = actsByRun[rid] {
                    emittedRuns.insert(rid)
                    ordered.append(contentsOf: runActs.map { .act($0) })
                }
                ordered.append(.msg(msg))
            }
            for rid in runOrder where !emittedRuns.contains(rid) {
                if let runActs = actsByRun[rid] {
                    ordered.append(contentsOf: runActs.map { .act($0) })
                }
            }
            ordered.append(contentsOf: unkeyed.map { .act($0) })
        }

        var result: [T3TimelineItem] = []
        var actBuffer: [T3ThreadActivity] = []

        func flushBuffer(isTail: Bool) {
            guard !actBuffer.isEmpty else { return }
            let burst = actBuffer
            actBuffer.removeAll(keepingCapacity: true)

            if isTail && isThreadLive {
                // 尾部运行态：已完成步骤合为 1 条安静摘要；仅把最新 1 条思考 + 当前真正 running 的步骤摆在最前排
                var liveTail: [T3ThreadActivity] = []
                var settled: [T3ThreadActivity] = []
                for a in burst {
                    if a.isRunning && !a.isReasoning {
                        liveTail.append(a)
                    } else {
                        settled.append(a)
                    }
                }
                let latestReasoning = settled.last(where: { $0.isReasoning && !$0.summary.isEmpty })
                let nonReasoningSettled = settled.filter { !$0.isReasoning }
                if !nonReasoningSettled.isEmpty {
                    let gid = nonReasoningSettled.first?.id ?? UUID().uuidString
                    result.append(.workSummary(
                        id: gid,
                        summary: summarizeWork(nonReasoningSettled),
                        items: nonReasoningSettled
                    ))
                }
                if let r = latestReasoning {
                    result.append(.reasoningNote(r))
                }
                for live in liveTail.suffix(2) {
                    result.append(.liveStep(live))
                }
                return
            }

            // 历史阶段：连续步骤收为 1 条极安静的折叠摘要行（不套框、绝不转圈）
            let gid = burst.first?.id ?? UUID().uuidString
            result.append(.workSummary(
                id: gid,
                summary: summarizeWork(burst),
                items: burst
            ))
        }

        for ev in ordered {
            switch ev {
            case .act(let a):
                actBuffer.append(a)
            case .msg(let m):
                flushBuffer(isTail: false)
                result.append(.message(m))
            }
        }
        flushBuffer(isTail: true)
        return result
    }
}

struct T3ThreadDetailResponse: Decodable, Equatable {
    var ok: Bool
    var sampledAt: String
    var meta: T3ThreadSummary
    var git: T3GitSnapshot?
    var pendingRequests: [T3PendingRequest]
    var plans: [T3ThreadPlan]
    var runs: [T3RunSummary]
    var subagents: [T3SubagentSummary]
    var activities: [T3ThreadActivity]
    var queuedMessages: [T3QueuedMessage]
    var messages: [T3ThreadMessage]

    var activePendingRequest: T3PendingRequest? {
        pendingRequests.first ?? meta.pendingRequest
    }

    var latestActionablePlan: T3ThreadPlan? {
        plans.last(where: \.isActionable)
    }

    enum CodingKeys: String, CodingKey {
        case ok, sampledAt, meta, git, pendingRequests, plans, runs, subagents, activities, queuedMessages, messages
    }

    init(
        ok: Bool = true,
        sampledAt: String = "",
        meta: T3ThreadSummary,
        git: T3GitSnapshot? = nil,
        pendingRequests: [T3PendingRequest] = [],
        plans: [T3ThreadPlan] = [],
        runs: [T3RunSummary] = [],
        subagents: [T3SubagentSummary] = [],
        activities: [T3ThreadActivity] = [],
        queuedMessages: [T3QueuedMessage] = [],
        messages: [T3ThreadMessage] = []
    ) {
        self.ok = ok
        self.sampledAt = sampledAt
        self.meta = meta
        self.git = git
        self.pendingRequests = pendingRequests
        self.plans = plans
        self.runs = runs
        self.subagents = subagents
        self.activities = activities
        self.queuedMessages = queuedMessages
        self.messages = messages
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = (try? c.decodeIfPresent(Bool.self, forKey: .ok)) ?? true
        self.sampledAt = (try? c.decodeIfPresent(String.self, forKey: .sampledAt)) ?? ""
        self.meta = (try? c.decodeIfPresent(T3ThreadSummary.self, forKey: .meta)) ?? T3ThreadSummary(threadId: "", title: "工坊会话")
        self.git = try? c.decodeIfPresent(T3GitSnapshot.self, forKey: .git)
        self.pendingRequests = (try? c.decodeIfPresent([T3PendingRequest].self, forKey: .pendingRequests)) ?? []
        self.plans = (try? c.decodeIfPresent([T3ThreadPlan].self, forKey: .plans)) ?? []
        self.runs = (try? c.decodeIfPresent([T3RunSummary].self, forKey: .runs)) ?? []
        self.subagents = (try? c.decodeIfPresent([T3SubagentSummary].self, forKey: .subagents)) ?? []
        self.activities = (try? c.decodeIfPresent([T3ThreadActivity].self, forKey: .activities)) ?? []
        self.queuedMessages = (try? c.decodeIfPresent([T3QueuedMessage].self, forKey: .queuedMessages)) ?? []
        self.messages = (try? c.decodeIfPresent([T3ThreadMessage].self, forKey: .messages)) ?? []
    }
}

struct T3ModelOptionSpec: Decodable, Identifiable, Equatable, Hashable {
    var id: String
    var label: String
    var values: [String]
    var defaultValue: String

    enum CodingKeys: String, CodingKey { case id, label, values, defaultValue = "default" }

    init(id: String, label: String = "", values: [String], defaultValue: String = "") {
        self.id = id
        self.label = label.isEmpty ? id : label
        self.values = values
        self.defaultValue = defaultValue.isEmpty ? (values.first ?? "") : defaultValue
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = (try? c.decodeIfPresent(String.self, forKey: .id)) ?? ""
        self.label = (try? c.decodeIfPresent(String.self, forKey: .label)) ?? self.id
        self.values = (try? c.decodeIfPresent([String].self, forKey: .values)) ?? []
        self.defaultValue = (try? c.decodeIfPresent(String.self, forKey: .defaultValue)) ?? (self.values.first ?? "")
    }
}

struct T3CapabilityModel: Decodable, Identifiable, Equatable, Hashable {
    var id: String
    var label: String
    var options: [T3ModelOptionSpec]

    enum CodingKeys: String, CodingKey { case id, label, options }

    init(id: String, label: String = "", options: [T3ModelOptionSpec] = []) {
        self.id = id
        self.label = label.isEmpty ? id : label
        self.options = options
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = (try? c.decodeIfPresent(String.self, forKey: .id)) ?? ""
        self.label = (try? c.decodeIfPresent(String.self, forKey: .label)) ?? self.id
        self.options = (try? c.decodeIfPresent([T3ModelOptionSpec].self, forKey: .options)) ?? []
    }
}

struct T3CapabilityProvider: Decodable, Identifiable, Equatable, Hashable {
    var id: String
    var label: String
    var driver: String
    var models: [T3CapabilityModel]

    enum CodingKeys: String, CodingKey { case id, label, driver, models }

    init(id: String, label: String = "", driver: String = "", models: [T3CapabilityModel] = []) {
        self.id = id
        self.label = label.isEmpty ? id : label
        self.driver = driver
        self.models = models
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = (try? c.decodeIfPresent(String.self, forKey: .id)) ?? ""
        self.label = (try? c.decodeIfPresent(String.self, forKey: .label)) ?? self.id
        self.driver = (try? c.decodeIfPresent(String.self, forKey: .driver)) ?? ""
        self.models = (try? c.decodeIfPresent([T3CapabilityModel].self, forKey: .models)) ?? []
    }
}

struct T3CapabilitiesResponse: Decodable, Equatable {
    var ok: Bool
    var environmentId: String
    var environmentLabel: String
    var providers: [T3CapabilityProvider]

    enum CodingKeys: String, CodingKey { case ok, environmentId, environmentLabel, providers }

    init(ok: Bool = true, environmentId: String = "", environmentLabel: String = "", providers: [T3CapabilityProvider] = []) {
        self.ok = ok
        self.environmentId = environmentId
        self.environmentLabel = environmentLabel
        self.providers = providers
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = (try? c.decodeIfPresent(Bool.self, forKey: .ok)) ?? true
        self.environmentId = (try? c.decodeIfPresent(String.self, forKey: .environmentId)) ?? ""
        self.environmentLabel = (try? c.decodeIfPresent(String.self, forKey: .environmentLabel)) ?? ""
        self.providers = (try? c.decodeIfPresent([T3CapabilityProvider].self, forKey: .providers)) ?? []
    }
}

struct T3UploadedAttachmentResponse: Decodable, Equatable {
    var ok: Bool
    var environmentId: String
    var attachment: T3MessageAttachment

    enum CodingKeys: String, CodingKey { case ok, environmentId, attachment }
}

struct T3SearchMatch: Decodable, Identifiable, Equatable {
    var threadId: String
    var environmentId: String
    var environmentLabel: String
    var project: String
    var title: String
    var snippet: String
    var branch: String
    var status: String
    var createdAt: String

    var id: String { "\(environmentId):\(threadId):\(snippet.prefix(16))" }

    enum CodingKeys: String, CodingKey {
        case threadId, environmentId, environmentLabel, project, title, snippet, text, branch, status, createdAt
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.threadId = (try? c.decodeIfPresent(String.self, forKey: .threadId)) ?? ""
        self.environmentId = (try? c.decodeIfPresent(String.self, forKey: .environmentId)) ?? ""
        self.environmentLabel = (try? c.decodeIfPresent(String.self, forKey: .environmentLabel)) ?? ""
        self.project = (try? c.decodeIfPresent(String.self, forKey: .project)) ?? "箱庭"
        let rawTitle = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? ""
        self.title = rawTitle.isEmpty ? self.threadId : rawTitle
        self.snippet = (try? c.decodeIfPresent(String.self, forKey: .snippet))
            ?? (try? c.decodeIfPresent(String.self, forKey: .text))
            ?? ""
        self.branch = (try? c.decodeIfPresent(String.self, forKey: .branch)) ?? ""
        self.status = (try? c.decodeIfPresent(String.self, forKey: .status)) ?? "idle"
        self.createdAt = (try? c.decodeIfPresent(String.self, forKey: .createdAt)) ?? ""
    }
}

struct T3SearchResponse: Decodable, Equatable {
    var ok: Bool
    var query: String
    var matches: [T3SearchMatch]

    enum CodingKeys: String, CodingKey { case ok, query, matches }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = (try? c.decodeIfPresent(Bool.self, forKey: .ok)) ?? true
        self.query = (try? c.decodeIfPresent(String.self, forKey: .query)) ?? ""
        self.matches = (try? c.decodeIfPresent([T3SearchMatch].self, forKey: .matches)) ?? []
    }
}

struct T3ActionResult: Decodable, Equatable {
    var ok: Bool
    var threadId: String
    var environmentId: String
    var environmentLabel: String
    var status: String
    var settled: Int
    var capsuleAttached: Bool

    enum CodingKeys: String, CodingKey {
        case ok, threadId, environmentId, environmentLabel, status, settled, capsuleAttached
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = (try? c.decodeIfPresent(Bool.self, forKey: .ok)) ?? true
        self.threadId = (try? c.decodeIfPresent(String.self, forKey: .threadId)) ?? ""
        self.environmentId = (try? c.decodeIfPresent(String.self, forKey: .environmentId)) ?? ""
        self.environmentLabel = (try? c.decodeIfPresent(String.self, forKey: .environmentLabel)) ?? ""
        self.status = (try? c.decodeIfPresent(String.self, forKey: .status)) ?? ""
        self.settled = (try? c.decodeIfPresent(Int.self, forKey: .settled)) ?? 0
        self.capsuleAttached = (try? c.decodeIfPresent(Bool.self, forKey: .capsuleAttached)) ?? false
    }
}
