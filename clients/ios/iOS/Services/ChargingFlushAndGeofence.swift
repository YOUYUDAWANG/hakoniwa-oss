import CoreLocation
import Foundation
import UIKit

struct SavedGeofencePlace: Codable, Identifiable, Equatable {
    var id: String
    var name: String
    var latitude: Double
    var longitude: Double
    var radius: Double = 120
}

/// 1) 回家 Wi-Fi + 充电自动全量清算（节流 30 分钟，白天出门省电）
/// 2) 常去地点低功耗系统级地理围栏（家 / 研究室 / 车站），进出瞬间静默记录到离事件。
@MainActor
final class ChargingFlushAndGeofence: NSObject, ObservableObject, CLLocationManagerDelegate {
    static let shared = ChargingFlushAndGeofence()

    private static let placesKey = "hibi.geofence.places.v1"
    private static let lastFlushKey = "hibi.chargingFlush.lastAt"

    @Published private(set) var places: [SavedGeofencePlace] = []
    @Published private(set) var lastGeofenceEvent: String?

    var onChargingWiFiFlushNeeded: (() -> Void)?
    var onGeofenceTransition: ((_ placeName: String, _ entered: Bool) -> Void)?

    private let manager = CLLocationManager()
    private var started = false

    private override init() {
        super.init()
        manager.delegate = self
        loadPlaces()
    }

    func start() {
        guard !started else { return }
        started = true
        UIDevice.current.isBatteryMonitoringEnabled = true
        NotificationCenter.default.addObserver(
            self,
            selector: #selector(handleBatteryChange),
            name: UIDevice.batteryStateDidChangeNotification,
            object: nil
        )
        syncMonitoredRegions()
        evaluateChargingWiFiFlush()
    }

    @objc private func handleBatteryChange() {
        evaluateChargingWiFiFlush()
    }

    func evaluateChargingWiFiFlush(networkState: String? = nil, now: Date = Date()) {
        let state = UIDevice.current.batteryState
        let charging = state == .charging || state == .full
        guard charging else { return }
        let net = networkState ?? DeviceSignalLogger.shared.currentNetworkState
        guard net == "wifi" else { return }
        let last = UserDefaults.standard.double(forKey: Self.lastFlushKey)
        if last > 0, now.timeIntervalSince1970 - last < 30 * 60 { return }
        UserDefaults.standard.set(now.timeIntervalSince1970, forKey: Self.lastFlushKey)
        onChargingWiFiFlushNeeded?()
    }

    // MARK: - 常去地点地理围栏

    func addPlace(name: String, coordinate: CLLocationCoordinate2D, radius: Double = 120) {
        let trimmed = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        let clampedRadius = min(max(radius, 60), 500)
        places.removeAll { $0.name == trimmed }
        places.append(SavedGeofencePlace(
            id: "gf-" + UUID().uuidString,
            name: trimmed,
            latitude: coordinate.latitude,
            longitude: coordinate.longitude,
            radius: clampedRadius
        ))
        savePlaces()
        syncMonitoredRegions()
    }

    func removePlace(id: String) {
        places.removeAll { $0.id == id }
        savePlaces()
        syncMonitoredRegions()
    }

    /// 快捷把当前定位记为常去地点（例如「家」「研究室」「车站」）
    func markCurrentLocation(as name: String) -> Bool {
        guard let loc = manager.location else { return false }
        addPlace(name: name, coordinate: loc.coordinate)
        return true
    }

    private func syncMonitoredRegions() {
        guard CLLocationManager.isMonitoringAvailable(for: CLCircularRegion.self) else { return }
        let auth = manager.authorizationStatus
        guard auth == .authorizedAlways else { return }
        for region in manager.monitoredRegions where region.identifier.hasPrefix("gf-") {
            manager.stopMonitoring(for: region)
        }
        for p in places.prefix(10) {
            let region = CLCircularRegion(
                center: CLLocationCoordinate2D(latitude: p.latitude, longitude: p.longitude),
                radius: p.radius,
                identifier: p.id
            )
            region.notifyOnEntry = true
            region.notifyOnExit = true
            manager.startMonitoring(for: region)
        }
    }

    private func loadPlaces() {
        guard let data = UserDefaults.standard.data(forKey: Self.placesKey),
              let list = try? JSONDecoder().decode([SavedGeofencePlace].self, from: data) else { return }
        places = list
    }

    private func savePlaces() {
        if let data = try? JSONEncoder().encode(places) {
            UserDefaults.standard.set(data, forKey: Self.placesKey)
        }
    }

    nonisolated func locationManager(_ manager: CLLocationManager, didEnterRegion region: CLRegion) {
        guard region.identifier.hasPrefix("gf-") else { return }
        Task { @MainActor in
            guard let place = self.places.first(where: { $0.id == region.identifier }) else { return }
            self.lastGeofenceEvent = "到达 \(place.name)"
            self.onGeofenceTransition?(place.name, true)
        }
    }

    nonisolated func locationManager(_ manager: CLLocationManager, didExitRegion region: CLRegion) {
        guard region.identifier.hasPrefix("gf-") else { return }
        Task { @MainActor in
            guard let place = self.places.first(where: { $0.id == region.identifier }) else { return }
            self.lastGeofenceEvent = "离开 \(place.name)"
            self.onGeofenceTransition?(place.name, false)
        }
    }
}
