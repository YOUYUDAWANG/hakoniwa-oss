import CoreGraphics
import Foundation
#if canImport(WidgetKit)
import WidgetKit
#endif

/// 手表宿主（HibiWatch）与表盘复杂功能小组件（HibiWatchWidget）共用的状态快照与纯函数工具。
enum WatchComplicationConstants {
    static let appGroupID = "group.org.hakoniwa.hibi"
    static let urlScheme = "hakoniwa-watch"
    static let snapshotDefaultsKey = "watch.widgetSnapshot.v1"
}

enum WatchDeepLinkRoute: String, Equatable {
    case start
    case face
}

/// 腕上只带下一项的日期、有效期与原有短标题，不传整个台面。
struct WatchSchedule: Codable, Equatable {
    let start: Date
    let expires: Date
    let allDay: Bool
    let detail: String

    static func from(_ desk: SharedDeskWidgetSnapshot, at now: Date? = nil) -> Self? {
        guard let time = desk.scheduleTime(at: now ?? desk.updatedAt),
              let start = desk.nextScheduleStartAt.flatMap(SharedDeskWidgetSnapshot.scheduleDate),
              let expires = desk.scheduleExpiresAt, let allDay = desk.nextScheduleAllDay,
              let title = desk.nextScheduleTitle, !title.isEmpty else { return nil }
        let place = desk.nextScheduleLocation?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let detail = place.isEmpty || title.contains(place) ? title : "\(title) · \(place)"
        return Self(start: start, expires: expires, allDay: allDay, detail: String(detail.prefix(max(0, 39 - time.count))))
    }

    func line(at now: Date) -> String? {
        guard now < expires else { return nil }
        let time = SharedDeskWidgetSnapshot.formatScheduleTime(date: start, allDay: allDay, now: now)
        return String("\(time) \(detail)".prefix(40))
    }

    func appointment(at now: Date) -> Date? {
        !allDay && start >= now && expires > now ? start : nil
    }

    // 旧表不会重算「明天」，所以只发固定日期。
    var legacyLine: String {
        let f = DateFormatter()
        f.locale = Locale(identifier: "zh_CN")
        f.dateFormat = allDay ? "M/d 全天" : "M/d HH:mm"
        return String("\(f.string(from: start)) \(detail)".prefix(40))
    }

    func boundaryDates(after now: Date) -> [Date] {
        Array(SharedDeskWidgetSnapshot.scheduleChangeDates(from: now, start: start, expires: expires).dropFirst())
    }
}

struct WatchWidgetSnapshot: Codable, Equatable {
    var isRecording: Bool
    var since: Date?
    var sentToday: Int
    var pendingTransfers: Int
    var flagged: Bool
    var updatedAt: Date
    /// 停了、电量低或积压较多：小组件上的悬日里多一颗点
    var needsAttention = false
    /// 旧快照只有文字，无法证明仍有效。
    var nextSchedule: String?
    var schedule: WatchSchedule?

    func scheduleLine(at date: Date) -> String? {
        if let schedule { return schedule.line(at: date) }
        return nextSchedule?.isEmpty == false ? "日程待刷新" : nil
    }

    func hasSameContent(as other: WatchWidgetSnapshot) -> Bool {
        isRecording == other.isRecording
            && since == other.since
            && sentToday == other.sentToday
            && pendingTransfers == other.pendingTransfers
            && flagged == other.flagged
            && needsAttention == other.needsAttention
            && nextSchedule == other.nextSchedule
            && schedule == other.schedule
    }

    static var idle: WatchWidgetSnapshot {
        WatchWidgetSnapshot(
            isRecording: false,
            since: nil,
            sentToday: 0,
            pendingTransfers: 0,
            flagged: false,
            updatedAt: Date(timeIntervalSince1970: 0)
        )
    }
}

extension WatchWidgetSnapshot {
    /// 旧版本存下来的快照没有后加的两项，照样读得出来
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        isRecording = try c.decode(Bool.self, forKey: .isRecording)
        since = try c.decodeIfPresent(Date.self, forKey: .since)
        sentToday = try c.decode(Int.self, forKey: .sentToday)
        pendingTransfers = try c.decode(Int.self, forKey: .pendingTransfers)
        flagged = try c.decode(Bool.self, forKey: .flagged)
        updatedAt = try c.decode(Date.self, forKey: .updatedAt)
        needsAttention = try c.decodeIfPresent(Bool.self, forKey: .needsAttention) ?? false
        nextSchedule = try c.decodeIfPresent(String.self, forKey: .nextSchedule)
        schedule = try? c.decode(WatchSchedule.self, forKey: .schedule)
    }
}

/// App Group `UserDefaults` 存取与 WidgetKit 预算友好型刷新封装。
final class WatchComplicationStore {
    static let shared = WatchComplicationStore()

    let defaults: UserDefaults

    init(defaults: UserDefaults? = nil) {
        self.defaults = defaults
            ?? UserDefaults(suiteName: WatchComplicationConstants.appGroupID)
            ?? .standard
    }

    @discardableResult
    func save(_ snapshot: WatchWidgetSnapshot, reloadTimelines: Bool = true) -> Bool {
        let previous = loadOptional()
        let changed = previous.map { !$0.hasSameContent(as: snapshot) } ?? true
        guard let data = try? JSONEncoder().encode(snapshot) else { return false }
        defaults.set(data, forKey: WatchComplicationConstants.snapshotDefaultsKey)
        if reloadTimelines && changed {
            #if canImport(WidgetKit)
            WidgetCenter.shared.reloadAllTimelines()
            #endif
        }
        return changed
    }

    func load() -> WatchWidgetSnapshot {
        loadOptional() ?? .idle
    }

    func loadOptional() -> WatchWidgetSnapshot? {
        guard let data = defaults.data(forKey: WatchComplicationConstants.snapshotDefaultsKey) else {
            return nil
        }
        return try? JSONDecoder().decode(WatchWidgetSnapshot.self, from: data)
    }

    static func parseRoute(from url: URL) -> WatchDeepLinkRoute? {
        guard url.scheme?.lowercased() == WatchComplicationConstants.urlScheme else { return nil }
        let rawHost = (url.host ?? "").trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let rawPath = url.path.trimmingCharacters(in: CharacterSet(charactersIn: "/ ")).lowercased()
        let target = rawHost.isEmpty ? rawPath : rawHost
        return WatchDeepLinkRoute(rawValue: target)
    }

    static func formatElapsed(since: Date?, now: Date) -> String {
        guard let since else { return "00:00:00" }
        let total = max(0, Int(now.timeIntervalSince(since)))
        let h = total / 3600
        let m = (total % 3600) / 60
        let s = total % 60
        return String(format: "%02d:%02d:%02d", h, m, s)
    }
}

/// 麦克风实时分贝（dBFS）归一化与 5 格微条比例映射纯函数。
enum WatchAudioMetering {
    static let minDecibels: Float = -55.0
    static let maxDecibels: Float = -5.0

    /// 将 `AVAudioRecorder.averagePower(forChannel: 0)`（通常 `-160...0 dB`）线性归一化至 `0.0 ... 1.0`。
    static func normalizePower(
        _ decibels: Float,
        minDB: Float = minDecibels,
        maxDB: Float = maxDecibels
    ) -> Float {
        guard decibels.isFinite, maxDB > minDB else { return 0 }
        if decibels <= minDB { return 0 }
        if decibels >= maxDB { return 1 }
        return (decibels - minDB) / (maxDB - minDB)
    }

    /// 生成 5 根收音胶囊的高度系数（`0.22 ... 1.0`），中心略高、两侧自然递减。
    static func barScales(for level: Float) -> [CGFloat] {
        let clamped = CGFloat(min(max(level.isFinite ? level : 0, 0), 1))
        let weights: [CGFloat] = [0.52, 0.80, 1.00, 0.86, 0.58]
        let base: CGFloat = 0.22
        return weights.map { w in
            min(1.0, base + (1.0 - base) * clamped * w)
        }
    }
}
