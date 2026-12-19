import CoreLocation
import Foundation

/// 用系统的「到访」记录（很省电）记下到过的地方，反查成地名。经纬度不留、不传。
final class PlaceLogger: NSObject, CLLocationManagerDelegate {
    var onVisit: ((Visit) -> Void)?
    private let mgr = CLLocationManager()
    private let geocoder = CLGeocoder()

    func start() {
        mgr.delegate = self
        switch mgr.authorizationStatus {
        case .notDetermined: mgr.requestWhenInUseAuthorization()
        case .authorizedWhenInUse: mgr.requestAlwaysAuthorization()
        default: break
        }
        mgr.startMonitoringVisits()
    }

    func stop() {
        mgr.stopMonitoringVisits()
    }

    func locationManagerDidChangeAuthorization(_ m: CLLocationManager) {
        if m.authorizationStatus == .authorizedWhenInUse { m.requestAlwaysAuthorization() }
    }

    func locationManager(_ manager: CLLocationManager, didVisit visit: CLVisit) {
        let arrived = visit.arrivalDate == .distantPast ? visit.departureDate : visit.arrivalDate
        let departed = visit.departureDate == .distantFuture ? nil : visit.departureDate
        // 同一次到访，先来「到了」、后来「走了」，按到达时刻认成一条
        let id = "visit-\(Int(arrived.timeIntervalSince1970))"
        let loc = CLLocation(latitude: visit.coordinate.latitude, longitude: visit.coordinate.longitude)
        // 按日语反查：手机是英文环境时默认回来的是「23-1, Kanda Nishikicho 3-Chōme」，复盘里看不懂（2026-11-15）
        geocoder.reverseGeocodeLocation(loc, preferredLocale: Locale(identifier: "ja_JP")) { [weak self] marks, _ in
            let pm = marks?.first
            let name = pm?.areasOfInterest?.first ?? pm?.name ?? ""
            let area = [pm?.administrativeArea, pm?.locality, pm?.subLocality].compactMap { $0 }.reduce(into: [String]()) {
                if !$0.contains($1) { $0.append($1) }
            }.joined(separator: " ")
            let v = Visit(id: id, arrivedAt: arrived, departedAt: departed, name: name, area: area)
            DispatchQueue.main.async { self?.onVisit?(v) }
        }
    }
}
