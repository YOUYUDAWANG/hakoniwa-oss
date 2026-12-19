import AVFoundation
import Foundation
import Network
import UIKit

/// 采集手机无需额外权限的即时设备信号（电池插拔电、电量百分比、耳机/蓝牙输出路由切换、亮屏解锁、网络切换），
/// 先落本机缓存再推给箱庭 `POST /api/ingest`，用于辅助还原睡前放手机插电、晨起拔电与通勤戴耳机锚点。
struct DeviceSignalEvent: Codable, Equatable {
    var kind: String          // "battery_state" | "audio_route" | "device_state" | "network_state"
    var state: String         // "charging" | "full" | "unplugged" | "connected" | "disconnected" | "unlocked" | "wifi" | "cellular" | "offline" | "wired"
    var detail: String        // 耳机名称或网络备注
    var levelPct: Int?        // 电量 0...100
    var at: Date

    var externalID: String {
        let sec = Int(at.timeIntervalSince1970.rounded())
        return "devsig:\(kind):\(sec):\(state):\(AppSwitchEvent.shortHash(detail))"
    }

    func ingestItem(tz: TimeZone = .current) -> DeviceSignalIngest.Item {
        let when = TimeFmt.iso(at, tz: tz)
        return .init(
            source: "iphone",
            kind: kind,
            external_id: externalID,
            occurred_at: when,
            urgency: "quiet",
            payload: .init(state: state, detail: detail.isEmpty ? nil : detail, level_pct: levelPct, at: when)
        )
    }
}

struct DeviceSignalIngest: Encodable, Equatable {
    struct Item: Encodable, Equatable {
        struct Payload: Encodable, Equatable {
            let state: String
            let detail: String?
            let level_pct: Int?
            let at: String
        }
        let source: String
        let kind: String
        let external_id: String
        let occurred_at: String
        let urgency: String
        let payload: Payload
    }
    let events: [Item]
}

actor DeviceSignalStore {
    static let shared = DeviceSignalStore()
    static let keepAtMost = 1000
    static let batchSize = 200

    typealias Sender = ([DeviceSignalIngest.Item]) async throws -> Void

    private let fileURL: URL
    private(set) var pending: [DeviceSignalEvent] = []
    private(set) var lastByKind: [String: DeviceSignalEvent] = [:]
    private var sending = false

    init(root: URL? = nil) {
        let base = root ?? FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0].appendingPathComponent("Hibi")
        try? FileManager.default.createDirectory(at: base, withIntermediateDirectories: true)
        fileURL = base.appendingPathComponent("device-signals.json")
        if let data = try? Data(contentsOf: fileURL),
           let saved = try? JSONDecoder().decode([DeviceSignalEvent].self, from: data) {
            pending = saved
            for item in saved { lastByKind[item.kind] = item }
        }
    }

    private func save() {
        guard let data = try? JSONEncoder().encode(pending) else { return }
        try? data.write(to: fileURL, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
    }

    func record(kind: String, state: String, detail: String = "", levelPct: Int? = nil, at: Date = Date(), sender: Sender? = nil) async {
        let cleanDetail = String(detail.trimmingCharacters(in: .whitespacesAndNewlines).prefix(120))
        if let prev = lastByKind[kind],
           prev.state == state,
           prev.detail == cleanDetail,
           abs(at.timeIntervalSince(prev.at)) < 30 {
            return
        }
        let ev = DeviceSignalEvent(kind: kind, state: state, detail: cleanDetail, levelPct: levelPct, at: at)
        lastByKind[kind] = ev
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
                try await send(batch.map { $0.ingestItem() })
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
        return { items in try await api.post("api/ingest", DeviceSignalIngest(events: items)) }
    }
}

@MainActor
final class DeviceSignalLogger {
    static let shared = DeviceSignalLogger()
    private var started = false
    private var lastHeadphonePort: String = ""
    private var lastNetworkSignature: String = ""
    private var pathMonitor: NWPathMonitor?
    private let pathQueue = DispatchQueue(label: "org.hakoniwa.hibi.netpath")
    private(set) var currentNetworkState: String = "unknown"
    var onBecameWiFi: (() -> Void)?

    func start() {
        guard !started else { return }
        started = true

        UIDevice.current.isBatteryMonitoringEnabled = true
        recordCurrentBattery()
        recordCurrentAudioRoute()
        startNetworkMonitor()

        NotificationCenter.default.addObserver(forName: UIDevice.batteryStateDidChangeNotification, object: nil, queue: .main) { [weak self] _ in
            Task { @MainActor in self?.recordCurrentBattery() }
        }
        NotificationCenter.default.addObserver(forName: AVAudioSession.routeChangeNotification, object: nil, queue: .main) { [weak self] _ in
            Task { @MainActor in self?.recordCurrentAudioRoute() }
        }
        NotificationCenter.default.addObserver(forName: UIApplication.protectedDataDidBecomeAvailableNotification, object: nil, queue: .main) { _ in
            Task { await DeviceSignalStore.shared.record(kind: "device_state", state: "unlocked") }
        }
    }

    nonisolated static func classifyNetworkPath(
        status: NWPath.Status,
        usesWifi: Bool,
        usesCellular: Bool,
        usesWired: Bool,
        isConstrained: Bool,
        isExpensive: Bool
    ) -> (state: String, detail: String) {
        guard status == .satisfied else {
            return ("offline", status == .requiresConnection ? "requires_connection" : "")
        }
        var notes: [String] = []
        if isConstrained { notes.append("low_data") }
        if isExpensive && !usesCellular { notes.append("hotspot") }
        let detail = notes.joined(separator: ",")
        if usesWired { return ("wired", detail) }
        if usesWifi { return ("wifi", detail) }
        if usesCellular { return ("cellular", detail) }
        return ("wifi", detail.isEmpty ? "other" : detail)
    }

    private func startNetworkMonitor() {
        let monitor = NWPathMonitor()
        pathMonitor = monitor
        monitor.pathUpdateHandler = { [weak self] path in
            let classified = Self.classifyNetworkPath(
                status: path.status,
                usesWifi: path.usesInterfaceType(.wifi),
                usesCellular: path.usesInterfaceType(.cellular),
                usesWired: path.usesInterfaceType(.wiredEthernet),
                isConstrained: path.isConstrained,
                isExpensive: path.isExpensive
            )
            Task { @MainActor in
                guard let self else { return }
                let prevState = self.currentNetworkState
                self.currentNetworkState = classified.state
                if (classified.state == "wifi" || classified.state == "wired") && prevState != classified.state {
                    self.onBecameWiFi?()
                }
                let sig = "\(classified.state)|\(classified.detail)"
                guard sig != self.lastNetworkSignature else { return }
                self.lastNetworkSignature = sig
                await DeviceSignalStore.shared.record(
                    kind: "network_state",
                    state: classified.state,
                    detail: classified.detail
                )
            }
        }
        monitor.start(queue: pathQueue)
    }

    private func recordCurrentBattery() {
        let dev = UIDevice.current
        let stateName: String
        switch dev.batteryState {
        case .charging: stateName = "charging"
        case .full: stateName = "full"
        case .unplugged: stateName = "unplugged"
        default: return
        }
        let pct = dev.batteryLevel >= 0 ? Int((dev.batteryLevel * 100).rounded()) : nil
        Task { await DeviceSignalStore.shared.record(kind: "battery_state", state: stateName, levelPct: pct) }
    }

    private func recordCurrentAudioRoute() {
        let outputs = AVAudioSession.sharedInstance().currentRoute.outputs
        let external = outputs.first { port in
            switch port.portType {
            case .headphones, .bluetoothA2DP, .bluetoothHFP, .bluetoothLE, .carAudio, .usbAudio, .airPlay:
                return true
            default:
                return false
            }
        }
        if let ext = external {
            let label = "\(ext.portName) (\(ext.portType.rawValue))"
            guard label != lastHeadphonePort else { return }
            lastHeadphonePort = label
            Task { await DeviceSignalStore.shared.record(kind: "audio_route", state: "connected", detail: ext.portName) }
        } else if !lastHeadphonePort.isEmpty {
            let prev = lastHeadphonePort
            lastHeadphonePort = ""
            Task { await DeviceSignalStore.shared.record(kind: "audio_route", state: "disconnected", detail: prev) }
        }
    }
}
