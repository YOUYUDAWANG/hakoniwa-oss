import CoreLocation
import CoreMotion
import Foundation
import UIKit

/// 2D 坐标卡尔曼滤波器：按水平精度方差平滑高楼/出站飞点，长断档后自动重置避免拖尾。
private struct LocationKalmanFilter {
    private var lat: Double = 0
    private var lon: Double = 0
    private var variance: Double = -1
    private var lastTimestamp: Date?

    mutating func reset() {
        variance = -1
        lastTimestamp = nil
    }

    mutating func process(_ loc: CLLocation, expectedSpeedMps: Double = 3.0) -> CLLocationCoordinate2D {
        let acc = max(loc.horizontalAccuracy, 5.0)
        guard variance >= 0, let prev = lastTimestamp else {
            lat = loc.coordinate.latitude
            lon = loc.coordinate.longitude
            variance = acc * acc
            lastTimestamp = loc.timestamp
            return loc.coordinate
        }
        let dt = loc.timestamp.timeIntervalSince(prev)
        // 超过 5 分钟断档（如坐地铁出站）直接重置，防止拖尾
        if dt > 300 || dt < 0 {
            lat = loc.coordinate.latitude
            lon = loc.coordinate.longitude
            variance = acc * acc
            lastTimestamp = loc.timestamp
            return loc.coordinate
        }
        if dt > 0 {
            let q = max(expectedSpeedMps, 1.5)
            variance += dt * q * q
            lastTimestamp = loc.timestamp
        }
        let k = variance / (variance + acc * acc)
        lat += k * (loc.coordinate.latitude - lat)
        lon += k * (loc.coordinate.longitude - lon)
        variance = (1.0 - k) * variance
        return CLLocationCoordinate2D(latitude: lat, longitude: lon)
    }
}

/// 后台连续轨迹与站台微弱信号采集器（借鉴 LocoKit 省电休眠与卡尔曼去漂移）：
/// 1. 放宽水平精度阈值至 600m，在地铁经停站台时也能借助 Wi-Fi/基站补点；
/// 2. 结合 CoreMotion 识别步行 / 乘车 / 骑行状态；
/// 3. 持续静止 >= 3 分钟自动休眠并挂 80m 地理围栏，离开围栏或开始移动秒醒；
/// 4. 地下断网时暂存本地队列，有网后按 Overland 标准 GeoJSON 批量推回箱庭 `/api/gps/overland`。
final class RouteLogger: NSObject, CLLocationManagerDelegate {
    static let shared = RouteLogger()

    private let mgr = CLLocationManager()
    private let motionMgr = CMMotionActivityManager()
    private let queue = DispatchQueue(label: "org.hakoniwa.hibi.routelogger")
    private let iso = ISO8601DateFormatter()

    private var buffer: [OverlandFeature] = []
    private var kalman = LocationKalmanFilter()
    private var currentMotion: [String] = []
    private var lastFlushAt = Date.distantPast
    private var flushing = false
    private var started = false

    // 静止自动休眠状态（均在 queue 上访问，避免跨线程数据竞争）
    private var sleeping = false
    private var anchorLocation: CLLocation?
    private var stationarySince: Date?
    private var stationaryTimer: DispatchWorkItem?
    private var cachedVendorID: String = "iphone"
    private let sleepFenceId = "org.hakoniwa.hibi.sleep.fence"
    private let sleepRadiusM: CLLocationDistance = 35.0
    private let sleepFenceRadiusM: CLLocationDistance = 80.0
    private let sleepDelaySec: TimeInterval = 180.0

    private let maxAccuracyM: CLLocationAccuracy = 600.0
    private let batchFlushCount = 10
    private let flushIntervalSec: TimeInterval = 120

    private lazy var cacheURL: URL = {
        let dir = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            ?? FileManager.default.temporaryDirectory
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir.appendingPathComponent("route_queue.json")
    }()

    private override init() {
        super.init()
        iso.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        loadCache()
    }

    func start() {
        guard !started else { return }
        started = true
        let vid = UIDevice.current.identifierForVendor?.uuidString ?? "iphone"
        queue.async { self.cachedVendorID = vid }

        mgr.delegate = self
        mgr.desiredAccuracy = kCLLocationAccuracyHundredMeters
        mgr.distanceFilter = 25
        mgr.pausesLocationUpdatesAutomatically = false
        mgr.allowsBackgroundLocationUpdates = true

        switch mgr.authorizationStatus {
        case .notDetermined:
            mgr.requestWhenInUseAuthorization()
        case .authorizedWhenInUse:
            mgr.requestAlwaysAuthorization()
        case .authorizedAlways:
            beginUpdates()
        default:
            break
        }

        if CMMotionActivityManager.isActivityAvailable() {
            motionMgr.startActivityUpdates(to: .main) { [weak self] act in
                guard let self, let act else { return }
                var modes: [String] = []
                if act.automotive { modes.append("automotive") }
                else if act.cycling { modes.append("cycling") }
                else if act.running || act.walking { modes.append("walking") }
                else if act.stationary { modes.append("stationary") }
                let moving = (act.walking || act.running || act.cycling || act.automotive) && act.confidence != .low
                self.queue.async {
                    self.currentMotion = modes
                    if moving && self.sleeping {
                        DispatchQueue.main.async { self.wakeFromSleep() }
                    }
                }
            }
        }
    }

    func stop() {
        started = false
        queue.async {
            self.sleeping = false
            self.stationaryTimer?.cancel()
            self.stationaryTimer = nil
        }
        clearSleepFence()
        mgr.stopUpdatingLocation()
        mgr.stopMonitoringSignificantLocationChanges()
        motionMgr.stopActivityUpdates()
    }

    func flush() async {
        await uploadPending(force: true)
    }

    var pendingCount: Int {
        queue.sync { buffer.count }
    }

    /// 联动地理围栏：回到「家」立刻休眠连续 25m GPS 省电；离开「家」立刻唤醒外出自适应轨迹。
    func handleGeofenceTransition(placeName: String, entered: Bool) {
        let lower = placeName.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard ["家", "家里", "家中", "住所", "home"].contains(lower) else { return }
        if entered {
            if let loc = mgr.location {
                enterSleepMode(at: loc)
            } else {
                queue.async {
                    self.sleeping = true
                    self.stationaryTimer?.cancel()
                    self.stationaryTimer = nil
                }
                mgr.stopUpdatingLocation()
                Task { await self.uploadPending(force: true) }
            }
        } else {
            wakeFromSleep()
        }
    }

    private func beginUpdates() {
        queue.async {
            self.sleeping = false
            self.stationaryTimer?.cancel()
            self.stationaryTimer = nil
        }
        clearSleepFence()
        mgr.startUpdatingLocation()
        mgr.startMonitoringSignificantLocationChanges()
    }

    private func enterSleepMode(at anchor: CLLocation) {
        guard started else { return }
        let shouldEnter: Bool = queue.sync {
            if self.sleeping { return false }
            self.sleeping = true
            self.stationaryTimer?.cancel()
            self.stationaryTimer = nil
            return true
        }
        guard shouldEnter else { return }
        mgr.stopUpdatingLocation()
        if CLLocationManager.isMonitoringAvailable(for: CLCircularRegion.self) {
            clearSleepFence()
            let region = CLCircularRegion(center: anchor.coordinate, radius: sleepFenceRadiusM, identifier: sleepFenceId)
            region.notifyOnExit = true
            region.notifyOnEntry = false
            mgr.startMonitoring(for: region)
        }
        Task { await self.uploadPending(force: true) }
    }

    private func wakeFromSleep() {
        guard started else { return }
        let shouldWake: Bool = queue.sync {
            if !self.sleeping { return false }
            self.sleeping = false
            self.stationaryTimer?.cancel()
            self.stationaryTimer = nil
            self.anchorLocation = nil
            self.stationarySince = nil
            self.kalman.reset()
            return true
        }
        guard shouldWake else { return }
        clearSleepFence()
        mgr.startUpdatingLocation()
    }

    private func clearSleepFence() {
        for r in mgr.monitoredRegions where r.identifier == sleepFenceId {
            mgr.stopMonitoring(for: r)
        }
    }

    func locationManagerDidChangeAuthorization(_ manager: CLLocationManager) {
        switch manager.authorizationStatus {
        case .authorizedWhenInUse:
            manager.requestAlwaysAuthorization()
        case .authorizedAlways:
            if started { beginUpdates() }
        default:
            break
        }
    }

    func locationManager(_ manager: CLLocationManager, didExitRegion region: CLRegion) {
        if region.identifier == sleepFenceId {
            wakeFromSleep()
        }
    }

    func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
        let valid = locations.filter {
            $0.horizontalAccuracy >= 0
                && $0.horizontalAccuracy <= maxAccuracyM
                && CLLocationCoordinate2DIsValid($0.coordinate)
        }
        guard !valid.isEmpty else { return }

        queue.async {
            let devId = self.cachedVendorID
            for loc in valid {
                let speedHint = max(loc.speed, self.currentMotion.contains("automotive") ? 18.0 : 3.0)
                let smoothed = self.kalman.process(loc, expectedSpeedMps: speedHint)
                let feat = OverlandFeature(
                    type: "Feature",
                    geometry: .init(
                        type: "Point",
                        coordinates: [smoothed.longitude, smoothed.latitude]
                    ),
                    properties: .init(
                        timestamp: self.iso.string(from: loc.timestamp),
                        speed: loc.speed >= 0 ? loc.speed : -1,
                        horizontal_accuracy: loc.horizontalAccuracy,
                        motion: self.currentMotion,
                        device_id: devId
                    )
                )
                self.buffer.append(feat)
                self.updateStationaryState(with: loc)
            }
            if self.buffer.count > 2000 {
                self.buffer.removeFirst(self.buffer.count - 2000)
            }
            self.saveCache()

            let shouldFlush = self.buffer.count >= self.batchFlushCount
                || Date().timeIntervalSince(self.lastFlushAt) >= self.flushIntervalSec
            if shouldFlush {
                Task { await self.uploadPending(force: false) }
            }
        }
    }

    private func scheduleStationarySleepTimerLocked(for anchor: CLLocation) {
        stationaryTimer?.cancel()
        let work = DispatchWorkItem { [weak self] in
            guard let self, !self.sleeping, let cur = self.anchorLocation,
                  cur.distance(from: anchor) <= self.sleepRadiusM else { return }
            DispatchQueue.main.async { self.enterSleepMode(at: cur) }
        }
        stationaryTimer = work
        queue.asyncAfter(deadline: .now() + sleepDelaySec, execute: work)
    }

    private func updateStationaryState(with loc: CLLocation) {
        guard loc.horizontalAccuracy <= 100 else { return }
        guard let anchor = anchorLocation else {
            anchorLocation = loc
            stationarySince = loc.timestamp
            scheduleStationarySleepTimerLocked(for: loc)
            return
        }
        if loc.distance(from: anchor) <= sleepRadiusM {
            if let since = stationarySince, loc.timestamp.timeIntervalSince(since) >= sleepDelaySec, !sleeping {
                DispatchQueue.main.async { self.enterSleepMode(at: anchor) }
            }
        } else {
            anchorLocation = loc
            stationarySince = loc.timestamp
            scheduleStationarySleepTimerLocked(for: loc)
            if sleeping {
                DispatchQueue.main.async { self.wakeFromSleep() }
            }
        }
    }

    private func uploadPending(force: Bool) async {
        guard let api = APIClient.saved() else { return }
        let acquired: Bool = queue.sync {
            guard !flushing, !buffer.isEmpty else { return false }
            if !force, buffer.count < batchFlushCount, Date().timeIntervalSince(lastFlushAt) < flushIntervalSec {
                return false
            }
            flushing = true
            return true
        }
        guard acquired else { return }
        defer { queue.async { self.flushing = false } }

        while true {
            let batch: [OverlandFeature] = queue.sync { Array(buffer.prefix(200)) }
            guard !batch.isEmpty else { break }
            let sentKeys = Set(batch.map { "\($0.properties.timestamp)|\($0.geometry.coordinates)" })
            do {
                _ = try await api.post("/api/gps/overland", OverlandBatch(locations: batch))
                queue.sync {
                    self.buffer.removeAll { sentKeys.contains("\($0.properties.timestamp)|\($0.geometry.coordinates)") }
                    self.lastFlushAt = Date()
                    self.saveCache()
                }
            } catch {
                // 地下或弱网发送失败时保留队列，等下次定位或同步重试
                break
            }
        }
    }

    private func loadCache() {
        guard let data = try? Data(contentsOf: cacheURL),
              let items = try? JSONDecoder().decode([OverlandFeature].self, from: data) else { return }
        buffer = items
    }

    private func saveCache() {
        guard let data = try? JSONEncoder().encode(buffer) else { return }
        try? data.write(to: cacheURL, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
    }
}

private struct OverlandBatch: Encodable {
    let locations: [OverlandFeature]
}

private struct OverlandFeature: Codable {
    let type: String
    let geometry: Geometry
    let properties: Properties

    struct Geometry: Codable {
        let type: String
        let coordinates: [Double]
    }

    struct Properties: Codable {
        let timestamp: String
        let speed: Double
        let horizontal_accuracy: Double
        let motion: [String]
        let device_id: String
    }
}
