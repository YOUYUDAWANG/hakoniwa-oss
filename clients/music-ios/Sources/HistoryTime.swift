import Foundation

/// 相对时间标签：「刚刚 / N 分钟前 / N 小时前 / N 天前」，解析服务端 ISO8601 时间。
/// 桌面和 iOS 的最近播放列表共用。
enum HistoryTime {
    static func relativeTimeLabel(_ raw: String?) -> String? {
        guard let raw, !raw.isEmpty else { return nil }
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        let parsed = formatter.date(from: raw) ?? ISO8601DateFormatter().date(from: raw)
        guard let date = parsed else { return nil }
        let delta = max(0, Date().timeIntervalSince(date))
        if delta < 60 { return "刚刚" }
        if delta < 3600 { return "\(Int(delta / 60)) 分钟前" }
        if delta < 86400 { return "\(Int(delta / 3600)) 小时前" }
        let days = Int(delta / 86400)
        if days < 7 { return "\(days) 天前" }
        let cal = Calendar.current
        let m = cal.component(.month, from: date)
        let d = cal.component(.day, from: date)
        return "\(m)/\(d)"
    }
}
