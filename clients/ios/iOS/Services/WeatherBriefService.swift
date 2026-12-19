import CoreLocation
import Foundation

/// 手机端零密钥轻天气服务（Open-Meteo）：每 30 分钟按当前定位（无新鲜定位时回落东京早稻田坐标）拉一次气温、天气图标与未来 6 小时降雨提示，
/// 同步推送给 Apple Watch「悬日」常驻表盘与离开「家」时的带伞提醒。
@MainActor
final class WeatherBriefService: ObservableObject {
    static let shared = WeatherBriefService()
    private static let cacheKey = "hibi.weatherBrief.v1"
    private static let refreshInterval: TimeInterval = 30 * 60
    private static let fallbackLat = 35.706
    private static let fallbackLon = 139.707

    @Published private(set) var latest: WatchWeatherSnapshot?
    private var inFlight = false
    private let session: URLSession

    init(session: URLSession = .shared) {
        self.session = session
        if let data = UserDefaults.standard.data(forKey: Self.cacheKey),
           let cached = try? JSONDecoder().decode(WatchWeatherSnapshot.self, from: data),
           cached.isFresh {
            latest = cached
        }
    }

    @discardableResult
    func refreshIfNeeded(force: Bool = false) async -> WatchWeatherSnapshot? {
        let now = Date().timeIntervalSince1970
        if !force, let cur = latest, now - cur.updatedAt < Self.refreshInterval {
            return cur
        }
        guard !inFlight else { return latest }
        inFlight = true
        defer { inFlight = false }

        let coord = currentCoordinate()
        let urlStr = String(
            format: "https://api.open-meteo.com/v1/forecast?latitude=%.4f&longitude=%.4f&current=temperature_2m,weather_code&hourly=precipitation_probability&forecast_days=1&timezone=auto",
            coord.lat, coord.lon
        )
        guard let url = URL(string: urlStr) else { return latest }
        var req = URLRequest(url: url)
        req.timeoutInterval = 8
        do {
            let (data, resp) = try await session.data(for: req)
            guard (resp as? HTTPURLResponse)?.statusCode == 200 else { return latest }
            if let snap = Self.parseOpenMeteo(data: data, now: Date()) {
                latest = snap
                if let encoded = try? JSONEncoder().encode(snap) {
                    UserDefaults.standard.set(encoded, forKey: Self.cacheKey)
                }
                return snap
            }
        } catch {
            // 离线静默保留旧缓存
        }
        return latest
    }

    private func currentCoordinate() -> (lat: Double, lon: Double) {
        let mgr = CLLocationManager()
        if let loc = mgr.location,
           loc.horizontalAccuracy >= 0,
           CLLocationCoordinate2DIsValid(loc.coordinate),
           abs(Date().timeIntervalSince(loc.timestamp)) < 12 * 3600 {
            return (loc.coordinate.latitude, loc.coordinate.longitude)
        }
        return (Self.fallbackLat, Self.fallbackLon)
    }

    /// 纯解析函数（可直接单测）
    nonisolated static func parseOpenMeteo(data: Data, now: Date = Date()) -> WatchWeatherSnapshot? {
        guard let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let current = root["current"] as? [String: Any],
              let tempRaw = current["temperature_2m"] as? Double else {
            return nil
        }
        let code = (current["weather_code"] as? Int) ?? Int((current["weather_code"] as? Double) ?? 0)
        let hour = Calendar.current.component(.hour, from: now)
        let mapped = mapWMO(code: code, isNight: hour < 6 || hour >= 18)

        var rainHint: String? = nil
        if let hourly = root["hourly"] as? [String: Any],
           let times = hourly["time"] as? [String],
           let probs = hourly["precipitation_probability"] as? [Any] {
            let limit = min(times.count, probs.count)
            for idx in 0..<limit {
                let ts = times[idx]
                guard let h = extractHour(from: ts), h >= hour, h <= hour + 6 else { continue }
                let prob: Int = {
                    if let i = probs[idx] as? Int { return i }
                    if let d = probs[idx] as? Double { return Int(d.rounded()) }
                    return 0
                }()
                if prob >= 50 {
                    rainHint = h == hour ? "正在下雨" : "\(h)点有雨"
                    break
                }
            }
        }
        return WatchWeatherSnapshot(
            tempC: Int(tempRaw.rounded()),
            symbol: mapped.symbol,
            condition: mapped.condition,
            rainHint: rainHint,
            updatedAt: now.timeIntervalSince1970
        )
    }

    nonisolated static func mapWMO(code: Int, isNight: Bool) -> (symbol: String, condition: String) {
        switch code {
        case 0:
            return (isNight ? "moon.stars.fill" : "sun.max.fill", "晴")
        case 1, 2:
            return (isNight ? "cloud.moon.fill" : "cloud.sun.fill", "多云")
        case 3:
            return ("cloud.fill", "阴")
        case 45, 48:
            return ("cloud.fog.fill", "有雾")
        case 51, 53, 55, 56, 57:
            return ("cloud.drizzle.fill", "毛毛雨")
        case 61, 63, 65, 66, 67, 80, 81, 82:
            return ("cloud.rain.fill", "有雨")
        case 71, 73, 75, 77, 85, 86:
            return ("snowflake", "降雪")
        case 95, 96, 99:
            return ("cloud.bolt.rain.fill", "雷雨")
        default:
            return (isNight ? "moon.fill" : "sun.max.fill", "晴")
        }
    }

    nonisolated private static func extractHour(from isoLocal: String) -> Int? {
        guard let tIdx = isoLocal.firstIndex(of: "T") else { return nil }
        let afterT = isoLocal[isoLocal.index(after: tIdx)...]
        let hh = afterT.prefix(2)
        return Int(hh)
    }
}
