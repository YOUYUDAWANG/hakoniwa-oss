import Foundation
import SwiftUI

struct ADHDActiveSessionDTO: Codable, Identifiable, Equatable {
    let session_id: String
    let kind: String
    let live_mode: String
    let title: String
    let started_at: String
    let target_at: String?
    let remaining_sec: Int?
    let revision: Int
    var id: String { session_id }
}

struct ADHDResumeCheckpointDTO: Codable, Equatable {
    let note: String
    let app: String?
    let workspace: String?
    let saved_at: String?
}

struct ADHDEnergyWindowDTO: Codable, Identifiable, Equatable {
    let kind: String
    let label: String
    let start: String
    let end: String
    var id: String { "\(kind)-\(start)" }
}

struct ADHDEnergyArcDTO: Codable, Equatable {
    let anchored: Bool
    let phase: String
    let windows: [ADHDEnergyWindowDTO]
}

struct ADHDMicroIgnitionDTO: Codable, Equatable {
    let slug: String
    let title: String
    let project: String
    let half_step: String
    let duration_sec: Int
    let deep_link: String
}

struct ADHDActiveSnapshotDTO: Codable, Equatable {
    let day: String
    let active_sessions: [ADHDActiveSessionDTO]
    let resume_checkpoint: ADHDResumeCheckpointDTO?
    let energy_arc: ADHDEnergyArcDTO
    let micro_ignition: ADHDMicroIgnitionDTO?
}

struct SleepDotDTO: Codable, Identifiable, Equatable {
    let day: String
    let status: String
    let hours: Double?
    var id: String { day }
}

/// 跨端 ADHD 执行功能协同存储（同步 iOS 台面、灵动岛、Mac 刘海浮条与手表能量锚点）。
@MainActor
final class ADHDSessionStore: ObservableObject {
    static let shared = ADHDSessionStore()

    @Published private(set) var snapshot: ADHDActiveSnapshotDTO?
    @Published private(set) var sleep7dDots: [SleepDotDTO] = []
    @Published private(set) var busy = false

    private init() {}

    var primarySession: ADHDActiveSessionDTO? {
        snapshot?.active_sessions.first
    }

    func refresh() async {
        guard let api = APIClient.saved() else { return }
        if let raw = try? await api.get("api/life/adhd/active"),
           let snap = try? JSONDecoder().decode(ADHDActiveSnapshotDTO.self, from: raw) {
            snapshot = snap
            syncLiveActivity(from: snap)
        }
        struct LifeStateDotsEnvelope: Decodable {
            struct NowBlock: Decodable {
                let sleep_7d_dots: [SleepDotDTO]?
            }
            let now: NowBlock?
        }
        if let rawSt = try? await api.get("api/life/state"),
           let st = try? JSONDecoder().decode(LifeStateDotsEnvelope.self, from: rawSt),
           let dots = st.now?.sleep_7d_dots {
            sleep7dDots = dots
        }
    }

    @discardableResult
    func startSession(kind: String, title: String = "", durationMin: Int? = nil, targetAt: Date? = nil) async -> Bool {
        guard !busy, let api = APIClient.saved() else { return false }
        busy = true
        defer { busy = false }
        struct StartBody: Encodable {
            let kind: String
            let title: String
            let duration_min: Int?
            let target_at: String?
        }
        let body = StartBody(
            kind: kind,
            title: title,
            duration_min: durationMin,
            target_at: targetAt.map { TimeFmt.iso($0) }
        )
        do {
            _ = try await api.post("api/life/adhd/sessions", body)
            await refresh()
            return true
        } catch {
            return false
        }
    }

    @discardableResult
    func extendSession(_ sessionID: String, addMinutes: Int = 10) async -> Bool {
        guard !busy, let api = APIClient.saved() else { return false }
        busy = true
        defer { busy = false }
        struct ExtendBody: Encodable {
            let add_minutes: Int
        }
        do {
            _ = try await api.post("api/life/adhd/sessions/\(sessionID)/extend", ExtendBody(add_minutes: max(1, min(120, addMinutes))))
            await refresh()
            return true
        } catch {
            return false
        }
    }

    @discardableResult
    func endSession(_ sessionID: String, resumeNote: String = "") async -> Bool {
        guard !busy, let api = APIClient.saved() else { return false }
        busy = true
        defer { busy = false }
        struct EndBody: Encodable {
            let status: String
            let resume_note: String
        }
        do {
            _ = try await api.post("api/life/adhd/sessions/\(sessionID)/end", EndBody(status: "completed", resume_note: resumeNote))
            await refresh()
            return true
        } catch {
            return false
        }
    }

    func recordEnergyAnchor(source: String = "ios", at: Date = Date()) async {
        guard let api = APIClient.saved() else { return }
        struct AnchorBody: Encodable {
            let source: String
            let recorded_at: String
        }
        _ = try? await api.post("api/life/adhd/energy-anchor", AnchorBody(source: source, recorded_at: TimeFmt.iso(at)))
        await refresh()
    }

    static func parseISODate(_ raw: String?) -> Date? {
        guard let raw = raw?.trimmingCharacters(in: .whitespacesAndNewlines), !raw.isEmpty else { return nil }
        let frac = ISO8601DateFormatter()
        frac.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let d = frac.date(from: raw) { return d }
        let plain = ISO8601DateFormatter()
        plain.formatOptions = [.withInternetDateTime]
        return plain.date(from: raw)
    }

    private func syncLiveActivity(from snap: ADHDActiveSnapshotDTO) {
        guard let active = snap.active_sessions.first,
              let mode = LiveSurfaceMode(rawValue: active.live_mode),
              mode != .standby else {
            LiveActivityController.shared.updateFocusSession(mode: nil, targetDate: nil)
            return
        }
        let targetDate = Self.parseISODate(active.target_at)
            ?? active.remaining_sec.flatMap { $0 > 0 ? Date().addingTimeInterval(TimeInterval($0)) : nil }
        LiveActivityController.shared.updateFocusSession(
            mode: mode,
            targetDate: targetDate,
            title: active.title,
            kind: active.kind,
            sessionID: active.session_id
        )
    }
}
