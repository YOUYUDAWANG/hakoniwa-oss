import AppIntents
import CoreLocation
import Foundation

/// 一条 Apple Pay / 乘车卡（Suica / PASMO / 信用卡）交易记录，支持地下闸机断网落盘、出站补发。
struct ApplePayEvent: Codable, Equatable {
    var merchant: String
    var card: String
    var amount: String
    var currency: String
    var locationName: String
    var lat: Double?
    var lon: Double?
    var occurredAt: Date

    var externalID: String {
        let sec = Int(occurredAt.timeIntervalSince1970.rounded())
        let seed = "\(sec):\(card):\(merchant):\(amount):\(currency)"
        return "ap:\(AppSwitchEvent.shortHash(seed)):\(sec)"
    }

    func dto(tz: TimeZone = .current) -> ApplePayIngest.Item {
        .init(
            ext_id: externalID,
            occurred_at: TimeFmt.iso(occurredAt, tz: tz),
            card: card,
            merchant: merchant,
            amount: amount,
            currency: currency,
            location_name: locationName.isEmpty ? nil : locationName,
            lat: lat,
            lon: lon
        )
    }
}

struct ApplePayIngest: Encodable, Equatable {
    struct Item: Encodable, Equatable {
        let ext_id: String
        let occurred_at: String
        let card: String
        let merchant: String
        let amount: String
        let currency: String
        let location_name: String?
        let lat: Double?
        let lon: Double?
    }
    let events: [Item]
}

actor ApplePayLog {
    static let shared = ApplePayLog()
    static let keepAtMost = 500
    static let batchSize = 100

    typealias Sender = ([ApplePayIngest.Item]) async throws -> Void

    private let fileURL: URL
    private(set) var pending: [ApplePayEvent] = []
    private var sending = false

    init(root: URL? = nil) {
        let base = root ?? FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0].appendingPathComponent("Hibi")
        try? FileManager.default.createDirectory(at: base, withIntermediateDirectories: true)
        fileURL = base.appendingPathComponent("apple-pay.json")
        if let data = try? Data(contentsOf: fileURL),
           let saved = try? JSONDecoder().decode([ApplePayEvent].self, from: data) {
            pending = saved
        }
    }

    private func save() {
        guard let data = try? JSONEncoder().encode(pending) else { return }
        try? data.write(to: fileURL, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
    }

    func record(_ ev: ApplePayEvent, sender: Sender? = nil) async {
        UserDefaults.standard.set(true, forKey: "shortcut.everRecorded")
        pending.append(ev)
        if pending.count > Self.keepAtMost { pending.removeFirst(pending.count - Self.keepAtMost) }
        save()
        await flush(sender: sender)
    }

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
                try await send(batch.map { $0.dto() })
            } catch {
                return false
            }
            pending.removeAll { sentIDs.contains($0.externalID) }
            save()
        }
        return true
    }

    static func defaultSender() -> Sender? {
        guard let api = APIClient.saved() else { return nil }
        return { items in try await api.post("api/connectors/apple-pay", ApplePayIngest(events: items)) }
    }
}

/// 「快捷指令」自动化动作：放在「交易（点按钱包卡或交通卡时）」自动化里调用，记下精确刷卡时刻、商户与站台位置。
struct LogApplePayIntent: AppIntent {
    static let title: LocalizedStringResource = "记下交易与乘车卡"
    static let description = IntentDescription("放在快捷指令「交易」自动化里用：刷 Suica / PASMO 或 Apple Pay 时记下时刻、卡片、商户与站台位置，断网也会暂存本机。")
    static let openAppWhenRun = false

    @Parameter(title: "商户或摘要", default: "")
    var merchant: String

    @Parameter(title: "卡片或交通卡名", default: "")
    var card: String

    @Parameter(title: "金额（如 178 或 ¥1,200）", default: "")
    var amount: String

    @Parameter(title: "币种", default: "JPY")
    var currency: String

    @Parameter(title: "地点或车站名", default: "")
    var locationName: String

    static var parameterSummary: some ParameterSummary {
        Summary("记下交易 \(\.$merchant)（卡：\(\.$card)，金额：\(\.$amount)）") {
            \.$currency
            \.$locationName
        }
    }

    func perform() async throws -> some IntentResult {
        let now = Date()
        let loc = await MainActor.run { CLLocationManager().location }
        // 仅采纳 2 分钟内的新鲜有效坐标，避免后台把数小时前的缓存旧坐标错标成刷卡地铁站
        let validCoord = loc.map {
            $0.horizontalAccuracy >= 0
                && $0.horizontalAccuracy <= 1000
                && abs(now.timeIntervalSince($0.timestamp)) <= 120
                && CLLocationCoordinate2DIsValid($0.coordinate)
        } ?? false
        let ev = ApplePayEvent(
            merchant: String(merchant.trimmingCharacters(in: .whitespacesAndNewlines).prefix(160)),
            card: String(card.trimmingCharacters(in: .whitespacesAndNewlines).prefix(80)),
            amount: String(amount.trimmingCharacters(in: .whitespacesAndNewlines).prefix(40)),
            currency: currency.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? "JPY" : currency.trimmingCharacters(in: .whitespacesAndNewlines).uppercased(),
            locationName: String(locationName.trimmingCharacters(in: .whitespacesAndNewlines).prefix(160)),
            lat: validCoord ? loc?.coordinate.latitude : nil,
            lon: validCoord ? loc?.coordinate.longitude : nil,
            occurredAt: now
        )
        await ApplePayLog.shared.record(ev)
        await MainActor.run { PendingApplePaySplit.saveIfAmbiguous(ev) }
        return .result()
    }
}

/// 刷卡后需要「自己花销 / 煤炉代购」二选一分账的待拍板卡（AppIntents 写入 App Group，主 App 立刻推给手表 1 秒点选）。
struct PendingApplePaySplit: Codable, Equatable {
    var card: WatchDecisionCard
    var merchant: String
    var amount: String
    var currency: String
    var createdAt: TimeInterval

    static let storageKey = "hibi.pendingApplePaySplit.v1"

    private static let ambiguousCues: [String] = [
        "ローソン", "lawson", "罗森",
        "ファミマ", "ファミリーマート", "familymart", "全家",
        "セブン", "7-eleven", "seven-eleven", "7-11",
        "コンビニ", "ヤマト", "yamato", "黒猫", "黑猫",
        "郵便", "post", "邮局", "amazon", "アマゾン",
        "daiso", "ダイソー", "seria", "セリア", "mercari", "メルカリ",
        "ドンキ", "donki", "マツキヨ", "ドラッグ",
    ]

    static func isAmbiguousMerchant(_ merchant: String) -> Bool {
        let low = merchant.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !low.isEmpty else { return false }
        return ambiguousCues.contains { low.contains($0.lowercased()) }
    }

    @MainActor static func saveIfAmbiguous(
        _ ev: ApplePayEvent,
        defaults: UserDefaults? = UserDefaults(suiteName: SharedSpaceConstants.appGroupID)
    ) {
        guard isAmbiguousMerchant(ev.merchant) else { return }
        let sym = ev.currency == "JPY" ? "¥" : (ev.currency == "CNY" ? "CN¥" : "\(ev.currency) ")
        let amtText = ev.amount.isEmpty ? "" : " \(sym)\(ev.amount)"
        let card = WatchDecisionCard(
            id: ev.externalID,
            kind: "apple_pay",
            title: "\(ev.merchant)\(amtText)",
            detail: "这笔刷卡记进哪本账？",
            confirmLabel: "自己花销",
            secondaryLabel: "煤炉/代购"
        )
        let item = PendingApplePaySplit(
            card: card,
            merchant: ev.merchant,
            amount: ev.amount,
            currency: ev.currency,
            createdAt: ev.occurredAt.timeIntervalSince1970
        )
        if let data = try? JSONEncoder().encode(item) {
            defaults?.set(data, forKey: storageKey)
        }
    }

    @MainActor static func loadFresh(
        now: Date = Date(),
        defaults: UserDefaults? = UserDefaults(suiteName: SharedSpaceConstants.appGroupID)
    ) -> PendingApplePaySplit? {
        guard let data = defaults?.data(forKey: storageKey),
              let item = try? JSONDecoder().decode(PendingApplePaySplit.self, from: data) else {
            return nil
        }
        guard now.timeIntervalSince1970 - item.createdAt < 2 * 3600 else {
            defaults?.removeObject(forKey: storageKey)
            return nil
        }
        return item
    }

    // 与快捷指令写入在同一个执行域；迟到的旧卡不能清掉新交易。
    @MainActor static func take(
        id: String, now: Date = Date(),
        defaults: UserDefaults? = UserDefaults(suiteName: SharedSpaceConstants.appGroupID)
    ) -> Self? {
        guard let item = loadFresh(now: now, defaults: defaults), item.card.id == id else { return nil }
        defaults?.removeObject(forKey: storageKey)
        return item
    }
}
