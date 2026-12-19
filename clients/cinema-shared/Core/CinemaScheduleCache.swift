import Foundation

/// 只保存最近一次完整比对的放送表。与影音分段缓存独立，系统可随时清理。
struct CinemaScheduleCache {
    struct Snapshot: Codable {
        let server: String
        let kind: String
        let name: String
        let scopes: [String]
        let fetchedAt: Date
        let data: CinemaScheduleResponse
    }

    var file: URL = URL.cachesDirectory.appending(path: "HakoniwaCinema/schedule-v1.json")

    static func isFresh(_ date: Date, now: Date, calendar: Calendar = .current) -> Bool {
        let age = now.timeIntervalSince(date)
        return age >= 0 && age < 6 * 3600 && calendar.isDate(date, inSameDayAs: now)
    }

    func load(server: String, user: CinemaMe, now: Date) -> Snapshot? {
        guard let bytes = try? Data(contentsOf: file),
              let snapshot = try? JSONDecoder().decode(Snapshot.self, from: bytes),
              snapshot.server == server, snapshot.kind == user.kind, snapshot.name == user.name,
              snapshot.scopes == user.scopes.sorted(), snapshot.data.isComplete,
              (0...7 * 86400).contains(now.timeIntervalSince(snapshot.fetchedAt)) else { return nil }
        return snapshot
    }

    func save(_ data: CinemaScheduleResponse, server: String, user: CinemaMe, fetchedAt: Date) {
        guard data.isComplete else { return }
        let snapshot = Snapshot(server: server, kind: user.kind, name: user.name,
                                scopes: user.scopes.sorted(), fetchedAt: fetchedAt, data: data)
        do {
            try FileManager.default.createDirectory(at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
            try JSONEncoder().encode(snapshot).write(to: file, options: .atomic)
        } catch {
            // 本地缓存不可写时，仍能使用内存中的放送表。
        }
    }

    func clear() {
        try? FileManager.default.removeItem(at: file)
    }
}

extension CinemaScheduleResponse {
    var isComplete: Bool {
        ok && embySynced && subsSynced && !days.isEmpty &&
            days.allSatisfy { (1...7).contains($0.id) } && Set(days.map(\.id)).count == days.count
    }
}
