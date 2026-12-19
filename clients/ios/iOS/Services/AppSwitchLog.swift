import Foundation

/// 手机上「打开了哪个 App、关掉了哪个 App」的一条记录。
/// 来源只有两处：快捷指令自动化调用的「记下 App 切换」动作；应用活着时看到的锁屏。只有 App 的名字和时刻。
struct AppSwitchEvent: Codable, Equatable {
    enum Action: String, Codable { case opened, closed, locked }

    var app: String
    var action: Action
    var at: Date

    /// 同一条记录重发时编号不变，箱庭按它去重。
    var externalID: String {
        let ms = Int((at.timeIntervalSince1970 * 1000).rounded())
        return "appsw:\(ms):\(action.rawValue):\(Self.shortHash(app))"
    }

    /// 稳定的短散列（FNV-1a）：系统自带的 hashValue 每次启动都不一样，不能用来做编号。
    static func shortHash(_ s: String) -> String {
        var h: UInt32 = 2166136261
        for b in s.utf8 { h = (h ^ UInt32(b)) &* 16777619 }
        return String(format: "%08x", h)
    }

    func ingestItem(tz: TimeZone = .current) -> AppSwitchIngest.Item {
        let when = TimeFmt.iso(at, tz: tz)
        return .init(source: "iphone", kind: "app_switch", external_id: externalID, occurred_at: when, urgency: "quiet",
                     payload: .init(app: app, event: action.rawValue, at: when))
    }
}

/// 发给箱庭 POST /api/ingest 的样子。
struct AppSwitchIngest: Encodable, Equatable {
    struct Item: Encodable, Equatable {
        struct Payload: Encodable, Equatable { let app: String; let event: String; let at: String }
        let source: String
        let kind: String
        let external_id: String
        let occurred_at: String
        let urgency: String
        let payload: Payload
    }
    let events: [Item]
}

/// 先落在本机的一个文件里，再发给箱庭；发不出去就留着，下次一起发。
/// 快捷指令在后台叫起应用时也走这里，所以不依赖界面那一套（AppModel）。
actor AppSwitchLog {
    static let shared = AppSwitchLog()
    static let keepAtMost = 2000          // 一直发不出去时最多留这么多条，再多丢最旧的
    static let batchSize = 200            // 箱庭一次最多收 200 条

    typealias Sender = ([AppSwitchIngest.Item]) async throws -> Void

    private let fileURL: URL
    private(set) var pending: [AppSwitchEvent] = []
    private(set) var lastSent: AppSwitchEvent?
    private var sending = false

    init(root: URL? = nil) {
        let base = root ?? FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0].appendingPathComponent("Hibi")
        try? FileManager.default.createDirectory(at: base, withIntermediateDirectories: true)
        fileURL = base.appendingPathComponent("app-switch.json")
        if let data = try? Data(contentsOf: fileURL), let saved = try? JSONDecoder().decode([AppSwitchEvent].self, from: data) {
            pending = saved
        }
    }

    private func save() {
        guard let data = try? JSONEncoder().encode(pending) else { return }
        try? data.write(to: fileURL, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
    }

    /// 记一条并马上试着发。app 是空的只在锁屏时才有意义，别的丢掉。
    func record(app: String, action: AppSwitchEvent.Action, at: Date = Date(), sender: Sender? = nil) async {
        let name = String(app.trimmingCharacters(in: .whitespacesAndNewlines).prefix(120))
        guard action == .locked || !name.isEmpty else { return }
        // 自动化偶尔会连着触发两次：同一个 App 同一个动作两秒内只记一条
        if let last = pending.last ?? lastSent, last.app == name, last.action == action, abs(at.timeIntervalSince(last.at)) < 2 { return }
        if action != .locked {
            UserDefaults.standard.set(true, forKey: "shortcut.everRecorded")
        }
        pending.append(AppSwitchEvent(app: name, action: action, at: at))
        if pending.count > Self.keepAtMost { pending.removeFirst(pending.count - Self.keepAtMost) }
        save()
        await flush(sender: sender)
    }

    /// 把攒着的发出去。成功一批删一批；失败就停，留着下次。
    @discardableResult
    func flush(sender: Sender? = nil) async -> Bool {
        guard !sending, !pending.isEmpty else { return pending.isEmpty }
        guard let send = sender ?? Self.defaultSender() else { return false }
        sending = true
        defer { sending = false }
        while !pending.isEmpty {
            let batch = Array(pending.prefix(Self.batchSize))
            let sentIDs = Set(batch.map(\.externalID))
            do {
                try await send(batch.map { $0.ingestItem() })
            } catch {
                return false
            }
            lastSent = batch.last
            pending.removeAll { sentIDs.contains($0.externalID) }
            save()
        }
        return true
    }

    /// 用应用里存着的地址和 key 发。没配好就返回 nil，记录留在本机。
    static func defaultSender() -> Sender? {
        guard let api = APIClient.saved() else { return nil }
        return { items in try await api.post("api/ingest", AppSwitchIngest(events: items)) }
    }
}
